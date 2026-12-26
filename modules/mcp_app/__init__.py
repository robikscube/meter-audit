"""Gate 2.6 SEP-1865 MCP App review board package (`ui://meter-audit/review-board`)."""

from modules.mcp_app.board import MAX_INITIAL_ROWS, build_review_board_payload
from modules.mcp_app.csp import (
    ALLOWED_APP_ONLY_TOOLS,
    ALLOWED_BRIDGE_METHODS,
    DEFAULT_IFRAME_CSP,
    MAX_INITIAL_PAYLOAD_BYTES,
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    escape_json_for_html_script,
    get_review_board_resource_meta,
    verify_html_csp_and_design_invariants,
)
from modules.mcp_app.html_template import render_review_board_html

__all__ = [
    "ALLOWED_APP_ONLY_TOOLS",
    "ALLOWED_BRIDGE_METHODS",
    "DEFAULT_IFRAME_CSP",
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MAX_INITIAL_ROWS",
    "MCP_APP_MIME_TYPE",
    "MCP_APP_RESOURCE_URI",
    "build_review_board_payload",
    "escape_json_for_html_script",
    "get_review_board_resource_meta",
    "render_review_board_html",
    "verify_html_csp_and_design_invariants",
]
