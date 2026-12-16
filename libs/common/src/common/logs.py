"""One log format for every service."""

import logging
import os

_NOISY = (
    "httpx", "httpx2", "httpcore", "httpcore2", "mcp.client", "sse_starlette",
    # The Azure Monitor exporter logs every upload at INFO; exported as logs, that feeds on itself.
    "azure.core.pipeline.policies.http_logging_policy", "azure.monitor.opentelemetry.exporter",
)  # fmt: skip


def setup_logging(service: str) -> logging.Logger:
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level if level in logging.getLevelNamesMapping() else "INFO",
        format=f"%(asctime)s %(levelname)s service={service} logger=%(name)s %(message)s",
        force=True,
    )
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)
    return logging.getLogger(service)
