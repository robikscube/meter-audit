"""Pure deterministic adapters between frozen ``contracts`` and ``opendsm`` DataFrames.

Contains zero M&V regression or statistical estimation logic. Only performs unit
conversion (degC <-> degF), IANA timezone localization, window slicing, alignment,
and serialization-safe parameter extraction.
"""

from __future__ import annotations

import calendar
import math
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from contracts import (
    DataSufficiencyReport,
    DataSufficiencyStatus,
    MeterPoint,
    MeterSeries,
    WeatherSeries,
)

DEFAULT_MIN_BASELINE_DAYS = 329


def celsius_to_fahrenheit(temp_c: float) -> float:
    """Convert temperature from degrees Celsius to degrees Fahrenheit."""
    return (temp_c * 9.0 / 5.0) + 32.0


def fahrenheit_to_celsius(temp_f: float) -> float:
    """Convert temperature from degrees Fahrenheit to degrees Celsius."""
    return (temp_f - 32.0) * 5.0 / 9.0


def resolve_timezone(tz_name: str) -> ZoneInfo:
    """Resolve an IANA timezone name into a ``ZoneInfo`` instance."""
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid IANA timezone '{tz_name}': {exc}") from exc


def slice_window_bounds(start: date, end: date) -> tuple[date, date, bool]:
    """Return ``(start, end, end_exclusive)`` for a date range.

    Anniversary intervals such as ``2023-01-01``..``2024-01-01`` use ``[start, end)``.
    Calendar-end intervals such as ``2016-01-01``..``2016-12-31`` use ``[start, end]``.
    """
    end_exclusive = end.month == start.month and end.day == start.day
    return start, end, end_exclusive


def _in_window(d: date, start: date | None, end: date | None, end_exclusive: bool) -> bool:
    if start is not None and d < start:
        return False
    if end is not None:
        if end_exclusive:
            if d >= end:
                return False
        elif d > end:
            return False
    return True


def _make_daily_index(start: date, end_inclusive: date, tz: ZoneInfo) -> pd.DatetimeIndex:
    start_ts = pd.Timestamp(year=start.year, month=start.month, day=start.day, tz=tz)
    end_ts = pd.Timestamp(
        year=end_inclusive.year,
        month=end_inclusive.month,
        day=end_inclusive.day,
        tz=tz,
    )
    return pd.date_range(
        start=start_ts,
        end=end_ts,
        freq="D",
        tz=tz,
        ambiguous=True,
        nonexistent="shift_forward",
    )


def _select_meter_points(
    meter: MeterSeries,
    window_start: date | None,
    window_end: date | None,
    tz: ZoneInfo,
) -> list[tuple[date, MeterPoint]]:
    start: date | None
    end: date | None
    if window_start is not None and window_end is not None:
        start, end, end_exclusive = slice_window_bounds(window_start, window_end)
    else:
        start, end, end_exclusive = window_start, window_end, False

    selected: list[tuple[date, MeterPoint]] = []
    for point in meter.points:
        local_date = point.timestamp.astimezone(tz).date()
        if _in_window(local_date, start, end, end_exclusive):
            selected.append((local_date, point))
    return selected


def build_daily_dataframe(
    meter: MeterSeries,
    weather: WeatherSeries,
    window_start: date | None,
    window_end: date | None,
    tz: ZoneInfo,
) -> tuple[pd.DataFrame, int, int]:
    """Build a daily ``freq='D'`` tz-aware DataFrame with ``observed`` and ``temperature`` (degF).

    Returns ``(df, total_expected_days, missing_observed_days)``.
    """
    selected_meter = _select_meter_points(meter, window_start, window_end, tz)
    if not selected_meter:
        raise ValueError("No meter points fall within the requested date window.")

    if window_start is not None and window_end is not None:
        start, end, end_exclusive = slice_window_bounds(window_start, window_end)
        end_inclusive = end - timedelta(days=1) if end_exclusive else end
    else:
        start = selected_meter[0][0]
        end_inclusive = selected_meter[-1][0]

    if end_inclusive < start:
        raise ValueError("Requested date window is empty after boundary alignment.")

    daily_index = _make_daily_index(start, end_inclusive, tz)
    observed_by_date: dict[date, float] = {}
    for local_date, point in selected_meter:
        if point.value is not None:
            observed_by_date[local_date] = float(point.value)

    temp_by_date: dict[date, float] = {}
    for wp in weather.points:
        local_date = wp.timestamp.astimezone(tz).date()
        if wp.temperature_c is not None:
            temp_by_date[local_date] = celsius_to_fahrenheit(float(wp.temperature_c))

    observed_vals = [observed_by_date.get(ts.date(), np.nan) for ts in daily_index]
    temp_vals = [temp_by_date.get(ts.date(), np.nan) for ts in daily_index]

    df = pd.DataFrame(
        {"observed": observed_vals, "temperature": temp_vals},
        index=daily_index,
        dtype="float64",
    )
    total_days = len(daily_index)
    missing_obs = int(df["observed"].isna().sum())
    return df, total_days, missing_obs


def _infer_billing_period_end(
    last_date: date,
    last_point: MeterPoint,
    window_end: date | None,
    tz: ZoneInfo,
) -> date:
    if last_point.end_timestamp is not None:
        end_local = last_point.end_timestamp.astimezone(tz).date()
        if end_local > last_date:
            return end_local
    if window_end is not None and window_end > last_date:
        return window_end
    next_month = pd.Timestamp(last_date) + pd.DateOffset(months=1)
    return date(next_month.year, next_month.month, next_month.day)


def _month_end_date(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def build_billing_dataframe(
    meter: MeterSeries,
    weather: WeatherSeries,
    window_start: date | None,
    window_end: date | None,
    tz: ZoneInfo,
) -> tuple[pd.DataFrame, int, int]:
    """Build a daily-indexed DataFrame for ``opendsm`` ``BillingBaselineData`` / ``ReportingData``.

    Monthly billing values are placed on each bill's start date (``NaN`` elsewhere).
    Monthly weather observations (converted degC -> degF) are assigned across the days of
    their respective calendar months without fabricating missing months (missing -> ``NaN``).

    Returns ``(df, total_billing_periods, missing_billing_periods)``.
    """
    selected_meter = _select_meter_points(meter, window_start, window_end, tz)
    if not selected_meter:
        raise ValueError("No billing meter points fall within the requested date window.")

    first_date = selected_meter[0][0]
    last_date, last_point = selected_meter[-1]
    final_end_exclusive = _infer_billing_period_end(last_date, last_point, window_end, tz)
    end_inclusive = final_end_exclusive - timedelta(days=1)

    if end_inclusive < first_date:
        raise ValueError("Billing date window is empty after boundary alignment.")

    daily_index = _make_daily_index(first_date, end_inclusive, tz)

    observed_by_date: dict[date, float] = {}
    missing_periods = 0
    for local_date, point in selected_meter:
        if point.value is None:
            missing_periods += 1
        else:
            observed_by_date[local_date] = float(point.value)

    temp_by_month: dict[tuple[int, int], float] = {}
    for wp in weather.points:
        local_date = wp.timestamp.astimezone(tz).date()
        key = (local_date.year, local_date.month)
        if wp.temperature_c is not None:
            temp_by_month[key] = celsius_to_fahrenheit(float(wp.temperature_c))

    observed_vals = [observed_by_date.get(ts.date(), np.nan) for ts in daily_index]
    temp_vals = [temp_by_month.get((ts.year, ts.month), np.nan) for ts in daily_index]

    df = pd.DataFrame(
        {"observed": observed_vals, "temperature": temp_vals},
        index=daily_index,
        dtype="float64",
    )
    return df, len(selected_meter), missing_periods


def format_eemeter_warning(warning: Any) -> str:
    """Format an ``opendsm`` ``EEMeterWarning`` into a concise non-empty string."""
    qname = str(getattr(warning, "qualified_name", "opendsm.warning"))
    desc = str(getattr(warning, "description", "")).strip()
    return f"{qname}: {desc}" if desc else qname


def build_sufficiency_report(
    data_obj: Any,
    *,
    total_intervals: int,
    missing_intervals: int,
) -> DataSufficiencyReport:
    """Construct a frozen ``DataSufficiencyReport`` from an ``opendsm`` data object."""
    min_days = int(getattr(data_obj.settings.sufficiency, "min_baseline_length", 329))
    min_days = max(1, min_days)
    df = data_obj.df
    observed_days = int(len(df)) if df is not None else 0

    missing_count = max(0, missing_intervals)
    missing_pct = (missing_count / total_intervals) * 100.0 if total_intervals > 0 else 0.0
    missing_pct = min(100.0, max(0.0, missing_pct))

    disqualifications = list(getattr(data_obj, "disqualification", []) or [])
    warnings = list(getattr(data_obj, "warnings", []) or [])

    if disqualifications:
        reasons = tuple(format_eemeter_warning(w) for w in disqualifications)
        return DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=min_days,
            observed_days=observed_days,
            missing_interval_count=missing_count,
            missing_interval_pct=missing_pct,
            reasons=reasons,
        )

    warning_reasons = tuple(format_eemeter_warning(w) for w in warnings)
    status = DataSufficiencyStatus.WARNING if warning_reasons else DataSufficiencyStatus.PASS
    return DataSufficiencyReport(
        status=status,
        passed=True,
        min_required_days=min_days,
        observed_days=observed_days,
        missing_interval_count=missing_count,
        missing_interval_pct=missing_pct,
        reasons=warning_reasons,
    )


def _sanitize_param(value: Any) -> float | str | bool | None:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float, np.integer, np.floating)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    return str(value)


def extract_model_parameters(model: Any) -> tuple[str, dict[str, float | str | bool | None]]:
    """Extract ``(selected_model_name, parameters)`` from a fitted ``opendsm`` model."""
    submodels: dict[str, Any] = model.params.submodels
    if not submodels:
        raise ValueError("Fitted opendsm model contains no submodels.")

    model_types = [str(sub.model_type.value) for sub in submodels.values()]
    selected_model_name = model_types[0] if len(submodels) == 1 else f"multi:{len(submodels)}"

    params: dict[str, float | str | bool | None] = {
        "best_combination": str(getattr(model, "best_combination", "")),
        "n_submodels": float(len(submodels)),
    }
    for split_key, sub in submodels.items():
        prefix = f"{split_key}."
        coeffs = sub.coefficients
        params[f"{prefix}model_type"] = str(coeffs.model_type.value)
        params[f"{prefix}intercept"] = _sanitize_param(coeffs.intercept)
        for attr in ("hdd_bp", "hdd_beta", "hdd_k", "cdd_bp", "cdd_beta", "cdd_k"):
            val = getattr(coeffs, attr, None)
            if val is not None:
                params[f"{prefix}{attr}"] = _sanitize_param(val)
        params[f"{prefix}f_unc"] = _sanitize_param(sub.f_unc)

    return selected_model_name, params


def calendar_month_bounds(year: int, month: int) -> tuple[date, date]:
    """Return ``(period_start, period_end)`` with ``period_end > period_start``."""
    period_start = date(year, month, 1)
    period_end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return period_start, period_end
