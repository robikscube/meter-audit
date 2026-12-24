"""High-level stateless orchestration for executive M&V and exploratory reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from contracts import (
    ChartArtifact,
    DateGap,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    GoodnessOfFitResult,
    Granularity,
    MeterProfile,
    NreDetectionResult,
    SavingsResult,
    WeatherSeries,
)
from modules.reporting.charts import (
    generate_actual_vs_counterfactual_chart,
    generate_exploratory_raw_trend_chart,
    generate_nre_residuals_chart,
)
from modules.reporting.templates import (
    build_grounded_claims,
    render_html_report,
    render_markdown_report,
)
from modules.reporting.verifier import GroundingVerificationError, verify_report_grounding


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def _iter_year_months(start_ym: tuple[int, int], end_ym: tuple[int, int]) -> list[str]:
    result: list[str] = []
    cur = start_ym
    while cur <= end_ym:
        result.append(f"{cur[0]:04d}-{cur[1]:02d}")
        cur = _add_months(cur[0], cur[1], 1)
    return result


def _derive_missing_months_and_gaps(
    meter_profile: MeterProfile,
    raw_points: tuple[ExploratoryDataPoint, ...],
) -> tuple[tuple[str, ...], tuple[DateGap, ...]]:
    """Use V2 sufficiency diagnostics when present; else derive deterministically from raw data."""
    suff = meter_profile.sufficiency
    observed_dates = sorted(
        {pt.timestamp.date() for pt in raw_points if pt.observed_value is not None}
    )
    observed_months = {f"{d.year:04d}-{d.month:02d}" for d in observed_dates}

    if suff.missing_calendar_months:
        missing_months = suff.missing_calendar_months
    else:
        start_ym = (meter_profile.date_start.year, meter_profile.date_start.month)
        span_end_ym = (meter_profile.date_end.year, meter_profile.date_end.month)
        # For baseline requirements >= 300 days, evaluate the full 12-month CalTRACK cycle.
        expected_end_ym = (
            max(span_end_ym, _add_months(start_ym[0], start_ym[1], 11))
            if suff.min_required_days >= 300
            else span_end_ym
        )
        missing_months = tuple(
            ym for ym in _iter_year_months(start_ym, expected_end_ym) if ym not in observed_months
        )

    if suff.date_gaps:
        date_gaps = suff.date_gaps
    elif meter_profile.granularity == Granularity.DAILY:
        observed_set = set(observed_dates)
        gaps: list[DateGap] = []
        cur = meter_profile.date_start
        gap_start: date | None = None
        while cur <= meter_profile.date_end:
            if cur not in observed_set:
                if gap_start is None:
                    gap_start = cur
            elif gap_start is not None:
                gap_end = cur - timedelta(days=1)
                gaps.append(
                    DateGap(
                        gap_start=gap_start,
                        gap_end=gap_end,
                        missing_days=(gap_end - gap_start).days + 1,
                    )
                )
                gap_start = None
            cur += timedelta(days=1)
        if gap_start is not None:
            gap_end = meter_profile.date_end
            gaps.append(
                DateGap(
                    gap_start=gap_start,
                    gap_end=gap_end,
                    missing_days=(gap_end - gap_start).days + 1,
                )
            )
        date_gaps = tuple(gaps)
    else:
        date_gaps = ()

    return missing_months, date_gaps


def _build_remediation_summary(
    meter_profile: MeterProfile,
    missing_months: tuple[str, ...],
    date_gaps: tuple[DateGap, ...],
) -> str:
    suff = meter_profile.sufficiency
    if suff.remediation_guidance:
        return suff.remediation_guidance

    parts = [
        f"Baseline sufficiency failed ({suff.observed_days} observed days vs. "
        f"{suff.min_required_days} required; {suff.missing_interval_count} missing intervals / "
        f"{suff.missing_interval_pct:.2f}%)."
    ]
    if missing_months:
        parts.append(
            f"Missing calendar month(s) across the expected baseline cycle: "
            f"{', '.join(missing_months)}."
        )
    if date_gaps:
        gap_strs = [
            f"{g.gap_start.isoformat()} to {g.gap_end.isoformat()} ({g.missing_days} days)"
            for g in date_gaps
        ]
        parts.append(f"Date gap(s) within uploaded span: {'; '.join(gap_strs)}.")
    parts.append(
        "Upload complete utility data covering the missing period(s) to unlock an audit-ready "
        "CalTRACK baseline and verified savings report."
    )
    return " ".join(parts)


def build_exploratory_trend_payload(
    *,
    payload_id: str,
    site_id: str,
    meter_profile: MeterProfile,
    output_dir: Path | str | None = None,
    weather_series: WeatherSeries | None = None,
    generated_at: datetime | None = None,
    chart_format: Literal["png", "svg"] = "png",
    include_chart: bool = True,
) -> ExploratoryTrendPayload:
    """Build a strictly non-audit-ready ``ExploratoryTrendPayload`` for partial data.

    Contains ZERO savings, counterfactual, cost, carbon, or baseline regression fields.
    Raises ``ValueError`` if ``meter_profile.sufficiency.passed`` is True or if
    ``normalized_series`` is absent.
    """
    if meter_profile.sufficiency.passed:
        raise ValueError(
            "build_exploratory_trend_payload is only valid when "
            "meter_profile.sufficiency.passed is False."
        )
    if meter_profile.normalized_series is None:
        raise ValueError(
            "meter_profile.normalized_series is required to build ExploratoryTrendPayload."
        )

    timestamp = generated_at if generated_at is not None else datetime.now(tz=UTC)

    temp_by_date: dict[date, float | None] = {}
    if weather_series is not None:
        for wp in weather_series.points:
            temp_by_date[wp.timestamp.date()] = wp.temperature_c

    raw_points = tuple(
        ExploratoryDataPoint(
            timestamp=pt.timestamp,
            observed_value=pt.value,
            temperature_c=temp_by_date.get(pt.timestamp.date()),
        )
        for pt in meter_profile.normalized_series.points
    )

    missing_months, date_gaps = _derive_missing_months_and_gaps(meter_profile, raw_points)
    remediation = _build_remediation_summary(meter_profile, missing_months, date_gaps)

    chart: ChartArtifact | None = None
    if include_chart and output_dir is not None:
        chart_path = Path(output_dir) / f"{payload_id}_exploratory_raw_trend.{chart_format}"
        chart = generate_exploratory_raw_trend_chart(
            raw_points,
            chart_path,
            site_id=site_id,
            unit_label=meter_profile.detected_unit.value,
            missing_month_bands=missing_months,
            date_gaps=date_gaps,
            image_format=chart_format,
        )

    return ExploratoryTrendPayload(
        payload_id=payload_id,
        site_id=site_id,
        generated_at=timestamp,
        meter_profile=meter_profile,
        raw_points=raw_points,
        missing_month_bands=missing_months,
        date_gaps=date_gaps,
        remediation_summary=remediation,
        chart=chart,
    )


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
    nre_result: NreDetectionResult | None = None,
    markdown_override: str | None = None,
    html_override: str | None = None,
    strict: bool = True,
) -> ExecutiveReportPayload:
    """Generate chart(s), render 1-page Markdown/HTML report, and verify number grounding."""
    timestamp = generated_at if generated_at is not None else datetime.now(tz=UTC)
    out_dir = Path(output_dir)
    chart_path = out_dir / f"{report_id}_actual_vs_counterfactual.{chart_format}"

    chart = generate_actual_vs_counterfactual_chart(
        savings,
        chart_path,
        site_id=site_id,
        image_format=chart_format,
    )
    chart_list: list[ChartArtifact] = [chart]
    if nre_result is not None:
        nre_path = out_dir / f"{report_id}_nre_residuals.{chart_format}"
        nre_chart = generate_nre_residuals_chart(
            nre_result,
            savings,
            nre_path,
            site_id=site_id,
            image_format=chart_format,
        )
        chart_list.append(nre_chart)
    charts: tuple[ChartArtifact, ...] = tuple(chart_list)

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
            nre_result=nre_result,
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
            nre_result=nre_result,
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

    result = verify_report_grounding(candidate, nre_result=nre_result)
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
    nre_result: NreDetectionResult | None = None,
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
        chart_list: list[ChartArtifact] = [chart]
        if nre_result is not None:
            nre_path = out_dir / f"{payload.report_id}_nre_residuals.{chart_format}"
            chart_list.append(
                generate_nre_residuals_chart(
                    nre_result,
                    payload.savings,
                    nre_path,
                    site_id=payload.site_id,
                    image_format=chart_format,
                )
            )
        charts: tuple[ChartArtifact, ...] = tuple(chart_list)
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
            nre_result=nre_result,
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
            nre_result=nre_result,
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

    result = verify_report_grounding(candidate, nre_result=nre_result)
    if strict and not result.passed:
        raise GroundingVerificationError(result)

    return candidate.model_copy(
        update={
            "grounded_claims": result.verified_claims,
            "grounding_passed": result.passed,
        }
    )
