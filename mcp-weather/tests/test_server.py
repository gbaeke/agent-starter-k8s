import httpx
import respx
from fastmcp import Client

import weather
from server import FORECAST_UI, build_server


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


async def test_tool_points_at_its_ui():
    async with httpx.AsyncClient() as http, Client(build_server(http)) as client:
        (tool,) = await client.list_tools()
        contents = await client.read_resource(FORECAST_UI)
    assert (tool.meta or {}).get("ui", {}).get("resourceUri") == FORECAST_UI
    (html,) = contents
    assert html.mime_type == "text/html;profile=mcp-app"
    assert "ui/initialize" in getattr(html, "text", "")
