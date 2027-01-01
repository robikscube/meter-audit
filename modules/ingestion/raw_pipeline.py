"""Immutable `/raw/` -> opaque timestamped `/cleaned/` ingestion pipeline & SHA-256 cache.

Enforces Canadian data sovereignty and P.Eng./PE audit chain-of-custody:
- Pre- and post-ingestion SHA-256 checks verify original files in `/raw/` are never mutated.
- Writes normalized UTF-8 dot-decimal ISO-8601 CSVs to
  ``workspace_dir/cleaned/<opaque_handle>_<YYYYMMDDTHHMMSSZ>.csv`` (zero PII in filenames).
- Persists atomic ``workspace_dir/logs/ingestion_manifest.json`` (`0600` on POSIX).
- Deduplicates identical source SHA-256 runs (unless ``force_reingest=True``) so repeated
  ``ingest_raw_document`` / ``profile_meter_file`` calls never re-run CPU OCR.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    EnergyUnit,
    FuelType,
    IngestionCleanedArtifact,
    IngestionManifestEntry,
    IngestionSourceProvenance,
    IngestRawDocumentInput,
    IngestRawDocumentOutput,
    MeterProfile,
    MeterScope,
    MeterSeries,
    PiiRedactionSummary,
    ToolStatus,
    WeatherSeries,
)
from modules.ingestion.allowlist import (
    build_opaque_site_and_series_ids,
    build_opaque_source_handle,
    build_opaque_source_rel_path,
    match_public_utility_signature,
    sanitize_error_for_egress,
    sanitize_explicit_identifier,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.ocr_engine import OcrPageEngine, compute_file_sha256
from modules.ingestion.pdf_extractor import VlmPageExtractor
from modules.ingestion.pii_scrubber import PiiTokenizer
from modules.ingestion.profiler import CoreProfileBundle, _profile_meter_file_core
from modules.ingestion.quality import assess_quality_and_sufficiency
from modules.ingestion.timestamps import AlignedRow, DuplicateConflictPolicy

INGESTION_MANIFEST_REL_PATH: Final[Literal["logs/ingestion_manifest.json"]] = (
    "logs/ingestion_manifest.json"
)
CLEANED_CSV_COLUMNS: Final[tuple[str, ...]] = (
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


def _detect_source_format(path: Path) -> Literal["csv", "excel", "pdf", "espi_xml"]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext in {".xlsx", ".xlsm", ".xls", ".xlsb", ".ods"}:
        return "excel"
    if ext in {".xml", ".espi"}:
        return "espi_xml"
    return "csv"


def _compute_options_fingerprint(
    *,
    column_hints: Mapping[str, str] | None,
    source_timezone: str | None,
    target_unit: EnergyUnit | None,
    fuel_type: FuelType | str | None,
    meter_scope: MeterScope,
    country_code: str | None,
    region_code: str | None,
    companion_value_columns: Sequence[str] | None,
    min_required_days: int,
    duplicate_conflict_policy: DuplicateConflictPolicy,
    weather_series: WeatherSeries | None,
) -> str:
    payload = {
        "column_hints": sorted((str(k), str(v)) for k, v in (column_hints or {}).items()),
        "source_timezone": source_timezone,
        "target_unit": target_unit.value if target_unit is not None else None,
        "fuel_type": fuel_type.value if isinstance(fuel_type, FuelType) else fuel_type,
        "meter_scope": meter_scope,
        "country_code": country_code,
        "region_code": region_code,
        "companion_value_columns": list(companion_value_columns or ()),
        "min_required_days": min_required_days,
        "duplicate_conflict_policy": duplicate_conflict_policy,
        "weather_station_id": weather_series.station_id if weather_series is not None else None,
        "weather_points": len(weather_series.points) if weather_series is not None else 0,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_text(target_path: Path, text: str, *, mode: int | None = None) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target_path.parent,
        prefix=f".{target_path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, mode)
        os.replace(tmp_path, target_path)
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(target_path, mode)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


def _load_manifest_payload(
    manifest_path: Path,
) -> tuple[list[IngestionManifestEntry], dict[str, str], dict[str, str]]:
    if not manifest_path.is_file():
        return [], {}, {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return [], {}, {}
    if not isinstance(raw, Mapping):
        return [], {}, {}

    entries: list[IngestionManifestEntry] = []
    for item in raw.get("entries", ()):
        if isinstance(item, Mapping):
            with contextlib.suppress(ValidationError):
                entries.append(IngestionManifestEntry.model_validate(item))

    raw_fps = raw.get("option_fingerprints", {})
    fingerprints: dict[str, str] = {}
    if isinstance(raw_fps, Mapping):
        for k, v in raw_fps.items():
            if isinstance(k, str) and isinstance(v, str):
                fingerprints[k] = v

    raw_sigs = raw.get("utility_signatures", {})
    utility_sigs: dict[str, str] = {}
    if isinstance(raw_sigs, Mapping):
        for k, v in raw_sigs.items():
            if isinstance(k, str) and isinstance(v, str) and match_public_utility_signature(v):
                utility_sigs[k] = v
    return entries, fingerprints, utility_sigs


def _persist_manifest(
    manifest_path: Path,
    entries: Sequence[IngestionManifestEntry],
    fingerprints: Mapping[str, str],
    utility_signatures: Mapping[str, str] = {},
) -> Path:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "updated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": [entry.model_dump(mode="json") for entry in entries],
        "option_fingerprints": dict(fingerprints),
        "utility_signatures": dict(utility_signatures),
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return _atomic_write_text(manifest_path, serialized, mode=0o600)


def _format_float(val: float | None) -> str:
    if val is None:
        return ""
    return f"{val:.10g}"


def _serialize_cleaned_csv(bundle: CoreProfileBundle) -> str:
    series = bundle.profile.normalized_series
    assert series is not None
    try:
        tz = ZoneInfo(series.source_timezone)
    except Exception:
        tz = ZoneInfo("UTC")

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CLEANED_CSV_COLUMNS)

    for idx, pt in enumerate(series.points):
        b_days_str = ""
        if pt.end_timestamp is not None:
            start_d = pt.timestamp.astimezone(tz).date()
            end_d = pt.end_timestamp.astimezone(tz).date()
            b_days_str = str((end_d - start_d).days)
        r_status = bundle.read_statuses[idx] if idx < len(bundle.read_statuses) else None
        inv_sub = bundle.invoice_subtotals[idx] if idx < len(bundle.invoice_subtotals) else None
        chk = (
            bundle.row_checksum_statuses[idx]
            if idx < len(bundle.row_checksum_statuses)
            else "not_applicable"
        )
        flags = "|".join(bundle.row_flags[idx]) if idx < len(bundle.row_flags) else ""
        end_iso = (
            pt.end_timestamp.astimezone(UTC).isoformat() if pt.end_timestamp is not None else ""
        )
        writer.writerow(
            [
                pt.timestamp.astimezone(UTC).isoformat(),
                end_iso,
                _format_float(pt.value),
                series.unit.value,
                series.fuel_type.value,
                _format_float(pt.peak_kw),
                _format_float(pt.peak_kva),
                r_status or ("estimated" if pt.is_estimated else "actual"),
                "true" if pt.is_estimated else "false",
                b_days_str,
                _format_float(inv_sub),
                chk,
                flags,
            ]
        )
    return buf.getvalue()


def _parse_iso_utc(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_opt_float(raw: str) -> float | None:
    stripped = raw.strip()
    if not stripped:
        return None
    return float(stripped)


def _profile_from_cached_cleaned_csv(
    cleaned_path: Path,
    cached_entry: IngestionManifestEntry,
    *,
    site_id: str | None,
    series_id: str | None,
    meter_scope: MeterScope,
    weather_series: WeatherSeries | None,
    min_required_days: int,
    utility_signature: str | None = None,
) -> tuple[IngestionManifestEntry, MeterProfile]:
    """Reconstruct a validated MeterProfile from a SHA-256-verified `/cleaned/*.csv` without OCR."""
    audit = AuditTrailBuilder()
    audit.record(
        "ingestion_cache_hit",
        (
            f"Reused SHA-256-verified cleaned artifact '{cached_entry.cleaned.rel_path}' "
            f"(source_sha256={cached_entry.source.sha256[:12]}...; zero OCR re-execution)."
        ),
        source_field=cached_entry.source.rel_path,
        target_field=cached_entry.cleaned.rel_path,
        affected_rows=cached_entry.cleaned.row_count,
    )

    rows: list[AlignedRow] = []
    with cleaned_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for rec in reader:
            ts_start = _parse_iso_utc(rec["timestamp_start"])
            ts_end_raw = (rec.get("timestamp_end") or "").strip()
            ts_end = _parse_iso_utc(ts_end_raw) if ts_end_raw else None
            val = _parse_opt_float(rec.get("value", ""))
            peak_kw = _parse_opt_float(rec.get("peak_kw", ""))
            peak_kva = _parse_opt_float(rec.get("peak_kva", ""))
            is_est = (rec.get("is_estimated") or "").strip().lower() == "true"
            read_type = (rec.get("read_type") or "").strip() or None
            rows.append(
                AlignedRow(
                    timestamp=ts_start,
                    end_timestamp=ts_end,
                    value=val,
                    is_estimated=is_est,
                    is_conflict=False,
                    peak_kw=peak_kw,
                    peak_kva=peak_kva,
                    read_status=read_type,
                )
            )

    if not rows:
        raise FileLoadError(
            f"Cached cleaned artifact '{cached_entry.cleaned.rel_path}' contains zero rows."
        )

    quality = assess_quality_and_sufficiency(
        rows,
        cached_entry.cleaned.granularity,
        fuel_type=cached_entry.cleaned.fuel_type,
        meter_scope=meter_scope,
        weather_series=weather_series,
        min_required_days=min_required_days,
        audit=audit,
    )

    non_null_kw = [p.peak_kw for p in quality.points if p.peak_kw is not None]
    non_null_kva = [p.peak_kva for p in quality.points if p.peak_kva is not None]
    detected_peak_kw = max(non_null_kw) if non_null_kw else None
    detected_peak_kva = max(non_null_kva) if non_null_kva else None

    default_site_id, default_series_id = build_opaque_site_and_series_ids(
        cached_entry.opaque_handle
    )
    final_site_id = sanitize_explicit_identifier(site_id, fallback=default_site_id)
    final_series_id = sanitize_explicit_identifier(series_id, fallback=default_series_id)

    pii_summary = PiiRedactionSummary(
        redaction_applied=True,
        total_redactions=0,
        token_counts={},
        token_map_rel_path=None,
    )
    audit_trail = audit.build()
    cache_hit_entry = cached_entry.model_copy(update={"cache_hit": True})

    normalized_series = MeterSeries(
        series_id=final_series_id,
        site_id=final_site_id,
        fuel_type=cached_entry.cleaned.fuel_type,
        meter_scope=meter_scope,
        granularity=cached_entry.cleaned.granularity,
        unit=cached_entry.cleaned.unit,
        source_unit=cached_entry.cleaned.unit,
        source_timezone=cached_entry.cleaned.source_timezone,
        points=quality.points,
        audit_trail=audit_trail,
    )

    detected_cols = (
        (*CLEANED_CSV_COLUMNS, f"{utility_signature}_kwh")
        if utility_signature is not None
        else CLEANED_CSV_COLUMNS
    )
    mapped_val_col = f"{utility_signature}_kwh" if utility_signature is not None else "value"

    profile = MeterProfile(
        file_path=cached_entry.cleaned.rel_path,
        detected_columns=detected_cols,
        mapped_timestamp_column="timestamp_start",
        mapped_value_column=mapped_val_col,
        peak_kw_column="peak_kw" if detected_peak_kw is not None else None,
        peak_kva_column="peak_kva" if detected_peak_kva is not None else None,
        detected_peak_kw=detected_peak_kw,
        detected_peak_kva=detected_peak_kva,
        meter_scope=meter_scope,
        detected_unit=cached_entry.cleaned.unit,
        granularity=cached_entry.cleaned.granularity,
        date_start=quality.date_start,
        date_end=quality.date_end,
        total_intervals=quality.total_intervals,
        missing_interval_count=quality.missing_interval_count,
        outlier_timestamps=quality.outlier_timestamps,
        zero_dropout_spans=quality.zero_dropout_spans,
        sufficiency=quality.sufficiency,
        audit_trail=audit_trail,
        normalized_series=normalized_series,
        pii_redaction=pii_summary,
        pdf_triage=cached_entry.pdf_triage,
        forensic_warnings=cached_entry.forensic_warnings,
        ingestion_provenance=cache_hit_entry,
    )
    return cache_hit_entry, profile


def _choose_unique_cleaned_path(cleaned_dir: Path, opaque_handle: str, ts_tag: str) -> Path:
    base = cleaned_dir / f"{opaque_handle}_{ts_tag}.csv"
    if not base.exists():
        return base
    seq = 2
    while True:
        candidate = cleaned_dir / f"{opaque_handle}_{ts_tag}_{seq:02d}.csv"
        if not candidate.exists():
            return candidate
        seq += 1


def ingest_raw_document(
    file_path: str | Path,
    *,
    workspace_dir: str | Path,
    column_hints: Mapping[str, str] | None = None,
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
    force_reingest: bool = False,
    ocr_engine: OcrPageEngine | None = None,
    vlm_extractor: VlmPageExtractor | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
) -> tuple[IngestionManifestEntry, MeterProfile]:
    """Ingest a raw utility file into immutable `/raw/` -> opaque `/cleaned/` with SHA-256 cache."""
    # Legacy tokenizer/token_map_path args retired in v2.8.3 (strict allowlist projection).
    _ = pii_tokenizer, token_map_path
    ws_root = Path(workspace_dir).resolve()
    raw_input = Path(file_path)
    if not raw_input.is_absolute() and (ws_root / raw_input).exists():
        src_path = (ws_root / raw_input).resolve()
    else:
        src_path = raw_input.resolve()

    if not src_path.exists():
        raise FileLoadError("Raw document not found: <source_file>")
    if not src_path.is_file():
        raise FileLoadError("Raw document path is not a file: <source_file>")

    # 1. Pre-ingestion immutable SHA-256 capture
    pre_sha256 = compute_file_sha256(src_path)
    size_bytes = src_path.stat().st_size
    manifest_path = ws_root / INGESTION_MANIFEST_REL_PATH
    existing_entries, fingerprints, utility_sigs = _load_manifest_payload(manifest_path)

    options_fp = _compute_options_fingerprint(
        column_hints=column_hints,
        source_timezone=source_timezone,
        target_unit=target_unit,
        fuel_type=fuel_type,
        meter_scope=meter_scope,
        country_code=country_code,
        region_code=region_code,
        companion_value_columns=companion_value_columns,
        min_required_days=min_required_days,
        duplicate_conflict_policy=duplicate_conflict_policy,
        weather_series=weather_series,
    )

    # 2. SHA-256 Deduplication Cache Lookup (checks latest matching entry; skips OCR on valid hit)
    if not force_reingest and existing_entries:
        for entry in reversed(existing_entries):
            if entry.source.sha256 != pre_sha256:
                continue
            recorded_fp = fingerprints.get(entry.ingestion_id)
            if recorded_fp is not None and recorded_fp != options_fp:
                continue
            cleaned_candidate = (ws_root / entry.cleaned.rel_path).resolve()
            if (
                not cleaned_candidate.is_file()
                or compute_file_sha256(cleaned_candidate) != entry.cleaned.sha256
            ):
                # Latest matching artifact is missing or tampered -> force clean re-ingestion.
                break
            # Verify raw file remains immutable before returning cached result
            if compute_file_sha256(src_path) != pre_sha256:
                raise FileLoadError(
                    "Immutable /raw/ integrity violation: source file SHA-256 changed during read."
                )
            opaque_src_rel = build_opaque_source_rel_path(
                pre_sha256,
                ext=src_path.suffix,
                fuel_type=entry.cleaned.fuel_type,
                subdir="raw",
            )
            sanitized_entry = (
                entry.model_copy(
                    update={"source": entry.source.model_copy(update={"rel_path": opaque_src_rel})}
                )
                if entry.source.rel_path != opaque_src_rel
                else entry
            )
            return _profile_from_cached_cleaned_csv(
                cleaned_candidate,
                sanitized_entry,
                site_id=site_id,
                series_id=series_id,
                meter_scope=meter_scope,
                weather_series=weather_series,
                min_required_days=min_required_days,
                utility_signature=utility_sigs.get(entry.ingestion_id),
            )

    # 3. Full raw-to-structured profiling + forensic pre-flight (strict allowlist projection)
    bundle = _profile_meter_file_core(
        src_path,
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
    )

    # 4. Verify `/raw/` immutability post-read
    post_sha256 = compute_file_sha256(src_path)
    if post_sha256 != pre_sha256:
        raise FileLoadError(
            "Immutable /raw/ integrity violation: source file SHA-256 changed during ingestion."
        )

    series = bundle.profile.normalized_series
    assert series is not None

    # 5. Write opaque timestamped CSV into workspace_dir/cleaned/ (zero raw filename characters)
    opaque_handle = build_opaque_source_handle(pre_sha256, fuel_type=series.fuel_type)
    opaque_source_rel = build_opaque_source_rel_path(
        pre_sha256,
        ext=src_path.suffix,
        fuel_type=series.fuel_type,
        subdir="raw",
    )
    ingested_at = datetime.now(UTC).replace(microsecond=0)
    ts_tag = ingested_at.strftime("%Y%m%dT%H%M%SZ")
    cleaned_dir = ws_root / "cleaned"
    cleaned_path = _choose_unique_cleaned_path(cleaned_dir, opaque_handle, ts_tag)

    csv_payload = _serialize_cleaned_csv(bundle)
    _atomic_write_text(cleaned_path, csv_payload)
    cleaned_sha256 = compute_file_sha256(cleaned_path)
    cleaned_rel_path = cleaned_path.relative_to(ws_root).as_posix()

    # 6. Build and atomically persist IngestionManifestEntry (strictly opaque rel_paths)
    ingestion_id = f"ing_{ts_tag}_{pre_sha256[:8]}"
    if any(e.ingestion_id == ingestion_id for e in existing_entries):
        ingestion_id = f"{ingestion_id}_{len(existing_entries) + 1:02d}"

    entry = IngestionManifestEntry(
        ingestion_id=ingestion_id,
        ingested_at_utc=ingested_at,
        opaque_handle=opaque_handle,
        cache_hit=False,
        source=IngestionSourceProvenance(
            rel_path=opaque_source_rel,
            sha256=pre_sha256,
            size_bytes=size_bytes,
            format=_detect_source_format(src_path),
            immutable_verified=True,
        ),
        cleaned=IngestionCleanedArtifact(
            rel_path=cleaned_rel_path,
            sha256=cleaned_sha256,
            row_count=len(series.points),
            granularity=series.granularity,
            fuel_type=series.fuel_type,
            unit=series.unit,
            source_timezone=series.source_timezone,
        ),
        pdf_triage=bundle.pdf_triage,
        reconciliation=bundle.reconciliation,
        forensic_warnings=bundle.profile.forensic_warnings,
    )

    updated_entries = [*existing_entries, entry]
    updated_fps = dict(fingerprints)
    updated_fps[entry.ingestion_id] = options_fp
    updated_sigs = dict(utility_sigs)
    detected_sig = next(
        (
            sig
            for col in bundle.profile.detected_columns
            if (sig := match_public_utility_signature(col)) is not None
        ),
        None,
    )
    if detected_sig is not None:
        updated_sigs[entry.ingestion_id] = detected_sig
    _persist_manifest(manifest_path, updated_entries, updated_fps, updated_sigs)

    final_profile = bundle.profile.model_copy(
        update={
            "file_path": cleaned_rel_path,
            "ingestion_provenance": entry,
        }
    )
    return entry, final_profile


def ingest_raw_document_tool(
    request: IngestRawDocumentInput,
    *,
    workspace_dir: Path,
    ocr_engine: OcrPageEngine | None = None,
    vlm_extractor: VlmPageExtractor | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
    token_map_path: Path | None = None,
) -> IngestRawDocumentOutput:
    """Execute `ingest_raw_document` conforming to the v2.8.3 strict-allowlist contract."""
    _ = pii_tokenizer, token_map_path
    try:
        entry, profile = ingest_raw_document(
            request.file_path,
            workspace_dir=workspace_dir,
            column_hints=request.column_hints or None,
            source_timezone=request.source_timezone,
            fuel_type=request.fuel_type,
            meter_scope=request.meter_scope,
            country_code=request.country_code,
            region_code=request.region_code,
            weather_series=request.weather_series,
            companion_value_columns=request.companion_value_columns or None,
            min_required_days=request.min_required_days,
            force_reingest=request.force_reingest,
            ocr_engine=ocr_engine,
            vlm_extractor=vlm_extractor,
        )
    except (
        SchemaMappingError,
        TimestampNormalizationError,
        UnsupportedUnitError,
        ValidationError,
    ) as exc:
        msg = sanitize_error_for_egress(
            str(exc),
            workspace_dir=workspace_dir,
            raw_paths=(request.file_path,),
        )
        return IngestRawDocumentOutput(
            status=ToolStatus.VALIDATION_ERROR,
            error_message=msg,
        )
    except (FileLoadError, OSError) as exc:
        msg = sanitize_error_for_egress(
            str(exc),
            workspace_dir=workspace_dir,
            raw_paths=(request.file_path,),
        )
        return IngestRawDocumentOutput(
            status=ToolStatus.ERROR,
            error_message=msg,
        )

    return IngestRawDocumentOutput(
        status=ToolStatus.OK,
        cache_hit=entry.cache_hit,
        cleaned_file_path=entry.cleaned.rel_path,
        opaque_handle=entry.opaque_handle,
        source_sha256=entry.source.sha256,
        cleaned_sha256=entry.cleaned.sha256,
        manifest_rel_path=INGESTION_MANIFEST_REL_PATH,
        manifest_entry=entry,
        profile=profile,
        error_message=None,
    )
