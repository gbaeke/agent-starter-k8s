from typing import Any, cast

import pytest

import maintenance
from common import a2a_client
from common.settings import CONFIG_EXIT_CODE, Retention

CHATS = [{"id": f"c{i}", "owner": f"anon:{i % 2}"} for i in range(5)]


class FakeStore:
    def __init__(self):
        self.deleted: list[tuple[str, str]] = []

    async def expired_chats(self, retention, after, limit):
        assert retention == Retention(30, 90)
        return [c for c in CHATS if c["id"] > after and (c["owner"], c["id"]) not in self.deleted][:limit]

    async def delete_chat(self, owner, chat_id):
        self.deleted.append((owner, chat_id))


def settings(dry_run: bool) -> maintenance.Settings:
    return maintenance.Settings("postgresql://x", "http://agent", Retention(30, 90), batch_size=2, dry_run=dry_run)


async def test_deletes_agent_thread_then_chat_for_every_owner(monkeypatch):
    agent_deleted = []

    async def delete_thread(_url, context_id):
        agent_deleted.append(context_id)

    monkeypatch.setattr(a2a_client, "delete_thread", delete_thread)
    store = FakeStore()
    assert await maintenance.run(cast(Any, store), settings(dry_run=False)) == 5
    assert agent_deleted == [c["id"] for c in CHATS]
    assert store.deleted == [(c["owner"], c["id"]) for c in CHATS]


async def test_dry_run_counts_and_ends(monkeypatch):
    monkeypatch.setattr(a2a_client, "delete_thread", None)  # must not be called
    store = FakeStore()
    assert await maintenance.run(cast(Any, store), settings(dry_run=True)) == 5
    assert store.deleted == []


async def test_misspelled_dry_run_stops_before_any_deletion(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("AGENT_URL", "http://agent")
    monkeypatch.setenv("DRY_RUN", "yes")
    monkeypatch.setattr(maintenance, "open_store", None)  # must not be called
    with pytest.raises(SystemExit) as exit_info:
        await maintenance.main()
    assert exit_info.value.code == CONFIG_EXIT_CODE
