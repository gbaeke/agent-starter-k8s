"""One chat turn: call the agent over A2A and stream simple UI events as Server-Sent Events.

UI events (JSON in `data:` lines):
  status    {text, step}             progress: what the agent is doing (step = tool call details)
  token     {text}                   a chunk of the answer
  a2ui      {messages}               a card: A2UI messages for the page to draw (common.a2ui)
  approval  {text, action, actions}  the agent waits for an approval
  error     {code, message}          anything that went wrong, with a message for the user
  done      {}                       the turn is over

A turn runs in its own task, not in the request: when the browser goes away, the turn still finishes and
is saved, so the answer is there when the user comes back. Until then the chat is `answering`.
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass, field

from common import a2a_client, a2ui
from common.a2a_client import AgentEvent, Extras
from common.errors import NotFound, UpstreamError, as_app_error
from store import Store, TurnRecord

log = logging.getLogger("stream")
INTERRUPTED = "The service restarted before the answer was complete. Ask again to see it."
SHUTDOWN_WAIT_SECONDS = 45  # on shutdown, how long running turns may finish (grace period: 60)
_turns: set[asyncio.Task] = set()  # running turns; also keeps a reference, so none is garbage-collected


def sse(event_type: str, **payload) -> str:
    return f"data: {json.dumps({'type': event_type, **payload})}\n\n"


@dataclass
class TurnState:
    answer: str = ""
    steps: list[str] = field(default_factory=list)
    cards: list[list[dict]] = field(default_factory=list)
    approval: dict | None = None
    pending_task_id: str | None = None

    def record(self, error: str | None = None) -> TurnRecord:
        return TurnRecord(self.answer, tuple(self.steps), self.approval, error, self.pending_task_id, tuple(self.cards))


def to_sse(event: AgentEvent, state: TurnState) -> str:
    """Update the turn state with one agent event and render it for the UI."""
    if event.kind == "token":
        state.answer += event.text
        return sse("token", text=event.text)
    if event.kind == "a2ui":
        state.cards.append(event.data["messages"])
        return sse("a2ui", messages=event.data["messages"])
    if event.kind == "status":
        state.steps.append(event.text)
        return sse("status", text=event.text, step=event.data)
    if event.kind == "input_required":
        actions = event.data.get("actions") or [event.data]
        state.approval = {"text": event.text, "action": actions[0], "actions": actions}
        state.pending_task_id = event.task_id
        return sse("approval", **state.approval)
    if event.kind == "failed":
        raise UpstreamError(event.text or "The agent could not finish this request.", code="agent_failed")
    return ""  # completed: `done` follows when the stream ends


@dataclass(frozen=True)
class Turn:
    """A turn whose message `record_user_message` already stored; `pending` = the approval it answers."""

    chat_id: str
    text: str
    pending: str | None = None
    action: dict | None = None  # an A2UI action from a card, sent along as a data part


def extras(turn: Turn) -> Extras:
    """Every message says this page draws A2UI cards; a click on a card also sends its action."""
    actions = [{"version": a2ui.VERSION, "action": turn.action}] if turn.action else []
    return Extras(metadata=a2ui.renderer_capabilities(), data=actions, media_type=a2ui.MIME_TYPE)


async def run_turn(store: Store, agent_url: str, turn: Turn) -> AsyncGenerator[str]:
    """Stream one turn. The browser only listens: leaving stops the listening, not the turn."""
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    task = asyncio.create_task(_drive(store, agent_url, turn, queue))
    _turns.add(task)
    task.add_done_callback(_turns.discard)
    while (chunk := await queue.get()) is not None:
        yield chunk


async def _drive(store: Store, agent_url: str, turn: Turn, queue: asyncio.Queue[str | None]) -> None:
    """The turn itself. Every way out saves it, which also ends the chat's `answering` mark."""
    state, saved = TurnState(), False
    try:
        async with a2a_client.connect(agent_url) as agent:
            async for event in agent.send(turn.chat_id, turn.text, task_id=turn.pending, extras=extras(turn)):
                queue.put_nowait(to_sse(event, state))
        await store.save_turn(turn.chat_id, state.record())
        saved = True
        queue.put_nowait(sse("done"))
    except Exception as exc:  # noqa: BLE001 - edge: every failure becomes an SSE error event
        error = as_app_error(exc, log, a2a_client.classify("weather agent"))
        saved = True
        with suppress(NotFound):  # the chat is gone (that may be the error): nothing to save it in
            await store.save_turn(turn.chat_id, state.record(error.user_message))
        queue.put_nowait(sse("error", **error.to_dict()))
    finally:
        if not saved:  # cancelled: the BFF is shutting down and the turn didn't finish in time
            log.warning("turn interrupted chat=%s", turn.chat_id)
            with suppress(NotFound):
                await asyncio.shield(store.save_turn(turn.chat_id, state.record(INTERRUPTED)))
        queue.put_nowait(None)


async def finish_running_turns() -> None:
    """On shutdown: let running turns finish (and save) for a while, then cancel the rest."""
    if not _turns:
        return
    log.info("waiting for %s running turns", len(_turns))
    _done, late = await asyncio.wait(set(_turns), timeout=SHUTDOWN_WAIT_SECONDS)
    for task in late:
        task.cancel()
    await asyncio.gather(*late, return_exceptions=True)
