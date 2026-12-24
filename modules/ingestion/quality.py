"""Gap detection, robust outlier/flatline flagging, and CalTRACK sufficiency pre-screen.

Golden Rule: flag and log only — never interpolate, impute, or fabricate meter values.
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from contracts import (
    DataSufficiencyReport,
    DataSufficiencyStatus,
    Granularity,
    MeterPoint,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.timestamps import AlignedRow

_MIN_OUTLIER_SAMPLE = 6
_MAD_MODIFIED_Z_THRESHOLD = 3.5
_MAD_SCALE_FACTOR = 0.6745
_IQR_MULTIPLIER = 1.5
_FLATLINE_RUN_LENGTH = 3
_MAX_BILLING_PERIOD_DAYS = 70
_MAX_MISSING_PCT = 10.0
_MAX_NEGATIVE_PCT_FAIL = 5.0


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


def _month_index(year: int, month: int) -> int:
    return year * 12 + (month - 1)


def _detect_gaps(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    audit: AuditTrailBuilder,
) -> tuple[int, int, int]:
    """Return `(total_intervals, missing_interval_count, long_billing_periods)`."""
    null_value_rows = sum(1 for r in rows if r.value is None or r.value < 0.0)
    long_billing_periods = 0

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
) -> set[int]:
    """Identify statistical outlier row indices using MAD Modified Z-Score with IQR fallback."""
    valid_pairs = [
        (idx, float(r.value))
        for idx, r in enumerate(rows)
        if r.value is not None and r.value >= 0.0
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
    conflict_timestamps: Sequence[datetime] = (),
    used_default_hhv_assumption: bool = False,
    min_required_days: int = 365,
    audit: AuditTrailBuilder | None = None,
) -> QualityAssessment:
    """Build MeterPoint tuples, flag gaps/outliers/negatives, and evaluate sufficiency."""
    local_audit = audit if audit is not None else AuditTrailBuilder()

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
        rows, granularity, local_audit
    )
    stat_outlier_indices = _detect_statistical_outliers(rows, local_audit)
    flatline_rows = _detect_flatlines(rows, local_audit)

    negative_set = set(negative_indices)
    conflict_set = set(conflict_timestamps)
    points: list[MeterPoint] = []
    outlier_timestamps: list[datetime] = []

    for idx, row in enumerate(rows):
        is_negative = idx in negative_set
        is_stat_outlier = idx in stat_outlier_indices
        is_conflict = row.is_conflict or row.timestamp in conflict_set
        is_outlier = is_negative or is_stat_outlier or is_conflict
        clean_value: float | None = None if is_negative or is_conflict else row.value

        if is_outlier:
            outlier_timestamps.append(row.timestamp)

        points.append(
            MeterPoint(
                timestamp=row.timestamp,
                end_timestamp=row.end_timestamp,
                value=clean_value,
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

    missing_pct = min(100.0, round(100.0 * missing_interval_count / total_intervals, 4))

    fail_reasons: list[str] = []
    warn_reasons: list[str] = []

    if observed_days < min_required_days:
        fail_reasons.append(
            f"Insufficient baseline span: {observed_days} days < {min_required_days} required."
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

    if fail_reasons:
        sufficiency = DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=min_required_days,
            observed_days=observed_days,
            missing_interval_count=missing_interval_count,
            missing_interval_pct=missing_pct,
            reasons=tuple(fail_reasons + warn_reasons),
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
        )

    return QualityAssessment(
        points=tuple(points),
        date_start=date_start,
        date_end=date_end,
        total_intervals=total_intervals,
        missing_interval_count=missing_interval_count,
        outlier_timestamps=tuple(outlier_timestamps),
        sufficiency=sufficiency,
    )
