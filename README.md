# Agent starter on Kubernetes

A reference implementation of an AI agent on Kubernetes: a **Deep Agents** (LangGraph) agent served over **A2A**,
with tools from a **stateless FastMCP** server, state in **PostgreSQL**, and a web UI behind a **BFF** that
streams what the agent is doing, with approvals for tool calls. Runs on **kind**, and on **AKS** with the model
and the MCP tools behind **Azure AI Gateway** (see [On AKS, through AI Gateway](#on-aks-through-ai-gateway)).

**Weather is only the example.** The sample agent answers weather questions with one tool (`get_weather`, from
Open-Meteo) because that needs no keys and is easy to follow. What the repo is about is everything around it:
A2A, streaming progress, approvals, stateless replicas, checkpoints, retention, telemetry and deployment. The
services are named `weather-*` after the example; to build your own agent, give it its own config, skills and
MCP server (see [Adding another agent](#adding-another-agent)). The agent code doesn't change.

```
browser ──HTTP+SSE──▶ weather-bff ──A2A (JSON-RPC + SSE)──▶ weather-agent ×2 ──MCP (HTTP)──▶ weather-mcp ×2 ──▶ Open-Meteo
                         │                                   │        └──Responses API (HTTPS)──▶ Foundry: gpt-6-luna (Azure)
                         └────────────── PgBouncer :6432 ────┘
                                 namespace postgres: PostgreSQL 18 (db weather_agent, db weather_bff)
```

| Component | Folder | What it does | State |
|---|---|---|---|
| Web UI | `bff/static/index.html`, `app.js` | chats, streamed Markdown, a step list (thinking, skill, tool call + args, tool result), approval cards | none |
| How it works | `bff/static/how.html` (`/how`) | a second page with diagrams: components, one turn, task states, where state lives, cleanup | none |
| BFF | `bff/` | serves the UI, maps a chat to an A2A `contextId`, turns A2A events into UI events, scopes chats to their owner | `weather_bff`: chats (with owner), messages, steps, approvals |
| A2A wrapper | `agent/main.py`, `agent/executor.py` | Agent Card, JSON-RPC, progress as `WORKING` updates, approvals as `input-required` | `weather_agent`: `a2a_tasks` |
| Deep agent | `agent/agent.py`, `agent/agents/weather/` | generic agent code; the example's config (prompt, skill, MCP URL, tools that need approval); checkpointer | `weather_agent`: LangGraph checkpoints |
| MCP server (example) | `mcp-weather/` | `get_weather(location, days)`: geocoding + forecast from Open-Meteo (free, no key) | none |
| Shared code | `libs/common/` | error model, input validation, settings, logging, A2A client (BFF + CLI) | — |
| CLI | `cli/` | `chat.py`, `smoke.py`, `stress.py` against any A2A agent | — |

Nothing lives in a process: any agent replica serves any turn, and an approval may land on the other replica.

**New here?** Read the explainer doc first: [Agent sample on Kubernetes](https://claude.ai/artifact/GriWSTQnAaeCHvazEarGbY).
It walks through the agent, A2A, the checkpointer, the client, MCP and tool calls in plain English, with diagrams.

## Why the BFF keeps its own copy of the chat

The messages are in two places: the agent's checkpoints (what the model sees) and the BFF's `chat_messages` (what
the user sees). Storing only the `contextId` in the BFF and reading the chat back from the checkpoints would save
the copy, but:

- **The BFF only knows the agent through A2A.** Checkpoints are LangGraph's internal state in the agent's own
  database: serialized blobs, with `messages` in a `DeltaChannel` that only LangGraph can rebuild. Reading them
  would tie the BFF to the agent's database, framework version and state layout; over A2A it works in front of any
  agent.
- **The chat is not the model's conversation.** The chat has step lines, approval cards with their decision, errors
  for people, a title and an owner. The checkpoints have the system prompt, skill file reads, raw tool output,
  planning calls and interrupts. One can't be derived from the other without rebuilding the UI on every load.
- **The model's view may change.** If the agent ever summarizes or trims its history, the checkpoints no longer
  show what the user saw; the BFF's copy does.

The cost is a second copy of the text and two places to delete from. Deleting a chat (by a user or the nightly
job) therefore goes through the agent's `DELETE /threads/{id}` first, then removes the BFF's rows; see
[Cleanup](#cleanup-retention).

## Whose chats

Chats belong to an **owner**, and the BFF scopes every read, write and delete to it. Someone else's chat looks
the same as one that doesn't exist (404). For now the owner is an **anonymous id per browser**: on its first
request a browser gets a random UUID in the `weather_owner` cookie (HttpOnly, SameSite=Lax, Secure once
`COOKIE_SECURE=true`), stored as `anon:<uuid>`. So:

- each browser (profile) sees only its own chats; another browser, a private window or cleared cookies start
  empty, and the old chats stay in the database where nobody sees them;
- this is **not authentication**: it keeps chat lists apart, it doesn't protect them. Anyone who copies the cookie
  sees those chats.

With sign-in (e.g. Entra ID on AKS), replace the `OwnerCookie` middleware in `bff/identity.py` with one that
validates the token and sets the owner to `user:<object id>`. The store and the routes stay the same. The agent
itself has no notion of owners: it trusts the BFF and is only reachable inside the cluster.

## Quick start (kind)

Prerequisites: Docker, kind, kubectl, uv, and the Azure CLI signed in (`az login`) to a subscription where you
may create a resource group.

```sh
make azure-up  # once: Foundry account + project + gpt-6-luna, Application Insights (see Azure resources)
make foundry-register   # once: the agent as an external agent in the Foundry project (see Observability)
make up        # kind cluster "weather" + build images + load into kind + deploy
make smoke     # end to end in the cluster: approval, tool call, memory; turns per replica
open http://localhost:8346      # the chat; http://localhost:8346/how explains how it all works
```

| Command | Does |
|---|---|
| `make check` | ruff (lint + format), pyright, pytest for every package (`scripts/check.sh`) |
| `make scan` | build the images, then Semgrep and Trivy on code, dependencies, manifests and images (`scripts/scan.sh`) |
| `make up` / `make deploy` | everything / only (re)apply manifests |
| `make smoke`, `make stress CONCURRENCY=5 CONVERSATIONS=10`, `make chat` | tests and a terminal chat, run as pods in the cluster |
| `make cleanup [DRY_RUN=true] [RETENTION_DAYS=n] [PENDING_RETENTION_DAYS=n]` | run the nightly cleanup jobs now and show their logs |
| `make logs`, `make status` | agent logs, pods |
| `make version` | the image tag of the current tree |
| `make push REGISTRY=<acr>.azurecr.io` | build and push clean, tagged images |
| `make kind-down` | delete the cluster |

## One turn

1. The UI posts the message to the BFF, which calls the agent with `SendStreamingMessage` (`contextId` = chat id).
2. The agent streams progress, one step per status update: *Thinking…* → *Reading the weather-reporting skill…* →
   *Preparing a weather lookup for Ghent, Belgium…*. Each update also has a data part with the step (tool, args).
3. `get_weather` is in `approve_tools`, so the run pauses: `input-required` with the proposed calls. The UI shows
   an approval card. (A weather lookup doesn't need approval; it is there to show how approvals work.)
4. The decision goes back on the same `taskId`. The run resumes from the checkpoint: *Fetching the weather for
   Ghent, Belgium from Open-Meteo…* → *Got the weather for Ghent, Belgium*. Then the answer streams as artifact
   chunks.

A turn runs in its own task in the BFF, not in the browser's request. Closing or reloading the page stops only
the listening: the turn finishes and is saved, and a chat opened while it is still answering shows that and loads
the answer when it is in. While a chat is answering, it can't be deleted (by its owner or by the cleanup) and takes
no new message (409). When a BFF pod stops, it lets running turns finish for up to 45 seconds.

Parallel calls ("compare Lisbon and Oslo") are approved or rejected together. A rejection or a tool error
("I couldn't find a place called …") reaches the model, which explains it to the user.

## Observability (OpenTelemetry → Application Insights → Foundry)

The agent sends traces, logs and metrics to the Application Insights resource connected to the Foundry project.
The project shows them per agent, because the agent is registered there as an **external agent**: Foundry keeps
only a record and matches traces to it on `gen_ai.agent.id`. It doesn't host, proxy or call the agent, so this
works from kind as well as from AKS: the pods only send telemetry out.

**In code**, one call at startup in each service, before its web app and HTTP clients exist:
`common.telemetry.setup_telemetry()` (`libs/common`, extra `common[telemetry]`), which calls
`use_microsoft_opentelemetry(...)` from the Microsoft OpenTelemetry distro. It instruments FastAPI (incoming) and
httpx (outgoing, with the W3C `traceparent` header), so **one chat turn is one trace across all three services**.
On top of that:
- **agent** (`agent/telemetry.py`): the distro's LangChain instrumentation, which hooks into LangChain's
  callbacks (LangGraph and Deep Agents need no changes) and writes spans by the OpenTelemetry semantic
  conventions for generative AI. The agent's app is plain Starlette (a2a-sdk), which the distro doesn't
  instrument, so `main.py` adds OpenTelemetry's ASGI middleware: incoming A2A requests join the BFF's trace.
- **MCP server**: nothing extra. FastMCP opens a span per request and takes the caller's trace from the MCP
  request's `_meta`, where the MCP client in the agent puts it.

```
POST /api/chats/{id}/messages               weather-bff     the browser's request
├─ GET /.well-known/agent-card.json         weather-bff → weather-agent
└─ POST /                                   weather-bff → weather-agent (A2A, streamed)
   └─ invoke_agent weather                  weather-agent   gen_ai.agent.id = weather-agent,
      │                                                     gen_ai.agent.version = image tag,
      │                                                     gen_ai.conversation.id = A2A contextId
      ├─ execute_tool get_weather                           arguments and result (content recording)
      │  └─ MCP send tools/call → POST /mcp
      │     └─ tools/call get_weather       weather-mcp
      │        ├─ GET /v1/search            weather-mcp → Open-Meteo geocoding
      │        └─ GET /v1/forecast          weather-mcp → Open-Meteo forecast
      └─ chat gpt-6-luna                                    prompt, response, tokens (content recording)
         └─ POST /openai/v1/responses       weather-agent → Foundry
```

**A conversation is several traces.** A trace covers one request, so every message is its own trace, and a turn
that waits for approval is two: one that ends at the approval (question → model → skill → model) and one for the
approved half (tool call → model writes the answer). The agent really stops in between, for seconds or days, so a
trace that stayed open would be misleading. What ties them together is `gen_ai.conversation.id`, the A2A
`contextId`: search for it in the Foundry trace list, or group on it in Application Insights. In Foundry's list
you can tell the halves apart by their tokens: the half that stops at the approval has two model calls (in this
setup about 5,700 tokens in), the approved half one.

| Setting | Where | Value | Why |
|---|---|---|---|
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Secret `weather-telemetry` | from `make azure-up` | where telemetry goes; without it, telemetry is off |
| `OTEL_TRACES_SAMPLER` / `_ARG` | ConfigMap `weather-telemetry` | `microsoft.fixed_percentage` / `1.0` | keep every trace (the default keeps up to 5 per second), so evaluations see every turn; parent-based, so a trace is kept whole |
| `OTEL_PYTHON_EXCLUDED_URLS` | ConfigMap `weather-telemetry` | `healthz,AzMonSDKDynamicConfiguration` | no spans for probes, nor for the exporter fetching its own settings |
| `OTEL_INSTRUMENTATION_A2A_SDK_ENABLED` | ConfigMap `weather-telemetry` | `false` | a2a-sdk's own spans, one per event-queue step, are noise |
| `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` | ConfigMap `weather-telemetry` | `otel` | skip probing for an Azure VM or App Service |
| `TELEMETRY_RECORD_CONTENT` | ConfigMap `weather-agent-config` | `true` | prompts, answers, tool arguments and results in the traces. On for this demo; it puts user text in Application Insights, so decide deliberately in production |

Details that matter:
- **Agent id and name.** `gen_ai.agent.id` is `<config name>-agent` (`weather-agent`), and must equal the name
  used in `make foundry-register`. Foundry agent names allow letters, digits and hyphens only.
- **Conversation id.** The distro reads LangGraph's `thread_id`, which is the A2A `contextId`, so all turns of a
  chat share one `gen_ai.conversation.id`. That is what a conversation-level evaluation groups on.
- **No duplicate model spans.** The distro switches off its OpenAI SDK instrumentation when LangChain is present.
- **No span per streamed chunk.** The agent's ASGI middleware leaves out `send`/`receive` spans.
- **Services and pods** appear as `cloud_RoleName` (`weather-bff`, `weather-agent`, `weather-mcp`) and
  `cloud_RoleInstance` (the pod name); Application Insights' **Application map** draws them from the traces.
- **No local retry buffer.** The exporter refuses a buffer folder under a world-writable directory without the
  sticky bit, which an `emptyDir` on `/tmp` is; the buffer would be lost with the pod anyway, so it is off.
- **The exporter's own logging** (`azure.core…http_logging_policy`, `azure.monitor.opentelemetry.exporter`) is
  set to WARNING: at INFO, every upload is a log line, which is exported again.
- **Not traced:** database queries (psycopg 3 and asyncpg aren't in the distro's automatic list; the checkpointer
  writes several times per turn) and the browser (the trace starts at the BFF).

**Where to look** (data takes 2–5 minutes to arrive): the agent's view in the Foundry portal → project
`proj-weather` → **Build → Agents → weather-agent → Traces**; the end-to-end view in Application Insights →
**Transaction search** → a `POST /api/chats/{chat_id}/messages` request; the services in **Application map**;
queries in **Logs** (`requests` and `dependencies` for spans, `traces` for logs).

## Errors, bounds, rules

Every service raises `common.errors.AppError` subclasses with a message for the user. Each edge translates them
once: a `ToolError` (MCP), a `FAILED` task (A2A), an SSE `error` event or `{"error": {"code", "message"}}` (BFF).
Unexpected errors show a reference id that is also in the logs. Inputs are bounded and sanitized at every
boundary: message ≤ 4000 characters, location ≤ 100 with a character whitelist, days 1–7, UUID chat ids, 64 KiB
request bodies. **See [CODING_RULES.md](CODING_RULES.md) before changing or adding code.**

## Cleanup (retention)

Nothing deletes conversations by itself: LangGraph's checkpoint savers keep everything forever. Two CronJobs
(`base/weather/cleanup.yaml`, nightly, UTC) delete what has been inactive for `RETENTION_DAYS` (default 30). A
conversation waiting for an approval is kept for `PENDING_RETENTION_DAYS` instead (default 90): someone may still
answer it, but an approval nobody answers doesn't stay forever. Both are set in both ConfigMaps; keep them equal:

| Time | Job | Deletes | Inactive since |
|---|---|---|---|
| 03:00 | `weather-bff-cleanup` (`bff/maintenance.py`) | each expired chat through the agent's `DELETE /threads/{id}`, then its BFF rows, like a user deleting it | `chats.updated_at` (last message); pending if `pending_task_id` is set |
| 03:30 | `weather-agent-cleanup` (`agent/maintenance.py`) | conversations the BFF doesn't know about (CLI, other agents): checkpoints + `a2a_tasks` | latest `a2a_tasks.last_updated`, or the latest checkpoint's `ts` when there are no tasks; pending if the latest task is `input-required` |

`make cleanup` runs both now and prints their logs. `DRY_RUN=true` only counts; `RETENTION_DAYS=n` and
`PENDING_RETENTION_DAYS=n` (0–3650) override the periods for that run. `RETENTION_DAYS=0` deletes every conversation
except those waiting for an approval, including ones in use; add `PENDING_RETENTION_DAYS=0` to delete those too
(handy on kind, not something to put in a ConfigMap). A wrong setting fails the job at once with one line saying
which one. Both jobs page through the ids in batches, so a large backlog never loads at once.

**No compaction.** It would seem natural to keep only the latest checkpoint of each conversation. But deepagents
stores `messages` in a `DeltaChannel`: each checkpoint holds only that step's new messages (with a full snapshot
every 50 steps), and the state is rebuilt from its ancestors. The older checkpoints *are* the conversation, so
they must stay whole. Storage grows linearly, and LangGraph's `aprune(strategy="keep_latest")` refuses such
threads. Retention is the only cleanup.

Freed space is reused by PostgreSQL's autovacuum, but not given back to the disk. After a big first cleanup, run
`VACUUM FULL` once if the space matters.

## Images and tags

One `Dockerfile` (multi-stage, non-root, `uv sync --frozen`, base pinned by digest, Debian's security fixes
applied, no pip in the final image) builds `weather-agent`, `weather-mcp`, `weather-bff`
and `weather-cli`. `scripts/version.sh` picks the tag: the release tag (`v1.2.0`) on a clean tagged commit, the
short SHA on a clean commit, `<sha>-dirty-<hash>` with uncommitted changes. `make push` refuses dirty tags, and
nothing uses `latest`. Images carry OCI labels for version and revision, and the agent shows its version in the
Agent Card.

```sh
git tag v0.1.0 && make push REGISTRY=myacr.azurecr.io     # runs az acr login, builds, pushes 4 images
```

## Security scans

`make scan` builds the images of the current tree and runs, each from its pinned Docker image (nothing to
install besides Docker; the first run downloads the tools, Semgrep's rules and Trivy's vulnerability database):

| Scan | Tool | Fails on |
|---|---|---|
| Python and JavaScript code, Dockerfile | Semgrep (`p/python`, `p/security-audit`, `p/secrets`, `p/dockerfile`, `p/javascript`, `r/javascript.browser`) | any finding |
| Kubernetes manifests, *rendered* with `kubectl kustomize` (the hardening is in patches) | Semgrep `p/kubernetes`, Trivy `config` | any Semgrep finding; Trivy HIGH or CRITICAL |
| Dependencies (`uv.lock`) and secrets in the repo | Trivy `fs` | HIGH or CRITICAL; any secret |
| The four images | Trivy `image` | HIGH or CRITICAL **with a fix available**; any secret |

**First, a canary.** `scripts/scan-canary/` holds deliberately bad code and configuration (`shell=True`,
`pickle`, `eval`, `innerHTML` with user input, a privileged pod, a vulnerable dependency). The scan fails unless
each of those is found, so a scanner that silently checks nothing (no rules, no vulnerability database, a wrong
path) can't pass. The canary found a gap at once: `p/javascript` has no rules for the browser DOM, hence
`r/javascript.browser`. The other scans skip that folder.

What the rules can't see: data flowing across files (Semgrep's free engine works one file at a time) and logic
such as who may read which chat; that stays with tests and reviews. The web UI's script lives in
`bff/static/app.js` rather than inline, so Semgrep reads it, and all HTML goes into the page through one helper,
`html()`, whose callers use `escape()` or `md()` (DOMPurify).

Every scan runs, then the command fails if one of them did. `make push` runs it first, so an image that fails
never reaches the registry. It isn't part of `make check`: it is slower, needs built images and the network.

Accepted findings go in `.trivyignore.yaml`, each with a reason and an expiry date; paths Semgrep skips are in
`.semgrepignore`. Vulnerabilities without a fix (today about 49 HIGH, in Debian packages such as util-linux,
sqlite and ncurses) are not shown: nothing can be done about them but a smaller base image. A distroless Python
image is no better today (Debian's own Python 3.13.5, with its own unfixed HIGH findings).

## CI and the main branch

`main` takes changes only through pull requests, and a pull request merges only when these pass
(`.github/workflows/`): **check** (`make check`), **scan** (`make scan`, canary included) and **CodeQL** for
Python, JavaScript and the workflows. CodeQL follows data across files and functions, which `make scan`'s
Semgrep does not. No approval is required (one maintainer), nobody can bypass the rules, and force pushes are
blocked. Secret scanning with push protection refuses a commit that contains a key.

`make smoke` isn't in CI: it needs a kind cluster and the Foundry model key, which pull requests from forks
don't get. Run it locally before merging anything that is deployed. Dependabot opens weekly pull requests for
the Python packages, the base image and the actions; CI decides whether they may merge.

## Kubernetes layout

```
deploy/kind/cluster.yaml            kind cluster, host port 8346 -> NodePort 30080
deploy/k8s/base/                    the same on every cluster
  namespaces.yaml                   postgres, weather
  postgres/                         PostgreSQL StatefulSet, PgBouncer, db-setup Job (idempotent: db + login per service)
  weather/                          ConfigMaps, MCP, agent (2 replicas, PDB), BFF, cleanup CronJobs;
                                    hardening*.yaml for every Deployment and CronJob
deploy/k8s/overlays/kind/           BFF as NodePort
  generated/                        written by scripts/kind-config.sh, git-ignored: secrets, model endpoint, image tags
deploy/k8s/overlays/aks/            AI Gateway for model + tools, workload identity, MCP and web UI on TLS names,
                                    network policies
  generated/                        written by scripts/aks-config.sh, git-ignored: secrets, host names, identity, tags
```

## Azure resources

`make azure-up` deploys `infra/main.bicep` into resource group `rg-agent-starter-k8s` (Sweden Central; override with
`AZURE_RG=` and `AZURE_LOCATION=`) and writes the endpoints and keys to `infra/generated.env` (git-ignored), which
`scripts/kind-config.sh` reads. Run it again at any time: it only applies what changed.

| Resource | What for |
|---|---|
| Foundry account (`AIServices`) with deployment `gpt-6-luna` (GlobalStandard, 50K tokens/min) | the agent's model, through the OpenAI-compatible v1 endpoint `https://<account>.openai.azure.com/openai/v1/` and the Responses API (`store=false`) |
| Foundry project `proj-weather` | where the agent is registered as an external agent, and where traces and evaluations are shown |
| Application Insights on a Log Analytics workspace, connected to the project | the agent's OpenTelemetry traces |
| Foundry User role for you on the account | use the project in the portal and from the SDK |

On kind there is no Azure identity, so the agent uses the account's API key (`MODEL_API_KEY` in the agent's
Secret). On AKS this becomes workload identity, and local auth can be turned off. `make azure-down` deletes the
resource group (it asks first).

## On AKS, through AI Gateway

A second target next to kind, kept cheap: one node, PostgreSQL still in the cluster, secrets generated like on
kind. What differs is the path to the model and the tools:

```
browser ─HTTPS─▶ web-ingress ─▶ weather-bff ─A2A─▶ weather-agent ─Entra token─▶ AI Gateway ─MI─▶ Foundry: gpt-6-luna
                 (Gateway API,                                                       │
                  Let's Encrypt)                                                     └─X-Api-Key─▶ mcp-ingress ─▶ weather-mcp ─▶ Open-Meteo
```

- **AI Gateway** is the dedicated product (`Microsoft.ApiManagement/aigateways`, `az aigateway`), not an API
  Management tier. It holds the Foundry deployments as models (it calls Foundry with its own managed identity) and
  the MCP server as tool server `weather`. The agent calls `https://<gateway>/default/models/openai/v1` (Responses
  API) and `https://<gateway>/default/toolservers/weather/mcp`, with an Entra token from **workload identity**
  (role *AI Gateway User*). The agent has no model key and no MCP key.
- The gateway publishes tools as `<namespace>_<tool>` (`weather_get_weather`). The agent takes the prefix off
  (`MCP_TOOL_PREFIX`), so its config, approvals and the UI keep `get_weather`; calls still go out under the
  gateway's name (`agent/gateway.py`).
- **The MCP server is public, on a TLS name, because the gateway runs outside the cluster.** Gateway API
  (application routing add-on, `approuting-istio`) with an Azure DNS label on its public IP
  (`<label>.<region>.cloudapp.azure.com`, no DNS zone needed) and a Let's Encrypt certificate from cert-manager
  (HTTP-01). The gateway's outbound IPs aren't published, so the server can't allow it by address: instead it
  refuses every request without the key that only the gateway holds (`MCP_API_KEY`, `mcp-weather/access.py`).
- **The web UI** has its own Gateway and name, the same way. It has no sign-in (see [Whose chats](#whose-chats)):
  anyone with the URL can chat and spend tokens. Fine for a short-lived demo, not for more.
- **Network policies** (Cilium; FQDN rules need Advanced Container Networking Services, a paid add-on):
  `deploy/k8s/overlays/aks/network-policies.yaml`. The BFF reaches only the agent (plus its database and
  telemetry); the agent only PgBouncer, the AI Gateway host and Entra ID; the MCP server only Open-Meteo, and only
  the ingress reaches it.
- **Gateway monitoring** (its Monitoring page: model and tool calls, tokens, traces) goes to the same Application
  Insights through an **OpenTelemetry** exporter with the gateway's managed identity, after OTLP ingestion is
  turned on for the component. The older *ApplicationInsights* exporter (connection string) is legacy and no longer
  feeds the dashboard. `scripts/aks-up.sh` sets this up, with the callers' token claims (`tid`, `oid`, `azp`) on the
  telemetry for the caller views. Known gap: the dashboard puts some tool calls
  under *Unidentified tool server*, although every tool-call span and request log carries
  `azure.ai_gateway.mcp.tool_server.name` = `weather`; KQL on `OTelSpans` or `OTelLogs` gives the right counts.
- **Not enforced**: Foundry still accepts its API key (kind uses it), so a client holding the key can call the
  model directly. Nothing in the cluster has that key.

```sh
make azure-up                 # once: Foundry + Application Insights (as for kind)
make aks-up                   # AKS (Free tier, 1× Standard_B4ms, Cilium + ACNS), ACR, AI Gateway, cert-manager;
                              # West Europe (AKS_LOCATION=), while Foundry stays in Sweden Central
git commit ...                # make push refuses a dirty tree: a tag names a commit
make aks-deploy               # push to ACR, deploy, wait for the certificates, register the MCP server, restart agent
make smoke TARGET=aks         # the same end-to-end test; stress, chat, cleanup, logs, status take TARGET=aks too
make aks-ui                   # the web UI's URL
make aks-down                 # delete rg-agent-starter-aks (asks first)
```

Cost: the fixed part is the one node, ACNS on it, two public IPs and ACR Basic. AI Gateway's first 10,000
requests are free (a turn is a few gateway calls); model tokens are billed by Foundry as on kind.

All the details (resources, identity, ingress and TLS, network policies, monitoring, known gaps, next steps) are in [docs/AKS.md](docs/AKS.md).

## Adding another agent

1. Copy `agent/agents/weather/` to `agent/agents/<name>/` and edit `agent.toml` (prompt, examples, `mcp_url`,
   `approve_tools`, progress texts) and `skills/`.
2. Add a database: put `<name>_agent` in `DATABASES` (`db-setup.yaml`), and add its password, its PgBouncer user
   and its secret in `scripts/kind-config.sh`.
3. Add a Deployment, Service and ConfigMap like `weather/agent.yaml` with `AGENT_CONFIG=agents/<name>`. The code
   doesn't change.

## Spikes: a tool result as a card

Two branches show a `get_weather` result as a forecast card above the answer, each with a different standard.
They aren't merged; each works end to end on kind, and `make smoke` checks the card.

| Branch | Standard | Who owns the card | Write-up |
| --- | --- | --- | --- |
| [`spike/mcp-apps`](https://github.com/gbaeke/agent-starter-k8s/tree/spike/mcp-apps) | [MCP Apps](https://github.com/modelcontextprotocol/ext-apps): HTML served by the MCP server, shown in a sandboxed iframe | the MCP server | [docs/MCP_APPS.md](https://github.com/gbaeke/agent-starter-k8s/blob/spike/mcp-apps/docs/MCP_APPS.md) |
| [`spike/a2ui`](https://github.com/gbaeke/agent-starter-k8s/tree/spike/a2ui) | [A2UI](https://a2ui.org) v1.0 over A2A: components and data as JSON, drawn by the page's renderer | the agent (a template in its config) | [docs/A2UI.md](https://github.com/gbaeke/agent-starter-k8s/blob/spike/a2ui/docs/A2UI.md) |

The explainer doc compares them in its appendices A and B. To run one, check out its branch and deploy it as
[CLAUDE.md](CLAUDE.md) describes (build, load, deploy, restart the agent).

## Not done yet

See [docs/TODO.md](docs/TODO.md): a second agent over A2A, evaluation in Foundry, the rest of the AKS plan and a
few observability items. Authentication and authorization are out of scope for this example; the approach is in
[docs/AUTH.md](docs/AUTH.md).
