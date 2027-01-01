"""Stateless end-to-end meter profiling and cleaning entry points."""

from __future__ import annotations

import base64
import binascii
import math
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from contracts import (
    EnergyUnit,
    ForensicWarning,
    FuelType,
    IngestionReconciliationSummary,
    InvoiceChecksumStatus,
    MeterProfile,
    MeterScope,
    MeterSeries,
    PdfTriageSummary,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ToolStatus,
    WeatherSeries,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.forensics import (
    run_forensic_preflight,
    zero_dropout_spans_to_warnings,
)
from modules.ingestion.io_loader import RawTable, load_raw_table
from modules.ingestion.ocr_engine import OcrPageEngine
from modules.ingestion.pdf_extractor import VlmPageExtractor
from modules.ingestion.pii_scrubber import (
    PiiTokenizer,
    build_pii_redaction_summary,
    load_or_create_tokenizer,
    persist_pii_token_map,
)
from modules.ingestion.quality import assess_quality_and_sufficiency
from modules.ingestion.schema_mapper import map_columns
from modules.ingestion.timestamps import (
    DuplicateConflictPolicy,
    RowForensicMetadata,
    normalize_timestamps_and_deduplicate,
)
from modules.ingestion.units import parse_and_normalize_values, parse_bilingual_number

_ESTIMATED_TOKENS = frozenset(
    {"est", "estimated", "estime", "estimé", "estimée", "e", "true", "yes", "1", "estimate"}
)
_MAX_INLINE_BYTES = 50 * 1024 * 1024  # 50 MiB decoded cap
_MISSING_DEMAND_SENTINELS = frozenset(
    {"", "n/a", "na", "null", "none", "nan", "-", "--", "---", "#n/a", "missing"}
)


@dataclass(frozen=True)
class CoreProfileBundle:
    """Internal profiling output shared between `profile_meter_file` and `raw_pipeline`."""

    profile: MeterProfile
    reconciliation: IngestionReconciliationSummary
    row_flags: tuple[tuple[str, ...], ...]
    row_checksum_statuses: tuple[InvoiceChecksumStatus, ...]
    read_statuses: tuple[str | None, ...]
    invoice_subtotals: tuple[float | None, ...]
    pdf_triage: PdfTriageSummary | None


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


def _extract_optional_str_series(values: Sequence[Any]) -> list[str | None]:
    out: list[str | None] = []
    for raw in values:
        if raw is None:
            out.append(None)
            continue
        if isinstance(raw, float) and math.isnan(raw):
            out.append(None)
            continue
        text = str(raw).strip()
        out.append(text if text and text.lower() not in _MISSING_DEMAND_SENTINELS else None)
    return out


def _parse_optional_numeric_series(values: Sequence[Any]) -> list[float | None]:
    parsed: list[float | None] = []
    for raw in values:
        if raw is None or isinstance(raw, bool):
            parsed.append(None)
            continue
        if isinstance(raw, (int, float)):
            fv = float(raw)
            parsed.append(fv if math.isfinite(fv) and fv >= 0.0 else None)
            continue
        text = str(raw).strip()
        if not text or text.lower() in _MISSING_DEMAND_SENTINELS:
            parsed.append(None)
            continue
        # Strip trailing unit label like "24.5 kW" or "30 kVA"
        cleaned = re.sub(r"\s*(?:kva|kw)\s*$", "", text, flags=re.IGNORECASE).strip()
        fv_opt = parse_bilingual_number(cleaned)
        parsed.append(fv_opt if fv_opt is not None and fv_opt >= 0.0 else None)
    return parsed


def _extract_companion_rows(
    df: Any,
    available_columns: Sequence[str],
    companion_value_columns: Sequence[str] | None,
    *,
    pii_tokenizer: PiiTokenizer | None = None,
) -> list[tuple[tuple[str, float | None], ...]] | None:
    if not companion_value_columns:
        return None
    resolved_cols: list[str] = []
    for requested in companion_value_columns:
        if requested in available_columns:
            resolved_cols.append(requested)
        else:
            match = next(
                (c for c in available_columns if c.strip().lower() == requested.strip().lower()),
                None,
            )
            if match is None:
                safe_req = (
                    pii_tokenizer.scrub_text(requested) if pii_tokenizer is not None else requested
                )
                safe_cols = (
                    [pii_tokenizer.scrub_text(c) for c in available_columns]
                    if pii_tokenizer is not None
                    else list(available_columns)
                )
                raise SchemaMappingError(
                    f"Companion column '{safe_req}' not found. "
                    f"Available columns: {safe_cols}."
                )
            resolved_cols.append(match)

    parsed_by_col = {
        col: _parse_optional_numeric_series(df[col].tolist()) for col in resolved_cols
    }
    row_count = len(df)
    return [
        tuple((col, parsed_by_col[col][idx]) for col in resolved_cols)
        for idx in range(row_count)
    ]


def _extract_row_forensic_metadata(
    raw_table: RawTable,
    meter_id_vals: Sequence[str | None] | None,
) -> tuple[list[RowForensicMetadata | None], float | None]:
    """Build per-row forensic checksum & OCR confidence metadata from PDF or tabular columns."""
    row_count = len(raw_table.df)
    pdf_res = raw_table.pdf_extraction_result
    if pdf_res is not None and len(pdf_res.rows) == row_count:
        meta_list: list[RowForensicMetadata | None] = []
        for idx, pdf_row in enumerate(pdf_res.rows):
            mid = (
                meter_id_vals[idx]
                if meter_id_vals is not None and idx < len(meter_id_vals)
                else None
            )
            meta_list.append(
                RowForensicMetadata(
                    line_item_values=pdf_row.line_item_values,
                    previous_read=pdf_row.previous_read,
                    current_read=pdf_row.current_read,
                    meter_multiplier=pdf_row.meter_multiplier,
                    invoice_subtotal_value=pdf_row.invoice_subtotal_value,
                    min_ocr_confidence=pdf_row.min_ocr_confidence,
                    mean_ocr_confidence=pdf_row.mean_ocr_confidence,
                    meter_id=mid,
                )
            )
        return meta_list, pdf_res.document_table_subtotal

    # Optional tabular checksum columns (CSV / Excel)
    col_lookup = {str(c).strip().lower(): str(c) for c in raw_table.detected_columns}
    prev_col = col_lookup.get("previous_read") or col_lookup.get("prev_read")
    curr_col = col_lookup.get("current_read") or col_lookup.get("curr_read")
    mult_col = col_lookup.get("meter_multiplier") or col_lookup.get("multiplier")
    sub_col = col_lookup.get("invoice_subtotal_value") or col_lookup.get("billed_subtotal")

    if not any((prev_col, curr_col, mult_col, sub_col)):
        return [None] * row_count, None

    prev_vals = (
        _parse_optional_numeric_series(raw_table.df[prev_col].tolist())
        if prev_col
        else [None] * row_count
    )
    curr_vals = (
        _parse_optional_numeric_series(raw_table.df[curr_col].tolist())
        if curr_col
        else [None] * row_count
    )
    mult_vals = (
        _parse_optional_numeric_series(raw_table.df[mult_col].tolist())
        if mult_col
        else [None] * row_count
    )
    sub_vals = (
        _parse_optional_numeric_series(raw_table.df[sub_col].tolist())
        if sub_col
        else [None] * row_count
    )

    out_meta: list[RowForensicMetadata | None] = []
    for idx in range(row_count):
        mid = meter_id_vals[idx] if meter_id_vals is not None and idx < len(meter_id_vals) else None
        out_meta.append(
            RowForensicMetadata(
                previous_read=prev_vals[idx],
                current_read=curr_vals[idx],
                meter_multiplier=mult_vals[idx],
                invoice_subtotal_value=sub_vals[idx],
                meter_id=mid,
            )
        )
    return out_meta, None


def _profile_meter_file_core(
    file_path: str | Path,
    column_hints: Mapping[str, str] | None = None,
    *,
    site_id: str | None = None,
    series_id: str | None = None,
    source_timezone: str | None = None,
    target_unit: EnergyUnit | None = None,
    fuel_type: FuelType | str | None = None,
    meter_scope: MeterScope = "whole_building",
    country_code: str | None = None,
    region_code: str | None = None,
    weather_series: WeatherSeries | None = None,
    companion_value_columns: Sequence[str] | None = None,
    min_required_days: int = 365,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    display_file_path: str | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
) -> CoreProfileBundle:
    """Execute full stateless ingestion + forensic pre-flight without workspace caching."""
    hints = column_hints or {}
    path = Path(file_path)
    tokenizer = (
        pii_tokenizer
        if pii_tokenizer is not None
        else load_or_create_tokenizer(token_map_path)
    )
    audit = AuditTrailBuilder(pii_tokenizer=tokenizer)

    resolved_fuel_hint: FuelType | str | None = (
        fuel_type if fuel_type is not None else hints.get("fuel_type")
    )

    # 1. Load raw CSV/Excel/PDF/ESPI XML table (with offline RapidOCR fallback for PDFs)
    raw_table = load_raw_table(
        path,
        sheet_name=hints.get("sheet_name"),
        fuel_type=resolved_fuel_hint,
        vlm_extractor=vlm_extractor,
        ocr_engine=ocr_engine,
        audit=audit,
        pii_tokenizer=tokenizer,
    )

    # 2. Map headers to canonical roles (including optional peak_kw / peak_kva / meter_id)
    mapping = map_columns(
        raw_table.detected_columns,
        hints,
        audit=audit,
        pii_tokenizer=tokenizer,
    )

    # 3. Parse & unit-normalize values (with bilingual EN/FR numbers & regional HHV support)
    unit_col_vals = raw_table.df[mapping.unit_col].tolist() if mapping.unit_col else None
    resolved_target = _parse_target_unit_hint(target_unit, hints.get("target_unit"))
    hhv_override = _parse_optional_float_hint(hints.get("hhv_kwh_per_m3"), "hhv_kwh_per_m3")
    therm_override = _parse_optional_float_hint(hints.get("therm_factor"), "therm_factor")
    effective_fuel_hint = (
        resolved_fuel_hint
        if resolved_fuel_hint is not None
        else raw_table.inferred_fuel_type
    )

    values_result = parse_and_normalize_values(
        raw_table.df[mapping.value_col].tolist(),
        unit_column_values=unit_col_vals,
        unit_hint=hints.get("unit"),
        header_unit_hint=mapping.header_unit_hint,
        target_unit=resolved_target,
        value_header=mapping.value_col,
        fuel_type_hint=effective_fuel_hint,
        hhv_kwh_per_m3=hhv_override,
        therm_factor=therm_override,
        country_code=country_code or hints.get("country_code"),
        region_code=region_code or hints.get("region_code"),
        audit=audit,
    )

    # 3b. Extract optional peak demand, companion channels, meter IDs, read status & checksum meta
    peak_kw_vals = (
        _parse_optional_numeric_series(raw_table.df[mapping.peak_kw_col].tolist())
        if mapping.peak_kw_col is not None
        else None
    )
    peak_kva_vals = (
        _parse_optional_numeric_series(raw_table.df[mapping.peak_kva_col].tolist())
        if mapping.peak_kva_col is not None
        else None
    )
    companion_rows = _extract_companion_rows(
        raw_table.df,
        raw_table.detected_columns,
        companion_value_columns,
        pii_tokenizer=tokenizer,
    )
    meter_id_vals = (
        _extract_optional_str_series(raw_table.df[mapping.meter_id_col].tolist())
        if mapping.meter_id_col is not None
        else None
    )
    read_status_vals = (
        _extract_optional_str_series(raw_table.df[mapping.quality_flag_col].tolist())
        if mapping.quality_flag_col is not None
        else None
    )
    row_meta_vals, doc_table_subtotal = _extract_row_forensic_metadata(raw_table, meter_id_vals)

    # Only check document_table_subtotal when source units match target units (e.g. uniform kWh)
    distinct_src_units = {u for u in values_result.raw_source_units if u is not None}
    target_unit_lower = values_result.target_unit.value.lower()
    if len(distinct_src_units) != 1 or next(iter(distinct_src_units)) != target_unit_lower:
        doc_table_subtotal = None

    # 4. Parse timestamps (EN/FR), normalize timezone/DST to UTC, reconcile cancel-rebill, dedup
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
        peak_kw_values=peak_kw_vals,
        peak_kva_values=peak_kva_vals,
        companion_row_values=companion_rows,
        meter_id_values=meter_id_vals,
        read_status_values=read_status_vals,
        row_metadata_values=row_meta_vals,
        timestamp_field=mapping.timestamp_col,
        end_timestamp_field=mapping.end_timestamp_col or "end_timestamp",
        source_timezone=resolved_tz,
        dayfirst_hint=dayfirst_hint,
        date_format_hint=hints.get("date_format"),
        excel_epoch=raw_table.excel_epoch,
        duplicate_conflict_policy=duplicate_conflict_policy,
        audit=audit,
    )

    # 4b. Run 8-rule deterministic forensic pre-flight checks (Rules a, c, d, e, f, g, h)
    forensic = run_forensic_preflight(
        ts_result.rows,
        ts_result.granularity,
        fuel_type=values_result.fuel_type,
        source_timezone=ts_result.source_timezone,
        tz_was_explicit=ts_result.tz_was_explicit,
        cancel_rebill_pairs_reconciled=ts_result.cancel_rebill_pairs_reconciled,
        cancelled_without_rebill_dates=ts_result.cancelled_without_rebill_dates,
        conflict_timestamps=ts_result.conflict_timestamps,
        dst_spring_phantom_dates=ts_result.dst_spring_phantom_dates,
        document_table_subtotal=doc_table_subtotal,
        country_code=country_code or hints.get("country_code"),
        region_code=region_code or hints.get("region_code"),
        audit=audit,
        pii_tokenizer=tokenizer,
    )

    # 5. Flag gaps, zero-dropouts (Rule b), negatives, outliers, flatlines & evaluate sufficiency
    quality = assess_quality_and_sufficiency(
        forensic.rows,
        ts_result.granularity,
        fuel_type=values_result.fuel_type,
        meter_scope=meter_scope,
        weather_series=weather_series,
        conflict_timestamps=ts_result.conflict_timestamps,
        used_default_hhv_assumption=values_result.used_default_hhv_assumption,
        min_required_days=min_required_days,
        audit=audit,
    )

    # Merge Rule (b) fuel-aware zero-dropout forensic warnings
    zero_warnings = zero_dropout_spans_to_warnings(
        quality.zero_dropout_spans,
        fuel_type=values_result.fuel_type,
        meter_scope=meter_scope,
    )
    all_forensic_warnings: tuple[ForensicWarning, ...] = tuple(
        w.model_copy(update={"message": tokenizer.scrub_text(w.message)})
        for w in (*forensic.warnings, *zero_warnings)
    )

    # 6. Summarize detected peak demand (explicit billed maxima only — never estimated)
    non_null_kw = [p.peak_kw for p in quality.points if p.peak_kw is not None]
    non_null_kva = [p.peak_kva for p in quality.points if p.peak_kva is not None]
    detected_peak_kw = max(non_null_kw) if non_null_kw else None
    detected_peak_kva = max(non_null_kva) if non_null_kva else None

    if detected_peak_kw is not None:
        audit.record(
            "peak_demand_extraction",
            f"Extracted explicit billed peak demand peak_kw max={detected_peak_kw:.4g} kW "
            f"from '{mapping.peak_kw_col}'.",
            source_field=mapping.peak_kw_col,
            target_field="peak_kw",
            affected_rows=len(non_null_kw),
        )
    if detected_peak_kva is not None:
        audit.record(
            "peak_demand_extraction",
            f"Extracted explicit billed apparent demand peak_kva max={detected_peak_kva:.4g} kVA "
            f"from '{mapping.peak_kva_col}'.",
            source_field=mapping.peak_kva_col,
            target_field="peak_kva",
            affected_rows=len(non_null_kva),
        )

    # 7. Build immutable, validated contracts with deterministic PII scrubbing
    raw_display_path = display_file_path if display_file_path is not None else str(path)
    scrubbed_display_path = tokenizer.scrub_path(
        raw_display_path,
        keep_safe_rel_dir=display_file_path is not None,
    )
    stem = _slugify(Path(scrubbed_display_path).stem)
    explicit_site = site_id or hints.get("site_id")
    explicit_series = series_id or hints.get("series_id")
    final_site_id = (
        tokenizer.scrub_text(explicit_site) if explicit_site else f"site-{stem}"
    )
    final_series_id = (
        tokenizer.scrub_text(explicit_series) if explicit_series else f"series-{stem}"
    )

    scrubbed_detected_columns = tuple(
        tokenizer.scrub_text(col) for col in raw_table.detected_columns
    )
    scrubbed_ts_col = tokenizer.scrub_text(mapping.timestamp_col)
    scrubbed_val_col = tokenizer.scrub_text(mapping.value_col)
    scrubbed_peak_kw_col = (
        tokenizer.scrub_text(mapping.peak_kw_col) if mapping.peak_kw_col is not None else None
    )
    scrubbed_peak_kva_col = (
        tokenizer.scrub_text(mapping.peak_kva_col) if mapping.peak_kva_col is not None else None
    )
    scrubbed_zero_spans = tuple(
        span.model_copy(update={"evidence": tokenizer.scrub_text(span.evidence)})
        for span in quality.zero_dropout_spans
    )
    scrubbed_sufficiency = quality.sufficiency.model_copy(
        update={
            "zero_dropout_spans": scrubbed_zero_spans,
            "reasons": tuple(tokenizer.scrub_text(r) for r in quality.sufficiency.reasons),
            "remediation_guidance": (
                tokenizer.scrub_text(quality.sufficiency.remediation_guidance)
                if quality.sufficiency.remediation_guidance is not None
                else None
            ),
        }
    )

    token_map_persisted = False
    if token_map_path is not None:
        persist_pii_token_map(tokenizer.to_token_map_dict(), token_map_path)
        token_map_persisted = True

    pii_summary = build_pii_redaction_summary(
        tokenizer,
        redaction_applied=True,
        token_map_persisted=token_map_persisted,
    )
    audit_trail = audit.build()

    normalized_series = MeterSeries(
        series_id=final_series_id,
        site_id=final_site_id,
        fuel_type=values_result.fuel_type,
        meter_scope=meter_scope,
        granularity=ts_result.granularity,
        unit=values_result.target_unit,
        source_unit=values_result.detected_unit,
        hhv_factor_kwh_per_unit=values_result.hhv_factor_kwh_per_unit,
        hhv_region=values_result.hhv_region,
        source_timezone=ts_result.source_timezone,
        points=quality.points,
        audit_trail=audit_trail,
    )

    profile = MeterProfile(
        file_path=scrubbed_display_path,
        detected_columns=scrubbed_detected_columns,
        mapped_timestamp_column=scrubbed_ts_col,
        mapped_value_column=scrubbed_val_col,
        peak_kw_column=scrubbed_peak_kw_col,
        peak_kva_column=scrubbed_peak_kva_col,
        detected_peak_kw=detected_peak_kw,
        detected_peak_kva=detected_peak_kva,
        meter_scope=meter_scope,
        detected_unit=values_result.detected_unit,
        granularity=ts_result.granularity,
        date_start=quality.date_start,
        date_end=quality.date_end,
        total_intervals=quality.total_intervals,
        missing_interval_count=quality.missing_interval_count,
        outlier_timestamps=quality.outlier_timestamps,
        zero_dropout_spans=scrubbed_zero_spans,
        sufficiency=scrubbed_sufficiency,
        audit_trail=audit_trail,
        normalized_series=normalized_series,
        pii_redaction=pii_summary,
        pdf_triage=raw_table.pdf_triage,
        forensic_warnings=all_forensic_warnings,
    )

    read_statuses = tuple(r.read_status for r in forensic.rows)
    invoice_subtotals = tuple(
        r.row_meta.invoice_subtotal_value if r.row_meta is not None else None
        for r in forensic.rows
    )

    return CoreProfileBundle(
        profile=profile,
        reconciliation=forensic.reconciliation,
        row_flags=forensic.row_flags,
        row_checksum_statuses=forensic.row_checksum_statuses,
        read_statuses=read_statuses,
        invoice_subtotals=invoice_subtotals,
        pdf_triage=raw_table.pdf_triage,
    )


def profile_meter_file(
    file_path: str | Path,
    column_hints: Mapping[str, str] | None = None,
    *,
    site_id: str | None = None,
    series_id: str | None = None,
    source_timezone: str | None = None,
    target_unit: EnergyUnit | None = None,
    fuel_type: FuelType | str | None = None,
    meter_scope: MeterScope = "whole_building",
    country_code: str | None = None,
    region_code: str | None = None,
    weather_series: WeatherSeries | None = None,
    companion_value_columns: Sequence[str] | None = None,
    min_required_days: int = 365,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    display_file_path: str | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
    workspace_dir: Path | None = None,
    force_reingest: bool = False,
) -> MeterProfile:
    """Profile, clean, and normalize a raw CSV/Excel/PDF/Green Button XML meter file.

    When ``workspace_dir`` is provided and ``file_path`` is not already an artifact inside
    ``workspace_dir/cleaned/``, routes through the shared SHA-256-cached
    ``ingest_raw_document`` pipeline so scanned PDFs are never OCR'd twice.
    """
    if workspace_dir is not None:
        ws_root = Path(workspace_dir).resolve()
        candidate_path = Path(file_path)
        if not candidate_path.is_absolute() and (ws_root / candidate_path).exists():
            resolved_input = (ws_root / candidate_path).resolve()
        else:
            resolved_input = candidate_path.resolve()
        cleaned_dir = (ws_root / "cleaned").resolve()
        is_already_cleaned = False
        try:
            resolved_input.relative_to(cleaned_dir)
            is_already_cleaned = True
        except ValueError:
            is_already_cleaned = False

        if not is_already_cleaned:
            from modules.ingestion.raw_pipeline import ingest_raw_document

            _, cached_or_fresh_profile = ingest_raw_document(
                resolved_input,
                workspace_dir=ws_root,
                column_hints=column_hints,
                site_id=site_id,
                series_id=series_id,
                source_timezone=source_timezone,
                target_unit=target_unit,
                fuel_type=fuel_type,
                meter_scope=meter_scope,
                country_code=country_code,
                region_code=region_code,
                weather_series=weather_series,
                companion_value_columns=companion_value_columns,
                min_required_days=min_required_days,
                duplicate_conflict_policy=duplicate_conflict_policy,
                force_reingest=force_reingest,
                ocr_engine=ocr_engine,
                vlm_extractor=vlm_extractor,
                pii_tokenizer=pii_tokenizer,
                token_map_path=token_map_path,
            )
            return cached_or_fresh_profile

    bundle = _profile_meter_file_core(
        file_path,
        column_hints=column_hints,
        site_id=site_id,
        series_id=series_id,
        source_timezone=source_timezone,
        target_unit=target_unit,
        fuel_type=fuel_type,
        meter_scope=meter_scope,
        country_code=country_code,
        region_code=region_code,
        weather_series=weather_series,
        companion_value_columns=companion_value_columns,
        min_required_days=min_required_days,
        duplicate_conflict_policy=duplicate_conflict_policy,
        vlm_extractor=vlm_extractor,
        ocr_engine=ocr_engine,
        display_file_path=display_file_path,
        pii_tokenizer=pii_tokenizer,
        token_map_path=token_map_path,
    )
    return bundle.profile


def clean_meter_file(
    file_path: str | Path,
    column_hints: Mapping[str, str] | None = None,
    *,
    site_id: str | None = None,
    series_id: str | None = None,
    source_timezone: str | None = None,
    target_unit: EnergyUnit | None = None,
    fuel_type: FuelType | str | None = None,
    meter_scope: MeterScope = "whole_building",
    country_code: str | None = None,
    region_code: str | None = None,
    weather_series: WeatherSeries | None = None,
    companion_value_columns: Sequence[str] | None = None,
    min_required_days: int = 365,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
    workspace_dir: Path | None = None,
) -> MeterSeries:
    """Clean and normalize a raw meter file directly into a frozen MeterSeries."""
    profile = profile_meter_file(
        file_path,
        column_hints=column_hints,
        site_id=site_id,
        series_id=series_id,
        source_timezone=source_timezone,
        target_unit=target_unit,
        fuel_type=fuel_type,
        meter_scope=meter_scope,
        country_code=country_code,
        region_code=region_code,
        weather_series=weather_series,
        companion_value_columns=companion_value_columns,
        min_required_days=min_required_days,
        duplicate_conflict_policy=duplicate_conflict_policy,
        vlm_extractor=vlm_extractor,
        ocr_engine=ocr_engine,
        pii_tokenizer=pii_tokenizer,
        token_map_path=token_map_path,
        workspace_dir=workspace_dir,
    )
    assert profile.normalized_series is not None
    return profile.normalized_series


def _decode_inline_upload(inline_b64: str, filename: str) -> tuple[bytes, str]:
    safe_name = Path(filename).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        raise FileLoadError(f"Invalid inline upload filename: {filename!r}")
    try:
        decoded = base64.b64decode(inline_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FileLoadError(f"Invalid base64 payload in inline_content_base64: {exc}") from exc
    if not decoded:
        raise FileLoadError("Decoded inline_content_base64 payload is empty.")
    if len(decoded) > _MAX_INLINE_BYTES:
        raise FileLoadError(
            f"Decoded inline payload ({len(decoded)} bytes) exceeds maximum allowed size "
            f"({_MAX_INLINE_BYTES} bytes)."
        )
    return decoded, safe_name


def profile_meter_file_tool(
    request: ProfileMeterFileInput,
    *,
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
    workspace_dir: Path | None = None,
) -> ProfileMeterFileOutput:
    """Execute `profile_meter_file` conforming to the MCP tool contract envelope."""
    tokenizer = (
        pii_tokenizer
        if pii_tokenizer is not None
        else load_or_create_tokenizer(token_map_path)
    )
    try:
        if request.file_path is not None:
            profile = profile_meter_file(
                request.file_path,
                column_hints=request.column_hints,
                fuel_type=request.fuel_type,
                meter_scope=request.meter_scope,
                country_code=request.country_code,
                region_code=request.region_code,
                weather_series=request.weather_series,
                companion_value_columns=request.companion_value_columns,
                vlm_extractor=vlm_extractor,
                ocr_engine=ocr_engine,
                pii_tokenizer=tokenizer,
                token_map_path=token_map_path,
                workspace_dir=workspace_dir,
            )
        else:
            assert request.inline_content_base64 is not None
            assert request.filename is not None
            raw_bytes, safe_name = _decode_inline_upload(
                request.inline_content_base64, request.filename
            )
            with tempfile.TemporaryDirectory(prefix="meter_audit_") as tmp_dir:
                tmp_path = Path(tmp_dir) / safe_name
                tmp_path.write_bytes(raw_bytes)
                profile = profile_meter_file(
                    tmp_path,
                    column_hints=request.column_hints,
                    fuel_type=request.fuel_type,
                    meter_scope=request.meter_scope,
                    country_code=request.country_code,
                    region_code=request.region_code,
                    weather_series=request.weather_series,
                    companion_value_columns=request.companion_value_columns,
                    vlm_extractor=vlm_extractor,
                    ocr_engine=ocr_engine,
                    display_file_path=safe_name,
                    pii_tokenizer=tokenizer,
                    token_map_path=token_map_path,
                )
    except (
        SchemaMappingError,
        TimestampNormalizationError,
        UnsupportedUnitError,
        ValidationError,
    ) as exc:
        msg = tokenizer.scrub_text(str(exc))
        if request.file_path is not None:
            msg = msg.replace(request.file_path, tokenizer.scrub_path(request.file_path))
        return ProfileMeterFileOutput(
            status=ToolStatus.VALIDATION_ERROR,
            profile=None,
            error_message=msg,
        )
    except (FileLoadError, OSError) as exc:
        msg = tokenizer.scrub_text(str(exc))
        if request.file_path is not None:
            msg = msg.replace(request.file_path, tokenizer.scrub_path(request.file_path))
        return ProfileMeterFileOutput(
            status=ToolStatus.ERROR,
            profile=None,
            error_message=msg,
        )

    status = ToolStatus.OK if profile.sufficiency.passed else ToolStatus.INSUFFICIENT_DATA
    return ProfileMeterFileOutput(
        status=status,
        profile=profile,
        error_message=None,
    )
