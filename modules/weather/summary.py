"""Deterministic period weather summaries and Pre-vs-Post comparisons (base 18.0 °C)."""

from __future__ import annotations

import calendar
import math
from collections import defaultdict
from datetime import UTC, date, timezone
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from contracts import (
    Granularity,
    PeriodWeatherSummary,
    WeatherComparisonSummary,
    WeatherSeries,
)

BASE_TEMPERATURE_C: Final[float] = 18.0
_ROUND_DIGITS: Final[int] = 4
_SIMILAR_TEMP_THRESHOLD_C: Final[float] = 0.1
_UNCHANGED_DD_THRESHOLD: Final[float] = 0.05


def _resolve_timezone(tz_name: str) -> ZoneInfo | timezone:
    """Resolve an IANA timezone name, falling back cleanly to UTC."""
    candidate = tz_name.strip()
    if not candidate:
        return UTC
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def _round_stat(value: float, ndigits: int = _ROUND_DIGITS) -> float:
    """Round deterministically and normalize negative zero to 0.0."""
    rounded = round(value, ndigits)
    return 0.0 if rounded == 0.0 else rounded


def _compute_delta(pre_val: float | None, post_val: float | None) -> float | None:
    """Compute post - pre rounded consistently with contract validator tolerance."""
    if pre_val is None or post_val is None:
        return None
    return _round_stat(post_val - pre_val)


def _format_dd_shift(delta: float, label: str) -> str:
    if abs(delta) < _UNCHANGED_DD_THRESHOLD:
        return f"unchanged {label}"
    if delta > 0.0:
        return f"{delta:.1f} more {label}"
    return f"{abs(delta):.1f} fewer {label}"


def _build_summary_note(
    mean_temp_delta_c: float | None,
    hdd_18c_delta: float | None,
    cdd_18c_delta: float | None,
) -> str:
    if mean_temp_delta_c is None:
        return (
            "Insufficient valid temperature observations to compare Pre and Post weather periods."
        )

    if mean_temp_delta_c >= _SIMILAR_TEMP_THRESHOLD_C:
        lead = f"Post period was {mean_temp_delta_c:.2f} °C warmer on average"
    elif mean_temp_delta_c <= -_SIMILAR_TEMP_THRESHOLD_C:
        lead = f"Post period was {abs(mean_temp_delta_c):.2f} °C colder on average"
    else:
        lead = f"Post period had similar average temperature ({mean_temp_delta_c:+.2f} °C delta)"

    dd_parts: list[str] = []
    if hdd_18c_delta is not None:
        dd_parts.append(_format_dd_shift(hdd_18c_delta, "HDD18"))
    if cdd_18c_delta is not None:
        dd_parts.append(_format_dd_shift(cdd_18c_delta, "CDD18"))

    suffix = " (base 18.0 °C; unnormalized weather summary)."
    if dd_parts:
        return f"{lead} with {' and '.join(dd_parts)}{suffix}"
    return f"{lead}{suffix}"


def summarize_weather_period(weather_series: WeatherSeries) -> PeriodWeatherSummary:
    """Compute exact deterministic temperature & 18.0 °C degree-day summary for one period.

    Uses valid (``temperature_c is not None``) observations only — zero imputation, zero kWh math.

    Degree-day units are always °C-days:
    - ``DAILY``: sum ``max(0, 18.0 - T)`` / ``max(0, T - 18.0)`` across valid daily points.
    - ``HOURLY``: group valid points by local calendar date (``weather_series.timezone`` via
      ``ZoneInfo``, fallback ``UTC``), compute each day's mean °C first, then sum daily degree-days.
    - ``MONTHLY``: multiply each valid month's ``max(0, 18.0 - T)`` / ``max(0, T - 18.0)`` by the
      number of calendar days in that UTC month (``calendar.monthrange``).
    """
    valid_points = [pt for pt in weather_series.points if pt.temperature_c is not None]
    observed_intervals = len(valid_points)
    expected_intervals = weather_series.expected_interval_count
    denominator = (
        expected_intervals if expected_intervals is not None else len(weather_series.points)
    )

    if observed_intervals == 0:
        return PeriodWeatherSummary(
            period_start=weather_series.start_date,
            period_end=weather_series.end_date,
            observed_intervals=0,
            expected_intervals=expected_intervals,
            coverage_pct=0.0,
            mean_temp_c=None,
            min_temp_c=None,
            max_temp_c=None,
            hdd_18c=None,
            cdd_18c=None,
        )

    valid_temps: list[float] = [
        pt.temperature_c for pt in valid_points if pt.temperature_c is not None
    ]
    mean_temp_c = _round_stat(math.fsum(valid_temps) / observed_intervals)
    min_temp_c = _round_stat(min(valid_temps))
    max_temp_c = _round_stat(max(valid_temps))

    hdd_terms: list[float] = []
    cdd_terms: list[float] = []

    if weather_series.granularity == Granularity.DAILY:
        for temp in valid_temps:
            hdd_terms.append(max(0.0, BASE_TEMPERATURE_C - temp))
            cdd_terms.append(max(0.0, temp - BASE_TEMPERATURE_C))
    elif weather_series.granularity == Granularity.HOURLY:
        tz = _resolve_timezone(weather_series.timezone)
        daily_groups: dict[date, list[float]] = defaultdict(list)
        for pt in valid_points:
            if pt.temperature_c is None:
                continue
            local_date = pt.timestamp.astimezone(tz).date()
            daily_groups[local_date].append(pt.temperature_c)
        for day in sorted(daily_groups):
            day_temps = daily_groups[day]
            daily_mean = math.fsum(day_temps) / len(day_temps)
            hdd_terms.append(max(0.0, BASE_TEMPERATURE_C - daily_mean))
            cdd_terms.append(max(0.0, daily_mean - BASE_TEMPERATURE_C))
    elif weather_series.granularity == Granularity.MONTHLY:
        # Monthly timestamps in this repo are anchored to YYYY-MM-01T00:00:00Z;
        # always read (year, month) in UTC to avoid shifting into the previous month.
        for pt in valid_points:
            if pt.temperature_c is None:
                continue
            ts_utc = pt.timestamp.astimezone(UTC)
            days_in_month = calendar.monthrange(ts_utc.year, ts_utc.month)[1]
            hdd_terms.append(max(0.0, BASE_TEMPERATURE_C - pt.temperature_c) * days_in_month)
            cdd_terms.append(max(0.0, pt.temperature_c - BASE_TEMPERATURE_C) * days_in_month)

    coverage_pct = min(100.0, round((observed_intervals / denominator) * 100.0, 2))
    return PeriodWeatherSummary(
        period_start=weather_series.start_date,
        period_end=weather_series.end_date,
        observed_intervals=observed_intervals,
        expected_intervals=expected_intervals,
        coverage_pct=coverage_pct,
        mean_temp_c=mean_temp_c,
        min_temp_c=min_temp_c,
        max_temp_c=max_temp_c,
        hdd_18c=_round_stat(math.fsum(hdd_terms)),
        cdd_18c=_round_stat(math.fsum(cdd_terms)),
    )


def compare_weather_periods(
    pre_weather: WeatherSeries,
    post_weather: WeatherSeries,
) -> WeatherComparisonSummary:
    """Compare Pre and Post weather periods (deltas are ``post - pre``; zero kWh math)."""
    pre_summary = summarize_weather_period(pre_weather)
    post_summary = summarize_weather_period(post_weather)

    mean_temp_delta_c = _compute_delta(pre_summary.mean_temp_c, post_summary.mean_temp_c)
    hdd_18c_delta = _compute_delta(pre_summary.hdd_18c, post_summary.hdd_18c)
    cdd_18c_delta = _compute_delta(pre_summary.cdd_18c, post_summary.cdd_18c)

    summary_note = _build_summary_note(mean_temp_delta_c, hdd_18c_delta, cdd_18c_delta)
    return WeatherComparisonSummary(
        pre=pre_summary,
        post=post_summary,
        mean_temp_delta_c=mean_temp_delta_c,
        hdd_18c_delta=hdd_18c_delta,
        cdd_18c_delta=cdd_18c_delta,
        summary_note=summary_note,
    )
