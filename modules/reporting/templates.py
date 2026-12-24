"""Deterministic 1-page Markdown and HTML executive M&V report renderers.

All numeric values are formatted through single-source-of-truth helpers so
``GroundedMetricClaim.rendered_text``, Markdown output, and visible HTML text
stay byte-for-byte consistent.
"""

from __future__ import annotations

import base64
import html
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from contracts import (
    ChartArtifact,
    GoodnessOfFitResult,
    GroundedMetricClaim,
    MeterProfile,
    NreDetectionResult,
    SavingsResult,
)


def format_metric_number(value: int | float) -> str:
    """Format a deterministic integer or float without scientific notation.

    Integers are rendered with thousands separators and no decimal suffix.
    Floats preserve exact decimal precision from JSON (normalizing trailing
    zeros down to at least one decimal place for whole-valued floats).
    """
    if isinstance(value, bool):
        raise TypeError("Booleans are not valid metric numbers.")
    if isinstance(value, int):
        return f"{value:,}"
    dec = Decimal(str(value)).normalize()
    if dec == 0:
        return "0.0"
    plain = format(dec, "f")
    if "." not in plain:
        return f"{int(plain):,}.0"
    neg = plain.startswith("-")
    unsigned = plain[1:] if neg else plain
    int_part, frac_part = unsigned.split(".", maxsplit=1)
    return f"{'-' if neg else ''}{int(int_part):,}.{frac_part}"


def format_currency(value: float) -> str:
    """Format a dollar value rounded half-up to 2 decimal places."""
    if isinstance(value, bool):
        raise TypeError("Booleans are not valid currency values.")
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if quantized == 0:
        return "$0.00"
    if quantized < 0:
        return f"-${abs(quantized):,.2f}"
    return f"${quantized:,.2f}"


def _format_confidence_pct(confidence_level: float) -> str:
    return f"{format_metric_number(round(confidence_level * 100.0, 6))}%"


def build_grounded_claims(
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
) -> tuple[GroundedMetricClaim, ...]:
    """Construct deterministic ``GroundedMetricClaim`` records for report auditing."""
    unit = savings.unit.value
    raw_claims: list[tuple[str, str, float, str]] = [
        (
            "calculate_savings",
            "counterfactual_kwh",
            savings.counterfactual_kwh,
            f"{format_metric_number(savings.counterfactual_kwh)} {unit}",
        ),
        (
            "calculate_savings",
            "actual_kwh",
            savings.actual_kwh,
            f"{format_metric_number(savings.actual_kwh)} {unit}",
        ),
        (
            "calculate_savings",
            "avoided_kwh",
            savings.avoided_kwh,
            f"{format_metric_number(savings.avoided_kwh)} {unit}",
        ),
        (
            "calculate_savings",
            "savings_pct",
            savings.savings_pct,
            f"{format_metric_number(savings.savings_pct)}%",
        ),
        (
            "calculate_savings",
            "uncertainty_pct",
            savings.uncertainty_pct,
            f"±{format_metric_number(savings.uncertainty_pct)}%",
        ),
    ]

    if savings.rate_per_kwh is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "rate_per_kwh",
                savings.rate_per_kwh,
                f"${format_metric_number(savings.rate_per_kwh)}/{unit}",
            )
        )
    if savings.cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "cost_saved",
                savings.cost_saved,
                format_currency(savings.cost_saved),
            )
        )
    if savings.energy_cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "energy_cost_saved",
                savings.energy_cost_saved,
                format_currency(savings.energy_cost_saved),
            )
        )
    if savings.demand_cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "demand_cost_saved",
                savings.demand_cost_saved,
                format_currency(savings.demand_cost_saved),
            )
        )
    if savings.co2_factor_kg_per_kwh is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "co2_factor_kg_per_kwh",
                savings.co2_factor_kg_per_kwh,
                f"{format_metric_number(savings.co2_factor_kg_per_kwh)} kg CO2/{unit}",
            )
        )
    if savings.emission_factor_metadata is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "emission_factor_metadata.kg_co2e_per_kwh",
                savings.emission_factor_metadata.kg_co2e_per_kwh,
                (
                    f"{format_metric_number(savings.emission_factor_metadata.kg_co2e_per_kwh)} "
                    f"kg CO2e/{unit}"
                ),
            )
        )
    if savings.co2_saved_kg is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "co2_saved_kg",
                savings.co2_saved_kg,
                f"{format_metric_number(savings.co2_saved_kg)} kg CO2",
            )
        )

    raw_claims.extend(
        [
            (
                "evaluate_fit",
                "cv_rmse",
                goodness_of_fit.cv_rmse,
                f"{format_metric_number(goodness_of_fit.cv_rmse)}%",
            ),
            (
                "evaluate_fit",
                "nmbe",
                goodness_of_fit.nmbe,
                f"{format_metric_number(goodness_of_fit.nmbe)}%",
            ),
            (
                "evaluate_fit",
                "r_squared",
                goodness_of_fit.r_squared,
                format_metric_number(goodness_of_fit.r_squared),
            ),
            (
                "evaluate_fit",
                "n_observations",
                float(goodness_of_fit.n_observations),
                format_metric_number(goodness_of_fit.n_observations),
            ),
            (
                "evaluate_fit",
                "thresholds.max_cv_rmse",
                goodness_of_fit.thresholds.max_cv_rmse,
                f"{format_metric_number(goodness_of_fit.thresholds.max_cv_rmse)}%",
            ),
            (
                "evaluate_fit",
                "thresholds.max_abs_nmbe",
                goodness_of_fit.thresholds.max_abs_nmbe,
                f"{format_metric_number(goodness_of_fit.thresholds.max_abs_nmbe)}%",
            ),
        ]
    )
    if goodness_of_fit.thresholds.min_r_squared is not None:
        raw_claims.append(
            (
                "evaluate_fit",
                "thresholds.min_r_squared",
                goodness_of_fit.thresholds.min_r_squared,
                format_metric_number(goodness_of_fit.thresholds.min_r_squared),
            )
        )

    claims: list[GroundedMetricClaim] = []
    for index, (source_tool, source_field, expected_value, rendered_text) in enumerate(
        raw_claims, start=1
    ):
        tool_literal = "evaluate_fit" if source_tool == "evaluate_fit" else "calculate_savings"
        claims.append(
            GroundedMetricClaim(
                claim_id=f"claim-{index:03d}",
                source_tool=tool_literal,
                source_field=source_field,
                expected_value=expected_value,
                rendered_text=rendered_text,
                verified=True,
            )
        )
    return tuple(claims)


def _executive_bullets(
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
) -> list[str]:
    unit = savings.unit.value
    confidence_str = _format_confidence_pct(savings.confidence_level)
    avoided_str = f"{format_metric_number(savings.avoided_kwh)} {unit}"
    savings_pct_str = f"{format_metric_number(savings.savings_pct)}%"
    uncertainty_str = f"±{format_metric_number(savings.uncertainty_pct)}%"

    if savings.avoided_kwh > 0:
        direction = (
            f"Weather-normalized energy use decreased by {avoided_str} ({savings_pct_str} "
            f"compared with the counterfactual baseline)."
        )
    elif savings.avoided_kwh < 0:
        direction = (
            f"Weather-normalized energy use increased relative to the counterfactual baseline "
            f"(avoided energy: {avoided_str}, or {savings_pct_str})."
        )
    else:
        direction = (
            f"Weather-normalized energy use matched the counterfactual baseline "
            f"(avoided energy: {avoided_str}, {savings_pct_str})."
        )

    if savings.statistically_significant:
        sig_text = (
            f"The verified change is statistically significant with an uncertainty band of "
            f"{uncertainty_str} at the {confidence_str} confidence level."
        )
    else:
        sig_text = (
            f"The observed change is not statistically significant given the {uncertainty_str} "
            f"uncertainty band at the {confidence_str} confidence level."
        )

    if goodness_of_fit.passes_ashrae_g14:
        fit_text = (
            f"The baseline model passes ASHRAE Guideline 14 reliability thresholds "
            f"for {goodness_of_fit.granularity.value} data."
        )
    else:
        fit_text = (
            f"Warning: the baseline model does not pass ASHRAE Guideline 14 reliability thresholds "
            f"for {goodness_of_fit.granularity.value} data; interpret savings cautiously."
        )

    bullets = [direction, sig_text, fit_text]

    if savings.cost_saved is not None and savings.tariff_id is not None:
        parts = [
            f"Estimated utility cost impact under tariff {savings.tariff_id}: "
            f"{format_currency(savings.cost_saved)}"
        ]
        breakdown: list[str] = []
        if savings.energy_cost_saved is not None:
            breakdown.append(f"energy {format_currency(savings.energy_cost_saved)}")
        if savings.demand_cost_saved is not None:
            breakdown.append(f"demand {format_currency(savings.demand_cost_saved)}")
        if breakdown:
            parts.append(f" ({', '.join(breakdown)})")
        bullets.append("".join(parts) + ".")
    elif savings.cost_saved is not None and savings.rate_per_kwh is not None:
        bullets.append(
            f"Estimated utility cost impact: {format_currency(savings.cost_saved)} "
            f"at a flat rate of ${format_metric_number(savings.rate_per_kwh)}/{unit}."
        )
    if savings.co2_saved_kg is not None and savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        bullets.append(
            f"Estimated emissions impact: {format_metric_number(savings.co2_saved_kg)} kg CO2 "
            f"at {format_metric_number(ef.kg_co2e_per_kwh)} kg CO2e/{unit} "
            f"({ef.source} {ef.edition}, region {ef.region_code}, effective {ef.effective_year})."
        )
    elif savings.co2_saved_kg is not None and savings.co2_factor_kg_per_kwh is not None:
        bullets.append(
            f"Estimated emissions impact: {format_metric_number(savings.co2_saved_kg)} kg CO2 "
            f"at {format_metric_number(savings.co2_factor_kg_per_kwh)} kg CO2/{unit}."
        )
    return bullets


def render_markdown_report(
    report_id: str,
    site_id: str,
    generated_at: datetime,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    charts: Sequence[ChartArtifact] = (),
    *,
    nre_result: NreDetectionResult | None = None,
) -> str:
    """Render a deterministic, plain-English single-page Markdown M&V report."""
    unit = savings.unit.value
    confidence_str = _format_confidence_pct(savings.confidence_level)
    g14_badge = "PASS" if goodness_of_fit.passes_ashrae_g14 else "FAIL"
    sig_badge = "Yes" if savings.statistically_significant else "No"

    lines: list[str] = [
        f"# Executive M&V 2.0 Retrofit Savings Report — {site_id}",
        "",
        f"- **Report ID:** {report_id}",
        f"- **Site ID:** {site_id}",
        f"- **Generated At:** {generated_at.isoformat()}",
        f"- **Baseline Model ID:** {savings.baseline_model_id}",
        f"- **Reporting Period:** {savings.reporting_start.isoformat()} to "
        f"{savings.reporting_end.isoformat()}",
        f"- **Granularity / Unit:** {goodness_of_fit.granularity.value} / {unit}",
        "",
        "## Executive Summary",
        "",
    ]

    for bullet in _executive_bullets(goodness_of_fit, savings):
        lines.append(f"- {bullet}")

    lines.extend(
        [
            "",
            "## Headline Savings Summary",
            "",
            "| Metric | Value |",
            "| :--- | :--- |",
            f"| Counterfactual Baseline | "
            f"{format_metric_number(savings.counterfactual_kwh)} {unit} |",
            f"| Actual Consumption | {format_metric_number(savings.actual_kwh)} {unit} |",
            f"| Avoided Energy | {format_metric_number(savings.avoided_kwh)} {unit} |",
            f"| Relative Savings | {format_metric_number(savings.savings_pct)}% |",
            f"| Fractional Uncertainty ({confidence_str} confidence) | "
            f"±{format_metric_number(savings.uncertainty_pct)}% |",
            f"| Statistically Significant | {sig_badge} |",
        ]
    )

    if savings.tariff_id is not None:
        lines.append(f"| Tariff Schedule ID | {savings.tariff_id} |")
    if savings.rate_per_kwh is not None:
        lines.append(f"| Energy Rate | ${format_metric_number(savings.rate_per_kwh)}/{unit} |")
    if savings.energy_cost_saved is not None:
        lines.append(f"| Energy Cost Saved | {format_currency(savings.energy_cost_saved)} |")
    if savings.demand_cost_saved is not None:
        lines.append(f"| Demand Cost Saved | {format_currency(savings.demand_cost_saved)} |")
    if savings.cost_saved is not None:
        lines.append(f"| Cost Saved | {format_currency(savings.cost_saved)} |")
    if savings.co2_factor_kg_per_kwh is not None:
        lines.append(
            f"| CO2 Intensity Factor | "
            f"{format_metric_number(savings.co2_factor_kg_per_kwh)} kg CO2/{unit} |"
        )
    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        lines.append(
            f"| Emission Factor Provenance | {ef.source} {ef.edition} "
            f"({ef.region_code}, {ef.effective_year}): "
            f"{format_metric_number(ef.kg_co2e_per_kwh)} kg CO2e/{unit} |"
        )
    if savings.co2_saved_kg is not None:
        lines.append(f"| CO2 Avoided | {format_metric_number(savings.co2_saved_kg)} kg CO2 |")

    lines.extend(
        [
            "",
            f"## Baseline Model Reliability (ASHRAE Guideline 14: {g14_badge})",
            "",
            "| Metric | Observed | Threshold |",
            "| :--- | :--- | :--- |",
            f"| CV(RMSE) | {format_metric_number(goodness_of_fit.cv_rmse)}% | "
            f"<= {format_metric_number(goodness_of_fit.thresholds.max_cv_rmse)}% |",
            f"| NMBE | {format_metric_number(goodness_of_fit.nmbe)}% | "
            f"abs <= {format_metric_number(goodness_of_fit.thresholds.max_abs_nmbe)}% |",
            f"| R² | {format_metric_number(goodness_of_fit.r_squared)} | "
            + (
                f">= {format_metric_number(goodness_of_fit.thresholds.min_r_squared)} |"
                if goodness_of_fit.thresholds.min_r_squared is not None
                else "Informational |"
            ),
            f"| Observations | {format_metric_number(goodness_of_fit.n_observations)} | "
            f"{goodness_of_fit.granularity.value} |",
        ]
    )

    if goodness_of_fit.diagnostic_flags:
        lines.extend(["", "**Diagnostic Flags:**", ""])
        for flag in goodness_of_fit.diagnostic_flags:
            lines.append(f"- {flag}")

    if charts:
        heading = (
            "## Verification & Diagnostic Charts"
            if len(charts) > 1 or any(c.chart_type != "actual_vs_counterfactual" for c in charts)
            else "## Actual vs. Counterfactual Chart"
        )
        lines.extend(["", heading, ""])
        for chart in charts:
            lines.append(f"![{chart.caption}]({chart.file_path})")
            lines.append("")

    lines.extend(
        [
            "## Period-by-Period Comparison",
            "",
            f"| Period | Counterfactual ({unit}) | Actual ({unit}) "
            f"| Avoided ({unit}) | Avg Temp (°C) |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for row in savings.monthly_comparison:
        temp_str = (
            format_metric_number(row.avg_temperature_c)
            if row.avg_temperature_c is not None
            else "N/A"
        )
        lines.append(
            f"| {row.period_start.strftime('%Y-%m')} "
            f"| {format_metric_number(row.counterfactual_kwh)} "
            f"| {format_metric_number(row.actual_kwh)} "
            f"| {format_metric_number(row.avoided_kwh)} "
            f"| {temp_str} |"
        )

    if nre_result is not None:
        lines.extend(
            [
                "",
                "## Non-Routine Event (NRE) Screening",
                "",
                f"- **Method:** {nre_result.method} "
                f"(penalty: {format_metric_number(nre_result.penalty_value)}, "
                f"min segment size: {format_metric_number(nre_result.min_segment_size)}, "
                f"observations: {format_metric_number(nre_result.n_observations)})",
                f"- **Detected Change Points:** "
                f"{format_metric_number(len(nre_result.change_points))}",
                f"- **Summary:** {nre_result.diagnostic_summary}",
                "- **Audit Note:** Diagnostic screening only; verified savings are not "
                "automatically adjusted.",
            ]
        )
        if nre_result.change_points:
            lines.extend(
                [
                    "",
                    "| Change Date | Segment | Pre Mean | Post Mean "
                    "| Shift | z-score | Severity | Explanation |",
                    "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for cp in nre_result.change_points:
                lines.append(
                    f"| {cp.change_date.isoformat()} "
                    f"| {cp.segment_start.isoformat()} to {cp.segment_end.isoformat()} "
                    f"| {format_metric_number(cp.pre_mean_residual)} "
                    f"| {format_metric_number(cp.post_mean_residual)} "
                    f"| {format_metric_number(cp.mean_shift)} "
                    f"| {format_metric_number(cp.z_score)} "
                    f"| {cp.severity} "
                    f"| {cp.explanation} |"
                )

    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        lines.extend(
            [
                "",
                f"- **Emission Factor Attribution:** {ef.attribution}",
            ]
        )

    sufficiency = meter_profile.sufficiency
    lines.extend(
        [
            "",
            "## Data Quality & Audit Trail",
            "",
            f"- **Source File:** {meter_profile.file_path}",
            f"- **Meter Span:** {meter_profile.date_start.isoformat()} to "
            f"{meter_profile.date_end.isoformat()}",
            f"- **Total Intervals:** {format_metric_number(meter_profile.total_intervals)}",
            f"- **Missing Intervals:** "
            f"{format_metric_number(meter_profile.missing_interval_count)} "
            f"({format_metric_number(sufficiency.missing_interval_pct)}%)",
            f"- **Flagged Outliers:** "
            f"{format_metric_number(len(meter_profile.outlier_timestamps))}",
            f"- **Data Sufficiency:** {sufficiency.status.value.upper()} "
            f"({format_metric_number(sufficiency.observed_days)} observed days / "
            f"{format_metric_number(sufficiency.min_required_days)} required days)",
        ]
    )

    if sufficiency.reasons:
        lines.append("- **Sufficiency Notes:**")
        for reason in sufficiency.reasons:
            lines.append(f"  - {reason}")

    if meter_profile.audit_trail:
        lines.append("- **Ingestion Transformations:**")
        for rec in meter_profile.audit_trail:
            lines.append(
                f"  - {rec.step}: {rec.description} "
                f"(affected rows: {format_metric_number(rec.affected_rows)})"
            )
    else:
        lines.append("- **Ingestion Transformations:** None recorded.")

    lines.append("")
    return "\n".join(lines)


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _chart_img_src(chart: ChartArtifact, embed_charts: bool) -> str:
    if embed_charts:
        chart_path = Path(chart.file_path)
        if chart_path.is_file():
            encoded = base64.b64encode(chart_path.read_bytes()).decode("ascii")
            return f"data:{chart.mime_type};base64,{encoded}"
    return chart.file_path


def render_html_report(
    report_id: str,
    site_id: str,
    generated_at: datetime,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    charts: Sequence[ChartArtifact] = (),
    *,
    embed_charts: bool = True,
    nre_result: NreDetectionResult | None = None,
) -> str:
    """Render a self-contained, XSS-safe, print-ready HTML5 executive M&V report."""
    esc = _esc
    unit = savings.unit.value
    confidence_str = _format_confidence_pct(savings.confidence_level)
    g14_pass = goodness_of_fit.passes_ashrae_g14
    g14_label = "ASHRAE G14 PASS" if g14_pass else "ASHRAE G14 FAIL"
    g14_cls = "pill-pass" if g14_pass else "pill-fail"
    sig_label = (
        "Statistically Significant" if savings.statistically_significant else "Not Significant"
    )
    sig_cls = "pill-pass" if savings.statistically_significant else "pill-warn"

    summary_items = "".join(
        f"<li>{esc(bullet)}</li>" for bullet in _executive_bullets(goodness_of_fit, savings)
    )

    kpi_cards = [
        (
            "Avoided Energy",
            f"{format_metric_number(savings.avoided_kwh)} {unit}",
            f"{format_metric_number(savings.savings_pct)}% vs. baseline",
        ),
        (
            "Uncertainty",
            f"±{format_metric_number(savings.uncertainty_pct)}%",
            f"{confidence_str} confidence",
        ),
        (
            "Baseline CV(RMSE)",
            f"{format_metric_number(goodness_of_fit.cv_rmse)}%",
            f"limit <= {format_metric_number(goodness_of_fit.thresholds.max_cv_rmse)}%",
        ),
    ]
    if savings.cost_saved is not None:
        if savings.tariff_id is not None:
            rate_sub = f"tariff {savings.tariff_id}"
        elif savings.rate_per_kwh is not None:
            rate_sub = f"at ${format_metric_number(savings.rate_per_kwh)}/{unit}"
        else:
            rate_sub = "utility cost impact"
        kpi_cards.append(("Cost Saved", format_currency(savings.cost_saved), rate_sub))
    elif savings.co2_saved_kg is not None:
        factor_sub = (
            f"at {format_metric_number(savings.co2_factor_kg_per_kwh)} kg CO2/{unit}"
            if savings.co2_factor_kg_per_kwh is not None
            else "emissions impact"
        )
        kpi_cards.append(
            ("CO2 Avoided", f"{format_metric_number(savings.co2_saved_kg)} kg CO2", factor_sub)
        )
    else:
        kpi_cards.append(
            (
                "Counterfactual Baseline",
                f"{format_metric_number(savings.counterfactual_kwh)} {unit}",
                f"Actual: {format_metric_number(savings.actual_kwh)} {unit}",
            )
        )

    kpi_html = "".join(
        f'<div class="kpi-card">'
        f'<div class="kpi-label">{esc(label)}</div>'
        f'<div class="kpi-value">{esc(value)}</div>'
        f'<div class="kpi-sub">{esc(sub)}</div>'
        f"</div>"
        for label, value, sub in kpi_cards
    )

    savings_rows = [
        ("Counterfactual Baseline", f"{format_metric_number(savings.counterfactual_kwh)} {unit}"),
        ("Actual Consumption", f"{format_metric_number(savings.actual_kwh)} {unit}"),
        ("Avoided Energy", f"{format_metric_number(savings.avoided_kwh)} {unit}"),
        ("Relative Savings", f"{format_metric_number(savings.savings_pct)}%"),
        (
            f"Fractional Uncertainty ({confidence_str} confidence)",
            f"±{format_metric_number(savings.uncertainty_pct)}%",
        ),
        ("Statistically Significant", "Yes" if savings.statistically_significant else "No"),
    ]
    if savings.tariff_id is not None:
        savings_rows.append(("Tariff Schedule ID", savings.tariff_id))
    if savings.rate_per_kwh is not None:
        savings_rows.append(
            ("Energy Rate", f"${format_metric_number(savings.rate_per_kwh)}/{unit}")
        )
    if savings.energy_cost_saved is not None:
        savings_rows.append(("Energy Cost Saved", format_currency(savings.energy_cost_saved)))
    if savings.demand_cost_saved is not None:
        savings_rows.append(("Demand Cost Saved", format_currency(savings.demand_cost_saved)))
    if savings.cost_saved is not None:
        savings_rows.append(("Cost Saved", format_currency(savings.cost_saved)))
    if savings.co2_factor_kg_per_kwh is not None:
        savings_rows.append(
            (
                "CO2 Intensity Factor",
                f"{format_metric_number(savings.co2_factor_kg_per_kwh)} kg CO2/{unit}",
            )
        )
    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        savings_rows.append(
            (
                "Emission Factor Provenance",
                f"{ef.source} {ef.edition} ({ef.region_code}, {ef.effective_year}): "
                f"{format_metric_number(ef.kg_co2e_per_kwh)} kg CO2e/{unit}",
            )
        )
    if savings.co2_saved_kg is not None:
        savings_rows.append(("CO2 Avoided", f"{format_metric_number(savings.co2_saved_kg)} kg CO2"))
    savings_rows_html = "".join(
        f'<tr><td>{esc(label)}</td><td class="num">{esc(val)}</td></tr>'
        for label, val in savings_rows
    )

    min_r2_text = (
        f">= {format_metric_number(goodness_of_fit.thresholds.min_r_squared)}"
        if goodness_of_fit.thresholds.min_r_squared is not None
        else "Informational"
    )
    fit_rows_html = "".join(
        [
            f"<tr><td>CV(RMSE)</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.cv_rmse))}%</td>'
            f'<td class="num">&lt;= '
            f"{esc(format_metric_number(goodness_of_fit.thresholds.max_cv_rmse))}%</td></tr>",
            f"<tr><td>NMBE</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.nmbe))}%</td>'
            f'<td class="num">abs &lt;= '
            f"{esc(format_metric_number(goodness_of_fit.thresholds.max_abs_nmbe))}%</td></tr>",
            f"<tr><td>R²</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.r_squared))}</td>'
            f'<td class="num">{esc(min_r2_text)}</td></tr>',
            f"<tr><td>Observations</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.n_observations))}</td>'
            f'<td class="num">{esc(goodness_of_fit.granularity.value)}</td></tr>',
        ]
    )

    flags_html = ""
    if goodness_of_fit.diagnostic_flags:
        flag_items = "".join(f"<li>{esc(flag)}</li>" for flag in goodness_of_fit.diagnostic_flags)
        flags_html = (
            f'<div class="callout"><strong>Diagnostic Flags</strong><ul>{flag_items}</ul></div>'
        )

    charts_html = ""
    if charts:
        chart_heading = (
            "Verification &amp; Diagnostic Charts"
            if len(charts) > 1 or any(c.chart_type != "actual_vs_counterfactual" for c in charts)
            else "Actual vs. Counterfactual Chart"
        )
        figures = []
        for chart in charts:
            src = _chart_img_src(chart, embed_charts=embed_charts)
            figures.append(
                f'<figure class="chart-figure">'
                f'<img src="{esc(src)}" alt="{esc(chart.caption)}" />'
                f"<figcaption>{esc(chart.caption)}</figcaption>"
                f"</figure>"
            )
        charts_html = (
            f'<section class="section"><h2>{chart_heading}</h2>'
            + "".join(figures)
            + "</section>"
        )

    monthly_rows_html = "".join(
        "<tr>"
        f"<td>{esc(row.period_start.strftime('%Y-%m'))}</td>"
        f'<td class="num">{esc(format_metric_number(row.counterfactual_kwh))}</td>'
        f'<td class="num">{esc(format_metric_number(row.actual_kwh))}</td>'
        f'<td class="num">{esc(format_metric_number(row.avoided_kwh))}</td>'
        '<td class="num">'
        + (
            esc(format_metric_number(row.avg_temperature_c))
            if row.avg_temperature_c is not None
            else "N/A"
        )
        + "</td></tr>"
        for row in savings.monthly_comparison
    )

    nre_html = ""
    if nre_result is not None:
        cp_rows = ""
        if nre_result.change_points:
            row_parts = []
            for cp in nre_result.change_points:
                sev_cls = "pill-fail" if cp.severity == "high" else "pill-warn"
                row_parts.append(
                    "<tr>"
                    f"<td>{esc(cp.change_date.isoformat())}</td>"
                    f"<td>{esc(cp.segment_start.isoformat())} to "
                    f"{esc(cp.segment_end.isoformat())}</td>"
                    f'<td class="num">{esc(format_metric_number(cp.pre_mean_residual))}</td>'
                    f'<td class="num">{esc(format_metric_number(cp.post_mean_residual))}</td>'
                    f'<td class="num">{esc(format_metric_number(cp.mean_shift))}</td>'
                    f'<td class="num">{esc(format_metric_number(cp.z_score))}</td>'
                    f'<td><span class="pill {sev_cls}">{esc(cp.severity)}</span></td>'
                    f"<td>{esc(cp.explanation)}</td>"
                    "</tr>"
                )
            cp_rows = (
                "<table><thead><tr>"
                "<th>Change Date</th><th>Segment</th>"
                '<th class="num">Pre Mean</th><th class="num">Post Mean</th>'
                '<th class="num">Shift</th><th class="num">z-score</th>'
                "<th>Severity</th><th>Explanation</th>"
                "</tr></thead><tbody>"
                + "".join(row_parts)
                + "</tbody></table>"
            )
        nre_html = (
            '<section class="section">'
            "<h2>Non-Routine Event (NRE) Screening</h2>"
            f'<p class="meta">Method: {esc(nre_result.method)} | '
            f"Penalty: {esc(format_metric_number(nre_result.penalty_value))} | "
            f"Min Segment Size: {esc(format_metric_number(nre_result.min_segment_size))} | "
            f"Observations: {esc(format_metric_number(nre_result.n_observations))} | "
            f"Detected: {esc(format_metric_number(len(nre_result.change_points)))}</p>"
            f"<p>{esc(nre_result.diagnostic_summary)} "
            '<span class="muted">Diagnostic screening only; verified savings are not '
            "automatically adjusted.</span></p>"
            f"{cp_rows}"
            "</section>"
        )

    ef_attr_html = ""
    if savings.emission_factor_metadata is not None:
        ef_attr_html = (
            f'<p class="meta"><strong>Emission Factor Attribution:</strong> '
            f"{esc(savings.emission_factor_metadata.attribution)}</p>"
        )

    sufficiency = meter_profile.sufficiency
    reasons_html = ""
    if sufficiency.reasons:
        items = "".join(f"<li>{esc(reason)}</li>" for reason in sufficiency.reasons)
        reasons_html = f"<ul>{items}</ul>"

    if meter_profile.audit_trail:
        trail_items = "".join(
            f"<li><strong>{esc(rec.step)}:</strong> {esc(rec.description)} "
            f"(affected rows: {esc(format_metric_number(rec.affected_rows))})</li>"
            for rec in meter_profile.audit_trail
        )
        audit_html = f"<ul>{trail_items}</ul>"
    else:
        audit_html = '<p class="muted">None recorded.</p>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Executive M&amp;V 2.0 Report — {esc(site_id)}</title>
  <style>
    @page {{
      size: letter portrait;
      margin: 0.45in;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
        Helvetica, Arial, sans-serif;
      color: #0f172a;
      background: #f8fafc;
      margin: 0;
      padding: 20px;
      font-size: 12px;
      line-height: 1.45;
    }}
    .page {{
      max-width: 820px;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 10px;
      padding: 24px 28px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      border-bottom: 2px solid #0f172a;
      padding-bottom: 12px;
      margin-bottom: 14px;
    }}
    .header h1 {{
      font-size: 18px;
      margin: 0 0 4px 0;
      letter-spacing: -0.01em;
    }}
    .meta {{
      color: #475569;
      font-size: 11px;
    }}
    .badges {{
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 6px;
      white-space: nowrap;
    }}
    .pill {{
      display: inline-block;
      font-size: 10px;
      font-weight: 700;
      padding: 3px 9px;
      border-radius: 999px;
      letter-spacing: 0.03em;
      text-transform: uppercase;
    }}
    .pill-pass {{
      background: #dcfce7;
      color: #166534;
    }}
    .pill-fail {{
      background: #fee2e2;
      color: #991b1b;
    }}
    .pill-warn {{
      background: #fef3c7;
      color: #92400e;
    }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin: 14px 0;
    }}
    .kpi-card {{
      background: #f8fafc;
      border: 1px solid #e2e8f0;
      border-radius: 8px;
      padding: 10px 12px;
    }}
    .kpi-label {{
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: #64748b;
      margin-bottom: 4px;
    }}
    .kpi-value {{
      font-size: 15px;
      font-weight: 700;
      color: #0f172a;
    }}
    .kpi-sub {{
      font-size: 10px;
      color: #475569;
      margin-top: 2px;
    }}
    .section {{
      margin-top: 14px;
    }}
    h2 {{
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: #1e293b;
      border-bottom: 1px solid #e2e8f0;
      padding-bottom: 4px;
      margin: 0 0 8px 0;
    }}
    .two-col {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 11px;
    }}
    th, td {{
      text-align: left;
      padding: 5px 6px;
      border-bottom: 1px solid #e2e8f0;
    }}
    th {{
      background: #f1f5f9;
      font-weight: 600;
      color: #334155;
    }}
    td.num, th.num {{
      text-align: right;
      font-variant-numeric: tabular-nums;
    }}
    ul {{
      margin: 4px 0 0 0;
      padding-left: 18px;
    }}
    li {{
      margin-bottom: 3px;
    }}
    .callout {{
      margin-top: 8px;
      padding: 8px 10px;
      background: #fef3c7;
      border-left: 3px solid #d97706;
      border-radius: 4px;
      font-size: 11px;
    }}
    .chart-figure {{
      margin: 6px 0 0 0;
      text-align: center;
    }}
    .chart-figure img {{
      max-width: 100%;
      height: auto;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
    }}
    figcaption {{
      font-size: 10px;
      color: #64748b;
      margin-top: 4px;
    }}
    .muted {{
      color: #64748b;
      margin: 4px 0 0 0;
    }}
    .footer {{
      margin-top: 14px;
      padding-top: 8px;
      border-top: 1px solid #e2e8f0;
      font-size: 10px;
      color: #64748b;
    }}
    @media print {{
      body {{
        background: #ffffff;
        padding: 0;
      }}
      .page {{
        border: none;
        box-shadow: none;
        padding: 0;
        max-width: none;
      }}
    }}
  </style>
</head>
<body>
  <main class="page">
    <header class="header">
      <div>
        <h1>Executive M&amp;V 2.0 Retrofit Savings Report</h1>
        <div class="meta">
          Site: <strong>{esc(site_id)}</strong> |
          Report ID: {esc(report_id)} |
          Model ID: {esc(savings.baseline_model_id)} |
          Generated: {esc(generated_at.isoformat())}
        </div>
        <div class="meta">
          Reporting Period: {esc(savings.reporting_start.isoformat())} to
          {esc(savings.reporting_end.isoformat())} |
          Granularity: {esc(goodness_of_fit.granularity.value)} |
          Unit: {esc(unit)}
        </div>
      </div>
      <div class="badges">
        <span class="pill {g14_cls}">{esc(g14_label)}</span>
        <span class="pill {sig_cls}">{esc(sig_label)}</span>
      </div>
    </header>

    <section class="kpi-grid">
      {kpi_html}
    </section>

    <section class="section">
      <h2>Executive Summary</h2>
      <ul>{summary_items}</ul>
    </section>

    {charts_html}

    <section class="section two-col">
      <div>
        <h2>Headline Savings Summary</h2>
        <table>
          <thead><tr><th>Metric</th><th class="num">Value</th></tr></thead>
          <tbody>{savings_rows_html}</tbody>
        </table>
      </div>
      <div>
        <h2>Baseline Model Reliability (ASHRAE Guideline 14)</h2>
        <table>
          <thead>
            <tr>
              <th>Metric</th>
              <th class="num">Observed</th>
              <th class="num">Threshold</th>
            </tr>
          </thead>
          <tbody>{fit_rows_html}</tbody>
        </table>
        {flags_html}
      </div>
    </section>

    <section class="section">
      <h2>Period-by-Period Comparison</h2>
      <table>
        <thead>
          <tr>
            <th>Period</th>
            <th class="num">Counterfactual ({esc(unit)})</th>
            <th class="num">Actual ({esc(unit)})</th>
            <th class="num">Avoided ({esc(unit)})</th>
            <th class="num">Avg Temp (°C)</th>
          </tr>
        </thead>
        <tbody>{monthly_rows_html}</tbody>
      </table>
    </section>

    {nre_html}

    <section class="section">
      <h2>Data Quality &amp; Audit Trail</h2>
      <p class="meta">
        Source File: {esc(meter_profile.file_path)} |
        Meter Span: {esc(meter_profile.date_start.isoformat())} to
        {esc(meter_profile.date_end.isoformat())} |
        Total Intervals: {esc(format_metric_number(meter_profile.total_intervals))} |
        Missing: {esc(format_metric_number(meter_profile.missing_interval_count))}
        ({esc(format_metric_number(sufficiency.missing_interval_pct))}%) |
        Outliers: {esc(format_metric_number(len(meter_profile.outlier_timestamps)))} |
        Sufficiency: {esc(sufficiency.status.value.upper())}
        ({esc(format_metric_number(sufficiency.observed_days))} observed days /
        {esc(format_metric_number(sufficiency.min_required_days))} required days)
      </p>
      {ef_attr_html}
      {reasons_html}
      {audit_html}
    </section>

    <footer class="footer">
      Deterministic M&amp;V 2.0 outputs grounded verbatim to evaluate_fit and
      calculate_savings JSON contracts.
    </footer>
  </main>
</body>
</html>
"""
