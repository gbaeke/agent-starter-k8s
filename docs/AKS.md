# The weather agent on AKS, through Azure AI Gateway

Status: **built and verified** on 2026-12-18 (AKS side in West Europe, Foundry in Sweden Central, Kubernetes
1.36.6). This document describes what
runs, why it is built this way, how to bring it up and tear it down, what was verified, and the gaps that are
still open. The README has the short version ("On AKS, through AI Gateway").

The deployment is deliberately **cheap**: one node, PostgreSQL still in the cluster, secrets generated on the
laptop as for kind. What it adds over kind is the path to the model and the tools: **the agent reaches both only
through Azure AI Gateway**, signed in with workload identity, and network policies enforce who may talk to whom.
The fuller production plan (Flexible Server, Key Vault, more nodes) is under [Next steps](#next-steps).

## Contents

- [Architecture](#architecture)
- [Azure resources](#azure-resources)
- [The cluster](#the-cluster)
- [AI Gateway](#ai-gateway)
- [Identity: the agent's workload identity](#identity-the-agents-workload-identity)
- [Publishing the MCP server and the web UI](#publishing-the-mcp-server-and-the-web-ui)
- [Only through the gateway: how it is enforced](#only-through-the-gateway-how-it-is-enforced)
- [Network policies](#network-policies)
- [Code changes](#code-changes)
- [Configuration](#configuration)
- [Files](#files)
- [Bring it up, use it, tear it down](#bring-it-up-use-it-tear-it-down)
- [What was verified](#what-was-verified)
- [Monitoring](#monitoring)
- [Known gaps](#known-gaps)
- [Problems hit while building it](#problems-hit-while-building-it)
- [Cost](#cost)
- [Next steps](#next-steps)
- [Sources](#sources)

## Architecture

```
                     ┌──────────────────────────────── AKS (one node) ───────────────────────────────┐
browser ──HTTPS──▶ web-ingress ──▶ weather-bff ×2 ──A2A──▶ weather-agent ×2 ──────┐                   │
  (Let's Encrypt,   (Gateway API)        │                      │                  │                   │
   Azure DNS label)                      └──── PgBouncer ◀──────┘                  │                   │
                     │                     (namespace postgres: PostgreSQL 18)     │                   │
                     │                                                             │ Entra token       │
                     │      mcp-ingress ──▶ weather-mcp ×2 ──▶ Open-Meteo          │ (workload         │
                     │           ▲                                                 │  identity)        │
                     └───────────┼─────────────────────────────────────────────────┼───────────────────┘
                                 │ X-Api-Key                                       ▼
                                 └─────────────────────── Azure AI Gateway ──managed identity──▶ Foundry: gpt-6-luna
                                                          (models + MCP tools)
                          all three services, and the gateway ──telemetry──▶ Application Insights
```

One chat turn:

1. The browser posts to the BFF over HTTPS (`web-ingress`); the BFF calls the agent over A2A inside the cluster.
2. The agent asks the model for the next step: `POST https://<gateway>/default/models/openai/v1/responses`
   (Responses API, streamed, `store=false`) with `model: weather-chat` and an Entra token in `Authorization`.
3. The gateway resolves the alias `weather-chat` to the Foundry deployment `gpt-6-luna` and calls Foundry with
   its own managed identity.
4. When the model asks for the weather (and the user approves), the agent calls
   `https://<gateway>/default/toolservers/weather/mcp`, same token. The gateway calls the MCP server at
   `https://<mcp name>/mcp` with the MCP server's API key in `X-Api-Key`; the MCP server calls Open-Meteo.
5. The answer streams back the same way.

The agent's tool list comes from the gateway too (`tools/list` at startup), so the agent never knows where the
MCP server runs.

## Azure resources

Two resource groups. The first exists already for kind (`make azure-up`); the second is created by
`make aks-up` and deleted by `make aks-down`.

| Resource group | Resource | Name (pattern) | What for |
|---|---|---|---|
| `rg-agent-starter-k8s` | Foundry account (`AIServices`) + project | `fdy-weather-<suffix>`, `proj-weather` | the model deployment `gpt-6-luna` (GlobalStandard, 50K tokens/min). Unchanged by the AKS work |
| | Application Insights + Log Analytics | `appi-weather-<suffix>`, `log-weather-<suffix>` | the services' telemetry (as on kind) and, new, the gateway's telemetry. **OTLP ingestion turned on** for the gateway (see [Monitoring](#monitoring)) |
| `ai_appi-weather-…_managed` | data collection endpoint + rule, Azure Monitor workspace | `managed-appi-weather-<suffix>-dce/-dcr/-amw` | created by Azure when OTLP ingestion is turned on: the OTLP endpoints, and the Prometheus store for the gateway's metrics |
| `rg-agent-starter-aks` | AKS | `aks-weather` | the cluster |
| | Container registry (Basic) | `acrweather<hash>` | the images, pulled by the cluster (`--attach-acr`) |
| | AI Gateway | `aigw-weather-<hash>` | `Microsoft.ApiManagement/aigateways`, SKU Standard, system-assigned identity |
| | User-assigned identity | `id-weather-agent` | the agent's identity (workload identity) |
| (node resource group) | load balancer, two public IPs with DNS labels, VM scale set, disks | `MC_rg-agent-starter-aks_…` | managed by AKS |

`<hash>` is the first 8 characters of `sha1(<subscription id>/<resource group>)`, so names are stable per
subscription and resource group, and running `make aks-up` again finds the same resources.

**Role assignments**

| Who | Role | On | Why |
|---|---|---|---|
| `id-weather-agent` | AI Gateway User | the gateway | call its models and tools (runtime access) |
| the gateway's system identity | Foundry User | the Foundry account | call the model (granted by the model import) |
| the gateway's system identity | Monitoring Metrics Publisher | the data collection rule | send its telemetry over OTLP |
| the cluster's kubelet identity | AcrPull | the registry | pull images (`--attach-acr`) |

## The cluster

Created by `scripts/aks-up.sh` with the Azure CLI (2.90.0):

| Setting | Value | Why |
|---|---|---|
| Tier | Free | no uptime SLA needed for a demo; no fixed fee |
| Nodes | 1 × `Standard_B4ms` (4 vCPU, 16 GiB, burstable), Azure Linux 3.0 | cheapest that fits everything; Basv2 had no quota in the subscription (see [Problems](#problems-hit-while-building-it)). `NODE_SIZE=` overrides |
| Kubernetes | 1.36.6 (the region's default at creation) | |
| Network | Azure CNI Overlay, **Cilium** data plane, pod CIDR `10.244.0.0/16` | Cilium enforces NetworkPolicies and CiliumNetworkPolicies |
| Advanced Container Networking Services | on, **security only** (`--enable-acns --disable-acns-observability`) | FQDN rules in network policies; observability left off to save resources |
| Identity | OIDC issuer + workload identity | the agent's Entra sign-in |
| Ingress | managed Gateway API CRDs + application routing, Istio implementation (`--enable-gateway-api --enable-app-routing-istio`), GatewayClass `approuting-istio`, istiod 1.31 | Microsoft's supported ingress; the add-on's NGINX lost support in November 2026 |
| SSH | none (`--no-ssh-key`) | |
| Registry | `--attach-acr` | AcrPull for the kubelet |
| cert-manager | v1.22.0 (Helm, `oci://quay.io/jetstack/charts/cert-manager`), CRDs on, **Gateway API support on** (`config.enableGatewayAPI=true`) | Let's Encrypt certificates for Gateway listeners |

What runs (about 35 pods on the node):

| Namespace | Pods |
|---|---|
| `weather` | `weather-bff` ×2, `weather-agent` ×2, `weather-mcp` ×2, the cleanup CronJobs (nightly) |
| `postgres` | `postgres-0` (StatefulSet, 2 GiB `managed-csi` disk), `pgbouncer`, the `db-setup` Job |
| `mcp-ingress` | the Gateway `mcp`'s Envoy pods ×2 (HPA min 2, PDB) |
| `web-ingress` | the Gateway `web`'s Envoy pods ×2 |
| `aks-istio-system` | istiod ×2 |
| `cert-manager` | controller, webhook, cainjector |
| `kube-system` | Cilium, the ACNS security agent, CoreDNS, CSI drivers, metrics server, workload identity webhook, … |

One node means no high availability: the replicas, PDBs and topology spread constraints of the base manifests
still apply (`ScheduleAnyway`), but a node upgrade or failure takes everything down for a few minutes.

## AI Gateway

**Which product.** The dedicated **AI Gateway** (`Microsoft.ApiManagement/aigateways`, managed with the
`az aigateway` CLI extension 1.0.0b34 and the portal at `https://ai.gateway.azure.com`), not API Management's
AI gateway features and not the deprecated API Management `AIGateway` SKU (`Microsoft.ApiManagement/service`,
retired 15 January 2027). SKU Standard, public network access, public routing to backends.

**Price.** The first 10,000 requests are free (one chat turn is 3–5 gateway requests: model calls plus a tool
call). Model tokens are billed by Foundry as before.

### Models

| Item | Value |
|---|---|
| Model provider | the Foundry account (`az aigateway model-provider create --foundry-resource-id … --import-models true`): registers every deployment and grants the gateway's identity Foundry User |
| Registered model | `gpt-6-luna` (endpoints `/openai/v1/chat/completions` and `/openai/v1/responses`) |
| Alias (what callers send as `model`) | `weather-chat` → `gpt-6-luna` (`az aigateway model-alias create … --routing-name weather-chat`) |
| Endpoint the agent uses | `https://<gateway host>/default/models/openai/v1` (OpenAI SDK base URL), Responses API |

The gateway routes on **aliases**. A model without an alias answers `404 Resource not found`, even though it is
registered and its endpoints are listed (see [Problems](#problems-hit-while-building-it)). The alias also
decouples the agent from the deployment: point `weather-chat` at another model and the agent doesn't change.

Verified through the gateway before the agent used it: a streamed Responses call with `store=false` and
`include: ["reasoning.encrypted_content"]` (what the agent sends) returns `200` and the full event stream up to
`response.completed`.

### The MCP server

Registered by `scripts/aks-gateway-mcp.sh` (run by `make aks-deploy`, after the MCP server has its certificate):

| Item | Value |
|---|---|
| Tool server name | `weather` |
| Source | kind `mcp`, namespace `weather`, `required: true`, transport streamable HTTP, URL `https://<mcp name>/mcp` |
| Backend credential | `{"type": "header", "headers": {"X-Api-Key": ["<MCP_API_KEY>"]}}` (the key from the overlay's generated secret) |
| Endpoint the agent uses | `https://<gateway host>/default/toolservers/weather/mcp` |
| Tool names as published | `<namespace>_<tool>`: `weather_get_weather` |

Running the script again updates the source (`az aigateway mcp update --endpoints @file`), so a new key or a
new host name takes effect. The key is written to a temporary file (mode 600) for the call, not to the command
line.

### Runtime access

Callers authenticate with `Authorization: Bearer <token>`: either an Entra token for the resource
`https://ai.gateway.azure.com` (scope `https://ai.gateway.azure.com/.default` for a workload) from an identity
with *AI Gateway User* (or *Models User* / *Tools User*), or a gateway runtime API key. The agent uses Entra. The
gateway has only its built-in `master` key; no runtime key was created for the agent. (During the build two
temporary keys were created for curl tests and deleted right after.)

### Telemetry

See [Monitoring](#monitoring).

## Identity: the agent's workload identity

`id-weather-agent` is a **user-assigned managed identity** used through **AKS workload identity** (not the
deprecated AAD Pod Identity):

1. The agent runs as the Kubernetes service account `weather/weather-agent`
   (`deploy/k8s/overlays/aks/workload-identity.yaml`), annotated with the identity's client ID; the agent's pods
   have the label `azure.workload.identity/use: "true"`.
2. The workload identity webhook injects `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_FEDERATED_TOKEN_FILE` and
   a projected service account token signed by the cluster's OIDC issuer.
3. The identity has a federated credential for exactly that issuer and the subject
   `system:serviceaccount:weather:weather-agent` (audience `api://AzureADTokenExchange`).
4. In the agent, `DefaultAzureCredential` (its `WorkloadIdentityCredential`) exchanges the Kubernetes token
   for an Entra token for `https://ai.gateway.azure.com/.default`.
5. The identity's only role is *AI Gateway User* on the gateway. It has no access to Foundry, the MCP server or
   anything else.

Both agent replicas share the identity, so the gateway sees one caller (its dashboard shows it as a service
principal with the identity's object ID). The BFF, the MCP server and the jobs have no Azure identity.

## Publishing the MCP server and the web UI

AI Gateway runs outside the cluster, so the MCP server must have a public HTTPS endpoint. The web UI got its own
the same way.

**How (the easiest way to a TLS name on AKS):**

- **Gateway API** with the application routing add-on: a `Gateway` with `gatewayClassName: approuting-istio`
  gets an Envoy Deployment (HPA min 2, PDB) and a `LoadBalancer` Service with a public IP.
- **An Azure DNS label** on that IP, set through `spec.infrastructure.annotations`
  (`service.beta.kubernetes.io/azure-dns-label-name`), which Istio copies to the Service. The name is then
  `<label>.<region>.cloudapp.azure.com`: no domain and no DNS zone needed.
- **cert-manager** with a Let's Encrypt `Issuer` per namespace and the Gateway annotation
  `cert-manager.io/issuer: letsencrypt`: cert-manager creates the `Certificate` for the HTTPS listener
  (`hostname` + `certificateRefs`) and solves the HTTP-01 challenge with its own `HTTPRoute` on the Gateway's
  port-80 listener. Certificates are valid for 90 days and renewed by cert-manager.

An Azure DNS label belongs to one public IP, so **each name needs its own Gateway** (two public IPs):

| | MCP server | Web UI |
|---|---|---|
| Manifest | `deploy/k8s/overlays/aks/mcp-ingress.yaml` | `deploy/k8s/overlays/aks/web-ingress.yaml` |
| Namespace | `mcp-ingress` | `web-ingress` |
| Name | `weather-mcp-<hash>.westeurope.cloudapp.azure.com` | `weather-<hash>.westeurope.cloudapp.azure.com` |
| Listeners | `http` :80 (only cert-manager's challenge route may attach: `from: Same`), `https` :443 (routes only from namespace `weather`) | the same |
| HTTPRoute | `weather/weather-mcp`: only path `/mcp` (exact), request timeout 120 s | `weather/weather-bff`: everything, no request timeout (answers stream over SSE) |
| Certificate | `mcp-ingress/mcp-tls` | `web-ingress/web-tls` |

On AKS the BFF sets its cookie with `Secure` (`COOKIE_SECURE=true`), since it is served over HTTPS.

**The web UI has no sign-in** (an anonymous cookie per browser, see the README's "Whose chats"). Anyone with the
URL can chat and so spend model tokens. That's accepted for a short-lived demo; before anything longer, add Entra
sign-in to the BFF or restrict the Service's source ranges.

The `mcp-approuting-istio` Service also exposes the Istio status port 15021 (health); the Gateway's routes only
serve what is listed above. A request to the MCP name with any other path returns 404.

## Only through the gateway: how it is enforced

| Path | Enforced by | Result |
|---|---|---|
| Anyone → MCP server over the internet | the MCP server requires `X-Api-Key` = `MCP_API_KEY` (`mcp-weather/access.py`); only the gateway has the key | `401` without the key (verified with curl) |
| Anyone → the gateway's MCP endpoint | Entra token or runtime key required | `401` without (verified) |
| Agent → MCP server directly | CiliumNetworkPolicy (agent egress has no rule to `weather-mcp`) | connection times out (verified) |
| Agent → Foundry directly | CiliumNetworkPolicy (FQDN rules allow only the gateway host and Entra) | connection times out (verified). The agent has no Foundry key either |
| Agent → the internet | only the gateway host, `login.microsoftonline.com` and Application Insights | everything else times out |
| BFF → anything but the agent | CiliumNetworkPolicy | times out (verified: MCP, gateway, Open-Meteo) |
| MCP server → anything but Open-Meteo | CiliumNetworkPolicy | times out (verified: agent, gateway) |

**Why not an IP allowlist on the MCP ingress?** AI Gateway's outbound IP addresses aren't published (no
resource property, no service tag documented), so the MCP server's load balancer can't be limited to them.
The API key does that job instead. The stronger option, for later, is the gateway's **outbound VNet
integration** (`az aigateway network update --subnet`, a subnet delegated to `Microsoft.App/environments`, /27
or larger) with the MCP server on an internal load balancer: then the MCP server has no public endpoint at all.
Whether the gateway can reach an internal load balancer and use private DNS that way isn't documented; test it
first.

**Not enforced: Foundry's API key.** The Foundry account still accepts its key (`disableLocalAuth: false`),
because kind uses it. Nothing in the AKS cluster has the key, but a client that holds it can call the model
without the gateway. To close this: turn off local auth and let kind use the developer's `az login` token, or
give kind its own Foundry account.

## Network policies

`deploy/k8s/overlays/aks/network-policies.yaml`, namespace `weather` only:

- `default-deny` (Kubernetes NetworkPolicy): no ingress and no egress for any pod unless allowed below.
- CiliumNetworkPolicies that allow:

| Policy | Pods | Ingress from | Egress to |
|---|---|---|---|
| `dns` | all | | kube-dns :53, through Cilium's DNS proxy (`dns: matchPattern "*"`): that's how the FQDN rules learn addresses |
| `telemetry` | bff, agent, mcp | | `*.in.applicationinsights.azure.com`, `*.livediagnostics.monitor.azure.com`, `dc.services.visualstudio.com` (the exporter's statsbeat) :443 |
| `database` | bff, agent, both cleanup jobs | | PgBouncer (`postgres` namespace) :6432 |
| `bff` | bff, bff-cleanup | `web-ingress` namespace :8080 | agent :8000 |
| `cli` | `run in (smoke, stress, chat)` (the pods of `make smoke/stress/chat`) | | agent :8000 |
| `agent` | agent | bff, bff-cleanup, the CLI pods :8000 | the gateway host (exact name, patched in by `aks-config.sh`), `login.microsoftonline.com` :443 |
| `mcp` | mcp | `mcp-ingress` namespace :8001 | `geocoding-api.open-meteo.com`, `api.open-meteo.com` :443 |

Kubelet probes come from the node and Cilium allows them regardless. The `postgres`, ingress and system
namespaces have no policies (not asked for; PgBouncer accepting only the weather services is in
[Next steps](#next-steps)).

The FQDN rules (`toFQDNs`) need **Advanced Container Networking Services**, a paid add-on. Without it, the same
intent can only be expressed as "any internet address on 443", which wouldn't stop the agent from calling
Foundry directly.

## Code changes

All in the PR `aks-ai-gateway` (kind behaves exactly as before; every change is off unless its environment
variable is set).

**`agent/gateway.py`** (new)
- `EntraToken`: one `DefaultAzureCredential` per process; the token is reused until 5 minutes before it
  expires, behind an `asyncio.Lock`; closed on shutdown.
- `BearerAuth`: an `httpx2.Auth` (FastMCP's HTTP client) that puts a fresh token on every MCP request.
- `strip_prefix`: renames the LangChain tools from the gateway's `weather_get_weather` to `get_weather`. The MCP
  call itself still goes out under the gateway's name, which the tool keeps (`langchain.mcp` captures the MCP
  tool's name in the call). So the agent's config, approvals (`approve_tools`), progress texts and the UI stay
  unchanged.

**`agent/agent.py`, `agent/main.py`**
- `Access` (model settings, optional token, tool prefix) instead of `ModelSettings` alone.
- The model's `api_key` is the key on kind, or the token's async `get` on AKS (langchain-openai accepts an
  async callable and asks for a token before each request).
- The MCP client is a `fastmcp.Client(url, auth=BearerAuth(...))` passed to `MCPAdapter`; on kind `auth=None`.
- Settings: `MODEL_API_KEY` is optional now; `GATEWAY_TOKEN_SCOPE` and `MCP_TOOL_PREFIX` are new; one of the
  key or the scope is required (`ConfigError` otherwise).
- New direct dependencies, pinned at the versions already in the lock file (no upgrades): `fastmcp==4.2.9`,
  `httpx2==2.16.2`, `azure-identity==1.27.1`.
- Tests: `agent/tests/test_gateway.py` (prefix stripping, settings validation, token reuse and the bearer
  header).

**`mcp-weather/access.py`** (new), `server.py`
- `RequireApiKey`: plain ASGI middleware (not `BaseHTTPMiddleware`, which can interfere with streamed
  responses); compares `X-Api-Key` with `hmac.compare_digest`; `/healthz` stays open for the kubelet; answers
  `401` with the repo's error body.
- On only when `MCP_API_KEY` is set. Logs `starting gateway_only=<bool>` (never the key).
- Test in `mcp-weather/tests/test_server.py`.

## Configuration

What the AKS overlay sets, on top of the base:

| Where | Variable | Value |
|---|---|---|
| `weather-agent-config` (generated) | `MODEL` | `openai:weather-chat` |
| | `MODEL_BASE_URL` | `https://<gateway host>/default/models/openai/v1` |
| | `MCP_URL` | `https://<gateway host>/default/toolservers/weather/mcp` |
| | `MCP_TOOL_PREFIX` | `weather_` |
| | `GATEWAY_TOKEN_SCOPE` | `https://ai.gateway.azure.com/.default` |
| `weather-agent-secrets` (generated) | `DATABASE_URL` | PgBouncer URL; **no `MODEL_API_KEY`** |
| `weather-mcp-secrets` (generated) | `MCP_API_KEY` | random, created once, also the gateway's backend credential |
| `weather-bff-config` (patch) | `COOKIE_SECURE` | `true` |
| ServiceAccount `weather-agent` (generated patch) | annotation `azure.workload.identity/client-id` | the identity's client ID |

Generated files live in `deploy/k8s/overlays/aks/generated/` and `infra/aks.env`, both git-ignored, both mode 600.
Passwords and the MCP key are created once and kept, like on kind (the PostgreSQL volume remembers the
passwords).

## Files

| File | What |
|---|---|
| `scripts/aks-up.sh` | creates or completes everything in Azure and installs cert-manager; idempotent; writes `infra/aks.env` |
| `scripts/aks-config.sh` | writes the overlay's `generated/` (secrets, host names, identity, gateway host, image tags) |
| `scripts/aks-gateway-mcp.sh` | registers or updates the MCP server in the gateway |
| `deploy/k8s/overlays/aks/kustomization.yaml` | base + the files below; patches for workload identity, `MCP_API_KEY`, `COOKIE_SECURE` |
| `deploy/k8s/overlays/aks/workload-identity.yaml` | the agent's service account |
| `deploy/k8s/overlays/aks/mcp-ingress.yaml` | namespace, Issuer, Gateway, HTTPRoute for the MCP server |
| `deploy/k8s/overlays/aks/web-ingress.yaml` | the same for the web UI |
| `deploy/k8s/overlays/aks/network-policies.yaml` | default deny + the allows above |
| `agent/gateway.py`, `mcp-weather/access.py` | see [Code changes](#code-changes) |
| `Makefile` | `aks-up`, `aks-deploy`, `aks-ui`, `aks-down`; `TARGET=aks` for `smoke`, `stress`, `chat`, `cleanup`, `logs`, `status` |

## Bring it up, use it, tear it down

Prerequisites: Azure CLI ≥ 2.86 with the `aigateway` extension
(`curl -fsSL https://aka.ms/aigateway-cli-install | sh`), kubectl, Helm, Docker, `az login` with Owner (or
Contributor + User Access Administrator) on the subscription.

```sh
make azure-up             # once: Foundry + Application Insights (also needed for kind)
make aks-up               # ~15 min the first time: AKS, ACR, AI Gateway (+ alias, role, telemetry), cert-manager
git commit …              # make push refuses a dirty tree: an image tag names a commit
make aks-deploy           # build, scan, push to ACR; deploy; wait for db-setup, MCP + BFF, both certificates;
                          # register the MCP server in the gateway; restart the agent (it reads its tools at startup)
make smoke TARGET=aks     # end-to-end test in the cluster
make aks-ui               # prints the web UI's URL
make stress TARGET=aks CONCURRENCY=3 CONVERSATIONS=15   # load; mind the model's rate limit (below)
make aks-down             # deletes rg-agent-starter-aks (asks first); Foundry and App Insights stay
```

Notes:
- **The agent must start after the MCP server is registered.** It lists its tools once, at startup, through
  the gateway; before the registration the gateway has no `weather` tool server and the agent keeps retrying
  (up to ~2 minutes, then the pod restarts). `make aks-deploy` restarts it at the end for that reason.
- **Untracked files make the tag dirty.** `scripts/version.sh` counts untracked files (e.g. an editor's
  `.vscode/`). If nothing tracked changed, pass the commit's tag: `make aks-deploy VERSION=$(git rev-parse --short=7 HEAD)`.
- `make aks-down` doesn't undo the OTLP ingestion on Application Insights or the managed resource group it
  created; both are harmless and shared with future gateways. Delete the managed group's resources with the
  component if you no longer want them.

## What was verified

On the live cluster, 2026-12-18:

| Check | Result |
|---|---|
| `make check` (ruff, pyright, pytest for every package) | pass |
| `make scan` (Semgrep, Trivy on code, dependencies, manifests, images) | pass |
| `make smoke TARGET=aks` | `OK`: approval asked for `get_weather`, tool ran through the gateway, answer streamed, follow-up remembered; turns on both agent replicas |
| `make stress TARGET=aks CONCURRENCY=5 CONVERSATIONS=20` | 20/20, p50 1.9 s, p95 2.7 s per turn |
| `make stress TARGET=aks CONCURRENCY=3 CONVERSATIONS=15` ×3 | 45/45 |
| `make stress … CONCURRENCY=8 CONVERSATIONS=40` ×3 | mostly failed: Foundry `rate_limit_exceeded` (see [Known gaps](#known-gaps)) |
| MCP name over HTTPS without key | `401`, valid Let's Encrypt certificate |
| Web UI over HTTPS | `200`, valid certificate |
| Gateway MCP endpoint without token | `401` |
| Network policies (connections from inside the pods) | agent: only gateway + PgBouncer open; BFF: only agent; MCP: only Open-Meteo |
| Agent logs | `DefaultAzureCredential acquired a token from WorkloadIdentityCredential`; `entra sign-in scope=https://ai.gateway.azure.com/.default` |
| Gateway Monitoring page | model calls, tool calls, caller identity `id-weather-agent` |

## Monitoring

**The services** (BFF, agent, MCP server) send telemetry to Application Insights exactly as on kind (the
Microsoft OpenTelemetry distro, connection string in `weather-telemetry`).

**The gateway** sends its own telemetry, set up by `scripts/aks-up.sh`:

1. **OTLP ingestion on the Application Insights component**
   (`properties.AzureMonitorWorkspaceIngestionMode=Enabled`). Azure creates a data collection endpoint and rule
   and an Azure Monitor workspace in a managed resource group, and the component then exposes
   `OTLPTracesEndpoint`, `OTLPLogsEndpoint`, `OTLPMetricsEndpoint` and `DataCollectionRuleResourceId` (a few
   minutes after the change; the script waits for them).
2. **Monitoring Metrics Publisher** for the gateway's system identity on that data collection rule.
3. **An OpenTelemetry exporter** on the gateway, named `appinsights`, with **all three** endpoints (the
   dashboard needs metrics, logs and traces) and `credentials.managedIdentity.resource = https://monitor.azure.com`.
   Payload capture is on (prompts, completions, tool arguments and results), matching
   `TELEMETRY_RECORD_CONTENT=true` in the services; think twice in production.
4. **Caller claims** on the telemetry: `tid`, `oid` (logs, traces, metrics), `appid`, `azp` (logs, traces), so
   the dashboard can show caller identities. (`appid` doesn't appear in these tokens; `azp` does.)

**Don't use the `ApplicationInsights` exporter kind** (`--kind ApplicationInsights` with a connection string).
It is the legacy exporter; the portal says it "no longer activates OTLP signals", and the dashboard stays at
"Enable all telemetry signals". This was the first, wrong, setup here.

**Where the data lands:**

| Signal | Where | Query |
|---|---|---|
| Traces | Log Analytics workspace, table `OTelSpans` (`ServiceName == "apim-gateway"`) | KQL in the workspace (not the App Insights Logs blade) |
| Logs (one per request) | same workspace, table `OTelLogs` | KQL |
| Metrics (`azure.ai_gateway.client.token.usage`, `…token.cost`, `…routing.attempts`, `…routing.affinity.requests`) | the Azure Monitor workspace (managed Prometheus) | PromQL on its query endpoint; needs a data-plane role such as Monitoring Data Reader (Owner has no data actions) |

Useful queries (the AI Gateway monitoring lab, `Azure/aigateway` `labs/13-monitoring/infra/queries.kql`, has
more):

```kusto
// Tool calls by tool server and tool (the correct counts; compare with the dashboard, see Known gaps)
OTelSpans
| where TimeGenerated > ago(24h)
| where Kind == "Server" and tostring(Attributes["mcp.method.name"]) == "tools/call"
| summarize Calls = count(), Failed = countif(StatusCode == "Error")
    by ToolServer = tostring(Attributes["azure.ai_gateway.mcp.tool_server.name"]),
       Tool = tostring(Attributes["gen_ai.tool.name"])
```

```kusto
// Gateway requests by route and status
OTelSpans
| where TimeGenerated > ago(24h) and Kind == "Server" and isnotempty(Attributes["http.route"])
| summarize count() by Route = tostring(Attributes["http.route"]),
    Status = toint(Attributes["http.response.status_code"])
```

**One trace end to end.** The agent sends a W3C `traceparent` header with every gateway request (its HTTP
client is instrumented), so the gateway's spans continue the agent's trace: browser request → BFF → agent →
gateway → Foundry or MCP server → Open-Meteo. The MCP Python SDK (`mcp` 2.3.0) also puts the trace context in
each MCP request's `params._meta` (MCP SEP-414); the gateway parents its `tools/call` span on that, i.e. on the
agent's `MCP send tools/call` span.

## Known gaps

1. **The dashboard shows most tool calls as "Unidentified tool server".** After 93 tool calls: 14 under
   `weather`, 79 unidentified, all from the same caller, same tool, same route; the status chart mixes "200 OK"
   and "Unknown status". The data is complete: every `tools/call` span and every request log carries
   `azure.ai_gateway.mcp.tool_server.name = weather`. The split isn't explained by span parenting either (all
   93 tool-call spans have the agent's span as parent, including the 14 attributed ones), nor by FastMCP's
   telemetry (turning it off changed nothing). It looks like a dashboard bug; to report to the AI Gateway team
   with the KQL above as evidence. Use KQL for correct numbers.
2. **No token usage or cost for the agent's model calls.** The gateway emits `azure.ai_gateway.client.token.usage`
   only for non-streamed calls: a non-streamed test call through `weather-chat` produced it (19 tokens), the
   agent's hundreds of **streamed** Responses calls produced none. Oddly, the gateway does emit a priced
   `token.cost` for the streamed calls (`price_missing: false`), so it knows their tokens. The dashboard's Models
   tab builds tokens and cost on `token.usage`, so it shows the agent's calls but no tokens or cost. Also a
   gateway issue to report. Not worked around: turning off streaming would make the web UI show answers all at
   once.
3. **The model's rate limit is low.** `gpt-6-luna` has 50K tokens per minute. 8 concurrent conversations made
   Foundry answer `rate_limit_exceeded`; the gateway passes it to the agent as `503`, and the user sees "The
   language model returned an error. Please try again." For more load: raise the deployment's capacity, add a
   second deployment behind the alias (priority/weight routing), or set a token limit on the gateway so it
   pushes back with `429` first.
4. **The first MCP request of each tool call returns 400**, after which the client continues and the call
   succeeds (visible in the gateway's spans as a `POST /default/toolservers/weather/mcp` with status 400). Not
   investigated; likely protocol-version negotiation between the MCP client and the gateway.
5. **Foundry's API key still works** (see [Only through the gateway](#only-through-the-gateway-how-it-is-enforced)).
6. **The web UI is public and has no sign-in.**
7. **Single node, no SLA**: upgrades and node failures take the app down.
8. **Turns longer than 4 minutes** may be cut off on the web UI's path: Azure Load Balancer drops idle TCP flows
   after 4 minutes, and the BFF's SSE stream has no heartbeat yet (planned, see Next steps).
9. **No estimated cost on the dashboard** even for non-streamed calls until a price is set for the model in the
   gateway.

## Problems hit while building it

Kept so the next person doesn't hit them again.

| Problem | Cause | Fix |
|---|---|---|
| `az aks create` failed: `InsufficientVCPUQuota … standardBasv2Family` | the subscription has 0 cores of quota for Basv2 in Sweden Central (10 for older B-series) | `Standard_B4ms`; check with `az vm list-usage -l <region>` |
| `az aks create` failed: `AKSCapacityHeavyUsage` ("Creating a new cluster is unavailable at this time in region swedencentral") | Azure had no capacity for new AKS clusters in Sweden Central (rebuild on 2026-12-18) | the AKS side defaults to West Europe (`AKS_LOCATION`); Foundry stays in Sweden Central |
| `scripts/aks-up.sh: line 49: r: command not found` | the script was edited while running; bash reads scripts as it goes | never edit a running script; the script is idempotent, so run it again |
| Gateway answered `404 Resource not found` for `model: gpt-6-luna` | the CLI import registers models but creates no alias, and the gateway routes on aliases | create alias `weather-chat` (now in `aks-up.sh`) |
| `make push` refused `…-dirty-…` | an untracked `.vscode/` folder counts as a change | pass `VERSION=<sha>`; don't delete other people's files |
| `make scan` failed: Semgrep `python-logger-credential-disclosure` | log format strings containing `token` and `api_key` (no secret logged, but the rule matches words) | reworded the log lines; no exceptions added |
| Agent logs: `Connection to dc.services.visualstudio.com timed out` | the telemetry exporter's statsbeat host was not in the FQDN policy | added to the `telemetry` policy |
| Gateway Monitoring page: "Enable all telemetry signals" / "legacy exporter" | the exporter was created with `--kind ApplicationInsights` | OTLP ingestion + Monitoring Metrics Publisher on the DCR + OpenTelemetry exporter (see Monitoring) |
| Dashboard: "Monitoring account mac_… not found" right after setup | the Azure Monitor workspace had no metrics yet | went away once metrics arrived |
| Tool names `weather_get_weather` instead of `get_weather` | the gateway namespaces published tools | `MCP_TOOL_PREFIX`, stripped in the agent |

## Cost

Rough, always on, West Europe; check the pricing calculator for current numbers.

| Item | Note |
|---|---|
| 1 × `Standard_B4ms` node + OS disk | the largest fixed cost |
| Advanced Container Networking Services | per node-hour; needed for the FQDN rules |
| 2 public IPs (Standard) | one per Gateway |
| ACR Basic | small |
| AI Gateway | first 10,000 requests free |
| AKS Free tier | no cluster fee |
| Log Analytics / Azure Monitor ingestion | by volume; payload capture makes it larger |
| Model tokens | billed by Foundry, as on kind |

`make aks-down` removes everything in `rg-agent-starter-aks`. To pause instead: `az aks stop -g
rg-agent-starter-aks -n aks-weather` (the node stops; public IPs and the registry still cost a little).

## Next steps

From the original plan, still to do:

1. **Sign-in for the web UI** (Entra ID in the BFF: replace the `OwnerCookie` middleware, see the README), or at
   least `loadBalancerSourceRanges` on the web Gateway's Service.
2. **SSE heartbeat in the BFF** (a `: ping` comment every ~15 s while a turn streams), so no idle timeout on the
   way (load balancer, Envoy, browser) cuts a long turn.
3. **Turn off Foundry's local auth**, and give kind another way to the model (`az login` token through
   `DefaultAzureCredential`, which `agent/gateway.py` already supports with `GATEWAY_TOKEN_SCOPE`, or a token
   for Foundry directly).
4. **MCP server off the internet**: AI Gateway outbound VNet integration + the MCP server on an internal load
   balancer (test that the gateway reaches it and resolves its name).
5. **Azure Database for PostgreSQL Flexible Server** (General Purpose, built-in PgBouncer on :6432, private
   access in the AKS VNet) instead of PostgreSQL in the cluster. Needs: PostgreSQL as a Kustomize component used
   only by kind; `db-setup` with host, port and `sslmode` from the environment, in the `weather` namespace, and
   `GRANT <role> TO CURRENT_USER` (the Azure admin isn't a superuser); asyncpg's URL with `ssl=require` instead
   of `sslmode=require` in `agent/threads.py`.
6. **Secrets from Key Vault** (Secrets Store CSI driver with workload identity) instead of `generated/`.
   Remember: a CSI-synced Secret exists only while a pod mounts the volume, so every pod that uses one must mount
   it.
7. **NetworkPolicies for PgBouncer** (only the weather services) and the other namespaces.
8. **More nodes** (2–3 across zones) and the Standard tier for an uptime SLA.
9. **Telemetry with Entra auth** for the services (`azure_monitor_exporter_credential`), now that workload
   identity exists.
10. **Report the two dashboard issues** ([Known gaps](#known-gaps) 1 and 2) to the AI Gateway team.
11. **Infrastructure as code**: `scripts/aks-up.sh` uses the CLI because the AI Gateway pieces (model provider
    import, alias, MCP registration, telemetry exporter) are easiest there; the Bicep types exist
    (`Microsoft.ApiManagement/aigateways/workspaces/...`) if one template is preferred.

## Sources

- AI Gateway: [overview](https://learn.microsoft.com/azure/ai-gateway/overview),
  [concepts](https://learn.microsoft.com/azure/ai-gateway/concepts),
  [CLI quickstart](https://learn.microsoft.com/azure/ai-gateway/get-started-cli),
  [AI Gateway vs API Management](https://learn.microsoft.com/azure/ai-gateway/compare-api-management-service),
  [migrating from the AIGateway SKU](https://learn.microsoft.com/azure/ai-gateway/ai-gateway-resource),
  [telemetry exporter resource](https://learn.microsoft.com/azure/templates/microsoft.apimanagement/aigateways/workspaces/telemetryexporters),
  the [Azure/aigateway](https://github.com/Azure/aigateway) repository (skills references and the monitoring lab
  `labs/13-monitoring`), and the in-product docs at `https://ai.gateway.azure.com/docs`
- AKS: [application routing with the Gateway API](https://learn.microsoft.com/azure/aks/app-routing-gateway-api),
  [Gateway customization (annotations, ConfigMaps)](https://learn.microsoft.com/azure/aks/istio-gateway-api),
  [ingress-nginx retirement](https://learn.microsoft.com/azure/aks/app-routing-nginx-to-gateway-api-migration),
  [workload identity](https://learn.microsoft.com/azure/aks/workload-identity-overview),
  [Azure CNI powered by Cilium](https://learn.microsoft.com/azure/aks/azure-cni-powered-by-cilium),
  [Advanced Container Networking Services](https://learn.microsoft.com/azure/aks/advanced-container-networking-services-overview),
  [FQDN filtering](https://learn.microsoft.com/azure/aks/container-network-security-fqdn-filtering-concepts)
- [cert-manager and the Gateway API](https://cert-manager.io/docs/usage/gateway/)
