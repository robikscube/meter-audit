"""Frozen reporting and automated number-grounding contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AuditBundleFormat,
    AuditBundleLayout,
    AwareDatetime,
    ComparisonAlignmentMode,
    ContractModel,
    FiniteFloat,
    LocaleCode,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
    ProgramProfileId,
    SchemaVersion,
    Sha256Hex,
    StrictNonEmptyStr,
    TemperatureC,
    YearMonthStr,
    validate_strictly_increasing_timestamps,
)
from contracts.meter import DateGap, MeterProfile, ZeroDropoutClassification, ZeroDropoutSpan
from contracts.mv import (
    DualFuelAccountResult,
    GoodnessOfFitResult,
    ManualNraEntry,
    NreDetectionResult,
    SavingsResult,
    SlopeBreakDiagnostic,
)
from contracts.weather import PeriodWeatherSummary, WeatherComparisonSummary

EXPLORATORY_COMPARISON_DISCLAIMER = (
    "UNNORMALIZED RAW COMPARISON — WEATHER NOT ADJUSTED; NOT VERIFIED SAVINGS"
)


class ReportBrandingConfig(ContractModel):
    """Optional white-label branding configuration for executive reports."""

    firm_name: StrictNonEmptyStr
    logo_ref: StrictNonEmptyStr | None = None
    auditor_name: StrictNonEmptyStr | None = None
    auditor_contact: StrictNonEmptyStr | None = None
    accent_color_hex: StrictNonEmptyStr | None = None


class ComplianceChecklistItem(ContractModel):
    """Single ISO 50015 / IPMVP Option C / ASHRAE G14 audit checklist verification item."""

    standard: Literal["ISO_50015", "IPMVP_Option_C", "ASHRAE_G14"]
    requirement_id: StrictNonEmptyStr
    requirement_label: StrictNonEmptyStr
    status: Literal["pass", "fail", "warning", "not_applicable"]
    evidence: StrictNonEmptyStr


StaticFactorStatus = Literal["no", "yes", "unknown"]


class StaticFactorResponse(ContractModel):
    """Single engineering response for one pre-retrofit utility disqualifier dimension."""

    status: StaticFactorStatus
    notes: str = ""


class StaticFactorChecklist(ContractModel):
    """Pre-retrofit static factor & utility disqualifier checklist persisted to `/logs/`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    checklist_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    program_profile: ProgramProfileId = "ashrae_14_2023"
    recorded_at: AwareDatetime
    upcoming_24mo_renovations: StaticFactorResponse
    occupancy_or_shift_changes: StaticFactorResponse
    planned_solar_pv_or_ev: StaticFactorResponse
    fuel_switching_boundaries: StaticFactorResponse
    pos_rebate_clawback_conflicts: StaticFactorResponse
    disqualifier_risk_detected: StrictBool
    summary_note: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_disqualifier_flag(self) -> StaticFactorChecklist:
        responses = (
            self.upcoming_24mo_renovations,
            self.occupancy_or_shift_changes,
            self.planned_solar_pv_or_ev,
            self.fuel_switching_boundaries,
            self.pos_rebate_clawback_conflicts,
        )
        expected_risk = any(resp.status == "yes" for resp in responses)
        if self.disqualifier_risk_detected != expected_risk:
            raise ValueError(
                f"disqualifier_risk_detected ({self.disqualifier_risk_detected}) must equal "
                f"whether any checklist dimension has status='yes' ({expected_risk})."
            )
        return self


class AuditEvidenceFileHash(ContractModel):
    """SHA-256 digest record for one artifact inside an immutable audit evidence bundle."""

    artifact_role: StrictNonEmptyStr
    relative_path: StrictNonEmptyStr
    sha256: Sha256Hex
    size_bytes: NonNegativeInt


class AuditEvidenceManifest(ContractModel):
    """Immutable SHA-256 manifest guaranteeing reproducible M&V evidence verification."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    bundle_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    generated_at: AwareDatetime
    opendsm_version: StrictNonEmptyStr
    baseline_model_id: StrictNonEmptyStr
    locale: LocaleCode = "en"
    entries: tuple[AuditEvidenceFileHash, ...] = Field(min_length=1)
    manifest_sha256: Sha256Hex | None = None
    tool_version: StrictNonEmptyStr | None = None
    runtime_versions: dict[str, StrictNonEmptyStr] = Field(default_factory=dict)
    bundle_layout: AuditBundleLayout = "v2_1_flat"


class AuditBundleExportResult(ContractModel):
    """Result record returned after exporting a deterministic audit evidence bundle."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    bundle_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    bundle_format: AuditBundleFormat
    bundle_path: StrictNonEmptyStr
    bundle_sha256: Sha256Hex | None = None
    manifest: AuditEvidenceManifest
    file_count: PositiveInt

    @model_validator(mode="after")
    def _validate_export_result(self) -> AuditBundleExportResult:
        if self.file_count != len(self.manifest.entries):
            raise ValueError(
                f"file_count ({self.file_count}) must equal len(manifest.entries) "
                f"({len(self.manifest.entries)})."
            )
        if self.bundle_format == "zip" and self.bundle_sha256 is None:
            raise ValueError("bundle_sha256 is required when bundle_format is 'zip'.")
        return self


class AuditBundleVerificationResult(ContractModel):
    """Offline SHA-256 integrity and number-grounding verification outcome."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    bundle_path: StrictNonEmptyStr
    verified: StrictBool
    manifest_valid: StrictBool
    digests_valid: StrictBool
    grounding_valid: StrictBool
    checked_file_count: NonNegativeInt
    mismatched_paths: tuple[StrictNonEmptyStr, ...] = ()
    missing_paths: tuple[StrictNonEmptyStr, ...] = ()
    unexpected_paths: tuple[StrictNonEmptyStr, ...] = ()
    grounding_errors: tuple[StrictNonEmptyStr, ...] = ()
    errors: tuple[StrictNonEmptyStr, ...] = ()
    manifest: AuditEvidenceManifest | None = None

    @model_validator(mode="after")
    def _validate_verified_flag(self) -> AuditBundleVerificationResult:
        expected_verified = (
            self.manifest_valid
            and self.digests_valid
            and self.grounding_valid
            and not self.mismatched_paths
            and not self.missing_paths
            and not self.unexpected_paths
            and not self.grounding_errors
            and not self.errors
        )
        if self.verified != expected_verified:
            raise ValueError(
                f"verified ({self.verified}) must equal combined integrity outcome "
                f"({expected_verified})."
            )
        return self


class GroundedMetricClaim(ContractModel):
    """Links a single numeric claim in the narrative back to deterministic M&V JSON."""

    claim_id: StrictNonEmptyStr
    source_tool: Literal["evaluate_fit", "calculate_savings", "calculate_dual_fuel_savings"]
    source_field: StrictNonEmptyStr
    expected_value: FiniteFloat
    rendered_text: StrictNonEmptyStr
    verified: StrictBool


class ChartArtifact(ContractModel):
    """Deterministic chart asset referenced by the executive or exploratory report."""

    chart_type: Literal[
        "actual_vs_counterfactual",
        "exploratory_raw_trend",
        "exploratory_pre_post_comparison",
        "energy_vs_temperature_scatter",
        "nre_residuals",
    ]
    file_path: StrictNonEmptyStr
    mime_type: Literal["image/png", "image/svg+xml"]
    caption: StrictNonEmptyStr


class EnergyTempPoint(ContractModel):
    """Single Energy-vs-Temperature scatter observation for Pre or Post comparison."""

    period: Literal["pre", "post"]
    timestamp: AwareDatetime
    observed_value: NonNegativeFloat | None
    temperature_c: TemperatureC | None = None
    counterfactual_value: FiniteFloat | None = None

    @model_validator(mode="after")
    def _validate_period_counterfactual(self) -> EnergyTempPoint:
        if self.period == "pre" and self.counterfactual_value is not None:
            raise ValueError("counterfactual_value must be None when period is 'pre'.")
        return self


class CalendarAlignedPoint(ContractModel):
    """Single Pre-vs-Post aligned comparison point keyed by calendar month-day or elapsed day."""

    alignment_key: StrictNonEmptyStr
    pre_observed_value: NonNegativeFloat | None = None
    post_observed_value: NonNegativeFloat | None = None
    post_counterfactual_value: FiniteFloat | None = None
    pre_temperature_c: TemperatureC | None = None
    post_temperature_c: TemperatureC | None = None


class ExploratoryDataPoint(ContractModel):
    """Single raw observed reading paired with optional outdoor temperature (non-audit)."""

    timestamp: AwareDatetime
    observed_value: NonNegativeFloat | None
    temperature_c: TemperatureC | None = None
    zero_classification: ZeroDropoutClassification | None = None


class ExploratoryTrendPayload(ContractModel):
    """Structurally separate non-audit trend payload for insufficient baseline data.

    Contains ONLY raw observed consumption, outdoor air temperature, missing-month
    bands, date gaps, and remediation guidance. Contains ZERO savings, counterfactual,
    cost, carbon, or baseline regression fields (enforced by ``extra='forbid'``).
    """

    schema_version: SchemaVersion = SCHEMA_VERSION
    payload_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    generated_at: AwareDatetime
    audit_status: Literal["NOT_AUDIT_READY"] = "NOT_AUDIT_READY"
    warning_banner: Literal["NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"] = (
        "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    )
    export_certified_report_allowed: Literal[False] = False
    meter_profile: MeterProfile
    raw_points: tuple[ExploratoryDataPoint, ...] = Field(min_length=1)
    missing_month_bands: tuple[YearMonthStr, ...] = ()
    date_gaps: tuple[DateGap, ...] = ()
    zero_dropout_spans: tuple[ZeroDropoutSpan, ...] = ()
    post_meter_profile: MeterProfile | None = None
    post_raw_points: tuple[ExploratoryDataPoint, ...] = ()
    post_missing_month_bands: tuple[YearMonthStr, ...] = ()
    post_date_gaps: tuple[DateGap, ...] = ()
    post_zero_dropout_spans: tuple[ZeroDropoutSpan, ...] = ()
    pre_weather_summary: PeriodWeatherSummary | None = None
    post_weather_summary: PeriodWeatherSummary | None = None
    weather_comparison: WeatherComparisonSummary | None = None
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day"
    comparison_disclaimer: (
        Literal["UNNORMALIZED RAW COMPARISON — WEATHER NOT ADJUSTED; NOT VERIFIED SAVINGS"] | None
    ) = None
    remediation_summary: StrictNonEmptyStr
    chart: ChartArtifact | None = None

    @model_validator(mode="after")
    def _validate_exploratory(self) -> ExploratoryTrendPayload:
        if self.meter_profile.sufficiency.passed:
            raise ValueError(
                "ExploratoryTrendPayload is only valid when meter_profile.sufficiency.passed "
                "is False."
            )
        validate_strictly_increasing_timestamps(
            [pt.timestamp for pt in self.raw_points],
            label="ExploratoryTrendPayload",
        )
        for idx in range(1, len(self.missing_month_bands)):
            prev_m = self.missing_month_bands[idx - 1]
            curr_m = self.missing_month_bands[idx]
            if curr_m <= prev_m:
                raise ValueError(
                    "missing_month_bands must be strictly sorted and unique "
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
        has_post = self.post_meter_profile is not None or len(self.post_raw_points) > 0
        if has_post and self.comparison_disclaimer != EXPLORATORY_COMPARISON_DISCLAIMER:
            raise ValueError(
                "comparison_disclaimer must be set to "
                f"'{EXPLORATORY_COMPARISON_DISCLAIMER}' when post data is populated."
            )
        if self.post_raw_points:
            validate_strictly_increasing_timestamps(
                [pt.timestamp for pt in self.post_raw_points],
                label="ExploratoryTrendPayload.post_raw_points",
            )
        for idx in range(1, len(self.post_missing_month_bands)):
            prev_pm = self.post_missing_month_bands[idx - 1]
            curr_pm = self.post_missing_month_bands[idx]
            if curr_pm <= prev_pm:
                raise ValueError(
                    "post_missing_month_bands must be strictly sorted and unique "
                    f"(found '{curr_pm}' after '{prev_pm}')."
                )
        for idx in range(1, len(self.post_date_gaps)):
            prev_pgap = self.post_date_gaps[idx - 1]
            curr_pgap = self.post_date_gaps[idx]
            if curr_pgap.gap_start <= prev_pgap.gap_end:
                raise ValueError(
                    "post_date_gaps must be strictly sorted and non-overlapping "
                    f"(gap starting {curr_pgap.gap_start} overlaps/precedes {prev_pgap.gap_end})."
                )
        if self.chart is not None and self.chart.chart_type not in {
            "exploratory_raw_trend",
            "exploratory_pre_post_comparison",
        }:
            raise ValueError(
                "ExploratoryTrendPayload.chart.chart_type must be 'exploratory_raw_trend' "
                "or 'exploratory_pre_post_comparison'."
            )
        return self


class AuditComparisonPayload(ContractModel):
    """Audit-ready Pre-vs-Post retrofit comparison payload backed by verified OpenDSM output."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    comparison_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    generated_at: AwareDatetime
    audit_status: Literal["AUDIT_READY"] = "AUDIT_READY"
    baseline_profile: MeterProfile
    reporting_profile: MeterProfile
    pre_weather_summary: PeriodWeatherSummary
    post_weather_summary: PeriodWeatherSummary
    weather_comparison: WeatherComparisonSummary
    goodness_of_fit: GoodnessOfFitResult
    savings: SavingsResult
    nre_result: NreDetectionResult | None = None
    dual_fuel_summary: DualFuelAccountResult | None = None
    reporting_span_days: PositiveInt
    is_partial_reporting_period: StrictBool
    partial_reporting_note: StrictNonEmptyStr | None = None
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day"
    energy_vs_temp_points: tuple[EnergyTempPoint, ...] = ()
    calendar_aligned_series: tuple[CalendarAlignedPoint, ...] = ()

    @model_validator(mode="after")
    def _validate_comparison(self) -> AuditComparisonPayload:
        if not self.baseline_profile.sufficiency.passed:
            raise ValueError(
                "AuditComparisonPayload requires baseline_profile.sufficiency.passed to be True."
            )
        if self.goodness_of_fit.baseline_model_id != self.savings.baseline_model_id:
            raise ValueError(
                "goodness_of_fit.baseline_model_id must match savings.baseline_model_id."
            )
        if self.is_partial_reporting_period and self.partial_reporting_note is None:
            raise ValueError(
                "partial_reporting_note is required when is_partial_reporting_period is True."
            )
        return self


class ExecutiveReportPayload(ContractModel):
    """Complete 1-page executive M&V report payload with grounding verification."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    report_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    generated_at: AwareDatetime
    locale: LocaleCode = "en"
    branding: ReportBrandingConfig | None = None
    meter_profile: MeterProfile
    goodness_of_fit: GoodnessOfFitResult
    savings: SavingsResult
    dual_fuel_summary: DualFuelAccountResult | None = None
    manual_nra_entries: tuple[ManualNraEntry, ...] = ()
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None
    compliance_checklist: tuple[ComplianceChecklistItem, ...] = ()
    static_factor_checklist: StaticFactorChecklist | None = None
    charts: tuple[ChartArtifact, ...] = ()
    markdown_report: StrictNonEmptyStr
    html_report: StrictNonEmptyStr
    grounded_claims: tuple[GroundedMetricClaim, ...] = Field(min_length=1)
    grounding_passed: StrictBool

    @model_validator(mode="after")
    def _validate_report(self) -> ExecutiveReportPayload:
        if self.goodness_of_fit.baseline_model_id != self.savings.baseline_model_id:
            raise ValueError(
                "goodness_of_fit.baseline_model_id must match savings.baseline_model_id."
            )
        if self.grounding_passed and not all(claim.verified for claim in self.grounded_claims):
            raise ValueError("grounding_passed cannot be True when any claim has verified=False.")
        return self
