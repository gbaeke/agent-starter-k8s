"""How a turn ends: every way out saves it (which ends the chat's `answering` mark)."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, cast

import stream
from common.a2a_client import AgentEvent
from common.errors import NotFound
from store import CHAT_DELETED


class FakeStore:
    def __init__(self, gone: bool = False):
        self.saved: list[Any] = []
        self.gone = gone

    async def save_turn(self, _chat_id, turn):
        if self.gone:
            raise NotFound(CHAT_DELETED, code="chat_deleted")
        self.saved.append(turn)


def fake_agent(monkeypatch, tokens: list[str], delay: float = 0):
    class Agent:
        async def send(self, *_args, **_kwargs):
            for text in tokens:
                await asyncio.sleep(delay)
                yield AgentEvent(kind="token", text=text)

    @asynccontextmanager
    async def connect(_url):
        yield Agent()

    monkeypatch.setattr(stream.a2a_client, "connect", connect)


def turn(store: FakeStore):
    return stream.run_turn(cast(Any, store), "http://agent", stream.Turn("c1", "hi"))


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
