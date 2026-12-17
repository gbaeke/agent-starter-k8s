from typing import Any, cast

import pytest

import maintenance
import threads
from common.settings import CONFIG_EXIT_CODE, Retention

IDS = [f"t{i}" for i in range(5)]
STORES: Any = threads.Stores(checkpointer=cast(Any, None), engine=cast(Any, None))


def fake_page(ids):
    async def page(_stores, _query, limit, after="", **_params):
        return [i for i in ids if i > after][:limit]

    return page


def settings(dry_run: bool) -> maintenance.Settings:
    return maintenance.Settings("postgresql://x", Retention(30, 90), batch_size=2, dry_run=dry_run)


async def test_batches_pages_with_a_cursor_and_ends(monkeypatch):
    monkeypatch.setattr(threads, "page", fake_page(IDS))
    seen = [ids async for ids in maintenance.batches(STORES, None, 2)]
    assert seen == [["t0", "t1"], ["t2", "t3"], ["t4"]]


async def test_run_forgets_every_expired_conversation(monkeypatch):
    forgotten: list[str] = []

    async def forget(_stores, ids):
        forgotten.extend(ids)

    monkeypatch.setattr(threads, "page", fake_page(IDS))
    monkeypatch.setattr(threads, "forget", forget)
    assert await maintenance.run(STORES, settings(dry_run=False)) == 5
    assert forgotten == IDS


async def test_dry_run_changes_nothing(monkeypatch):
    monkeypatch.setattr(threads, "page", fake_page(IDS))
    monkeypatch.setattr(threads, "forget", None)  # must not be called
    assert await maintenance.run(STORES, settings(dry_run=True)) == 5


def test_expiry_passes_both_periods_and_the_stored_pending_state():
    assert threads.expiry(Retention(0, 90)) == {
        "days": 0, "pending_days": 90, "pending_state": "TASK_STATE_INPUT_REQUIRED",
    }  # fmt: skip


async def test_misspelled_dry_run_stops_before_any_deletion(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("DRY_RUN", "ture")
    monkeypatch.setattr(threads, "open_stores", None)  # must not be called
    with pytest.raises(SystemExit) as exit_info:
        await maintenance.main()
    assert exit_info.value.code == CONFIG_EXIT_CODE
