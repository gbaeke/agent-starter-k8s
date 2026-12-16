"""The agent's part of telemetry: GenAI spans for LangGraph/Deep Agents, on top of common.telemetry.

The Microsoft OpenTelemetry distro instruments LangChain through its callback system, following the
OpenTelemetry semantic conventions for generative AI. Each turn gets:

  POST /                            the incoming A2A request (ASGI middleware in main.py), child of the BFF's call
    invoke_agent weather            gen_ai.agent.id/name/version, gen_ai.conversation.id (= A2A contextId)
      chat gpt-6-luna               one per model call: tokens, and prompt + response when content is recorded
      execute_tool get_weather      one per tool call: arguments + result when content is recorded
        MCP send tools/call         the MCP client puts the trace context in the request's _meta

Foundry matches traces to the registered external agent on gen_ai.agent.id. The distro turns off its
OpenAI SDK instrumentation when LangChain is installed, so model calls are not traced twice.
"""

import logging
from dataclasses import dataclass

from common.telemetry import TelemetrySettings, setup_telemetry


@dataclass(frozen=True)
class AgentIdentity:
    """How the agent appears in traces; `id` must match the Foundry registration's OpenTelemetry agent ID."""

    id: str
    name: str
    description: str
    version: str


class _DropGraphLifecycleWarnings(logging.Filter):
    """microsoft-opentelemetry 1.6.1 adds its tracer to LangGraph's interrupt/resume callback manager too, but
    doesn't implement on_interrupt/on_resume, so every approval logs a warning. The trace itself is complete
    (the turn ends through the normal callbacks). Remove this once the distro implements them."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not ("LangChainTracer.on_interrupt" in message or "LangChainTracer.on_resume" in message)


def setup_agent_telemetry(settings: TelemetrySettings, agent: AgentIdentity) -> bool:
    langchain = {
        "agent_id": agent.id,
        "agent_name": agent.name,
        "agent_description": agent.description,
        "agent_version": agent.version,
    }
    if not setup_telemetry(agent.id, agent.version, settings, {"langchain": langchain}):
        return False
    logging.getLogger("langchain_core.callbacks.manager").addFilter(_DropGraphLifecycleWarnings())
    return True
