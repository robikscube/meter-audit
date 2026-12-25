"""Deterministic assembly of audit-ready Pre-vs-Post comparison payloads."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Final

from contracts import (
    AuditComparisonPayload,
    CalendarAlignedPoint,
    ComparisonAlignmentMode,
    DualFuelAccountResult,
    EnergyTempPoint,
    GoodnessOfFitResult,
    Granularity,
    MeterProfile,
    NreDetectionResult,
    PeriodWeatherSummary,
    SavingsResult,
    WeatherComparisonSummary,
    WeatherSeries,
)

PARTIAL_REPORTING_MIN_DAYS: Final[int] = 329
PARTIAL_REPORTING_MIN_MONTHS: Final[int] = 12


def _mean_or_single(values: Sequence[float]) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return sum(values) / len(values)


def _weather_temp_lookup(
    weather_series: WeatherSeries | None,
    granularity: Granularity,
) -> tuple[dict[tuple[date, int], float | None], dict[date, float | None]]:
    by_date_hour: dict[tuple[date, int], float | None] = {}
    by_date: dict[date, float | None] = {}
    if weather_series is None:
        return by_date_hour, by_date
    for wp in weather_series.points:
        utc_ts = wp.timestamp.astimezone(UTC)
        by_date_hour[(utc_ts.date(), utc_ts.hour)] = wp.temperature_c
        if granularity != Granularity.HOURLY or utc_ts.date() not in by_date:
            by_date[utc_ts.date()] = wp.temperature_c
    return by_date_hour, by_date


def _lookup_temp(
    timestamp: datetime,
    granularity: Granularity,
    by_date_hour: dict[tuple[date, int], float | None],
    by_date: dict[date, float | None],
) -> float | None:
    utc_ts = timestamp.astimezone(UTC)
    if granularity == Granularity.HOURLY:
        key = (utc_ts.date(), utc_ts.hour)
        if key in by_date_hour:
            return by_date_hour[key]
    return by_date.get(utc_ts.date())


def _alignment_key(
    timestamp: datetime,
    *,
    granularity: Granularity,
    alignment_mode: ComparisonAlignmentMode,
    period_start_date: date,
) -> str:
    utc_ts = timestamp.astimezone(UTC)
    if alignment_mode == "elapsed_day":
        day_idx = max(1, (utc_ts.date() - period_start_date).days + 1)
        if granularity == Granularity.HOURLY:
            return f"D{day_idx:03d} {utc_ts.hour:02d}:00"
        return f"D{day_idx:03d}"

    if granularity == Granularity.MONTHLY:
        return utc_ts.strftime("%m")
    if granularity == Granularity.HOURLY:
        return utc_ts.strftime("%m-%d %H:00")
    return utc_ts.strftime("%m-%d")


def _compute_reporting_span(
    reporting_profile: MeterProfile,
    savings: SavingsResult,
) -> tuple[int, bool, str | None]:
    span_days = (reporting_profile.date_end - reporting_profile.date_start).days + 1
    if reporting_profile.granularity == Granularity.MONTHLY:
        if reporting_profile.normalized_series is not None:
            observed_months = len(
                {
                    (pt.timestamp.astimezone(UTC).year, pt.timestamp.astimezone(UTC).month)
                    for pt in reporting_profile.normalized_series.points
                    if pt.value is not None
                }
            )
        else:
            observed_months = max(
                len(savings.monthly_comparison),
                reporting_profile.total_intervals - reporting_profile.missing_interval_count,
            )
        is_partial = observed_months < PARTIAL_REPORTING_MIN_MONTHS
        note = (
            f"Partial reporting period ({observed_months} billing months, {span_days} days; "
            f"< {PARTIAL_REPORTING_MIN_MONTHS}-month IPMVP Option C annual cycle). "
            "Savings reflect observed reporting period only and are not annualized."
            if is_partial
            else None
        )
        return span_days, is_partial, note

    is_partial = span_days < PARTIAL_REPORTING_MIN_DAYS
    note = (
        f"Partial reporting period ({span_days} days; "
        f"< {PARTIAL_REPORTING_MIN_DAYS}-day IPMVP Option C threshold). "
        "Savings reflect observed reporting period only and are not annualized."
        if is_partial
        else None
    )
    return span_days, is_partial, note


def _build_pre_energy_temp_points(
    baseline_profile: MeterProfile,
    pre_weather_series: WeatherSeries | None,
) -> list[EnergyTempPoint]:
    if baseline_profile.normalized_series is None:
        return []
    gran = baseline_profile.granularity
    by_dh, by_d = _weather_temp_lookup(pre_weather_series, gran)
    sorted_pts = sorted(baseline_profile.normalized_series.points, key=lambda p: p.timestamp)
    return [
        EnergyTempPoint(
            period="pre",
            timestamp=pt.timestamp.astimezone(UTC),
            observed_value=pt.value,
            temperature_c=_lookup_temp(pt.timestamp, gran, by_dh, by_d),
            counterfactual_value=None,
        )
        for pt in sorted_pts
    ]


def _build_calendar_aligned_series(
    *,
    granularity: Granularity,
    alignment_mode: ComparisonAlignmentMode,
    pre_points: Sequence[EnergyTempPoint],
    post_points: Sequence[EnergyTempPoint],
    reporting_profile: MeterProfile,
) -> tuple[CalendarAlignedPoint, ...]:
    pre_obs: dict[str, list[float]] = defaultdict(list)
    pre_temp: dict[str, list[float]] = defaultdict(list)
    post_obs: dict[str, list[float]] = defaultdict(list)
    post_cf: dict[str, list[float]] = defaultdict(list)
    post_temp: dict[str, list[float]] = defaultdict(list)

    if pre_points:
        pre_start = min(pt.timestamp.astimezone(UTC).date() for pt in pre_points)
        for pt in pre_points:
            key = _alignment_key(
                pt.timestamp,
                granularity=granularity,
                alignment_mode=alignment_mode,
                period_start_date=pre_start,
            )
            if pt.observed_value is not None:
                pre_obs[key].append(pt.observed_value)
            if pt.temperature_c is not None:
                pre_temp[key].append(pt.temperature_c)

    if post_points:
        post_start = min(pt.timestamp.astimezone(UTC).date() for pt in post_points)
        for pt in post_points:
            key = _alignment_key(
                pt.timestamp,
                granularity=granularity,
                alignment_mode=alignment_mode,
                period_start_date=post_start,
            )
            if pt.observed_value is not None:
                post_obs[key].append(pt.observed_value)
            if pt.counterfactual_value is not None:
                post_cf[key].append(pt.counterfactual_value)
            if pt.temperature_c is not None:
                post_temp[key].append(pt.temperature_c)
    elif reporting_profile.normalized_series is not None:
        rep_pts = sorted(reporting_profile.normalized_series.points, key=lambda p: p.timestamp)
        if rep_pts:
            post_start = rep_pts[0].timestamp.astimezone(UTC).date()
            for rpt in rep_pts:
                key = _alignment_key(
                    rpt.timestamp,
                    granularity=granularity,
                    alignment_mode=alignment_mode,
                    period_start_date=post_start,
                )
                if rpt.value is not None:
                    post_obs[key].append(rpt.value)

    all_keys = sorted(
        set(pre_obs) | set(pre_temp) | set(post_obs) | set(post_cf) | set(post_temp)
    )
    return tuple(
        CalendarAlignedPoint(
            alignment_key=key,
            pre_observed_value=_mean_or_single(pre_obs[key]),
            post_observed_value=_mean_or_single(post_obs[key]),
            post_counterfactual_value=_mean_or_single(post_cf[key]),
            pre_temperature_c=_mean_or_single(pre_temp[key]),
            post_temperature_c=_mean_or_single(post_temp[key]),
        )
        for key in all_keys
    )


def build_audit_comparison_payload(
    *,
    comparison_id: str,
    site_id: str,
    baseline_profile: MeterProfile,
    reporting_profile: MeterProfile,
    pre_weather_summary: PeriodWeatherSummary,
    post_weather_summary: PeriodWeatherSummary,
    weather_comparison: WeatherComparisonSummary,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    pre_weather_series: WeatherSeries | None = None,
    post_energy_temp_points: Sequence[EnergyTempPoint] = (),
    nre_result: NreDetectionResult | None = None,
    dual_fuel_summary: DualFuelAccountResult | None = None,
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
    generated_at: datetime | None = None,
) -> AuditComparisonPayload:
    """Assemble a frozen, audit-ready ``AuditComparisonPayload`` from verified contracts.

    Zero custom regression math is performed here: counterfactual values are
    forwarded verbatim from ``mv_engine`` (``opendsm``) via ``post_energy_temp_points``.
    """
    if not baseline_profile.sufficiency.passed:
        raise ValueError(
            "build_audit_comparison_payload requires baseline_profile.sufficiency.passed "
            "to be True."
        )
    if goodness_of_fit.baseline_model_id != savings.baseline_model_id:
        raise ValueError(
            "goodness_of_fit.baseline_model_id must match savings.baseline_model_id."
        )

    for pt in post_energy_temp_points:
        if pt.period != "post":
            raise ValueError(
                "post_energy_temp_points must only contain period='post' points; "
                f"got '{pt.period}'."
            )

    pre_points = _build_pre_energy_temp_points(baseline_profile, pre_weather_series)
    post_points = sorted(post_energy_temp_points, key=lambda p: p.timestamp)
    energy_vs_temp_points = tuple(pre_points) + tuple(post_points)

    calendar_aligned_series = _build_calendar_aligned_series(
        granularity=reporting_profile.granularity,
        alignment_mode=alignment_mode,
        pre_points=pre_points,
        post_points=post_points,
        reporting_profile=reporting_profile,
    )

    reporting_span_days, is_partial, partial_note = _compute_reporting_span(
        reporting_profile, savings
    )
    timestamp = generated_at if generated_at is not None else datetime.now(tz=UTC)

    return AuditComparisonPayload(
        comparison_id=comparison_id,
        site_id=site_id,
        generated_at=timestamp,
        baseline_profile=baseline_profile,
        reporting_profile=reporting_profile,
        pre_weather_summary=pre_weather_summary,
        post_weather_summary=post_weather_summary,
        weather_comparison=weather_comparison,
        goodness_of_fit=goodness_of_fit,
        savings=savings,
        nre_result=nre_result,
        dual_fuel_summary=dual_fuel_summary,
        reporting_span_days=reporting_span_days,
        is_partial_reporting_period=is_partial,
        partial_reporting_note=partial_note,
        alignment_mode=alignment_mode,
        energy_vs_temp_points=energy_vs_temp_points,
        calendar_aligned_series=calendar_aligned_series,
    )
