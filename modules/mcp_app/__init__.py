"""Gate 2.6/2.8 SEP-1865 MCP App review board package (`ui://meter-audit/review-board`)."""

from modules.mcp_app.board import (
    HARD_SEP1865_LIMIT_BYTES,
    MAX_INITIAL_ROWS,
    MAX_TEMP_BINS_PER_PERIOD,
    aggregate_time_series_points,
    bin_energy_vs_temp_points,
    build_review_board_payload,
    format_review_board_text_summary,
    sanitize_audit_comparison_for_view,
    sanitize_exploratory_trend_for_view,
    serialize_review_board_payload,
    strip_meter_profile_for_view,
)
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
    "HARD_SEP1865_LIMIT_BYTES",
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MAX_INITIAL_ROWS",
    "MAX_TEMP_BINS_PER_PERIOD",
    "MCP_APP_MIME_TYPE",
    "MCP_APP_RESOURCE_URI",
    "aggregate_time_series_points",
    "bin_energy_vs_temp_points",
    "build_review_board_payload",
    "escape_json_for_html_script",
    "format_review_board_text_summary",
    "get_review_board_resource_meta",
    "render_review_board_html",
    "sanitize_audit_comparison_for_view",
    "sanitize_exploratory_trend_for_view",
    "serialize_review_board_payload",
    "strip_meter_profile_for_view",
    "verify_html_csp_and_design_invariants",
]
