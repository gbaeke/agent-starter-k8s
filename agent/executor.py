"""Runs one A2A request against the deep agent.

  A2A contextId        ->  LangGraph thread_id (the conversation)
  WORKING + message    <-  progress steps (text part + data part with the step)
  streamed artifact    <-  model tokens
  "a2ui" artifact      <-  a card for a tool result, if the client draws A2UI (cards.py)
  INPUT_REQUIRED       <-  human-in-the-loop interrupt (approve / reject the tool calls)
  FAILED + message     <-  any error, as a message for the user (common.errors)

Whether a message is an approval decision is read from the checkpoint, not from
the task, so a lost task never breaks the conversation.
"""

import logging
import time
import uuid
from dataclasses import dataclass, field

from a2a.helpers import new_data_part, new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import TaskState
from google.protobuf.json_format import MessageToDict
from langchain_core.messages import AIMessageChunk
from langgraph.types import Command

import known_errors
from agent import AgentConfig
from cards import TurnContext, cards
from common import a2ui
from common.approvals import is_approval
from common.errors import InvalidInput, as_app_error
from common.validation import MAX_MESSAGE_CHARS, clean_text
from progress import THINKING, Step, StepTracker, fill, messages_in

log = logging.getLogger("executor")


@dataclass
class Turn:
    graph_input: object
    resumed: bool = False
    declined: bool = False
    replay: list[tuple[str, str]] = field(default_factory=list)
    context: TurnContext = field(default_factory=TurnContext)


def pending_actions(state) -> list[dict]:
    """The tool calls waiting for approval in a checkpoint, if any."""
    return [a for i in state.interrupts for a in (i.value or {}).get("action_requests", [])]


# The answer goes out in chunks of about this long, not per token: the A2A task store rewrites the whole task
# row (with the answer so far) for every chunk.
FLUSH_SECONDS = 0.15
FLUSH_CHARS = 400


@dataclass
class AnswerBuffer:
    """Collects answer tokens and sends them as one artifact chunk every FLUSH_SECONDS or FLUSH_CHARS."""

    updater: TaskUpdater
    artifact_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    text: str = ""
    sent: bool = False
    last: float = field(default_factory=time.monotonic)

    async def add(self, text: str) -> None:
        self.text += text
        if len(self.text) >= FLUSH_CHARS or time.monotonic() - self.last >= FLUSH_SECONDS:
            await self.flush()

    async def flush(self) -> None:
        if not self.text:
            return
        parts = [new_text_part(self.text)]
        await self.updater.add_artifact(parts, artifact_id=self.artifact_id, name="answer", append=self.sent)
        self.text, self.sent, self.last = "", True, time.monotonic()


class DeepAgentExecutor(AgentExecutor):
    def __init__(self, agent, config: AgentConfig, templates: dict[str, list[dict]] | None = None):
        self.agent = agent
        self.config = config
        self.templates = templates or {}

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task
        if task is None:
            if context.message is None:
                raise InvalidInput("The request has no message.")
            task = new_task_from_user_message(context.message)
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        log.info("turn context=%s task=%s", task.context_id, task.id)
        try:
            await self._run(context.get_user_input(), task.context_id, updater, self._turn_context(context))
        except Exception as exc:  # noqa: BLE001 - edge: every failure becomes a FAILED task
            error = as_app_error(exc, log, known_errors.classify)
            parts = [new_text_part(error.user_message), new_data_part({"error": error.to_dict()})]
            await updater.failed(updater.new_agent_message(parts))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")

    def _turn_context(self, context: RequestContext) -> TurnContext:
        """Cards only for a client that says, in this message, that it draws A2UI with the basic catalog."""
        metadata = MessageToDict(context.message.metadata) if context.message is not None else {}
        return TurnContext(cards=bool(self.templates) and a2ui.accepts(metadata))

    async def _run(self, user_input: str, context_id: str, updater: TaskUpdater, turn_context: TurnContext) -> None:
        text = clean_text(user_input, field="Message", max_len=MAX_MESSAGE_CHARS)
        thread = {"configurable": {"thread_id": context_id}}
        turn = await self._plan(thread, text)
        turn.context = turn_context
        await updater.start_work()
        # Updates right at the start of a resumed task reach the caller without their message,
        # so a resumed turn announces its first step when LangGraph replays the approved call.
        if not turn.resumed:
            await self._report(updater, THINKING)
        await self._stream(turn, thread, updater)
        await self._finish(thread, updater)

    async def _plan(self, thread: dict, text: str) -> Turn:
        actions = pending_actions(await self.agent.aget_state(thread))
        if not actions:
            return Turn({"messages": [{"role": "user", "content": text}]})
        approved = is_approval(text)
        decision = {"type": "approve"} if approved else {"type": "reject", "message": text}
        replay = [(a["name"], self._resume_text(a, approved)) for a in actions]
        log.info("resume decision=%s tools=%s", decision["type"], [a["name"] for a in actions])
        resume = Command(resume={"decisions": [decision] * len(actions)})
        return Turn(resume, resumed=True, declined=not approved, replay=replay)

    def _resume_text(self, action: dict, approved: bool) -> str:
        if not approved:
            return f"Not running {action['name']}, as you asked…"
        return fill(self.config.running.get(action["name"]) or f"Running {action['name']}…", action.get("args", {}))

    async def _stream(self, turn: Turn, thread: dict, updater: TaskUpdater) -> None:
        """Two LangGraph streams: "messages" for answer tokens, "updates" for finished steps."""
        tracker = StepTracker(self.config, turn.replay, declined=turn.declined)
        answer = AnswerBuffer(updater)
        stream = self.agent.astream(turn.graph_input, thread, stream_mode=["messages", "updates"], context=turn.context)
        async for mode, data in stream:
            if mode == "messages":
                chunk = data[0]
                if isinstance(chunk, AIMessageChunk) and chunk.text:
                    await answer.add(chunk.text)
                continue
            for step in tracker.steps(data):
                await answer.flush()  # keep text and steps in the order they happened
                await self._report(updater, step)
            if turn.context.cards:
                await self._send_cards(updater, messages_in(data), answer)
        await answer.flush()

    async def _send_cards(self, updater: TaskUpdater, messages: list, answer: AnswerBuffer) -> None:
        for card in cards(messages, self.templates):
            await answer.flush()
            part = new_data_part(card, media_type=a2ui.MIME_TYPE)
            part.metadata.update({"mimeType": a2ui.MIME_TYPE})  # where the A2UI A2A extension looks for it
            await updater.add_artifact([part], name="a2ui")

    async def _report(self, updater: TaskUpdater, step: Step) -> None:
        log.info("progress: %s", step.text)
        message = updater.new_agent_message([new_text_part(step.text), new_data_part(step.data)])
        await updater.update_status(TaskState.TASK_STATE_WORKING, message)

    async def _finish(self, thread: dict, updater: TaskUpdater) -> None:
        actions = pending_actions(await self.agent.aget_state(thread))
        if not actions:
            await updater.complete()
            return
        names = ", ".join(sorted({a["name"] for a in actions}))
        prompt = f"Approve {names}? Reply 'approve' or give a reason to reject."
        calls = [{"tool": a["name"], "args": a.get("args", {})} for a in actions]
        data = calls[0] | {"actions": calls}  # tool/args of the first call, all calls in "actions"
        await updater.requires_input(updater.new_agent_message([new_text_part(prompt), new_data_part(data)]))
