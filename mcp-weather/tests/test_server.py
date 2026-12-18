import httpx
import respx
from fastmcp import Client

import weather
from access import RequireApiKey
from server import build_server


async def test_tool_schema_has_bounds():
    async with httpx.AsyncClient() as http, Client(build_server(http)) as client:
        (tool,) = await client.list_tools()
    props = tool.input_schema["properties"]
    assert tool.name == "get_weather"
    assert props["days"]["maximum"] == 7 and props["location"]["maxLength"] == 100


@respx.mock
async def test_tool_error_carries_user_message():
    respx.get(weather.GEOCODE_URL).respond(json={})
    async with httpx.AsyncClient() as http, Client(build_server(http)) as client:
        result = await client.call_tool("get_weather", {"location": "Atlantis", "days": 1}, raise_on_error=False)
    assert result.is_error
    assert "couldn't find a place called 'Atlantis'" in getattr(result.content[0], "text", "")


async def _status(app, headers: dict[str, str], path: str = "/mcp") -> int:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mcp") as client:
        return (await client.get(path, headers=headers)).status_code


async def test_api_key_required_when_set():
    async def ok(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = RequireApiKey(ok, api_key="s3cret")
    assert await _status(app, {}) == 401
    assert await _status(app, {"X-Api-Key": "wrong"}) == 401
    assert await _status(app, {"X-Api-Key": "s3cret"}) == 200
    assert await _status(app, {}, path="/healthz") == 200
