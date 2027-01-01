"""Gate 2.8.1 (v2.8.1) contract tests: raw ingestion triage, forensics, lineage, and MCP tool."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    EnergyUnit,
    ForensicWarning,
    ForensicWarningSeverity,
    FuelType,
    Granularity,
    IngestionCleanedArtifact,
    IngestionManifestEntry,
    IngestionReconciliationSummary,
    IngestionSourceProvenance,
    IngestRawDocumentInput,
    IngestRawDocumentOutput,
    InvoiceChecksumStatus,
    InvoiceChecksumSummary,
    MeterProfile,
    MeterSeries,
    PdfPageTriageClassification,
    PdfPageTriageRecord,
    PdfTriageSummary,
    ToolStatus,
    WeatherSeries,
)
from contracts.tests.factories import (
    make_forensic_warning,
    make_ingestion_cleaned_artifact,
    make_ingestion_manifest_entry,
    make_ingestion_reconciliation_summary,
    make_ingestion_source_provenance,
    make_invoice_checksum_summary,
    make_meter_profile,
    make_meter_series,
    make_pdf_page_triage_record,
    make_pdf_triage_summary,
    make_weather_series,
)


def test_schema_version_2_8_1_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.8.1"

    classifications: tuple[PdfPageTriageClassification, ...] = (
        "born_digital",
        "scanned_image_only",
        "garbled_text_layer",
        "born_digital_no_rows_fallback",
    )
    assert len(classifications) == 4

    checksum_statuses: tuple[InvoiceChecksumStatus, ...] = (
        "passed",
        "failed",
        "not_applicable",
    )
    assert len(checksum_statuses) == 3

    severities: tuple[ForensicWarningSeverity, ...] = ("info", "warning", "error")
    assert len(severities) == 3

    for legacy_version in (
        "1.0.0",
        "2.0.0",
        "2.1.0",
        "2.2.0",
        "2.5.0",
        "2.6.0",
        "2.7.0",
        "2.8.0",
    ):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_profile = json.loads(make_meter_profile().model_dump_json())
        raw_profile["schema_version"] = legacy_version
        for additive_key in ("pdf_triage", "forensic_warnings", "ingestion_provenance"):
            raw_profile.pop(additive_key, None)
        restored_profile = MeterProfile.model_validate(raw_profile)
        assert restored_profile.schema_version == legacy_version
        assert restored_profile.pdf_triage is None
        assert restored_profile.forensic_warnings == ()
        assert restored_profile.ingestion_provenance is None

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        assert WeatherSeries.model_validate(raw_weather).schema_version == legacy_version

    # Reject unknown schema version and extra fields
    with pytest.raises(ValidationError):
        IngestionManifestEntry.model_validate(
            {**make_ingestion_manifest_entry().model_dump(), "schema_version": "3.0.0"}
        )
    with pytest.raises(ValidationError):
        IngestionManifestEntry.model_validate(
            {**make_ingestion_manifest_entry().model_dump(), "unexpected": True}
        )


def test_pdf_triage_record_and_summary_validation() -> None:
    record = make_pdf_page_triage_record()
    assert PdfPageTriageRecord.model_validate_json(record.model_dump_json()) == record

    born = make_pdf_page_triage_record(page_number=1, classification="born_digital")
    assert born.mean_ocr_confidence is None
    assert born.min_ocr_confidence is None
    assert born.fallback_reason is None

    # numeric_parse_rate may be None for image-only pages
    scanned = PdfPageTriageRecord(
        page_number=1,
        classification="scanned_image_only",
        text_density_chars=0,
        numeric_parse_rate=None,
        cid_garbage_ratio=0.0,
        diacritic_integrity_ok=True,
        extraction_method="rapidocr_onnx_ppocrv5_latin",
        mean_ocr_confidence=0.95,
        min_ocr_confidence=0.88,
    )
    assert PdfPageTriageRecord.model_validate_json(scanned.model_dump_json()) == scanned

    # Bounds checks on [0.0, 1.0] fields
    with pytest.raises(ValidationError):
        PdfPageTriageRecord.model_validate({**record.model_dump(), "numeric_parse_rate": 1.05})
    with pytest.raises(ValidationError):
        PdfPageTriageRecord.model_validate({**record.model_dump(), "cid_garbage_ratio": -0.01})
    with pytest.raises(ValidationError):
        PdfPageTriageRecord.model_validate({**record.model_dump(), "mean_ocr_confidence": 1.2})
    with pytest.raises(ValidationError):
        PdfPageTriageRecord.model_validate({**record.model_dump(), "min_ocr_confidence": -0.1})
    with pytest.raises(ValidationError):
        PdfPageTriageRecord.model_validate({**record.model_dump(), "cid_garbage_ratio": True})
    with pytest.raises(ValidationError, match="min_ocr_confidence"):
        PdfPageTriageRecord.model_validate(
            {**record.model_dump(), "mean_ocr_confidence": 0.85, "min_ocr_confidence": 0.92}
        )

    # PdfTriageSummary round-trip & page_number validation
    summary = make_pdf_triage_summary()
    assert PdfTriageSummary.model_validate_json(summary.model_dump_json()) == summary

    with pytest.raises(ValidationError, match="page_number"):
        PdfTriageSummary(
            page_count=1,
            pages=(make_pdf_page_triage_record(page_number=2),),
        )


def test_invoice_checksum_and_forensic_warning_validation() -> None:
    checksum = make_invoice_checksum_summary(failed_count=2)
    assert checksum.needs_human_review is True
    assert InvoiceChecksumSummary.model_validate_json(checksum.model_dump_json()) == checksum

    default_checksum = InvoiceChecksumSummary()
    assert default_checksum.checked_count == 0
    assert default_checksum.tolerance_pct == 0.5
    assert default_checksum.needs_human_review is False

    with pytest.raises(ValidationError, match="checked_count"):
        InvoiceChecksumSummary(checked_count=2, passed_count=2, failed_count=1)

    warning = make_forensic_warning()
    restored = ForensicWarning.model_validate_json(warning.model_dump_json())
    assert restored == warning
    assert restored.metrics["billing_days"] == 60.0
    assert restored.metrics["within_caltrack_ceiling"] is True
    assert restored.metrics["unit"] == "days"

    # Single-day period is allowed (period_end == period_start)
    single_day = ForensicWarning(
        code="DST_FALL_MISSING_FOLD_HOUR",
        severity="warning",
        message="Fall-back DST date had 24 hours instead of 25.",
        period_start=date(2025, 11, 2),
        period_end=date(2025, 11, 2),
        metrics={"observed_hours": 24, "expected_hours": 25},
    )
    assert ForensicWarning.model_validate_json(single_day.model_dump_json()) == single_day

    with pytest.raises(ValidationError, match="period_end"):
        ForensicWarning(
            code="BAD_SPAN",
            severity="error",
            message="Reversed dates.",
            period_start=date(2025, 6, 1),
            period_end=date(2025, 5, 1),
        )

    # Non-finite or empty metrics rejected
    with pytest.raises(ValidationError):
        ForensicWarning(
            code="NAN_METRIC",
            severity="info",
            message="Bad float.",
            metrics={"ratio": float("nan")},
        )
    with pytest.raises(ValidationError):
        ForensicWarning(
            code="EMPTY_STR_METRIC",
            severity="info",
            message="Empty string.",
            metrics={"note": "   "},
        )


def test_ingestion_lineage_manifest_and_meter_profile_extension() -> None:
    source = make_ingestion_source_provenance()
    assert IngestionSourceProvenance.model_validate_json(source.model_dump_json()) == source

    with pytest.raises(ValidationError):
        IngestionSourceProvenance.model_validate({**source.model_dump(), "format": "docx"})

    cleaned = make_ingestion_cleaned_artifact()
    assert IngestionCleanedArtifact.model_validate_json(cleaned.model_dump_json()) == cleaned
    assert cleaned.granularity == Granularity.MONTHLY
    assert cleaned.fuel_type == FuelType.ELECTRICITY
    assert cleaned.unit == EnergyUnit.KWH

    reconciliation = make_ingestion_reconciliation_summary()
    assert (
        IngestionReconciliationSummary.model_validate_json(reconciliation.model_dump_json())
        == reconciliation
    )

    manifest_entry = make_ingestion_manifest_entry(cache_hit=True)
    assert manifest_entry.schema_version == "2.8.1"
    assert manifest_entry.cache_hit is True
    assert (
        IngestionManifestEntry.model_validate_json(manifest_entry.model_dump_json())
        == manifest_entry
    )

    # Naive timestamp rejected
    with pytest.raises(ValidationError):
        IngestionManifestEntry.model_validate(
            {
                **manifest_entry.model_dump(),
                "ingested_at_utc": datetime(2026, 12, 30, 18, 30),  # noqa: DTZ001
            }
        )

    # Additive fields on MeterProfile
    enriched_profile = make_meter_profile().model_copy(
        update={
            "pdf_triage": make_pdf_triage_summary(),
            "forensic_warnings": (make_forensic_warning(),),
            "ingestion_provenance": manifest_entry,
        }
    )
    restored_profile = MeterProfile.model_validate_json(enriched_profile.model_dump_json())
    assert restored_profile.pdf_triage == make_pdf_triage_summary()
    assert restored_profile.forensic_warnings == (make_forensic_warning(),)
    assert restored_profile.ingestion_provenance == manifest_entry


def test_ingest_raw_document_tool_contracts() -> None:
    tool_in = IngestRawDocumentInput(
        file_path="raw/HydroQC_Facture_2025.pdf",
        column_hints={"timestamp": "Période", "value": "Consommation (kWh)"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="whole_building",
        source_timezone="America/Montreal",
        country_code="CA",
        region_code="CA-QC",
        weather_series=make_weather_series(),
        companion_value_columns=("peak_kw",),
        force_reingest=True,
        min_required_days=365,
    )
    assert IngestRawDocumentInput.model_validate_json(tool_in.model_dump_json()) == tool_in

    # Minimal defaults
    minimal_in = IngestRawDocumentInput(file_path="raw/bills.csv")
    assert minimal_in.column_hints == {}
    assert minimal_in.meter_scope == "whole_building"
    assert minimal_in.companion_value_columns == ()
    assert minimal_in.force_reingest is False
    assert minimal_in.min_required_days == 365

    with pytest.raises(ValidationError):
        IngestRawDocumentInput(file_path="raw/bills.csv", min_required_days=0)
    with pytest.raises(ValidationError):
        IngestRawDocumentInput.model_validate({"file_path": "raw/bills.csv", "extra_key": 1})

    entry = make_ingestion_manifest_entry()
    tool_out = IngestRawDocumentOutput(
        status=ToolStatus.OK,
        cache_hit=False,
        cleaned_file_path=entry.cleaned.rel_path,
        opaque_handle=entry.opaque_handle,
        source_sha256=entry.source.sha256,
        cleaned_sha256=entry.cleaned.sha256,
        manifest_rel_path="logs/ingestion_manifest.json",
        manifest_entry=entry,
        profile=make_meter_profile(),
    )
    assert tool_out.schema_version == "2.8.1"
    assert IngestRawDocumentOutput.model_validate_json(tool_out.model_dump_json()) == tool_out

    # Error envelope valid
    err_out = IngestRawDocumentOutput(
        status=ToolStatus.ERROR,
        error_message="Offline OCR model weights failed SHA-256 verification.",
    )
    assert IngestRawDocumentOutput.model_validate_json(err_out.model_dump_json()) == err_out

    # Insufficient data envelope with partial/profiled artifact valid
    insuff_out = IngestRawDocumentOutput(
        status=ToolStatus.INSUFFICIENT_DATA,
        cleaned_file_path=entry.cleaned.rel_path,
        opaque_handle=entry.opaque_handle,
        source_sha256=entry.source.sha256,
        cleaned_sha256=entry.cleaned.sha256,
        manifest_rel_path="logs/ingestion_manifest.json",
        manifest_entry=entry,
        profile=make_meter_profile(),
    )
    assert (
        IngestRawDocumentOutput.model_validate_json(insuff_out.model_dump_json()) == insuff_out
    )

    # Validation guards on output envelope
    with pytest.raises(ValidationError, match="manifest_entry"):
        IngestRawDocumentOutput(status=ToolStatus.OK)
    with pytest.raises(ValidationError, match="cleaned_file_path"):
        IngestRawDocumentOutput(status=ToolStatus.OK, manifest_entry=entry)
    with pytest.raises(ValidationError, match="error_message"):
        IngestRawDocumentOutput(status=ToolStatus.ERROR)
    with pytest.raises(ValidationError):
        IngestRawDocumentOutput.model_validate(
            {**tool_out.model_dump(), "manifest_rel_path": "../escape.json"}
        )

    # Frozen immutability check
    with pytest.raises(ValidationError):
        entry.ingested_at_utc = datetime(2027, 1, 1, tzinfo=UTC)  # type: ignore[misc]
