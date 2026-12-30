"""Declarative SEP-1865 iframe CSP, XSS-safe JSON escaping, and invariant verifier."""

from __future__ import annotations

import copy
import re
from typing import Any, Final

from contracts.mcp_app import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
)

MAX_INITIAL_PAYLOAD_BYTES: Final[int] = 98_000  # strictly < 102,400 B (100 KiB)

DEFAULT_IFRAME_CSP: Final[dict[str, list[str]]] = {
    "connectDomains": [],
    "resourceDomains": [],
    "frameDomains": [],
    "baseUriDomains": [],
}

ALLOWED_BRIDGE_METHODS: Final[tuple[str, ...]] = (
    "ui/initialize",
    "ui/notifications/host-context-changed",
    "ui/notifications/tool-result",
    "ui/request-display-mode",
    "ui/update-model-context",
    "ui/message",
    "tools/call",
)

ALLOWED_APP_ONLY_TOOLS: Final[tuple[str, ...]] = (
    "paginate_meter_rows",
    "save_pre_audit_flag",
    "list_pre_audit_flags",
    "delete_pre_audit_flag",
    "export_review_artifact",
)

REQUIRED_DOMAIN_TOKENS: Final[tuple[str, ...]] = (
    "--ma-data-actual",
    "--ma-data-counterfactual",
    "--ma-data-gap",
    "--ma-data-nre",
    "--ma-audit-fail",
    "--ma-markup-accent",
)

REQUIRED_ARIA_MARKERS: Final[tuple[str, ...]] = (
    'role="tablist"',
    'role="tab"',
    'role="tabpanel"',
    "aria-live=",
    'role="alert"',
)

_INITIAL_PAYLOAD_SCRIPT_RE: Final[re.Pattern[str]] = re.compile(
    r'(<script[^>]*id="ma-initial-payload"[^>]*>)(.*?)(</script>)',
    re.DOTALL | re.IGNORECASE,
)

_SCRIPT_OPEN_RE: Final[re.Pattern[str]] = re.compile(r"<\s*script\b", re.IGNORECASE)
_SCRIPT_CLOSE_RE: Final[re.Pattern[str]] = re.compile(r"<\s*/\s*script\s*>", re.IGNORECASE)

_EXTERNAL_SCHEME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:https?|wss?)://",
    re.IGNORECASE,
)

_EXTERNAL_ATTR_RE: Final[re.Pattern[str]] = re.compile(
    r"""<\s*(?:script|link|img|iframe|object|embed|source|audio|video)\b[^>]*\b(?:src|href)\s*=\s*["']?\s*(?:https?:|//)""",
    re.IGNORECASE,
)

_FORBIDDEN_ELEMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"<\s*(?:iframe|object|embed)\b",
    re.IGNORECASE,
)

_FORBIDDEN_NETWORK_API_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:fetch\s*\(|XMLHttpRequest\b|WebSocket\b|EventSource\b|sendBeacon\b)",
)

_FORBIDDEN_SINK_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:innerHTML|outerHTML|document\.write\s*\(|eval\s*\(|new\s+Function\b)",
)

_FORBIDDEN_MUTATION_LABELS: Final[tuple[str, ...]] = (
    "re-run baseline",
    "rerun baseline",
    "re-fit model",
    "refit model",
    "click-to-exclude",
    "exclude data point",
    "override ledger",
    "author run diff",
)


def get_review_board_resource_meta() -> dict[str, Any]:
    """Return fresh SEP-1865 resource metadata with deny-by-default empty iframe CSP."""
    return {
        "ui": {
            "csp": copy.deepcopy(DEFAULT_IFRAME_CSP),
            "prefersBorder": True,
        }
    }


def escape_json_for_html_script(raw_json: str) -> str:
    """Escape characters that can break out of an HTML <script> block or JS line parser."""
    return (
        raw_json.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def verify_html_csp_and_design_invariants(html: str) -> list[str]:
    """Verify CSP, XSS-escaping, design-token, ARIA, and bridge invariants on rendered HTML.

    Returns an empty list when all invariants pass; otherwise returns human-readable violations.
    """
    violations: list[str] = []

    if not html or not html.strip():
        return ["Rendered HTML is empty."]

    lower_html = html.lower()
    if "<!doctype html>" not in lower_html:
        violations.append("Missing <!doctype html> declaration.")

    if 'name="color-scheme"' not in lower_html or 'content="light dark"' not in lower_html:
        violations.append('Missing <meta name="color-scheme" content="light dark" />.')

    # Separate embedded JSON data payload from HTML/CSS/JS template so raw payload strings
    # (e.g. site notes referencing URLs) do not masquerade as template network calls while
    # still strictly auditing the payload block for XSS breakout sequences.
    payload_matches = list(_INITIAL_PAYLOAD_SCRIPT_RE.finditer(html))
    if len(payload_matches) > 1:
        violations.append("Multiple #ma-initial-payload script blocks detected.")

    # Verify balanced <script> / </script> tags to detect unescaped </script> breakout.
    open_scripts = len(_SCRIPT_OPEN_RE.findall(html))
    close_scripts = len(_SCRIPT_CLOSE_RE.findall(html))
    if open_scripts != close_scripts:
        violations.append(
            "Unbalanced <script>/</script> tags detected "
            "(possible unescaped HTML/script breakout)."
        )

    for match in payload_matches:
        body = match.group(2)
        if "<" in body or ">" in body or "&" in body:
            violations.append(
                "Embedded #ma-initial-payload JSON contains unescaped HTML characters (<, >, &)."
            )
        if "\u2028" in body or "\u2029" in body:
            violations.append(
                "Embedded #ma-initial-payload JSON contains raw U+2028/U+2029 line terminators."
            )

    template_only = _INITIAL_PAYLOAD_SCRIPT_RE.sub(r"\1{}\3", html)
    template_lower = template_only.lower()

    # Zero external CDN / network URLs or forbidden embed tags.
    if _EXTERNAL_ATTR_RE.search(template_only):
        violations.append("External src/href attribute detected (zero-CDN invariant violated).")
    if _EXTERNAL_SCHEME_RE.search(template_only):
        violations.append("External http(s)/ws(s) URL literal detected in HTML/CSS/JS template.")
    if _FORBIDDEN_ELEMENT_RE.search(template_only):
        violations.append("Forbidden nested embed tag (<iframe>, <object>, or <embed>) detected.")

    # Zero direct network APIs.
    net_match = _FORBIDDEN_NETWORK_API_RE.search(template_only)
    if net_match:
        violations.append(f"Forbidden network API detected: {net_match.group(0).strip()}.")

    # Zero unsafe DOM/eval sinks.
    sink_match = _FORBIDDEN_SINK_RE.search(template_only)
    if sink_match:
        violations.append(f"Unsafe DOM/JS sink detected: {sink_match.group(0).strip()}.")

    # Layer 1 host-adaptive chrome invariants.
    if "background: transparent" not in template_lower and "--ma-bg-canvas: transparent" not in (
        template_lower
    ):
        violations.append("Missing transparent body/canvas background for host-adaptive chrome.")
    if "--ma-font-mono" not in template_only:
        violations.append("Missing --ma-font-mono token.")
    if "tabular-nums" not in template_only:
        violations.append("Missing font-variant-numeric: tabular-nums styling.")

    # Layer 2 strictly 6 OKLCH domain tokens.
    if "oklch(" not in template_lower:
        violations.append("Missing OKLCH color definitions for Layer 2 domain tokens.")
    for token in REQUIRED_DOMAIN_TOKENS:
        if token not in template_only:
            violations.append(f"Missing required Layer 2 domain token: {token}.")

    # Non-color encoding cues.
    if "stroke-dasharray" not in template_only:
        violations.append("Missing dashed stroke encoding (stroke-dasharray) for counterfactuals.")
    if "ma-gap-hatch" not in template_only:
        violations.append("Missing diagonal hatch pattern (ma-gap-hatch) for missing-month gaps.")

    # Fail-closed banner text invariant.
    if NOT_AUDIT_READY_BANNER not in template_only:
        violations.append(f"Missing fail-closed banner text: '{NOT_AUDIT_READY_BANNER}'.")

    # SEP-1865 bridge methods & app-only tool names.
    if "ui/download-file" in template_only:
        violations.append(
            "Forbidden iframe download method 'ui/download-file' detected; "
            "use app-only 'export_review_artifact' writing to workspace_dir/exports/."
        )
    for method in ALLOWED_BRIDGE_METHODS:
        if method not in template_only:
            violations.append(f"Missing SEP-1865 bridge method: '{method}'.")
    for tool_name in ALLOWED_APP_ONLY_TOOLS:
        if tool_name not in template_only:
            violations.append(f"Missing app-only tool reference: '{tool_name}'.")

    # WAI-ARIA landmarks & roles.
    for marker in REQUIRED_ARIA_MARKERS:
        if marker not in template_only:
            violations.append(f"Missing WAI-ARIA marker: {marker}.")

    # Read-only V2.6 non-goal check: no forbidden mutation controls.
    for phrase in _FORBIDDEN_MUTATION_LABELS:
        if phrase in template_lower:
            violations.append(f"Forbidden mutation control text detected: '{phrase}'.")

    return violations


__all__ = [
    "ALLOWED_APP_ONLY_TOOLS",
    "ALLOWED_BRIDGE_METHODS",
    "DEFAULT_IFRAME_CSP",
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MCP_APP_MIME_TYPE",
    "MCP_APP_RESOURCE_URI",
    "REQUIRED_ARIA_MARKERS",
    "REQUIRED_DOMAIN_TOKENS",
    "escape_json_for_html_script",
    "get_review_board_resource_meta",
    "verify_html_csp_and_design_invariants",
]
