"""Backend for frontend (BFF) for the web UI.

The browser never talks to the agent. This service serves the UI, keeps the chat
list, calls the agent over A2A (one contextId per chat) and streams the answer
back as Server-Sent Events. A Teams bot would play exactly this role.
"""

import json
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import stream
from common import a2a_client
from common.errors import AppError, InvalidInput, as_app_error
from common.logs import setup_logging
from common.settings import env_bool, env_int, env_str, env_url, load_settings
from common.telemetry import TelemetrySettings, setup_telemetry
from common.validation import MAX_MESSAGE_CHARS, clean_text
from identity import OwnerCookie, owner_of
from store import Store, open_store

log = setup_logging("weather-bff")
STATIC = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024
MAX_ACTION_BYTES = 4 * 1024  # an A2UI action from a card: a name and a small resolved context


@dataclass(frozen=True)
class Settings:
    database_url: str
    agent_url: str
    agent_service: str
    db_pool_max: int
    cookie_secure: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=env_url("DATABASE_URL", schemes=("postgresql",)),
            agent_url=env_url("AGENT_URL", "http://localhost:8000"),
            agent_service=env_str("AGENT_SERVICE", "weather-agent"),
            db_pool_max=env_int("DB_POOL_MAX", 5, lo=1, hi=50),
            cookie_secure=env_bool("COOKIE_SECURE", False),  # true behind HTTPS
        )


SETTINGS = load_settings(Settings.from_env)
# Before the app is created: FastAPI and httpx are instrumented, so each request is a span and the call to the
# agent carries the trace on (traceparent).
setup_telemetry("weather-bff", env_str("APP_VERSION", "dev"), load_settings(TelemetrySettings.from_env))


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with open_store(SETTINGS.database_url, SETTINGS.db_pool_max) as app.state.store:
        log.info("started agent_url=%s", SETTINGS.agent_url)
        yield
        await stream.finish_running_turns()  # before the store closes: they still save


app = FastAPI(title="Weather BFF", lifespan=lifespan, docs_url=None, redoc_url=None)


class BodyLimit:
    """Reads the request body before the app does, counting the bytes as they arrive: a body over MAX_BODY_BYTES
    is rejected whether or not it declares a Content-Length (chunked). The app then gets the body unchanged."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body = await _read_body(scope, receive)
        if body is None:
            response = JSONResponse({"error": InvalidInput("The request is too large.").to_dict()}, status_code=400)
            return await response(scope, receive, send)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()  # after the body: e.g. the client leaving during a stream
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


async def _read_body(scope: Scope, receive: Receive) -> bytes | None:
    """The whole body, or None when it is (or says it is) larger than MAX_BODY_BYTES."""
    length = Headers(scope=scope).get("content-length", "0")
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        return None
    body, more = b"", True
    while more:
        message = await receive()
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
            return None
        more = message["type"] == "http.request" and message.get("more_body", False)
    return body


app.add_middleware(OwnerCookie, secure=SETTINGS.cookie_secure)
app.add_middleware(BodyLimit)


# --- errors: one JSON shape, {"error": {"code", "message"}} ---------------------------------


@app.exception_handler(AppError)
async def on_app_error(_request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse({"error": exc.to_dict()}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc", ())[1:]) or "request"
    return await on_app_error(request, InvalidInput(f"Invalid {field}: {first.get('msg', 'invalid value')}."))


@app.exception_handler(Exception)
async def on_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    return await on_app_error(request, as_app_error(exc, log, a2a_client.classify("weather agent")))


# --- routes ------------------------------------------------------------------------------------


class NewMessage(BaseModel):
    # A loose upper bound here; clean_text applies the real rules after normalizing.
    text: str = Field(max_length=MAX_MESSAGE_CHARS * 2)
    action: dict | None = None  # an A2UI action from a card (common.a2ui); `text` is its userMessage


def checked_action(action: dict | None) -> dict | None:
    """An A2UI action as the page sent it: small, with the fields the spec requires. The agent gets it as is."""
    if action is None:
        return None
    if len(json.dumps(action)) > MAX_ACTION_BYTES:
        raise InvalidInput("The card action is too large.")
    if not all(isinstance(action.get(k), str) for k in ("name", "surfaceId", "sourceComponentId", "timestamp")):
        raise InvalidInput("The card action is incomplete.")
    if not isinstance(action.get("context", {}), dict):
        raise InvalidInput("The card action is incomplete.")
    return action


def store(request: Request) -> Store:
    return request.app.state.store


# The browser asks again on every load (a cheap 304 while nothing changed), so a normal reload after a deploy
# gets the new page; without it Chrome reuses its copy for a while.
PAGE_HEADERS = {"Cache-Control": "no-cache"}


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers=PAGE_HEADERS)


@app.get("/how", include_in_schema=False)
async def how_it_works() -> FileResponse:
    """The second page: how the agent, its services and its databases work together."""
    return FileResponse(STATIC / "how.html", headers=PAGE_HEADERS)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/agent")
async def agent_info() -> dict:
    """Name, description and sample questions from the agent's Agent Card, for the UI."""
    card = await a2a_client.fetch_card(SETTINGS.agent_url)
    examples = [e for skill in card.skills for e in skill.examples]
    return {"name": card.name, "description": card.description, "examples": examples,
            "service": SETTINGS.agent_service, "max_chars": MAX_MESSAGE_CHARS}  # fmt: skip


@app.get("/api/chats")
async def list_chats(request: Request) -> list[dict]:
    return await store(request).list_chats(owner_of(request))


@app.post("/api/chats", status_code=201)
async def new_chat(request: Request) -> dict:
    return await store(request).create_chat(owner_of(request))


@app.get("/api/chats/{chat_id}")
async def get_chat(request: Request, chat_id: uuid.UUID) -> dict:
    return await store(request).get_chat(owner_of(request), str(chat_id))


@app.delete("/api/chats/{chat_id}", status_code=204)
async def delete_chat(request: Request, chat_id: uuid.UUID) -> None:
    """Delete a chat everywhere: the agent's thread (checkpoints + tasks) first, then our rows.
    Only its owner may, and not while it is answering (the agent would write the turn back)."""
    await store(request).ensure_idle(owner_of(request), str(chat_id))
    await a2a_client.delete_thread(SETTINGS.agent_url, str(chat_id))
    await store(request).delete_chat(owner_of(request), str(chat_id))


@app.post("/api/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: uuid.UUID, body: NewMessage) -> StreamingResponse:
    text = clean_text(body.text, field="Message", max_len=MAX_MESSAGE_CHARS)
    action = checked_action(body.action)
    chat = str(chat_id)
    # before streaming starts, so a 404 (not yours) or 409 (still answering) is a plain JSON error
    pending = await store(request).record_user_message(owner_of(request), chat, text)
    events = stream.run_turn(store(request), SETTINGS.agent_url, stream.Turn(chat, text, pending, action))
    return StreamingResponse(events, media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
