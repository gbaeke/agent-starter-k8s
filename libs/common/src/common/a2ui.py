"""A2UI v1.0 over A2A: the constants and checks the agent and the BFF share.

A2UI (https://a2ui.org) describes a UI as JSON: components from a catalog the client trusts, plus a data
model. No code travels; the client draws the components with its own widgets. Over A2A it rides in data
parts of type `application/a2ui+json`, each holding a list of A2UI messages.

The A2A extension (EXTENSION_URI) makes the client say, in every message, which catalogs it can draw
(`a2uiRendererCapabilities` in the message metadata). An agent sends A2UI only in reply to a message that
says so: the web UI does, the CLI doesn't.
"""

from typing import Any

VERSION = "1.0"
EXTENSION_URI = "https://a2ui.org/a2a-extension/a2ui/v1.0"
MIME_TYPE = "application/a2ui+json"
BASIC_CATALOG = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
CAPABILITIES_KEY = "a2uiRendererCapabilities"


def renderer_capabilities(catalogs: tuple[str, ...] = (BASIC_CATALOG,)) -> dict[str, Any]:
    """Message metadata a client sends to say it can draw A2UI with these catalogs."""
    return {CAPABILITIES_KEY: {VERSION: {"supportedCatalogIds": list(catalogs)}}}


def accepts(metadata: dict[str, Any] | None, catalog: str = BASIC_CATALOG) -> bool:
    """Whether a message's metadata says its sender draws A2UI v1.0 with `catalog`."""
    capabilities = ((metadata or {}).get(CAPABILITIES_KEY) or {}).get(VERSION) or {}
    catalogs = capabilities.get("supportedCatalogIds") if isinstance(capabilities, dict) else None
    return isinstance(catalogs, list) and catalog in catalogs
