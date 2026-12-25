"""Streamable HTTP ASGI transport wrapper for the meter-audit MCP server.

Wraps ``MCPServer.streamable_http_app()`` (``mcp==2.4.1``) with pure ASGI security
middlewares (security headers, body-size cap, constant-time API key auth, bounded
sliding-window rate limiting, and request timeout) plus an unauthenticated ``/health``
liveness endpoint returning zero sensitive metadata.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from modules.mcp_server.security import (
    ApiKeyAuthMiddleware,
    ASGIApp,
    RemoteSecurityConfig,
    RequestBodySizeLimitMiddleware,
    RequestTimeoutMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
    SlidingWindowRateLimitMiddleware,
)

HEALTH_PATH = "/health"
EXEMPT_PATHS: frozenset[str] = frozenset({HEALTH_PATH})


def _health_endpoint(_request: Request) -> JSONResponse:
    """Minimal liveness probe containing zero sensitive host, version, or env details."""
    return JSONResponse({"status": "ok"})


def _parse_allowed_hosts(env: Mapping[str, str] | None = None) -> list[str]:
    source = os.environ if env is None else env
    raw = source.get("METER_AUDIT_ALLOWED_HOSTS", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def build_streamable_http_app(
    server: MCPServer,
    *,
    security_config: RemoteSecurityConfig,
    host: str = "127.0.0.1",
    streamable_http_path: str = "/mcp",
    stateless_http: bool = True,
    json_response: bool = True,
    max_sessions: int | None = 100,
    session_idle_timeout: float | None = 300.0,
    transport_security: TransportSecuritySettings | None = None,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> ASGIApp:
    """Return a hardened ASGI app wrapping ``server.streamable_http_app()``.

    Fails closed when ``security_config.remote_mode`` is True and no API key is
    configured (unless ``allow_insecure_no_auth=True`` was explicitly set for
    local development tests).
    """
    if (
        security_config.remote_mode
        and not security_config.api_keys
        and not security_config.allow_insecure_no_auth
    ):
        raise ValueError(
            "METER_AUDIT_API_KEY (or RemoteSecurityConfig.api_keys) is required when "
            "remote_mode=True. Failing closed."
        )

    effective_hosts = allowed_hosts if allowed_hosts is not None else _parse_allowed_hosts()
    effective_ts = transport_security
    if effective_ts is None and effective_hosts:
        effective_ts = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=effective_hosts,
            allowed_origins=allowed_origins or [],
        )

    max_body = security_config.effective_max_http_body_bytes
    starlette_app = server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        json_response=json_response,
        stateless_http=stateless_http,
        max_request_body_size=max_body,
        max_sessions=max_sessions,
        session_idle_timeout=session_idle_timeout,
        transport_security=effective_ts,
        host=host,
    )
    starlette_app.routes.append(Route(HEALTH_PATH, endpoint=_health_endpoint, methods=["GET"]))

    limiter = rate_limiter or SlidingWindowRateLimiter(
        max_requests=security_config.rate_limit_requests,
        window_s=security_config.rate_limit_window_s,
        max_clients=security_config.max_rate_limit_clients,
    )

    # Pure ASGI stack (innermost to outermost):
    # Timeout -> RateLimit -> Auth -> BodySizeLimit -> SecurityHeaders.
    wrapped: ASGIApp = RequestTimeoutMiddleware(
        starlette_app,
        timeout_s=security_config.request_timeout_s,
        exempt_paths=EXEMPT_PATHS,
    )
    wrapped = SlidingWindowRateLimitMiddleware(
        wrapped,
        limiter=limiter,
        exempt_paths=EXEMPT_PATHS,
    )
    if security_config.auth_required:
        wrapped = ApiKeyAuthMiddleware(
            wrapped,
            valid_keys=security_config.api_keys,
            exempt_paths=EXEMPT_PATHS,
        )
    wrapped = RequestBodySizeLimitMiddleware(
        wrapped,
        max_body_bytes=max_body,
        exempt_paths=EXEMPT_PATHS,
    )
    wrapped = SecurityHeadersMiddleware(wrapped)
    return wrapped
