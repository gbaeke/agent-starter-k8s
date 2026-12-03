# Weather agent on Kubernetes

A reference implementation of an AI agent on Kubernetes: a **Deep Agents** (LangGraph) agent served over **A2A**,
with one tool from a **stateless FastMCP** server, state in **PostgreSQL**, and a web UI behind a **BFF** that
streams what the agent is doing. Runs on **kind** today; built to move to **AKS** with **ACR**.

```
browser ──HTTP+SSE──▶ weather-bff ──A2A (JSON-RPC + SSE)──▶ weather-agent ×2 ──MCP (HTTP)──▶ weather-mcp ×2 ──▶ Open-Meteo
                         │                                   │        └──Responses API──▶ llm-gateway ──▶ agent gateway :4000 (host)
                         └────────────── PgBouncer :6432 ────┘
                                 namespace postgres: PostgreSQL 18 (db weather_agent, db weather_bff)
```

| Component | Folder | What it does | State |
|---|---|---|---|
| Web UI | `bff/static/index.html` | chats, streamed Markdown, a step list (thinking, skill, tool call + args, tool result), approval cards | none |
| BFF | `bff/` | serves the UI, maps a chat to an A2A `contextId`, turns A2A events into UI events, scopes chats to their owner | `weather_bff`: chats (with owner), messages, steps, approvals |
| A2A wrapper | `agent/main.py`, `agent/executor.py` | Agent Card, JSON-RPC, progress as `WORKING` updates, approvals as `input-required` | `weather_agent`: `a2a_tasks` |
| Deep agent | `agent/agent.py`, `agent/agents/weather/` | model, system prompt, skill, MCP tools, approval for `get_weather`, checkpointer | `weather_agent`: LangGraph checkpoints |
| MCP server | `mcp-weather/` | `get_weather(location, days)`: geocoding + forecast from Open-Meteo (free, no key) | none |
| Shared code | `libs/common/` | error model, input validation, settings, logging, A2A client (BFF + CLI) | — |
| CLI | `cli/` | `chat.py`, `smoke.py`, `stress.py` against any A2A agent | — |

Nothing lives in a process: any agent replica serves any turn, and an approval may land on the other replica.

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

Prerequisites: Docker, kind, kubectl, uv, and the agent gateway on the host at port 4000 with `azure-gpt-6-luna`
(`curl -s localhost:4000/v1/models`).

```sh
make up        # kind cluster "weather" + build images + load into kind + deploy
make smoke     # end to end in the cluster: approval, tool call, memory; turns per replica
open http://localhost:8346
```

| Command | Does |
|---|---|
| `make check` | ruff (lint + format), pyright, pytest for every package (`scripts/check.sh`) |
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

One `Dockerfile` (multi-stage, non-root, `uv sync --frozen`) builds `weather-agent`, `weather-mcp`, `weather-bff`
and `weather-cli`. `scripts/version.sh` picks the tag: the release tag (`v1.2.0`) on a clean tagged commit, the
short SHA on a clean commit, `<sha>-dirty-<hash>` with uncommitted changes. `make push` refuses dirty tags, and
nothing uses `latest`. Images carry OCI labels for version and revision, and the agent shows its version in the
Agent Card.

```sh
git tag v0.1.0 && make push REGISTRY=myacr.azurecr.io     # runs az acr login, builds, pushes 4 images
```

## Kubernetes layout

```
deploy/kind/cluster.yaml            kind cluster, host port 8346 -> NodePort 30080
deploy/k8s/base/                    the same on every cluster
  namespaces.yaml                   postgres, weather
  postgres/                         PostgreSQL StatefulSet, PgBouncer, db-setup Job (idempotent: db + login per service)
  weather/                          ConfigMaps, MCP, agent (2 replicas, PDB), BFF, cleanup CronJobs;
                                    hardening*.yaml for every Deployment and CronJob
deploy/k8s/overlays/kind/           BFF as NodePort, llm-gateway Service -> host
  generated/                        written by scripts/kind-config.sh, git-ignored: secrets, gateway IP, image tags
```

The agent gateway runs on the host. From kind, it is reached through a `llm-gateway` Service without a selector,
plus an EndpointSlice pointing at the kind network's gateway IP (usually `172.18.0.1`). The gateway has to listen
on all interfaces, not only on 127.0.0.1.

## Moving to AKS (not done yet)

Add `deploy/k8s/overlays/aks/` with the same base and:
- images from ACR (`images:` with `newName: <acr>.azurecr.io/...`, the pushed tag) and AcrPull for the cluster;
- PostgreSQL: Azure Database for PostgreSQL Flexible Server with its built-in PgBouncer (port 6432). Drop
  `base/postgres` from that overlay and run the `db-setup` Job against the server;
- secrets from Key Vault (CSI driver or External Secrets) instead of `generated/`, and workload identity;
- `MODEL_BASE_URL` pointing at the gateway in Azure (or Azure OpenAI);
- the BFF behind an Ingress or Gateway API with TLS and sign-in.

## Adding another agent

1. Copy `agent/agents/weather/` to `agent/agents/<name>/` and edit `agent.toml` (prompt, examples, `mcp_url`,
   `approve_tools`, progress texts) and `skills/`.
2. Add a database: put `<name>_agent` in `DATABASES` (`db-setup.yaml`), and add its password, its PgBouncer user
   and its secret in `scripts/kind-config.sh`.
3. Add a Deployment, Service and ConfigMap like `weather/agent.yaml` with `AGENT_CONFIG=agents/<name>`. The code
   doesn't change.

## Not done yet

Sign-in (chats are per browser for now, see *Whose chats*), NetworkPolicies, and tracing/metrics.
