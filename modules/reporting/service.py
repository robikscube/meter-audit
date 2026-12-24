"""High-level stateless orchestration for executive M&V report generation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from contracts import (
    ChartArtifact,
    ExecutiveReportPayload,
    GoodnessOfFitResult,
    MeterProfile,
    SavingsResult,
)
from modules.reporting.charts import generate_actual_vs_counterfactual_chart
from modules.reporting.templates import (
    build_grounded_claims,
    render_html_report,
    render_markdown_report,
)
from modules.reporting.verifier import GroundingVerificationError, verify_report_grounding


def build_executive_report(
    report_id: str,
    site_id: str,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    output_dir: Path | str,
    *,
    generated_at: datetime | None = None,
    chart_format: Literal["png", "svg"] = "png",
    embed_charts_in_html: bool = True,
    markdown_override: str | None = None,
    html_override: str | None = None,
    strict: bool = True,
) -> ExecutiveReportPayload:
    """Generate chart, render 1-page Markdown/HTML report, and verify number grounding."""
    timestamp = generated_at if generated_at is not None else datetime.now(tz=UTC)
    out_dir = Path(output_dir)
    chart_path = out_dir / f"{report_id}_actual_vs_counterfactual.{chart_format}"

    chart = generate_actual_vs_counterfactual_chart(
        savings,
        chart_path,
        site_id=site_id,
        image_format=chart_format,
    )
    charts: tuple[ChartArtifact, ...] = (chart,)

    markdown_report = (
        markdown_override
        if markdown_override is not None
        else render_markdown_report(
            report_id=report_id,
            site_id=site_id,
            generated_at=timestamp,
            meter_profile=meter_profile,
            goodness_of_fit=goodness_of_fit,
            savings=savings,
            charts=charts,
        )
    )
    html_report = (
        html_override
        if html_override is not None
        else render_html_report(
            report_id=report_id,
            site_id=site_id,
            generated_at=timestamp,
            meter_profile=meter_profile,
            goodness_of_fit=goodness_of_fit,
            savings=savings,
            charts=charts,
            embed_charts=embed_charts_in_html,
        )
    )
    claims = build_grounded_claims(goodness_of_fit, savings)

    candidate = ExecutiveReportPayload(
        report_id=report_id,
        site_id=site_id,
        generated_at=timestamp,
        meter_profile=meter_profile,
        goodness_of_fit=goodness_of_fit,
        savings=savings,
        charts=charts,
        markdown_report=markdown_report,
        html_report=html_report,
        grounded_claims=claims,
        grounding_passed=False,
    )

    result = verify_report_grounding(candidate)
    if strict and not result.passed:
        raise GroundingVerificationError(result)

    return candidate.model_copy(
        update={
            "grounded_claims": result.verified_claims,
            "grounding_passed": result.passed,
        }
    )


def process_report_payload(
    payload: ExecutiveReportPayload,
    output_dir: Path | str,
    *,
    regenerate_chart: bool = True,
    rerender_report: bool = False,
    chart_format: Literal["png", "svg"] = "png",
    embed_charts_in_html: bool = True,
    strict: bool = True,
) -> ExecutiveReportPayload:
    """Process an existing ``ExecutiveReportPayload``: chart, optional re-render, verify."""
    out_dir = Path(output_dir)

    if regenerate_chart:
        chart_path = out_dir / f"{payload.report_id}_actual_vs_counterfactual.{chart_format}"
        chart = generate_actual_vs_counterfactual_chart(
            payload.savings,
            chart_path,
            site_id=payload.site_id,
            image_format=chart_format,
        )
        charts: tuple[ChartArtifact, ...] = (chart,)
    else:
        charts = payload.charts

    if rerender_report:
        markdown_report = render_markdown_report(
            report_id=payload.report_id,
            site_id=payload.site_id,
            generated_at=payload.generated_at,
            meter_profile=payload.meter_profile,
            goodness_of_fit=payload.goodness_of_fit,
            savings=payload.savings,
            charts=charts,
        )
        html_report = render_html_report(
            report_id=payload.report_id,
            site_id=payload.site_id,
            generated_at=payload.generated_at,
            meter_profile=payload.meter_profile,
            goodness_of_fit=payload.goodness_of_fit,
            savings=payload.savings,
            charts=charts,
            embed_charts=embed_charts_in_html,
        )
        claims = build_grounded_claims(payload.goodness_of_fit, payload.savings)
    else:
        markdown_report = payload.markdown_report
        html_report = payload.html_report
        claims = payload.grounded_claims

    candidate = payload.model_copy(
        update={
            "charts": charts,
            "markdown_report": markdown_report,
            "html_report": html_report,
            "grounded_claims": claims,
            "grounding_passed": False,
        }
    )

    result = verify_report_grounding(candidate)
    if strict and not result.passed:
        raise GroundingVerificationError(result)

    return candidate.model_copy(
        update={
            "grounded_claims": result.verified_claims,
            "grounding_passed": result.passed,
        }
    )
