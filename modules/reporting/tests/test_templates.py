"""Unit tests for deterministic Markdown and HTML executive report templates."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from contracts import GoodnessOfFitResult, MeterProfile, SavingsResult
from modules.reporting.charts import generate_actual_vs_counterfactual_chart
from modules.reporting.templates import (
    build_grounded_claims,
    format_currency,
    format_metric_number,
    render_html_report,
    render_markdown_report,
)


def test_format_helpers() -> None:
    assert format_metric_number(3000.0) == "3,000.0"
    assert format_metric_number(569.5) == "569.5"
    assert format_metric_number(18.98) == "18.98"
    assert format_metric_number(-0.8) == "-0.8"
    assert format_metric_number(-0.0) == "0.0"
    assert format_metric_number(12) == "12"
    assert format_metric_number(1250) == "1,250"
    assert format_currency(85.425) == "$85.43"
    assert format_currency(-37.575) == "-$37.58"
    assert format_currency(-0.001) == "$0.00"


def test_render_markdown_and_html_with_embedded_chart(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    chart = generate_actual_vs_counterfactual_chart(
        sample_savings,
        tmp_path / "chart.png",
        site_id="site-syr-01",
    )

    md = render_markdown_report(
        report_id="report-001",
        site_id="site-syr-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        charts=(chart,),
    )
    html_doc = render_html_report(
        report_id="report-001",
        site_id="site-syr-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        charts=(chart,),
        embed_charts=True,
    )

    for claim in build_grounded_claims(sample_goodness_of_fit, sample_savings):
        assert claim.rendered_text in md
        assert claim.rendered_text in html_doc

    assert "ASHRAE Guideline 14: PASS" in md
    assert "Converted Wh to kWh" in md
    assert "data:image/png;base64," in html_doc
    assert "@page" in html_doc


def test_render_without_optional_cost_and_co2(
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    trimmed = sample_savings.model_copy(
        update={
            "rate_per_kwh": None,
            "co2_factor_kg_per_kwh": None,
            "cost_saved": None,
            "co2_saved_kg": None,
        }
    )
    md = render_markdown_report(
        report_id="report-002",
        site_id="site-syr-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=trimmed,
    )
    html_doc = render_html_report(
        report_id="report-002",
        site_id="site-syr-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=trimmed,
    )

    assert "Cost Saved" not in md
    assert "CO2 Avoided" not in md
    assert "None" not in md or "None recorded." in md
    assert "Counterfactual Baseline" in html_doc


def test_render_failing_g14_and_non_significant_savings(
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    failing_goodness_of_fit: GoodnessOfFitResult,
    negative_savings: SavingsResult,
) -> None:
    md = render_markdown_report(
        report_id="report-fail",
        site_id="site-control-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=failing_goodness_of_fit,
        savings=negative_savings,
    )
    html_doc = render_html_report(
        report_id="report-fail",
        site_id="site-control-01",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=failing_goodness_of_fit,
        savings=negative_savings,
    )

    assert "increased relative to the counterfactual baseline" in md
    assert "not statistically significant" in md
    assert "does not pass ASHRAE Guideline 14" in md
    assert "CV(RMSE) exceeds monthly ASHRAE limit." in md
    assert "ASHRAE G14 FAIL" in html_doc
    assert "Not Significant" in html_doc


def test_html_escapes_untrusted_metadata(
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    xss_profile = sample_meter_profile.model_copy(
        update={"file_path": "<img src=x onerror=alert(1)>.csv"}
    )
    html_doc = render_html_report(
        report_id="report-xss",
        site_id="<script>alert(1)</script>",
        generated_at=sample_timestamp,
        meter_profile=xss_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
    )

    assert "<script>alert(1)</script>" not in html_doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_doc
    assert "<img src=x onerror=alert(1)>" not in html_doc
    assert "&lt;img src=x onerror=alert(1)&gt;" in html_doc
