# Coding rules

These rules apply to every service in this repository (`libs/common`, `agent`, `mcp-weather`, `bff`, `cli`) and to
everything added later. `scripts/check.sh` enforces what a tool can check; reviews enforce the rest.

## 1. Structure

- **One responsibility per module.** A service has a small number of modules named after what they do
  (`store.py`, `stream.py`, `weather.py`), not after layers (`services/`, `managers/`, `utils/`).
- **Modular, not fragmented.** Split a module when it has two reasons to change or passes ~300 lines, not before.
  No interfaces or abstract base classes with a single implementation.
- **Shared code lives in `libs/common`** and only there: errors, input validation, settings, logging and the
  A2A client. If two services need the same logic, move it to `common` instead of copying it.
- **Configuration is data.** What makes an agent this agent lives in `agent/agents/<name>/agent.toml`; a new agent
  is a config folder, not new code. Environment-specific values come from environment variables, read once at
  startup through `common.settings`.

## 2. Functions

- **Cyclomatic complexity ≤ 8** per function (ruff `C901`). Prefer lookup tables, early returns and small helpers
  over nested `if`/`elif` chains.
- **≤ 5 parameters**; group related values in a dataclass.
- Type hints on every public function; `pyright` must pass.
- Docstrings say *why* or *what*, never repeat the signature.

## 3. Errors: one way everywhere

- **Raise `common.errors.AppError` subclasses** for every failure a user can see:
  `InvalidInput` (400), `NotFound` (404), `Conflict` (409), `UpstreamError` (502), `Unavailable` (503).
  Each carries a stable `code` and a `user_message` written for the end user.
- **User messages** are short, say what happened and what to do next, and never contain stack traces, hostnames,
  SQL or secrets. Technical detail goes in `detail` and in the log only.
- **Translate at the edge, once:** the MCP server turns `AppError` into a `ToolError`; the A2A wrapper turns it into
  a `FAILED` task; the BFF into an SSE `error` event or a JSON `{"error": {"code", "message"}}` body. Anything
  that is not an `AppError` becomes `internal_error` with a reference id that is also logged.
- **Never swallow exceptions.** `except Exception` is allowed only at those edges, and always logs.
- No bare `assert` for runtime checks.

## 4. Inputs: bounds and sanitization

- **Every external input is validated at the boundary** (HTTP body, path, query, tool arguments, env vars, A2A
  messages) with `common.validation`: `clean_text` (trim, Unicode NFC, strip control characters, length bounds)
  and `bounded_int`. Inside the service, values are trusted.
- **Every collection and string has an upper bound**: message length, list sizes, page sizes, forecast days.
- **Identifiers are typed**: chat ids are UUIDs, parsed as `uuid.UUID`.
- **SQL uses parameters only** (`%s` / `:name`), never string formatting.
- **HTML is escaped or sanitized** in the browser (`escape()`, DOMPurify for Markdown).

## 5. Network calls

- **Every call has a timeout** (`httpx.Timeout`), and streamed calls a long read timeout.
- Retry only idempotent calls, at most once, on transport errors and 5xx.
- Clients and pools are opened once per process and closed on shutdown.

## 6. State and scaling

- **Processes are stateless.** Conversations live in the LangGraph checkpointer, tasks in the A2A task store, chats
  in the BFF database. Any replica serves any request.
- **One database per service**, named after it (`weather_agent`, `weather_bff`), each with its own user.
  Services connect through PgBouncer.

## 7. Security

- No secrets in code, images or git. Kubernetes Secrets are generated (`scripts/kind-config.sh`) or come from a
  vault; `.env` files and `deploy/k8s/overlays/*/generated/` are git-ignored.
- Containers run as non-root with a read-only root filesystem and no privilege escalation.

## 8. Logging

- Use `common.logs.setup_logging(service)`; one line per event, `key=value` style for values.
- Log tool calls, errors (with reference id) and startup configuration (never secrets).

## 9. Dependencies and versions

- Exact pins in `pyproject.toml` plus a committed `uv.lock` per service. Upgrade deliberately, then rerun
  `make check` and `make smoke`.
- Container images use explicit tags (git SHA or semver), never `latest`.

## 10. Tests and checks

- `make check` = ruff (lint + format check) + pyright + pytest for every package. It must pass before a commit.
- Unit tests cover validation, error mapping and pure logic; external HTTP is mocked (`respx`).
- `make smoke` proves the deployed system end to end (tool call, follow-up memory, both replicas).
- CI (`.github/workflows/`) runs `make check`, `make scan` and CodeQL on every pull request; `main` accepts
  only pull requests that pass them. Dependabot opens the version updates.
- `make scan` (Semgrep, Trivy) must pass before a push; run it after changing dependencies, the Dockerfile or
  the manifests. Accept a finding only in `.trivyignore.yaml`, with a reason and an expiry date.
