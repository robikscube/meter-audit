"""Frozen reporting and automated number-grounding contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    FiniteFloat,
    SchemaVersion,
    StrictNonEmptyStr,
)
from contracts.meter import MeterProfile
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
    """Deterministic chart asset referenced by the executive report."""

    chart_type: Literal["actual_vs_counterfactual"]
    file_path: StrictNonEmptyStr
    mime_type: Literal["image/png", "image/svg+xml"]
    caption: StrictNonEmptyStr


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
