"""MCP server with one tool, get_weather, and its UI.

Stateless HTTP (`stateless_http=True`): every request stands on its own, so any
replica serves any request. Errors reach the model as a ToolError carrying the
user-facing message from common.errors; other details are masked.

MCP Apps (extension io.modelcontextprotocol/ui): get_weather points at the
ui://weather/forecast.html resource in its `_meta.ui.resourceUri`. A host that
supports MCP Apps renders that HTML with the tool's result; any other client
just gets the JSON.
"""

import asyncio
import functools
from pathlib import Path
from typing import Annotated

import httpx
from fastmcp import FastMCP
from fastmcp.apps import AppConfig
from fastmcp.exceptions import ToolError
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

import weather
from common.errors import as_app_error
from common.logs import setup_logging
from common.settings import env_int, env_str, load_settings
from common.telemetry import TelemetrySettings, setup_telemetry

log = setup_logging("weather-mcp")
FORECAST_UI = "ui://weather/forecast.html"
FORECAST_HTML = Path(__file__).parent / "ui" / "forecast.html"


def tool_errors(fn):
    """Translate every failure into a ToolError with a message the user can read."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            raise ToolError(as_app_error(exc, log).user_message) from exc

    return wrapper


def build_server(http: httpx.AsyncClient) -> FastMCP:
    mcp = FastMCP("weather", mask_error_details=True)

    @mcp.tool(app=AppConfig(resource_uri=FORECAST_UI))
    @tool_errors
    async def get_weather(
        location: Annotated[
            str,
            Field(min_length=2, max_length=weather.MAX_LOCATION_CHARS, description="Place name, e.g. 'Ghent, Belgium'"),
        ],
        days: Annotated[
            int, Field(ge=1, le=weather.MAX_DAYS, description="Days of forecast starting today (day 1 = today), 1-7")
        ] = 3,
    ) -> dict:
        """Current weather and a daily forecast for a place: temperature (°C), precipitation, wind (km/h)."""
        log.info("get_weather location=%r days=%s", location, days)
        return await weather.get_weather(http, location, days)

    # The View loads nothing from outside (no connectDomains/resourceDomains), so the host's default CSP fits.
    @mcp.resource(FORECAST_UI, name="forecast", description="Forecast card for get_weather results")
    def forecast_ui() -> str:
        return FORECAST_HTML.read_text(encoding="utf-8")

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return mcp


def main() -> None:
    port = load_settings(lambda: env_int("PORT", 8001, lo=1, hi=65535))
    # Before the HTTP client exists, so calls to Open-Meteo are traced. FastMCP opens a span per request and
    # takes the caller's trace from the MCP request's _meta, so tool calls join the agent's trace.
    setup_telemetry("weather-mcp", env_str("APP_VERSION", "dev"), load_settings(TelemetrySettings.from_env))
    http = httpx.AsyncClient(headers={"User-Agent": "weather-mcp/0.1"}, timeout=weather.TIMEOUT)
    try:
        build_server(http).run(transport="http", host="0.0.0.0", port=port, stateless_http=True)
    finally:
        asyncio.run(http.aclose())


if __name__ == "__main__":
    main()
