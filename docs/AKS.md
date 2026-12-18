# Plan: deploying to AKS

Status: **a cheap first version is built** (README, "On AKS, through AI Gateway"): one node, PostgreSQL still in
the cluster, generated secrets, and the model and MCP tools through Azure AI Gateway with workload identity. It
differs from the plan below in those points; the rest of this plan (Flexible Server, Key Vault, more nodes) is
still to do. Original status: plan for review. Azure facts were checked against Microsoft Learn on 2026-12-03 and
the repository on 2026-12-16; items marked *verify* still need a test on a real cluster.

## Goal

The same services as on kind (2 replicas each of `weather-bff`, `weather-agent`, `weather-mcp`, plus the cleanup
CronJobs) on AKS, with:

- the UI reachable through a **Gateway** (Gateway API) on a public IP, later with a DNS name and HTTPS;
- **Azure Database for PostgreSQL Flexible Server** with its built-in PgBouncer, *not* PostgreSQL in the cluster;
- images from **Azure Container Registry**, pushed with `make push` (clean git tags only);
- secrets from **Azure Key Vault**, nothing generated on a laptop;
- the model and traces in the **existing** Foundry account and Application Insights (`infra/main.bicep`), reached
  with **workload identity** instead of the API key that kind uses.

kind keeps working exactly as today; AKS is a second target next to it.

```
internet ──HTTP(S)──▶ public IP ─▶ Gateway (approuting-istio, ×2) ─HTTPRoute─▶ weather-bff ×2
                                                                         │
                                      weather-agent ×2 ◀──A2A────────────┘
                                        │      └──MCP──▶ weather-mcp ×2 ──▶ Open-Meteo
                                        └──Responses API (Entra token)──▶ Foundry: gpt-6-luna   (existing)
   weather-bff, weather-agent, cleanup ──TLS :6432──▶ PostgreSQL Flexible Server (built-in PgBouncer)
                                                       db weather_agent, db weather_bff (private access, VNet)
   all services ──OTLP──▶ Application Insights (existing)
   pods ◀── Key Vault (Secrets Store CSI driver, workload identity) · images ◀── ACR (AcrPull)
```

## What already exists

`make azure-up` (`infra/main.bicep`) created, in `rg-agent-starter-k8s` (Sweden Central):

- the Foundry account with the `gpt-6-luna` deployment (GlobalStandard) and the project `proj-weather`, where the
  agent is registered as an external agent;
- Application Insights on a Log Analytics workspace, connected to the project.

Local auth is still on (`disableLocalAuth: false`) because kind has no Azure identity. AKS reuses all of this; it
only adds the cluster and what the cluster needs.

## Decisions

| Topic | Choice | Why |
|---|---|---|
| Ingress | **Application routing add-on, Gateway API implementation** (`--enable-gateway-api --enable-app-routing-istio`, GatewayClass `approuting-istio`) with a `Gateway` + `HTTPRoute` | Microsoft's recommended default. The add-on's managed NGINX Ingress lost Azure support in November 2026, after ingress-nginx was retired upstream. Managed (istiod in `aks-istio-system`), the gateway gets an HPA (min 2) and a PDB, runs in the cluster, so it's cheap. |
| Alternative | Application Gateway for Containers | Azure-hosted, WAF, more traffic features, but costs more and has no static IP (FQDN only). Later, if a WAF is required. |
| First exposure | HTTP on the gateway's public IP | Quickest proof. DNS and HTTPS in phase 4. |
| Database | Flexible Server, **General Purpose** (smallest), PostgreSQL 18, **private access** in the AKS VNet, built-in **PgBouncer on :6432** (transaction mode) | Built-in PgBouncer exists only on General Purpose and Memory Optimized, not Burstable. Private access keeps the database off the internet. |
| Database login | Phase 1–3: a password per service (`weather_agent`, `weather_bff`) in Key Vault. Phase 5: Entra auth with workload identity | Passwords need no code change. Entra needs a fresh token per connection: a password callback in two pools. |
| Model auth | **Workload identity from day one**: the agent gets an Entra token (`azure-identity`, scope `https://cognitiveservices.azure.com/.default`) and passes a token provider as `api_key` to `init_chat_model`. Its identity gets *Cognitive Services OpenAI User* on the Foundry account. kind keeps `MODEL_API_KEY` | The model is already in Azure, so there is no reason to copy its key into Key Vault. langchain-openai 1.8.5 (pinned) accepts a callable `api_key`; `azure-identity` 1.27.1 is already in the lock files through microsoft-opentelemetry and only becomes a direct, pinned dependency at that version. |
| Secrets | Key Vault + **Secrets Store CSI driver** add-on, synced to the Kubernetes Secrets the pods already use (`weather-agent-secrets`, `weather-bff-secrets`, `weather-telemetry`) | Deployments keep `envFrom: secretRef`. |
| Identity | **Workload identity**: one user-assigned managed identity per service account (`weather-agent`, `weather-bff`, `weather-mcp`, `db-setup`), federated with the AKS OIDC issuer | No credentials on nodes; one identity per service. |
| Images | `--attach-acr` (AcrPull for the kubelet identity) | `make push REGISTRY=<acr>.azurecr.io` already exists. |
| Infrastructure as code | **Bicep**: a new `infra/aks.bicep`, deployed by `make aks-up` into the same resource group, that references the existing Foundry account and Application Insights | Same tool as `infra/main.bicep`; kind users never need the cluster, so it stays a separate deployment. |
| Cluster size | One node pool of 2–3 nodes across zones for this reference setup (system and workloads together); a separate user pool only when needed | Keeps the fixed cost down; `az aks stop` and stopping the server when idle cut it further. |

## Azure resources (added to `rg-agent-starter-k8s`)

| Resource | Settings |
|---|---|
| VNet | subnets `aks` and `postgres` (delegated to `Microsoft.DBforPostgreSQL/flexibleServers`) |
| AKS | Standard tier, latest GA Kubernetes; one pool 2–3 nodes across zones; Azure CNI overlay; OIDC issuer + workload identity; add-on `azure-keyvault-secrets-provider`; `--enable-gateway-api --enable-app-routing-istio` (Azure CLI ≥ 2.86.0); `--attach-acr` |
| ACR | Basic |
| PostgreSQL Flexible Server | General Purpose (smallest), PostgreSQL 18, private access + private DNS zone linked to the VNet, `pgbouncer.enabled=true`, `pgbouncer.max_prepared_statements=200` |
| Key Vault | RBAC mode; secrets `pg-admin-password`, `weather-agent-database-url`, `weather-bff-database-url`, `appinsights-connection-string` (created by `make aks-up`, never written to disk) |
| Managed identities | `id-weather-agent`, `id-weather-bff`, `id-weather-mcp`, `id-db-setup`, each federated with `system:serviceaccount:weather:<name>` and *Key Vault Secrets User* on only the secrets it needs (role assignments per secret): `pg-admin-password` for `id-db-setup` alone. `id-weather-agent` also gets *Cognitive Services OpenAI User* on the Foundry account |

## Changes in this repository

1. **Take PostgreSQL out of the base.** Move `base/postgres/postgres.yaml` and `pgbouncer.yaml` into a Kustomize
   component, `deploy/k8s/components/in-cluster-postgres/`, used only by the kind overlay.
2. **Make `db-setup` work against any server.** Today it hardcodes `-h postgres` and runs in the `postgres`
   namespace, which won't exist on AKS. Changes:
   - host, port and `sslmode` from the environment (`PGHOST`, `PGPORT=5432` direct, not PgBouncer,
     `PGSSLMODE=require` on Azure);
   - move the Job to the `weather` namespace (the `postgres` namespace is then kind-only);
   - on Azure the admin is in `azure_pg_admin`, not a superuser. `CREATE DATABASE … OWNER <role>` needs the
     admin to be able to `SET ROLE` to that role, so add `GRANT <role> TO CURRENT_USER` after creating the role
     (*verify* on PostgreSQL 18; harmless on kind).
3. **Database TLS in the agent.** psycopg accepts `?sslmode=require`; asyncpg (the A2A task store through
   SQLAlchemy) rejects `sslmode`. In `agent/threads.py`, derive the asyncpg URL from the psycopg one
   (`sslmode=require` → `ssl=require`), with a unit test. Prepared statements: keep asyncpg's cache and rely on
   `pgbouncer.max_prepared_statements` as on kind (*verify* with `make smoke`; fallback
   `prepared_statement_cache_size=0` on the asyncpg URL).
4. **Model through workload identity.** If `MODEL_API_KEY` is empty and `AZURE_CLIENT_ID` is set (the workload
   identity webhook sets it), the agent builds a token provider from `azure-identity` and passes it as `api_key`.
   One small function in `agent/main.py` or `agent/agent.py`, with a unit test; `azure-identity==1.27.1` pinned in
   `agent/pyproject.toml` (same version as now in the lock file, no upgrade).
5. **SSE heartbeat in the BFF.** A comment line (`: ping`) every ~15 s while a turn streams. The Azure Load
   Balancer drops idle TCP flows after 4 minutes and a turn may stream for 5; with a heartbeat no idle timeout
   matters (load balancer, gateway, browser).
6. **`deploy/k8s/overlays/aks/`:**
   - `kustomization.yaml`: the base (without the PostgreSQL component); `images:` from `generated/`; ConfigMap
     patches: `MODEL_BASE_URL`, `PGHOST` for db-setup, `COOKIE_SECURE` (phase 4),
     `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` removed so traces carry the AKS resource attributes (*verify*);
   - `serviceaccounts.yaml`: `weather-agent`, `weather-bff`, `weather-mcp`, `db-setup`, each with
     `azure.workload.identity/client-id`; a patch giving every Deployment, CronJob and the Job its
     `serviceAccountName` and the pod label `azure.workload.identity/use: "true"`;
   - `secrets.yaml`: one `SecretProviderClass` per service with `secretObjects`, which syncs
     `weather-agent-secrets` (`DATABASE_URL`), `weather-bff-secrets` (`DATABASE_URL`), `weather-telemetry`
     (`APPLICATIONINSIGHTS_CONNECTION_STRING`) and `postgres-credentials` (db-setup);
   - a patch that **mounts the CSI volume in every pod** that uses one of those Secrets: the driver creates and
     updates a synced Secret only while a pod mounts the volume, so without the mount `envFrom` fails with
     `CreateContainerConfigError`;
   - `gateway.yaml`: `Gateway` (`gatewayClassName: approuting-istio`, listener HTTP :80, HTTPS :443 in phase 4)
     and an `HTTPRoute` `/` → `weather-bff:8080` with `timeouts.request: 330s` (above the 5-minute turn limit);
   - the BFF stays a ClusterIP Service; only the gateway is exposed.
7. **`scripts/aks-up.sh`** (like `azure-up.sh`): deploys `infra/aks.bicep`, creates the Key Vault secrets (random
   passwords, database URLs with `sslmode=require` on `<server>:6432`, the App Insights connection string)
   only if they don't exist yet, and gets the kube context (`az aks get-credentials`).
8. **`scripts/aks-config.sh`** (like `kind-config.sh`): writes the overlay's git-ignored `generated/` from the
   Bicep outputs: image tags, ACR name, Key Vault name, tenant id, identity client ids, server host. No secrets.
9. **Makefile:** `TARGET=kind|aks` instead of `CLUSTER` (kube context and overlay per target); `deploy`,
   `smoke`, `stress`, `chat`, `cleanup`, `logs`, `status` work for both; new `aks-up` and `aks-down` (deletes only
   the AKS resources, keeps Foundry and Application Insights). `make push` already logs in to ACR and refuses
   dirty tags.
10. **Docs:** README section *Moving to AKS* becomes *Running on AKS*; the how-it-works page's components diagram
   gets the gateway and the Flexible Server.

## Phases, each with a check

| Phase | Work | Done when |
|---|---|---|
| 1. Refactor, still on kind | Changes 1–5: PostgreSQL component, portable db-setup, asyncpg TLS, model token provider, SSE heartbeat | `make check` and `make smoke` on kind pass; no Azure cost yet |
| 2. Infrastructure | `infra/aks.bicep`, `scripts/aks-up.sh`, `make aks-up` | `kubectl get gatewayclass approuting-istio` is accepted; `psql` from a debug pod reaches `:6432` over TLS |
| 3. Deploy | Changes 6, 8, 9: overlay, `make push REGISTRY=<acr>.azurecr.io`, `make deploy TARGET=aks` (db-setup runs first) | `make smoke TARGET=aks` prints `OK` with turns on both agent replicas; the UI opens on `http://<gateway IP>/` and `/how`; a long turn (> 4 min) isn't cut off; traces in Application Insights with AKS attributes |
| 4. DNS + HTTPS | DNS name (Azure DNS zone or a label on the public IP), certificate in Key Vault, HTTPS listener, HTTP → HTTPS redirect, `COOKIE_SECURE=true` | `https://<name>/` works; the cookie has `Secure` |
| 5. Hardening | Entra auth to PostgreSQL (password callback in both pools); `disableLocalAuth: true` on Foundry (kind then needs another way to reach the model, see open questions); telemetry exporter with Entra auth; NetworkPolicies; Container Insights | Key Vault holds only `pg-admin-password` and the App Insights connection string; smoke, stress and cleanup still pass |

## Cost (rough, per month, Sweden Central, always on)

| Item | Estimate |
|---|---|
| 3 × D4s-class nodes | largest item |
| PostgreSQL Flexible Server, General Purpose, smallest (2 vCores) | second largest |
| AKS Standard tier (uptime SLA) | fixed fee per cluster; the Free tier works for a demo |
| ACR Basic, public IP, Key Vault, Log Analytics ingestion | small |

Get exact numbers from the Azure pricing calculator before phase 2. Stop the cluster (`az aks stop`) and the
server (`az postgres flexible-server stop`, at most 7 days) when nobody uses them.

## Pitfalls to remember

- **ingress-nginx is out of support** (upstream ended March 2026, Azure November 2026): don't use the add-on's
  NGINX Ingress for new work.
- **App routing Gateway API and the Istio service mesh add-on can't both be on.** Fine: no mesh here.
- **No request size limits or rate limiting** in this Gateway implementation. The BFF already enforces 64 KiB
  bodies and its input bounds.
- **CSI-synced Secrets exist only while a pod mounts the volume** (see change 6). A CronJob that mounts nothing
  would find no Secret between runs if no Deployment mounts it either.
- **Long streams:** Azure Load Balancer idle timeout is 4 minutes (TCP); the SSE heartbeat makes it irrelevant.
- **PgBouncer tier:** Burstable servers have no built-in PgBouncer.
- **The admin on Flexible Server isn't a superuser** (see change 2).
- **Private server:** only reachable from the VNet, so db-setup runs in the cluster, and `psql` from a laptop
  needs a debug pod.
- **Entra tokens expire** (5–60 minutes): the model token provider must fetch per call (azure-identity caches);
  with Entra auth to PostgreSQL every new connection needs a fresh token.
- **Region:** keep AKS and the database in the same region as the Foundry account (Sweden Central).
- **Retention** (`RETENTION_DAYS`, `PENDING_RETENTION_DAYS`) and the nightly CronJobs carry over unchanged;
  their schedule is UTC.

## Open questions

Defaults in *italics* are what this plan assumes until answered.

1. Region: *Sweden Central, next to the Foundry account.*
2. Exposure: *public internet* (anonymous chats, as on kind), or internal only (internal load balancer on the
   Gateway)?
3. DNS for phase 4: an existing domain / Azure DNS zone, or *a DNS label on the public IP*?
4. Budget: *one pool of 2–3 nodes, General Purpose PostgreSQL, stopped when idle* — acceptable?
5. After `disableLocalAuth` in phase 5, kind can't use the API key anymore: keep local auth on for kind, or have
   kind use the developer's `az login` token (`DefaultAzureCredential`)?

## Sources

- [Ingress in AKS, options and the ingress-nginx retirement](https://learn.microsoft.com/azure/aks/concepts-network-ingress)
- [Application routing add-on with the Gateway API](https://learn.microsoft.com/azure/aks/app-routing-gateway-api)
- [Migrating from the add-on's NGINX Ingress to the Gateway API](https://learn.microsoft.com/azure/aks/app-routing-nginx-to-gateway-api-migration)
- [PgBouncer in Azure Database for PostgreSQL Flexible Server](https://learn.microsoft.com/azure/postgresql/connectivity/concepts-pgbouncer)
- [Microsoft Entra authentication for PostgreSQL Flexible Server](https://learn.microsoft.com/azure/postgresql/security/security-entra-concepts)
- [Key Vault provider for the Secrets Store CSI driver](https://learn.microsoft.com/azure/aks/csi-secrets-store-driver) and [access with workload identity](https://learn.microsoft.com/azure/aks/csi-secrets-store-identity-access)
- [Workload identity on AKS](https://learn.microsoft.com/azure/aks/workload-identity-overview)
