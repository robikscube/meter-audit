"""Frozen reporting and automated number-grounding contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    FiniteFloat,
    LocaleCode,
    NonNegativeFloat,
    NonNegativeInt,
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
    SavingsResult,
    SlopeBreakDiagnostic,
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

    chart_type: Literal["actual_vs_counterfactual", "exploratory_raw_trend", "nre_residuals"]
    file_path: StrictNonEmptyStr
    mime_type: Literal["image/png", "image/svg+xml"]
    caption: StrictNonEmptyStr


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
        if self.chart is not None and self.chart.chart_type != "exploratory_raw_trend":
            raise ValueError(
                "ExploratoryTrendPayload.chart.chart_type must be 'exploratory_raw_trend'."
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
