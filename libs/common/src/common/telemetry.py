"""OpenTelemetry for every service: traces, logs and metrics to Application Insights.

Call setup_telemetry() once at startup, before the web app and HTTP clients are created: the Microsoft
OpenTelemetry distro then instruments FastAPI (incoming requests) and httpx (outgoing calls, with the W3C
`traceparent` header), so one chat turn is one trace across the BFF, the agent and the MCP server. Each
service shows up as its own cloud_RoleName; the pod is cloud_RoleInstance.

Without APPLICATIONINSIGHTS_CONNECTION_STRING nothing is set up (tests, local runs). Needs the
`common[telemetry]` extra.
"""

import logging
import socket
from dataclasses import dataclass
from typing import Any

from microsoft.opentelemetry import use_microsoft_opentelemetry
from opentelemetry.sdk.resources import Resource

from common.settings import env_str

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TelemetrySettings:
    connection_string: str | None
    record_content: bool  # prompts, responses, tool arguments and results in GenAI spans (the agent)

    @classmethod
    def from_env(cls) -> "TelemetrySettings":
        return cls(
            connection_string=env_str("APPLICATIONINSIGHTS_CONNECTION_STRING", "-").removeprefix("-") or None,
            record_content=env_str("TELEMETRY_RECORD_CONTENT", "false").lower() == "true",
        )


def setup_telemetry(
    service: str, version: str, settings: TelemetrySettings, instrumentation_options: dict[str, Any] | None = None
) -> bool:
    """Send this service's telemetry to Application Insights; False (and nothing set up) without a connection
    string. `instrumentation_options` adds per-library options, e.g. the agent identity for LangChain."""
    if not settings.connection_string:
        log.info("telemetry off: APPLICATIONINSIGHTS_CONNECTION_STRING not set")
        return False
    use_microsoft_opentelemetry(
        enable_azure_monitor=True,
        azure_monitor_connection_string=settings.connection_string,
        resource=Resource.create(
            {"service.name": service, "service.version": version, "service.instance.id": socket.gethostname()}
        ),
        enable_sensitive_data=settings.record_content,
        # The exporter's retry buffer refuses a folder under a world-writable directory without the sticky
        # bit, which is what an emptyDir on /tmp is. It would be lost with the pod anyway: send directly.
        azure_monitor_exporter_disable_offline_storage=True,
        instrumentation_options=instrumentation_options or {},
    )
    log.info("telemetry on: service=%s version=%s record_content=%s", service, version, settings.record_content)
    return True
