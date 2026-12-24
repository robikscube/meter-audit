"""Stateless end-to-end meter profiling and cleaning entry points."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from contracts import (
    EnergyUnit,
    MeterProfile,
    MeterSeries,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ToolStatus,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.io_loader import load_raw_table
from modules.ingestion.pdf_extractor import VlmPageExtractor
from modules.ingestion.quality import assess_quality_and_sufficiency
from modules.ingestion.schema_mapper import map_columns
from modules.ingestion.timestamps import (
    DuplicateConflictPolicy,
    normalize_timestamps_and_deduplicate,
)
from modules.ingestion.units import parse_and_normalize_values

_ESTIMATED_TOKENS = frozenset({"est", "estimated", "e", "true", "yes", "1", "estimate"})


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "meter"


def _parse_optional_float_hint(raw: str | None, hint_name: str) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError as exc:
        raise UnsupportedUnitError(
            f"column_hints['{hint_name}'] must be a numeric string, got {raw!r}."
        ) from exc
    if not math.isfinite(val) or val <= 0.0:
        raise UnsupportedUnitError(
            f"column_hints['{hint_name}'] must be a positive finite number, got {raw!r}."
        )
    return val


def _parse_optional_bool_hint(raw: str | None) -> bool | None:
    if raw is None:
        return None
    lowered = raw.strip().lower()
    if lowered in {"true", "1", "yes"}:
        return True
    if lowered in {"false", "0", "no"}:
        return False
    raise TimestampNormalizationError(
        f"column_hints['dayfirst'] must be 'true' or 'false', got {raw!r}."
    )


def _parse_target_unit_hint(
    explicit: EnergyUnit | None,
    hint: str | None,
) -> EnergyUnit | None:
    if explicit is not None:
        return explicit
    if hint is None:
        return None
    for member in EnergyUnit:
        if (
            member.value.lower() == hint.strip().lower()
            or member.name.lower() == hint.strip().lower()
        ):
            return member
    raise UnsupportedUnitError(
        f"Unsupported target_unit hint '{hint}'. Allowed: {[u.value for u in EnergyUnit]}"
    )


def _extract_estimated_flags(values: Sequence[Any]) -> list[bool]:
    flags: list[bool] = []
    for raw in values:
        if raw is None:
            flags.append(False)
            continue
        if isinstance(raw, bool):
            flags.append(raw)
            continue
        token = str(raw).strip().lower()
        flags.append(token in _ESTIMATED_TOKENS)
    return flags


def profile_meter_file(
    file_path: str | Path,
    column_hints: Mapping[str, str] | None = None,
    *,
    site_id: str | None = None,
    series_id: str | None = None,
    source_timezone: str | None = None,
    target_unit: EnergyUnit | None = None,
    min_required_days: int = 365,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    vlm_extractor: VlmPageExtractor | None = None,
) -> MeterProfile:
    """Profile, clean, and normalize a raw CSV/Excel/PDF meter file into a frozen MeterProfile."""
    hints = column_hints or {}
    path = Path(file_path)
    audit = AuditTrailBuilder()

    # 1. Load raw CSV/Excel/PDF table
    raw_table = load_raw_table(
        path,
        sheet_name=hints.get("sheet_name"),
        vlm_extractor=vlm_extractor,
        audit=audit,
    )

    # 2. Map headers to canonical roles
    mapping = map_columns(raw_table.detected_columns, hints, audit=audit)

    # 3. Parse & unit-normalize values (with mixed-unit row support)
    unit_col_vals = raw_table.df[mapping.unit_col].tolist() if mapping.unit_col else None
    resolved_target = _parse_target_unit_hint(target_unit, hints.get("target_unit"))
    hhv_override = _parse_optional_float_hint(hints.get("hhv_kwh_per_m3"), "hhv_kwh_per_m3")
    therm_override = _parse_optional_float_hint(hints.get("therm_factor"), "therm_factor")

    values_result = parse_and_normalize_values(
        raw_table.df[mapping.value_col].tolist(),
        unit_column_values=unit_col_vals,
        unit_hint=hints.get("unit"),
        header_unit_hint=mapping.header_unit_hint,
        target_unit=resolved_target,
        value_header=mapping.value_col,
        fuel_type_hint=hints.get("fuel_type"),
        hhv_kwh_per_m3=hhv_override,
        therm_factor=therm_override,
        audit=audit,
    )

    # 4. Parse timestamps, normalize timezone/DST to UTC, deduplicate, detect granularity
    resolved_tz = source_timezone or hints.get("timezone")
    dayfirst_hint = _parse_optional_bool_hint(hints.get("dayfirst"))
    raw_ends = (
        raw_table.df[mapping.end_timestamp_col].tolist()
        if mapping.end_timestamp_col is not None
        else None
    )
    est_flags = (
        _extract_estimated_flags(raw_table.df[mapping.quality_flag_col].tolist())
        if mapping.quality_flag_col is not None
        else None
    )

    ts_result = normalize_timestamps_and_deduplicate(
        raw_table.df[mapping.timestamp_col].tolist(),
        values_result.values,
        raw_end_timestamps=raw_ends,
        estimated_flags=est_flags,
        timestamp_field=mapping.timestamp_col,
        end_timestamp_field=mapping.end_timestamp_col or "end_timestamp",
        source_timezone=resolved_tz,
        dayfirst_hint=dayfirst_hint,
        date_format_hint=hints.get("date_format"),
        excel_epoch=raw_table.excel_epoch,
        duplicate_conflict_policy=duplicate_conflict_policy,
        audit=audit,
    )

    # 5. Flag gaps, negatives, statistical outliers, flatlines & evaluate sufficiency
    quality = assess_quality_and_sufficiency(
        ts_result.rows,
        ts_result.granularity,
        conflict_timestamps=ts_result.conflict_timestamps,
        used_default_hhv_assumption=values_result.used_default_hhv_assumption,
        min_required_days=min_required_days,
        audit=audit,
    )

    # 6. Build immutable, validated contracts
    stem = _slugify(path.stem)
    final_site_id = site_id or hints.get("site_id") or f"site-{stem}"
    final_series_id = series_id or hints.get("series_id") or f"series-{stem}"
    audit_trail = audit.build()

    normalized_series = MeterSeries(
        series_id=final_series_id,
        site_id=final_site_id,
        fuel_type=values_result.fuel_type,
        granularity=ts_result.granularity,
        unit=values_result.target_unit,
        source_timezone=ts_result.source_timezone,
        points=quality.points,
        audit_trail=audit_trail,
    )

    return MeterProfile(
        file_path=str(path),
        detected_columns=raw_table.detected_columns,
        mapped_timestamp_column=mapping.timestamp_col,
        mapped_value_column=mapping.value_col,
        detected_unit=values_result.detected_unit,
        granularity=ts_result.granularity,
        date_start=quality.date_start,
        date_end=quality.date_end,
        total_intervals=quality.total_intervals,
        missing_interval_count=quality.missing_interval_count,
        outlier_timestamps=quality.outlier_timestamps,
        sufficiency=quality.sufficiency,
        audit_trail=audit_trail,
        normalized_series=normalized_series,
    )


def clean_meter_file(
    file_path: str | Path,
    column_hints: Mapping[str, str] | None = None,
    *,
    site_id: str | None = None,
    series_id: str | None = None,
    source_timezone: str | None = None,
    target_unit: EnergyUnit | None = None,
    min_required_days: int = 365,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    vlm_extractor: VlmPageExtractor | None = None,
) -> MeterSeries:
    """Clean and normalize a raw CSV/Excel/PDF meter file directly into a frozen MeterSeries."""
    profile = profile_meter_file(
        file_path,
        column_hints=column_hints,
        site_id=site_id,
        series_id=series_id,
        source_timezone=source_timezone,
        target_unit=target_unit,
        min_required_days=min_required_days,
        duplicate_conflict_policy=duplicate_conflict_policy,
        vlm_extractor=vlm_extractor,
    )
    assert profile.normalized_series is not None
    return profile.normalized_series


def profile_meter_file_tool(
    request: ProfileMeterFileInput,
    *,
    vlm_extractor: VlmPageExtractor | None = None,
) -> ProfileMeterFileOutput:
    """Execute `profile_meter_file` conforming to the MCP tool contract envelope."""
    try:
        profile = profile_meter_file(
            request.file_path,
            column_hints=request.column_hints,
            vlm_extractor=vlm_extractor,
        )
    except (
        SchemaMappingError,
        TimestampNormalizationError,
        UnsupportedUnitError,
        ValidationError,
    ) as exc:
        return ProfileMeterFileOutput(
            status=ToolStatus.VALIDATION_ERROR,
            profile=None,
            error_message=str(exc),
        )
    except (FileLoadError, OSError) as exc:
        return ProfileMeterFileOutput(
            status=ToolStatus.ERROR,
            profile=None,
            error_message=str(exc),
        )

    status = ToolStatus.OK if profile.sufficiency.passed else ToolStatus.INSUFFICIENT_DATA
    return ProfileMeterFileOutput(
        status=status,
        profile=profile,
        error_message=None,
    )
