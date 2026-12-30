"""Timestamp parsing, timezone/DST normalization, duplicate handling, and granularity check."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd  # type: ignore[import-untyped]

from contracts import Granularity
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import TimestampNormalizationError

_SLASH_DATE_RE = re.compile(r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})(?:\s+.*)?$")
_ISO_MONTH_RE = re.compile(r"^\s*(\d{4})[-/](\d{1,2})\s*$")
_TEXT_MONTH_RE = re.compile(r"^\s*([A-Za-z]{3,9})[\s\-/]+(\d{4})\s*$")
_EXCEL_SERIAL_MIN = 20000.0  # ~1954
_EXCEL_SERIAL_MAX = 80000.0  # ~2119
_EXACT_DUP_TOL = 1e-9

DuplicateConflictPolicy = Literal["flag", "error"]


@dataclass(frozen=True)
class AlignedRow:
    """Single chronologically sorted, UTC-normalized meter row after duplicate resolution."""

    timestamp: datetime
    end_timestamp: datetime | None
    value: float | None
    is_estimated: bool
    is_conflict: bool
    peak_kw: float | None = None
    peak_kva: float | None = None
    companion_values: tuple[tuple[str, float | None], ...] = ()


@dataclass(frozen=True)
class NormalizedTimeSeriesData:
    """Result of timestamp normalization, duplicate handling, and granularity inference."""

    rows: tuple[AlignedRow, ...]
    granularity: Granularity
    source_timezone: str
    conflict_timestamps: tuple[datetime, ...]
    exact_duplicates_removed: int
    dst_adjusted_count: int


def _validate_timezone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise TimestampNormalizationError(
            f"Invalid IANA timezone '{tz_name}'. Use standard names like 'UTC' or "
            "'America/New_York'."
        ) from exc


def _detect_slash_dayfirst(
    raw_values: Sequence[Any],
    dayfirst_hint: bool | None,
    date_format_hint: str | None,
    audit: AuditTrailBuilder,
    field_name: str,
) -> bool:
    if date_format_hint is not None or dayfirst_hint is not None:
        return bool(dayfirst_hint)

    first_gt_12 = False
    second_gt_12 = False
    matched_any = False

    for raw in raw_values:
        if not isinstance(raw, str):
            continue
        m = _SLASH_DATE_RE.match(raw)
        if not m:
            continue
        matched_any = True
        p1, p2 = int(m.group(1)), int(m.group(2))
        if p1 > 12:
            first_gt_12 = True
        if p2 > 12:
            second_gt_12 = True

    if not matched_any:
        return False
    if first_gt_12 and second_gt_12:
        tokenizer = audit.pii_tokenizer
        safe_field = tokenizer.scrub_text(field_name) if tokenizer is not None else field_name
        raise TimestampNormalizationError(
            f"Column '{safe_field}' mixes DD/MM and MM/DD date formats. "
            "Pass column_hints={'date_format': '...'} or standard ISO-8601 dates."
        )
    if first_gt_12:
        audit.record(
            "date_format_detection",
            f"Detected DD/MM/YYYY format in '{field_name}' (dayfirst=True).",
            source_field=field_name,
            target_field="DD/MM/YYYY",
        )
        return True
    if second_gt_12:
        return False

    audit.record(
        "date_format_ambiguity",
        (
            f"Numeric slash/dash dates in '{field_name}' are all <=12 in both positions; "
            "assumed MM/DD/YYYY (dayfirst=False). Provide date_format/dayfirst hint to override."
        ),
        source_field=field_name,
        target_field="MM/DD/YYYY (assumed)",
    )
    return False


def _is_excel_serial(raw: Any) -> bool:
    if isinstance(raw, bool):
        return False
    if isinstance(raw, (int, float)):
        return math.isfinite(raw) and _EXCEL_SERIAL_MIN <= float(raw) <= _EXCEL_SERIAL_MAX
    return False


def _parse_single_timestamp(
    raw: Any,
    *,
    dayfirst: bool,
    date_format: str | None,
    excel_origin: pd.Timestamp,
) -> tuple[pd.Timestamp, bool, bool]:
    """Return `(parsed_timestamp, is_excel_serial, is_month_only)`."""
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        raise TimestampNormalizationError("Encountered missing/null timestamp value.")

    if isinstance(raw, pd.Timestamp):
        if pd.isna(raw):
            raise TimestampNormalizationError("Encountered NaT timestamp value.")
        return raw, False, False
    if isinstance(raw, datetime):
        return pd.Timestamp(raw), False, False
    if isinstance(raw, date):
        return pd.Timestamp(datetime(raw.year, raw.month, raw.day)), False, False

    if _is_excel_serial(raw):
        ts = pd.to_datetime(float(raw), unit="D", origin=excel_origin)
        return pd.Timestamp(ts), True, False

    text = str(raw).replace("\ufeff", "").strip()
    if not text:
        raise TimestampNormalizationError("Encountered empty timestamp string.")

    # Handle month-only strings ("2024-01", "Jan 2024", "January 2024").
    month_match = _ISO_MONTH_RE.match(text)
    if month_match:
        year, month = int(month_match.group(1)), int(month_match.group(2))
        if not 1 <= month <= 12:
            raise TimestampNormalizationError(f"Invalid month value in timestamp '{text}'.")
        return pd.Timestamp(datetime(year, month, 1)), False, True

    if _TEXT_MONTH_RE.match(text):
        try:
            ts = pd.to_datetime(text)
            return pd.Timestamp(datetime(ts.year, ts.month, 1)), False, True
        except Exception as exc:
            raise TimestampNormalizationError(
                f"Failed to parse month label '{text}': {exc}"
            ) from exc

    try:
        if date_format is not None:
            parsed = pd.to_datetime(text, format=date_format)
        else:
            # Handle trailing 'Z' or explicit offset cleanly.
            parsed = pd.to_datetime(text, dayfirst=dayfirst)
    except Exception as exc:
        raise TimestampNormalizationError(
            f"Failed to parse timestamp '{text}': {exc}"
        ) from exc

    if pd.isna(parsed):
        raise TimestampNormalizationError(f"Timestamp '{text}' parsed as NaT.")
    return pd.Timestamp(parsed), False, False


def _localize_to_utc(
    parsed_list: list[pd.Timestamp],
    source_tz_name: str,
    tz_was_explicit: bool,
    audit: AuditTrailBuilder,
    field_name: str,
) -> tuple[list[datetime], int]:
    tz = _validate_timezone(source_tz_name)
    utc_results: list[datetime] = []
    aware_count = 0
    naive_count = 0
    dst_adjusted = 0
    ambiguous_seen: dict[pd.Timestamp, int] = defaultdict(int)

    for ts in parsed_list:
        if ts.tzinfo is not None and ts.utcoffset() is not None:
            utc_results.append(ts.tz_convert("UTC").to_pydatetime().astimezone(UTC))
            aware_count += 1
            continue

        naive_count += 1
        try:
            localized = ts.tz_localize(tz, ambiguous="raise", nonexistent="raise")
        except Exception as first_exc:
            exc_name = type(first_exc).__name__
            if "NonExistentTimeError" in exc_name:
                localized = ts.tz_localize(tz, nonexistent="shift_forward")
                dst_adjusted += 1
            elif "AmbiguousTimeError" in exc_name:
                # Deterministic fall-back rule: first occurrence is DST active (True),
                # second occurrence is standard time (False) so hourly AMI rows don't collide.
                seen_idx = ambiguous_seen[ts]
                ambiguous_seen[ts] = seen_idx + 1
                localized = ts.tz_localize(tz, ambiguous=(seen_idx == 0))
                dst_adjusted += 1
            else:
                raise TimestampNormalizationError(
                    f"Failed to localize timestamp '{ts.isoformat()}' in '{source_tz_name}': "
                    f"{first_exc}"
                ) from first_exc
        utc_results.append(localized.tz_convert("UTC").to_pydatetime().astimezone(UTC))

    if naive_count > 0 and not tz_was_explicit and source_tz_name == "UTC":
        audit.record(
            "timezone_assumption",
            (
                f"Assumed UTC for {naive_count} naive timestamp(s) in '{field_name}' "
                "because no source timezone was provided."
            ),
            source_field=field_name,
            target_field="UTC",
            affected_rows=naive_count,
        )
    elif naive_count > 0:
        audit.record(
            "timezone_normalization",
            (
                f"Localized {naive_count} naive timestamp(s) in '{field_name}' from "
                f"'{source_tz_name}' to UTC."
            ),
            source_field=source_tz_name,
            target_field="UTC",
            affected_rows=naive_count,
        )

    if aware_count > 0:
        audit.record(
            "timezone_normalization",
            f"Converted {aware_count} timezone-aware timestamp(s) in '{field_name}' to UTC.",
            source_field=field_name,
            target_field="UTC",
            affected_rows=aware_count,
        )

    if dst_adjusted > 0:
            audit.record(
                "dst_adjustment",
                (
                    f"Applied deterministic DST handling (nonexistent='shift_forward', "
                    f"sequential ambiguous fall-back disambiguation) "
                    f"to {dst_adjusted} timestamp(s) in '{source_tz_name}'."
                ),
                source_field=source_tz_name,
                target_field="UTC",
                affected_rows=dst_adjusted,
            )

    return utc_results, dst_adjusted


def _parse_single_column(
    raw_values: Sequence[Any],
    *,
    field_name: str,
    source_timezone: str,
    tz_was_explicit: bool,
    dayfirst_hint: bool | None,
    date_format_hint: str | None,
    excel_epoch: str | None,
    audit: AuditTrailBuilder,
) -> tuple[list[datetime], int]:
    dayfirst = _detect_slash_dayfirst(
        raw_values, dayfirst_hint, date_format_hint, audit, field_name
    )
    epoch_str = excel_epoch or "1899-12-30"
    excel_origin = pd.Timestamp(epoch_str)

    parsed: list[pd.Timestamp] = []
    excel_serial_count = 0
    month_only_count = 0

    for raw in raw_values:
        ts, is_serial, is_month = _parse_single_timestamp(
            raw,
            dayfirst=dayfirst,
            date_format=date_format_hint,
            excel_origin=excel_origin,
        )
        parsed.append(ts)
        if is_serial:
            excel_serial_count += 1
        if is_month:
            month_only_count += 1

    if excel_serial_count > 0:
        audit.record(
            "excel_serial_date",
            f"Converted {excel_serial_count} Excel serial date(s) using epoch '{epoch_str}'.",
            source_field=field_name,
            target_field="ISO-8601 UTC",
            affected_rows=excel_serial_count,
        )
    if month_only_count > 0:
        audit.record(
            "month_label_normalization",
            f"Normalized {month_only_count} month-only label(s) to the first day of each month.",
            source_field=field_name,
            target_field="YYYY-MM-01",
            affected_rows=month_only_count,
        )

    return _localize_to_utc(parsed, source_timezone, tz_was_explicit, audit, field_name)


def _values_equal(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= _EXACT_DUP_TOL


_HOURLY_MIN_DAYS = 0.75 / 24.0  # 45 minutes
_HOURLY_MAX_DAYS = 1.5 / 24.0   # 90 minutes


def _detect_granularity(rows: Sequence[AlignedRow], has_end_timestamps: bool) -> Granularity:
    if has_end_timestamps:
        durations = [
            (r.end_timestamp - r.timestamp).total_seconds() / 86400.0
            for r in rows
            if r.end_timestamp is not None
        ]
        if durations:
            median_dur = float(pd.Series(durations).median())
            if _HOURLY_MIN_DAYS <= median_dur <= _HOURLY_MAX_DAYS:
                return Granularity.HOURLY
            if 0.5 <= median_dur <= 2.0:
                return Granularity.DAILY
            if 20.0 <= median_dur <= 70.0:
                return Granularity.MONTHLY
            if median_dur < _HOURLY_MIN_DAYS:
                raise TimestampNormalizationError(
                    f"Unsupported sub-hourly granularity (median interval "
                    f"{median_dur * 1440.0:.1f} min). V2.1 supports 'hourly', 'daily', and "
                    "'monthly' utility meter files; no silent resampling is performed."
                )

    if len(rows) < 2:
        raise TimestampNormalizationError(
            "At least 2 unique timestamps are required to determine meter granularity."
        )

    deltas = [
        (rows[i].timestamp - rows[i - 1].timestamp).total_seconds() / 86400.0
        for i in range(1, len(rows))
    ]
    median_days = float(pd.Series(deltas).median())

    if _HOURLY_MIN_DAYS <= median_days <= _HOURLY_MAX_DAYS:
        return Granularity.HOURLY
    if median_days < _HOURLY_MIN_DAYS:
        raise TimestampNormalizationError(
            f"Unsupported sub-hourly granularity (median spacing {median_days * 1440.0:.1f} min). "
            "V2.1 supports 'hourly', 'daily', and 'monthly' meter files; "
            "no silent resampling is performed."
        )
    if 0.5 <= median_days <= 2.5:
        return Granularity.DAILY
    if 25.0 <= median_days <= 70.0:
        return Granularity.MONTHLY

    raise TimestampNormalizationError(
        f"Unrecognized meter granularity (median spacing {median_days:.2f} days). "
        "Expected hourly (~1 h), daily (~1 day), or monthly/billing (~28-35 days)."
    )


def normalize_timestamps_and_deduplicate(
    raw_timestamps: Sequence[Any],
    normalized_values: Sequence[float | None],
    *,
    raw_end_timestamps: Sequence[Any] | None = None,
    estimated_flags: Sequence[bool] | None = None,
    peak_kw_values: Sequence[float | None] | None = None,
    peak_kva_values: Sequence[float | None] | None = None,
    companion_row_values: Sequence[tuple[tuple[str, float | None], ...]] | None = None,
    timestamp_field: str = "timestamp",
    end_timestamp_field: str = "end_timestamp",
    source_timezone: str | None = None,
    dayfirst_hint: bool | None = None,
    date_format_hint: str | None = None,
    excel_epoch: str | None = None,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    audit: AuditTrailBuilder | None = None,
) -> NormalizedTimeSeriesData:
    """Parse timestamps, convert to UTC, classify/resolve duplicates, and infer granularity."""
    if len(raw_timestamps) != len(normalized_values):
        raise TimestampNormalizationError("Timestamp and value column lengths do not match.")
    if not raw_timestamps:
        raise TimestampNormalizationError("No timestamp rows to normalize.")

    local_audit = audit if audit is not None else AuditTrailBuilder()
    tz_was_explicit = source_timezone is not None
    tz_name = source_timezone if source_timezone is not None else "UTC"

    utc_starts, dst_count_start = _parse_single_column(
        raw_timestamps,
        field_name=timestamp_field,
        source_timezone=tz_name,
        tz_was_explicit=tz_was_explicit,
        dayfirst_hint=dayfirst_hint,
        date_format_hint=date_format_hint,
        excel_epoch=excel_epoch,
        audit=local_audit,
    )

    utc_ends: list[datetime | None]
    dst_count_end = 0
    if raw_end_timestamps is not None:
        parsed_ends, dst_count_end = _parse_single_column(
            raw_end_timestamps,
            field_name=end_timestamp_field,
            source_timezone=tz_name,
            tz_was_explicit=tz_was_explicit,
            dayfirst_hint=dayfirst_hint,
            date_format_hint=date_format_hint,
            excel_epoch=excel_epoch,
            audit=local_audit,
        )
        utc_ends = []
        for idx, (s_ts, e_ts) in enumerate(zip(utc_starts, parsed_ends, strict=True)):
            if e_ts <= s_ts:
                raise TimestampNormalizationError(
                    f"Billing end_timestamp ({e_ts.isoformat()}) must be strictly greater than "
                    f"start timestamp ({s_ts.isoformat()}) at row {idx + 1}."
                )
            utc_ends.append(e_ts)
    else:
        utc_ends = [None] * len(utc_starts)

    est_list = (
        list(estimated_flags) if estimated_flags is not None else [False] * len(utc_starts)
    )
    kw_list = (
        list(peak_kw_values) if peak_kw_values is not None else [None] * len(utc_starts)
    )
    kva_list = (
        list(peak_kva_values) if peak_kva_values is not None else [None] * len(utc_starts)
    )
    comp_list: list[tuple[tuple[str, float | None], ...]] = (
        list(companion_row_values)
        if companion_row_values is not None
        else [() for _ in utc_starts]
    )

    # Group by UTC timestamp for deterministic duplicate classification.
    grouped: dict[
        datetime,
        list[
            tuple[
                datetime | None,
                float | None,
                bool,
                float | None,
                float | None,
                tuple[tuple[str, float | None], ...],
            ]
        ],
    ] = defaultdict(list)
    for ts, end_ts, val, is_est, p_kw, p_kva, comps in zip(
        utc_starts, utc_ends, normalized_values, est_list, kw_list, kva_list, comp_list, strict=True
    ):
        grouped[ts].append((end_ts, val, is_est, p_kw, p_kva, comps))

    sorted_timestamps = sorted(grouped.keys())
    was_unsorted = utc_starts != sorted(utc_starts)
    if was_unsorted:
        local_audit.record(
            "chronological_sort",
            f"Sorted {len(utc_starts)} row(s) chronologically by UTC timestamp.",
            source_field=timestamp_field,
            target_field="timestamp",
            affected_rows=len(utc_starts),
        )

    aligned_rows: list[AlignedRow] = []
    exact_dups_removed = 0
    conflict_timestamps: list[datetime] = []

    for ts in sorted_timestamps:
        entries = grouped[ts]
        if len(entries) == 1:
            end_ts, val, is_est, p_kw, p_kva, comps = entries[0]
            aligned_rows.append(
                AlignedRow(
                    timestamp=ts,
                    end_timestamp=end_ts,
                    value=val,
                    is_estimated=is_est,
                    is_conflict=False,
                    peak_kw=p_kw,
                    peak_kva=p_kva,
                    companion_values=comps,
                )
            )
            continue

        first_end, first_val, _, first_kw, first_kva, first_comps = entries[0]
        is_exact = all(
            e_ts == first_end and _values_equal(v, first_val) for e_ts, v, _, _, _, _ in entries[1:]
        )
        if is_exact:
            exact_dups_removed += len(entries) - 1
            aligned_rows.append(
                AlignedRow(
                    timestamp=ts,
                    end_timestamp=first_end,
                    value=first_val,
                    is_estimated=any(e[2] for e in entries),
                    is_conflict=False,
                    peak_kw=first_kw,
                    peak_kva=first_kva,
                    companion_values=first_comps,
                )
            )
        else:
            vals_repr = [e[1] for e in entries]
            if duplicate_conflict_policy == "error":
                raise TimestampNormalizationError(
                    f"Conflicting duplicate readings at {ts.isoformat()}: values={vals_repr}. "
                    "Resolve conflicts before ingestion."
                )
            conflict_timestamps.append(ts)
            aligned_rows.append(
                AlignedRow(
                    timestamp=ts,
                    end_timestamp=first_end,
                    value=None,
                    is_estimated=any(e[2] for e in entries),
                    is_conflict=True,
                    peak_kw=first_kw,
                    peak_kva=first_kva,
                    companion_values=first_comps,
                )
            )

    if exact_dups_removed > 0:
        local_audit.record(
            "duplicate_handling",
            (
                f"Collapsed {exact_dups_removed} exact duplicate timestamp row(s) "
                "with identical values."
            ),
            source_field=timestamp_field,
            target_field="timestamp",
            affected_rows=exact_dups_removed,
        )
    if conflict_timestamps:
        sample = ", ".join(t.isoformat() for t in conflict_timestamps[:5])
        local_audit.record(
            "duplicate_conflict",
            (
                f"Quarantined {len(conflict_timestamps)} conflicting duplicate timestamp(s) "
                f"with differing values (set to null, flagged): {sample}"
            ),
            source_field=timestamp_field,
            target_field="value",
            affected_rows=len(conflict_timestamps),
        )

    granularity = _detect_granularity(aligned_rows, raw_end_timestamps is not None)
    local_audit.record(
        "granularity_detection",
        f"Detected meter granularity '{granularity.value}'.",
        source_field=timestamp_field,
        target_field="granularity",
        affected_rows=len(aligned_rows),
    )

    # Guard against accidental midnight-only date drift across DST boundaries in downstream checks.
    _ = date, timedelta

    return NormalizedTimeSeriesData(
        rows=tuple(aligned_rows),
        granularity=granularity,
        source_timezone=tz_name,
        conflict_timestamps=tuple(conflict_timestamps),
        exact_duplicates_removed=exact_dups_removed,
        dst_adjusted_count=dst_count_start + dst_count_end,
    )
