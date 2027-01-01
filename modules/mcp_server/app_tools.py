"""Helpers for V2.6 MCP Apps (`SEP-1865`) resources and app-only tools.

Pure adapter helpers with zero M&V math and zero mutation of ``/raw/`` inputs:
- Lazy integration with ``modules.mcp_app`` with frozen ``contracts.mcp_app`` fallback.
- Read-only CSV/Excel row normalization, filtering, sorting, and ``< 1 MiB`` pagination.
- Atomic, workspace-confined persistence for ``logs/pre_audit_flags.json`` and
  deterministic Markdown rendering for ``logs/pre_audit_checklist.md``.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

import openpyxl  # type: ignore[import-untyped]
from pydantic import ValidationError

from contracts import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    BaselineModelArtifact,
    BillTableRow,
    BillTableRowStatus,
    DeletePreAuditFlagOutput,
    EnergyUnit,
    ExportReviewArtifactInput,
    ExportReviewArtifactOutput,
    FuelType,
    ListPreAuditFlagsOutput,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    PreAuditFlag,
    PreAuditFlagsLog,
    RecordStaticFactorChecklistOutput,
    SavePreAuditFlagOutput,
    StaticFactorChecklist,
    ToolStatus,
)
from modules.ingestion.allowlist import (
    project_structured_source_note,
    sanitize_error_for_egress,
)
from modules.ingestion.raw_pipeline import INGESTION_MANIFEST_REL_PATH
from modules.mcp_server.security import (
    SecurityValidationError,
    resolve_workspace_path,
    validate_safe_identifier,
)

MAX_PAGINATED_PAYLOAD_BYTES: Final[int] = 98_000  # strictly < 102,400 B (100 KiB)
LOGS_DIR_REL: Final[str] = "logs"
EXPORTS_DIR_REL: Final[str] = "exports"
FLAGS_JSON_REL: Final[str] = "logs/pre_audit_flags.json"
CHECKLIST_MD_REL: Final[str] = "logs/pre_audit_checklist.md"

DEFAULT_IFRAME_CSP: Final[dict[str, list[str]]] = {
    "connectDomains": [],
    "resourceDomains": [],
    "frameDomains": [],
    "baseUriDomains": [],
}

TABULAR_EXTENSIONS: Final[frozenset[str]] = frozenset({".csv", ".xlsx", ".xlsm"})

_MISSING_SENTINELS: Final[frozenset[str]] = frozenset(
    {"", "na", "n/a", "nan", "null", "none", "-", "--", "inf", "-inf", "+inf", "infinity"}
)

_FALLBACK_REVIEW_BOARD_HTML: Final[str] = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light dark" />
  <title>meter-audit Review Board</title>
  <style>
    body {
      margin: 0;
      padding: 16px;
      background: transparent;
      color: CanvasText;
      font-family: ui-sans-serif, system-ui, sans-serif;
      font-size: 14px;
      line-height: 1.5;
    }
    .card {
      border: 1px solid color-mix(in srgb, CanvasText 20%, transparent);
      border-radius: 10px;
      padding: 14px 16px;
    }
    h1 { font-size: 15px; margin: 0 0 6px; }
    p { margin: 0; opacity: 0.85; }
  </style>
</head>
<body>
  <section class="card" role="status" aria-live="polite">
    <h1>meter-audit Pre-Audit Review Board</h1>
    <p>Interactive UI module unavailable; full grounded text and JSON tool outputs remain
    available in the conversation.</p>
  </section>
</body>
</html>
"""

_COL_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "period_start": (
        "timestamp_start",
        "period_start",
        "start_date",
        "billing_start",
        "service_start",
        "date",
        "timestamp",
        "datetime",
        "read_date",
        "month",
        "period",
        "day",
        "time",
    ),
    "period_end": ("timestamp_end", "period_end", "end_date", "billing_end", "service_end"),
    "consumption_value": (
        "consumption_value",
        "overall_kwh",
        "value",
        "kwh",
        "usage_kwh",
        "energy_kwh",
        "electricity_kwh",
        "electric_kwh",
        "usage",
        "consumption",
        "hvac_kwh",
        "therms",
        "gas_therms",
        "ccf",
        "m3",
        "gj",
        "mwh",
        "wh",
        "energy",
    ),
    "peak_kw": ("peak_kw", "peak_demand_kw", "demand_kw", "max_kw", "billed_kw", "kw", "demand"),
    "avg_temperature_c": (
        "avg_temperature_c",
        "temperature_c",
        "temp_c",
        "avg_temp_c",
        "mean_temp_c",
        "outdoor_temp_c",
        "tavg_c",
        "temperature",
        "temp",
        "temp_f",
        "temperature_f",
        "avg_temp_f",
    ),
    "status": ("status", "row_status", "quality_flag", "flag"),
    "read_type": ("read_type", "read_status"),
    "checksum_status": ("checksum_status",),
    "forensic_flags": ("forensic_flags",),
    "fuel_type": ("fuel_type", "fuel", "utility_type", "service_type"),
    "unit": ("unit", "units", "consumption_unit", "uom"),
}

_UNIT_MAP: Final[dict[str, EnergyUnit]] = {
    "kwh": EnergyUnit.KWH,
    "wh": EnergyUnit.WH,
    "mwh": EnergyUnit.MWH,
    "therm": EnergyUnit.THERMS,
    "therms": EnergyUnit.THERMS,
    "ccf": EnergyUnit.CCF,
    "m3": EnergyUnit.M3,
    "m³": EnergyUnit.M3,
    "gj": EnergyUnit.GJ,
}

_STATUS_MAP: Final[dict[str, BillTableRowStatus]] = {
    "ok": "ok",
    "valid": "ok",
    "normal": "ok",
    "missing": "missing",
    "nan": "missing",
    "null": "missing",
    "gap": "missing",
    "dropout": "dropout",
    "zero_dropout": "dropout",
    "suspected_meter_dropout": "dropout",
    "estimated": "estimated",
    "est": "estimated",
    "outlier": "outlier",
}

_NON_ALNUM_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_SAFE_PAGINATION_SUBDIRS: Final[tuple[str, ...]] = ("cleaned", "raw")
# Strict allowlist pattern for date/timestamp tokens in paginated BillTableRow period cells.
_SAFE_PERIOD_CELL_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:"
    r"\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?"
    r"|[A-Za-zÀ-ÿ]{3,9}\.?\s+\d{4}"
    r"|\d{4}-Q[1-4]"
    r")$"
)


def _sanitize_period_cell(raw_val: Any, *, fallback: str) -> str:
    """Return a validated date/timestamp string or opaque ``fallback`` (never arbitrary prose)."""
    text = _format_cell_str(raw_val)
    if not text or len(text) > 40:
        return fallback
    if _SAFE_PERIOD_CELL_RE.match(text):
        return text
    return fallback


def get_review_board_resource_uri() -> str:
    """Return the MCP Apps ``ui://`` resource URI (lazy-loading ``modules.mcp_app``)."""
    try:
        mod = importlib.import_module("modules.mcp_app")
        uri = getattr(mod, "MCP_APP_RESOURCE_URI", None)
        if isinstance(uri, str) and uri.startswith("ui://"):
            return uri
    except ImportError:
        pass
    return MCP_APP_RESOURCE_URI


def get_review_board_mime_type() -> str:
    """Return the MCP Apps MIME type (lazy-loading ``modules.mcp_app``)."""
    try:
        mod = importlib.import_module("modules.mcp_app")
        mime = getattr(mod, "MCP_APP_MIME_TYPE", None)
        if isinstance(mime, str) and mime.strip():
            return mime
    except ImportError:
        pass
    return MCP_APP_MIME_TYPE


def get_review_board_resource_meta() -> dict[str, Any]:
    """Return declarative CSP resource metadata (empty ``connectDomains`` by default)."""
    fallback: dict[str, Any] = {
        "ui": {
            "csp": copy.deepcopy(DEFAULT_IFRAME_CSP),
            "prefersBorder": True,
        }
    }
    try:
        mod = importlib.import_module("modules.mcp_app")
        fn = getattr(mod, "get_review_board_resource_meta", None)
        if callable(fn):
            meta = fn()
            if isinstance(meta, Mapping):
                return copy.deepcopy(dict(meta))
    except ImportError:
        pass
    return fallback


def render_review_board_html_safe() -> str:
    """Render the self-contained MCP App HTML shell (lazy-loading ``modules.mcp_app``)."""
    try:
        mod = importlib.import_module("modules.mcp_app")
        fn = getattr(mod, "render_review_board_html", None)
        if callable(fn):
            rendered = fn()
            if isinstance(rendered, str) and rendered.strip():
                return rendered
    except ImportError:
        pass
    return _FALLBACK_REVIEW_BOARD_HTML


def get_tool_resource_meta(resource_uri: str | None = None) -> dict[str, Any]:
    """Return tool metadata linking a standard tool to the interactive review board."""
    uri = resource_uri or MCP_APP_RESOURCE_URI
    return {"ui": {"resourceUri": uri}}


def get_app_only_tool_meta(resource_uri: str | None = None) -> dict[str, Any]:
    """Return tool metadata marking a tool strictly app-only (``visibility: ['app']``)."""
    uri = resource_uri or MCP_APP_RESOURCE_URI
    return {"ui": {"visibility": ["app"], "resourceUri": uri}}


def _norm_header(name: str) -> str:
    return _NON_ALNUM_RE.sub("_", name.strip().lower()).strip("_")


def _find_column(headers: Sequence[str], role: str) -> str | None:
    normalized = {_norm_header(h): h for h in headers if h is not None}
    for alias in _COL_ALIASES[role]:
        if alias in normalized:
            return normalized[alias]
    if role == "consumption_value":
        for norm, original in normalized.items():
            if any(tok in norm for tok in ("kwh", "mwh", "therm", "ccf", "gj", "m3")):
                return original
    return None


def _is_fahrenheit_column(col_name: str | None) -> bool:
    if not col_name:
        return False
    norm = _norm_header(col_name)
    return (
        norm.endswith("_f")
        or norm in {"degf", "fahrenheit", "tempf"}
        or "temp_f" in norm
        or "temperature_f" in norm
        or "(f)" in col_name.lower()
    )


def _format_cell_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    return str(value).strip()


def _parse_optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    text = str(value).strip().replace(",", "")
    if text.lower() in _MISSING_SENTINELS:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _infer_unit(raw_unit: Any, value_col: str | None) -> EnergyUnit:
    unit_text = _format_cell_str(raw_unit).lower()
    if unit_text in _UNIT_MAP:
        return _UNIT_MAP[unit_text]
    if value_col:
        norm = _norm_header(value_col)
        if "mwh" in norm:
            return EnergyUnit.MWH
        if "therm" in norm:
            return EnergyUnit.THERMS
        if "ccf" in norm:
            return EnergyUnit.CCF
        if "gj" in norm:
            return EnergyUnit.GJ
        if "m3" in norm or "m³" in value_col.lower():
            return EnergyUnit.M3
        if "kwh" in norm:
            return EnergyUnit.KWH
        if norm.endswith("_wh") or norm == "wh":
            return EnergyUnit.WH
    return EnergyUnit.KWH


def _infer_fuel_type(raw_fuel: Any, unit: EnergyUnit, value_col: str | None) -> FuelType:
    text = _norm_header(_format_cell_str(raw_fuel))
    if text in {"natural_gas", "gas", "ng", "nat_gas", "gaz_naturel"}:
        return FuelType.NATURAL_GAS
    if text in {"electricity", "electric", "elec", "power", "electricite"}:
        return FuelType.ELECTRICITY
    if unit in {EnergyUnit.THERMS, EnergyUnit.CCF, EnergyUnit.M3, EnergyUnit.GJ}:
        return FuelType.NATURAL_GAS
    if value_col and any(
        tok in _norm_header(value_col) for tok in ("gas", "therm", "ccf", "m3", "gj")
    ):
        return FuelType.NATURAL_GAS
    return FuelType.ELECTRICITY


def _infer_status(raw_status: Any, consumption_value: float | None) -> BillTableRowStatus:
    text = _norm_header(_format_cell_str(raw_status))
    if text in _STATUS_MAP:
        return _STATUS_MAP[text]
    if consumption_value is None:
        return "missing"
    return "ok"


def _read_tabular_records(file_path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            headers = [h for h in (reader.fieldnames or []) if h is not None]
            rows = [dict(row) for row in reader]
            return headers, rows

    if suffix in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            sheet = wb.active
            if sheet is None:
                return [], []
            row_iter = sheet.iter_rows(values_only=True)
            header_row = next(row_iter, None)
            if not header_row:
                return [], []
            headers = [
                _format_cell_str(cell) if cell is not None else f"col_{idx}"
                for idx, cell in enumerate(header_row)
            ]
            records: list[dict[str, Any]] = []
            for values in row_iter:
                if values is None or all(v is None or _format_cell_str(v) == "" for v in values):
                    continue
                record = {
                    headers[idx]: (values[idx] if idx < len(values) else None)
                    for idx in range(len(headers))
                }
                records.append(record)
            return headers, records
        finally:
            wb.close()

    allowed = ", ".join(sorted(TABULAR_EXTENSIONS))
    raise ValueError(
        f"Unsupported file extension '{suffix or '<none>'}' for pagination. Allowed: {allowed}."
    )


def _normalize_bill_rows(file_path: Path) -> list[BillTableRow]:
    """Strict allowlist projection of tabular meter rows (zero raw id/note/comment reads)."""
    headers, records = _read_tabular_records(file_path)
    if not headers or not records:
        return []

    start_col = _find_column(headers, "period_start")
    end_col = _find_column(headers, "period_end")
    val_col = _find_column(headers, "consumption_value")
    peak_col = _find_column(headers, "peak_kw")
    temp_col = _find_column(headers, "avg_temperature_c")
    status_col = _find_column(headers, "status")
    read_type_col = _find_column(headers, "read_type")
    checksum_col = _find_column(headers, "checksum_status")
    forensic_col = _find_column(headers, "forensic_flags")
    fuel_col = _find_column(headers, "fuel_type")
    unit_col = _find_column(headers, "unit")
    temp_is_f = _is_fahrenheit_column(temp_col)

    rows: list[BillTableRow] = []
    for idx, record in enumerate(records, start=1):
        # Always synthesize deterministic opaque row_id — never read raw id/account columns.
        row_id = f"row-{idx:06d}"

        period_start = (
            _sanitize_period_cell(record.get(start_col), fallback=row_id)
            if start_col
            else row_id
        )
        period_end = (
            _sanitize_period_cell(record.get(end_col), fallback=period_start)
            if end_col
            else period_start
        )

        consumption = _parse_optional_float(record.get(val_col)) if val_col else None
        raw_peak = _parse_optional_float(record.get(peak_col)) if peak_col else None
        peak_kw = raw_peak if raw_peak is not None and raw_peak >= 0.0 else None

        raw_temp = _parse_optional_float(record.get(temp_col)) if temp_col else None
        if raw_temp is not None and temp_is_f:
            raw_temp = (raw_temp - 32.0) * 5.0 / 9.0
        avg_temp_c = (
            round(raw_temp, 4) if raw_temp is not None and -90.0 <= raw_temp <= 70.0 else None
        )

        unit = _infer_unit(record.get(unit_col) if unit_col else None, val_col)
        fuel = _infer_fuel_type(record.get(fuel_col) if fuel_col else None, unit, val_col)
        raw_read_type = _format_cell_str(record.get(read_type_col)) if read_type_col else ""
        raw_status = (
            record.get(status_col)
            if status_col is not None
            else (raw_read_type or None)
        )
        status = _infer_status(raw_status, consumption)
        note = project_structured_source_note(
            read_type=raw_read_type or None,
            checksum_status=(
                _format_cell_str(record.get(checksum_col)) if checksum_col else None
            ),
            forensic_flags=(
                _format_cell_str(record.get(forensic_col)) if forensic_col else None
            ),
        )

        rows.append(
            BillTableRow(
                row_id=row_id,
                period_start=period_start,
                period_end=period_end,
                fuel_type=fuel,
                consumption_value=consumption,
                unit=unit,
                peak_kw=peak_kw,
                avg_temperature_c=avg_temp_c,
                status=status,
                source_note=note,
            )
        )
    return rows


def _row_matches_query(row: BillTableRow, query_lower: str) -> bool:
    haystack_parts: list[str] = [
        row.row_id,
        row.period_start,
        row.period_end,
        str(row.fuel_type),
        str(row.unit),
        row.status,
        row.source_note,
    ]
    if row.consumption_value is not None:
        haystack_parts.append(str(row.consumption_value))
    if row.peak_kw is not None:
        haystack_parts.append(str(row.peak_kw))
    if row.avg_temperature_c is not None:
        haystack_parts.append(str(row.avg_temperature_c))
    return query_lower in " ".join(haystack_parts).lower()


def _sort_rows(
    rows: list[BillTableRow],
    *,
    sort_by: str,
    sort_dir: str,
) -> list[BillTableRow]:
    reverse = sort_dir == "desc"
    non_null: list[tuple[Any, BillTableRow]] = []
    nulls: list[BillTableRow] = []
    for row in rows:
        key_val = getattr(row, sort_by)
        if key_val is None:
            nulls.append(row)
        else:
            non_null.append((key_val, row))

    if reverse:
        non_null.sort(key=lambda item: item[1].row_id)
        non_null.sort(key=lambda item: item[0], reverse=True)
    else:
        non_null.sort(key=lambda item: (item[0], item[1].row_id))
    nulls.sort(key=lambda r: r.row_id)
    return [item[1] for item in non_null] + nulls


def _build_budgeted_output(
    rows: list[BillTableRow],
    *,
    total_rows: int,
    offset: int,
    limit: int,
    max_bytes: int = MAX_PAGINATED_PAYLOAD_BYTES,
) -> PaginateMeterRowsOutput:
    """Enforce serialized UTF-8 JSON response strictly ``< max_bytes`` (1 MiB default)."""

    def _make(count: int) -> PaginateMeterRowsOutput:
        page = tuple(rows[:count])
        has_more = (offset + len(page)) < total_rows
        return PaginateMeterRowsOutput(
            status=ToolStatus.OK,
            rows=page,
            total_rows=total_rows,
            offset=offset,
            limit=limit,
            has_more=has_more,
        )

    def _byte_len(payload: PaginateMeterRowsOutput) -> int:
        return len(payload.model_dump_json().encode("utf-8"))

    if not rows:
        return _make(0)

    full = _make(len(rows))
    if _byte_len(full) < max_bytes:
        return full

    # Binary search the largest prefix fitting strictly below max_bytes.
    lo = 1
    hi = len(rows) - 1
    best: PaginateMeterRowsOutput | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = _make(mid)
        if _byte_len(candidate) < max_bytes:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1

    if best is None:
        return PaginateMeterRowsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            rows=(),
            total_rows=total_rows,
            offset=offset,
            limit=limit,
            has_more=False,
            error_message=(
                f"A single row at offset {offset} exceeds the strict {max_bytes}-byte "
                "MCP App payload budget."
            ),
        )
    return best


def _resolve_paginated_meter_path(
    raw_file_path: str,
    *,
    workspace_dir: Path,
    extra_allowed_roots: tuple[Path, ...],
) -> Path:
    """Resolve ``raw_file_path`` strictly inside ``workspace_dir`` (opaque manifest fallback).

    First validates containment via ``resolve_workspace_path(..., allow_missing=True)`` so
    any traversal, symlink escape, or out-of-root path fails closed immediately. If an opaque
    relative path (e.g. ``raw/elec_src_<sha8>.csv``) does not exist verbatim, looks up the
    corresponding ``cleaned/`` artifact from ``logs/ingestion_manifest.json`` strictly inside
    ``workspace_dir``.
    """
    validated = resolve_workspace_path(
        raw_file_path,
        workspace_dir=workspace_dir,
        allow_missing=True,
        extra_allowed_roots=extra_allowed_roots,
    )
    if validated.exists():
        return validated

    if not Path(raw_file_path).is_absolute():
        parts = [p for p in re.split(r"[\\/]", raw_file_path.strip()) if p]
        if parts and all(p not in (".", "..") for p in parts) and len(parts) <= 2:
            if len(parts) == 1:
                for subdir in _SAFE_PAGINATION_SUBDIRS:
                    try:
                        cand = resolve_workspace_path(
                            f"{subdir}/{parts[0]}",
                            workspace_dir=workspace_dir,
                            allow_missing=False,
                            extra_allowed_roots=(),
                        )
                    except SecurityValidationError:
                        continue
                    if cand.is_file():
                        return cand

            # Opaque `raw/<handle>.<ext>` -> resolve matching `/cleaned/*.csv` via manifest.
            normalized_rel = "/".join(parts)
            try:
                manifest_path = resolve_workspace_path(
                    INGESTION_MANIFEST_REL_PATH,
                    workspace_dir=workspace_dir,
                    allow_missing=True,
                    extra_allowed_roots=(),
                )
            except SecurityValidationError:
                manifest_path = None
            if manifest_path is not None and manifest_path.is_file():
                try:
                    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, json.JSONDecodeError):
                    manifest_data = None
                if isinstance(manifest_data, Mapping):
                    entries = manifest_data.get("entries", ())
                    if isinstance(entries, list):
                        for entry in reversed(entries):
                            if not isinstance(entry, Mapping):
                                continue
                            src = entry.get("source")
                            cln = entry.get("cleaned")
                            if not isinstance(src, Mapping) or not isinstance(cln, Mapping):
                                continue
                            if src.get("rel_path") == normalized_rel and isinstance(
                                cln.get("rel_path"), str
                            ):
                                try:
                                    cand = resolve_workspace_path(
                                        cln["rel_path"],
                                        workspace_dir=workspace_dir,
                                        allow_missing=False,
                                        extra_allowed_roots=(),
                                    )
                                except SecurityValidationError:
                                    continue
                                if cand.is_file():
                                    return cand

    return resolve_workspace_path(
        raw_file_path,
        workspace_dir=workspace_dir,
        allow_missing=False,
        extra_allowed_roots=extra_allowed_roots,
    )


def paginate_meter_rows_impl(
    request: PaginateMeterRowsInput,
    *,
    workspace_dir: Path | None,
    extra_allowed_roots: tuple[Path, ...] = (),
    max_bytes: int = MAX_PAGINATED_PAYLOAD_BYTES,
) -> PaginateMeterRowsOutput:
    """Execute workspace-confined, read-only, strict-allowlist, <100 KB pagination."""
    if workspace_dir is None:
        return PaginateMeterRowsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            rows=(),
            total_rows=0,
            offset=request.offset,
            limit=request.limit,
            has_more=False,
            error_message=(
                "workspace_dir must be configured for app-only tool 'paginate_meter_rows'."
            ),
        )

    try:
        resolved = _resolve_paginated_meter_path(
            request.file_path,
            workspace_dir=workspace_dir,
            extra_allowed_roots=extra_allowed_roots,
        )
    except SecurityValidationError as exc:
        return PaginateMeterRowsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            rows=(),
            total_rows=0,
            offset=request.offset,
            limit=request.limit,
            has_more=False,
            error_message=sanitize_error_for_egress(
                str(exc),
                workspace_dir=workspace_dir,
                raw_paths=(request.file_path,),
            ),
        )

    if resolved.is_dir():
        return PaginateMeterRowsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            rows=(),
            total_rows=0,
            offset=request.offset,
            limit=request.limit,
            has_more=False,
            error_message="Expected a CSV/Excel file, got a directory.",
        )

    try:
        all_rows = _normalize_bill_rows(resolved)
    except (OSError, ValueError, ValidationError, csv.Error) as exc:
        return PaginateMeterRowsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            rows=(),
            total_rows=0,
            offset=request.offset,
            limit=request.limit,
            has_more=False,
            error_message=sanitize_error_for_egress(
                f"Failed to read tabular meter rows: {exc}",
                workspace_dir=workspace_dir,
                raw_paths=(request.file_path,),
            ),
        )

    filtered = all_rows
    if request.status_filter is not None:
        filtered = [r for r in filtered if r.status == request.status_filter]
    if request.fuel_type is not None:
        filtered = [r for r in filtered if r.fuel_type == request.fuel_type]
    if request.search_query is not None and request.search_query.strip():
        needle = request.search_query.strip().lower()
        filtered = [r for r in filtered if _row_matches_query(r, needle)]

    sorted_rows = _sort_rows(filtered, sort_by=request.sort_by, sort_dir=request.sort_dir)
    total_rows = len(sorted_rows)
    if request.offset >= total_rows:
        return PaginateMeterRowsOutput(
            status=ToolStatus.OK,
            rows=(),
            total_rows=total_rows,
            offset=request.offset,
            limit=request.limit,
            has_more=False,
        )

    window = sorted_rows[request.offset : request.offset + request.limit]
    return _build_budgeted_output(
        window,
        total_rows=total_rows,
        offset=request.offset,
        limit=request.limit,
        max_bytes=max_bytes,
    )


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text via a same-directory temp file + ``os.replace``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _escape_md_inline(value: str) -> str:
    return " ".join(value.replace("|", "\\|").splitlines()).strip()


def render_pre_audit_checklist_markdown(
    log: PreAuditFlagsLog,
    *,
    static_factor_checklist: StaticFactorChecklist | None = None,
) -> str:
    """Deterministically render ``logs/pre_audit_checklist.md`` from a ``PreAuditFlagsLog``."""
    lines: list[str] = [
        "# Pre-Audit Review Checklist",
        "",
        "> Read-only, non-destructive pre-audit flags persisted eagerly from the review board.",
        "> Flags never modify `/raw/` inputs or deterministic OpenDSM M&V math.",
        "",
        f"- **Site ID:** `{_escape_md_inline(log.site_id or 'unspecified')}`",
        f"- **Total Flags:** {len(log.flags)}",
        f"- **Updated At:** `{log.updated_at.isoformat()}`",
        f"- **Source JSON:** `{FLAGS_JSON_REL}`",
        "",
        "## Flags",
        "",
    ]
    if not log.flags:
        lines.append("_No pre-audit flags recorded yet._")
    else:
        ordered = sorted(log.flags, key=lambda f: (f.created_at, f.flag_id))
        for flag in ordered:
            if flag.start_date is not None and flag.end_date is not None:
                date_span = f"{flag.start_date.isoformat()} to {flag.end_date.isoformat()}"
            elif flag.start_date is not None:
                date_span = flag.start_date.isoformat()
            elif flag.end_date is not None:
                date_span = flag.end_date.isoformat()
            else:
                date_span = "n/a"
            safe_id = _escape_md_inline(flag.flag_id)
            safe_label = _escape_md_inline(flag.target_label)
            safe_target_id = _escape_md_inline(flag.target_id)
            safe_note = _escape_md_inline(flag.note)
            lines.append(
                f"- [ ] **`{safe_id}`** (`{flag.category}`) — {safe_label} "
                f"(`{flag.target_type}: {safe_target_id}`, `{date_span}`) — "
                f"{safe_note} *({flag.created_at.isoformat()})*"
            )

    if static_factor_checklist is not None:
        risk_label = "YES" if static_factor_checklist.disqualifier_risk_detected else "NO"
        lines.extend(
            [
                "",
                "## Pre-Retrofit Static Factor & Disqualifier Checklist",
                "",
                f"- **Checklist ID:** `{_escape_md_inline(static_factor_checklist.checklist_id)}`",
                f"- **Site ID:** `{_escape_md_inline(static_factor_checklist.site_id)}`",
                f"- **Program Profile:** `{static_factor_checklist.program_profile}`",
                f"- **Recorded At:** `{static_factor_checklist.recorded_at.isoformat()}`",
                f"- **Disqualifier Risk Detected:** `{risk_label}`",
            ]
        )
        if static_factor_checklist.summary_note is not None:
            lines.append(
                f"- **Summary Note:** {_escape_md_inline(static_factor_checklist.summary_note)}"
            )
        dimensions = (
            ("Upcoming 24-Month Renovations", static_factor_checklist.upcoming_24mo_renovations),
            ("Occupancy or Shift Changes", static_factor_checklist.occupancy_or_shift_changes),
            ("Planned Solar PV or EV Chargers", static_factor_checklist.planned_solar_pv_or_ev),
            ("Fuel-Switching Boundaries", static_factor_checklist.fuel_switching_boundaries),
            (
                "Point-of-Sale Rebate / Clawback Conflicts",
                static_factor_checklist.pos_rebate_clawback_conflicts,
            ),
        )
        lines.extend(
            [
                "",
                "| Disqualifier Dimension | Status | Notes |",
                "| :--- | :---: | :--- |",
            ]
        )
        for label, resp in dimensions:
            note_cell = _escape_md_inline(resp.notes) or "—"
            lines.append(f"| {label} | `{resp.status}` | {note_cell} |")

    lines.append("")
    return "\n".join(lines)


def _resolve_logs_paths(workspace_dir: Path) -> tuple[Path, Path, Path]:
    logs_dir = resolve_workspace_path(
        LOGS_DIR_REL,
        workspace_dir=workspace_dir,
        allow_missing=True,
        extra_allowed_roots=(),
    )
    flags_path = resolve_workspace_path(
        FLAGS_JSON_REL,
        workspace_dir=workspace_dir,
        allow_missing=True,
        extra_allowed_roots=(),
    )
    checklist_path = resolve_workspace_path(
        CHECKLIST_MD_REL,
        workspace_dir=workspace_dir,
        allow_missing=True,
        extra_allowed_roots=(),
    )
    return logs_dir, flags_path, checklist_path


def _load_existing_flags_state(
    flags_path: Path,
) -> tuple[PreAuditFlagsLog | None, StaticFactorChecklist | None]:
    """Load ``logs/pre_audit_flags.json`` preserving optional ``static_factor_checklist``."""
    if not flags_path.exists():
        return None, None
    raw_text = flags_path.read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError(f"'{FLAGS_JSON_REL}' root must be a JSON object.")
    raw_checklist = parsed.pop("static_factor_checklist", None)
    checklist = (
        StaticFactorChecklist.model_validate(raw_checklist)
        if raw_checklist is not None
        else None
    )
    flags_log = PreAuditFlagsLog.model_validate(parsed)
    return flags_log, checklist


def _serialize_flags_state(
    log: PreAuditFlagsLog,
    *,
    static_factor_checklist: StaticFactorChecklist | None = None,
) -> str:
    """Serialize ``PreAuditFlagsLog`` plus optional ``static_factor_checklist`` to JSON."""
    if static_factor_checklist is None:
        return log.model_dump_json(indent=2) + "\n"
    payload = log.model_dump(mode="json")
    payload["static_factor_checklist"] = static_factor_checklist.model_dump(mode="json")
    return json.dumps(payload, indent=2) + "\n"


def save_pre_audit_flag_impl(
    flag: PreAuditFlag,
    *,
    site_id: str | None = None,
    workspace_dir: Path | None,
) -> SavePreAuditFlagOutput:
    """Atomically upsert a validated ``PreAuditFlag`` into ``logs/`` inside ``workspace_dir``."""
    if workspace_dir is None:
        return SavePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flag=None,
            total_flags=0,
            error_message=(
                "workspace_dir must be configured for app-only tool 'save_pre_audit_flag'."
            ),
        )

    try:
        logs_dir, flags_path, checklist_path = _resolve_logs_paths(workspace_dir)
    except SecurityValidationError as exc:
        return SavePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flag=None,
            total_flags=0,
            error_message=str(exc),
        )

    try:
        existing_log, existing_checklist = _load_existing_flags_state(flags_path)
    except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        return SavePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flag=None,
            total_flags=0,
            error_message=f"Existing '{FLAGS_JSON_REL}' is invalid or unreadable: {exc}",
        )

    persisted_flag = (
        flag.model_copy(update={"site_id": site_id})
        if (site_id is not None and flag.site_id is None)
        else flag
    )

    by_id: dict[str, PreAuditFlag] = (
        {item.flag_id: item for item in existing_log.flags} if existing_log is not None else {}
    )
    by_id[persisted_flag.flag_id] = persisted_flag
    ordered_flags = tuple(
        sorted(by_id.values(), key=lambda item: (item.created_at, item.flag_id))
    )

    resolved_site_id = (
        site_id
        or persisted_flag.site_id
        or (existing_log.site_id if existing_log is not None else None)
    )
    now_utc = datetime.now(UTC)
    flag_created_utc = persisted_flag.created_at.astimezone(UTC)
    updated_at = max(now_utc, flag_created_utc)

    new_log = PreAuditFlagsLog(
        site_id=resolved_site_id,
        updated_at=updated_at,
        flags=ordered_flags,
    )

    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            flags_path,
            _serialize_flags_state(new_log, static_factor_checklist=existing_checklist),
        )
        checklist_md = render_pre_audit_checklist_markdown(
            new_log,
            static_factor_checklist=existing_checklist,
        )
        _atomic_write_text(checklist_path, checklist_md)
    except OSError as exc:
        return SavePreAuditFlagOutput(
            status=ToolStatus.ERROR,
            flag=None,
            total_flags=0,
            error_message=f"Failed to persist pre-audit flag: {exc}",
        )

    return SavePreAuditFlagOutput(
        status=ToolStatus.OK,
        flag=persisted_flag,
        total_flags=len(ordered_flags),
        flags_json_path=FLAGS_JSON_REL,
        checklist_md_path=CHECKLIST_MD_REL,
    )


def record_static_factor_checklist_impl(
    checklist: StaticFactorChecklist,
    *,
    workspace_dir: Path | None,
) -> RecordStaticFactorChecklistOutput:
    """Atomically persist a ``StaticFactorChecklist`` alongside existing flags in ``logs/``."""
    if workspace_dir is None:
        return RecordStaticFactorChecklistOutput(
            status=ToolStatus.VALIDATION_ERROR,
            checklist=None,
            error_message=(
                "workspace_dir must be configured for tool 'record_static_factor_checklist'."
            ),
        )

    try:
        logs_dir, flags_path, checklist_path = _resolve_logs_paths(workspace_dir)
    except SecurityValidationError as exc:
        return RecordStaticFactorChecklistOutput(
            status=ToolStatus.VALIDATION_ERROR,
            checklist=None,
            error_message=str(exc),
        )

    try:
        existing_log, _existing_checklist = _load_existing_flags_state(flags_path)
    except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        return RecordStaticFactorChecklistOutput(
            status=ToolStatus.VALIDATION_ERROR,
            checklist=None,
            error_message=f"Existing '{FLAGS_JSON_REL}' is invalid or unreadable: {exc}",
        )

    existing_flags = existing_log.flags if existing_log is not None else ()
    resolved_site_id = (
        existing_log.site_id
        if (existing_log is not None and existing_log.site_id is not None)
        else checklist.site_id
    )
    now_utc = datetime.now(UTC)
    recorded_utc = checklist.recorded_at.astimezone(UTC)
    candidates = [now_utc, recorded_utc]
    if existing_log is not None:
        candidates.append(existing_log.updated_at.astimezone(UTC))
    updated_at = max(candidates)

    new_log = PreAuditFlagsLog(
        site_id=resolved_site_id,
        updated_at=updated_at,
        flags=existing_flags,
    )

    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            flags_path,
            _serialize_flags_state(new_log, static_factor_checklist=checklist),
        )
        checklist_md = render_pre_audit_checklist_markdown(
            new_log,
            static_factor_checklist=checklist,
        )
        _atomic_write_text(checklist_path, checklist_md)
    except OSError as exc:
        return RecordStaticFactorChecklistOutput(
            status=ToolStatus.ERROR,
            checklist=None,
            error_message=f"Failed to persist static factor checklist: {exc}",
        )

    return RecordStaticFactorChecklistOutput(
        status=ToolStatus.OK,
        checklist=checklist,
        flags_json_path=FLAGS_JSON_REL,
        checklist_md_path=CHECKLIST_MD_REL,
    )


def delete_pre_audit_flag_impl(
    flag_id: str,
    *,
    site_id: str | None = None,
    workspace_dir: Path | None,
) -> DeletePreAuditFlagOutput:
    """Atomically delete a persisted ``PreAuditFlag`` and regenerate the checklist."""
    if workspace_dir is None:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=(
                "workspace_dir must be configured for app-only tool 'delete_pre_audit_flag'."
            ),
        )
    if not isinstance(flag_id, str) or not flag_id.strip():
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message="flag_id must be a non-empty string.",
        )

    try:
        logs_dir, flags_path, checklist_path = _resolve_logs_paths(workspace_dir)
    except SecurityValidationError as exc:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=str(exc),
        )

    try:
        existing_log, existing_checklist = _load_existing_flags_state(flags_path)
    except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=f"Existing '{FLAGS_JSON_REL}' is invalid or unreadable: {exc}",
        )

    if existing_log is None:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=f"Requested pre-audit flag was not found in '{FLAGS_JSON_REL}'.",
        )

    target: PreAuditFlag | None = None
    remaining: list[PreAuditFlag] = []
    for item in existing_log.flags:
        if (
            target is None
            and item.flag_id == flag_id
            and (site_id is None or item.site_id is None or item.site_id == site_id)
        ):
            target = item
        else:
            remaining.append(item)

    if target is None:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=f"Requested pre-audit flag was not found in '{FLAGS_JSON_REL}'.",
        )

    ordered_flags = tuple(
        sorted(remaining, key=lambda item: (item.created_at, item.flag_id))
    )
    updated_at = max(
        datetime.now(UTC),
        existing_log.updated_at.astimezone(UTC),
        target.created_at.astimezone(UTC),
    )
    new_log = PreAuditFlagsLog(
        site_id=existing_log.site_id,
        updated_at=updated_at,
        flags=ordered_flags,
    )

    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            flags_path,
            _serialize_flags_state(new_log, static_factor_checklist=existing_checklist),
        )
        checklist_md = render_pre_audit_checklist_markdown(
            new_log,
            static_factor_checklist=existing_checklist,
        )
        _atomic_write_text(checklist_path, checklist_md)
    except OSError as exc:
        return DeletePreAuditFlagOutput(
            status=ToolStatus.ERROR,
            error_message=f"Failed to delete pre-audit flag: {exc}",
        )

    return DeletePreAuditFlagOutput(
        status=ToolStatus.OK,
        deleted_flag=target,
        total_flags=len(ordered_flags),
        flags_json_path=FLAGS_JSON_REL,
        checklist_md_path=CHECKLIST_MD_REL,
    )


def list_pre_audit_flags_impl(
    *,
    site_id: str | None = None,
    workspace_dir: Path | None,
) -> ListPreAuditFlagsOutput:
    """Read persisted ``PreAuditFlag`` records from ``logs/pre_audit_flags.json``."""
    if workspace_dir is None:
        return ListPreAuditFlagsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flags=(),
            error_message=(
                "workspace_dir must be configured for app-only tool 'list_pre_audit_flags'."
            ),
        )

    try:
        _logs_dir, flags_path, checklist_path = _resolve_logs_paths(workspace_dir)
    except SecurityValidationError as exc:
        return ListPreAuditFlagsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flags=(),
            error_message=str(exc),
        )

    if not flags_path.exists():
        return ListPreAuditFlagsOutput(
            status=ToolStatus.OK,
            flags=(),
            flags_json_path=FLAGS_JSON_REL,
            checklist_md_path=CHECKLIST_MD_REL,
        )

    try:
        existing_log, _existing_checklist = _load_existing_flags_state(flags_path)
    except (OSError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        return ListPreAuditFlagsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            flags=(),
            error_message=f"Invalid or corrupt '{FLAGS_JSON_REL}': {exc}",
        )

    assert existing_log is not None
    flags = (
        tuple(item for item in existing_log.flags if item.site_id == site_id)
        if site_id is not None
        else existing_log.flags
    )
    return ListPreAuditFlagsOutput(
        status=ToolStatus.OK,
        flags=flags,
        flags_json_path=FLAGS_JSON_REL,
        checklist_md_path=CHECKLIST_MD_REL,
    )


def _sha256_file_hex(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_workspace_rel(target: Path, workspace_dir: Path | None) -> str:
    if workspace_dir is None or not target.is_absolute():
        return target.as_posix() if not target.is_absolute() else str(target)
    try:
        return (
            target.resolve(strict=False)
            .relative_to(workspace_dir.resolve(strict=False))
            .as_posix()
        )
    except ValueError:
        return target.name


def _resolve_persisted_baseline_model(
    *,
    baseline_model_id: str | None,
    workspace_dir: Path,
    artifact_dir: Path | None,
) -> BaselineModelArtifact | None:
    """Safely load a persisted ``BaselineModelArtifact`` from ``artifact_dir`` or workspace logs."""
    if not baseline_model_id:
        return None
    try:
        safe_id = validate_safe_identifier(baseline_model_id, field_name="baseline_model_id")
    except SecurityValidationError:
        return None

    candidates: list[Path] = []
    if artifact_dir is not None:
        base_art = artifact_dir.resolve(strict=False)
        art_target = (base_art / f"{safe_id}.json").resolve(strict=False)
        if art_target.is_relative_to(base_art):
            candidates.append(art_target)
    try:
        ws_target = resolve_workspace_path(
            f"{LOGS_DIR_REL}/baseline_models/{safe_id}.json",
            workspace_dir=workspace_dir,
            allow_missing=True,
            extra_allowed_roots=(),
        )
        candidates.append(ws_target)
    except SecurityValidationError:
        pass

    for candidate in candidates:
        if candidate.is_file():
            try:
                return BaselineModelArtifact.model_validate_json(
                    candidate.read_text(encoding="utf-8")
                )
            except (OSError, ValidationError, ValueError):
                continue
    return None


def export_review_artifact_impl(
    request: ExportReviewArtifactInput,
    *,
    workspace_dir: Path | None,
    extra_allowed_roots: tuple[Path, ...] = (),
    artifact_dir: Path | None = None,
) -> ExportReviewArtifactOutput:
    """Write a verified PDF/XLSX/CSV/ZIP artifact strictly to ``workspace_dir/exports/``.

    Fails closed on exploratory / insufficient / ungrounded payloads and rejects
    any path traversal escaping ``workspace_dir/exports/``.
    """
    if workspace_dir is None:
        return ExportReviewArtifactOutput(
            status=ToolStatus.VALIDATION_ERROR,
            artifact_format=request.artifact_format,
            error_message=(
                "workspace_dir must be configured for app-only tool 'export_review_artifact'."
            ),
        )

    try:
        safe_id = validate_safe_identifier(request.artifact_id, field_name="artifact_id")
        safe_site = validate_safe_identifier(request.site_id, field_name="site_id")
        exports_dir = resolve_workspace_path(
            EXPORTS_DIR_REL,
            workspace_dir=workspace_dir,
            allow_missing=True,
            extra_allowed_roots=(),
        )
        ext_map = {"PDF": "pdf", "XLSX": "xlsx", "CSV": "csv", "ZIP": "zip"}
        ext = ext_map[request.artifact_format]
        rel_target = f"{EXPORTS_DIR_REL}/{safe_site}_{safe_id}.{ext}"
        target_path = resolve_workspace_path(
            rel_target,
            workspace_dir=workspace_dir,
            allow_missing=True,
            extra_allowed_roots=(),
        )
        if not target_path.is_relative_to(exports_dir):
            raise SecurityValidationError(
                f"Export path '{rel_target}' escapes allowed '{EXPORTS_DIR_REL}/' directory."
            )
        resolved_raw_paths = tuple(
            resolve_workspace_path(
                raw_p,
                workspace_dir=workspace_dir,
                allow_missing=False,
                extra_allowed_roots=extra_allowed_roots,
            )
            for raw_p in request.raw_input_paths
        )
    except SecurityValidationError as exc:
        return ExportReviewArtifactOutput(
            status=ToolStatus.VALIDATION_ERROR,
            artifact_format=request.artifact_format,
            error_message=sanitize_error_for_egress(
                str(exc),
                workspace_dir=workspace_dir,
                raw_paths=request.raw_input_paths,
            ),
        )

    # Fail closed on non-audit / insufficient baseline / failed grounding.
    profile = request.meter_profile or (
        request.audit_comparison.baseline_profile if request.audit_comparison is not None else None
    )
    if profile is not None and not profile.sufficiency.passed:
        return ExportReviewArtifactOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            artifact_format=request.artifact_format,
            error_message=(
                "Export blocked (NOT AUDIT-READY): baseline meter sufficiency failed."
            ),
        )
    if request.report_payload is not None:
        if not request.report_payload.meter_profile.sufficiency.passed:
            return ExportReviewArtifactOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                artifact_format=request.artifact_format,
                error_message=(
                    "Export blocked (NOT AUDIT-READY): report_payload sufficiency failed."
                ),
            )
        if not request.report_payload.grounding_passed:
            return ExportReviewArtifactOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                artifact_format=request.artifact_format,
                error_message="Export blocked: report_payload grounding_passed is False.",
            )

    exports_dir.mkdir(parents=True, exist_ok=True)
    fmt = request.artifact_format

    try:
        reporting = importlib.import_module("modules.reporting")
    except ImportError as exc:
        return ExportReviewArtifactOutput(
            status=ToolStatus.ERROR,
            artifact_format=fmt,
            error_message=f"modules.reporting unavailable: {exc}",
        )

    if fmt == "ZIP":
        insufficient_exc = reporting.AuditBundleInsufficientDataError
        export_bundle_fn = reporting.export_audit_evidence_bundle
        raw_inputs: dict[str, Path] = {}
        for idx, p in enumerate(resolved_raw_paths):
            ext = p.suffix.lower() if p.suffix else ".dat"
            key = f"raw_src_{_sha256_file_hex(p)[:8]}{ext}"
            if key in raw_inputs:
                key = f"raw_src_{_sha256_file_hex(p)[:8]}_{idx}{ext}"
            raw_inputs[key] = p
        weather_payloads: dict[str, bytes] = {}
        if request.weather_series is not None:
            weather_payloads["weather_series.json"] = (
                request.weather_series.model_dump_json().encode("utf-8")
            )
        if request.post_weather_series is not None:
            weather_payloads["post_weather_series.json"] = (
                request.post_weather_series.model_dump_json().encode("utf-8")
            )
        resolved_gof = (
            request.goodness_of_fit
            or (
                request.audit_comparison.goodness_of_fit
                if request.audit_comparison is not None
                else (
                    request.report_payload.goodness_of_fit
                    if request.report_payload is not None
                    else None
                )
            )
        )
        resolved_savings = (
            request.savings
            or (
                request.audit_comparison.savings
                if request.audit_comparison is not None
                else (
                    request.report_payload.savings
                    if request.report_payload is not None
                    else None
                )
            )
        )
        resolved_baseline = request.baseline_model
        if resolved_baseline is None:
            model_id = (
                resolved_gof.baseline_model_id
                if resolved_gof is not None
                else (resolved_savings.baseline_model_id if resolved_savings is not None else None)
            )
            resolved_baseline = _resolve_persisted_baseline_model(
                baseline_model_id=model_id,
                workspace_dir=workspace_dir,
                artifact_dir=artifact_dir,
            )
        try:
            bundle_res = export_bundle_fn(
                output_dir=exports_dir,
                bundle_id=f"{safe_site}_{safe_id}",
                site_id=safe_site,
                baseline_artifact=resolved_baseline,
                goodness_of_fit=resolved_gof,
                savings=resolved_savings,
                meter_profile=profile,
                post_meter_profile=(
                    request.post_meter_profile
                    or (
                        request.audit_comparison.reporting_profile
                        if request.audit_comparison is not None
                        else None
                    )
                ),
                raw_inputs=raw_inputs,
                weather_payloads=weather_payloads,
                audit_comparison=request.audit_comparison,
                report_payload=request.report_payload,
                bundle_format="zip",
                include_pdf=request.report_payload is not None,
                locale=request.locale,
            )
        except insufficient_exc as exc:
            return ExportReviewArtifactOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                artifact_format=fmt,
                error_message=sanitize_error_for_egress(
                    str(exc),
                    workspace_dir=workspace_dir,
                    raw_paths=request.raw_input_paths,
                ),
            )
        except (OSError, TypeError, ValueError) as exc:
            return ExportReviewArtifactOutput(
                status=ToolStatus.VALIDATION_ERROR,
                artifact_format=fmt,
                error_message=sanitize_error_for_egress(
                    str(exc),
                    workspace_dir=workspace_dir,
                    raw_paths=request.raw_input_paths,
                ),
            )

        written = Path(bundle_res.bundle_path)
        return ExportReviewArtifactOutput(
            status=ToolStatus.OK,
            output_path=_resolve_workspace_rel(written, workspace_dir),
            artifact_format=fmt,
            sha256=bundle_res.bundle_sha256 or _sha256_file_hex(written),
            size_bytes=written.stat().st_size,
        )

    # PDF / XLSX / CSV require a verified ExecutiveReportPayload (or audit-ready inputs).
    report_payload = request.report_payload
    if report_payload is None:
        gof = request.goodness_of_fit or (
            request.audit_comparison.goodness_of_fit
            if request.audit_comparison is not None
            else None
        )
        savings = request.savings or (
            request.audit_comparison.savings if request.audit_comparison is not None else None
        )
        if profile is None or gof is None or savings is None:
            return ExportReviewArtifactOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                artifact_format=fmt,
                error_message=(
                    f"Export blocked (NOT AUDIT-READY): {fmt} export requires a verified "
                    "ExecutiveReportPayload or audit-ready meter_profile, goodness_of_fit, "
                    "and savings."
                ),
            )
        build_report_fn = reporting.build_executive_report
        try:
            with tempfile.TemporaryDirectory(prefix="ma_export_") as tmp_dir:
                report_payload = build_report_fn(
                    report_id=f"{safe_site}_{safe_id}",
                    site_id=safe_site,
                    meter_profile=profile,
                    goodness_of_fit=gof,
                    savings=savings,
                    output_dir=Path(tmp_dir),
                    nre_result=(
                        request.audit_comparison.nre_result
                        if request.audit_comparison is not None
                        else None
                    ),
                    audit_comparison=request.audit_comparison,
                    locale=request.locale,
                )
        except (OSError, TypeError, ValueError) as exc:
            return ExportReviewArtifactOutput(
                status=ToolStatus.VALIDATION_ERROR,
                artifact_format=fmt,
                error_message=str(exc),
            )

    try:
        if fmt == "PDF":
            pdf_fn = reporting.export_executive_pdf
            written = Path(
                pdf_fn(
                    report_payload,
                    target_path,
                    nre_result=(
                        request.audit_comparison.nre_result
                        if request.audit_comparison is not None
                        else None
                    ),
                    audit_comparison=request.audit_comparison,
                    locale=request.locale,
                )
            )
        else:
            retscreen_fn = reporting.export_retscreen_handoff
            written = Path(retscreen_fn(report_payload, target_path, fmt=fmt.lower()))
    except (OSError, TypeError, ValueError) as exc:
        return ExportReviewArtifactOutput(
            status=ToolStatus.VALIDATION_ERROR,
            artifact_format=fmt,
            error_message=str(exc),
        )

    if not written.exists() or written.stat().st_size == 0:
        return ExportReviewArtifactOutput(
            status=ToolStatus.ERROR,
            artifact_format=fmt,
            error_message=f"Failed to write non-empty export artifact '{fmt}'.",
        )

    return ExportReviewArtifactOutput(
        status=ToolStatus.OK,
        output_path=_resolve_workspace_rel(written, workspace_dir),
        artifact_format=fmt,
        sha256=_sha256_file_hex(written),
        size_bytes=written.stat().st_size,
    )
