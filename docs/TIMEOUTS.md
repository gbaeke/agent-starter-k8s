# Timeouts: what happens when something doesn't answer

Status: **analysis and proposal, nothing changed yet** (2026-12-16).

## In short

- **When something fails, every service handles it the same way.** The user gets a short "not reachable, please
  try again" message; the details go to the log.
- **How long we wait before calling it a failure is not handled the same way.** Each call has its own waiting time,
  some were never chosen by us, and they don't fit together. A slow model call can keep working long after the
  user's screen has given up.

## How a question travels

```
browser ──▶ BFF ──▶ agent ──▶ model (Foundry)
                      ├────▶ MCP server ──▶ Open-Meteo
                      └────▶ database
```

Every arrow is a network call, and every call can hang. A **timeout** is how long the caller waits before it gives
up. A **retry** is trying again after a failure.

## What already works: one way to report a failure

Every service turns a failed call into one of a few error types from `libs/common` (`common.errors`):

- `Unavailable` (503): couldn't reach it, or it took too long;
- `UpstreamError` (502): it answered, but with an error.

This happens in one place per service (`as_app_error`), so the user always sees a clear message and never a stack
trace. Examples: the model not answering ends the turn with "The language model is not reachable right now";
the weather service not answering gives a tool error that the model explains to the user. The rules are in
[CODING_RULES.md](../CODING_RULES.md) §3 and §5.

## How long each call waits today

| Who calls whom | Waits | Tries again | Chosen by |
|---|---|---|---|
| MCP server → Open-Meteo | 5 s | once | us (`mcp-weather/weather.py`) |
| BFF → agent (the answer stream) | 5 min **of silence** | no | us (`common/a2a_client.py`) |
| BFF → agent (other calls) | 10 s | no | us |
| Agent → MCP server (a tool call) | 30 s | no | library default (MCP SDK) |
| Agent → model | 60 s | once | us (`agent/agent.py`) |
| Agent or BFF → a free database connection | 30 s | no | library default (psycopg_pool) |
| A database query | **forever** | no | nobody |
| A whole turn (one question, start to finish) | **forever** | no | nobody |

"5 min of silence" means: the BFF gives up when the agent sends *nothing* for 5 minutes. A turn that keeps sending
something can run as long as it likes.

## The problems

1. **No turn has a time limit.** Nothing stops a question that takes 20 minutes.
2. **The agent keeps working after the user is gone.** The BFF gives up after 5 minutes of silence, but a turn of
   many model and tool calls can go on longer. The agent can't be told to stop, so it carries on, spends tokens
   and saves an answer nobody sees.
3. **Some waiting times are library defaults** (MCP tool calls, database connections). An upgrade could change
   them without anyone noticing.
4. ~~**Retries break our own rule.**~~ Fixed: the model call was retried twice and could wait 10 minutes per try;
   it now waits 60 s and is retried once (`agent/agent.py`).
5. **A stuck database query waits forever** and keeps a connection from the pool while it does.

## Proposal: timeouts that fit inside each other

The idea: **each outer call waits longer than everything inside it.** Then the inner call always fails first,
with a clear message, and nobody waits for something that's already gone.

```
BFF waits for the agent (5 min of silence)
└─ a whole turn: at most ~4 min
   ├─ one model call: 60 s, one retry
   ├─ one tool call: 30 s
   │  └─ Open-Meteo: 5 s, one retry
   └─ one database query: 10 s
```

The numbers are a starting point, to be tuned with real turns.

What to change:

1. **All timeouts in one file**, `libs/common/src/common/timeouts.py`, each with a line saying why. Every service
   reads its numbers from there.
2. **A time limit per turn** in the agent (`asyncio.timeout` around the turn). When it runs out, the user gets
   "This took too long, please try again."
3. ~~**Set the model call ourselves**~~: done, `timeout` and `max_retries=1` in `init_chat_model`.
4. **Set the MCP tool timeout ourselves** instead of relying on the SDK default.
5. **A limit per database query** (`statement_timeout`) and an explicit wait for a free connection. On AKS, set
   it per database user in `db-setup` (`ALTER ROLE … SET statement_timeout`), because Azure's built-in PgBouncer
   may not pass it through on connect (*verify*).
6. **A heartbeat from the BFF to the browser** (every ~15 s while answering), also planned for AKS
   ([AKS.md](AKS.md)): load balancers stop closing quiet connections, and "silence" really means "dead".
7. **A unit test** that checks the order: turn limit < BFF wait, and model call and tool call < turn limit.

Each step is small; 1 to 4 can go in one change, followed by `make check` and `make smoke`.
