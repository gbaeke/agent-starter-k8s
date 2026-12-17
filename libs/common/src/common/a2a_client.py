"""A2A client shared by the BFF and the CLI: one turn in, simple events out.

Install with the `a2a` extra. The agent's protobuf stream events are reduced to
`AgentEvent`s, so callers never touch A2A types:

  status          progress text (+ `data` with the step, e.g. a tool call)
  token           a chunk of the answer
  app             an MCP Apps View to render (`data` = {resourceUri, html, tool, input, result})
  input_required  the agent waits for an approval (`data` = {tool, args})
  failed          the task failed (`text` is the user message)
  completed       the turn is done
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from a2a.client import A2ACardResolver, A2AClientError, ClientConfig, create_client
from a2a.helpers import get_text_parts, new_text_message
from a2a.types import AgentCard, GetTaskRequest, Role, SendMessageRequest, StreamResponse, TaskState
from a2a.utils.errors import TaskNotFoundError
from google.protobuf.json_format import MessageToDict

from common.errors import AppError, Unavailable, UpstreamError

# Quick connect, but a long wait between stream events: the agent is quiet while the model thinks.
STREAM_TIMEOUT = httpx.Timeout(10.0, read=300.0)
CARD_TIMEOUT = httpx.Timeout(10.0)
DELETE_TIMEOUT = httpx.Timeout(10.0)

Kind = Literal["status", "token", "app", "input_required", "failed", "completed"]
APP_ARTIFACT = "app"  # the agent's artifact name for an MCP Apps View (agent/apps.py)
_KINDS: dict[int, Kind] = {
    TaskState.TASK_STATE_WORKING: "status",
    TaskState.TASK_STATE_INPUT_REQUIRED: "input_required",
    TaskState.TASK_STATE_FAILED: "failed",
    TaskState.TASK_STATE_REJECTED: "failed",
    TaskState.TASK_STATE_CANCELED: "failed",
    TaskState.TASK_STATE_COMPLETED: "completed",
}


@dataclass(frozen=True)
class AgentEvent:
    kind: Kind
    text: str = ""
    task_id: str | None = None
    data: dict = field(default_factory=dict)


def _plain(value: Any) -> Any:
    """Protobuf Structs carry every number as a float; give whole numbers back as int (days=2, not 2.0)."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _data(parts) -> dict:
    """The first data part as a plain dict, or {}."""
    data = next((MessageToDict(p)["data"] for p in parts if p.HasField("data")), {})
    return _plain(data) if isinstance(data, dict) else {}


def to_event(event: StreamResponse) -> AgentEvent | None:
    """Reduce one A2A stream event to an AgentEvent, or None if the UI doesn't need it."""
    if event.HasField("artifact_update"):
        artifact = event.artifact_update.artifact
        if artifact.name == APP_ARTIFACT:
            return AgentEvent("app", data=_data(artifact.parts))
        return AgentEvent("token", "".join(get_text_parts(artifact.parts)))
    if not event.HasField("status_update"):
        return None
    update = event.status_update
    kind = _KINDS.get(update.status.state)
    parts = update.status.message.parts if update.status.HasField("message") else []
    text = "".join(get_text_parts(parts))
    if kind is None or (kind == "status" and not text):
        return None
    return AgentEvent(kind, text, update.task_id, _data(parts))


def _classify(exc: BaseException, agent: str) -> AppError | None:
    if isinstance(exc, httpx.TransportError | A2AClientError):
        return Unavailable(f"The {agent} is not reachable right now. Please try again shortly.", detail=repr(exc))
    if isinstance(exc, httpx.HTTPStatusError):
        return UpstreamError(f"The {agent} returned an error ({exc.response.status_code}).", detail=repr(exc))
    return None


def classify(agent: str = "agent"):
    """A classifier for `common.errors.as_app_error` that knows client-side A2A failures."""
    return lambda exc: _classify(exc, agent)


async def fetch_card(url: str) -> AgentCard:
    try:
        async with httpx.AsyncClient(timeout=CARD_TIMEOUT) as http:
            return await A2ACardResolver(httpx_client=http, base_url=url).get_agent_card()
    except Exception as exc:
        raise _classify(exc, "agent") or exc from exc


async def waits_for_input(agent_url: str, task_id: str) -> bool:
    """Whether the agent's task still waits for an approval (A2A GetTask). An unknown task doesn't."""
    try:
        async with httpx.AsyncClient(timeout=CARD_TIMEOUT) as http:
            client = await create_client(agent_url, client_config=ClientConfig(httpx_client=http))
            try:
                task = await client.get_task(GetTaskRequest(id=task_id))
            finally:
                await client.close()
    except TaskNotFoundError:
        return False
    except Exception as exc:
        raise _classify(exc, "agent") or exc from exc
    return task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED


async def delete_thread(agent_url: str, context_id: str) -> None:
    """Forget a conversation in the agent (its checkpoints and tasks).

    Not part of A2A: `DELETE /threads/{contextId}` is an extra endpoint of this project's A2A wrapper.
    Deleting an unknown conversation succeeds too.
    """
    try:
        async with httpx.AsyncClient(timeout=DELETE_TIMEOUT) as http:
            (await http.delete(f"{agent_url.rstrip('/')}/threads/{context_id}")).raise_for_status()
    except Exception as exc:
        raise _classify(exc, "agent") or exc from exc


class AgentConnection:
    """One HTTP connection to an agent; use `connect()` so it is always closed."""

    def __init__(self, client):
        self._client = client

    async def send(self, context_id: str, text: str, task_id: str | None = None) -> AsyncIterator[AgentEvent]:
        message = new_text_message(text, role=Role.ROLE_USER, context_id=context_id, task_id=task_id)
        async for raw in self._client.send_message(SendMessageRequest(message=message)):
            event = to_event(raw)
            if event is not None:
                yield event


@asynccontextmanager
async def connect(card_or_url: AgentCard | str) -> AsyncIterator[AgentConnection]:
    """Open a streaming A2A client. The A2A client doesn't close an httpx client it was given, so we do."""
    http = httpx.AsyncClient(timeout=STREAM_TIMEOUT)
    client = None
    try:
        client = await create_client(card_or_url, client_config=ClientConfig(streaming=True, httpx_client=http))
        yield AgentConnection(client)
    finally:
        if client is not None:
            await client.close()
        await http.aclose()
