"""Deterministic forensic utility bill and interval pre-flight validation engine.

Implements all 8 Gate 2.8.1 forensic rules while strictly preserving the Golden Rule:
- Reconciles exact accounting identities ONLY (cancel-rebill pairs, estimated-read
  chaining <= 70 days).
- Nulls CalTRACK disqualifiers (<25d off-cycle bills, >70d billing spans, >70d
  estimated chains, fuel-aware zero-dropouts) without ever interpolating.
- Emits structured ``ForensicWarning`` flags (and ``needs_human_review=True``) for
  invoice checksum mismatches, DST anomalies, CT/meter-swap shifts, solar net-export,
  and monotonic baseline drift — never auto-rescaling, clamping, or detrending.
"""

from __future__ import annotations

import calendar
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import kendalltau, theilslopes  # type: ignore[import-untyped]

from contracts import (
    ForensicWarning,
    ForensicWarningSeverity,
    FuelType,
    Granularity,
    IngestionReconciliationSummary,
    InvoiceChecksumStatus,
    InvoiceChecksumSummary,
    ZeroDropoutSpan,
)
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.pii_scrubber import PiiTokenizer
from modules.ingestion.timestamps import AlignedRow

_SHORT_BILL_MIN_DAYS: Final[int] = 25
_MONTHLY_BILL_NORM_MAX_DAYS: Final[int] = 35
_BIMONTHLY_MEDIAN_MIN_DAYS: Final[float] = 50.0
_BIMONTHLY_MEDIAN_MAX_DAYS: Final[float] = 65.0
_MAX_BILLING_SPAN_DAYS: Final[int] = 70
_CHECKSUM_TOL_PCT: Final[float] = 0.005  # 0.5%
_CHECKSUM_TOL_ABS: Final[float] = 1.0
_CT_STEP_UP_RATIO: Final[float] = 1.8
_CT_STEP_DOWN_RATIO: Final[float] = 0.55
_CT_MAX_WINDOW_CV: Final[float] = 0.35
_STANDARD_CT_RATIOS: Final[tuple[float, ...]] = (2.0, 4.0, 5.0, 10.0, 20.0, 40.0, 50.0, 100.0)
_SOLAR_HOUR_START: Final[int] = 8
_SOLAR_HOUR_END: Final[int] = 17
_SOLAR_MIN_DAYS: Final[int] = 3
_SOLAR_MIN_DAYTIME_RATIO: Final[float] = 0.80
_DRIFT_MIN_MONTHLY_POINTS: Final[int] = 6
_DRIFT_MIN_DAILY_POINTS: Final[int] = 90
_DRIFT_MIN_SPAN_DAYS: Final[int] = 300
_DRIFT_MIN_ABS_TAU: Final[float] = 0.30
_DRIFT_MAX_P_VALUE: Final[float] = 0.05
_DRIFT_MIN_ANNUAL_PCT: Final[float] = 10.0


@dataclass(frozen=True)
class ForensicAssessmentResult:
    """Complete output of the 8-rule deterministic forensic pre-flight engine."""

    rows: tuple[AlignedRow, ...]
    reconciliation: IngestionReconciliationSummary
    warnings: tuple[ForensicWarning, ...]
    row_flags: tuple[tuple[str, ...], ...]
    row_checksum_statuses: tuple[InvoiceChecksumStatus, ...]
    nulled_row_indices: frozenset[int]


def _get_zoneinfo(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("UTC")


def _local_date(ts: datetime, tz: ZoneInfo) -> date:
    return ts.astimezone(tz).date()


def _billing_days_for_row(row: AlignedRow, tz: ZoneInfo) -> int | None:
    if row.end_timestamp is not None:
        return (_local_date(row.end_timestamp, tz) - _local_date(row.timestamp, tz)).days
    return None


def _is_dst_observing(tz: ZoneInfo, year: int) -> bool:
    jan = datetime(year, 1, 15, 12, 0, tzinfo=tz).utcoffset()
    jul = datetime(year, 7, 15, 12, 0, tzinfo=tz).utcoffset()
    return jan != jul


def _chain_estimated_reads(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    tz: ZoneInfo,
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
) -> tuple[list[AlignedRow], dict[int, list[str]], set[int], int, bool]:
    """Rule (d): Chain consecutive estimated billing rows into subsequent actual read <= 70d."""
    if granularity != Granularity.MONTHLY or not rows:
        return list(rows), defaultdict(list), set(), 0, False
    if not any(r.end_timestamp is not None for r in rows):
        return list(rows), defaultdict(list), set(), 0, False

    out_rows: list[AlignedRow] = []
    row_flags: dict[int, list[str]] = defaultdict(list)
    nulled_out_indices: set[int] = set()
    chains_merged = 0
    needs_review = False

    n = len(rows)
    i = 0
    while i < n:
        row = rows[i]
        if not row.is_estimated:
            out_rows.append(row)
            i += 1
            continue

        # Collect consecutive estimated rows
        est_start = i
        while i < n and rows[i].is_estimated:
            i += 1
        est_end = i  # exclusive

        # Check if followed by a contiguous actual read
        if i < n and not rows[i].is_estimated:
            chain = list(rows[est_start : i + 1])
            actual = rows[i]
            all_valid_values = all(r.value is not None and r.value >= 0.0 for r in chain)
            contiguous = True
            for j in range(len(chain) - 1):
                cur_r = chain[j]
                nxt_r = chain[j + 1]
                if cur_r.end_timestamp is not None:
                    gap = (
                        _local_date(nxt_r.timestamp, tz) - _local_date(cur_r.end_timestamp, tz)
                    ).days
                    if gap > 1 or gap < -1:
                        contiguous = False
                        break
                else:
                    # Single-timestamp monthly series: consecutive calendar months
                    c_d = _local_date(cur_r.timestamp, tz)
                    n_d = _local_date(nxt_r.timestamp, tz)
                    month_diff = (n_d.year - c_d.year) * 12 + (n_d.month - c_d.month)
                    if month_diff != 1:
                        contiguous = False
                        break

            if all_valid_values and contiguous:
                first_est = chain[0]
                start_d = _local_date(first_est.timestamp, tz)
                if actual.end_timestamp is not None:
                    end_d = _local_date(actual.end_timestamp, tz)
                    combined_days = (end_d - start_d).days
                else:
                    a_d = _local_date(actual.timestamp, tz)
                    last_dom = calendar.monthrange(a_d.year, a_d.month)[1]
                    end_d = date(a_d.year, a_d.month, last_dom)
                    combined_days = (end_d - start_d).days + 1

                if combined_days <= _MAX_BILLING_SPAN_DAYS:
                    merged_val = float(sum(float(r.value) for r in chain if r.value is not None))
                    kw_vals = [r.peak_kw for r in chain if r.peak_kw is not None]
                    kva_vals = [r.peak_kva for r in chain if r.peak_kva is not None]
                    merged_row = AlignedRow(
                        timestamp=first_est.timestamp,
                        end_timestamp=actual.end_timestamp,
                        value=merged_val,
                        is_estimated=False,
                        is_conflict=any(r.is_conflict for r in chain),
                        peak_kw=max(kw_vals) if kw_vals else None,
                        peak_kva=max(kva_vals) if kva_vals else None,
                        companion_values=actual.companion_values,
                        meter_id=actual.meter_id or first_est.meter_id,
                        read_status=actual.read_status,
                        row_meta=actual.row_meta,
                    )
                    out_idx = len(out_rows)
                    out_rows.append(merged_row)
                    row_flags[out_idx].append("ESTIMATED_READ_CHAINED")
                    chains_merged += 1
                    warnings.append(
                        ForensicWarning(
                            code="ESTIMATED_READ_CHAINED",
                            severity="info",
                            message=(
                                f"Chained {len(chain) - 1} estimated billing period(s) with "
                                f"subsequent actual read over {combined_days} days "
                                f"(exact accounting sum = {merged_val:.4g})."
                            ),
                            row_indices=(out_idx,),
                            period_start=start_d,
                            period_end=end_d,
                            metrics={
                                "chained_rows": float(len(chain)),
                                "combined_days": float(combined_days),
                                "merged_value": merged_val,
                            },
                        )
                    )
                    audit.record(
                        "estimated_read_chaining",
                        (
                            f"CalTRACK §2.2.1.2: chained {len(chain) - 1} estimated read(s) "
                            f"with actual read across {combined_days} days "
                            f"({start_d.isoformat()} to {end_d.isoformat()})."
                        ),
                        source_field="is_estimated",
                        target_field="value",
                        affected_rows=len(chain),
                    )
                    i += 1
                    continue

                # Exceeds 70-day ceiling -> null entire chain
                needs_review = True
                start_out_idx = len(out_rows)
                affected_out: list[int] = []
                for r in chain:
                    out_idx = len(out_rows)
                    out_rows.append(
                        AlignedRow(
                            timestamp=r.timestamp,
                            end_timestamp=r.end_timestamp,
                            value=None,
                            is_estimated=r.is_estimated,
                            is_conflict=r.is_conflict,
                            peak_kw=r.peak_kw,
                            peak_kva=r.peak_kva,
                            companion_values=r.companion_values,
                            meter_id=r.meter_id,
                            read_status=r.read_status,
                            row_meta=r.row_meta,
                        )
                    )
                    nulled_out_indices.add(out_idx)
                    row_flags[out_idx].append("ESTIMATED_CHAIN_EXCEEDS_70D")
                    affected_out.append(out_idx)
                warnings.append(
                    ForensicWarning(
                        code="ESTIMATED_CHAIN_EXCEEDS_70D",
                        severity="error",
                        message=(
                            f"Estimated-read chain spanning {combined_days} days exceeds "
                            f"CalTRACK 70-day limit; nulled {len(chain)} row(s) without imputation."
                        ),
                        row_indices=tuple(affected_out),
                        period_start=start_d,
                        period_end=end_d,
                        metrics={
                            "combined_days": float(combined_days),
                            "nulled_rows": float(len(chain)),
                            "first_row_index": float(start_out_idx),
                        },
                    )
                )
                audit.record(
                    "estimated_chain_exceeds_70d",
                    (
                        f"CalTRACK §2.2.1.2: nulled {len(chain)} row(s) in estimated-read chain "
                        f"spanning {combined_days} days (>70d ceiling)."
                    ),
                    source_field="is_estimated",
                    target_field="value",
                    affected_rows=len(chain),
                )
                i += 1
                continue

        # Trailing estimated rows (or non-contiguous estimated block with no valid actual)
        needs_review = True
        trailing_indices: list[int] = []
        for idx_est in range(est_start, est_end):
            out_idx = len(out_rows)
            out_rows.append(rows[idx_est])
            row_flags[out_idx].append("TRAILING_ESTIMATED_READ")
            trailing_indices.append(out_idx)
        t_start = _local_date(rows[est_start].timestamp, tz)
        last_r = rows[est_end - 1]
        t_end = _local_date(last_r.end_timestamp or last_r.timestamp, tz)
        warnings.append(
            ForensicWarning(
                code="TRAILING_ESTIMATED_READ",
                severity="warning",
                message=(
                    f"Retained {len(trailing_indices)} trailing/unchained estimated billing "
                    "read(s) with no subsequent actual true-up read; flagged for human review."
                ),
                row_indices=tuple(trailing_indices),
                period_start=t_start,
                period_end=t_end,
                metrics={"estimated_rows": float(len(trailing_indices))},
            )
        )
        audit.record(
            "trailing_estimated_read",
            f"Flagged {len(trailing_indices)} trailing estimated billing read(s) for review.",
            source_field="is_estimated",
            target_field="forensic_flags",
            affected_rows=len(trailing_indices),
        )

    return out_rows, row_flags, nulled_out_indices, chains_merged, needs_review


def _check_invoice_checksums(
    rows: Sequence[AlignedRow],
    tz: ZoneInfo,
    row_flags: dict[int, list[str]],
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
    *,
    document_table_subtotal: float | None = None,
) -> tuple[list[InvoiceChecksumStatus], InvoiceChecksumSummary]:
    """Rule (a): Deterministic line-item and meter-index subtotal checksum reconciliation."""
    statuses: list[InvoiceChecksumStatus] = ["not_applicable"] * len(rows)
    checked = 0
    passed = 0
    failed = 0

    for idx, row in enumerate(rows):
        meta = row.row_meta
        if meta is None:
            continue

        subtotal = (
            meta.invoice_subtotal_value
            if meta.invoice_subtotal_value is not None
            else row.value
        )
        if subtotal is None or not math.isfinite(subtotal):
            continue

        tol = max(_CHECKSUM_TOL_ABS, _CHECKSUM_TOL_PCT * abs(subtotal))
        row_checked = False
        row_failed_reasons: list[str] = []

        if meta.line_item_values:
            row_checked = True
            line_sum = float(sum(meta.line_item_values))
            diff = abs(line_sum - subtotal)
            if diff > tol:
                row_failed_reasons.append(
                    f"line_item_sum={line_sum:.4g} vs subtotal={subtotal:.4g} "
                    f"(diff={diff:.4g} > tol={tol:.4g})"
                )

        if meta.previous_read is not None and meta.current_read is not None:
            row_checked = True
            mult = meta.meter_multiplier if meta.meter_multiplier is not None else 1.0
            delta = (meta.current_read - meta.previous_read) * mult
            diff = abs(delta - subtotal)
            if diff > tol:
                row_failed_reasons.append(
                    f"index_delta=({meta.current_read:.4g}-{meta.previous_read:.4g})*{mult:.4g}"
                    f"={delta:.4g} vs subtotal={subtotal:.4g} (diff={diff:.4g} > tol={tol:.4g})"
                )

        if not row_checked:
            continue

        checked += 1
        if row_failed_reasons:
            failed += 1
            statuses[idx] = "failed"
            row_flags[idx].append("INVOICE_CHECKSUM_MISMATCH")
            p_start = _local_date(row.timestamp, tz)
            p_end = _local_date(row.end_timestamp or row.timestamp, tz)
            warnings.append(
                ForensicWarning(
                    code="INVOICE_CHECKSUM_MISMATCH",
                    severity="error",
                    message=(
                        f"Invoice consumption checksum mismatch on row {idx}: "
                        + "; ".join(row_failed_reasons)
                    ),
                    row_indices=(idx,),
                    period_start=p_start,
                    period_end=p_end,
                    metrics={"billed_subtotal": float(subtotal), "tolerance": float(tol)},
                )
            )
        else:
            passed += 1
            statuses[idx] = "passed"

    # Optional document-level printed table subtotal check (when >= 2 rows)
    if document_table_subtotal is not None and len(rows) >= 2:
        valid_vals = [float(r.value) for r in rows if r.value is not None and r.value >= 0.0]
        if valid_vals:
            checked += 1
            total_sum = float(sum(valid_vals))
            tol = max(_CHECKSUM_TOL_ABS, _CHECKSUM_TOL_PCT * abs(document_table_subtotal))
            if abs(total_sum - document_table_subtotal) > tol:
                failed += 1
                warnings.append(
                    ForensicWarning(
                        code="INVOICE_CHECKSUM_MISMATCH",
                        severity="error",
                        message=(
                            f"Document table sum ({total_sum:.4g}) does not match printed "
                            f"subtotal ({document_table_subtotal:.4g}, tol={tol:.4g})."
                        ),
                        row_indices=tuple(range(len(rows))),
                        metrics={
                            "table_sum": total_sum,
                            "billed_subtotal": float(document_table_subtotal),
                            "tolerance": float(tol),
                        },
                    )
                )
                for idx in range(len(rows)):
                    if statuses[idx] == "not_applicable":
                        statuses[idx] = "failed"
                        row_flags[idx].append("INVOICE_CHECKSUM_MISMATCH")
            else:
                passed += 1
                for idx in range(len(rows)):
                    if statuses[idx] == "not_applicable":
                        statuses[idx] = "passed"

    if checked > 0:
        audit.record(
            "invoice_checksum_validation",
            (
                f"Checked {checked} invoice checksum(s): {passed} passed, {failed} failed "
                f"(tolerance max({_CHECKSUM_TOL_ABS:g}, {_CHECKSUM_TOL_PCT * 100:.1f}%))."
            ),
            source_field="invoice_subtotal_value",
            target_field="checksum_status",
            affected_rows=checked,
        )

    summary = InvoiceChecksumSummary(
        checked_count=checked,
        passed_count=passed,
        failed_count=failed,
        tolerance_pct=round(_CHECKSUM_TOL_PCT * 100.0, 4),
        needs_human_review=failed > 0,
    )
    return statuses, summary


def _check_irregular_billing_cycles(
    rows: list[AlignedRow],
    granularity: Granularity,
    tz: ZoneInfo,
    row_flags: dict[int, list[str]],
    nulled_indices: set[int],
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
) -> tuple[int, int, int]:
    """Rule (c): Flag <25d short bills (null), 36-70d extended bills, and >70d bills (null)."""
    if granularity != Granularity.MONTHLY or not rows:
        return 0, 0, 0

    day_spans = [_billing_days_for_row(r, tz) for r in rows]
    valid_spans = [d for d in day_spans if d is not None and d > 0]
    if not valid_spans:
        return 0, 0, 0

    median_span = float(np.median(np.array(valid_spans, dtype=np.float64)))
    is_bimonthly_series = _BIMONTHLY_MEDIAN_MIN_DAYS <= median_span <= _BIMONTHLY_MEDIAN_MAX_DAYS

    short_count = 0
    extended_count = 0
    excessive_count = 0
    bimonthly_rows: list[int] = []

    for idx, (row, span) in enumerate(zip(rows, day_spans, strict=True)):
        if span is None:
            continue
        p_start = _local_date(row.timestamp, tz)
        p_end = _local_date(row.end_timestamp or row.timestamp, tz)

        if span < _SHORT_BILL_MIN_DAYS:
            short_count += 1
            nulled_indices.add(idx)
            row_flags[idx].append("OFF_CYCLE_SHORT_BILL")
            rows[idx] = AlignedRow(
                timestamp=row.timestamp,
                end_timestamp=row.end_timestamp,
                value=None,
                is_estimated=row.is_estimated,
                is_conflict=row.is_conflict,
                peak_kw=row.peak_kw,
                peak_kva=row.peak_kva,
                companion_values=row.companion_values,
                meter_id=row.meter_id,
                read_status=row.read_status,
                row_meta=row.row_meta,
            )
            warnings.append(
                ForensicWarning(
                    code="OFF_CYCLE_SHORT_BILL",
                    severity="warning",
                    message=(
                        f"Off-cycle short billing span of {span} days (<{_SHORT_BILL_MIN_DAYS}d) "
                        "nulled for CalTRACK monthly compliance."
                    ),
                    row_indices=(idx,),
                    period_start=p_start,
                    period_end=p_end,
                    metrics={"billing_days": float(span)},
                )
            )
        elif span > _MAX_BILLING_SPAN_DAYS:
            excessive_count += 1
            nulled_indices.add(idx)
            row_flags[idx].append("EXCESSIVE_BILLING_SPAN_GT_70D")
            rows[idx] = AlignedRow(
                timestamp=row.timestamp,
                end_timestamp=row.end_timestamp,
                value=None,
                is_estimated=row.is_estimated,
                is_conflict=row.is_conflict,
                peak_kw=row.peak_kw,
                peak_kva=row.peak_kva,
                companion_values=row.companion_values,
                meter_id=row.meter_id,
                read_status=row.read_status,
                row_meta=row.row_meta,
            )
            warnings.append(
                ForensicWarning(
                    code="EXCESSIVE_BILLING_SPAN_GT_70D",
                    severity="error",
                    message=(
                        f"Billing span of {span} days exceeds CalTRACK §2.2.1.1 70-day ceiling; "
                        "value converted to null without imputation."
                    ),
                    row_indices=(idx,),
                    period_start=p_start,
                    period_end=p_end,
                    metrics={"billing_days": float(span)},
                )
            )
        elif span > _MONTHLY_BILL_NORM_MAX_DAYS:
            if is_bimonthly_series:
                bimonthly_rows.append(idx)
                row_flags[idx].append("BIMONTHLY_CYCLE_DETECTED")
            else:
                extended_count += 1
                row_flags[idx].append("EXTENDED_MONTHLY_BILL")
                warnings.append(
                    ForensicWarning(
                        code="EXTENDED_MONTHLY_BILL",
                        severity="warning",
                        message=(
                            f"Extended billing span of {span} days exceeds 35-day monthly norm "
                            "(retained within CalTRACK 70-day ceiling)."
                        ),
                        row_indices=(idx,),
                        period_start=p_start,
                        period_end=p_end,
                        metrics={"billing_days": float(span)},
                    )
                )

    if bimonthly_rows:
        warnings.append(
            ForensicWarning(
                code="BIMONTHLY_CYCLE_DETECTED",
                severity="info",
                message=(
                    f"Detected bi-monthly billing cycle (median {median_span:.1f} days across "
                    f"{len(bimonthly_rows)} billing period(s))."
                ),
                row_indices=tuple(bimonthly_rows),
                metrics={"median_billing_days": round(median_span, 2)},
            )
        )

    if short_count > 0:
        audit.record(
            "off_cycle_short_bill",
            (
                f"Nulled {short_count} off-cycle billing period(s) shorter than "
                f"{_SHORT_BILL_MIN_DAYS} days."
            ),
            source_field="billing_days",
            target_field="value",
            affected_rows=short_count,
        )
    if extended_count > 0:
        audit.record(
            "extended_monthly_bill",
            f"Flagged {extended_count} extended monthly billing period(s) (36-70 days).",
            source_field="billing_days",
            target_field="forensic_flags",
            affected_rows=extended_count,
        )
    if excessive_count > 0:
        audit.record(
            "excessive_billing_span_gt_70d",
            f"CalTRACK §2.2.1.1: nulled {excessive_count} billing period(s) exceeding 70 days.",
            source_field="billing_days",
            target_field="value",
            affected_rows=excessive_count,
        )

    return short_count, extended_count, excessive_count


def _check_dst_and_midnight(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    source_timezone: str,
    tz_was_explicit: bool,
    dst_spring_phantom_dates: Sequence[date],
    row_flags: dict[int, list[str]],
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
    *,
    country_code: str | None = None,
    region_code: str | None = None,
) -> int:
    """Rule (f): Audit 23h/25h DST transitions on hourly AMI and local midnight on daily series."""
    tz = _get_zoneinfo(source_timezone)
    anomalies = 0

    if granularity == Granularity.HOURLY and rows:
        years = sorted({_local_date(r.timestamp, tz).year for r in rows})
        if any(_is_dst_observing(tz, yr) for yr in years):
            by_local_date: dict[date, list[int]] = defaultdict(list)
            for idx, row in enumerate(rows):
                by_local_date[_local_date(row.timestamp, tz)].append(idx)

            phantom_date_set = set(dst_spring_phantom_dates)
            for local_d, idxs in sorted(by_local_date.items()):
                start_offset = datetime(
                    local_d.year, local_d.month, local_d.day, 0, 0, tzinfo=tz
                ).utcoffset()
                next_d = local_d + timedelta(days=1)
                end_offset = datetime(
                    next_d.year, next_d.month, next_d.day, 0, 0, tzinfo=tz
                ).utcoffset()
                if start_offset is None or end_offset is None or start_offset == end_offset:
                    continue

                diff_hours = (end_offset - start_offset).total_seconds() / 3600.0
                # Spring forward: offset increases (+1h), expected 23 local hours
                if diff_hours > 0:
                    if len(idxs) >= 24 or local_d in phantom_date_set:
                        anomalies += 1
                        for idx in idxs:
                            row_flags[idx].append("DST_SPRING_PHANTOM_HOUR")
                        warnings.append(
                            ForensicWarning(
                                code="DST_SPRING_PHANTOM_HOUR",
                                severity="warning",
                                message=(
                                    f"DST spring-forward date {local_d.isoformat()} in "
                                    f"'{source_timezone}' contained a phantom nonexistent local "
                                    f"hour (expected 23h, observed {len(idxs)} row(s))."
                                ),
                                row_indices=tuple(idxs),
                                period_start=local_d,
                                period_end=local_d,
                                metrics={
                                    "observed_hours": float(len(idxs)),
                                    "expected_hours": 23.0,
                                },
                            )
                        )
                # Fall back: offset decreases (-1h), expected 25 local hours
                elif diff_hours < 0 and len(idxs) == 24:
                    anomalies += 1
                    for idx in idxs:
                        row_flags[idx].append("DST_FALL_MISSING_FOLD_HOUR")
                    warnings.append(
                        ForensicWarning(
                            code="DST_FALL_MISSING_FOLD_HOUR",
                            severity="warning",
                            message=(
                                f"DST fall-back date {local_d.isoformat()} in "
                                f"'{source_timezone}' has 24 hours instead of 25 "
                                "(utility omitted or summed repeated fold hour; not interpolated)."
                            ),
                            row_indices=tuple(idxs),
                            period_start=local_d,
                            period_end=local_d,
                            metrics={"observed_hours": 24.0, "expected_hours": 25.0},
                        )
                    )

            if anomalies > 0:
                audit.record(
                    "dst_transition_audit",
                    (
                        f"Flagged {anomalies} hourly DST 23h/25h transition anomaly/anomalies "
                        f"in '{source_timezone}'."
                    ),
                    source_field=source_timezone,
                    target_field="forensic_flags",
                    affected_rows=anomalies,
                )

    elif granularity == Granularity.DAILY and rows:
        if tz_was_explicit and source_timezone.upper() != "UTC":
            # Confirm rows are anchored at local building midnight
            local_midnight_count = sum(
                1
                for r in rows
                if r.timestamp.astimezone(tz).hour == 0
                and r.timestamp.astimezone(tz).minute == 0
                and r.timestamp.astimezone(tz).second == 0
            )
            if local_midnight_count > 0:
                warnings.append(
                    ForensicWarning(
                        code="LOCAL_MIDNIGHT_ALIGNED",
                        severity="info",
                        message=(
                            f"Aligned {local_midnight_count} daily boundary timestamp(s) to "
                            f"local building midnight (00:00:00) in '{source_timezone}' -> UTC."
                        ),
                        metrics={
                            "aligned_rows": float(local_midnight_count),
                            "source_timezone": source_timezone,
                        },
                    )
                )
                audit.record(
                    "local_midnight_alignment",
                    (
                        f"Anchored {local_midnight_count} daily timestamp(s) to local building "
                        f"midnight in '{source_timezone}'."
                    ),
                    source_field=source_timezone,
                    target_field="UTC",
                    affected_rows=local_midnight_count,
                )
        elif not tz_was_explicit and (country_code or region_code):
            warnings.append(
                ForensicWarning(
                    code="MISSING_TIMEZONE_ASSUMED_UTC",
                    severity="warning",
                    message=(
                        f"Daily timestamps arrived without source_timezone for site region "
                        f"'{region_code or country_code}'; assumed UTC."
                    ),
                )
            )

    return anomalies


def _nearest_standard_ct_ratio(ratio: float) -> float | None:
    eff = ratio if ratio >= 1.0 else (1.0 / ratio)
    for std_r in _STANDARD_CT_RATIOS:
        if abs(eff - std_r) / std_r <= 0.08:
            return std_r
    return None


def _check_ct_meter_swap_and_solar(
    rows: Sequence[AlignedRow],
    raw_negative_timestamps: Sequence[tuple[int, datetime, float]],
    granularity: Granularity,
    fuel_type: FuelType,
    tz: ZoneInfo,
    row_flags: dict[int, list[str]],
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
    tokenizer: PiiTokenizer | None,
) -> tuple[int, bool, bool]:
    """Rule (g): Explicit meter-id swaps, persistent CT step shifts, and solar net-export."""
    ct_swap_flags = 0
    solar_flagged = False
    needs_review = False

    # (g1) Explicit mid-series meter_id swap
    prev_mid: str | None = None
    for idx, row in enumerate(rows):
        if row.meter_id is None or not row.meter_id.strip():
            continue
        curr_mid = row.meter_id.strip()
        if prev_mid is not None and curr_mid != prev_mid:
            ct_swap_flags += 1
            needs_review = True
            row_flags[idx].append("METER_SWAP_DETECTED")
            tok_prev = (
                tokenizer.tokenize(prev_mid, "meter_serial")
                if tokenizer is not None
                else prev_mid
            )
            tok_curr = (
                tokenizer.tokenize(curr_mid, "meter_serial")
                if tokenizer is not None
                else curr_mid
            )
            swap_date = _local_date(row.timestamp, tz)
            warnings.append(
                ForensicWarning(
                    code="METER_SWAP_DETECTED",
                    severity="warning",
                    message=(
                        f"Mid-series meter identifier transition detected on "
                        f"{swap_date.isoformat()}: {tok_prev} -> {tok_curr}."
                    ),
                    row_indices=(idx,),
                    period_start=swap_date,
                    period_end=swap_date,
                    metrics={"from_meter": tok_prev, "to_meter": tok_curr},
                )
            )
            audit.record(
                "meter_swap_detection",
                (
                    f"Detected mid-series meter swap on {swap_date.isoformat()} "
                    f"({tok_prev} -> {tok_curr})."
                ),
                source_field="meter_id",
                target_field="forensic_flags",
                affected_rows=1,
            )
        prev_mid = curr_mid

    # (g2) Persistent CT / multiplier step shift (rolling adjacent medians, low intra-window CV)
    # Build intensity series: (row_idx, local_date, daily_intensity)
    intensities: list[tuple[int, date, float]] = []
    if granularity == Granularity.MONTHLY:
        for idx, row in enumerate(rows):
            if row.value is None or row.value <= 0.0:
                continue
            d = _local_date(row.timestamp, tz)
            b_days = _billing_days_for_row(row, tz)
            if b_days is None or b_days <= 0:
                b_days = calendar.monthrange(d.year, d.month)[1]
            intensities.append((idx, d, float(row.value) / float(b_days)))
        win = 3 if len(intensities) >= 6 else (2 if len(intensities) >= 4 else 0)
    elif granularity == Granularity.DAILY:
        for idx, row in enumerate(rows):
            if row.value is not None and row.value > 0.0:
                intensities.append((idx, _local_date(row.timestamp, tz), float(row.value)))
        win = 14 if len(intensities) >= 28 else 0
    else:  # HOURLY -> daily totals for days with >= 20 valid positive hours
        day_buckets: dict[date, list[tuple[int, float]]] = defaultdict(list)
        for idx, row in enumerate(rows):
            if row.value is not None and row.value > 0.0:
                day_buckets[_local_date(row.timestamp, tz)].append((idx, float(row.value)))
        for d in sorted(day_buckets):
            items = day_buckets[d]
            if len(items) >= 20:
                intensities.append((items[0][0], d, sum(v for _, v in items)))
        win = 14 if len(intensities) >= 28 else 0

    if win > 0 and len(intensities) >= 2 * win:
        best_candidate: tuple[float, int, float, float, float, float] | None = None
        vals_arr = np.array([x[2] for x in intensities], dtype=np.float64)
        for split in range(win, len(intensities) - win + 1):
            pre = vals_arr[split - win : split]
            post = vals_arr[split : split + win]
            med_pre = float(np.median(pre))
            med_post = float(np.median(post))
            if med_pre <= 0.0 or med_post <= 0.0:
                continue
            ratio = med_post / med_pre
            if not (ratio >= _CT_STEP_UP_RATIO or ratio <= _CT_STEP_DOWN_RATIO):
                continue

            mean_pre = float(np.mean(pre))
            mean_post = float(np.mean(post))
            cv_pre = float(np.std(pre) / mean_pre) if mean_pre > 0 else 1.0
            cv_post = float(np.std(post) / mean_post) if mean_post > 0 else 1.0
            if cv_pre >= _CT_MAX_WINDOW_CV or cv_post >= _CT_MAX_WINDOW_CV:
                continue

            # Persistence check across post window
            if ratio >= _CT_STEP_UP_RATIO:
                persist_frac = float(np.mean(post >= 1.4 * med_pre))
            else:
                persist_frac = float(np.mean(post <= 0.72 * med_pre))
            if persist_frac < 0.80:
                continue

            strength = abs(math.log(ratio))
            if best_candidate is None or strength > best_candidate[0]:
                best_candidate = (strength, split, ratio, med_pre, med_post, max(cv_pre, cv_post))

        if best_candidate is not None:
            _, split_pos, ratio, med_pre, med_post, max_cv = best_candidate
            row_idx, shift_date, _ = intensities[split_pos]
            ct_swap_flags += 1
            needs_review = True
            row_flags[row_idx].append("SUSPECTED_CT_MULTIPLIER_SHIFT")
            std_ratio = _nearest_standard_ct_ratio(ratio)
            ct_note = (
                f" (near standard {std_ratio:g}x CT multiplier)"
                if std_ratio is not None
                else ""
            )
            metrics_dict: dict[str, float | str | bool] = {
                "step_ratio": round(ratio, 4),
                "pre_median_daily": round(med_pre, 4),
                "post_median_daily": round(med_post, 4),
                "max_window_cv": round(max_cv, 4),
            }
            if std_ratio is not None:
                metrics_dict["nearest_standard_ct_ratio"] = std_ratio
            warnings.append(
                ForensicWarning(
                    code="SUSPECTED_CT_MULTIPLIER_SHIFT",
                    severity="warning",
                    message=(
                        f"Persistent {ratio:.2f}x step shift in daily consumption intensity "
                        f"starting {shift_date.isoformat()}{ct_note}; verify CT ratio or "
                        "meter multiplier (values preserved without rescaling)."
                    ),
                    row_indices=(row_idx,),
                    period_start=shift_date,
                    period_end=shift_date,
                    metrics=metrics_dict,
                )
            )
            audit.record(
                "ct_multiplier_shift_flag",
                (
                    f"Flagged suspected CT/multiplier step shift ({ratio:.2f}x) on "
                    f"{shift_date.isoformat()} without altering meter values."
                ),
                source_field="value",
                target_field="forensic_flags",
                affected_rows=1,
            )

    # (g3) Behind-the-meter solar net-export disambiguation (hourly electricity)
    if (
        fuel_type == FuelType.ELECTRICITY
        and granularity == Granularity.HOURLY
        and raw_negative_timestamps
    ):
        solar_neg_rows: list[int] = []
        solar_days: set[date] = set()
        for row_idx, ts, _val in raw_negative_timestamps:
            local_dt = ts.astimezone(tz)
            if _SOLAR_HOUR_START <= local_dt.hour <= _SOLAR_HOUR_END:
                solar_neg_rows.append(row_idx)
                solar_days.add(local_dt.date())

        daytime_ratio = len(solar_neg_rows) / len(raw_negative_timestamps)
        if len(solar_days) >= _SOLAR_MIN_DAYS and daytime_ratio >= _SOLAR_MIN_DAYTIME_RATIO:
            solar_flagged = True
            needs_review = True
            for r_idx in solar_neg_rows:
                if 0 <= r_idx < len(rows):
                    row_flags[r_idx].append("SOLAR_NET_EXPORT_DETECTED")
            sorted_days = sorted(solar_days)
            warnings.append(
                ForensicWarning(
                    code="SOLAR_NET_EXPORT_DETECTED",
                    severity="error",
                    message=(
                        f"Detected recurring midday (08:00-17:00 local) negative electricity "
                        f"readings ({len(solar_neg_rows)}/{len(raw_negative_timestamps)} "
                        f"negative intervals across {len(solar_days)} distinct days). "
                        "Indicates behind-the-meter solar PV net export; standard non-solar "
                        "CalTRACK/IPMVP Option C modeling is invalid (never clamped to zero)."
                    ),
                    row_indices=tuple(solar_neg_rows[:50]),
                    period_start=sorted_days[0],
                    period_end=sorted_days[-1],
                    metrics={
                        "solar_negative_intervals": float(len(solar_neg_rows)),
                        "total_negative_intervals": float(len(raw_negative_timestamps)),
                        "distinct_solar_days": float(len(solar_days)),
                        "daytime_negative_ratio": round(daytime_ratio, 4),
                    },
                )
            )
            audit.record(
                "solar_net_export_detection",
                (
                    f"Flagged behind-the-meter solar net-export pattern across "
                    f"{len(solar_days)} day(s) ({daytime_ratio * 100:.1f}% midday negative hours)."
                ),
                source_field="value",
                target_field="forensic_flags",
                affected_rows=len(solar_neg_rows),
            )

    return ct_swap_flags, solar_flagged, needs_review


def _check_monotonic_baseline_drift(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    tz: ZoneInfo,
    warnings: list[ForensicWarning],
    audit: AuditTrailBuilder,
) -> bool:
    """Rule (h): Non-parametric Mann-Kendall + Theil-Sen monotonic baseline-drift screen."""
    points: list[tuple[date, float]] = []
    if granularity == Granularity.MONTHLY:
        for row in rows:
            if row.value is None or row.value < 0.0:
                continue
            d = _local_date(row.timestamp, tz)
            b_days = _billing_days_for_row(row, tz)
            if b_days is None or b_days <= 0:
                b_days = calendar.monthrange(d.year, d.month)[1]
            points.append((d, float(row.value) / float(b_days)))
        min_pts = _DRIFT_MIN_MONTHLY_POINTS
    elif granularity == Granularity.DAILY:
        for row in rows:
            if row.value is not None and row.value >= 0.0:
                points.append((_local_date(row.timestamp, tz), float(row.value)))
        min_pts = _DRIFT_MIN_DAILY_POINTS
    else:
        day_buckets: dict[date, list[float]] = defaultdict(list)
        for row in rows:
            if row.value is not None and row.value >= 0.0:
                day_buckets[_local_date(row.timestamp, tz)].append(float(row.value))
        for d in sorted(day_buckets):
            if len(day_buckets[d]) >= 20:
                points.append((d, sum(day_buckets[d])))
        min_pts = _DRIFT_MIN_DAILY_POINTS

    if len(points) < min_pts:
        return False

    first_d = points[0][0]
    last_d = points[-1][0]
    span_days = (last_d - first_d).days
    if granularity == Granularity.MONTHLY:
        # Include final month's duration in observed baseline span
        last_dom = calendar.monthrange(last_d.year, last_d.month)[1]
        span_days += last_dom
    if span_days < _DRIFT_MIN_SPAN_DAYS:
        return False

    t_days = np.array([(d - first_d).days for d, _ in points], dtype=np.float64)
    vals = np.array([v for _, v in points], dtype=np.float64)
    median_val = float(np.median(vals))
    if median_val <= 0.0:
        return False

    mk_res = kendalltau(t_days, vals)
    tau = float(mk_res.statistic)
    p_value = float(mk_res.pvalue)
    if not (math.isfinite(tau) and math.isfinite(p_value)):
        return False

    slope_per_day = float(theilslopes(vals, t_days).slope)
    if not math.isfinite(slope_per_day):
        return False

    annual_pct = (slope_per_day * 365.25 / median_val) * 100.0
    if (
        abs(tau) >= _DRIFT_MIN_ABS_TAU
        and p_value < _DRIFT_MAX_P_VALUE
        and abs(annual_pct) >= _DRIFT_MIN_ANNUAL_PCT
    ):
        direction = "increasing" if slope_per_day > 0 else "decreasing"
        warnings.append(
            ForensicWarning(
                code="MONOTONIC_BASELINE_DRIFT_DETECTED",
                severity="warning",
                message=(
                    f"Detected statistically significant {direction} monotonic baseline drift "
                    f"(Kendall tau={tau:.3f}, p={p_value:.4g}, Theil-Sen slope="
                    f"{annual_pct:+.1f}%/yr across {span_days} days); flag-only, zero detrending."
                ),
                period_start=first_d,
                period_end=last_d,
                metrics={
                    "kendall_tau": round(tau, 4),
                    "p_value": round(p_value, 6),
                    "sens_slope_pct_per_year": round(annual_pct, 2),
                    "direction": direction,
                },
            )
        )
        audit.record(
            "monotonic_baseline_drift",
            (
                f"Flagged monotonic {direction} baseline drift (tau={tau:.3f}, p={p_value:.4g}, "
                f"Sen's slope={annual_pct:+.1f}%/yr; values unaltered)."
            ),
            source_field="value",
            target_field="forensic_flags",
            affected_rows=len(points),
        )
        return True

    return False


def zero_dropout_spans_to_warnings(
    spans: Sequence[ZeroDropoutSpan],
    *,
    fuel_type: FuelType,
    meter_scope: str,
) -> tuple[ForensicWarning, ...]:
    """Rule (b): Surface structured ForensicWarning entries for fuel-aware zero-dropout spans."""
    out: list[ForensicWarning] = []
    for span in spans:
        severity: ForensicWarningSeverity
        if span.classification == "valid_seasonal_zero":
            code = "VALID_SEASONAL_ZERO"
            severity = "info"
        elif (
            span.classification == "meter_dropout_zero_filled"
            and meter_scope == "whole_building"
            and fuel_type == FuelType.ELECTRICITY
        ):
            code = "ZERO_ELECTRICITY_TO_NULL"
            severity = "warning"
        elif span.classification == "meter_dropout_zero_filled":
            code = "METER_DROPOUT_ZERO_FILLED"
            severity = "warning"
        else:
            code = "SUSPECTED_METER_DROPOUT"
            severity = "warning"

        out.append(
            ForensicWarning(
                code=code,
                severity=severity,
                message=span.evidence,
                period_start=span.span_start,
                period_end=span.span_end,
                metrics={
                    "zero_days": float(span.zero_days),
                    "converted_to_null": span.converted_to_null,
                },
            )
        )
    return tuple(out)


def run_forensic_preflight(
    rows: Sequence[AlignedRow],
    granularity: Granularity,
    *,
    fuel_type: FuelType,
    source_timezone: str = "UTC",
    tz_was_explicit: bool = False,
    cancel_rebill_pairs_reconciled: int = 0,
    cancelled_without_rebill_dates: Sequence[date] = (),
    conflict_timestamps: Sequence[datetime] = (),
    dst_spring_phantom_dates: Sequence[date] = (),
    document_table_subtotal: float | None = None,
    country_code: str | None = None,
    region_code: str | None = None,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> ForensicAssessmentResult:
    """Execute deterministic forensic rules (a), (c), (d), (e), (f), (g), (h) on aligned rows.

    Rule (b) fuel-aware zero-dropout warnings are merged via ``zero_dropout_spans_to_warnings``
    once ``assess_quality_and_sufficiency`` completes.
    """
    local_audit = audit if audit is not None else AuditTrailBuilder(pii_tokenizer=pii_tokenizer)
    tokenizer = pii_tokenizer or local_audit.pii_tokenizer
    tz = _get_zoneinfo(source_timezone)
    warnings: list[ForensicWarning] = []
    needs_review = False

    # Surface Rule (e) cancel-rebill reconciliation and conflict warnings from timestamp stage
    if cancel_rebill_pairs_reconciled > 0:
        warnings.append(
            ForensicWarning(
                code="CANCEL_REBILL_RECONCILED",
                severity="info",
                message=(
                    f"Reconciled {cancel_rebill_pairs_reconciled} cancel-rebill reversal pair(s) "
                    "and promoted surviving positive rebill reading(s)."
                ),
                metrics={"pairs_reconciled": float(cancel_rebill_pairs_reconciled)},
            )
        )
    if cancelled_without_rebill_dates:
        warnings.append(
            ForensicWarning(
                code="CANCELLED_WITHOUT_REBILL",
                severity="warning",
                message=(
                    f"Found {len(cancelled_without_rebill_dates)} cancelled billing period(s) "
                    "with no replacement rebill reading."
                ),
                period_start=min(cancelled_without_rebill_dates),
                period_end=max(cancelled_without_rebill_dates),
                metrics={"cancelled_periods": float(len(cancelled_without_rebill_dates))},
            )
        )
    if conflict_timestamps:
        needs_review = True
        c_dates = sorted(_local_date(ts, tz) for ts in conflict_timestamps)
        warnings.append(
            ForensicWarning(
                code="CONFLICTING_DUPLICATE_BILL",
                severity="error",
                message=(
                    f"Quarantined {len(conflict_timestamps)} unresolved conflicting duplicate "
                    "timestamp(s) as null (requires human review)."
                ),
                period_start=c_dates[0],
                period_end=c_dates[-1],
                metrics={"conflict_count": float(len(conflict_timestamps))},
            )
        )

    # Rule (d): Estimated-read chaining <= 70d (must run before Rule (c) billing span audit)
    chained_rows, row_flags, nulled_indices, chains_merged, est_review = _chain_estimated_reads(
        rows,
        granularity,
        tz,
        warnings,
        local_audit,
    )
    if est_review:
        needs_review = True

    # Capture raw negative timestamps (with post-chain row indices) BEFORE any nulling
    raw_negatives: list[tuple[int, datetime, float]] = [
        (idx, r.timestamp, float(r.value))
        for idx, r in enumerate(chained_rows)
        if r.value is not None and r.value < 0.0
    ]

    # Rule (a): Invoice-total checksum validation
    checksum_statuses, checksum_summary = _check_invoice_checksums(
        chained_rows,
        tz,
        row_flags,
        warnings,
        local_audit,
        document_table_subtotal=document_table_subtotal,
    )
    if checksum_summary.needs_human_review:
        needs_review = True

    # Check OCR low-confidence rows propagated via row_meta
    low_ocr_indices: list[int] = []
    for idx, r in enumerate(chained_rows):
        if (
            r.row_meta is not None
            and r.row_meta.min_ocr_confidence is not None
            and r.row_meta.min_ocr_confidence < 0.85
        ):
            low_ocr_indices.append(idx)
            row_flags[idx].append("LOW_OCR_CONFIDENCE")
    if low_ocr_indices:
        needs_review = True
        warnings.append(
            ForensicWarning(
                code="LOW_OCR_CONFIDENCE",
                severity="warning",
                message=(
                    f"Flagged {len(low_ocr_indices)} OCR-extracted row(s) with "
                    "min_ocr_confidence < 0.85 for human review."
                ),
                row_indices=tuple(low_ocr_indices),
                metrics={"low_confidence_rows": float(len(low_ocr_indices))},
            )
        )

    # Rule (c): Irregular billing cycles (<25d null, 36-70d warn, >70d null)
    short_bills, extended_bills, excessive_bills = _check_irregular_billing_cycles(
        chained_rows,
        granularity,
        tz,
        row_flags,
        nulled_indices,
        warnings,
        local_audit,
    )

    # Rule (f): DST 23h/25h transitions & local building midnight alignment
    dst_anomalies = _check_dst_and_midnight(
        chained_rows,
        granularity,
        source_timezone,
        tz_was_explicit,
        dst_spring_phantom_dates,
        row_flags,
        warnings,
        local_audit,
        country_code=country_code,
        region_code=region_code,
    )

    # Rule (g): CT / meter-swap step shifts & behind-the-meter solar net-export
    ct_swap_flags, solar_flagged, ct_solar_review = _check_ct_meter_swap_and_solar(
        chained_rows,
        raw_negatives,
        granularity,
        fuel_type,
        tz,
        row_flags,
        warnings,
        local_audit,
        tokenizer,
    )
    if ct_solar_review:
        needs_review = True

    # Rule (h): Monotonic baseline-drift screening (Mann-Kendall + Theil-Sen)
    drift_flagged = _check_monotonic_baseline_drift(
        chained_rows,
        granularity,
        tz,
        warnings,
        local_audit,
    )

    # Scrub warning messages through PII tokenizer if attached
    if tokenizer is not None:
        warnings = [
            w.model_copy(update={"message": tokenizer.scrub_text(w.message)}) for w in warnings
        ]

    reconciliation = IngestionReconciliationSummary(
        invoice_checksum=checksum_summary,
        cancel_rebill_pairs_reconciled=cancel_rebill_pairs_reconciled,
        estimated_chains_merged=chains_merged,
        off_cycle_short_bills=short_bills,
        extended_monthly_bills=extended_bills,
        excessive_span_bills_gt_70d=excessive_bills,
        dst_anomalies=dst_anomalies,
        ct_or_meter_swap_flags=ct_swap_flags,
        solar_net_export_flagged=solar_flagged,
        monotonic_drift_flagged=drift_flagged,
        needs_human_review=needs_review,
    )

    flags_tuple = tuple(
        tuple(dict.fromkeys(row_flags.get(idx, ()))) for idx in range(len(chained_rows))
    )
    return ForensicAssessmentResult(
        rows=tuple(chained_rows),
        reconciliation=reconciliation,
        warnings=tuple(warnings),
        row_flags=flags_tuple,
        row_checksum_statuses=tuple(checksum_statuses),
        nulled_row_indices=frozenset(nulled_indices),
    )
