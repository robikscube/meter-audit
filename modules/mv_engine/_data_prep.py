"""Pure deterministic adapters between frozen ``contracts`` and ``opendsm`` DataFrames.

Contains zero M&V regression or statistical estimation logic. Only performs unit
conversion (degC <-> degF), IANA timezone localization, window slicing, alignment,
and serialization-safe parameter extraction.
"""

from __future__ import annotations

import calendar
import math
from datetime import UTC, date, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from contracts import (
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    MeterPoint,
    MeterSeries,
    WeatherSeries,
)

DEFAULT_MIN_BASELINE_DAYS = 329
DEFAULT_MIN_BILLING_PERIODS = 12
DEFAULT_MAX_MISSING_PCT = 10.0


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


def _make_hourly_index(start: date, end_inclusive: date, tz: ZoneInfo) -> pd.DatetimeIndex:
    start_local = pd.Timestamp(year=start.year, month=start.month, day=start.day, hour=0, tz=tz)
    end_local = pd.Timestamp(
        year=end_inclusive.year,
        month=end_inclusive.month,
        day=end_inclusive.day,
        hour=23,
        tz=tz,
    )
    utc_range = pd.date_range(
        start=start_local.tz_convert("UTC"),
        end=end_local.tz_convert("UTC"),
        freq="h",
        tz="UTC",
    )
    return utc_range.tz_convert(tz)


def build_hourly_dataframe(
    meter: MeterSeries,
    weather: WeatherSeries,
    window_start: date | None,
    window_end: date | None,
    tz: ZoneInfo,
) -> tuple[pd.DataFrame, int, int]:
    """Build an hourly ``freq='h'`` tz-aware DataFrame with ``observed`` and ``temperature`` (degF).

    Constructs the continuous hourly grid in UTC before converting to ``tz`` so DST
    transitions never drop or crash on ambiguous/nonexistent local wall-clock times.
    Returns ``(df, total_expected_hours, missing_observed_hours)``.
    """
    selected_meter = _select_meter_points(meter, window_start, window_end, tz)
    if not selected_meter:
        raise ValueError("No hourly meter points fall within the requested date window.")

    if window_start is not None and window_end is not None:
        start, end, end_exclusive = slice_window_bounds(window_start, window_end)
        end_inclusive = end - timedelta(days=1) if end_exclusive else end
    else:
        start = selected_meter[0][0]
        end_inclusive = selected_meter[-1][0]

    if end_inclusive < start:
        raise ValueError("Requested hourly date window is empty after boundary alignment.")

    hourly_index = _make_hourly_index(start, end_inclusive, tz)

    observed_by_utc: dict[Any, float] = {}
    for _, point in selected_meter:
        if point.value is not None:
            key = point.timestamp.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
            observed_by_utc[key] = float(point.value)

    temp_by_utc: dict[Any, float] = {}
    for wp in weather.points:
        if wp.temperature_c is not None:
            key = wp.timestamp.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
            temp_by_utc[key] = celsius_to_fahrenheit(float(wp.temperature_c))

    observed_vals = [
        observed_by_utc.get(ts.tz_convert("UTC").to_pydatetime(), np.nan) for ts in hourly_index
    ]
    temp_vals = [
        temp_by_utc.get(ts.tz_convert("UTC").to_pydatetime(), np.nan) for ts in hourly_index
    ]

    df = pd.DataFrame(
        {"observed": observed_vals, "temperature": temp_vals},
        index=hourly_index,
        dtype="float64",
    )
    total_hours = len(hourly_index)
    missing_obs = int(df["observed"].isna().sum())
    return df, total_hours, missing_obs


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


def _iter_year_months(start_ym: tuple[int, int], end_ym: tuple[int, int]) -> list[tuple[int, int]]:
    items: list[tuple[int, int]] = []
    year, month = start_ym
    end_year, end_month = end_ym
    while (year, month) <= (end_year, end_month):
        items.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return items


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def compute_date_gaps(missing_dates: list[date]) -> tuple[DateGap, ...]:
    """Group sorted missing calendar dates into contiguous non-overlapping ``DateGap`` ranges."""
    if not missing_dates:
        return ()
    ordered = sorted(set(missing_dates))
    gaps: list[DateGap] = []
    run_start = ordered[0]
    run_end = ordered[0]
    for curr in ordered[1:]:
        if curr == run_end + timedelta(days=1):
            run_end = curr
        else:
            gaps.append(
                DateGap(
                    gap_start=run_start,
                    gap_end=run_end,
                    missing_days=(run_end - run_start).days + 1,
                )
            )
            run_start = curr
            run_end = curr
    gaps.append(
        DateGap(
            gap_start=run_start,
            gap_end=run_end,
            missing_days=(run_end - run_start).days + 1,
        )
    )
    return tuple(gaps)


def compute_missing_calendar_months(
    df: pd.DataFrame | None,
    *,
    window_start: date | None = None,
    window_end: date | None = None,
    expand_to_12_months: bool = False,
) -> tuple[str, ...]:
    """Return sorted unique ``YYYY-MM`` calendar months lacking any finite observed reading."""
    present_months: set[tuple[int, int]] = set()
    df_start: date | None = None
    df_end: date | None = None
    if df is not None and len(df) > 0:
        df_start = df.index.min().date()
        df_end = df.index.max().date()
        valid_mask = np.isfinite(df["observed"].to_numpy(dtype=float))
        for ts in df.index[valid_mask]:
            present_months.add((int(ts.year), int(ts.month)))

    span_start = window_start if window_start is not None else df_start
    span_end = window_end if window_end is not None else df_end
    if span_start is None or span_end is None:
        return ()
    if df_start is not None and df_start < span_start:
        span_start = df_start
    if df_end is not None and df_end > span_end:
        span_end = df_end

    start_ym = (span_start.year, span_start.month)
    end_ym = (span_end.year, span_end.month)
    if expand_to_12_months:
        twelfth_ym = _add_months(start_ym[0], start_ym[1], 11)
        if twelfth_ym > end_ym:
            end_ym = twelfth_ym

    expected_months = _iter_year_months(start_ym, end_ym)
    return tuple(f"{y:04d}-{m:02d}" for y, m in expected_months if (y, m) not in present_months)


def build_remediation_guidance(
    *,
    is_billing: bool,
    is_hourly: bool = False,
    observed_days: int,
    min_required_days: int,
    observed_billing_periods: int | None,
    min_required_billing_periods: int | None,
    observed_hours: int | None = None,
    min_required_hours: int | None = None,
    missing_calendar_months: tuple[str, ...],
    date_gaps: tuple[DateGap, ...],
) -> str:
    """Build plain-English remediation instructions for insufficient baseline data."""
    parts: list[str] = []
    if is_hourly and observed_hours is not None and min_required_hours is not None:
        shortfall = max(0, min_required_hours - observed_hours)
        hour_msg = (
            f"Observed {observed_hours} of {min_required_hours} required valid hourly readings"
        )
        if shortfall > 0:
            hour_msg += f" (add at least {shortfall} more valid hour(s))."
        else:
            hour_msg += "."
        parts.append(hour_msg)
    elif (
        is_billing
        and observed_billing_periods is not None
        and min_required_billing_periods is not None
    ):
        shortfall = max(0, min_required_billing_periods - observed_billing_periods)
        bill_msg = (
            f"Observed {observed_billing_periods} of {min_required_billing_periods} "
            "required monthly billing periods"
        )
        if shortfall > 0:
            bill_msg += f" (add at least {shortfall} more monthly utility bill(s))."
        else:
            bill_msg += "."
        parts.append(bill_msg)
    else:
        shortfall = max(0, min_required_days - observed_days)
        parts.append(
            f"Observed {observed_days} of {min_required_days} required valid daily readings"
            + (f" (add at least {shortfall} more valid day(s))." if shortfall > 0 else ".")
        )

    if missing_calendar_months:
        months_str = ", ".join(missing_calendar_months)
        parts.append(f"Missing calendar month(s): {months_str}.")

    if date_gaps:
        top_gaps = sorted(date_gaps, key=lambda g: g.missing_days, reverse=True)[:5]
        gap_strs = [
            f"{g.gap_start.isoformat()} to {g.gap_end.isoformat()} ({g.missing_days} day(s))"
            for g in top_gaps
        ]
        parts.append("Largest missing date gap(s): " + "; ".join(gap_strs) + ".")

    parts.append(
        "Upload the missing pre-retrofit utility readings to qualify for an audit-grade "
        "CalTRACK/opendsm baseline. No counterfactual or savings estimates can be emitted "
        "until sufficiency passes."
    )
    return " ".join(parts)


def format_sufficiency_error(report: DataSufficiencyReport) -> str:
    """Format a failed ``DataSufficiencyReport`` into an actionable error message."""
    chunks: list[str] = ["; ".join(report.reasons)]
    if report.remediation_guidance:
        chunks.append(report.remediation_guidance)
    return " ".join(chunks)


def build_sufficiency_report(
    data_obj: Any,
    *,
    total_intervals: int,
    missing_intervals: int,
    is_billing: bool = False,
    is_hourly: bool = False,
    window_start: date | None = None,
    window_end: date | None = None,
) -> DataSufficiencyReport:
    """Construct a frozen ``DataSufficiencyReport`` with V2/V2.1 actionable gap diagnostics."""
    min_days = int(getattr(data_obj.settings.sufficiency, "min_baseline_length", 329))
    min_days = max(1, min_days)
    df = data_obj.df

    missing_count = max(0, missing_intervals)
    missing_pct = (missing_count / total_intervals) * 100.0 if total_intervals > 0 else 0.0
    missing_pct = min(100.0, max(0.0, missing_pct))

    observed_hours: int | None = None
    min_required_hours: int | None = None
    extra_disq_reasons: list[str] = []

    if is_hourly:
        observed_hours = max(0, total_intervals - missing_count)
        min_required_hours = max(1, min_days * 24)
        if df is not None and len(df) > 0:
            valid_mask = np.isfinite(df["observed"].to_numpy(dtype=float))
            observed_days = len({ts.date() for ts in df.index[valid_mask]})
        else:
            observed_days = 0
        observed_billing_periods: int | None = None
        min_required_billing_periods: int | None = None
        if missing_pct > DEFAULT_MAX_MISSING_PCT:
            extra_disq_reasons.append(
                f"Hourly missing interval coverage ({missing_pct:.2f}%) exceeds "
                f"maximum allowed {DEFAULT_MAX_MISSING_PCT:.1f}% (< 90% coverage)."
            )
        if observed_hours < min_required_hours:
            extra_disq_reasons.append(
                f"Insufficient valid hourly readings ({observed_hours} < {min_required_hours})."
            )
    elif is_billing:
        observed_days = int(len(df)) if df is not None else 0
        observed_billing_periods = max(0, total_intervals - missing_count)
        min_required_billing_periods = DEFAULT_MIN_BILLING_PERIODS
    else:
        observed_days = max(0, total_intervals - missing_count)
        observed_billing_periods = None
        min_required_billing_periods = None

    disqualifications = list(getattr(data_obj, "disqualification", []) or [])
    warnings = list(getattr(data_obj, "warnings", []) or [])
    passed = (not disqualifications) and (not extra_disq_reasons)

    date_gaps: tuple[DateGap, ...] = ()
    if (is_hourly or not is_billing) and df is not None and len(df) > 0:
        missing_mask = ~np.isfinite(df["observed"].to_numpy(dtype=float))
        missing_dates = [ts.date() for ts in df.index[missing_mask]]
        date_gaps = compute_date_gaps(missing_dates)

    # For billing windows, check calendar months with no bill reading; for failed baselines,
    # expand to the full 12-month cycle starting at the first observed month so missing
    # tail months (e.g. Syracuse summer 2022-07) are explicitly named.
    missing_calendar_months = compute_missing_calendar_months(
        df,
        window_start=window_start,
        window_end=window_end,
        expand_to_12_months=not passed,
    )

    if not passed:
        reasons = tuple(
            [format_eemeter_warning(w) for w in disqualifications] + extra_disq_reasons
        )
        guidance = build_remediation_guidance(
            is_billing=is_billing,
            is_hourly=is_hourly,
            observed_days=observed_days,
            min_required_days=min_days,
            observed_billing_periods=observed_billing_periods,
            min_required_billing_periods=min_required_billing_periods,
            observed_hours=observed_hours,
            min_required_hours=min_required_hours,
            missing_calendar_months=missing_calendar_months,
            date_gaps=date_gaps,
        )
        return DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=min_days,
            observed_days=observed_days,
            missing_interval_count=missing_count,
            missing_interval_pct=missing_pct,
            reasons=reasons,
            missing_calendar_months=missing_calendar_months,
            date_gaps=date_gaps,
            observed_billing_periods=observed_billing_periods,
            min_required_billing_periods=min_required_billing_periods,
            observed_hours=observed_hours,
            min_required_hours=min_required_hours,
            remediation_guidance=guidance,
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
        missing_calendar_months=missing_calendar_months,
        date_gaps=date_gaps,
        observed_billing_periods=observed_billing_periods,
        min_required_billing_periods=min_required_billing_periods,
        observed_hours=observed_hours,
        min_required_hours=min_required_hours,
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


def extract_hourly_model_parameters(model: Any) -> tuple[str, dict[str, float | str | bool | None]]:
    """Extract ``(selected_model_name, parameters)`` from a fitted ``opendsm`` ``HourlyModel``."""
    settings = getattr(model, "settings", None)
    base_model = getattr(getattr(settings, "base_model", None), "value", None)
    scaling = getattr(getattr(settings, "scaling_method", None), "value", None)
    train_features = list(getattr(model, "_ts_features", []) or [])
    temporal_df = getattr(model, "_df_temporal_clusters", None)
    n_clusters = (
        int(temporal_df["temporal_cluster"].nunique())
        if temporal_df is not None and "temporal_cluster" in temporal_df.columns
        else None
    )
    bin_edges = getattr(model, "_T_bin_edges", None)
    n_temp_bins = max(0, len(bin_edges) - 1) if bin_edges is not None else None
    inner_model = getattr(model, "_model", None)
    coef = getattr(inner_model, "coef_", None)
    intercept = getattr(inner_model, "intercept_", None)
    metrics = getattr(model, "baseline_metrics", None)
    num_params = getattr(metrics, "num_model_params", None)

    params: dict[str, float | str | bool | None] = {
        "base_model": str(base_model) if base_model is not None else None,
        "scaling_method": str(scaling) if scaling is not None else None,
        "train_features": ",".join(str(f) for f in train_features),
        "n_features": float(len(coef)) if coef is not None else None,
        "n_temporal_clusters": float(n_clusters) if n_clusters is not None else None,
        "n_temperature_bins": float(n_temp_bins) if n_temp_bins is not None else None,
        "num_model_params": _sanitize_param(num_params),
        "intercept": _sanitize_param(float(np.asarray(intercept).ravel()[0]))
        if intercept is not None
        else None,
        "uncertainty_alpha": _sanitize_param(getattr(settings, "uncertainty_alpha", None)),
    }
    return "hourly_non_solar", params


def calendar_month_bounds(year: int, month: int) -> tuple[date, date]:
    """Return ``(period_start, period_end)`` with ``period_end > period_start``."""
    period_start = date(year, month, 1)
    period_end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return period_start, period_end
