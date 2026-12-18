"""The deep agent itself: model, system prompt, MCP tools, skills, a hook,
human-in-the-loop and a checkpointer.

The code is the same for every agent. What makes an agent different lives in
its config folder (agents/<name>/agent.toml + skills/), chosen with AGENT_CONFIG.
This file knows nothing about A2A or HTTP; `main.py` wraps it.
"""

import logging
import tomllib
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
from fastmcp import Client as FastMCPClient
from langchain.agents.middleware import wrap_tool_call
from langchain.chat_models import init_chat_model
from langchain_core._api import LangChainBetaWarning
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from mcp.shared.exceptions import MCPError

from common.errors import Unavailable, as_app_error
from gateway import BearerAuth, EntraToken, strip_prefix

warnings.filterwarnings("ignore", category=LangChainBetaWarning)  # langchain.mcp is in beta
from langchain.mcp import MCPAdapter  # noqa: E402

log = logging.getLogger("agent")
# Ours, not the SDK's defaults (10 minutes, two retries): see docs/TIMEOUTS.md. One retry, as CODING_RULES.md §5 says.
MODEL_TIMEOUT_SECONDS = 60.0
MODEL_RETRIES = 1


@dataclass(frozen=True)
class ModelSettings:
    model: str
    base_url: str
    api_key: str | None  # None: sign in with Entra (through AI Gateway)


@dataclass(frozen=True)
class Access:
    """How the agent reaches the model and the MCP server: directly (kind) or through AI Gateway (AKS)."""

    model: ModelSettings
    token: EntraToken | None = None  # set when MODEL_API_KEY is not: Entra token for the gateway
    tool_prefix: str = ""  # the gateway's namespace in front of every tool name, e.g. "weather_"


@dataclass
class AgentConfig:
    """What makes an agent this agent; read from agents/<name>/agent.toml."""

    name: str
    display_name: str
    description: str
    system_prompt: str
    folder: Path
    examples: list[str] = field(default_factory=list)
    mcp_url: str | None = None
    approve_tools: list[str] = field(default_factory=list)
    progress: dict[str, str] = field(default_factory=dict)  # tool -> text while the model proposes it
    running: dict[str, str] = field(default_factory=dict)  # tool -> text when an approved call runs
    done: dict[str, str] = field(default_factory=dict)  # tool -> text when the tool has returned

    @classmethod
    def load(cls, folder: str | Path, mcp_url: str | None = None) -> "AgentConfig":
        folder = Path(folder)
        data = tomllib.loads((folder / "agent.toml").read_text())
        data["mcp_url"] = mcp_url or data.get("mcp_url")
        return cls(folder=folder, **data)


def _classify_tool_error(exc: BaseException):
    """MCP transport failures (server down, timeout, dropped connection) as a message the model can relay."""
    if isinstance(exc, MCPError | ConnectionError | TimeoutError | RuntimeError):
        return Unavailable("The tool did not respond. Please try again in a moment.", detail=repr(exc))
    return None


# A hook around every tool call: log it, and turn any unexpected failure (e.g. the MCP
# server is down) into an error result the model can explain, instead of failing the run.
@wrap_tool_call
async def guard_tool_calls(request, handler):
    call = request.tool_call
    log.info("tool call name=%s args=%s", call["name"], call["args"])
    try:
        return await handler(request)
    except GraphBubbleUp:  # interrupts and other control flow must pass through
        raise
    except Exception as exc:  # noqa: BLE001 - edge: a failed tool becomes an error result
        error = as_app_error(exc, log, _classify_tool_error)
        return ToolMessage(content=error.user_message, tool_call_id=call["id"], name=call["name"], status="error")


async def load_tools(mcp_url: str | None, access: Access) -> list:
    """Tools discovered on the MCP server. Each call opens its own connection (stateless server)."""
    if not mcp_url:
        return []
    auth = BearerAuth(access.token) if access.token else None
    async with MCPAdapter(FastMCPClient(mcp_url, auth=auth)) as mcp:
        return strip_prefix(await mcp.list_tools(), access.tool_prefix)


async def build_agent(config: AgentConfig, access: Access, checkpointer):
    # Responses API in stateless mode: the history comes from the checkpointer, the provider stores nothing.
    # Without a key, the SDK asks for a token before every request (the token is cached until near expiry).
    model = init_chat_model(
        access.model.model,
        base_url=access.model.base_url,
        api_key=access.model.api_key or (access.token.get if access.token else None),
        timeout=MODEL_TIMEOUT_SECONDS,
        max_retries=MODEL_RETRIES,
        use_responses_api=True,
        store=False,
        include=["reasoning.encrypted_content"],
    )
    return create_deep_agent(
        name=config.name,
        model=model,
        system_prompt=config.system_prompt,
        tools=await load_tools(config.mcp_url, access),
        # Skills: SKILL.md folders, read-only, shipped in the image; everything else the agent
        # writes stays in the agent state (and so in the checkpoint).
        skills=["/skills/"],
        backend=CompositeBackend(
            default=StateBackend(),
            routes={"/skills/": FilesystemBackend(root_dir=config.folder / "skills", virtual_mode=True)},
        ),
        interrupt_on={tool: True for tool in config.approve_tools} or None,
        middleware=[guard_tool_calls],
        checkpointer=checkpointer,
    )
