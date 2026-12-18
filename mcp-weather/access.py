"""Who may call the MCP endpoint.

On kind the server is only reachable inside the cluster and needs no key. On AKS it is published on a
public TLS name so that the AI Gateway can reach it, and only the gateway knows the key: it sends it in
the X-Api-Key header as its backend credential. Anyone else gets 401, so the tools are reachable only
through the gateway. /healthz stays open for the kubelet's probes, which go to the pod directly.
"""

import hmac
import logging

from starlette.types import ASGIApp, Receive, Scope, Send

HEADER = b"x-api-key"
REFUSED = b'{"error":{"code":"unauthorized","message":"Unauthorized."}}'
OPEN_PATHS = frozenset({"/healthz"})
log = logging.getLogger("access")


class RequireApiKey:
    """Plain ASGI middleware (not BaseHTTPMiddleware), so streamed MCP responses pass through untouched."""

    def __init__(self, app: ASGIApp, api_key: str) -> None:
        self.app = app
        self.api_key = api_key.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS or self._allowed(scope):
            await self.app(scope, receive, send)
            return
        log.info("refused request path=%s reason=missing_or_wrong_api_key", scope["path"])
        await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": REFUSED})

    def _allowed(self, scope: Scope) -> bool:
        given = next((value for name, value in scope["headers"] if name == HEADER), b"")
        return hmac.compare_digest(given, self.api_key)
