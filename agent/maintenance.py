"""Cleanup job for the agent's conversations, run nightly by a CronJob (or `make cleanup`).

Retention: conversations inactive for RETENTION_DAYS are deleted everywhere (checkpoints and A2A
tasks). The BFF's own cleanup deletes its chats through the agent first; this pass catches the rest
(CLI, other agents, callers that never deleted). One whose latest task waits for an approval is kept
for PENDING_RETENTION_DAYS instead. RETENTION_DAYS=0 deletes everything, including
conversations in use right now.

There is no compaction (keeping only the latest checkpoint): deepagents stores `messages` in a
`DeltaChannel`, where each checkpoint holds only that step's new messages and the state is rebuilt
from its ancestors. The older checkpoints *are* the conversation, so it grows linearly and must stay
whole; `aprune(strategy="keep_latest")` refuses such threads (NotImplementedError).

DRY_RUN=true reports what would be deleted and changes nothing.
"""

import asyncio
import logging
import sys
from dataclasses import dataclass

import threads
from common.logs import setup_logging
from common.settings import Retention, env_int, env_str, env_url, load_settings

log = logging.getLogger("cleanup")


@dataclass(frozen=True)
class Settings:
    database_url: str
    retention: Retention
    batch_size: int
    dry_run: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=env_url("DATABASE_URL", schemes=("postgresql",)),
            retention=Retention.from_env(),
            batch_size=env_int("CLEANUP_BATCH_SIZE", 100, lo=1, hi=1000),
            dry_run=env_str("DRY_RUN", "false").lower() == "true",
        )


async def batches(stores: threads.Stores, query, size: int, **params):
    """All matching conversation ids, a batch at a time (keyset paging, so a dry run ends too)."""
    after = ""
    while ids := await threads.page(stores, query, size, after, **params):
        yield ids
        after = ids[-1]


async def run(stores: threads.Stores, settings: Settings) -> int:
    """Delete (or count, in a dry run) every expired conversation; returns how many."""
    count = 0
    async for ids in batches(stores, threads.EXPIRED_SQL, settings.batch_size, **threads.expiry(settings.retention)):
        if not settings.dry_run:
            await threads.forget(stores, ids)
        count += len(ids)
    return count


async def main() -> int:
    setup_logging("weather-agent-cleanup")
    settings = load_settings(Settings.from_env)
    log.info("cleanup retention_days=%s pending_retention_days=%s dry_run=%s",
             settings.retention.days, settings.retention.pending_days, settings.dry_run)  # fmt: skip
    async with threads.open_stores(settings.database_url, pool_max=2) as stores:
        count = await run(stores, settings)
    log.info("%s=%s", "would_delete" if settings.dry_run else "deleted", count)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
