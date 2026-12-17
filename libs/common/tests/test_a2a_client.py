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

from common.a2a_client import to_event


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


def test_app_artifact_becomes_an_app_event():
    update = TaskArtifactUpdateEvent(task_id="t1", context_id="c1")
    update.artifact.name = "app"
    update.artifact.parts.append(
        new_data_part({"resourceUri": "ui://weather/forecast.html", "html": "<p>", "input": {"days": 2}})
    )
    ev = to_event(StreamResponse(artifact_update=update))
    assert ev is not None and ev.kind == "app"
    assert ev.data == {"resourceUri": "ui://weather/forecast.html", "html": "<p>", "input": {"days": 2}}
