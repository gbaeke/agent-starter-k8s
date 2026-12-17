"""The BFF's own data: chats and the messages shown in them (database weather_bff).

The chat id IS the A2A contextId, which the agent uses as its LangGraph thread_id.
"""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from common.approvals import is_approval
from common.errors import Conflict, NotFound
from common.settings import Retention

NEW_CHAT_TITLE = "New chat"
CHAT_NOT_FOUND = "That chat does not exist (any more)."
CHAT_DELETED = "This chat was deleted while it was answering."
STILL_ANSWERING = "This chat is still answering. Wait for the answer, then try again."
TITLE_WORDS = 6
MAX_CHATS_LISTED = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id UUID PRIMARY KEY,                 -- = A2A contextId = LangGraph thread_id
    owner TEXT NOT NULL,                 -- who sees the chat (identity.py): "anon:<uuid>" for now
    title TEXT NOT NULL,
    pending_task_id TEXT,                -- A2A task waiting for an approval, if any
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()   -- last message; drives retention (maintenance.py)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id BIGSERIAL PRIMARY KEY,
    chat_id UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'agent', 'approval', 'error')),
    text TEXT NOT NULL,
    data JSONB,                          -- agent: {"steps", "apps"}; approval: {"action", "actions", "decision"}
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_messages_chat ON chat_messages (chat_id, id);
-- databases made before chats had an owner: their chats get none, so nobody sees them
ALTER TABLE chats ADD COLUMN IF NOT EXISTS owner TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS chats_owner ON chats (owner, created_at DESC);
ALTER TABLE chats ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS chats_updated ON chats (updated_at);
-- set while a turn streams (record_user_message until save_turn); see ANSWERING_FOR
ALTER TABLE chats ADD COLUMN IF NOT EXISTS answering_since TIMESTAMPTZ;
"""


@dataclass(frozen=True)
class TurnRecord:
    """What one agent turn left behind, to show again when the chat is reopened."""

    answer: str = ""
    steps: tuple[str, ...] = ()
    approval: dict | None = None  # {"text", "action", "actions"}
    error: str | None = None
    pending_task_id: str | None = None
    apps: tuple[dict, ...] = ()  # MCP Apps Views shown with the answer: {resourceUri, html, tool, input, result}


@asynccontextmanager
async def open_store(database_url: str, pool_max: int) -> AsyncIterator["Store"]:
    """A connection pool and the schema. prepare_threshold=None: no prepared statements, which
    PgBouncer in transaction mode can't keep."""
    kwargs = {"autocommit": True, "prepare_threshold": None}
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=pool_max, kwargs=kwargs, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        store = Store(pool)
        await store.init_schema()
        yield store
    finally:
        await pool.close()


def title_from(text: str) -> str:
    words = text.split()
    return " ".join(words[:TITLE_WORDS]) + ("…" if len(words) > TITLE_WORDS else "")


# A BFF that died mid-turn leaves answering_since set, so it counts this long only: longer than the
# agent stream's 5-minute timeout.
ANSWERING_FOR = "10 minutes"
_OWNED = """SELECT title, pending_task_id, coalesce(answering_since > now() - %s::interval, false) AS answering
            FROM chats WHERE id = %s AND owner = %s"""
_OWNED_FOR_UPDATE = _OWNED + " FOR UPDATE"
_EXPIRED = """SELECT id::text, owner FROM chats
              WHERE updated_at < now() - make_interval(days => CASE WHEN pending_task_id IS NULL THEN %s ELSE %s END)
                AND NOT coalesce(answering_since > now() - %s::interval, false) AND id::text > %s
              ORDER BY id::text LIMIT %s"""


class Store:
    """Every read and write is scoped to an owner (identity.py): someone else's chat is NotFound."""

    def __init__(self, pool: AsyncConnectionPool[Any]):
        self.pool = pool

    async def init_schema(self) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(SCHEMA)  # pyright: ignore[reportArgumentType]

    async def list_chats(self, owner: str) -> list[dict]:
        sql = "SELECT id::text, title FROM chats WHERE owner = %s ORDER BY created_at DESC LIMIT %s"
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, (owner, MAX_CHATS_LISTED))
            return await cur.fetchall()

    async def create_chat(self, owner: str) -> dict:
        chat = {"id": str(uuid.uuid4()), "title": NEW_CHAT_TITLE}
        async with self.pool.connection() as conn:
            sql = "INSERT INTO chats (id, owner, title) VALUES (%s, %s, %s)"
            await conn.execute(sql, (chat["id"], owner, chat["title"]))
        return chat

    @staticmethod
    async def _owned(cur, owner: str, chat_id: str, lock: bool = False) -> dict:
        """The chat row if it belongs to `owner`, else NotFound (unknown and foreign look the same)."""
        await cur.execute(_OWNED_FOR_UPDATE if lock else _OWNED, (ANSWERING_FOR, chat_id, owner))
        chat = await cur.fetchone()
        if chat is None:
            raise NotFound(CHAT_NOT_FOUND)
        return chat

    async def get_chat(self, owner: str, chat_id: str) -> dict:
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            chat = await self._owned(cur, owner, chat_id)
            await cur.execute("SELECT role, text, data FROM chat_messages WHERE chat_id = %s ORDER BY id", (chat_id,))
            messages = await cur.fetchall()
        pending = chat["pending_task_id"] is not None
        return {"id": chat_id, "title": chat["title"], "pending": pending, "answering": chat["answering"],
                "messages": messages}  # fmt: skip

    async def ensure_idle(self, owner: str, chat_id: str) -> None:
        """NotFound unless `owner` has this chat, Conflict while it is answering (e.g. before a delete)."""
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            if (await self._owned(cur, owner, chat_id))["answering"]:
                raise Conflict(STILL_ANSWERING, code="chat_busy")

    async def delete_chat(self, owner: str, chat_id: str) -> None:
        async with self.pool.connection() as conn:  # messages go with it (ON DELETE CASCADE)
            await conn.execute("DELETE FROM chats WHERE id = %s AND owner = %s", (chat_id, owner))

    async def record_user_message(self, owner: str, chat_id: str, text: str) -> str | None:
        """Store the user's message and mark the chat as answering; returns the pending task id when the
        message is an approval decision. Conflict while another turn of this chat is still answering.

        A decision is written onto the open approval card instead of being shown as a separate message.
        """
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            chat = await self._owned(cur, owner, chat_id, lock=True)
            if chat["answering"]:
                raise Conflict(STILL_ANSWERING, code="chat_busy")
            pending = chat["pending_task_id"]
            if pending:
                decision = "approved" if is_approval(text) else "rejected"
                await cur.execute(
                    """UPDATE chat_messages SET data = jsonb_set(data, '{decision}', to_jsonb(%s::text))
                       WHERE id = (SELECT max(id) FROM chat_messages WHERE chat_id = %s AND role = 'approval')""",
                    (decision, chat_id),
                )
            else:
                sql = "INSERT INTO chat_messages (chat_id, role, text) VALUES (%s, 'user', %s)"
                await cur.execute(sql, (chat_id, text))
            title = title_from(text) if chat["title"] == NEW_CHAT_TITLE else chat["title"]
            sql = "UPDATE chats SET title = %s, updated_at = now(), answering_since = now() WHERE id = %s"
            await cur.execute(sql, (title, chat_id))
        return pending

    async def reopen_approval(self, chat_id: str) -> None:
        """The decision on the last approval card never reached the agent: the card waits again."""
        async with self.pool.connection() as conn:
            await conn.execute(
                """UPDATE chat_messages SET data = jsonb_set(data, '{decision}', 'null')
                   WHERE id = (SELECT max(id) FROM chat_messages WHERE chat_id = %s AND role = 'approval')""",
                (chat_id,),
            )

    async def save_turn(self, chat_id: str, turn: TurnRecord) -> None:
        """Store the turn and end `answering`. Called only after record_user_message checked the owner in the
        same request. NotFound when the chat is gone (deleted despite the guard, e.g. after 10 minutes)."""
        rows = []
        if turn.answer or turn.steps or turn.apps:
            rows.append(("agent", turn.answer, {"steps": list(turn.steps), "apps": list(turn.apps)}))
        if turn.approval:
            approval = dict(turn.approval)
            rows.append(("approval", approval.pop("text"), approval | {"decision": None}))
        if turn.error:
            rows.append(("error", turn.error, None))
        async with self.pool.connection() as conn, conn.transaction():
            sql = "UPDATE chats SET pending_task_id = %s, updated_at = now(), answering_since = NULL WHERE id = %s"
            if (await conn.execute(sql, (turn.pending_task_id, chat_id))).rowcount == 0:
                raise NotFound(CHAT_DELETED, code="chat_deleted")
            for role, text, data in rows:
                await conn.execute(
                    "INSERT INTO chat_messages (chat_id, role, text, data) VALUES (%s, %s, %s, %s::jsonb)",
                    (chat_id, role, text, json.dumps(data) if data is not None else None),
                )

    async def expired_chats(self, retention: Retention, after: str, limit: int) -> list[dict]:
        """Chats without a message for the retention period (the pending one while an approval waits),
        any owner, except those answering right now; keyset paging on the id."""
        sql = _EXPIRED
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, (retention.days, retention.pending_days, ANSWERING_FOR, after, limit))
            return await cur.fetchall()
