"""Asking the agent whether a task still waits for an approval (after a decision may not have arrived)."""

import httpx
import pytest
from a2a.types import Task, TaskState, TaskStatus
from a2a.utils.errors import TaskNotFoundError

from common import a2a_client
from common.errors import Unavailable


def agent_answers(monkeypatch, answer: TaskState | Exception):
    class Client:
        async def get_task(self, request):
            assert request.id == "t1"
            if isinstance(answer, Exception):
                raise answer
            return Task(id="t1", context_id="c1", status=TaskStatus(state=answer))

        async def close(self):
            pass

    async def create_client(_url, client_config):
        return Client()

    monkeypatch.setattr(a2a_client, "create_client", create_client)


@pytest.mark.parametrize(
    ("state", "waits"),
    [(TaskState.TASK_STATE_INPUT_REQUIRED, True), (TaskState.TASK_STATE_COMPLETED, False),
     (TaskState.TASK_STATE_WORKING, False), (TaskNotFoundError(), False)],
)  # fmt: skip
async def test_waits_only_while_input_is_required(monkeypatch, state, waits):
    agent_answers(monkeypatch, state)
    assert await a2a_client.waits_for_input("http://agent", "t1") is waits


async def test_an_unreachable_agent_is_unavailable(monkeypatch):
    agent_answers(monkeypatch, httpx.ConnectError("refused"))
    with pytest.raises(Unavailable):
        await a2a_client.waits_for_input("http://agent", "t1")
