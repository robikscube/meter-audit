"""Frozen meter ingestion and time-series contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    DataSufficiencyStatus,
    EnergyUnit,
    FiniteFloat,
    FuelType,
    Granularity,
    MeterScope,
    NonNegativeFloat,
    NonNegativeInt,
    PercentageFloat,
    PositiveFloat,
    PositiveInt,
    SchemaVersion,
    StrictDate,
    StrictNonEmptyStr,
    UnitIntervalFloat,
    YearMonthStr,
    validate_strictly_increasing_timestamps,
)

ZeroDropoutClassification = Literal[
    "meter_dropout_zero_filled",
    "suspected_meter_dropout",
    "valid_seasonal_zero",
]
DateGapReason = Literal[
    "explicit_missing",
    "zero_electricity_to_null",
    "meter_dropout_zero_filled",
    "suspected_meter_dropout",
]
PdfPageTriageClassification = Literal[
    "born_digital",
    "scanned_image_only",
    "garbled_text_layer",
    "born_digital_no_rows_fallback",
]
InvoiceChecksumStatus = Literal["passed", "failed", "not_applicable"]
ForensicWarningSeverity = Literal["info", "warning", "error"]


class PdfPageTriageRecord(ContractModel):
    """Per-page deterministic PDF triage classification and OCR quality metrics."""

    page_number: PositiveInt
    classification: PdfPageTriageClassification
    text_density_chars: NonNegativeInt
    numeric_parse_rate: UnitIntervalFloat | None = None
    cid_garbage_ratio: UnitIntervalFloat
    diacritic_integrity_ok: StrictBool
    extraction_method: StrictNonEmptyStr
    mean_ocr_confidence: UnitIntervalFloat | None = None
    min_ocr_confidence: UnitIntervalFloat | None = None
    fallback_reason: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_ocr_confidences(self) -> PdfPageTriageRecord:
        if (
            self.min_ocr_confidence is not None
            and self.mean_ocr_confidence is not None
            and self.min_ocr_confidence > self.mean_ocr_confidence + 1e-9
        ):
            raise ValueError(
                f"min_ocr_confidence ({self.min_ocr_confidence}) cannot exceed "
                f"mean_ocr_confidence ({self.mean_ocr_confidence})."
            )
        return self


class PdfTriageSummary(ContractModel):
    """Aggregate per-document PDF triage and offline OCR execution metadata."""

    page_count: PositiveInt
    pages: tuple[PdfPageTriageRecord, ...]
    ocr_engine: StrictNonEmptyStr | None = None
    ocr_model_bundle_sha256: StrictNonEmptyStr | None = None
    offline_verified: StrictBool = True

    @model_validator(mode="after")
    def _validate_page_numbers(self) -> PdfTriageSummary:
        for page in self.pages:
            if page.page_number > self.page_count:
                raise ValueError(
                    f"Page record page_number ({page.page_number}) exceeds "
                    f"page_count ({self.page_count})."
                )
        return self


class InvoiceChecksumSummary(ContractModel):
    """Deterministic invoice line-item and meter-read subtotal reconciliation counts."""

    checked_count: NonNegativeInt = 0
    passed_count: NonNegativeInt = 0
    failed_count: NonNegativeInt = 0
    tolerance_pct: NonNegativeFloat = 0.5
    needs_human_review: StrictBool = False

    @model_validator(mode="after")
    def _validate_counts(self) -> InvoiceChecksumSummary:
        if self.passed_count + self.failed_count > self.checked_count:
            raise ValueError(
                f"passed_count ({self.passed_count}) + failed_count ({self.failed_count}) "
                f"cannot exceed checked_count ({self.checked_count})."
            )
        return self


class ForensicWarning(ContractModel):
    """Deterministic pre-flight forensic warning emitted during raw ingestion."""

    code: StrictNonEmptyStr
    severity: ForensicWarningSeverity
    message: StrictNonEmptyStr
    row_indices: tuple[NonNegativeInt, ...] = ()
    period_start: StrictDate | None = None
    period_end: StrictDate | None = None
    metrics: dict[str, FiniteFloat | StrictNonEmptyStr | StrictBool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_period(self) -> ForensicWarning:
        if (
            self.period_start is not None
            and self.period_end is not None
            and self.period_end < self.period_start
        ):
            raise ValueError("period_end must be greater than or equal to period_start.")
        return self


class IngestionSourceProvenance(ContractModel):
    """Immutable source file custody metadata under workspace `raw/`."""

    rel_path: StrictNonEmptyStr
    sha256: StrictNonEmptyStr
    size_bytes: NonNegativeInt
    format: Literal["csv", "excel", "pdf", "espi_xml"]
    immutable_verified: StrictBool = True


class IngestionCleanedArtifact(ContractModel):
    """Normalized cleaned CSV artifact metadata written under workspace `cleaned/`."""

    rel_path: StrictNonEmptyStr
    sha256: StrictNonEmptyStr
    row_count: NonNegativeInt
    granularity: Granularity
    fuel_type: FuelType
    unit: EnergyUnit
    source_timezone: StrictNonEmptyStr = "UTC"


class IngestionReconciliationSummary(ContractModel):
    """Deterministic forensic pre-flight reconciliation counters for an ingested file."""

    invoice_checksum: InvoiceChecksumSummary = Field(default_factory=InvoiceChecksumSummary)
    cancel_rebill_pairs_reconciled: NonNegativeInt = 0
    estimated_chains_merged: NonNegativeInt = 0
    off_cycle_short_bills: NonNegativeInt = 0
    extended_monthly_bills: NonNegativeInt = 0
    excessive_span_bills_gt_70d: NonNegativeInt = 0
    dst_anomalies: NonNegativeInt = 0
    ct_or_meter_swap_flags: NonNegativeInt = 0
    solar_net_export_flagged: StrictBool = False
    monotonic_drift_flagged: StrictBool = False
    needs_human_review: StrictBool = False


class IngestionManifestEntry(ContractModel):
    """Local chain-of-custody manifest entry linking immutable `/raw/` to `/cleaned/`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    ingestion_id: StrictNonEmptyStr
    ingested_at_utc: AwareDatetime
    opaque_handle: StrictNonEmptyStr
    cache_hit: StrictBool = False
    source: IngestionSourceProvenance
    cleaned: IngestionCleanedArtifact
    pdf_triage: PdfTriageSummary | None = None
    reconciliation: IngestionReconciliationSummary
    forensic_warnings: tuple[ForensicWarning, ...] = ()


class PiiRedactionSummary(ContractModel):
    """Non-sensitive metadata summarizing deterministic local PII tokenization."""

    redaction_applied: StrictBool = False
    total_redactions: NonNegativeInt = 0
    token_counts: dict[str, NonNegativeInt] = Field(default_factory=dict)
    token_map_rel_path: Literal["logs/pii_token_map.json"] | None = None

    @model_validator(mode="after")
    def _validate_redaction_counts(self) -> PiiRedactionSummary:
        if self.total_redactions > 0 and not self.redaction_applied:
            raise ValueError("redaction_applied must be True when total_redactions > 0.")
        if self.token_counts and sum(self.token_counts.values()) != self.total_redactions:
            raise ValueError(
                f"total_redactions ({self.total_redactions}) must equal "
                f"sum(token_counts.values()) ({sum(self.token_counts.values())})."
            )
        return self


class MeterPoint(ContractModel):
    """Single meter reading interval."""

    timestamp: AwareDatetime
    end_timestamp: AwareDatetime | None = None
    value: NonNegativeFloat | None
    peak_kw: NonNegativeFloat | None = None
    peak_kva: NonNegativeFloat | None = None
    is_estimated: StrictBool = False
    is_outlier: StrictBool = False

    @model_validator(mode="after")
    def _validate_interval(self) -> MeterPoint:
        if self.end_timestamp is not None and self.end_timestamp <= self.timestamp:
            raise ValueError("end_timestamp must be strictly greater than timestamp.")
        return self


class TransformationRecord(ContractModel):
    """Immutable audit-trail entry documenting an ingestion normalization step."""

    step: StrictNonEmptyStr
    description: StrictNonEmptyStr
    source_field: StrictNonEmptyStr | None = None
    target_field: StrictNonEmptyStr | None = None
    conversion_factor: FiniteFloat | None = None
    affected_rows: NonNegativeInt = 0


class ZeroDropoutSpan(ContractModel):
    """Contiguous zero-consumption span with deterministic dropout classification."""

    span_start: StrictDate
    span_end: StrictDate
    zero_days: PositiveInt
    classification: ZeroDropoutClassification
    converted_to_null: StrictBool
    evidence: StrictNonEmptyStr

    @model_validator(mode="after")
    def _validate_span(self) -> ZeroDropoutSpan:
        if self.span_end < self.span_start:
            raise ValueError("span_end must be greater than or equal to span_start.")
        span_days = (self.span_end - self.span_start).days + 1
        if self.zero_days > span_days:
            raise ValueError(
                f"zero_days ({self.zero_days}) cannot exceed calendar span ({span_days})."
            )
        return self


class DateGap(ContractModel):
    """Contiguous missing-data date range within a meter series."""

    gap_start: StrictDate
    gap_end: StrictDate
    missing_days: PositiveInt
    reason: DateGapReason = "explicit_missing"

    @model_validator(mode="after")
    def _validate_gap(self) -> DateGap:
        if self.gap_end < self.gap_start:
            raise ValueError("gap_end must be greater than or equal to gap_start.")
        span_days = (self.gap_end - self.gap_start).days + 1
        if self.missing_days > span_days:
            raise ValueError(
                f"missing_days ({self.missing_days}) cannot exceed calendar span ({span_days})."
            )
        return self


class DataSufficiencyReport(ContractModel):
    """Deterministic data-sufficiency verdict for a meter series."""

    status: DataSufficiencyStatus
    passed: StrictBool
    min_required_days: PositiveInt
    observed_days: NonNegativeInt
    missing_interval_count: NonNegativeInt
    missing_interval_pct: PercentageFloat
    reasons: tuple[StrictNonEmptyStr, ...] = ()
    missing_calendar_months: tuple[YearMonthStr, ...] = ()
    date_gaps: tuple[DateGap, ...] = ()
    zero_dropout_spans: tuple[ZeroDropoutSpan, ...] = ()
    observed_billing_periods: NonNegativeInt | None = None
    min_required_billing_periods: PositiveInt | None = None
    observed_hours: NonNegativeInt | None = None
    min_required_hours: PositiveInt | None = None
    remediation_guidance: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_consistency(self) -> DataSufficiencyReport:
        if self.passed and self.status == DataSufficiencyStatus.FAIL:
            raise ValueError("status cannot be 'fail' when passed is True.")
        if not self.passed:
            if self.status != DataSufficiencyStatus.FAIL:
                raise ValueError("status must be 'fail' when passed is False.")
            if not self.reasons:
                raise ValueError("reasons must be non-empty when passed is False.")
        for idx in range(1, len(self.missing_calendar_months)):
            prev_m = self.missing_calendar_months[idx - 1]
            curr_m = self.missing_calendar_months[idx]
            if curr_m <= prev_m:
                raise ValueError(
                    "missing_calendar_months must be strictly sorted and unique "
                    f"(found '{curr_m}' after '{prev_m}')."
                )
        for idx in range(1, len(self.date_gaps)):
            prev_gap = self.date_gaps[idx - 1]
            curr_gap = self.date_gaps[idx]
            if curr_gap.gap_start <= prev_gap.gap_end:
                raise ValueError(
                    "date_gaps must be strictly sorted and non-overlapping "
                    f"(gap starting {curr_gap.gap_start} overlaps/precedes {prev_gap.gap_end})."
                )
        return self


class MeterSeries(ContractModel):
    """Normalized, timezone-aware meter consumption time series."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    series_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    fuel_type: FuelType
    meter_scope: MeterScope = "whole_building"
    granularity: Granularity
    unit: EnergyUnit
    source_unit: EnergyUnit | None = None
    hhv_factor_kwh_per_unit: PositiveFloat | None = None
    hhv_region: StrictNonEmptyStr | None = None
    source_timezone: StrictNonEmptyStr = "UTC"
    points: tuple[MeterPoint, ...] = Field(min_length=1)
    audit_trail: tuple[TransformationRecord, ...] = ()

    @model_validator(mode="after")
    def _validate_timestamps(self) -> MeterSeries:
        validate_strictly_increasing_timestamps(
            [point.timestamp for point in self.points],
            label="MeterSeries",
        )
        return self


class MeterProfile(ContractModel):
    """Structured inspection summary produced by `profile_meter_file`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    file_path: StrictNonEmptyStr
    detected_columns: tuple[StrictNonEmptyStr, ...] = Field(min_length=1)
    mapped_timestamp_column: StrictNonEmptyStr
    mapped_value_column: StrictNonEmptyStr
    peak_kw_column: StrictNonEmptyStr | None = None
    peak_kva_column: StrictNonEmptyStr | None = None
    detected_peak_kw: NonNegativeFloat | None = None
    detected_peak_kva: NonNegativeFloat | None = None
    meter_scope: MeterScope = "whole_building"
    detected_unit: EnergyUnit
    granularity: Granularity
    date_start: StrictDate
    date_end: StrictDate
    total_intervals: PositiveInt
    missing_interval_count: NonNegativeInt
    outlier_timestamps: tuple[AwareDatetime, ...] = ()
    zero_dropout_spans: tuple[ZeroDropoutSpan, ...] = ()
    sufficiency: DataSufficiencyReport
    audit_trail: tuple[TransformationRecord, ...] = ()
    normalized_series: MeterSeries | None = None
    pii_redaction: PiiRedactionSummary | None = None
    pdf_triage: PdfTriageSummary | None = None
    forensic_warnings: tuple[ForensicWarning, ...] = ()
    ingestion_provenance: IngestionManifestEntry | None = None

    @model_validator(mode="after")
    def _validate_profile(self) -> MeterProfile:
        if self.date_end <= self.date_start:
            raise ValueError("date_end must be strictly greater than date_start.")
        if self.missing_interval_count > self.total_intervals:
            raise ValueError("missing_interval_count cannot exceed total_intervals.")
        if (
            self.normalized_series is not None
            and self.normalized_series.granularity != self.granularity
        ):
            raise ValueError("normalized_series.granularity must match MeterProfile.granularity.")
        return self
