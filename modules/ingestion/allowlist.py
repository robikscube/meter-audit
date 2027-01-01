"""Gate 2.8.3 (`v2.8.3`) strict allowlist column/field projection & zero-PII egress guard.

Implements ISO/IEC 20889 attribute suppression and allowlist-only vertical projection:
- Only pre-approved engineering/audit column names, opaque SHA-256 source handles,
  non-reversible positional identifiers (`sheet_0`, `col_0`, `meter_slot_1`, `row-000001`),
  and allowlisted structured enum notes may leave `modules/ingestion/`, `modules/mcp_server/`,
  and `modules/mcp_app/` into LLM/host context.
- Eliminates runtime dependency on reversible PII token maps (`logs/pii_token_map.json`)
  and reversible tokens (`CUST_001`, `ACCT_001`, `METER_001`, `ADDR_001`, `EMAIL_001`,
  `PHONE_001`).
- Provides deterministic fail-closed error sanitization and egress violation scanning.

Zero external dependencies (Python stdlib + frozen `contracts/`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from contracts import FuelType

ALLOWLISTED_CLEANED_COLUMNS: Final[tuple[str, ...]] = (
    "timestamp_start",
    "timestamp_end",
    "value",
    "unit",
    "fuel_type",
    "peak_kw",
    "peak_kva",
    "read_type",
    "is_estimated",
    "billing_days",
    "invoice_subtotal_value",
    "checksum_status",
    "forensic_flags",
)

ALLOWLISTED_CANONICAL_ROLES: Final[frozenset[str]] = frozenset(
    {
        *ALLOWLISTED_CLEANED_COLUMNS,
        "timestamp",
        "period_start",
        "period_end",
        "quality_flag",
        "temperature_c",
        "avg_temperature_c",
        "status",
        "meter_slot",
    }
)

# Fixed non-PII North American public utility signatures preserved solely as static
# canonical tokens for v2.7.1 advisory jurisdiction routing (never echoing raw prose).
PUBLIC_UTILITY_HEADER_SIGNATURES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("hydro_one", ("hydro_one", "hydro one")),
    ("toronto_hydro", ("toronto_hydro", "toronto hydro")),
    ("ieso", ("ieso",)),
    ("alectra", ("alectra",)),
    ("enbridge_ontario", ("enbridge_ontario", "enbridge ontario")),
    ("oeb", ("oeb",)),
    ("hydro_quebec", ("hydro_quebec", "hydro-quebec", "hydro-québec", "hydroquebec", "hq_sge")),
    ("energir", ("energir", "énergir")),
    ("nova_scotia_power", ("nova_scotia_power", "nova scotia power", "nspower")),
    ("efficiency_ns", ("efficiency_ns", "efficiencyns")),
    ("pge", ("pge", "pg_e", "pg&e")),
    ("sce", ("sce_",)),
    ("sdge", ("sdge", "sdg&e")),
    ("cpuc", ("cpuc",)),
    ("nmec", ("nmec",)),
)

ALLOWLISTED_READ_TYPES: Final[frozenset[str]] = frozenset(
    {"actual", "estimated", "final", "initial", "customer", "interpolated", "missing"}
)
ALLOWLISTED_CHECKSUM_STATUSES: Final[frozenset[str]] = frozenset(
    {"passed", "failed", "not_applicable"}
)
_FORENSIC_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Z][A-Z0-9_]{2,48}$")

# Patterns that must NEVER appear in LLM-visible / MCP egress payloads.
REVERSIBLE_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9_])(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3}(?![A-Za-z0-9_])"
)
_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?![A-Za-z0-9])"
)
_PHONE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9.\-])"
    r"(?:\+1[\s.\-])?(?:\(\d{3}\)[\s.\-]?\d{3}[\s.\-]\d{4}|\d{3}[\s.\-]\d{3}[\s.\-]\d{4})"
    r"(?![A-Za-z0-9\-])"
)
_CA_POSTAL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9])"
    r"[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTVWXYZ][\s\-]?\d[ABCEGHJ-NPRSTVWXYZ]\d"
    r"(?![A-Za-z0-9])"
)
_HOST_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:[A-Za-z]:(?:\\{1,2}|/)(?:Users|home|Documents and Settings)(?:\\{1,2}|/)[^\s\"'`,;)}\]]+|"
    r"/(?:Users|home)/[^\s\"'`,;)}\]]+)"
)
_SAFE_EXT_RE: Final[re.Pattern[str]] = re.compile(r"^\.[a-z0-9]{1,8}$")
_SAFE_SITE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_ACCOUNT_OR_METER_LITERAL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:acct|account|compte|mtr|meter|compteur|s/n|serial)"
    r"[\s_\-#:.]*(?:no\.?|num[ée]ro|number)?[\s_\-#:.]*"
    r"(?:[A-Za-z0-9]+[\-_])*[A-Za-z0-9]*\d{4,}[A-Za-z0-9\-]*"
)
_STREET_ADDRESS_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b\d{1,5}\s+(?:(?:rue|boul\.?|boulevard|chemin|ch\.?|avenue|av\.?)\s+[A-Za-zÀ-ÖØ-öø-ÿ'\-]+"
    r"|[A-Za-zÀ-ÖØ-öø-ÿ'\-]+\s+(?:street|st\.?|avenue|ave\.?|boulevard|blvd\.?|road|rd\.?|drive|dr\.?))\b"
)


def compute_bytes_sha256(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def build_opaque_source_handle(
    sha256_hex: str,
    *,
    fuel_type: FuelType | None = None,
) -> str:
    """Derive a deterministic, non-reversible opaque handle from file SHA-256 + fuel type."""
    if fuel_type == FuelType.NATURAL_GAS:
        prefix = "gas"
    elif fuel_type == FuelType.ELECTRICITY:
        prefix = "elec"
    else:
        prefix = "doc"
    short_hash = sha256_hex.strip().lower()[:8] or "00000000"
    return f"{prefix}_src_{short_hash}"


def build_opaque_source_rel_path(
    sha256_hex: str,
    *,
    ext: str,
    fuel_type: FuelType | None = None,
    subdir: str = "raw",
) -> str:
    """Build an opaque workspace-relative path with zero raw filename characters."""
    handle = build_opaque_source_handle(sha256_hex, fuel_type=fuel_type)
    clean_ext = ext.strip().lower()
    if not clean_ext.startswith("."):
        clean_ext = f".{clean_ext}" if clean_ext else ".dat"
    if not _SAFE_EXT_RE.match(clean_ext):
        clean_ext = ".dat"
    safe_dir = subdir.strip().lower()
    if safe_dir not in {"raw", "cleaned"}:
        safe_dir = "raw"
    return f"{safe_dir}/{handle}{clean_ext}"


def build_opaque_site_and_series_ids(opaque_handle: str) -> tuple[str, str]:
    """Derive default ``(site_id, series_id)`` strictly from an opaque handle."""
    safe = re.sub(r"[^a-z0-9_-]+", "_", opaque_handle.strip().lower()).strip("_") or "meter"
    return f"site-{safe}", f"series-{safe}"


def match_public_utility_signature(raw_header: str) -> str | None:
    """Match an explicit non-PII North American public utility header token (or None)."""
    lowered = raw_header.strip().lower()
    if not lowered:
        return None
    for canonical, aliases in PUBLIC_UTILITY_HEADER_SIGNATURES:
        for alias in aliases:
            if alias in lowered:
                return canonical
    return None


def project_column_name(
    raw_name: str,
    *,
    role: str | None = None,
) -> str | None:
    """Project a raw column header onto the strict canonical allowlist (or None to drop).

    Non-allowlisted raw headers are deterministically suppressed so customer names,
    account numbers, or free-text header annotations never cross into LLM context.
    """
    if role == "value":
        utility_sig = match_public_utility_signature(raw_name)
        if utility_sig is not None:
            return f"{utility_sig}_kwh"
        return "value"
    if role is not None and role in ALLOWLISTED_CANONICAL_ROLES:
        return role

    norm = re.sub(r"[^a-z0-9]+", "_", raw_name.strip().lower()).strip("_")
    if norm in ALLOWLISTED_CANONICAL_ROLES:
        return norm
    utility_sig = match_public_utility_signature(raw_name)
    if utility_sig is not None:
        return f"{utility_sig}_kwh"
    return None


def project_detected_columns(
    *,
    raw_columns: Sequence[str],
    timestamp_col: str,
    end_col: str | None = None,
    value_col: str,
    unit_col: str | None = None,
    quality_col: str | None = None,
    peak_kw_col: str | None = None,
    peak_kva_col: str | None = None,
    meter_id_col: str | None = None,
    companion_cols: Sequence[str] = (),
) -> tuple[tuple[str, ...], str, str, str | None, str | None]:
    """Return strictly allowlisted ``(detected_columns, ts_col, val_col, kw_col, kva_col)``.

    Drops every unmapped/extra raw column header and maps every engineering column to its
    allowlisted canonical identifier (preserving only fixed non-PII public utility tokens
    for advisory jurisdiction routing).
    """
    ts_proj = "timestamp_start"
    val_proj = project_column_name(value_col, role="value") or "value"
    kw_proj = "peak_kw" if peak_kw_col is not None else None
    kva_proj = "peak_kva" if peak_kva_col is not None else None

    projected: list[str] = [ts_proj]
    if end_col is not None:
        projected.append("timestamp_end")
    projected.append(val_proj)
    if unit_col is not None:
        projected.append("unit")
    if kw_proj is not None:
        projected.append(kw_proj)
    if kva_proj is not None:
        projected.append(kva_proj)
    if quality_col is not None:
        projected.append("quality_flag")
    if meter_id_col is not None:
        projected.append("meter_slot")
    for idx, _comp in enumerate(companion_cols, start=1):
        projected.append(f"companion_channel_{idx}")

    # Preserve non-PII public utility header signal if present on any raw column.
    for raw_col in raw_columns:
        sig = match_public_utility_signature(raw_col)
        if sig is not None:
            sig_token = f"{sig}_kwh"
            if sig_token not in projected:
                projected.append(sig_token)

    return tuple(projected), ts_proj, val_proj, kw_proj, kva_proj


def project_structured_source_note(
    *,
    read_type: str | None = None,
    checksum_status: str | None = None,
    forensic_flags: str | None = None,
) -> str:
    """Build a strictly allowlisted ``BillTableRow.source_note`` from structured enum fields.

    Free-text ``note``/``comment`` columns from raw utility files are NEVER read or emitted.
    """
    parts: list[str] = []
    if read_type:
        rt = read_type.strip().lower()
        if rt in ALLOWLISTED_READ_TYPES and rt != "actual":
            parts.append(f"read={rt}")
    if checksum_status:
        cs = checksum_status.strip().lower()
        if cs in ALLOWLISTED_CHECKSUM_STATUSES and cs != "not_applicable":
            parts.append(f"checksum={cs}")
    if forensic_flags:
        codes = [
            tok.strip()
            for tok in forensic_flags.split("|")
            if tok.strip() and _FORENSIC_CODE_RE.match(tok.strip())
        ]
        if codes:
            parts.append("flags=" + "|".join(codes))
    return ";".join(parts)


def is_safe_explicit_identifier(value: str | None) -> bool:
    """Return True iff ``value`` is a safe opaque identifier with zero PII or spaces."""
    if value is None or not value.strip():
        return False
    candidate = value.strip()
    if scan_egress_for_violations(candidate):
        return False
    if _ACCOUNT_OR_METER_LITERAL_RE.search(candidate) or _STREET_ADDRESS_RE.search(candidate):
        return False
    return bool(_SAFE_SITE_ID_RE.match(candidate))


def sanitize_explicit_identifier(
    value: str | None,
    *,
    fallback: str,
) -> str:
    """Ensure an explicit ``site_id`` / ``series_id`` contains zero PII or reversible tokens."""
    if value is None or not value.strip():
        return fallback
    candidate = value.strip()
    if is_safe_explicit_identifier(candidate):
        return candidate
    # Collapse arbitrary unsafe prose (spaces, punctuation, long client strings) to opaque fallback.
    return fallback


def sanitize_error_for_egress(
    message: str,
    *,
    workspace_dir: Path | None = None,
    raw_paths: Sequence[str] = (),
) -> str:
    """Fail-closed sanitizer for MCP error messages before returning to LLM/host context.

    Strips host/workspace paths, raw filenames/stems, reversible PII tokens,
    ``pii_token_map.json`` references, emails, phone numbers, Canadian postal codes,
    account/meter literals, and street-address literals.
    """
    cleaned = message
    if workspace_dir is not None:
        ws_variants = {str(workspace_dir), str(workspace_dir.resolve(strict=False))}
        for ws in sorted(ws_variants, key=len, reverse=True):
            cleaned = cleaned.replace(ws, "<workspace>")
            cleaned = cleaned.replace(ws.replace("\\", "/"), "<workspace>")

    for raw_p in raw_paths:
        if not raw_p or not raw_p.strip():
            continue
        cleaned = cleaned.replace(raw_p, "<redacted_path>")
        try:
            p_obj = Path(raw_p)
            if p_obj.name and len(p_obj.name) >= 3:
                cleaned = cleaned.replace(p_obj.name, "<redacted_file>")
            if p_obj.stem and len(p_obj.stem) >= 3:
                cleaned = cleaned.replace(p_obj.stem, "<redacted_file>")
        except ValueError:
            pass

    cleaned = _HOST_PATH_RE.sub("<redacted_path>", cleaned)
    cleaned = cleaned.replace("logs/pii_token_map.json", "<retired_token_map>")
    cleaned = cleaned.replace("pii_token_map.json", "<retired_token_map>")
    cleaned = REVERSIBLE_TOKEN_RE.sub("[REDACTED]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED]", cleaned)
    cleaned = _CA_POSTAL_RE.sub("[REDACTED]", cleaned)
    cleaned = _ACCOUNT_OR_METER_LITERAL_RE.sub("[REDACTED]", cleaned)
    cleaned = _STREET_ADDRESS_RE.sub("[REDACTED]", cleaned)
    return cleaned


def scan_egress_for_violations(payload_text: str) -> tuple[str, ...]:
    """Deterministically scan serialized egress text for disallowed PII or token-map leaks."""
    violations: list[str] = []
    if REVERSIBLE_TOKEN_RE.search(payload_text):
        violations.append("Reversible PII token (CUST/ACCT/METER/ADDR/EMAIL/PHONE_NNN) detected.")
    if "pii_token_map.json" in payload_text:
        violations.append("Legacy reversible token map path 'pii_token_map.json' detected.")
    if _EMAIL_RE.search(payload_text):
        violations.append("Email address pattern detected in egress payload.")
    if _PHONE_RE.search(payload_text):
        violations.append("Phone number pattern detected in egress payload.")
    if _CA_POSTAL_RE.search(payload_text):
        violations.append("Canadian postal code pattern detected in egress payload.")
    if _HOST_PATH_RE.search(payload_text):
        violations.append("Host filesystem user path detected in egress payload.")
    return tuple(violations)


__all__ = [
    "ALLOWLISTED_CANONICAL_ROLES",
    "ALLOWLISTED_CHECKSUM_STATUSES",
    "ALLOWLISTED_CLEANED_COLUMNS",
    "ALLOWLISTED_READ_TYPES",
    "PUBLIC_UTILITY_HEADER_SIGNATURES",
    "REVERSIBLE_TOKEN_RE",
    "build_opaque_site_and_series_ids",
    "build_opaque_source_handle",
    "build_opaque_source_rel_path",
    "compute_bytes_sha256",
    "is_safe_explicit_identifier",
    "match_public_utility_signature",
    "project_column_name",
    "project_detected_columns",
    "project_structured_source_note",
    "sanitize_error_for_egress",
    "sanitize_explicit_identifier",
    "scan_egress_for_violations",
]
