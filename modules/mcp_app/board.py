"""Fail-closed ReviewBoardPayload builder & deterministic <100 KB SEP-1865 view sanitizer.

Enforces strictly ``< 98,000`` UTF-8 bytes (well under ``102,400`` B / 100 KiB and
Claude Desktop's ``~150,000``-character tool-result threshold) without performing any
statistical regression or M&V math:
- Strips ``normalized_series`` from embedded ``MeterProfile`` objects in view payloads.
- Pre-aggregates hourly / multi-year time series into calendar daily (<= 366 pts),
  weekly (<= 105 pts), or biweekly buckets with exact energy sum and temperature mean
  conservation.
- Bins ``energy_vs_temp_points`` to <= 60 temperature bins (<= 30 pre + <= 30 post).
- Deduplicates ``series`` vs ``calendar_aligned_series`` in ``ReviewBoardPayload``.
- Preserves all scalar KPIs verbatim from ``modules/mv_engine/``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Final

from contracts.base import EnergyUnit, FuelType, Granularity, LocaleCode
from contracts.mcp_app import (
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    BillTableRow,
    BillTableRowStatus,
    ExportArtifactStatus,
    PreAuditFlag,
    ReviewBoardAggregationLevel,
    ReviewBoardMode,
    ReviewBoardPayload,
    TimeSeriesPlotPoint,
)
from contracts.meter import MeterProfile, ZeroDropoutClassification
from contracts.mv import NreDetectionResult
from contracts.reporting import (
    AuditComparisonPayload,
    CalendarAlignedPoint,
    EnergyTempPoint,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
)
from modules.mcp_app.csp import MAX_INITIAL_PAYLOAD_BYTES

MAX_INITIAL_ROWS: Final[int] = 100
MAX_DAILY_POINTS: Final[int] = 366
MAX_WEEKLY_POINTS: Final[int] = 105
MAX_TEMP_BINS_PER_PERIOD: Final[int] = 30
HARD_SEP1865_LIMIT_BYTES: Final[int] = 102_400

_AGGREGATION_ORDER: Final[tuple[ReviewBoardAggregationLevel, ...]] = (
    "raw",
    "daily",
    "weekly",
    "biweekly",
)


def _rank_level(level: ReviewBoardAggregationLevel) -> int:
    return _AGGREGATION_ORDER.index(level)


def _max_level(
    a: ReviewBoardAggregationLevel, b: ReviewBoardAggregationLevel
) -> ReviewBoardAggregationLevel:
    return a if _rank_level(a) >= _rank_level(b) else b


def _default_exports(*, site_id: str, audit_ready: bool) -> tuple[ExportArtifactStatus, ...]:
    safe_site = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in site_id)
    return (
        ExportArtifactStatus(
            id="executive-pdf",
            label="Executive Report (PDF)",
            label_fr="Rapport exécutif (PDF)",
            path=f"exports/{safe_site}_executive_report.pdf",
            format="PDF",
            ready=audit_ready,
        ),
        ExportArtifactStatus(
            id="retscreen-handoff",
            label="RETScreen Handoff (XLSX)",
            label_fr="Transfert RETScreen (XLSX)",
            path=f"exports/{safe_site}_retscreen_handoff.xlsx",
            format="XLSX",
            ready=audit_ready,
        ),
        ExportArtifactStatus(
            id="audit-bundle-zip",
            label="SHA-256 Audit Evidence Bundle (ZIP)",
            label_fr="Dossier de preuves SHA-256 (ZIP)",
            path=f"exports/{safe_site}_audit_bundle.zip",
            format="ZIP",
            ready=audit_ready,
        ),
    )


def strip_meter_profile_for_view(profile: MeterProfile) -> MeterProfile:
    """Return a copy of ``MeterProfile`` with ``normalized_series`` stripped for view size."""
    if profile.normalized_series is None:
        return profile
    return profile.model_copy(update={"normalized_series": None})


def _parse_bucket_date(raw_key: str, *, anchor: date | None = None) -> date | None:
    text = raw_key.strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    if anchor is not None and len(text) == 5 and text[2] == "-":
        try:
            month = int(text[:2])
            day = int(text[3:5])
            return date(anchor.year, month, day)
        except ValueError:
            return None
    return None


def _bucket_date_for_level(
    dt: date,
    level: ReviewBoardAggregationLevel,
    origin: date,
) -> date:
    if level == "daily":
        return dt
    if level == "weekly":
        return dt - timedelta(days=dt.weekday())
    if level == "biweekly":
        delta_days = (dt - origin).days
        return origin + timedelta(days=(delta_days // 14) * 14)
    return dt


def _sum_optional(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(sum(present), 6)


def _mean_optional(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 4)


def _pick_zero_class(
    classes: Sequence[ZeroDropoutClassification | None],
) -> ZeroDropoutClassification | None:
    for candidate in (
        "meter_dropout_zero_filled",
        "suspected_meter_dropout",
        "valid_seasonal_zero",
    ):
        if candidate in classes:
            return candidate
    return None


def _choose_level_for_count(
    point_count: int,
    *,
    is_hourly: bool,
    distinct_days: int,
) -> ReviewBoardAggregationLevel:
    if point_count <= MAX_DAILY_POINTS and not is_hourly:
        return "raw"
    if distinct_days <= MAX_DAILY_POINTS:
        return "daily"
    if (distinct_days // 7) + 2 <= MAX_WEEKLY_POINTS:
        return "weekly"
    return "biweekly"


def aggregate_time_series_points(
    points: Sequence[TimeSeriesPlotPoint],
    target_level: ReviewBoardAggregationLevel,
) -> tuple[TimeSeriesPlotPoint, ...]:
    """Deterministically aggregate ``TimeSeriesPlotPoint`` preserving exact sums and means."""
    if not points or target_level == "raw":
        return tuple(points)

    parsed_dates: list[date | None] = [_parse_bucket_date(pt.date) for pt in points]
    if all(dt is not None for dt in parsed_dates):
        concrete_dates = [dt for dt in parsed_dates if dt is not None]
        origin = min(concrete_dates)
        buckets: dict[date, list[TimeSeriesPlotPoint]] = defaultdict(list)
        for pt, dt in zip(points, concrete_dates, strict=True):
            b_date = _bucket_date_for_level(dt, target_level, origin)
            buckets[b_date].append(pt)
        result: list[TimeSeriesPlotPoint] = []
        for b_date in sorted(buckets):
            group = buckets[b_date]
            label = b_date.isoformat()
            result.append(
                TimeSeriesPlotPoint(
                    date=label,
                    label=label,
                    actual_kwh=_sum_optional([p.actual_kwh for p in group]),
                    counterfactual_kwh=_sum_optional([p.counterfactual_kwh for p in group]),
                    temperature_c=_mean_optional([p.temperature_c for p in group]),
                    is_gap=any(p.is_gap for p in group),
                    zero_classification=_pick_zero_class([p.zero_classification for p in group]),
                )
            )
        return tuple(result)

    # Non-ISO keys (e.g. MM-DD or ELAPSED-NNN): deterministic contiguous chunking.
    if target_level == "daily":
        target_buckets = min(len(points), MAX_DAILY_POINTS)
    elif target_level == "weekly":
        target_buckets = min(len(points), MAX_WEEKLY_POINTS)
    else:
        target_buckets = min(len(points), 53)
    if target_buckets <= 0 or len(points) <= target_buckets:
        return tuple(points)
    chunk_size = (len(points) + target_buckets - 1) // target_buckets
    chunked: list[TimeSeriesPlotPoint] = []
    for start in range(0, len(points), chunk_size):
        pt_group = points[start : start + chunk_size]
        first = pt_group[0]
        last = pt_group[-1]
        label = first.date if len(pt_group) == 1 else f"{first.date}..{last.date}"
        chunked.append(
            TimeSeriesPlotPoint(
                date=first.date,
                label=label,
                actual_kwh=_sum_optional([p.actual_kwh for p in pt_group]),
                counterfactual_kwh=_sum_optional([p.counterfactual_kwh for p in pt_group]),
                temperature_c=_mean_optional([p.temperature_c for p in pt_group]),
                is_gap=any(p.is_gap for p in pt_group),
                zero_classification=_pick_zero_class([p.zero_classification for p in pt_group]),
            )
        )
    return tuple(chunked)


def _aggregate_exploratory_points(
    points: Sequence[ExploratoryDataPoint],
    target_level: ReviewBoardAggregationLevel,
) -> tuple[tuple[ExploratoryDataPoint, ...], ReviewBoardAggregationLevel]:
    if not points:
        return (), "raw"
    origin = min(pt.timestamp.astimezone(UTC).date() for pt in points)
    last_day = max(pt.timestamp.astimezone(UTC).date() for pt in points)
    span_days = (last_day - origin).days + 1
    is_hourly = len(points) > span_days + 2
    effective_level = (
        target_level
        if target_level != "raw"
        else _choose_level_for_count(len(points), is_hourly=is_hourly, distinct_days=span_days)
    )
    if effective_level == "raw":
        return tuple(points), "raw"

    buckets: dict[date, list[ExploratoryDataPoint]] = defaultdict(list)
    for pt in points:
        dt = pt.timestamp.astimezone(UTC).date()
        b_date = _bucket_date_for_level(dt, effective_level, origin)
        buckets[b_date].append(pt)

    out: list[ExploratoryDataPoint] = []
    for b_date in sorted(buckets):
        group = buckets[b_date]
        out.append(
            ExploratoryDataPoint(
                timestamp=datetime(b_date.year, b_date.month, b_date.day, tzinfo=UTC),
                observed_value=_sum_optional([p.observed_value for p in group]),
                temperature_c=_mean_optional([p.temperature_c for p in group]),
                zero_classification=_pick_zero_class([p.zero_classification for p in group]),
            )
        )
    return tuple(out), effective_level


def _aggregate_calendar_aligned(
    points: Sequence[CalendarAlignedPoint],
    target_level: ReviewBoardAggregationLevel,
) -> tuple[tuple[CalendarAlignedPoint, ...], ReviewBoardAggregationLevel]:
    if not points:
        return (), "raw"
    parsed_dates = [_parse_bucket_date(pt.alignment_key) for pt in points]
    unique_keys = len({pt.alignment_key for pt in points})
    if all(dt is not None for dt in parsed_dates):
        concrete = [dt for dt in parsed_dates if dt is not None]
        origin = min(concrete)
        last_day = max(concrete)
        span_days = (last_day - origin).days + 1
        is_hourly = len(points) > span_days + 2 or len(points) > unique_keys + 2
        effective_level = (
            target_level
            if target_level != "raw"
            else _choose_level_for_count(len(points), is_hourly=is_hourly, distinct_days=span_days)
        )
        if effective_level == "raw":
            return tuple(points), "raw"
        buckets: dict[date, list[CalendarAlignedPoint]] = defaultdict(list)
        for pt, dt in zip(points, concrete, strict=True):
            b_date = _bucket_date_for_level(dt, effective_level, origin)
            buckets[b_date].append(pt)
        aggregated: list[CalendarAlignedPoint] = []
        for b_date in sorted(buckets):
            group = buckets[b_date]
            aggregated.append(
                CalendarAlignedPoint(
                    alignment_key=b_date.isoformat(),
                    pre_observed_value=_sum_optional([p.pre_observed_value for p in group]),
                    post_observed_value=_sum_optional([p.post_observed_value for p in group]),
                    post_counterfactual_value=_sum_optional(
                        [p.post_counterfactual_value for p in group]
                    ),
                    pre_temperature_c=_mean_optional([p.pre_temperature_c for p in group]),
                    post_temperature_c=_mean_optional([p.post_temperature_c for p in group]),
                )
            )
        return tuple(aggregated), effective_level

    effective_level = (
        target_level
        if target_level != "raw"
        else ("daily" if len(points) > MAX_DAILY_POINTS else "raw")
    )
    if effective_level == "raw":
        return tuple(points), "raw"
    target_buckets = (
        MAX_DAILY_POINTS
        if effective_level == "daily"
        else (MAX_WEEKLY_POINTS if effective_level == "weekly" else 53)
    )
    if len(points) <= target_buckets:
        return tuple(points), effective_level
    chunk_size = (len(points) + target_buckets - 1) // target_buckets
    chunked: list[CalendarAlignedPoint] = []
    for start in range(0, len(points), chunk_size):
        cal_group = points[start : start + chunk_size]
        chunked.append(
            CalendarAlignedPoint(
                alignment_key=cal_group[0].alignment_key,
                pre_observed_value=_sum_optional([p.pre_observed_value for p in cal_group]),
                post_observed_value=_sum_optional([p.post_observed_value for p in cal_group]),
                post_counterfactual_value=_sum_optional(
                    [p.post_counterfactual_value for p in cal_group]
                ),
                pre_temperature_c=_mean_optional([p.pre_temperature_c for p in cal_group]),
                post_temperature_c=_mean_optional([p.post_temperature_c for p in cal_group]),
            )
        )
    return tuple(chunked), effective_level


def _bin_single_period_temp_points(
    points: Sequence[EnergyTempPoint],
    *,
    period: str,
    max_bins: int = MAX_TEMP_BINS_PER_PERIOD,
) -> list[EnergyTempPoint]:
    if not points:
        return []
    if len(points) <= max_bins:
        return list(points)

    with_temp = [p for p in points if p.temperature_c is not None]
    if not with_temp:
        return list(points[:max_bins])

    min_t = min(p.temperature_c for p in with_temp if p.temperature_c is not None)
    max_t = max(p.temperature_c for p in with_temp if p.temperature_c is not None)
    span_t = max_t - min_t
    if span_t <= 1e-9:
        bin_map: dict[int, list[EnergyTempPoint]] = {0: with_temp}
    else:
        width = span_t / max_bins
        bin_map = defaultdict(list)
        for p in with_temp:
            assert p.temperature_c is not None
            idx = min(max_bins - 1, int((p.temperature_c - min_t) / width))
            bin_map[idx].append(p)

    binned: list[EnergyTempPoint] = []
    for idx in sorted(bin_map):
        group = bin_map[idx]
        rep_ts = min(p.timestamp for p in group)
        avg_temp = _mean_optional([p.temperature_c for p in group])
        obs_vals = [p.observed_value for p in group if p.observed_value is not None]
        avg_obs = round(sum(obs_vals) / len(obs_vals), 4) if obs_vals else None
        cf_val: float | None = None
        if period == "post":
            cf_val = _mean_optional([p.counterfactual_value for p in group])
        binned.append(
            EnergyTempPoint(
                period="pre" if period == "pre" else "post",
                timestamp=rep_ts,
                observed_value=avg_obs,
                temperature_c=avg_temp,
                counterfactual_value=cf_val,
            )
        )
    return binned


def bin_energy_vs_temp_points(
    points: Sequence[EnergyTempPoint],
    *,
    max_bins_per_period: int = MAX_TEMP_BINS_PER_PERIOD,
) -> tuple[EnergyTempPoint, ...]:
    """Deterministically bin ``EnergyTempPoint`` into ``<= 2 * max_bins_per_period`` bins."""
    if len(points) <= max_bins_per_period * 2:
        return tuple(points)
    pre_pts = [p for p in points if p.period == "pre"]
    post_pts = [p for p in points if p.period == "post"]
    pre_bins = _bin_single_period_temp_points(pre_pts, period="pre", max_bins=max_bins_per_period)
    post_bins = _bin_single_period_temp_points(
        post_pts, period="post", max_bins=max_bins_per_period
    )
    return tuple(pre_bins + post_bins)


def sanitize_exploratory_trend_for_view(
    exploratory: ExploratoryTrendPayload,
    *,
    max_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
    force_level: ReviewBoardAggregationLevel | None = None,
) -> tuple[ExploratoryTrendPayload, ReviewBoardAggregationLevel]:
    """Strip ``normalized_series`` and aggregate ``ExploratoryTrendPayload`` under budget."""
    stripped_pre = strip_meter_profile_for_view(exploratory.meter_profile)
    stripped_post = (
        strip_meter_profile_for_view(exploratory.post_meter_profile)
        if exploratory.post_meter_profile is not None
        else None
    )

    candidate_levels: list[ReviewBoardAggregationLevel]
    if force_level is not None:
        idx = _rank_level(force_level)
        candidate_levels = list(_AGGREGATION_ORDER[idx:])
    else:
        pre_days = (exploratory.meter_profile.date_end - exploratory.meter_profile.date_start).days
        is_hourly = exploratory.meter_profile.granularity == Granularity.HOURLY
        has_post = bool(exploratory.post_raw_points)
        if has_post and (is_hourly or len(exploratory.raw_points) > 120):
            start_level: ReviewBoardAggregationLevel = "weekly"
        else:
            start_level = _choose_level_for_count(
                len(exploratory.raw_points), is_hourly=is_hourly, distinct_days=max(pre_days, 1)
            )
        candidate_levels = list(_AGGREGATION_ORDER[_rank_level(start_level) :])

    last_candidate: ExploratoryTrendPayload | None = None
    last_level: ReviewBoardAggregationLevel = candidate_levels[0]
    for level in candidate_levels:
        agg_raw, eff_level = _aggregate_exploratory_points(exploratory.raw_points, level)
        agg_post: tuple[ExploratoryDataPoint, ...] = ()
        if exploratory.post_raw_points:
            agg_post, post_level = _aggregate_exploratory_points(
                exploratory.post_raw_points, eff_level
            )
            eff_level = _max_level(eff_level, post_level)
        candidate = exploratory.model_copy(
            update={
                "meter_profile": stripped_pre,
                "post_meter_profile": stripped_post,
                "raw_points": agg_raw,
                "post_raw_points": agg_post,
            }
        )
        size = len(candidate.model_dump_json().encode("utf-8"))
        last_candidate = candidate
        last_level = eff_level
        if size < max_bytes:
            return candidate, eff_level

    assert last_candidate is not None
    # Final fallback: drop secondary post_raw_points if still slightly over budget.
    if last_candidate.post_raw_points:
        trimmed = last_candidate.model_copy(update={"post_raw_points": ()})
        if len(trimmed.model_dump_json().encode("utf-8")) < max_bytes:
            return trimmed, last_level
    return last_candidate, last_level


def sanitize_audit_comparison_for_view(
    comparison: AuditComparisonPayload,
    *,
    max_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
    force_level: ReviewBoardAggregationLevel | None = None,
    clear_calendar_series: bool = False,
) -> tuple[AuditComparisonPayload, ReviewBoardAggregationLevel]:
    """Strip ``normalized_series``, bin scatter, and aggregate ``AuditComparisonPayload``."""
    stripped_pre = strip_meter_profile_for_view(comparison.baseline_profile)
    stripped_post = strip_meter_profile_for_view(comparison.reporting_profile)
    binned_evt = bin_energy_vs_temp_points(
        comparison.energy_vs_temp_points, max_bins_per_period=MAX_TEMP_BINS_PER_PERIOD
    )

    if clear_calendar_series:
        candidate = comparison.model_copy(
            update={
                "baseline_profile": stripped_pre,
                "reporting_profile": stripped_post,
                "energy_vs_temp_points": binned_evt,
                "calendar_aligned_series": (),
            }
        )
        return candidate, "raw"

    is_hourly = (
        comparison.baseline_profile.granularity == Granularity.HOURLY
        or comparison.reporting_profile.granularity == Granularity.HOURLY
    )
    if force_level is not None:
        candidate_levels = list(_AGGREGATION_ORDER[_rank_level(force_level) :])
    else:
        start_level: ReviewBoardAggregationLevel = (
            "daily"
            if (is_hourly or len(comparison.calendar_aligned_series) > MAX_DAILY_POINTS)
            else "raw"
        )
        candidate_levels = list(_AGGREGATION_ORDER[_rank_level(start_level) :])

    last_candidate: AuditComparisonPayload | None = None
    last_level: ReviewBoardAggregationLevel = candidate_levels[0]
    for level in candidate_levels:
        agg_cal, eff_level = _aggregate_calendar_aligned(comparison.calendar_aligned_series, level)
        candidate = comparison.model_copy(
            update={
                "baseline_profile": stripped_pre,
                "reporting_profile": stripped_post,
                "energy_vs_temp_points": binned_evt,
                "calendar_aligned_series": agg_cal,
            }
        )
        size = len(candidate.model_dump_json().encode("utf-8"))
        last_candidate = candidate
        last_level = eff_level
        if size < max_bytes:
            return candidate, eff_level

    assert last_candidate is not None
    # Deduplicate calendar_aligned_series as final safeguard (scalar KPIs stay verbatim).
    deduped = last_candidate.model_copy(update={"calendar_aligned_series": ()})
    return deduped, last_level


def _series_from_exploratory(
    exploratory_trend: ExploratoryTrendPayload,
) -> tuple[TimeSeriesPlotPoint, ...]:
    return tuple(
        TimeSeriesPlotPoint(
            date=pt.timestamp.date().isoformat(),
            label=pt.timestamp.date().isoformat(),
            actual_kwh=pt.observed_value,
            counterfactual_kwh=None,
            temperature_c=pt.temperature_c,
            is_gap=pt.observed_value is None,
            zero_classification=pt.zero_classification,
        )
        for pt in exploratory_trend.raw_points
    )


def _rows_from_exploratory(
    exploratory_trend: ExploratoryTrendPayload,
) -> tuple[BillTableRow, ...]:
    fuel = (
        exploratory_trend.meter_profile.normalized_series.fuel_type
        if exploratory_trend.meter_profile.normalized_series is not None
        else FuelType.ELECTRICITY
    )
    unit = exploratory_trend.meter_profile.detected_unit
    rows: list[BillTableRow] = []
    for idx, pt in enumerate(exploratory_trend.raw_points):
        day_str = pt.timestamp.date().isoformat()
        status: BillTableRowStatus
        note = ""
        if pt.zero_classification in ("meter_dropout_zero_filled", "suspected_meter_dropout"):
            status = "dropout"
            note = pt.zero_classification
        elif pt.observed_value is None:
            status = "missing"
            note = "missing_interval"
        elif pt.zero_classification == "valid_seasonal_zero":
            status = "ok"
            note = "valid_seasonal_zero"
        else:
            status = "ok"
        rows.append(
            BillTableRow(
                row_id=f"exp-{idx}",
                period_start=day_str,
                period_end=day_str,
                fuel_type=fuel,
                consumption_value=pt.observed_value,
                unit=unit,
                avg_temperature_c=pt.temperature_c,
                status=status,
                source_note=note,
            )
        )
    return tuple(rows)


def _series_from_audit_ready(
    *,
    executive_report: ExecutiveReportPayload | None,
    audit_comparison: AuditComparisonPayload | None,
) -> tuple[TimeSeriesPlotPoint, ...]:
    if audit_comparison is not None and audit_comparison.calendar_aligned_series:
        return tuple(
            TimeSeriesPlotPoint(
                date=pt.alignment_key,
                label=pt.alignment_key,
                actual_kwh=pt.post_observed_value,
                counterfactual_kwh=pt.post_counterfactual_value,
                temperature_c=pt.post_temperature_c,
                is_gap=pt.post_observed_value is None,
            )
            for pt in audit_comparison.calendar_aligned_series
        )

    savings = (
        audit_comparison.savings
        if audit_comparison is not None
        else (executive_report.savings if executive_report is not None else None)
    )
    if savings is None:
        return ()

    return tuple(
        TimeSeriesPlotPoint(
            date=row.period_start.isoformat(),
            label=f"{row.period_start.isoformat()}..{row.period_end.isoformat()}",
            actual_kwh=row.actual_kwh,
            counterfactual_kwh=row.counterfactual_kwh,
            temperature_c=row.avg_temperature_c,
            is_gap=False,
        )
        for row in savings.monthly_comparison
    )


def _rows_from_audit_ready(
    *,
    executive_report: ExecutiveReportPayload | None,
    audit_comparison: AuditComparisonPayload | None,
) -> tuple[BillTableRow, ...]:
    savings = (
        audit_comparison.savings
        if audit_comparison is not None
        else (executive_report.savings if executive_report is not None else None)
    )
    profile = (
        audit_comparison.reporting_profile
        if audit_comparison is not None
        else (executive_report.meter_profile if executive_report is not None else None)
    )
    if savings is None:
        return ()

    fuel = (
        profile.normalized_series.fuel_type
        if profile is not None and profile.normalized_series is not None
        else FuelType.ELECTRICITY
    )
    unit: EnergyUnit = savings.unit
    return tuple(
        BillTableRow(
            row_id=f"rep-{idx}",
            period_start=row.period_start.isoformat(),
            period_end=row.period_end.isoformat(),
            fuel_type=fuel,
            consumption_value=row.actual_kwh,
            unit=unit,
            avg_temperature_c=row.avg_temperature_c,
            status="ok",
            source_note=f"cf={row.counterfactual_kwh:.2f};avoided={row.avoided_kwh:.2f}",
        )
        for idx, row in enumerate(savings.monthly_comparison)
    )


def _payload_byte_size(payload: ReviewBoardPayload) -> int:
    return len(payload.model_dump_json().encode("utf-8"))


def build_review_board_payload(
    *,
    site_id: str | None = None,
    locale: LocaleCode = "en",
    executive_report: ExecutiveReportPayload | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
    exploratory_trend: ExploratoryTrendPayload | None = None,
    nre_result: NreDetectionResult | None = None,
    series: Sequence[TimeSeriesPlotPoint] | None = None,
    initial_rows: Sequence[BillTableRow] | None = None,
    total_row_count: int | None = None,
    exports: Sequence[ExportArtifactStatus] | None = None,
    flags: Sequence[PreAuditFlag] = (),
    max_initial_rows: int = MAX_INITIAL_ROWS,
    max_payload_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
) -> ReviewBoardPayload:
    """Build a strictly validated, fail-closed ReviewBoardPayload under ``max_payload_bytes``.

    - Deterministically strips ``normalized_series`` from embedded ``MeterProfile``s.
    - Deduplicates ``series`` vs ``calendar_aligned_series`` and pre-aggregates hourly /
      multi-year series to daily/weekly/biweekly buckets with exact sum/mean conservation.
    - Bins ``energy_vs_temp_points`` to <= 60 temperature bins (<= 30 pre + <= 30 post).
    - Sets ``aggregation_level`` and ``full_resolution_available=True`` whenever aggregated.
    - Caps ``initial_rows`` to ``min(max_initial_rows, 100)`` and shrinks if needed.
    - Raises ``ValueError`` if inputs violate fail-closed XOR rules or exceed budget even at
      0 rows and maximum aggregation.
    """
    if max_initial_rows < 0:
        raise ValueError("max_initial_rows must be non-negative.")
    if max_payload_bytes <= 0:
        raise ValueError("max_payload_bytes must be positive.")

    has_exploratory = exploratory_trend is not None
    has_audit_ready = executive_report is not None or audit_comparison is not None
    if has_exploratory and has_audit_ready:
        raise ValueError(
            "Cannot mix exploratory_trend with executive_report or audit_comparison."
        )
    if not has_exploratory and not has_audit_ready:
        raise ValueError(
            "Provide either exploratory_trend or at least one of "
            "executive_report / audit_comparison."
        )

    mode: ReviewBoardMode
    audit_ready: bool
    warning_banner: str | None
    export_certified_allowed: bool
    agg_level: ReviewBoardAggregationLevel = "raw"
    full_res_available = False

    clean_exec: ExecutiveReportPayload | None = None
    clean_cmp: AuditComparisonPayload | None = None
    clean_exp: ExploratoryTrendPayload | None = None

    if exploratory_trend is not None:
        mode = "exploratory"
        audit_ready = False
        warning_banner = NOT_AUDIT_READY_BANNER
        export_certified_allowed = False
        resolved_site_id = site_id or exploratory_trend.site_id

        raw_derived_rows = (
            tuple(initial_rows)
            if initial_rows is not None
            else _rows_from_exploratory(exploratory_trend)
        )
        raw_series = (
            tuple(series) if series is not None else _series_from_exploratory(exploratory_trend)
        )
        raw_is_hourly = exploratory_trend.meter_profile.granularity == Granularity.HOURLY
        if raw_is_hourly or len(raw_series) > MAX_DAILY_POINTS:
            span_days = max(
                1,
                (
                    exploratory_trend.meter_profile.date_end
                    - exploratory_trend.meter_profile.date_start
                ).days,
            )
            agg_level = _choose_level_for_count(
                len(raw_series), is_hourly=raw_is_hourly, distinct_days=span_days
            )
            full_res_available = agg_level != "raw"

        clean_exp, exp_level = sanitize_exploratory_trend_for_view(
            exploratory_trend,
            max_bytes=max(1, max_payload_bytes // 2),
            force_level=agg_level if agg_level != "raw" else None,
        )
        if exp_level != "raw":
            agg_level = _max_level(agg_level, exp_level)
            full_res_available = True

        resolved_series = (
            aggregate_time_series_points(raw_series, agg_level)
            if agg_level != "raw"
            else raw_series
        )
        derived_rows = raw_derived_rows
        resolved_nre = nre_result
    else:
        mode = "audit_ready"
        audit_ready = True
        warning_banner = None
        export_certified_allowed = True
        resolved_site_id = (
            site_id
            or (audit_comparison.site_id if audit_comparison is not None else None)
            or (executive_report.site_id if executive_report is not None else None)
            or "unknown-site"
        )
        raw_series = (
            tuple(series)
            if series is not None
            else _series_from_audit_ready(
                executive_report=executive_report,
                audit_comparison=audit_comparison,
            )
        )
        derived_rows = (
            tuple(initial_rows)
            if initial_rows is not None
            else _rows_from_audit_ready(
                executive_report=executive_report,
                audit_comparison=audit_comparison,
            )
        )
        is_hourly = False
        if audit_comparison is not None:
            is_hourly = (
                audit_comparison.baseline_profile.granularity == Granularity.HOURLY
                or audit_comparison.reporting_profile.granularity == Granularity.HOURLY
            )
        elif executive_report is not None:
            is_hourly = executive_report.meter_profile.granularity == Granularity.HOURLY

        if is_hourly or len(raw_series) > MAX_DAILY_POINTS:
            if audit_comparison is not None:
                span_days = max(1, audit_comparison.reporting_span_days)
            elif executive_report is not None:
                span_days = max(
                    1,
                    (
                        executive_report.meter_profile.date_end
                        - executive_report.meter_profile.date_start
                    ).days,
                )
            else:
                span_days = MAX_DAILY_POINTS
            agg_level = _choose_level_for_count(
                len(raw_series), is_hourly=is_hourly, distinct_days=span_days
            )
            full_res_available = agg_level != "raw"

        resolved_series = (
            aggregate_time_series_points(raw_series, agg_level)
            if agg_level != "raw"
            else raw_series
        )

        if executive_report is not None:
            clean_exec = executive_report.model_copy(
                update={
                    "meter_profile": strip_meter_profile_for_view(executive_report.meter_profile)
                }
            )
        if audit_comparison is not None:
            # Deduplicate: `series` carries the chart points so clear `calendar_aligned_series`.
            clean_cmp, _ = sanitize_audit_comparison_for_view(
                audit_comparison,
                max_bytes=max_payload_bytes,
                clear_calendar_series=True,
            )
            if len(audit_comparison.calendar_aligned_series) > len(resolved_series):
                full_res_available = True
        resolved_nre = (
            nre_result
            if nre_result is not None
            else (audit_comparison.nre_result if audit_comparison is not None else None)
        )

    resolved_exports = (
        tuple(exports)
        if exports is not None
        else _default_exports(site_id=resolved_site_id, audit_ready=audit_ready)
    )
    resolved_total = (
        max(total_row_count, len(derived_rows))
        if total_row_count is not None
        else len(derived_rows)
    )
    row_cap = min(max_initial_rows, MAX_INITIAL_ROWS, len(derived_rows))

    # Build progressively more compact payloads until strictly under max_payload_bytes.
    level_idx = _rank_level(agg_level)
    current_series = resolved_series
    current_exp = clean_exp
    current_level: ReviewBoardAggregationLevel = agg_level
    current_full_res = full_res_available

    while True:
        payload = ReviewBoardPayload(
            mode=mode,
            site_id=resolved_site_id,
            locale=locale,
            audit_ready=audit_ready,
            warning_banner=warning_banner,
            export_certified_report_allowed=export_certified_allowed,
            executive_report=clean_exec,
            exploratory_trend=current_exp,
            audit_comparison=clean_cmp,
            nre_result=resolved_nre,
            series=current_series,
            total_row_count=resolved_total,
            initial_rows=derived_rows[:row_cap],
            exports=resolved_exports,
            flags=tuple(flags),
            resource_uri=MCP_APP_RESOURCE_URI,
            aggregation_level=current_level,
            full_resolution_available=current_full_res,
        )
        byte_size = _payload_byte_size(payload)
        if byte_size < max_payload_bytes:
            return payload

        if row_cap > 0:
            row_cap = row_cap // 2
            continue

        if level_idx + 1 < len(_AGGREGATION_ORDER):
            level_idx += 1
            next_level = _AGGREGATION_ORDER[level_idx]
            current_level = next_level
            current_full_res = True
            current_series = aggregate_time_series_points(raw_series, next_level)
            if exploratory_trend is not None:
                agg_raw, _ = _aggregate_exploratory_points(
                    exploratory_trend.raw_points, next_level
                )
                agg_post: tuple[ExploratoryDataPoint, ...] = ()
                if exploratory_trend.post_raw_points and next_level != "biweekly":
                    agg_post, _ = _aggregate_exploratory_points(
                        exploratory_trend.post_raw_points, next_level
                    )
                assert current_exp is not None
                current_exp = current_exp.model_copy(
                    update={"raw_points": agg_raw, "post_raw_points": agg_post}
                )
            continue

        raise ValueError(
            f"ReviewBoardPayload serialized size ({byte_size} bytes) exceeds budget "
            f"({max_payload_bytes} bytes) even with 0 initial_rows and '{current_level}' "
            "aggregation."
        )


__all__ = [
    "HARD_SEP1865_LIMIT_BYTES",
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MAX_INITIAL_ROWS",
    "MAX_TEMP_BINS_PER_PERIOD",
    "aggregate_time_series_points",
    "bin_energy_vs_temp_points",
    "build_review_board_payload",
    "sanitize_audit_comparison_for_view",
    "sanitize_exploratory_trend_for_view",
    "strip_meter_profile_for_view",
]
