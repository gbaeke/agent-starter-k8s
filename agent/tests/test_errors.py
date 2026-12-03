import httpx2 as httpx  # the openai client is built on httpx2
import openai
import psycopg
import pytest
from mcp.shared.exceptions import MCPError

import known_errors
from agent import _classify_tool_error
from common.approvals import is_approval
from common.errors import Unavailable, UpstreamError
from executor import pending_actions

REQUEST = httpx.Request("POST", "http://gateway/v1/responses")


@pytest.mark.parametrize(
    ("exc", "kind", "text"),
    [
        (openai.APIConnectionError(request=REQUEST), Unavailable, "not reachable"),
        (openai.APITimeoutError(request=REQUEST), Unavailable, "not reachable"),
        (openai.RateLimitError("x", response=httpx.Response(429, request=REQUEST), body=None), Unavailable, "busy"),
        (openai.InternalServerError("x", response=httpx.Response(500, request=REQUEST), body=None), UpstreamError, ""),
        (psycopg.OperationalError("down"), Unavailable, "conversation store"),
    ],
)
def test_classify_known_errors(exc, kind, text):
    error = known_errors.classify(exc)
    assert error is not None
    assert type(error) is kind and text in error.user_message


def test_classify_unknown_returns_none():
    assert known_errors.classify(ValueError("x")) is None


@pytest.mark.parametrize(("text", "expected"), [("approve", True), (" Yes! ", True), ("ok.", True), ("no", False),
                                                ("approve it but later", False)])  # fmt: skip
def test_is_approval(text, expected):
    assert is_approval(text) is expected


class Interrupt:
    def __init__(self, value):
        self.value = value


class State:
    def __init__(self, *interrupts):
        self.interrupts = interrupts


def test_pending_actions_collects_all_requests():
    state = State(Interrupt({"action_requests": [{"name": "a"}, {"name": "b"}]}), Interrupt(None))
    assert [a["name"] for a in pending_actions(state)] == ["a", "b"]
    assert pending_actions(State()) == []


def test_mcp_transport_errors_become_unavailable():
    error = _classify_tool_error(MCPError(code=-32001, message="Timed out while waiting for response."))
    assert isinstance(error, Unavailable) and "did not respond" in error.user_message
