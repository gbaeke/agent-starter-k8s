import json
import os

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:1/db")

import pytest
from fastapi.testclient import TestClient

import main
from common import a2ui
from common.a2a_client import AgentEvent
from common.errors import InvalidInput, UpstreamError
from identity import COOKIE, owner_from_cookie
from main import checked_action
from store import title_from
from stream import Turn, TurnState, extras, to_sse


@pytest.fixture
def client():
    # No lifespan: these tests cover validation and error shapes, not the database.
    return TestClient(main.app, raise_server_exceptions=False)


def parse(line: str) -> dict:
    assert line.startswith("data: ") and line.endswith("\n\n")
    return json.loads(line[6:])


def test_title_from():
    assert title_from("What is the weather in Ghent tomorrow morning please") == "What is the weather in Ghent…"
    assert title_from("Hi") == "Hi"


def test_to_sse_tracks_state():
    state = TurnState()
    assert parse(to_sse(AgentEvent("status", "Thinking…", data={"step": "thinking"}), state))["step"] == {
        "step": "thinking"
    }
    parse(to_sse(AgentEvent("token", "Sun"), state))
    approval = parse(to_sse(AgentEvent("input_required", "Approve?", "t1", {"tool": "get_weather", "args": {}}), state))
    assert approval["actions"] == [{"tool": "get_weather", "args": {}}]
    record = state.record()
    assert record.answer == "Sun" and record.steps == ("Thinking…",) and record.pending_task_id == "t1"


def test_to_sse_passes_cards_on_and_keeps_them():
    state = TurnState()
    messages = [{"version": "1.0", "deleteSurface": {"surfaceId": "s1"}}]
    assert parse(to_sse(AgentEvent("a2ui", data={"messages": messages}), state)) == {
        "type": "a2ui",
        "messages": messages,
    }
    assert state.record().cards == (messages,)


def test_every_turn_says_the_page_draws_a2ui():
    plain = extras(Turn("c1", "hi"))
    assert a2ui.accepts(plain.metadata) and plain.data == []
    action = {"name": "full_week", "surfaceId": "s1", "sourceComponentId": "week", "timestamp": "t", "context": {}}
    clicked = extras(Turn("c1", "What's the 7-day forecast?", action=action))
    assert clicked.data == [{"version": "1.0", "action": action}] and clicked.media_type == a2ui.MIME_TYPE


def test_card_actions_are_checked():
    ok = {"name": "full_week", "surfaceId": "s1", "sourceComponentId": "week", "timestamp": "t", "context": {}}
    assert checked_action(ok) == ok and checked_action(None) is None
    with pytest.raises(InvalidInput, match="incomplete"):
        checked_action({"name": "full_week"})
    with pytest.raises(InvalidInput, match="too large"):
        checked_action(ok | {"context": {"x": "y" * 5000}})


def test_to_sse_failed_raises_user_message():
    with pytest.raises(UpstreamError, match="model is busy"):
        to_sse(AgentEvent("failed", "The language model is busy."), TurnState())


def test_invalid_chat_id_is_a_clear_400(client):
    response = client.get("/api/chats/not-a-uuid")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert "chat_id" in response.json()["error"]["message"]


def test_oversized_body_is_rejected(client):
    chat = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
    response = client.post(f"/api/chats/{chat}/messages", content="x" * (main.MAX_BODY_BYTES + 1))
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "invalid_input", "message": "The request is too large."}}


def test_oversized_body_without_content_length_is_rejected(client):
    """Sent in chunks, so there is no Content-Length to check up front: the bytes are counted."""
    chat = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
    chunks = (b"x" * 1024 for _ in range(main.MAX_BODY_BYTES // 1024 + 1))
    response = client.post(f"/api/chats/{chat}/messages", content=chunks)
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "invalid_input", "message": "The request is too large."}}


def test_empty_message_is_rejected(client):
    chat = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
    response = client.post(f"/api/chats/{chat}/messages", json={"text": " \u200b "})
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "Message is empty."


def test_new_browser_gets_an_owner_cookie(client):
    response = client.get("/healthz")
    cookie = response.cookies.get(COOKIE)
    assert cookie and owner_from_cookie(cookie) == f"anon:{cookie}"
    assert "httponly" in response.headers["set-cookie"].lower()


def test_known_owner_cookie_is_kept(client):
    client.cookies.set(COOKIE, "6f9619ff-8b86-d011-b42d-00c04fc964ff")
    assert "set-cookie" not in client.get("/healthz").headers


@pytest.mark.parametrize("value", ["", "not-a-uuid", "' OR 1=1 --"])
def test_invalid_owner_cookie_is_replaced(value):
    assert owner_from_cookie(value) is None


def test_how_it_works_page_is_served(client):
    response = client.get("/how")
    assert response.status_code == 200
    assert "How it works" in response.text


@pytest.mark.parametrize("path", ["/", "/how"])
def test_pages_are_checked_again_on_every_load(client, path):
    """So a normal reload after a deploy gets the new page, not the browser's old copy."""
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
