# Plan: deploying to AKS

Status: **plan for review, nothing built yet.** Azure facts were checked against Microsoft Learn on 2026-12-03;
the items marked *verify* still need a test on a real cluster.

## Goal

The same services as on kind (2 replicas each of `weather-bff`, `weather-agent`, `weather-mcp`, plus the cleanup
CronJobs) on AKS, with:

- the UI reachable from the internet through an **ingress controller** on a public IP, later with a DNS name and
  HTTPS;
- **Azure Database for PostgreSQL Flexible Server** with its built-in PgBouncer, *not* PostgreSQL in the cluster;
- images from **Azure Container Registry**, pushed with `make push` (clean git tags only);
- secrets from **Azure Key Vault**, nothing generated on a laptop;
- the model from Azure (Azure OpenAI / Foundry deployment of GPT-6 Luna) instead of the agent gateway on the host.

```
internet ──HTTP(S)──▶ public IP ─▶ Gateway (approuting-istio, ×2) ─HTTPRoute─▶ weather-bff ×2
                                                                         │
                                      weather-agent ×2 ◀──A2A────────────┘
                                        │      └──MCP──▶ weather-mcp ×2 ──▶ Open-Meteo
                                        └──Responses API──▶ Azure OpenAI (GPT-6 Luna)
   weather-bff, weather-agent, cleanup ──TLS :6432──▶ PostgreSQL Flexible Server (built-in PgBouncer)
                                                       db weather_agent, db weather_bff (private access, VNet)
   all pods ◀── Key Vault (Secrets Store CSI driver, workload identity) · images ◀── ACR (AcrPull)
```

## Decisions

| Topic | Choice | Why |
|---|---|---|
| Ingress | **Application routing add-on, Gateway API implementation** (`--enable-gateway-api --enable-app-routing-istio`, GatewayClass `approuting-istio`) with a `Gateway` + `HTTPRoute` | Microsoft's recommended default. The add-on's managed NGINX Ingress (ingress-nginx) lost Azure support in **November 2026**, after the upstream project's retirement. Gateway API is the long-term standard on AKS. It's managed (istiod in `aks-istio-system`), the gateway gets an HPA (min 2) and a PDB, and it runs in the cluster, so it's cheap. |
| Alternative | Application Gateway for Containers | Azure-hosted, with WAF and more traffic features, but costs more and has no static IP (FQDN only). Worth it later if a WAF is required. |
| First exposure | HTTP on the gateway's public IP | The quickest proof. HTTPS and a DNS name come in phase 4. |
| Database | Flexible Server, **General Purpose** tier, PostgreSQL 18, **private access** in the AKS VNet, built-in **PgBouncer on :6432** in transaction mode | The built-in PgBouncer is only available on General Purpose and Memory Optimized, *not* Burstable. Private access keeps the database off the internet. |
| Database login | Phase 1: a password per service (`weather_agent`, `weather_bff`) in Key Vault. Phase 5: Microsoft Entra auth with workload identity | Passwords need no code change. Entra needs a token as password, refreshed per connection: a code change in two pools. |
| Secrets | Key Vault + **Secrets Store CSI driver** add-on, synced to the same Kubernetes Secrets the pods already use (`weather-agent-secrets`, `weather-bff-secrets`) | The Deployments don't change: they keep `envFrom: secretRef`. |
| Identity | **Workload identity**: one user-assigned managed identity per service account, federated with the AKS OIDC issuer | No credentials on nodes, one identity per service. |
| Images | `az aks create/update --attach-acr` (AcrPull for the kubelet identity) | Already supported by `make push REGISTRY=<acr>.azurecr.io`. |
| Model | Azure OpenAI deployment of GPT-6 Luna; `MODEL_BASE_URL=https://<resource>.openai.azure.com/openai/v1/`, key in Key Vault (phase 1), Entra later | The agent already uses the OpenAI-compatible Responses API (`store=False`). *verify:* the v1 endpoint with an API key works with `init_chat_model(..., base_url=...)`. |
| Infrastructure as code | **Bicep** + a thin `scripts/aks-infra.sh` (`az deployment group create`) | Repeatable, reviewable, and no extra tool beyond the Azure CLI. (Terraform works too; the Learn page has an AzAPI sample for the Gateway API settings.) |

## Azure resources (one resource group)

| Resource | Settings |
|---|---|
| VNet | subnets `aks` and `postgres` (delegated to `Microsoft.DBforPostgreSQL/flexibleServers`) |
| AKS | AKS Standard, latest GA Kubernetes version; system pool 2 × small VMs plus a user pool 2–3 nodes across zones; Azure CNI; OIDC issuer + workload identity; add-ons `azure-keyvault-secrets-provider`; `--enable-gateway-api --enable-app-routing-istio` (Azure CLI ≥ 2.86.0); `--attach-acr` |
| ACR | Basic or Standard |
| PostgreSQL Flexible Server | General Purpose (smallest), PostgreSQL 18, private access + private DNS zone, server parameters `pgbouncer.enabled=true`, `pgbouncer.max_prepared_statements=200` (see pitfalls) |
| Key Vault | RBAC mode; secrets `pg-admin-password`, `weather-agent-db-password`, `weather-bff-db-password`, `model-api-key` |
| Managed identities | `id-weather-agent`, `id-weather-bff` (Key Vault Secrets User), federated with service accounts `weather/weather-agent` and `weather/weather-bff` |
| Azure OpenAI / Foundry | a GPT-6 Luna deployment (or point `MODEL_BASE_URL` at an existing gateway in Azure) |

## Changes in this repository

1. **Take PostgreSQL out of the base.** Move `base/postgres/` (StatefulSet, our PgBouncer) into a Kustomize
   component, `deploy/k8s/components/in-cluster-postgres/`, that only the kind overlay uses. `db-setup.yaml` stays
   shared: it needs only a host, a port and an admin password, so it works against the Flexible Server too.
2. **`deploy/k8s/overlays/aks/`:**
   - `kustomization.yaml`: the base; `images:` with `newName: <acr>.azurecr.io/weather-*` and the pushed tag;
     ConfigMap patches (`MODEL`, `MODEL_BASE_URL`, `COOKIE_SECURE`, `DATABASE` host);
   - `gateway.yaml`: a `Gateway` (`gatewayClassName: approuting-istio`, listener HTTP :80, later HTTPS :443) and an
     `HTTPRoute` for `/` → `weather-bff:8080`, with `timeouts.request` above the 5-minute stream timeout
     (e.g. `330s`) so a long answer isn't cut off (*verify* with a long streaming turn);
   - `secrets.yaml`: `SecretProviderClass` per service with `secretObjects`, so the CSI driver creates
     `weather-agent-secrets` / `weather-bff-secrets` with `DATABASE_URL` and `MODEL_API_KEY`;
   - `serviceaccounts.yaml`: `weather-agent` and `weather-bff` with `azure.workload.identity/client-id`, plus a
     patch giving the Deployments and CronJobs `serviceAccountName` and the label `azure.workload.identity/use: "true"`.
     The CSI volume itself only needs the service account;
   - the BFF stays a ClusterIP Service: only the gateway is exposed.
3. **`scripts/aks-config.sh`**, like `kind-config.sh`, writes the overlay's git-ignored `generated/` file: image tags
   and the Azure names from the Bicep outputs (ACR, Key Vault, identity client ids, server host). No secrets: those
   stay in Key Vault.
4. **Code: database connections on Azure.**
   - TLS: psycopg needs `?sslmode=require`, asyncpg (the A2A task store via SQLAlchemy) doesn't accept `sslmode`.
     In `agent/threads.py`, derive the asyncpg URL from the psycopg one (`sslmode=require` → `ssl=require`),
     with a unit test.
   - Prepared statements: asyncpg uses them. On kind our PgBouncer allows them (`max_prepared_statements = 200`); on
     Azure set the same server parameter (default `0`). *Verify* with `make smoke`, or turn the cache off instead
     with `?prepared_statement_cache_size=0` on the asyncpg URL (SQLAlchemy 2.1.9, the version we pin, supports it).
5. **Makefile**: `CLUSTER` becomes `TARGET=kind|aks` (kube context and overlay per target); new targets
   `aks-infra` (Bicep), `aks-deploy`, and the existing `smoke`, `stress`, `cleanup`, `logs`, `status` working for
   both targets. `make push` already does ACR login and refuses dirty tags.
6. **README / how-it-works page**: an AKS section, and the components diagram with the gateway and the Flexible
   Server.

## Phases, each with a check

| Phase | Work | Done when |
|---|---|---|
| 1. Infrastructure | Bicep: VNet, AKS (add-ons above), ACR, Flexible Server, Key Vault, identities, model deployment | `kubectl get gatewayclass approuting-istio` is accepted; `psql` from a debug pod reaches `:6432` over TLS |
| 2. Database setup | Run `db-setup` once against the server (admin password from Key Vault): databases `weather_agent`, `weather_bff` with their own logins | both logins connect through PgBouncer |
| 3. Deploy | `make push REGISTRY=<acr>.azurecr.io`, then `make aks-deploy`: overlay, CSI secrets, workload identity, Gateway + HTTPRoute | `make smoke TARGET=aks` prints `OK` with turns on both agent replicas; the UI opens on `http://<gateway IP>/` and `/how` |
| 4. DNS + HTTPS | Azure DNS zone (or a DNS label on the public IP), a certificate in Key Vault, HTTPS listener (the add-on's DNS/TLS integration), HTTP → HTTPS redirect, `COOKIE_SECURE=true` | `https://<name>/` works, the cookie has `Secure` |
| 5. Hardening | Entra auth to PostgreSQL and the model (no passwords or keys left), NetworkPolicies (only the gateway → BFF → agent → MCP paths, and egress to the database, the model and Open-Meteo), Azure Monitor / Container Insights | no secrets left in Key Vault except the admin password; smoke, stress and cleanup still pass |

## Pitfalls to remember

- **ingress-nginx is out of support** (upstream maintenance ended March 2026, Azure support November 2026): don't use
  the add-on's NGINX Ingress for new work.
- **App routing Gateway API and the Istio service mesh add-on can't both be on.** Fine here, since we don't use a
  mesh.
- **Its limits:** no request size limits or rate limiting through this implementation. The BFF already enforces
  64 KiB bodies and the input bounds itself.
- **Long streams:** an answer may stream for up to 5 minutes. Check the HTTPRoute timeout and the Azure Load
  Balancer idle timeout (TCP, default 4 minutes) with a long turn. An SSE heartbeat from the BFF (every ~15 s)
  makes idle timeouts irrelevant and is cheap to add.
- **PgBouncer tier:** Burstable servers have no built-in PgBouncer.
- **Entra tokens expire** (5–60 minutes): with Entra auth, every new connection must get a fresh token. Both pools
  (psycopg and SQLAlchemy/asyncpg) need a password callback.
- **Region:** pick one where GPT-6 Luna is available on Azure, and keep AKS, the database and the model together.
- **Retention** (`RETENTION_DAYS`, `PENDING_RETENTION_DAYS`) and the nightly CronJobs carry over unchanged; their
  schedule is UTC.

## Open questions for tomorrow

1. Region, and whether a DNS name or domain already exists (Azure DNS zone?) for phase 4.
2. Azure OpenAI directly, or an agent gateway in Azure like the local one on port 4000?
3. Bicep or Terraform?
4. Public internet with sign-in later, or internal only (an internal load balancer on the Gateway)?
5. Budget: General Purpose PostgreSQL and 3 to 4 nodes are the main fixed costs. Fine for a reference setup?

## Sources

- [Ingress in AKS, options and the ingress-nginx retirement](https://learn.microsoft.com/azure/aks/concepts-network-ingress)
- [Application routing add-on with the Gateway API](https://learn.microsoft.com/azure/aks/app-routing-gateway-api)
- [Migrating from the add-on's NGINX Ingress to the Gateway API](https://learn.microsoft.com/azure/aks/app-routing-nginx-to-gateway-api-migration)
- [PgBouncer in Azure Database for PostgreSQL Flexible Server](https://learn.microsoft.com/azure/postgresql/connectivity/concepts-pgbouncer)
- [Microsoft Entra authentication for PostgreSQL Flexible Server](https://learn.microsoft.com/azure/postgresql/security/security-entra-concepts)
- [Key Vault provider for the Secrets Store CSI driver](https://learn.microsoft.com/azure/aks/csi-secrets-store-driver) and [access with workload identity](https://learn.microsoft.com/azure/aks/csi-secrets-store-identity-access)
