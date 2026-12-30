"""Gap detection, robust outlier/flatline flagging, Section 9 zero-dropout detection,
and CalTRACK sufficiency pre-screen (monthly, daily, and hourly AMI).

Golden Rule: flag and log only — never interpolate, impute, or fabricate meter values.
"""

from __future__ import annotations

import calendar
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from contracts import (
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    DateGapReason,
    FuelType,
    Granularity,
    MeterPoint,
    MeterScope,
    WeatherSeries,
    ZeroDropoutSpan,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.timestamps import AlignedRow

_MIN_OUTLIER_SAMPLE = 6
_MAD_MODIFIED_Z_THRESHOLD = 3.5
_MAD_SCALE_FACTOR = 0.6745
_IQR_MULTIPLIER = 1.5
_FLATLINE_RUN_LENGTH = 3
_ZERO_RUN_MIN_DAYS = 3
_COMPANION_DROPOUT_FLOOR_KWH = 1e-4
_COMPANION_ACTIVE_MEDIAN_MIN_KWH = 0.1
_COLD_HEATING_THRESHOLD_C = 10.0
_WARM_SEASON_THRESHOLD_C = 15.0
_MAX_BILLING_PERIOD_DAYS = 70
_MAX_MISSING_PCT = 10.0
_HOURLY_COVERAGE_RATIO = 0.90
_MAX_NEGATIVE_PCT_FAIL = 5.0
_MIN_REQUIRED_BILLING_PERIODS = 12


@dataclass(frozen=True)
class QualityAssessment:
    """Outputs of deterministic quality flagging and sufficiency evaluation."""

    points: tuple[MeterPoint, ...]
    date_start: date
    date_end: date
    total_intervals: int
    missing_interval_count: int
    outlier_timestamps: tuple[datetime, ...]
    sufficiency: DataSufficiencyReport
    zero_dropout_spans: tuple[ZeroDropoutSpan, ...] = ()


def _month_index(year: int, month: int) -> int:
    return year * 12 + (month - 1)


def _index_to_ym(index: int) -> str:
    year = index // 12
    month = (index % 12) + 1
    return f"{year:04d}-{month:02d}"


def _ym_bounds(ym_index: int) -> tuple[date, date]:
    year = ym_index // 12
    month = (ym_index % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _compress_dates_to_gaps(
    missing_dates: Sequence[date],
    *,
    reasons_by_date: Mapping[date, DateGapReason] | None = None,
) -> tuple[DateGap, ...]:
    """Compress dates into strictly sorted non-overlapping DateGaps split by reason."""
    if not missing_dates:
        return ()
    ordered = sorted(set(missing_dates))
    reasons = reasons_by_date or {}
    gaps: list[DateGap] = []
    run_start = ordered[0]
    run_end = ordered[0]
    run_reason: DateGapReason = reasons.get(run_start, "explicit_missing")
    for curr in ordered[1:]:
        curr_reason: DateGapReason = reasons.get(curr, "explicit_missing")
        if curr == run_end + timedelta(days=1) and curr_reason == run_reason:
            run_end = curr
        else:
            gaps.append(
                DateGap(
                    gap_start=run_start,
                    gap_end=run_end,
                    missing_days=(run_end - run_start).days + 1,
                    reason=run_reason,
                )
            )
            run_start = curr
            run_end = curr
            run_reason = curr_reason
    gaps.append(
        DateGap(
            gap_start=run_start,
            gap_end=run_end,
            missing_days=(run_end - run_start).days + 1,
            reason=run_reason,
        )
    )
    return tuple(gaps)


def _merge_date_gaps(gaps: Sequence[DateGap]) -> tuple[DateGap, ...]:
    """Sort and merge overlapping or adjacent DateGap spans with matching reason."""
    if not gaps:
        return ()
    ordered = sorted(gaps, key=lambda g: (g.gap_start, g.gap_end))
    merged: list[DateGap] = [ordered[0]]
    for curr in ordered[1:]:
        prev = merged[-1]
        overlaps = curr.gap_start <= prev.gap_end
        adjacent_same_reason = (
            curr.gap_start == prev.gap_end + timedelta(days=1) and curr.reason == prev.reason
        )
        if overlaps or adjacent_same_reason:
            new_end = max(prev.gap_end, curr.gap_end)
            span_days = (new_end - prev.gap_start).days + 1
            if overlaps:
                overlap_days = (min(prev.gap_end, curr.gap_end) - curr.gap_start).days + 1
                combined_missing = min(
                    span_days,
                    prev.missing_days + curr.missing_days - overlap_days,
                )
            else:
                combined_missing = min(span_days, prev.missing_days + curr.missing_days)
            merged_reason = prev.reason if prev.reason == curr.reason else "explicit_missing"
            merged[-1] = DateGap(
                gap_start=prev.gap_start,
                gap_end=new_end,
                missing_days=combined_missing,
                reason=merged_reason,
            )
        else:
            merged.append(curr)
    return tuple(merged)


def _full_months_in_range(start: date, end: date) -> list[str]:
    """Return all YYYY-MM calendar months fully contained within `[start, end]`."""
    if end < start:
        return []
    start_idx = _month_index(start.year, start.month)
    end_idx = _month_index(end.year, end.month)
    months: list[str] = []
    for ym_idx in range(start_idx, end_idx + 1):
        m_start, m_end = _ym_bounds(ym_idx)
        if m_start >= start and m_end <= end:
            months.append(_index_to_ym(ym_idx))
    return months


def _build_daily_weather_map(weather_series: WeatherSeries | None) -> dict[date, float]:
    """Aggregate weather observations to daily mean temperature in degC."""
    if weather_series is None:
        return {}
    buckets: dict[date, list[float]] = defaultdict(list)
    for pt in weather_series.points:
        if pt.temperature_c is not None:
            buckets[pt.timestamp.date()].append(float(pt.temperature_c))
    return {d: float(sum(vals) / len(vals)) for d, vals in buckets.items() if vals}


def _detect_zero_dropouts(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    *,
    fuel_type: FuelType,
    meter_scope: MeterScope,
    weather_series: WeatherSeries | None,
    audit: AuditTrailBuilder,
) -> tuple[set[int], dict[date, DateGapReason], tuple[ZeroDropoutSpan, ...]]:
    """Apply PRD Section 9 & CalTRACK §2.2.1.4 zero-dropout detection and disambiguation.

    Returns `(nulled_row_indices, gap_reasons_by_date, zero_dropout_spans)`.
    """
    nulled_indices: set[int] = set()
    gap_reasons: dict[date, DateGapReason] = {}
    spans: list[ZeroDropoutSpan] = []

    # Case 1: Whole-building electricity -> exact 0.0 intervals always nulled (CalTRACK §2.2.1.4)
    if meter_scope == "whole_building" and fuel_type == FuelType.ELECTRICITY:
        zero_indices = [
            idx for idx, row in enumerate(rows) if row.value is not None and row.value == 0.0
        ]
        if zero_indices:
            for idx in zero_indices:
                nulled_indices.add(idx)
                gap_reasons[rows[idx].timestamp.date()] = "zero_electricity_to_null"
            audit.record(
                "zero_electricity_to_null",
                (
                    f"CalTRACK §2.2.1.4: converted {len(zero_indices)} exact 0.0 whole-building "
                    "electricity interval(s) to null (counted as missing; no imputation)."
                ),
                source_field="value",
                target_field="value",
                affected_rows=len(zero_indices),
            )
            # Compress contiguous zero days into ZeroDropoutSpan records
            zero_dates = sorted({rows[i].timestamp.date() for i in zero_indices})
            if zero_dates:
                run_start = zero_dates[0]
                run_end = zero_dates[0]
                for d in zero_dates[1:]:
                    if d == run_end + timedelta(days=1):
                        run_end = d
                    else:
                        span_days = (run_end - run_start).days + 1
                        spans.append(
                            ZeroDropoutSpan(
                                span_start=run_start,
                                span_end=run_end,
                                zero_days=span_days,
                                classification="meter_dropout_zero_filled",
                                converted_to_null=True,
                                evidence=(
                                    "Whole-building electricity exact 0.0 reading(s) nulled per "
                                    "CalTRACK §2.2.1.4."
                                ),
                            )
                        )
                        run_start = d
                        run_end = d
                spans.append(
                    ZeroDropoutSpan(
                        span_start=run_start,
                        span_end=run_end,
                        zero_days=(run_end - run_start).days + 1,
                        classification="meter_dropout_zero_filled",
                        converted_to_null=True,
                        evidence=(
                            "Whole-building electricity exact 0.0 reading(s) nulled per "
                            "CalTRACK §2.2.1.4."
                        ),
                    )
                )
        return nulled_indices, gap_reasons, tuple(spans)

    # Case 2: Sub-meter OR natural gas -> classify contiguous exact-0.0 runs >= 3 days
    day_to_indices: dict[date, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        day_to_indices[row.timestamp.date()].append(idx)

    # Determine which calendar days are exact-0.0 across all valid readings on that day
    zero_day_set: set[date] = set()
    active_dates: list[date] = []
    companion_names: list[str] = sorted(
        {name for row in rows for name, _ in row.companion_values}
    )
    companion_daily: dict[str, dict[date, list[float]]] = {
        name: defaultdict(list) for name in companion_names
    }
    companion_active_values: dict[str, list[float]] = {name: [] for name in companion_names}

    for d, idxs in day_to_indices.items():
        valid_vals: list[float] = []
        for i in idxs:
            val = rows[i].value
            if val is not None:
                valid_vals.append(float(val))
        if valid_vals:
            if all(v == 0.0 for v in valid_vals):
                zero_day_set.add(d)
            if any(v > 0.0 for v in valid_vals):
                active_dates.append(d)
        for i in idxs:
            for c_name, c_val in rows[i].companion_values:
                if c_val is not None:
                    fval = float(c_val)
                    companion_daily[c_name][d].append(fval)
                    if fval > _COMPANION_DROPOUT_FLOOR_KWH:
                        companion_active_values[c_name].append(fval)

    active_dates.sort()
    weather_daily = _build_daily_weather_map(weather_series)

    # Group consecutive calendar zero days into runs
    sorted_zero_days = sorted(zero_day_set)
    candidate_runs: list[tuple[date, date, list[date]]] = []
    if granularity == Granularity.MONTHLY:
        # Monthly billing rows with 0.0 covering >= 3 days
        for d in sorted_zero_days:
            idxs = day_to_indices[d]
            row = rows[idxs[0]]
            if row.end_timestamp is not None:
                r_end = row.end_timestamp.date() - timedelta(days=1)
            else:
                last_dom = calendar.monthrange(d.year, d.month)[1]
                r_end = date(d.year, d.month, last_dom)
            if (r_end - d).days + 1 >= _ZERO_RUN_MIN_DAYS:
                span_dates = [
                    d + timedelta(days=offset) for offset in range((r_end - d).days + 1)
                ]
                candidate_runs.append((d, r_end, span_dates))
    elif sorted_zero_days:
        run_days: list[date] = [sorted_zero_days[0]]
        for d in sorted_zero_days[1:]:
            if d == run_days[-1] + timedelta(days=1):
                run_days.append(d)
            else:
                if len(run_days) >= _ZERO_RUN_MIN_DAYS:
                    candidate_runs.append((run_days[0], run_days[-1], list(run_days)))
                run_days = [d]
        if len(run_days) >= _ZERO_RUN_MIN_DAYS:
            candidate_runs.append((run_days[0], run_days[-1], list(run_days)))

    for span_start, span_end, run_dates in candidate_runs:
        zero_day_count = len(run_dates)

        # (a) Cross-channel baseload check (ADC zero-floor applies to companion channels only)
        dropped_companions: list[tuple[str, float, float]] = []
        for c_name in companion_names:
            active_vals = companion_active_values[c_name]
            if not active_vals:
                continue
            active_median = float(np.median(np.array(active_vals, dtype=np.float64)))
            if active_median < _COMPANION_ACTIVE_MEDIAN_MIN_KWH:
                continue
            obs_days = [d for d in run_dates if companion_daily[c_name].get(d)]
            if not obs_days:
                continue
            span_vals = [val for d in obs_days for val in companion_daily[c_name][d]]
            if all(val <= _COMPANION_DROPOUT_FLOOR_KWH for val in span_vals):
                dropped_companions.append((c_name, active_median, max(span_vals)))

        if dropped_companions:
            tokenizer = audit.pii_tokenizer
            companion_details = "; ".join(
                f"{tokenizer.scrub_text(c_name) if tokenizer is not None else c_name} "
                f"(active_median={med:.4f} kWh, max={s_max:.6f} kWh)"
                for c_name, med, s_max in dropped_companions
            )
            evidence = (
                f"Cross-channel baseload dropout: companion channel(s) {companion_details} "
                f"remained <= 1e-4 kWh "
                f"(active_median >= {_COMPANION_ACTIVE_MEDIAN_MIN_KWH:g} kWh) across "
                f"{span_start.isoformat()} to {span_end.isoformat()} ({zero_day_count} days)."
            )
            spans.append(
                ZeroDropoutSpan(
                    span_start=span_start,
                    span_end=span_end,
                    zero_days=zero_day_count,
                    classification="meter_dropout_zero_filled",
                    converted_to_null=True,
                    evidence=evidence,
                )
            )
            for d in run_dates:
                gap_reasons[d] = "meter_dropout_zero_filled"
                for idx in day_to_indices.get(d, ()):
                    if rows[idx].value == 0.0:
                        nulled_indices.add(idx)
            audit.record(
                "meter_dropout_zero_filled",
                f"Flagged and nulled {zero_day_count}-day zero-filled dropout ({evidence})",
                source_field="value",
                target_field="value",
                affected_rows=sum(1 for d in run_dates for i in day_to_indices.get(d, ())),
            )
            continue

        # (b) Weather-contextual check
        had_prior_active = any(d < span_start for d in active_dates)
        temps = [weather_daily[d] for d in run_dates if d in weather_daily]
        if temps:
            mean_temp = float(sum(temps) / len(temps))
            cold_days = sum(1 for t in temps if t < _COLD_HEATING_THRESHOLD_C)
            warm_days = sum(1 for t in temps if t >= _WARM_SEASON_THRESHOLD_C)
            if had_prior_active and cold_days > 0 and (
                mean_temp < _COLD_HEATING_THRESHOLD_C or cold_days >= _ZERO_RUN_MIN_DAYS
            ):
                evidence = (
                    f"Weather-contextual dropout: persistent exact 0.0 across {cold_days} cold "
                    f"day(s) (<{_COLD_HEATING_THRESHOLD_C:.0f} degC; mean {mean_temp:.1f} degC) "
                    f"following prior active consumption."
                )
                spans.append(
                    ZeroDropoutSpan(
                        span_start=span_start,
                        span_end=span_end,
                        zero_days=zero_day_count,
                        classification="suspected_meter_dropout",
                        converted_to_null=True,
                        evidence=evidence,
                    )
                )
                for d in run_dates:
                    gap_reasons[d] = "suspected_meter_dropout"
                    for idx in day_to_indices.get(d, ()):
                        if rows[idx].value == 0.0:
                            nulled_indices.add(idx)
                audit.record(
                    "suspected_meter_dropout",
                    f"Flagged and nulled {zero_day_count}-day suspected dropout ({evidence})",
                    source_field="value",
                    target_field="value",
                    affected_rows=sum(1 for d in run_dates for i in day_to_indices.get(d, ())),
                )
                continue

            if mean_temp >= _WARM_SEASON_THRESHOLD_C or warm_days == len(temps):
                evidence = (
                    f"Valid seasonal zero preserved: warm outdoor conditions "
                    f"(mean {mean_temp:.1f} degC, {warm_days}/{len(temps)} day(s) "
                    f">={_WARM_SEASON_THRESHOLD_C:.0f} degC) with no companion channel dropout."
                )
            else:
                evidence = (
                    f"Zero run preserved: mild/transition outdoor temps "
                    f"(mean {mean_temp:.1f} degC, prior_active={had_prior_active}) "
                    "without companion dropout or cold-weather dropout trigger."
                )
        else:
            evidence = (
                "Zero run preserved: no companion channel dropout detected and no overlapping "
                "weather series supplied for cold-weather plausibility screening."
            )

        spans.append(
            ZeroDropoutSpan(
                span_start=span_start,
                span_end=span_end,
                zero_days=zero_day_count,
                classification="valid_seasonal_zero",
                converted_to_null=False,
                evidence=evidence,
            )
        )
        audit.record(
            "valid_seasonal_zero",
            (
                f"Preserved {zero_day_count}-day exact 0.0 span "
                f"({span_start.isoformat()} to {span_end.isoformat()}): {evidence}"
            ),
            source_field="value",
            target_field="value",
            affected_rows=zero_day_count,
        )

    return nulled_indices, gap_reasons, tuple(spans)


def _compute_actionable_diagnostics(
    points: Sequence[MeterPoint],
    granularity: Granularity,
    *,
    observed_days: int,
    min_required_days: int,
    gap_reasons_by_date: Mapping[date, DateGapReason] | None = None,
) -> tuple[
    tuple[str, ...],
    tuple[DateGap, ...],
    int | None,
    int | None,
    int | None,
    int | None,
]:
    """Compute missing months, reason-tagged date gaps, billing counts, and hourly counts."""
    first_date = points[0].timestamp.date()
    last_point = points[-1]
    reasons_map = gap_reasons_by_date or {}

    if granularity in {Granularity.DAILY, Granularity.HOURLY}:
        last_date = last_point.timestamp.date()
        valid_dates = {p.timestamp.date() for p in points if p.value is not None}
        total_span = (last_date - first_date).days + 1
        missing_dates = [
            d
            for offset in range(total_span)
            if (d := first_date + timedelta(days=offset)) not in valid_dates
        ]
        # Include any partial day where intervals were explicitly nulled by zero-dropout logic
        for zd_date in reasons_map:
            if first_date <= zd_date <= last_date and zd_date not in missing_dates:
                # Only treat as full-day missing gap when whole day is missing
                day_pts = [p for p in points if p.timestamp.date() == zd_date]
                if day_pts and all(p.value is None for p in day_pts):
                    missing_dates.append(zd_date)

        date_gaps = _compress_dates_to_gaps(missing_dates, reasons_by_date=reasons_map)

        valid_ym_indices = {_month_index(d.year, d.month) for d in valid_dates}
        first_ym = _month_index(first_date.year, first_date.month)
        last_ym = _month_index(last_date.year, last_date.month)
        missing_ym_indices: set[int] = {
            ym for ym in range(first_ym, last_ym + 1) if ym not in valid_ym_indices
        }

        if observed_days < min_required_days:
            horizon_end = first_date + timedelta(days=min_required_days - 1)
            horizon_ym = _month_index(horizon_end.year, horizon_end.month)
            for ym in range(last_ym + 1, horizon_ym + 1):
                missing_ym_indices.add(ym)

        missing_months = tuple(_index_to_ym(ym) for ym in sorted(missing_ym_indices))

        if granularity == Granularity.HOURLY:
            observed_hours = sum(1 for p in points if p.value is not None)
            min_required_hours = math.ceil(min_required_days * 24 * _HOURLY_COVERAGE_RATIO)
            return missing_months, date_gaps, None, None, observed_hours, min_required_hours
        return missing_months, date_gaps, None, None, None, None

    # Monthly / billing granularity
    observed_billing = sum(1 for p in points if p.value is not None)
    min_billing = _MIN_REQUIRED_BILLING_PERIODS
    has_end = any(p.end_timestamp is not None for p in points)

    if has_end:
        raw_gaps: list[DateGap] = []
        missing_ym_set: set[str] = set()
        for idx, pt in enumerate(points):
            if pt.value is None and pt.end_timestamp is not None:
                gap_end = pt.end_timestamp.date() - timedelta(days=1)
                if gap_end >= pt.timestamp.date():
                    raw_gaps.append(
                        DateGap(
                            gap_start=pt.timestamp.date(),
                            gap_end=gap_end,
                            missing_days=(gap_end - pt.timestamp.date()).days + 1,
                            reason=reasons_map.get(pt.timestamp.date(), "explicit_missing"),
                        )
                    )
                    missing_ym_set.update(_full_months_in_range(pt.timestamp.date(), gap_end))
            if idx > 0:
                prev_end = points[idx - 1].end_timestamp
                if prev_end is not None:
                    gap_days = (pt.timestamp - prev_end).days
                    if gap_days >= 25:
                        g_start = prev_end.date()
                        g_end = pt.timestamp.date() - timedelta(days=1)
                        if g_end >= g_start:
                            raw_gaps.append(
                                DateGap(
                                    gap_start=g_start,
                                    gap_end=g_end,
                                    missing_days=(g_end - g_start).days + 1,
                                    reason="explicit_missing",
                                )
                            )
                            missing_ym_set.update(_full_months_in_range(g_start, g_end))

        date_gaps = _merge_date_gaps(raw_gaps)
        first_ym = _month_index(first_date.year, first_date.month)
        last_end_date = (
            last_point.end_timestamp.date()
            if last_point.end_timestamp is not None
            else last_point.timestamp.date()
        )
        last_ym = _month_index(last_end_date.year, last_end_date.month)
        if observed_billing < min_billing:
            target_last_ym = first_ym + min_billing - 1
            for ym in range(last_ym + 1, target_last_ym + 1):
                missing_ym_set.add(_index_to_ym(ym))

        return tuple(sorted(missing_ym_set)), date_gaps, observed_billing, min_billing, None, None

    # Single-timestamp monthly series
    first_ym = _month_index(first_date.year, first_date.month)
    last_date = last_point.timestamp.date()
    last_ym = _month_index(last_date.year, last_date.month)
    valid_ym_indices = {
        _month_index(p.timestamp.year, p.timestamp.month) for p in points if p.value is not None
    }
    interior_missing_yms = [
        ym for ym in range(first_ym, last_ym + 1) if ym not in valid_ym_indices
    ]

    all_missing_yms: set[int] = set(interior_missing_yms)
    if observed_billing < min_billing:
        target_last_ym = first_ym + min_billing - 1
        for ym in range(last_ym + 1, target_last_ym + 1):
            all_missing_yms.add(ym)

    interior_gaps: list[DateGap] = []
    for ym in interior_missing_yms:
        m_start, m_end = _ym_bounds(ym)
        m_reason: DateGapReason = reasons_map.get(m_start, "explicit_missing")
        interior_gaps.append(
            DateGap(
                gap_start=m_start,
                gap_end=m_end,
                missing_days=(m_end - m_start).days + 1,
                reason=m_reason,
            )
        )

    return (
        tuple(_index_to_ym(ym) for ym in sorted(all_missing_yms)),
        _merge_date_gaps(interior_gaps),
        observed_billing,
        min_billing,
        None,
        None,
    )


def _format_remediation_guidance(
    granularity: Granularity,
    *,
    observed_days: int,
    min_required_days: int,
    observed_billing_periods: int | None,
    min_required_billing_periods: int | None,
    observed_hours: int | None,
    min_required_hours: int | None,
    missing_calendar_months: tuple[str, ...],
    date_gaps: tuple[DateGap, ...],
    zero_dropout_spans: tuple[ZeroDropoutSpan, ...],
    fail_reasons: Sequence[str],
) -> str | None:
    """Build deterministic plain-English guidance distinguishing missing vs zero-dropout spans."""
    has_deficit = (
        bool(fail_reasons)
        or bool(missing_calendar_months)
        or bool(date_gaps)
        or any(s.converted_to_null for s in zero_dropout_spans)
        or (
            observed_billing_periods is not None
            and min_required_billing_periods is not None
            and observed_billing_periods < min_required_billing_periods
        )
        or (
            observed_hours is not None
            and min_required_hours is not None
            and observed_hours < min_required_hours
        )
    )
    if not has_deficit:
        return None

    parts: list[str] = []
    if granularity == Granularity.MONTHLY and observed_billing_periods is not None:
        required_bp = min_required_billing_periods or _MIN_REQUIRED_BILLING_PERIODS
        if observed_billing_periods < required_bp:
            deficit = required_bp - observed_billing_periods
            parts.append(
                f"Observed {observed_billing_periods} of {required_bp} required monthly billing "
                f"periods (add {deficit} more valid bill(s))."
            )
    elif granularity == Granularity.HOURLY and observed_hours is not None:
        req_hours = min_required_hours or math.ceil(min_required_days * 24 * _HOURLY_COVERAGE_RATIO)
        if observed_hours < req_hours:
            deficit_h = req_hours - observed_hours
            parts.append(
                f"Observed {observed_hours} valid hour(s), below the {req_hours}-hour "
                f"annual AMI requirement (add at least {deficit_h} more valid hour(s))."
            )
    elif observed_days < min_required_days:
        deficit_days = min_required_days - observed_days
        parts.append(
            f"Observed span is {observed_days} day(s), below the {min_required_days}-day "
            f"baseline requirement (add at least {deficit_days} more day(s))."
        )

    if missing_calendar_months:
        sample = ", ".join(missing_calendar_months[:12])
        suffix = (
            f" (+{len(missing_calendar_months) - 12} more)"
            if len(missing_calendar_months) > 12
            else ""
        )
        parts.append(f"Add utility data for missing calendar month(s): {sample}{suffix}.")

    explicit_gaps = [g for g in date_gaps if g.reason == "explicit_missing"]
    dropout_gaps = [g for g in date_gaps if g.reason != "explicit_missing"]

    if explicit_gaps:
        gap_labels = [
            (
                f"{g.gap_start.isoformat()} ({g.missing_days} day)"
                if g.gap_start == g.gap_end
                else f"{g.gap_start.isoformat()} to {g.gap_end.isoformat()} ({g.missing_days} days)"
            )
            for g in explicit_gaps[:5]
        ]
        suffix = f" (+{len(explicit_gaps) - 5} more gap(s))" if len(explicit_gaps) > 5 else ""
        parts.append(f"Fill contiguous data gap(s): {'; '.join(gap_labels)}{suffix}.")

    if dropout_gaps:
        d_labels = [
            f"{g.gap_start.isoformat()} to {g.gap_end.isoformat()} ({g.missing_days} days, "
            f"{g.reason})"
            for g in dropout_gaps[:5]
        ]
        parts.append(f"Review zero-dropout span(s) nulled as missing: {'; '.join(d_labels)}.")
    else:
        nulled_spans = [s for s in zero_dropout_spans if s.converted_to_null]
        if nulled_spans:
            s_labels = [
                (
                    f"{s.span_start.isoformat()}"
                    if s.span_start == s.span_end
                    else f"{s.span_start.isoformat()} to {s.span_end.isoformat()}"
                )
                for s in nulled_spans[:5]
            ]
            suffix = (
                f" (+{len(nulled_spans) - 5} more span(s))"
                if len(nulled_spans) > 5
                else ""
            )
            parts.append(
                f"Review zero-dropout span(s) nulled as missing: {'; '.join(s_labels)}{suffix}."
            )

    preserved_zeros = [s for s in zero_dropout_spans if not s.converted_to_null]
    if preserved_zeros and (explicit_gaps or dropout_gaps or fail_reasons):
        p_labels = [
            f"{s.span_start.isoformat()} to {s.span_end.isoformat()}" for s in preserved_zeros[:3]
        ]
        parts.append(
            f"Valid seasonal zero span(s) preserved (not nulled): {'; '.join(p_labels)}."
        )

    if not parts and fail_reasons:
        parts.append(
            "Resolve the reported data-quality issue(s) before fitting an audit-grade baseline: "
            + " ".join(fail_reasons)
        )

    if not parts:
        return None
    return " ".join(parts)


def _detect_gaps(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    *,
    extra_missing_indices: set[int],
    audit: AuditTrailBuilder,
) -> tuple[int, int, int]:
    """Return `(total_intervals, missing_interval_count, long_billing_periods)`."""
    null_value_rows = sum(
        1
        for idx, r in enumerate(rows)
        if idx in extra_missing_indices or r.value is None or r.value < 0.0
    )
    long_billing_periods = 0

    if granularity == Granularity.HOURLY:
        first_ts = rows[0].timestamp
        last_ts = rows[-1].timestamp
        expected_hours = max(1, int((last_ts - first_ts).total_seconds() // 3600) + 1)
        observed_ts_hours = {
            int((r.timestamp - first_ts).total_seconds() // 3600) for r in rows
        }
        omitted_hours = max(0, expected_hours - len(observed_ts_hours))
        if omitted_hours > 0:
            audit.record(
                "gap_detection",
                (
                    f"Detected {omitted_hours} omitted hourly interval(s) between "
                    f"{first_ts.isoformat()} and {last_ts.isoformat()} (no imputation)."
                ),
                affected_rows=omitted_hours,
            )
        total = max(expected_hours, len(rows))
        missing = min(total, omitted_hours + null_value_rows)
        return total, missing, 0

    if granularity == Granularity.DAILY:
        first_date = rows[0].timestamp.date()
        last_date = rows[-1].timestamp.date()
        expected_days = (last_date - first_date).days + 1
        observed_dates = {r.timestamp.date() for r in rows}
        omitted_days = max(0, expected_days - len(observed_dates))
        if omitted_days > 0:
            audit.record(
                "gap_detection",
                (
                    f"Detected {omitted_days} omitted calendar day(s) between "
                    f"{first_date.isoformat()} and {last_date.isoformat()} (no imputation)."
                ),
                affected_rows=omitted_days,
            )
        total = max(expected_days, len(rows))
        missing = min(total, omitted_days + null_value_rows)
        return total, missing, 0

    has_end = any(r.end_timestamp is not None for r in rows)
    if has_end:
        omitted_periods = 0
        for idx, row in enumerate(rows):
            if row.end_timestamp is not None:
                period_days = (row.end_timestamp - row.timestamp).days
                if period_days > _MAX_BILLING_PERIOD_DAYS:
                    long_billing_periods += 1
            if idx > 0:
                prev_end = rows[idx - 1].end_timestamp
                if prev_end is not None:
                    gap_days = (row.timestamp - prev_end).days
                    if gap_days >= 25:
                        omitted_periods += max(1, round(gap_days / 30.0))
        if omitted_periods > 0:
            audit.record(
                "gap_detection",
                (
                    f"Detected approximately {omitted_periods} missing monthly billing period(s) "
                    "between consecutive bill windows (no imputation)."
                ),
                affected_rows=omitted_periods,
            )
        if long_billing_periods > 0:
            audit.record(
                "billing_period_flag",
                (
                    f"Flagged {long_billing_periods} irregular billing period(s) exceeding "
                    f"{_MAX_BILLING_PERIOD_DAYS} days (CalTRACK rule)."
                ),
                affected_rows=long_billing_periods,
            )
        total = len(rows) + omitted_periods
        missing = min(total, omitted_periods + null_value_rows)
        return total, missing, long_billing_periods

    # Single-timestamp monthly series.
    first_ym = _month_index(rows[0].timestamp.year, rows[0].timestamp.month)
    last_ym = _month_index(rows[-1].timestamp.year, rows[-1].timestamp.month)
    expected_months = max(1, last_ym - first_ym + 1)
    observed_months = {_month_index(r.timestamp.year, r.timestamp.month) for r in rows}
    omitted_months = max(0, expected_months - len(observed_months))
    if omitted_months > 0:
        audit.record(
            "gap_detection",
            (
                f"Detected {omitted_months} missing calendar month(s) between "
                f"{rows[0].timestamp.strftime('%Y-%m')} and {rows[-1].timestamp.strftime('%Y-%m')} "
                "(no imputation)."
            ),
            affected_rows=omitted_months,
        )
    total = max(expected_months, len(rows))
    missing = min(total, omitted_months + null_value_rows)
    return total, missing, 0


def _detect_statistical_outliers(
    rows: Sequence[AlignedRow],
    audit: AuditTrailBuilder,
    *,
    excluded_indices: set[int] | None = None,
) -> set[int]:
    """Identify statistical outlier row indices using MAD Modified Z-Score with IQR fallback."""
    excluded = excluded_indices or set()
    valid_pairs = [
        (idx, float(r.value))
        for idx, r in enumerate(rows)
        if idx not in excluded and r.value is not None and r.value >= 0.0
    ]
    if len(valid_pairs) < _MIN_OUTLIER_SAMPLE:
        audit.record(
            "outlier_detection",
            (
                f"Skipped statistical outlier detection: {len(valid_pairs)} valid reading(s) "
                f"< minimum sample size {_MIN_OUTLIER_SAMPLE}."
            ),
            affected_rows=0,
        )
        return set()

    valid_indices = [idx for idx, _ in valid_pairs]
    vals = np.array([val for _, val in valid_pairs], dtype=np.float64)
    median = float(np.median(vals))
    mad = float(np.median(np.abs(vals - median)))
    flagged: set[int] = set()

    if mad > 0.0:
        mod_z = _MAD_SCALE_FACTOR * (vals - median) / mad
        for pos, z_val in enumerate(mod_z):
            if abs(float(z_val)) > _MAD_MODIFIED_Z_THRESHOLD:
                flagged.add(valid_indices[pos])
        if flagged:
            audit.record(
                "outlier_detection",
                (
                    f"Flagged {len(flagged)} statistical outlier(s) via MAD Modified Z-Score "
                    f"(|M_i| > {_MAD_MODIFIED_Z_THRESHOLD}); original values preserved."
                ),
                affected_rows=len(flagged),
            )
        return flagged

    # Fallback when MAD == 0 (e.g., seasonal heating-only gas meters with >=50% zero readings).
    q1 = float(np.percentile(vals, 25))
    q3 = float(np.percentile(vals, 75))
    iqr = q3 - q1
    if iqr <= 0.0:
        audit.record(
            "outlier_detection",
            "Skipped statistical outlier detection: zero variance (MAD=0 and IQR=0).",
            affected_rows=0,
        )
        return set()

    lower = q1 - _IQR_MULTIPLIER * iqr
    upper = q3 + _IQR_MULTIPLIER * iqr
    for pos, v in enumerate(vals):
        fv = float(v)
        if fv < lower or fv > upper:
            flagged.add(valid_indices[pos])
    if flagged:
        audit.record(
            "outlier_detection",
            (
                f"MAD=0; flagged {len(flagged)} statistical outlier(s) via Tukey IQR fallback "
                f"[{lower:.4g}, {upper:.4g}]; original values preserved."
            ),
            affected_rows=len(flagged),
        )
    return flagged


def _detect_flatlines(rows: Sequence[AlignedRow], audit: AuditTrailBuilder) -> int:
    """Count rows belonging to runs of >=3 consecutive identical non-zero readings."""
    flagged_rows = 0
    run_len = 0
    prev_val: float | None = None

    for row in rows:
        if row.value is not None and row.value > 0.0 and prev_val is not None:
            if abs(row.value - prev_val) <= 1e-9:
                run_len += 1
            else:
                if run_len >= _FLATLINE_RUN_LENGTH:
                    flagged_rows += run_len
                run_len = 1
        elif row.value is not None and row.value > 0.0:
            run_len = 1
        else:
            if run_len >= _FLATLINE_RUN_LENGTH:
                flagged_rows += run_len
            run_len = 0
        prev_val = row.value if (row.value is not None and row.value > 0.0) else None

    if run_len >= _FLATLINE_RUN_LENGTH:
        flagged_rows += run_len

    if flagged_rows > 0:
        audit.record(
            "flatline_detection",
            (
                f"Detected {flagged_rows} reading(s) in constant non-zero flatline run(s) "
                f"(>={_FLATLINE_RUN_LENGTH} consecutive identical values)."
            ),
            affected_rows=flagged_rows,
        )
    return flagged_rows


def assess_quality_and_sufficiency(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    *,
    fuel_type: FuelType = FuelType.ELECTRICITY,
    meter_scope: MeterScope = "whole_building",
    weather_series: WeatherSeries | None = None,
    conflict_timestamps: Sequence[datetime] = (),
    used_default_hhv_assumption: bool = False,
    min_required_days: int = 365,
    audit: AuditTrailBuilder | None = None,
) -> QualityAssessment:
    """Build MeterPoint tuples, flag gaps/zero-dropouts/outliers, and evaluate sufficiency."""
    local_audit = audit if audit is not None else AuditTrailBuilder()

    # Section 9 & CalTRACK §2.2.1.4 zero-dropout detection
    nulled_zero_indices, gap_reasons_by_date, zero_dropout_spans = _detect_zero_dropouts(
        rows,
        granularity,
        fuel_type=fuel_type,
        meter_scope=meter_scope,
        weather_series=weather_series,
        audit=local_audit,
    )

    # Negative readings: cannot fit MeterPoint NonNegativeFloat, must NOT zero-clip.
    negative_indices = [
        idx for idx, r in enumerate(rows) if r.value is not None and r.value < 0.0
    ]
    if negative_indices:
        sample = ", ".join(rows[i].timestamp.date().isoformat() for i in negative_indices[:5])
        local_audit.record(
            "negative_value_flag",
            (
                f"Flagged {len(negative_indices)} negative consumption reading(s) as null "
                f"(possible PV net-metering/credit; never zero-clipped): {sample}"
            ),
            source_field="value",
            target_field="value",
            affected_rows=len(negative_indices),
        )

    estimated_count = sum(1 for r in rows if r.is_estimated)
    if estimated_count > 0:
        local_audit.record(
            "estimated_read_flag",
            f"Preserved estimated-read flag on {estimated_count} interval(s).",
            source_field="quality_flag",
            target_field="is_estimated",
            affected_rows=estimated_count,
        )

    total_intervals, missing_interval_count, long_billing_periods = _detect_gaps(
        rows,
        granularity,
        extra_missing_indices=nulled_zero_indices,
        audit=local_audit,
    )
    stat_outlier_indices = _detect_statistical_outliers(
        rows, local_audit, excluded_indices=nulled_zero_indices
    )
    flatline_rows = _detect_flatlines(rows, local_audit)

    negative_set = set(negative_indices)
    conflict_set = set(conflict_timestamps)
    points: list[MeterPoint] = []
    outlier_timestamps: list[datetime] = []

    for idx, row in enumerate(rows):
        is_negative = idx in negative_set
        is_stat_outlier = idx in stat_outlier_indices
        is_conflict = row.is_conflict or row.timestamp in conflict_set
        is_zero_dropout = idx in nulled_zero_indices
        is_outlier = is_negative or is_stat_outlier or is_conflict
        clean_value: float | None = (
            None if is_negative or is_conflict or is_zero_dropout else row.value
        )

        if is_outlier:
            outlier_timestamps.append(row.timestamp)

        points.append(
            MeterPoint(
                timestamp=row.timestamp,
                end_timestamp=row.end_timestamp,
                value=clean_value,
                peak_kw=row.peak_kw,
                peak_kva=row.peak_kva,
                is_estimated=row.is_estimated,
                is_outlier=is_outlier,
            )
        )

    # Date range & observed span
    date_start = points[0].timestamp.date()
    last_point = points[-1]
    if last_point.end_timestamp is not None:
        date_end = last_point.end_timestamp.date()
        observed_days = (date_end - date_start).days
    elif granularity == Granularity.MONTHLY:
        last_date = last_point.timestamp.date()
        days_in_last_month = calendar.monthrange(last_date.year, last_date.month)[1]
        observed_days = (last_date - date_start).days + days_in_last_month
        date_end = last_date if last_date > date_start else date_start + timedelta(days=1)
    else:
        last_date = last_point.timestamp.date()
        observed_days = (last_date - date_start).days + 1
        date_end = last_date if last_date > date_start else date_start + timedelta(days=1)

    if date_end <= date_start:
        date_end = date_start + timedelta(days=1)

    missing_pct = min(100.0, round(100.0 * missing_interval_count / total_intervals, 4))

    (
        missing_calendar_months,
        date_gaps,
        observed_billing_periods,
        min_required_billing_periods,
        observed_hours,
        min_required_hours,
    ) = _compute_actionable_diagnostics(
        points,
        granularity,
        observed_days=observed_days,
        min_required_days=min_required_days,
        gap_reasons_by_date=gap_reasons_by_date,
    )

    fail_reasons: list[str] = []
    warn_reasons: list[str] = []

    if observed_days < min_required_days:
        fail_reasons.append(
            f"Insufficient baseline span: {observed_days} days < {min_required_days} required."
        )
    if (
        granularity == Granularity.HOURLY
        and observed_hours is not None
        and min_required_hours is not None
        and observed_hours < min_required_hours
    ):
        fail_reasons.append(
            f"Insufficient valid hourly readings: {observed_hours} < {min_required_hours} "
            f"required ({int(_HOURLY_COVERAGE_RATIO * 100)}% of {min_required_days} days)."
        )
    if missing_pct > _MAX_MISSING_PCT:
        fail_reasons.append(
            f"Missing interval rate {missing_pct:.2f}% exceeds CalTRACK {_MAX_MISSING_PCT:.1f}% "
            "threshold."
        )
    if conflict_timestamps:
        fail_reasons.append(
            f"Found {len(conflict_timestamps)} unresolved conflicting duplicate timestamp(s)."
        )
    negative_pct = 100.0 * len(negative_indices) / max(1, len(rows))
    if negative_pct >= _MAX_NEGATIVE_PCT_FAIL:
        fail_reasons.append(
            f"Negative consumption rate {negative_pct:.2f}% >= {_MAX_NEGATIVE_PCT_FAIL:.1f}% "
            "(possible net metering/PV export)."
        )

    if nulled_zero_indices:
        warn_reasons.append(
            f"Converted {len(nulled_zero_indices)} zero-dropout interval(s) to null "
            "(never imputed)."
        )
    if stat_outlier_indices:
        warn_reasons.append(
            f"Flagged {len(stat_outlier_indices)} statistical outlier reading(s) for review."
        )
    if negative_indices and negative_pct < _MAX_NEGATIVE_PCT_FAIL:
        warn_reasons.append(
            f"Flagged {len(negative_indices)} isolated negative reading(s) as null."
        )
    if flatline_rows > 0:
        warn_reasons.append(
            f"Detected {flatline_rows} reading(s) in constant non-zero flatline run(s)."
        )
    if long_billing_periods > 0:
        warn_reasons.append(
            f"Found {long_billing_periods} billing period(s) exceeding "
            f"{_MAX_BILLING_PERIOD_DAYS} days."
        )
    if used_default_hhv_assumption:
        warn_reasons.append(
            "Converted volumetric natural gas using a default reference HHV factor; "
            "confirm exact utility calorific value."
        )

    remediation_guidance = _format_remediation_guidance(
        granularity,
        observed_days=observed_days,
        min_required_days=min_required_days,
        observed_billing_periods=observed_billing_periods,
        min_required_billing_periods=min_required_billing_periods,
        observed_hours=observed_hours,
        min_required_hours=min_required_hours,
        missing_calendar_months=missing_calendar_months,
        date_gaps=date_gaps,
        zero_dropout_spans=zero_dropout_spans,
        fail_reasons=fail_reasons,
    )

    if fail_reasons:
        sufficiency = DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=min_required_days,
            observed_days=observed_days,
            missing_interval_count=missing_interval_count,
            missing_interval_pct=missing_pct,
            reasons=tuple(fail_reasons + warn_reasons),
            missing_calendar_months=missing_calendar_months,
            date_gaps=date_gaps,
            zero_dropout_spans=zero_dropout_spans,
            observed_billing_periods=observed_billing_periods,
            min_required_billing_periods=min_required_billing_periods,
            observed_hours=observed_hours,
            min_required_hours=min_required_hours,
            remediation_guidance=remediation_guidance,
        )
    elif warn_reasons:
        sufficiency = DataSufficiencyReport(
            status=DataSufficiencyStatus.WARNING,
            passed=True,
            min_required_days=min_required_days,
            observed_days=observed_days,
            missing_interval_count=missing_interval_count,
            missing_interval_pct=missing_pct,
            reasons=tuple(warn_reasons),
            missing_calendar_months=missing_calendar_months,
            date_gaps=date_gaps,
            zero_dropout_spans=zero_dropout_spans,
            observed_billing_periods=observed_billing_periods,
            min_required_billing_periods=min_required_billing_periods,
            observed_hours=observed_hours,
            min_required_hours=min_required_hours,
            remediation_guidance=remediation_guidance,
        )
    else:
        sufficiency = DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=min_required_days,
            observed_days=observed_days,
            missing_interval_count=missing_interval_count,
            missing_interval_pct=missing_pct,
            reasons=(),
            missing_calendar_months=missing_calendar_months,
            date_gaps=date_gaps,
            zero_dropout_spans=zero_dropout_spans,
            observed_billing_periods=observed_billing_periods,
            min_required_billing_periods=min_required_billing_periods,
            observed_hours=observed_hours,
            min_required_hours=min_required_hours,
            remediation_guidance=remediation_guidance,
        )

    return QualityAssessment(
        points=tuple(points),
        date_start=date_start,
        date_end=date_end,
        total_intervals=total_intervals,
        missing_interval_count=missing_interval_count,
        outlier_timestamps=tuple(outlier_timestamps),
        sufficiency=sufficiency,
        zero_dropout_spans=zero_dropout_spans,
    )
