"""How a turn ends: every way out saves it (which ends the chat's `answering` mark)."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx
import pytest

import stream
from common.a2a_client import AgentEvent
from common.errors import NotFound
from store import CHAT_DELETED


class FakeStore:
    def __init__(self, gone: bool = False, broken: bool = False):
        self.saved: list[Any] = []
        self.reopened: list[str] = []
        self.gone = gone
        self.broken = broken

    async def save_turn(self, _chat_id, turn):
        if self.gone:
            raise NotFound(CHAT_DELETED, code="chat_deleted")
        if self.broken:
            raise TimeoutError("database did not answer")
        self.saved.append(turn)

    async def reopen_approval(self, chat_id):
        self.reopened.append(chat_id)


COMPLETED = AgentEvent("completed")


def fake_agent(monkeypatch, tokens: list[str], delay: float = 0, end: AgentEvent | None = COMPLETED):
    """An agent that streams `tokens`, then `end` (None: the stream just stops without saying the turn is over)."""

    class Agent:
        async def send(self, *_args, **_kwargs):
            for text in tokens:
                await asyncio.sleep(delay)
                yield AgentEvent(kind="token", text=text)
            if end is not None:
                yield end

    @asynccontextmanager
    async def connect(_url):
        yield Agent()

    monkeypatch.setattr(stream.a2a_client, "connect", connect)


def turn(store: FakeStore, pending: str | None = None):
    return stream.run_turn(cast(Any, store), "http://agent", stream.Turn("c1", "hi", pending))


def unreachable_agent(monkeypatch):
    @asynccontextmanager
    async def connect(_url):
        raise httpx.ConnectError("refused")
        yield

    monkeypatch.setattr(stream.a2a_client, "connect", connect)


def agent_task_waits(monkeypatch, waits: bool | Exception):
    async def waits_for_input(_url, _task_id):
        if isinstance(waits, Exception):
            raise waits
        return waits

    monkeypatch.setattr(stream.a2a_client, "waits_for_input", waits_for_input)


async def test_a_deleted_chat_ends_with_a_clear_error(monkeypatch):
    fake_agent(monkeypatch, ["Sunny"])
    events = [e async for e in turn(FakeStore(gone=True))]
    assert '"chat_deleted"' in events[-1]
    assert CHAT_DELETED in events[-1]


async def test_the_turn_finishes_when_the_browser_goes_away(monkeypatch):
    fake_agent(monkeypatch, ["Sun", "ny"], delay=0.01)
    store = FakeStore()
    events = turn(store)
    assert "Sun" in await anext(events)
    await events.aclose()  # the browser went away
    await asyncio.wait(set(stream._turns))
    assert store.saved[0].answer == "Sunny"
    assert store.saved[0].error is None


async def test_shutdown_cancels_slow_turns_and_saves_them(monkeypatch):
    fake_agent(monkeypatch, ["Sun", "ny"], delay=1)
    monkeypatch.setattr(stream, "SHUTDOWN_WAIT_SECONDS", 0.05)
    store = FakeStore()
    events = turn(store)
    first = asyncio.ensure_future(anext(events))  # starts the turn
    await asyncio.sleep(0)
    await stream.finish_running_turns()
    first.cancel()
    assert store.saved[0].error == stream.INTERRUPTED


async def test_a_complete_turn_is_saved_once(monkeypatch):
    fake_agent(monkeypatch, ["Sunny"])
    store = FakeStore()
    events = [e async for e in turn(store)]
    assert "done" in events[-1]
    assert len(store.saved) == 1


async def test_a_stream_that_stops_early_is_not_saved_as_complete(monkeypatch):
    fake_agent(monkeypatch, ["Sun"], end=None)
    store = FakeStore()
    events = [e async for e in turn(store)]
    assert '"agent_incomplete"' in events[-1]
    assert store.saved[0].answer == "Sun"
    assert store.saved[0].error == stream.INCOMPLETE


async def test_the_error_reaches_the_browser_when_saving_fails(monkeypatch):
    fake_agent(monkeypatch, ["Sunny"])
    events = [e async for e in turn(FakeStore(broken=True))]
    assert '"type": "error"' in events[-1]


@pytest.mark.parametrize(("waits", "reopened"), [(True, True), (False, False), (httpx.ConnectError("down"), True)])
async def test_a_failed_decision_reopens_the_card_while_the_agent_still_waits(monkeypatch, waits, reopened):
    unreachable_agent(monkeypatch)
    agent_task_waits(monkeypatch, waits)
    store = FakeStore()
    events = [e async for e in turn(store, pending="task-1")]
    assert '"type": "error"' in events[-1]
    assert store.reopened == (["c1"] if reopened else [])
    assert store.saved[0].pending_task_id == ("task-1" if reopened else None)


async def test_an_approval_keeps_its_task_and_ends_the_turn(monkeypatch):
    approval = AgentEvent("input_required", "Approve?", "task-2", {"tool": "get_weather", "args": {}})
    fake_agent(monkeypatch, [], end=approval)
    store = FakeStore()
    events = [e async for e in turn(store)]
    assert "done" in events[-1]
    assert store.saved[0].pending_task_id == "task-2"
