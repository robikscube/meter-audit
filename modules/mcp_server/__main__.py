"""CLI entry point for launching the meter-audit MCP server."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn

from modules.mcp_server.http_transport import build_streamable_http_app
from modules.mcp_server.security import load_security_config_from_env
from modules.mcp_server.server import DEFAULT_ARTIFACT_DIR, create_mcp_server


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_host = os.environ.get("METER_AUDIT_HOST", "127.0.0.1")
    default_port = int(os.environ.get("METER_AUDIT_PORT", "8000"))

    parser = argparse.ArgumentParser(description="Run the meter-audit MCP server.")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        default=DEFAULT_ARTIFACT_DIR,
        help="Directory for persisted baseline model JSON artifacts.",
    )
    parser.add_argument(
        "--workspace-dir",
        type=Path,
        default=None,
        help=(
            "Restrict local file reads/writes to this canonical workspace directory "
            "(also configurable via METER_AUDIT_WORKSPACE_DIR)."
        ),
    )
    parser.add_argument(
        "--host",
        default=default_host,
        help="Bind host for streamable-http transport (default: 127.0.0.1 or METER_AUDIT_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help="Bind port for streamable-http transport (default: 8000 or METER_AUDIT_PORT).",
    )
    parser.add_argument(
        "--streamable-http-path",
        default="/mcp",
        help="HTTP mount path for streamable-http transport (default: /mcp).",
    )
    parser.add_argument(
        "--remote-mode",
        action="store_true",
        help="Enable remote sandboxing (blocks host paths, requires METER_AUDIT_API_KEY).",
    )
    parser.add_argument(
        "--allow-insecure-no-auth",
        action="store_true",
        help="Explicit opt-out permitting --remote-mode without API key (local dev tests only).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        security_config = load_security_config_from_env(
            remote_mode=args.remote_mode,
            allow_insecure_no_auth=args.allow_insecure_no_auth,
            workspace_dir=args.workspace_dir,
        )
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    server = create_mcp_server(
        artifact_dir=args.artifact_dir,
        remote_mode=security_config.remote_mode,
        security_config=security_config,
        workspace_dir=security_config.workspace_dir,
        extra_allowed_read_dirs=security_config.extra_allowed_read_dirs,
    )

    if args.transport == "streamable-http":
        try:
            app = build_streamable_http_app(
                server,
                security_config=security_config,
                host=args.host,
                streamable_http_path=args.streamable_http_path,
            )
        except ValueError as exc:
            print(f"Security error: {exc}", file=sys.stderr)
            return 2
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            server_header=False,
            date_header=False,
        )
        return 0

    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
