"""Cleanup job for the BFF's chats, run nightly by a CronJob (or `make cleanup`).

Chats without a message for RETENTION_DAYS are deleted everywhere, like a user deleting them: the
agent's conversation first (checkpoints and tasks, through DELETE /threads/{id}), then our rows.
A chat waiting for an approval is kept for PENDING_RETENTION_DAYS instead.
Runs before the agent's own cleanup, with the same retention. DRY_RUN=true only reports.
RETENTION_DAYS=0 deletes everything, including conversations in use right now.
"""

import asyncio
import logging
import sys
from dataclasses import dataclass

from common import a2a_client
from common.logs import setup_logging
from common.settings import Retention, env_int, env_str, env_url, load_settings
from store import Store, open_store

log = logging.getLogger("cleanup")


@dataclass(frozen=True)
class Settings:
    database_url: str
    agent_url: str
    retention: Retention
    batch_size: int
    dry_run: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=env_url("DATABASE_URL", schemes=("postgresql",)),
            agent_url=env_url("AGENT_URL"),
            retention=Retention.from_env(),
            batch_size=env_int("CLEANUP_BATCH_SIZE", 100, lo=1, hi=1000),
            dry_run=env_str("DRY_RUN", "false").lower() == "true",
        )


async def run(store: Store, settings: Settings) -> int:
    """Delete (or count, in a dry run) every expired chat; returns how many."""
    count, after = 0, ""
    while chats := await store.expired_chats(settings.retention, after, settings.batch_size):
        for chat in chats:
            if not settings.dry_run:
                await a2a_client.delete_thread(settings.agent_url, chat["id"])
                await store.delete_chat(chat["owner"], chat["id"])
        count += len(chats)
        after = chats[-1]["id"]
    return count


async def main() -> int:
    setup_logging("weather-bff-cleanup")
    settings = load_settings(Settings.from_env)
    log.info("cleanup retention_days=%s pending_retention_days=%s dry_run=%s",
             settings.retention.days, settings.retention.pending_days, settings.dry_run)  # fmt: skip
    async with open_store(settings.database_url, pool_max=2) as store:
        count = await run(store, settings)
    log.info("%s=%s", "would_delete" if settings.dry_run else "deleted", count)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
