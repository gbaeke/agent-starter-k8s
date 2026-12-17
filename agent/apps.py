"""MCP Apps (extension io.modelcontextprotocol/ui): tools that come with a UI.

A tool names its UI in `_meta.ui.resourceUri` (a ui:// resource holding HTML). In ChatGPT or Claude the
host is also the MCP client and renders that HTML itself. Here the MCP client is this agent and the host
is the web UI behind the BFF, so the agent passes the View on: after such a tool returns, it sends an
A2A artifact named "app" holding the HTML, the tool's input and its result (an MCP CallToolResult).

The HTML is read once at startup; the spec lets a host prefetch and cache UI resources.
"""

import logging
from dataclasses import dataclass

from fastmcp import Client
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from mcp.types import TextResourceContents

log = logging.getLogger("apps")

UI_MIME_TYPE = "text/html;profile=mcp-app"
APP_ARTIFACT = "app"
MAX_HTML_CHARS = 200_000  # one View travels with every result that uses it; keep it small


@dataclass(frozen=True)
class AppView:
    uri: str
    html: str


def resource_uri(tool: BaseTool) -> str | None:
    """The ui:// resource a tool asks to be rendered with, if any. MCPAdapter keeps the tool's `_meta`."""
    meta = (((tool.metadata or {}).get("mcp") or {}).get("tool") or {}).get("_meta") or {}
    ui = meta.get("ui")
    uri = ui.get("resourceUri") if isinstance(ui, dict) else None
    return uri if isinstance(uri, str) and uri.startswith("ui://") else None


def _html(contents: list) -> str | None:
    for item in contents:
        if isinstance(item, TextResourceContents) and item.mime_type == UI_MIME_TYPE:
            return item.text if len(item.text) <= MAX_HTML_CHARS else None
    return None


async def load_views(client: Client, tools: list[BaseTool]) -> dict[str, AppView]:
    """Tool name -> its View. A View that can't be used is logged and left out: the tool still works as text."""
    uris = {tool.name: uri for tool in tools if (uri := resource_uri(tool))}
    html: dict[str, str] = {}
    for uri in sorted(set(uris.values())):
        text = _html(await client.read_resource(uri))
        if text is None:
            log.warning("ui resource unusable uri=%s (needs %s text, ≤ %s chars)", uri, UI_MIME_TYPE, MAX_HTML_CHARS)
            continue
        html[uri] = text
    log.info("mcp apps views=%s", {name: uri for name, uri in uris.items() if uri in html})
    return {name: AppView(uri, html[uri]) for name, uri in uris.items() if uri in html}


def _call_result(message: ToolMessage) -> dict:
    """The tool result as an MCP CallToolResult, which is what a View receives in ui/notifications/tool-result."""
    artifact = message.artifact if isinstance(message.artifact, dict) else {}
    result: dict = {"content": [{"type": "text", "text": message.text}]}
    if artifact.get("structured_content") is not None:
        result["structuredContent"] = artifact["structured_content"]
    return result


def app_cards(messages: list, views: dict[str, AppView], args_by_call: dict[str, dict]) -> list[dict]:
    """One card per successful tool result among `messages` whose tool has a View."""
    cards = []
    for message in messages:
        if not isinstance(message, ToolMessage) or message.status == "error" or message.name not in views:
            continue
        view = views[message.name]
        cards.append({
            "resourceUri": view.uri, "html": view.html, "tool": message.name,
            "input": args_by_call.get(message.tool_call_id, {}), "result": _call_result(message),
        })  # fmt: skip
    return cards
