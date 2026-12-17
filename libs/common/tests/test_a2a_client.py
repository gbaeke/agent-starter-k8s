from a2a.helpers import new_data_part, new_text_part
from a2a.types import (
    Message,
    Role,
    StreamResponse,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from google.protobuf.json_format import MessageToDict

from common import a2ui
from common.a2a_client import AgentConnection, Extras, to_event


def status(state, *parts) -> StreamResponse:
    msg = Message(role=Role.ROLE_AGENT, message_id="m", parts=list(parts))
    update = TaskStatusUpdateEvent(task_id="t1", context_id="c1", status=TaskStatus(state=state, message=msg))
    return StreamResponse(status_update=update)


def test_progress_with_step_data():
    step = new_data_part({"tool": "get_weather", "args": {"days": 2, "lat": 51.5}})
    ev = to_event(status(TaskState.TASK_STATE_WORKING, new_text_part("Looking up…"), step))
    assert (
        ev is not None
        and ev.kind == "status"
        and ev.text == "Looking up…"
        and ev.data == {"tool": "get_weather", "args": {"days": 2, "lat": 51.5}}
    )


def test_working_without_text_is_skipped():
    assert to_event(status(TaskState.TASK_STATE_WORKING)) is None


def test_failed_and_completed():
    failed = to_event(status(TaskState.TASK_STATE_FAILED, new_text_part("The model is unreachable.")))
    assert failed is not None and failed.kind == "failed" and failed.text == "The model is unreachable."
    done = to_event(status(TaskState.TASK_STATE_COMPLETED))
    assert done is not None and done.kind == "completed"


def test_token():
    update = TaskArtifactUpdateEvent(task_id="t1", context_id="c1")
    update.artifact.parts.append(new_text_part("Sunny"))
    ev = to_event(StreamResponse(artifact_update=update))
    assert ev is not None and ev.kind == "token" and ev.text == "Sunny"


def test_a2ui_artifact_becomes_an_a2ui_event():
    messages = [
        {"version": "1.0", "createSurface": {"surfaceId": "s1", "catalogId": "c"}},
        {"version": "1.0", "updateDataModel": {"surfaceId": "s1", "path": "/", "value": {"days": 2}}},
    ]
    update = TaskArtifactUpdateEvent(task_id="t1", context_id="c1")
    part = new_data_part(messages, media_type="application/a2ui+json")
    update.artifact.parts.append(part)
    ev = to_event(StreamResponse(artifact_update=update))
    assert ev is not None and ev.kind == "a2ui" and ev.data == {"messages": messages}


def test_a2ui_found_by_metadata_mime_type_too():
    update = TaskArtifactUpdateEvent(task_id="t1", context_id="c1")
    part = new_data_part([{"version": "1.0", "deleteSurface": {"surfaceId": "s1"}}])
    part.metadata.update({"mimeType": "application/a2ui+json"})
    update.artifact.parts.append(part)
    ev = to_event(StreamResponse(artifact_update=update))
    assert ev is not None and ev.kind == "a2ui"


async def test_extras_ride_on_the_message():
    sent = []

    class FakeClient:
        async def send_message(self, request):
            sent.append(request.message)
            return
            yield  # an async generator that yields nothing

    extras = Extras(
        metadata=a2ui.renderer_capabilities(),
        data=[{"version": "1.0", "action": {"name": "x"}}],
        media_type=a2ui.MIME_TYPE,
    )
    async for _ in AgentConnection(FakeClient()).send("ctx", "hi", extras=extras):
        pass
    (message,) = sent
    assert a2ui.accepts(MessageToDict(message.metadata))
    text, data = message.parts
    assert text.text == "hi" and data.media_type == a2ui.MIME_TYPE and data.metadata["mimeType"] == a2ui.MIME_TYPE
