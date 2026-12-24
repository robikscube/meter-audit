"""Thin MCP protocol adapter exposing the 5 deterministic V1 M&V 2.0 tools."""

from modules.mcp_server.server import DEFAULT_ARTIFACT_DIR, create_mcp_server

__all__ = [
    "DEFAULT_ARTIFACT_DIR",
    "create_mcp_server",
]
