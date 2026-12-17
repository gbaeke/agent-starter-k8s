# Keeping personal data (PII) away from the model

How we would stop personal data (names, email addresses, phone numbers, IBANs, ID numbers) from reaching the
LLM. **Not implemented in this example**: today the model sees the user's messages and the tool results as they
are.

## First decide: what are you protecting, and do you need the values back?

| | Scenario A: **remove** | Scenario B: **swap and restore** | Scenario C: **keep PII out of storage** |
|---|---|---|---|
| The model sees | `[REDACTED_EMAIL]` or `<email_hash:a1b2c3d4>` | `<EMAIL_1>` | `<EMAIL_1>` |
| The user sees in the answer | the placeholder | the real value | the real value |
| Tools get | the placeholder | the real value | the real value |
| Where PII is stored | BFF, agent checkpoints, A2A tasks | BFF, agent checkpoints, A2A tasks | BFF only, plus a separate vault |
| Extra state | none | a `token → value` map per chat, in the agent state | a vault shared by the BFF and the agent |
| Effort | a few lines | one middleware + streaming changes | several services, a new store |

Start with **A**. Move to **B** only when a tool or the answer really needs the original value. **C** is a
different goal (a data-protection requirement on storage, not on the model) and much more work; this document
only sketches it.

## Scenario A: remove (built into LangChain)

LangChain's `PIIMiddleware` finds PII before each model call and replaces it. It cannot restore the value. The
strategies are `redact` (`[REDACTED_EMAIL]`), `mask` (`****-****-****-1234`), `hash` (`<email_hash:a1b2c3d4>`,
the same value always gets the same hash) and `block` (fail the run).

```python
from langchain.agents.middleware import PIIMiddleware

middleware = [
    guard_tool_calls,
    PIIMiddleware("email", strategy="redact", apply_to_tool_results=True),
    PIIMiddleware("iban", detector=r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}\b", strategy="redact"),
    ...,
]
```

- Built-in types: `email`, `credit_card`, `ip`, `mac_address`, `url`. Anything else needs a `detector` (a regex
  or a function).
- `apply_to_input` (default on): the user's messages. `apply_to_tool_results`: what tools return.
  `apply_to_output`: the model's answers, including what is streamed.
- The middleware **rewrites the messages in the state**, so the checkpoint keeps the placeholder too: the value
  is gone for good, also for later turns.

Use it when the model doesn't need the value to do its job, e.g. a user pastes their email address into a
question about the weather.

## Scenario B: swap and restore

The model sees tokens; everything else sees the real values.

```
user: "Mail the forecast to jan@example.com"
model sees:      "Mail the forecast to <EMAIL_1>"
model answers:   "I'll send it to <EMAIL_1>."  + tool call send_mail(to="<EMAIL_1>")
user sees:       "I'll send it to jan@example.com."
tool gets:       send_mail(to="jan@example.com")
```

LangChain has no strategy for this (checked in langchain 1.5.2, the pinned version, and 1.7.0), so we would
write our own middleware.

### Where the mapping lives

The agent runs as several replicas, and the next turn (or an approval) may land on another one. So the
`token → value` map can't live in memory. **It doesn't need a new store**: put it in the agent state as an extra
key, `pii_vault`. The checkpointer saves the state in PostgreSQL, so:

- every replica reads the same map;
- it belongs to one chat (thread), so tokens are numbered per chat;
- deleting a chat (`DELETE /threads/{id}`, the nightly cleanup) deletes the map too.

### How it works: real values in the state, tokens only at the model

| Step | Hook | Does |
|---|---|---|
| 1 | `before_model` | Finds PII in the messages (user, tool results, a rejection reason). Gives each new value a token, the same value always the same token. Saves the map in `pii_vault`. |
| 2 | `wrap_model_call` | Replaces values with tokens **in the request only**. The model sees tokens; the state keeps the real text. |
| 3 | `after_model` | Replaces tokens with values in the model's answer: the text **and the tool-call arguments**. |
| 4 | executor | Replaces tokens in the **streamed** answer (see below). |

After step 3 everything downstream sees real values without any change: the MCP tools, the approval cards, the
progress steps, Deep Agents' file tools and the checkpoint.

### The tricky part: streaming

The executor streams the answer token by token *while* the model writes it, so before step 3 has run. Those
chunks still contain `<EMAIL_1>`. The executor's `AnswerBuffer` has to:

1. read `pii_vault` from the state at the start of the turn (`aget_state`, as `_plan` already does) and update
   it from the `updates` events during the turn;
2. replace tokens before sending a chunk;
3. hold back a half token at the end of a chunk (`…to <EMA`) until the next chunk completes it.

This copy in memory is fine for scaling: it lives for one turn on one replica, and a resumed turn reads it again
from the checkpoint.

### Watch out for

- **Detection.** Regex is cheap but finds only fixed patterns (email, phone, IBAN). Names and addresses need
  named-entity recognition: Microsoft Presidio (runs in the pod, makes the image much bigger) or Azure AI
  Language PII detection (a call per message: give it a timeout, see [TIMEOUTS.md](TIMEOUTS.md)).
- **Don't tokenize what the model must understand.** For this agent, a location is not PII to hide: the model
  needs to know "Ghent" is a Belgian city to call `get_weather` well and explain the forecast.
- **Token format.** Use something the model copies exactly (`<EMAIL_1>`) and say so in the system prompt. Long
  random strings (e.g. encrypted values as tokens) get copied wrongly.
- **Subagents.** Deep Agents' `task` subagent has its own middleware and state: add the middleware there too, or
  turn subagents off.
- **Logs and traces.** After step 3, tool arguments are real values again, so `guard_tool_calls` logs them. Check
  what the OpenTelemetry setup records for model and tool calls.
- **To try first.** Whether replacing a message by id in `after_model` works with Deep Agents' messages channel.

## Scenario C: keep PII out of the agent's storage

Here the agent must never store PII, not even in checkpoints. The BFF swaps values for tokens before it calls the
agent and restores them in what it receives, so the agent and the model only see tokens. But tools still need
real values, so the agent must read the same map: a separate vault (a PostgreSQL table or Redis) that both the
BFF and the agent use, with its own encryption, access rights and retention. Only go this way if a
data-protection requirement asks for it.

## Summary

| You want | Do |
|---|---|
| The model never sees PII, and doesn't need it | **A**: `PIIMiddleware`, a few lines |
| The model never sees PII, but tools and answers need the real value | **B**: own middleware, map in the agent state |
| No PII stored by the agent at all | **C**: tokenize in the BFF, shared vault |
