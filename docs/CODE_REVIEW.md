# Code review — 2026-12-17

**Repository** `agent-starter-k8s` · **Revision** `8df3a06`

The code is easy to follow, and the Python functions are well within the repository's complexity limit.
The main production risk is that the browser, BFF, agent and databases can disagree about which turn
is active, whether an approval was delivered or whether an answer finished.

**First priority:** give every turn a durable identity and require that identity when saving results.
Then make deletion, approval recovery and retries respect the same lifecycle. A separate, small fix
deserves immediate attention because a mistyped dry-run setting can cause real deletions.

## Status

Findings marked **✅ Done** or **◐ Partly done** below were fixed after the review; each says what changed
and in which commit. Everything else is still open.

| Finding | Status | Commit |
|---|---|---|
| M4. Invalid dry-run settings | ✅ Done | `48ce8a9` |
| H3. Failed approval | ◐ Partly done: reconciliation yes, binding decisions to one approval no | `014ab15` |
| H4. No deadline for a turn | ◐ Partly done: model call only | `014ab15` |
| H5. Failed persistence hides the error | ◐ Partly done: error always delivered, writes not yet idempotent | `014ab15` |
| H6. Partial response saved as complete | ✅ Done | `014ab15` |
| M1. Body limit depends on Content-Length | ✅ Done (no ingress limit yet) | `014ab15` |
| M3. Weather arrays of different lengths | ✅ Done | `014ab15` |
| Browser state | ✅ Done | see the section |

## Scope and evidence

The review covers the Python services, shared libraries, CLI, browser UI, Kubernetes manifests,
infrastructure and deployment scripts against the [coding rules](../CODING_RULES.md). No application
code was changed.

| Package | Unit tests | Pyright |
|---|---:|---|
| Common | 31 passed | Passed |
| MCP weather | 17 passed | Passed |
| Agent | 28 passed | Passed |
| BFF | 18 passed | Passed |
| CLI | No unit tests | Passed |
| **Total** | **94 passed** | **0 errors, 0 warnings** |

Ruff lint and formatting checks passed for all 50 Python files. The checks used the installed
package environments. Additional in-memory checks used synthetic data, stub stores and simulated
upstream failures. **Reproduced** below means the behavior occurred in one of those checks.
Concurrency and rollout scenarios are code-review findings. No live Kubernetes, PostgreSQL
integration, load or external model tests were run.

| Area | Assessment | Main observation |
|---|---|---|
| Simplicity and complexity | Strong | Small modules and a maximum Python McCabe score of 6 |
| DRY | Good | Shared validation and errors, repeated configuration parsing |
| Bounds and sanitization | Mixed | Good field validation, gaps in body, history and stream limits |
| Error handling | High priority | A second persistence failure can prevent error delivery |
| Timeouts and retries | High priority | No whole-turn deadline, inconsistent retry policies |
| Concurrency and idempotency | High priority | Late or duplicate work can change current state |
| Resource management | Needs work | Unbounded queues and frequent HTTP client creation |
| Observability | Good foundation | Sensitive content can enter traces and application logs |
| Kubernetes | Mixed | Good container hardening, incomplete shutdown guarantees |
| Testing | Good unit coverage of pure logic | Few checks of concurrent writes and partial failures |

## High-priority findings

### H1. An old turn can clear a newer turn's busy marker

[Busy check](../bff/store.py#L86-L95) · [Final write](../bff/store.py#L175-L194) · [Stream timeout](../libs/common/src/common/a2a_client.py#L26-L29)

The BFF considers a turn active for ten minutes. The five-minute stream read timeout measures
inactivity. Progress events can keep a turn running beyond ten minutes.

| Elapsed time | Possible event |
|---|---|
| 00:00 | Turn A starts. |
| 09:59 | A is still sending progress. |
| 10:01 | The busy marker expires and another replica accepts turn B. |
| 10:05 | A finishes. Its update matches only the chat ID, so it clears B's marker and writes its own pending task ID. |
| 10:06 | A third turn can start while B is still running. |

Store an execution ID with the busy marker. Require the active ID in the final update and discard
stale results when no row matches. Enforce a deadline shorter than the busy period. Serialize
agent execution per context as well, since direct A2A callers bypass the BFF.

### H2. Deletion and retention can race with new messages

[Delete route](../bff/main.py#L156-L162) · [Store operations](../bff/store.py#L139-L147) · [BFF cleanup](../bff/maintenance.py#L42-L51) · [Agent cleanup](../agent/maintenance.py#L54-L61) · [Agent deletion](../agent/threads.py#L49-L55)

The idle check, agent deletion and local deletion are separate operations. Another replica can accept
a message between them. Cleanup also selects candidates before deleting them, so a recently revived
conversation can still be removed. Agent checkpoints and A2A tasks are deleted in separate steps.

Claim deletion atomically while checking ownership, activity and retention eligibility. A durable
`deleting` state should block new turns and let a later worker finish partial deletion. Coordinate
this with agent-side writers. Keep database transactions short and release them before HTTP calls.

### H3. A failed approval can leave the agent waiting after the UI records a decision — ◐ Partly done

> **◐ Partly done** (`014ab15`). When an approval turn fails, the BFF asks the agent (A2A GetTask) whether
> the task still waits for input. If it does, or the agent can't be reached, the pending task is kept and the
> card is reopened (decision back to `null`); the web UI reloads the chat after a failed decision. Checked live:
> with the agent scaled to 0, approving reopened the card, and approving again later completed the turn.
> A card's decision now also goes to the card's own chat (see *Browser state*). **Still open:** binding a
> decision to one task, so an old card in the same chat can't answer a newer approval.

**Reproduced** · [Decision write](../bff/store.py#L155-L173) · [Stream failure](../bff/stream.py#L84-L99) · [Agent resume](../agent/executor.py#L114-L123)

The BFF marks the approval card decided before contacting the agent. A simulated connection failure
caused the error record to replace the pending task ID with `None`. If the agent never received the
decision, its checkpoint still expects one. The next ordinary message can be treated as a rejection.

Keep the task ID and record the decision as awaiting confirmation. When delivery is uncertain,
reconcile with the agent before accepting another decision. Bind each decision to its intended
task and approval so stale browser cards cannot answer a newer prompt.

### H4. No deadline covers an entire turn — ◐ Partly done

> **◐ Partly done** (`014ab15`). The model call now has a 60 s timeout and one retry, set in
> `agent/agent.py` instead of the SDK defaults; [TIMEOUTS.md](TIMEOUTS.md) is updated.
> **Still open:** the whole-turn deadline, database connection and statement timeouts, MCP tool timeout,
> cancellation and deadline propagation.

[Model initialization](../agent/agent.py#L93-L102) · [Execution and cancellation](../agent/executor.py#L99-L112) · [Agent pools](../agent/threads.py#L31-L46) · [BFF pool](../bff/store.py#L66-L78) · [Timeout proposal](TIMEOUTS.md#L36-L47)

The model integration has no explicit application timeout. Local inspection of the configured
async client showed `Timeout(timeout=None)` and two retries. The timeout proposal lists a ten-minute
SDK default. The effective per-request timeout remains unverified. Neither a database statement
deadline nor an overall turn deadline is configured, and the agent's cancel operation is unsupported.

Start with the following budgets and tune them under load. Include retries and backoff in the time
remaining for each turn. Propagate deadlines across services and reserve time to persist the outcome.

| Operation | Suggested starting limit |
|---|---:|
| Acquire database connection | 5 s |
| Database statement | 10 s |
| Open-Meteo request | 5 s |
| MCP tool invocation | 30 s |
| Model invocation | 60–90 s |
| Entire agent turn | 240 s |
| Entire BFF turn | 300 s |

### H5. Failed persistence can prevent the browser from receiving an error — ◐ Partly done

> **◐ Partly done** (`014ab15`). Saving an unfinished turn never raises any more: a store failure is logged
> and the SSE error event is still sent. **Still open:** idempotent final writes and an execution ID in the
> log; both need the turn identity from H1/H7.

**Reproduced** · [Background turn](../bff/stream.py#L84-L105)

When the initial save failed, the exception handler tried to save again through the same store.
The second timeout escaped the task before it enqueued the SSE error. The consumer received a
partial token and an end-of-stream marker. A busy marker may remain until expiry. If the first
commit succeeded and only its acknowledgement was lost, another insert could duplicate messages.

Separate persistence from notification. Guarantee terminal notification even when the store is
unavailable, log the secondary failure with the execution ID, and make final writes idempotent.

### H6. A partial response can be saved as complete — ✅ Done

> **✅ Done** (`014ab15`). A turn counts as successful only after a `completed` or `input_required` event.
> A stream that ends without one is saved with the error "The agent stopped before the answer was complete"
> (code `agent_incomplete`). The test double now ends with `completed`, and there are tests for completion,
> approval, failure and early termination.

**Reproduced** · [Event conversion](../bff/stream.py#L47-L62) · [Stream completion](../bff/stream.py#L88-L93) · [Test double](../bff/tests/test_stream.py#L24-L35)

A simulated agent emitted one partial token and ended without a terminal status. The BFF saved
the answer and emitted `done`. The current success tests also use a token-only stream.

Require an explicit `completed` or `input_required` event before treating a turn as successful.
Record premature end-of-stream as interrupted. Test normal completion, approval, failure and
premature termination separately.

### H7. Retrying a message can execute it twice

[Message route](../bff/main.py#L165-L172) · [Message transaction](../bff/store.py#L149-L173) · [A2A send](../libs/common/src/common/a2a_client.py#L115-L120)

The busy check prevents many overlapping submissions. Once the first turn finishes, a caller
retrying after a lost response can create another message and incur another model call.
Future tools with side effects would increase the impact.

Accept a client-generated operation ID, enforce uniqueness per chat and return the existing
execution on a duplicate submission. Propagate the same logical ID to the agent and any tools
that support deduplication.

### M4. Invalid dry-run settings enable real deletion — ✅ Done

> **✅ Done** (`48ce8a9`). `common.settings.env_bool` accepts only `true`/`false` (any case) and stops the
> process with a configuration error otherwise. Used for `DRY_RUN`, `COOKIE_SECURE` and
> `TELEMETRY_RECORD_CONTENT`. Tests show that `DRY_RUN=yes` or `ture` exits before a store is opened.

**High operational risk · Reproduced** · [BFF settings](../bff/maintenance.py#L31-L39) · [Agent settings](../agent/maintenance.py#L36-L43)

Both jobs treat every nonempty value other than case-insensitive `true` as false. The check confirmed
that `DRY_RUN=yes` disables dry run. The same applies to `1` and misspellings such as `ture`.
The impact is especially serious with zero-day retention.

Add a strict shared boolean parser that rejects unrecognized values at startup. Use it for
`DRY_RUN`, `COOKIE_SECURE` and `TELEMETRY_RECORD_CONTENT`. Test that invalid settings stop a job
before it opens a store or contacts the agent.

## Bounds checking and input sanitization

The [shared validation module](../libs/common/src/common/validation.py) handles Unicode NFC normalization,
control-character removal, length checks, integer ranges and UUID parsing. Database queries use
parameters. The browser uses escaping, `textContent` and DOMPurify for Markdown.

### M1. The 64 KiB body limit depends on Content-Length — ✅ Done

> **✅ Done** (`014ab15`). The BFF's `BodyLimit` middleware reads the body itself, counting bytes as they
> arrive, and rejects more than 64 KiB with or without a Content-Length header. Checked live with a chunked
> request. FastAPI's own `max_body_size` was tried first but answers in plain text, not in the JSON error shape.
> **Still open:** an ingress limit (for AKS).

**Reproduced** · [BodyLimit middleware](../bff/main.py#L70-L81)

The same 66,030-byte JSON body was rejected with a declared length and reached the stub store
when streamed without a length header. The text field was short, so its character limit did not
protect the request parser. Count cumulative bytes as the body arrives and add an ingress limit.

### M2. Memory and concurrency have several unbounded paths

| Resource | Consequence | Suggested control |
|---|---|---|
| [SSE queue](../bff/stream.py#L74-L81) | Events accumulate after a browser disconnects | Detach the consumer and stop enqueueing while persistence continues |
| [Background turns](../bff/stream.py#L28-L29) | Too many simultaneous model calls | Enforce per-replica and per-caller admission limits |
| [Answer and progress](../bff/stream.py#L47-L54) | Memory grows for the duration of a turn | Bound output bytes, steps and tool calls |
| [Chat history](../bff/store.py#L130-L137) | Every load retrieves all messages | Use cursor pagination and a lightweight status query for polling |
| [Approval actions](../agent/executor.py#L44-L46) and [tool arguments](../agent/progress.py#L89-L105) | Per-turn state can grow unchecked | Cap action count and payload sizes |
| [Stress-test tasks](../cli/stress.py#L37-L45) | All coroutines are created up front and zero concurrency stalls work | Validate positive bounded arguments and use a worker pool |

A bounded queue alone can stall a disconnected turn forever if the producer waits for space.
Handle consumer departure explicitly.

### M3. Weather response parsing assumes matching array lengths — ✅ Done

> **✅ Done** (`014ab15`). Daily columns of a different length than `time`, and replies that are not a JSON
> object, raise `UpstreamError`; a missing column is `None` on every day. Coordinates and field types are not
> validated separately.

**Reproduced** · [JSON conversion](../mcp-weather/weather.py#L80-L85) · [Daily forecast](../mcp-weather/weather.py#L108-L117)

Two dates and one maximum-temperature value produced an `IndexError`. The fallback covers missing
or empty arrays but misses short, nonempty arrays. Validate JSON shape, field types, coordinates,
array lengths and forecast size. Map malformed responses to `UpstreamError` and distinguish
optional missing measurements from unusable data.

### M5. Context identifiers have inconsistent validation

[A2A executor](../agent/executor.py#L83-L105) · [Deletion endpoint](../agent/main.py#L113-L118)

The executor uses the task context ID as the thread ID while deletion requires a UUID.
Define and enforce the same identifier contract for creation, lookup and deletion. Bound the
number and size of A2A parts and metadata before storing or processing them.

### M6. A geographic qualifier can be silently ignored

**Reproduced** · [Place selection](../mcp-weather/weather.py#L88-L105)

When no country or region matches the supplied qualifier, the first candidate wins. A lookup
qualified with Ohio accepted a Belgian candidate in the isolated check. Ask for clarification
or return a location error when the user explicitly supplied an unmatched qualifier.

## Retries, connection reuse and error classification

### M7. Startup retries mask permanent failures

[Agent startup](../agent/main.py#L97-L105) retries all agent construction exceptions 30 times at fixed
intervals, then attributes the failure to MCP reachability. Retry only transient discovery failures,
fail early on permanent configuration errors, add bounded backoff with jitter and preserve the cause.

### M8. Retry policies vary by dependency

| Operation | Current behavior | Recommendation |
|---|---|---|
| [Weather GET](../mcp-weather/weather.py#L66-L77) | One immediate retry on transport errors and 5xx | Keep the cap and add jitter |
| [Card GET and thread DELETE](../libs/common/src/common/a2a_client.py#L88-L106) | No explicit retry | Allow one transient retry where the operation remains idempotent |
| A2A message POST | No explicit retry | Establish deduplication before automatic replay |
| Model invocation | ~~Two configured SDK retries~~ One retry, 60 s timeout (`014ab15`) | Configure explicitly within the turn budget and repository policy |
| Database writes | Error path may repeat persistence | Make writes idempotent and reconcile ambiguous commits |

### M9. The BFF repeatedly creates HTTP clients

[A2A client lifecycle](../libs/common/src/common/a2a_client.py#L88-L134) creates separate clients for
card retrieval, each deletion and each streaming connection. Cleanup pays this cost per chat.
Use lifespan-managed clients with connection limits and pool timeouts. Consider a short-lived
card cache while keeping the ability to discover updated agent endpoints.

### M10. Error categories are lost between services

[Agent failure payload](../agent/executor.py#L94-L97) · [BFF translation](../bff/stream.py#L60-L61) · [Client classifier](../libs/common/src/common/a2a_client.py#L75-L85) · [CLI handling](../cli/chat.py#L39-L48)

The BFF replaces structured agent error codes with `agent_failed`. The client classifier groups
all A2A client errors under availability, including protocol failures. The CLI catches `AppError`
while streaming can expose raw SDK exceptions. Translate errors at the shared client boundary,
preserve known safe codes and distinguish transient transport failures from permanent errors.

## Simplicity, DRY and cyclomatic complexity

Ruff's McCabe check was run with a temporary command-line threshold of zero to measure the
distribution. The configured threshold remains 8. The measurement covers Python, including tests.

| Complexity | Functions |
|---:|---:|
| 1 | 155 |
| 2 | 40 |
| 3 | 21 |
| 4 | 12 |
| 5 | 4 |
| 6 | 1 |
| 7 or higher | 0 |

**233 functions**, mean **1.60**, maximum **6**. About **93%** scored three or less.

| Highest-scoring functions | Score |
|---|---:|
| [Store.save_turn](../bff/store.py#L175) | 6 |
| [get_json](../mcp-weather/weather.py#L66) | 5 |
| [to_sse](../bff/stream.py#L47) | 5 |
| [StepTracker.steps](../agent/progress.py#L95) | 5 |
| [DeepAgentExecutor._stream](../agent/executor.py#L130) | 5 |

Keep the existing threshold and focused modules. Shared validation, logging, errors, telemetry and
A2A communication already reduce duplication. The most useful remaining extractions are strict
boolean parsing, common cleanup settings, timeout policy and client error translation.
Use one source for the [retention values](../deploy/k8s/base/weather/config.yaml#L18-L33) that must
match across services. Generic repository or service base classes would add little here.

### Browser state — ✅ Done

> **✅ Done.** Each answer remembers the chat it was sent in and only draws while its bubble is on screen, so an
> answer or approval card never appears in another chat, and a card's decision goes to the card's own chat.
> "Busy" is per chat: another chat can be used while one answers. An older `openChat` that answers late is
> ignored. Checked in the browser: a question in chat A, a switch to chat B, and the approval of A's card
> while B was still answering all stayed in their own chat.

[Open chat](../bff/static/index.html#L311-L322) · [Polling](../bff/static/index.html#L327-L339) · [Sending](../bff/static/index.html#L357-L383) · [Approval cards](../bff/static/index.html#L387-L405)

The UI shares mutable `current` and `busy` variables across asynchronous callbacks. After navigation,
a late approval can appear in the newly selected chat. Its button then sends the decision using
the current chat ID. Capture the originating chat, task and turn IDs, ignore stale render callbacks
and keep busy state per chat. Separate rendering, streaming and navigation without adding a framework.

## Kubernetes and operations

The manifests already include non-root execution, read-only filesystems, dropped capabilities,
resource limits, topology spreading and CronJob failure policies.

### Shutdown timing

[BFF lifespan](../bff/main.py#L59-L64) · [Turn drain](../bff/stream.py#L108-L116) · [Deployment](../deploy/k8s/base/weather/bff.yaml#L25-L29) · [Pre-stop hook](../deploy/k8s/base/weather/hardening.yaml#L25-L26)

Kubernetes allows 60 seconds including a five-second pre-stop delay. The BFF allows 45 seconds
for background turns during lifespan shutdown. The installed Uvicorn implementation waits for
active connections before invoking that hook. A long-lived SSE connection can consume the grace
period before the turn drain begins. Explicitly budget connection draining, cancellation and final
database writes, then test a rollout with an active stream.

| Observation | Recommended action |
|---|---|
| [Readiness and liveness](../deploy/k8s/base/weather/bff.yaml#L36-L41) share an unconditional response | Separate local process health from readiness to serve traffic |
| [BFF](../bff/store.py#L67-L76) and [agent](../agent/threads.py#L31-L43) initialize schemas on startup | Serialize migrations or use a dedicated deployment job |
| SQLAlchemy pool overflow is implicit | Set an explicit connection budget across replicas, pools and jobs |
| Cleanup deletes chats sequentially | Reuse connections and introduce bounded concurrency after deletion is safe |
| [Retention query](../agent/threads.py#L62-L76) aggregates task history on each page | Measure query plans and consider indexed activity records |
| [PgBouncer](../deploy/k8s/base/postgres/pgbouncer.yaml#L37-L43) has one replica | Address the single point of failure before production |
| No NetworkPolicies in the supplied deployment | Restrict service-to-service traffic before deploying to a shared cluster |

## Security and observability

[Tool logging](../agent/agent.py#L72-L76) · [Weather logging](../mcp-weather/server.py#L54-L57) · [Telemetry configuration](../deploy/k8s/base/weather/config.yaml#L14-L17)

Tool arguments and locations are logged at INFO. The example configuration also enables content
recording in traces. Turning off telemetry content capture leaves explicit application logging in
place. Default to metadata-only logs, allowlist safe fields, redact sensitive values and bound
payload sizes. Include exported telemetry in retention decisions.

The [anonymous owner cookie](../bff/identity.py#L1-L7) separates browser histories. Authentication is
explicitly outside the example's scope. Before wider deployment, authenticate callers and authorize
thread deletion, define A2A and MCP trust boundaries, and add integrity checks or self-host the
[browser dependencies](../bff/static/index.html#L10-L12). See the [authentication](AUTH.md)
and [AKS](AKS.md) plans.

## Regression tests to add

| Priority | Scenario | Expected result | Status |
|---|---|---|---|
| P0 | Two replicas submit to one chat or an expired turn finishes late | Only the active execution can update current state | Open |
| P0 | A new message races with deletion or retention | Exactly one operation claims the chat | Open |
| P0 | Approval delivery fails before or after remote acceptance | The decision is reconciled without loss or duplicate execution | ◐ Unit tests + live check for delivery that fails before acceptance |
| P0 | Both persistence attempts fail | The client receives a terminal error and the failure is observable | ✅ `bff/tests/test_stream.py` |
| P0 | A2A stream ends without terminal status | Partial output is marked interrupted | ✅ `bff/tests/test_stream.py` |
| P0 | Dry-run setting is misspelled | Job exits before destructive work | ✅ `*/tests/test_maintenance.py` |
| P1 | Body without a length header exceeds the limit | Request is rejected before reaching the store | ✅ `bff/tests/test_bff.py` |
| P1 | Message response or database commit acknowledgement is lost | Replaying the operation creates no duplicate messages | Open |
| P1 | Browser disconnects during a large answer or a pod receives SIGTERM | Memory stays bounded and the turn reaches a recoverable state | Open |
| P1 | Weather API returns malformed JSON or uneven arrays | A clear upstream error reaches the caller | ✅ `mcp-weather/tests/test_weather.py` |
| P1 | Browser switches chats during approval | The card and decision stay bound to the original chat | ◐ Checked by hand in the browser; no automated browser test |
| P2 | Large histories, cleanup batches and invalid stress-test arguments | Resource use stays bounded and invalid arguments fail fast | Open |

Use real PostgreSQL integration tests for transaction and locking guarantees, simulated network
failures for delivery uncertainty, and browser tests for navigation and stale callbacks.

## Recommended implementation order

| Phase | Work | Relative effort | Status |
|---|---|---|---|
| 1. Data integrity | Strict dry-run parsing, turn IDs, conditional writes, deletion claims and approval reconciliation | Medium–large | ◐ Dry-run parsing and approval reconciliation done |
| 2. Failure handling | Explicit terminal states, guaranteed error notification and idempotent persistence | Medium | ◐ Terminal states and error notification done |
| 3. Resilience | Deadlines, cancellation, database timeouts and retry classification | Medium | ◐ Model timeout and retries only |
| 4. Resource protection | Admission control, bounded queues, history pagination and byte limits | Medium | ◐ Request body limit only |
| 5. Operations | Shutdown, readiness, connection budgets and network restrictions | Medium | Open |
| 6. Maintainability | Shared settings, browser state separation and telemetry redaction | Small–medium | ◐ Shared boolean settings and browser state done |

The most useful acceptance criterion is that a late, repeated or interrupted operation cannot
silently change the outcome of another turn. Prove that across replicas before expanding the
starter with agents that perform side effects.
