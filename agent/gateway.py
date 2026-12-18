"""Calling the model and the MCP server through Azure AI Gateway with the pod's own Entra identity.

On AKS the agent has no model key and no MCP key: it signs in with workload identity and sends the token
(audience https://ai.gateway.azure.com) to the gateway, which calls Foundry and the MCP server with its own
credentials. On kind none of this is used: the agent calls Foundry with a key and the MCP server directly.

The gateway puts a namespace in front of every tool it publishes (`weather_get_weather`). The agent's
config, approvals and progress texts use the server's own names, so the prefix is taken off the LangChain
tool's name; the MCP call itself still uses the gateway's name, which the tool keeps.
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Generator

import httpx2
from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential
from azure.identity.aio import DefaultAzureCredential
from langchain_core.tools import BaseTool

log = logging.getLogger("gateway")
REFRESH_MARGIN_SECONDS = 300  # get a new token five minutes before the old one expires


class EntraToken:
    """One credential per process; the token is reused until shortly before it expires."""

    def __init__(self, scope: str, credential: AsyncTokenCredential | None = None) -> None:
        self.scope = scope
        self._credential = credential or DefaultAzureCredential()  # workload identity in AKS, az login locally
        self._token: AccessToken | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> str:
        async with self._lock:
            if self._token is None or self._token.expires_on - REFRESH_MARGIN_SECONDS < time.time():
                self._token = await self._credential.get_token(self.scope)
                log.info("token acquired scope=%s expires_on=%s", self.scope, self._token.expires_on)
            return self._token.token

    async def close(self) -> None:
        await self._credential.close()


class BearerAuth(httpx2.Auth):
    """Puts a fresh token on every MCP request (the FastMCP client keeps this object for the process)."""

    def __init__(self, token: EntraToken) -> None:
        self.token = token

    def sync_auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response]:
        raise RuntimeError("BearerAuth is async only")

    async def async_auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        request.headers["Authorization"] = f"Bearer {await self.token.get()}"
        yield request


def strip_prefix(tools: list[BaseTool], prefix: str) -> list[BaseTool]:
    """`weather_get_weather` -> `get_weather` for the model and the config; the MCP call is unchanged."""
    if not prefix:
        return tools
    for tool in tools:
        if tool.name.startswith(prefix):
            tool.name = tool.name.removeprefix(prefix)
    return tools
