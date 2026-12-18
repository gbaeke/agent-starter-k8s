import time

import httpx2
import pytest
from azure.core.credentials import AccessToken
from langchain_core.tools import StructuredTool

import main
from common.settings import ConfigError
from gateway import BearerAuth, EntraToken, strip_prefix

BASE_ENV = {
    "AGENT_CONFIG": "agents/weather",
    "DATABASE_URL": "postgresql://x",
    "MODEL": "openai:gpt-6-luna",
    "MODEL_BASE_URL": "https://gw.example/default/models/openai/v1",
}


async def _noop() -> str:
    return ""


def tool(name: str) -> StructuredTool:
    return StructuredTool(name=name, description="", args_schema={"type": "object", "properties": {}}, coroutine=_noop)


def test_strip_prefix_renames_only_prefixed_tools():
    tools = strip_prefix([tool("weather_get_weather"), tool("other")], "weather_")
    assert [t.name for t in tools] == ["get_weather", "other"]
    assert [t.name for t in strip_prefix([tool("weather_x")], "")] == ["weather_x"]


@pytest.mark.parametrize(
    ("extra", "via_gateway"),
    [({"MODEL_API_KEY": "k"}, False), ({"GATEWAY_TOKEN_SCOPE": "https://ai.gateway.azure.com/.default"}, True)],
)
def test_settings_take_a_key_or_a_token_scope(monkeypatch, extra, via_gateway):
    for name, value in {**BASE_ENV, **extra}.items():
        monkeypatch.setenv(name, value)
    settings = main.Settings.from_env()
    assert bool(settings.token_scope) is via_gateway


def test_settings_need_a_key_or_a_token_scope(monkeypatch):
    for name, value in BASE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("GATEWAY_TOKEN_SCOPE", raising=False)
    with pytest.raises(ConfigError):
        main.Settings.from_env()


class FakeCredential:
    def __init__(self) -> None:
        self.calls = 0

    async def get_token(self, *_scopes: str, **_kwargs) -> AccessToken:
        self.calls += 1
        return AccessToken(f"t{self.calls}", int(time.time()) + 3600)

    async def close(self) -> None:
        pass


async def test_token_is_reused_and_sent_as_bearer():
    credential = FakeCredential()
    token = EntraToken("s", credential)  # type: ignore[arg-type]
    flow = BearerAuth(token).async_auth_flow(httpx2.Request("POST", "https://gw.example/mcp"))
    request = await anext(flow)
    assert request.headers["Authorization"] == "Bearer t1"
    assert await token.get() == "t1" and credential.calls == 1
