"""Thin MCP protocol adapter exposing the 15 deterministic V2.5 M&V 2.0 tools."""

from modules.mcp_server.http_transport import build_streamable_http_app
from modules.mcp_server.security import (
    DEFAULT_ALLOWED_EGRESS_HOSTS,
    DEFAULT_ALLOWED_EXTENSIONS,
    RemoteSecurityConfig,
    SecurityValidationError,
    SlidingWindowRateLimiter,
    build_egress_httpx_event_hooks,
    ephemeral_uploaded_file,
    load_security_config_from_env,
    reject_host_path_in_remote_mode,
    resolve_workspace_path,
    sanitize_upload_filename,
    validate_egress_redirect,
    validate_egress_url,
    validate_path_string,
    validate_safe_identifier,
    verify_api_key,
)
from modules.mcp_server.server import DEFAULT_ARTIFACT_DIR, create_mcp_server

__all__ = [
    "DEFAULT_ALLOWED_EGRESS_HOSTS",
    "DEFAULT_ALLOWED_EXTENSIONS",
    "DEFAULT_ARTIFACT_DIR",
    "RemoteSecurityConfig",
    "SecurityValidationError",
    "SlidingWindowRateLimiter",
    "build_egress_httpx_event_hooks",
    "build_streamable_http_app",
    "create_mcp_server",
    "ephemeral_uploaded_file",
    "load_security_config_from_env",
    "reject_host_path_in_remote_mode",
    "resolve_workspace_path",
    "sanitize_upload_filename",
    "validate_egress_redirect",
    "validate_egress_url",
    "validate_path_string",
    "validate_safe_identifier",
    "verify_api_key",
]
