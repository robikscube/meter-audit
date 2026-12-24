"""Frozen reporting and automated number-grounding contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    FiniteFloat,
    NonNegativeFloat,
    SchemaVersion,
    StrictNonEmptyStr,
    TemperatureC,
    YearMonthStr,
    validate_strictly_increasing_timestamps,
)
from contracts.meter import DateGap, MeterProfile
from contracts.mv import GoodnessOfFitResult, SavingsResult


class GroundedMetricClaim(ContractModel):
    """Links a single numeric claim in the narrative back to deterministic M&V JSON."""

    claim_id: StrictNonEmptyStr
    source_tool: Literal["evaluate_fit", "calculate_savings"]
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
    meter_profile: MeterProfile
    goodness_of_fit: GoodnessOfFitResult
    savings: SavingsResult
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
