"""Where the agent keeps conversations, shared by the service (main.py) and the cleanup job.

A conversation (A2A contextId = LangGraph thread_id) lives in two places in this agent's own
database: LangGraph checkpoints (checkpoints, checkpoint_blobs, checkpoint_writes) and A2A tasks
(a2a_tasks). Forgetting one means deleting both.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from a2a.types import TaskState
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from common.settings import Retention

TASK_TABLE = "a2a_tasks"
POOL_OPEN_TIMEOUT = 30


@dataclass(frozen=True)
class Stores:
    checkpointer: AsyncPostgresSaver
    engine: AsyncEngine  # for the A2A task store (SQLAlchemy + asyncpg)


@asynccontextmanager
async def open_stores(database_url: str, pool_max: int) -> AsyncIterator[Stores]:
    """Connection pools for checkpoints and tasks; creates the checkpoint tables if needed."""
    # prepare_threshold=None: no prepared statements, which PgBouncer in transaction mode can't keep.
    kwargs = {"autocommit": True, "prepare_threshold": None, "row_factory": dict_row}
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=pool_max, kwargs=kwargs, open=False)
    await pool.open(wait=True, timeout=POOL_OPEN_TIMEOUT)
    engine = create_async_engine(database_url.replace("postgresql://", "postgresql+asyncpg://", 1),
                                 pool_size=pool_max, pool_pre_ping=True)  # fmt: skip
    try:
        checkpointer = AsyncPostgresSaver(pool)  # pyright: ignore[reportArgumentType]
        await checkpointer.setup()  # safe to repeat
        yield Stores(checkpointer, engine)
    finally:
        await engine.dispose()
        await pool.close()


async def forget(stores: Stores, context_ids: list[str]) -> None:
    """Delete conversations everywhere: their checkpoints and their A2A tasks."""
    if not context_ids:
        return
    await stores.checkpointer.aprune(context_ids, strategy="delete")
    async with stores.engine.begin() as conn:
        await conn.execute(text("DELETE FROM a2a_tasks WHERE context_id = ANY(:ids)"), {"ids": context_ids})


# Inactive = the latest task is older than the cutoff: RETENTION_DAYS, or PENDING_RETENTION_DAYS when
# that task waits for an approval. Checkpoints without any task (e.g. written by another client of the
# graph) count by the time of their latest checkpoint. Keyset paging (> :after) so a dry run, which
# deletes nothing, still ends.
EXPIRED_SQL = text("""
WITH activity AS (
    SELECT context_id AS id, max(last_updated) AT TIME ZONE 'UTC' AS last_seen,
           (array_agg(status->>'state' ORDER BY last_updated DESC))[1] = :pending_state AS pending
    FROM a2a_tasks GROUP BY context_id
    UNION ALL
    SELECT thread_id, max((checkpoint->>'ts')::timestamptz), false FROM checkpoints c
    WHERE NOT EXISTS (SELECT 1 FROM a2a_tasks t WHERE t.context_id = c.thread_id) GROUP BY thread_id
)
SELECT id FROM activity
WHERE last_seen < now() - make_interval(days =>
        CASE WHEN pending THEN CAST(:pending_days AS int) ELSE CAST(:days AS int) END)  -- asyncpg: else text
  AND id > :after
ORDER BY id LIMIT :limit
""")
PENDING_STATE = TaskState.Name(TaskState.TASK_STATE_INPUT_REQUIRED)  # as the task store writes it


def expiry(retention: Retention) -> dict:
    """The parameters of EXPIRED_SQL besides paging."""
    return {"days": retention.days, "pending_days": retention.pending_days, "pending_state": PENDING_STATE}


async def page(stores: Stores, query, limit: int, after: str = "", **params) -> list[str]:
    async with stores.engine.connect() as conn:
        result = await conn.execute(query, {"after": after, "limit": limit, **params})
        return [row[0] for row in result]
