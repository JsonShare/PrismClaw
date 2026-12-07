"""Static shared-token auth for the streamable-http transport.

MCP clients send headers once at connection time, so per-request signed
timestamps are not an option; a secret compared with ``hmac.compare_digest``
is the appropriate boundary. The token is provisioned through the
``LIGHTRAG_TOKEN`` environment variable. Fails closed: an unset token rejects
all MCP traffic over HTTP.

/health and /ready are exempt so container orchestrators can probe without
credentials. /ready only exposes a liveness/readiness verdict, no upstream
config or secrets.
"""

from __future__ import annotations

import hmac
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

_EXEMPT_PATHS = {"/health", "/ready", "/"}


class TokenAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in _EXEMPT_PATHS:
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            provided = auth[7:]
        else:
            provided = auth
        if not self._token:
            logger.error("LIGHTRAG_TOKEN is empty; rejecting HTTP MCP request (fail-closed)")
            return JSONResponse({"error": "server token not configured"}, status_code=503)
        if not hmac.compare_digest(provided, self._token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)
