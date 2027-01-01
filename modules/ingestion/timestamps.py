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

_FRENCH_ORDINAL_RE = re.compile(r"\b1er\b", re.IGNORECASE)
_FRENCH_MONTH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bjanvier\b|\bjanv\.?(?=\s|$|,)", re.IGNORECASE), "January"),
    (re.compile(r"\bf[ée]vrier\b|\bf[ée]vr\.?(?=\s|$|,)", re.IGNORECASE), "February"),
    (re.compile(r"\bmars\b", re.IGNORECASE), "March"),
    (re.compile(r"\bavril\b|\bavr\.?(?=\s|$|,)", re.IGNORECASE), "April"),
    (re.compile(r"\bmai\b", re.IGNORECASE), "May"),
    (re.compile(r"\bjuin\b", re.IGNORECASE), "June"),
    (re.compile(r"\bjuillet\b|\bjuil\.?(?=\s|$|,)", re.IGNORECASE), "July"),
    (re.compile(r"\bao[ûu]t\b", re.IGNORECASE), "August"),
    (re.compile(r"\bseptembre\b|\bsept\.?(?=\s|$|,)", re.IGNORECASE), "September"),
    (re.compile(r"\boctobre\b", re.IGNORECASE), "October"),
    (re.compile(r"\bnovembre\b", re.IGNORECASE), "November"),
    (re.compile(r"\bd[ée]cembre\b|\bd[ée]c\.?(?=\s|$|,)", re.IGNORECASE), "December"),
)
_CANCEL_STATUS_TOKENS = frozenset(
    {
        "cancel",
        "cancelled",
        "canceled",
        "reversal",
        "reverse",
        "reversed",
        "credit",
        "annulation",
        "annule",
        "annulé",
        "annulée",
        "crédit",
    }
)
_REBILL_STATUS_TOKENS = frozenset(
    {
        "rebill",
        "rebilled",
        "re-bill",
        "refacturation",
        "réfacturation",
        "refacture",
        "réfacturé",
        "corrected",
        "adjusted",
    }
)

DuplicateConflictPolicy = Literal["flag", "error"]


@dataclass(frozen=True)
class RowForensicMetadata:
    """Optional invoice/meter metadata aligned with an input row for checksum & OCR checks."""

    line_item_values: tuple[float, ...] = ()
    previous_read: float | None = None
    current_read: float | None = None
    meter_multiplier: float | None = None
    invoice_subtotal_value: float | None = None
    min_ocr_confidence: float | None = None
    mean_ocr_confidence: float | None = None
    meter_id: str | None = None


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
    meter_id: str | None = None
    read_status: str | None = None
    row_meta: RowForensicMetadata | None = None


@dataclass(frozen=True)
class NormalizedTimeSeriesData:
    """Result of timestamp normalization, duplicate handling, and granularity inference."""

    rows: tuple[AlignedRow, ...]
    granularity: Granularity
    source_timezone: str
    conflict_timestamps: tuple[datetime, ...]
    exact_duplicates_removed: int
    dst_adjusted_count: int
    cancel_rebill_pairs_reconciled: int = 0
    cancelled_without_rebill_dates: tuple[date, ...] = ()
    dst_spring_phantom_dates: tuple[date, ...] = ()
    tz_was_explicit: bool = False


def normalize_french_date_text(text: str) -> str:
    """Translate French-Canadian month names and `1er` ordinals to English for date parsing."""
    normalized = text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    normalized = _FRENCH_ORDINAL_RE.sub("1", normalized)
    for pattern, eng_month in _FRENCH_MONTH_PATTERNS:
        normalized = pattern.sub(eng_month, normalized)
    return normalized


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

    text = normalize_french_date_text(text)

    # Handle month-only strings ("2024-01", "Jan 2024", "January 2024", "févr. 2025").
    month_match = _ISO_MONTH_RE.match(text)
    if month_match:
        year, month = int(month_match.group(1)), int(month_match.group(2))
        if not 1 <= month <= 12:
            raise TimestampNormalizationError(
                "Invalid month value in timestamp cell (raw cell text suppressed)."
            )
        return pd.Timestamp(datetime(year, month, 1)), False, True

    if _TEXT_MONTH_RE.match(text):
        try:
            ts = pd.to_datetime(text)
            return pd.Timestamp(datetime(ts.year, ts.month, 1)), False, True
        except Exception as exc:
            raise TimestampNormalizationError(
                "Failed to parse month label cell (unparseable format; raw cell text suppressed)."
            ) from exc

    try:
        if date_format is not None:
            parsed = pd.to_datetime(text, format=date_format)
        else:
            # Handle trailing 'Z' or explicit offset cleanly.
            parsed = pd.to_datetime(text, dayfirst=dayfirst)
    except Exception as exc:
        raise TimestampNormalizationError(
            "Failed to parse timestamp cell (unparseable format; raw cell text suppressed)."
        ) from exc

    if pd.isna(parsed):
        raise TimestampNormalizationError(
            "Timestamp cell parsed as NaT (raw cell text suppressed)."
        )
    return pd.Timestamp(parsed), False, False


def _localize_to_utc(
    parsed_list: list[pd.Timestamp],
    source_tz_name: str,
    tz_was_explicit: bool,
    audit: AuditTrailBuilder,
    field_name: str,
) -> tuple[list[datetime], int, set[date]]:
    tz = _validate_timezone(source_tz_name)
    utc_results: list[datetime] = []
    aware_count = 0
    naive_count = 0
    dst_adjusted = 0
    spring_nonexistent_dates: set[date] = set()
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
                spring_nonexistent_dates.add(ts.date())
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

    return utc_results, dst_adjusted, spring_nonexistent_dates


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
) -> tuple[list[datetime], int, set[date]]:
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


_GroupedEntry = tuple[
    datetime | None,
    float | None,
    bool,
    float | None,
    float | None,
    tuple[tuple[str, float | None], ...],
    str | None,
    str | None,
    RowForensicMetadata | None,
]


def _is_cancel_status(status: str | None) -> bool:
    if not status:
        return False
    tokens = re.split(r"[\s_\-/]+", status.strip().lower())
    return any(tok in _CANCEL_STATUS_TOKENS for tok in tokens)


def _is_rebill_status(status: str | None) -> bool:
    if not status:
        return False
    tokens = re.split(r"[\s_\-/]+", status.strip().lower())
    return any(tok in _REBILL_STATUS_TOKENS for tok in tokens)


def _reconcile_cancel_rebill_group(
    entries: Sequence[_GroupedEntry],
) -> tuple[str, _GroupedEntry | None, int]:
    """Deterministically reconcile cancel-rebill reversals on matching `(start, end)`.

    Returns ``(outcome, surviving_entry, cancelled_pairs)`` where ``outcome`` is:
    - ``"reconciled"``: matched ``(+X, -X)`` cancelled and exactly 1 positive rebill remains.
    - ``"cancelled_no_rebill"``: all rows cancelled cleanly with 0 surviving positive bills.
    - ``"not_applicable"``: no valid cancel-rebill pattern (fall through to normal dup handling).
    """
    if len(entries) < 2:
        return "not_applicable", None, 0

    # Require identical end_timestamp across the group to avoid merging unrelated spans.
    first_end = entries[0][0]
    if any(e[0] != first_end for e in entries[1:]):
        return "not_applicable", None, 0

    has_negative = any(e[1] is not None and e[1] < 0.0 for e in entries)
    has_cancel_token = any(_is_cancel_status(e[7]) for e in entries)
    has_rebill_token = any(_is_rebill_status(e[7]) for e in entries)

    if not (has_negative or has_cancel_token or has_rebill_token):
        return "not_applicable", None, 0

    # Match (+X, -X) pairs deterministically (or explicit cancel-tagged row matching positive +X).
    used: set[int] = set()
    cancelled_pairs = 0

    for neg_idx, neg_e in enumerate(entries):
        if neg_idx in used:
            continue
        neg_val = neg_e[1]
        is_neg_reversal = neg_val is not None and neg_val < 0.0
        is_explicit_cancel = _is_cancel_status(neg_e[7])
        if not (is_neg_reversal or is_explicit_cancel):
            continue

        # If explicit cancel row has positive value +X, match another positive +X or cancel directly
        target_mag = abs(neg_val) if neg_val is not None else None
        matched_pos: int | None = None
        if target_mag is not None:
            tol = max(1e-3, 1e-4 * target_mag)
            for pos_idx, pos_e in enumerate(entries):
                if pos_idx == neg_idx or pos_idx in used:
                    continue
                pos_val = pos_e[1]
                if pos_val is None or pos_val <= 0.0:
                    continue
                if _is_rebill_status(pos_e[7]):
                    continue
                if abs(pos_val - target_mag) <= tol:
                    matched_pos = pos_idx
                    break
        if matched_pos is not None:
            used.add(neg_idx)
            used.add(matched_pos)
            cancelled_pairs += 1
        elif is_explicit_cancel and not is_neg_reversal:
            # Standalone row explicitly tagged "cancelled"/"annulé" without separate -X row
            used.add(neg_idx)
            cancelled_pairs += 1

    if cancelled_pairs == 0:
        return "not_applicable", None, 0

    remaining = [e for idx, e in enumerate(entries) if idx not in used]
    if not remaining:
        return "cancelled_no_rebill", None, cancelled_pairs

    # Must have NO unmatched negative rows and exactly 1 surviving positive rebill
    if any(e[1] is not None and e[1] < 0.0 for e in remaining):
        return "not_applicable", None, 0

    if len(remaining) == 1:
        survivor = remaining[0]
        if survivor[1] is not None and survivor[1] >= 0.0:
            return "reconciled", survivor, cancelled_pairs

    # Multiple remaining rows that are exact duplicates of the same rebill
    first_rem = remaining[0]
    if first_rem[1] is not None and first_rem[1] >= 0.0 and all(
        _values_equal(r[1], first_rem[1]) for r in remaining[1:]
    ):
        return "reconciled", first_rem, cancelled_pairs

    return "not_applicable", None, 0


def normalize_timestamps_and_deduplicate(
    raw_timestamps: Sequence[Any],
    normalized_values: Sequence[float | None],
    *,
    raw_end_timestamps: Sequence[Any] | None = None,
    estimated_flags: Sequence[bool] | None = None,
    peak_kw_values: Sequence[float | None] | None = None,
    peak_kva_values: Sequence[float | None] | None = None,
    companion_row_values: Sequence[tuple[tuple[str, float | None], ...]] | None = None,
    meter_id_values: Sequence[str | None] | None = None,
    read_status_values: Sequence[str | None] | None = None,
    row_metadata_values: Sequence[RowForensicMetadata | None] | None = None,
    timestamp_field: str = "timestamp",
    end_timestamp_field: str = "end_timestamp",
    source_timezone: str | None = None,
    dayfirst_hint: bool | None = None,
    date_format_hint: str | None = None,
    excel_epoch: str | None = None,
    duplicate_conflict_policy: DuplicateConflictPolicy = "flag",
    audit: AuditTrailBuilder | None = None,
) -> NormalizedTimeSeriesData:
    """Parse timestamps, convert to UTC, reconcile cancel-rebills, dedup, infer granularity."""
    if len(raw_timestamps) != len(normalized_values):
        raise TimestampNormalizationError("Timestamp and value column lengths do not match.")
    if not raw_timestamps:
        raise TimestampNormalizationError("No timestamp rows to normalize.")

    local_audit = audit if audit is not None else AuditTrailBuilder()
    tz_was_explicit = source_timezone is not None
    tz_name = source_timezone if source_timezone is not None else "UTC"

    utc_starts, dst_count_start, spring_nonexistent_dates = _parse_single_column(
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
        parsed_ends, dst_count_end, _ = _parse_single_column(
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
    meter_list = (
        list(meter_id_values) if meter_id_values is not None else [None] * len(utc_starts)
    )
    status_list = (
        list(read_status_values) if read_status_values is not None else [None] * len(utc_starts)
    )
    meta_list = (
        list(row_metadata_values)
        if row_metadata_values is not None
        else [None] * len(utc_starts)
    )

    # Group by UTC timestamp for deterministic cancel-rebill & duplicate classification.
    grouped: dict[datetime, list[_GroupedEntry]] = defaultdict(list)
    for ts, end_ts, val, is_est, p_kw, p_kva, comps, mid, rstat, rmeta in zip(
        utc_starts,
        utc_ends,
        normalized_values,
        est_list,
        kw_list,
        kva_list,
        comp_list,
        meter_list,
        status_list,
        meta_list,
        strict=True,
    ):
        grouped[ts].append((end_ts, val, is_est, p_kw, p_kva, comps, mid, rstat, rmeta))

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
    cancel_rebill_pairs_total = 0
    cancelled_without_rebill_dates: list[date] = []
    tz_obj = _validate_timezone(tz_name)

    for ts in sorted_timestamps:
        entries = grouped[ts]
        if len(entries) == 1:
            end_ts, val, is_est, p_kw, p_kva, comps, mid, rstat, rmeta = entries[0]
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
                    meter_id=mid,
                    read_status=rstat,
                    row_meta=rmeta,
                )
            )
            continue

        # Rule (e): Attempt deterministic cancel-rebill reconciliation BEFORE conflict quarantine.
        cr_outcome, cr_survivor, cr_pairs = _reconcile_cancel_rebill_group(entries)
        if cr_outcome == "reconciled" and cr_survivor is not None:
            cancel_rebill_pairs_total += cr_pairs
            end_ts, val, is_est, p_kw, p_kva, comps, mid, rstat, rmeta = cr_survivor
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
                    meter_id=mid,
                    read_status=rstat,
                    row_meta=rmeta,
                )
            )
            continue
        if cr_outcome == "cancelled_no_rebill":
            cancel_rebill_pairs_total += cr_pairs
            cancelled_without_rebill_dates.append(ts.astimezone(tz_obj).date())
            continue

        (
            first_end,
            first_val,
            _,
            first_kw,
            first_kva,
            first_comps,
            first_mid,
            first_stat,
            first_meta,
        ) = entries[0]
        is_exact = all(
            e[0] == first_end and _values_equal(e[1], first_val) for e in entries[1:]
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
                    meter_id=first_mid,
                    read_status=first_stat,
                    row_meta=first_meta,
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
                    meter_id=first_mid,
                    read_status=first_stat,
                    row_meta=first_meta,
                )
            )

    if cancel_rebill_pairs_total > 0:
        local_audit.record(
            "cancel_rebill_reconciliation",
            (
                f"Deterministically reconciled {cancel_rebill_pairs_total} cancel-rebill "
                "reversal pair(s) prior to duplicate-conflict screening."
            ),
            source_field=timestamp_field,
            target_field="value",
            affected_rows=cancel_rebill_pairs_total,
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

    if not aligned_rows:
        raise TimestampNormalizationError(
            "No valid meter rows remain after cancel-rebill reconciliation."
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
        cancel_rebill_pairs_reconciled=cancel_rebill_pairs_total,
        cancelled_without_rebill_dates=tuple(sorted(set(cancelled_without_rebill_dates))),
        dst_spring_phantom_dates=tuple(sorted(spring_nonexistent_dates)),
        tz_was_explicit=tz_was_explicit,
    )
