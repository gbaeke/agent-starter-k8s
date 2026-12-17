"""Cards: a tool result shown as an A2UI v1.0 surface (common.a2ui), next to the written answer.

Not generative UI: the model never writes A2UI. The agent's config maps a tool to a fixed template
(agents/<name>/ui/*.json: the components of the basic catalog), and the tool's structured result
becomes the surface's data model. After such a tool returns, the executor sends one A2A artifact,
a data part of type application/a2ui+json holding createSurface, updateComponents and updateDataModel.

Only for a client that says it draws A2UI (common.a2ui.accepts). In those turns the model is also
told that the user sees the card (`card_note` in the config), so it doesn't repeat the numbers.
"""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from langchain.agents.middleware import wrap_model_call
from langchain_core.messages import SystemMessage, ToolMessage

from common import a2ui

log = logging.getLogger("cards")

MAX_TEMPLATE_COMPONENTS = 200


@dataclass(frozen=True)
class TurnContext:
    """LangGraph run context: what this turn's client can show."""

    cards: bool = False


def load_templates(folder: Path, templates: dict[str, str]) -> dict[str, list[dict]]:
    """Tool name -> its template's components, read once at startup. A broken template stops the start."""
    loaded = {}
    for tool, relative in templates.items():
        components = json.loads((folder / relative).read_text(encoding="utf-8"))
        ids = {c.get("id") for c in components if isinstance(c, dict)}
        if not isinstance(components, list) or "root" not in ids or len(components) > MAX_TEMPLATE_COMPONENTS:
            raise ValueError(
                f"A2UI template {relative} needs a list of components with a 'root' (≤ {MAX_TEMPLATE_COMPONENTS})"
            )
        loaded[tool] = components
    log.info("a2ui templates=%s", {tool: templates[tool] for tool in loaded})
    return loaded


def surface_id(tool: str, call_id: str) -> str:
    """One surface per tool call; ids must be identifiers (UAX #31), so no hyphens."""
    return re.sub(r"\W", "_", f"{tool}_{call_id}")


def surface_messages(surface: str, components: list[dict], data: dict) -> list[dict]:
    """The A2UI messages that create and fill one surface."""
    return [
        {"version": a2ui.VERSION, "createSurface": {"surfaceId": surface, "catalogId": a2ui.BASIC_CATALOG}},
        {"version": a2ui.VERSION, "updateComponents": {"surfaceId": surface, "components": components}},
        {"version": a2ui.VERSION, "updateDataModel": {"surfaceId": surface, "path": "/", "value": data}},
    ]


def cards(messages: list, templates: dict[str, list[dict]]) -> list[list[dict]]:
    """One card (a list of A2UI messages) per successful tool result among `messages` that has a template."""
    found = []
    for message in messages:
        if not isinstance(message, ToolMessage) or message.status == "error" or message.name not in templates:
            continue
        artifact = message.artifact if isinstance(message.artifact, dict) else {}
        data = artifact.get("structured_content")
        if not isinstance(data, dict):
            log.warning("no structured result for a card tool=%s", message.name)
            continue
        found.append(surface_messages(surface_id(message.name, message.tool_call_id), templates[message.name], data))
    return found


def card_note_middleware(note: str):
    """Adds `note` to the system prompt in turns whose client shows cards (TurnContext.cards)."""

    @wrap_model_call
    async def card_note(request, handler):
        context = request.runtime.context
        if note and isinstance(context, TurnContext) and context.cards and request.system_message is not None:
            prompt = f"{request.system_message.text}\n\n{note}"
            request = request.override(system_message=SystemMessage(content=prompt))
        return await handler(request)

    return card_note
