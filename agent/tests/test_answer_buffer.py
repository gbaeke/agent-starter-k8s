from typing import Any, cast

import executor


class FakeUpdater:
    def __init__(self):
        self.chunks: list[tuple[str, bool]] = []

    async def add_artifact(self, parts, *, artifact_id, name, append):
        self.chunks.append((parts[0].text, append))


async def test_tokens_are_sent_together_and_in_order(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(executor.time, "monotonic", lambda: now[0])
    updater = FakeUpdater()
    answer = executor.AnswerBuffer(cast(Any, updater), last=0.0)
    for token in ["It ", "is ", "sunny"]:
        await answer.add(token)  # within FLUSH_SECONDS: kept
    assert updater.chunks == []
    now[0] = executor.FLUSH_SECONDS
    await answer.add(".")
    await answer.add(" Warm")
    await answer.flush()
    await answer.flush()  # nothing left: no empty chunk
    assert updater.chunks == [("It is sunny.", False), (" Warm", True)]


async def test_a_long_burst_is_sent_at_flush_chars(monkeypatch):
    monkeypatch.setattr(executor.time, "monotonic", lambda: 0.0)
    updater = FakeUpdater()
    answer = executor.AnswerBuffer(cast(Any, updater), last=0.0)
    await answer.add("x" * executor.FLUSH_CHARS)
    assert len(updater.chunks) == 1
