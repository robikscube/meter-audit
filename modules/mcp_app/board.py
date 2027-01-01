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
    TempCounterfactualCurvePoint,
    TempScatterPoint,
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
MAX_SCATTER_POINTS: Final[int] = 60
MAX_CF_CURVE_POINTS: Final[int] = 24
MAX_VIEW_MARKDOWN_CHARS: Final[int] = 1_500
OMITTED_VIEW_HTML_PLACEHOLDER: Final[str] = "<!-- omitted in view -->"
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
    updates: dict[str, object] = {}
    if profile.normalized_series is not None:
        updates["normalized_series"] = None
    if profile.pii_redaction is not None and profile.pii_redaction.token_map_rel_path is not None:
        updates["pii_redaction"] = profile.pii_redaction.model_copy(
            update={"token_map_rel_path": None}
        )
    if not updates:
        return profile
    return profile.model_copy(update=updates)


def _truncate_markdown_for_view(
    markdown: str, *, max_chars: int = MAX_VIEW_MARKDOWN_CHARS
) -> str:
    if len(markdown) <= max_chars:
        return markdown
    prefix = markdown[: max(0, max_chars - 3)].rstrip()
    return f"{prefix}..." if prefix else "..."


def sanitize_executive_report_for_view(
    report: ExecutiveReportPayload,
) -> ExecutiveReportPayload:
    """Trim large HTML/Markdown/claim/chart payloads on ``ExecutiveReportPayload`` for view size.

    Retains ``goodness_of_fit`` (including ``program_verdict`` and ``mds_triage``), ``savings``,
    ``compliance_checklist``, ``slope_break_diagnostic``, and stripped ``meter_profile`` verbatim.
    """
    if report.grounding_passed:
        kept_claim = next(
            (claim for claim in report.grounded_claims if claim.verified),
            report.grounded_claims[0],
        )
    else:
        kept_claim = next(
            (claim for claim in report.grounded_claims if not claim.verified),
            report.grounded_claims[0],
        )
    return report.model_copy(
        update={
            "meter_profile": strip_meter_profile_for_view(report.meter_profile),
            "html_report": OMITTED_VIEW_HTML_PLACEHOLDER,
            "markdown_report": _truncate_markdown_for_view(report.markdown_report),
            "grounded_claims": (kept_claim,),
            "charts": (),
        }
    )


def _round_plot_point_for_view(point: TimeSeriesPlotPoint) -> TimeSeriesPlotPoint:
    """Round view-only chart floats (energy to 2 decimals, temperature to 1 decimal)."""
    actual = round(point.actual_kwh, 2) + 0.0 if point.actual_kwh is not None else None
    cf = (
        round(point.counterfactual_kwh, 2) + 0.0
        if point.counterfactual_kwh is not None
        else None
    )
    temp = round(point.temperature_c, 1) + 0.0 if point.temperature_c is not None else None
    if (
        actual == point.actual_kwh
        and cf == point.counterfactual_kwh
        and temp == point.temperature_c
    ):
        return point
    return point.model_copy(
        update={
            "actual_kwh": actual,
            "counterfactual_kwh": cf,
            "temperature_c": temp,
        }
    )


def _round_series_for_view(
    points: Sequence[TimeSeriesPlotPoint],
) -> tuple[TimeSeriesPlotPoint, ...]:
    return tuple(_round_plot_point_for_view(pt) for pt in points)


def _round_scatter_point_for_view(pt: TempScatterPoint) -> TempScatterPoint:
    temp = round(pt.temp_c, 1) + 0.0
    pre = round(pt.pre_kwh, 2) + 0.0 if pt.pre_kwh is not None else None
    post = round(pt.post_kwh, 2) + 0.0 if pt.post_kwh is not None else None
    cf = round(pt.cf_kwh, 2) + 0.0 if pt.cf_kwh is not None else None
    if temp == pt.temp_c and pre == pt.pre_kwh and post == pt.post_kwh and cf == pt.cf_kwh:
        return pt
    return pt.model_copy(update={"temp_c": temp, "pre_kwh": pre, "post_kwh": post, "cf_kwh": cf})


def _round_cf_curve_point_for_view(
    pt: TempCounterfactualCurvePoint,
) -> TempCounterfactualCurvePoint:
    temp = round(pt.temp_c, 1) + 0.0
    cf = round(pt.cf_kwh, 2) + 0.0
    if temp == pt.temp_c and cf == pt.cf_kwh:
        return pt
    return pt.model_copy(update={"temp_c": temp, "cf_kwh": cf})


def _build_cf_curve_from_samples(
    samples: Sequence[tuple[float, float]],
    *,
    max_bins: int = MAX_CF_CURVE_POINTS,
) -> tuple[TempCounterfactualCurvePoint, ...]:
    if not samples or max_bins <= 0:
        return ()
    ordered = sorted(samples, key=lambda item: item[0])
    min_t = ordered[0][0]
    max_t = ordered[-1][0]
    span_t = max_t - min_t
    if span_t <= 1e-9 or len(ordered) <= max_bins:
        by_temp: dict[float, list[float]] = defaultdict(list)
        for temp_c, cf_kwh in ordered:
            by_temp[round(temp_c, 1) + 0.0].append(cf_kwh)
        return tuple(
            TempCounterfactualCurvePoint(
                temp_c=temp_key,
                cf_kwh=round(sum(vals) / len(vals), 2) + 0.0,
            )
            for temp_key, vals in sorted(by_temp.items())
        )
    width = span_t / max_bins
    buckets: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for temp_c, cf_kwh in ordered:
        idx = min(max_bins - 1, int((temp_c - min_t) / width))
        buckets[idx].append((temp_c, cf_kwh))
    curve: list[TempCounterfactualCurvePoint] = []
    for idx in sorted(buckets):
        grp = buckets[idx]
        curve.append(
            TempCounterfactualCurvePoint(
                temp_c=round(sum(t for t, _ in grp) / len(grp), 1) + 0.0,
                cf_kwh=round(sum(c for _, c in grp) / len(grp), 2) + 0.0,
            )
        )
    curve.sort(key=lambda pt: pt.temp_c)
    return tuple(curve)


def _derive_scatter_from_energy_temp_points(
    points: Sequence[EnergyTempPoint],
    *,
    max_points: int = MAX_SCATTER_POINTS,
    max_curve_points: int = MAX_CF_CURVE_POINTS,
) -> tuple[tuple[TempScatterPoint, ...], tuple[TempCounterfactualCurvePoint, ...]]:
    valid = [pt for pt in points if pt.temperature_c is not None]
    if not valid:
        return (), ()
    cf_samples = [
        (pt.temperature_c, pt.counterfactual_value)
        for pt in valid
        if (
            pt.period == "post"
            and pt.temperature_c is not None
            and pt.counterfactual_value is not None
        )
    ]
    min_t = min(pt.temperature_c for pt in valid if pt.temperature_c is not None)
    max_t = max(pt.temperature_c for pt in valid if pt.temperature_c is not None)
    span_t = max_t - min_t
    buckets: dict[int | float, list[EnergyTempPoint]] = defaultdict(list)
    if span_t <= 1e-9:
        for pt in valid:
            buckets[0].append(pt)
    elif len(valid) <= max_points:
        for pt in valid:
            assert pt.temperature_c is not None
            buckets[round(pt.temperature_c, 1) + 0.0].append(pt)
    else:
        width = span_t / max_points
        for pt in valid:
            assert pt.temperature_c is not None
            idx = min(max_points - 1, int((pt.temperature_c - min_t) / width))
            buckets[idx].append(pt)

    scatter: list[TempScatterPoint] = []
    for key in sorted(buckets):
        grp = buckets[key]
        temps = [p.temperature_c for p in grp if p.temperature_c is not None]
        pre_vals = [
            p.observed_value for p in grp if p.period == "pre" and p.observed_value is not None
        ]
        post_vals = [
            p.observed_value for p in grp if p.period == "post" and p.observed_value is not None
        ]
        cf_vals = [
            p.counterfactual_value
            for p in grp
            if p.period == "post" and p.counterfactual_value is not None
        ]
        post_pts = [p for p in grp if p.period == "post"]
        rep_source = post_pts if post_pts else grp
        rep_date = min(p.timestamp for p in rep_source).date().isoformat()
        scatter.append(
            TempScatterPoint(
                date=rep_date,
                temp_c=round(sum(temps) / len(temps), 1) + 0.0,
                pre_kwh=round(sum(pre_vals) / len(pre_vals), 2) + 0.0 if pre_vals else None,
                post_kwh=round(sum(post_vals) / len(post_vals), 2) + 0.0 if post_vals else None,
                cf_kwh=round(sum(cf_vals) / len(cf_vals), 2) + 0.0 if cf_vals else None,
            )
        )
    scatter.sort(key=lambda pt: (pt.temp_c, pt.date))
    return tuple(scatter), _build_cf_curve_from_samples(cf_samples, max_bins=max_curve_points)


def _derive_scatter_from_plot_series(
    series: Sequence[TimeSeriesPlotPoint],
    *,
    max_points: int = MAX_SCATTER_POINTS,
    max_curve_points: int = MAX_CF_CURVE_POINTS,
) -> tuple[tuple[TempScatterPoint, ...], tuple[TempCounterfactualCurvePoint, ...]]:
    valid = [pt for pt in series if pt.temperature_c is not None]
    if not valid:
        return (), ()
    cf_samples = [
        (pt.temperature_c, pt.counterfactual_kwh)
        for pt in valid
        if pt.temperature_c is not None and pt.counterfactual_kwh is not None
    ]
    min_t = min(pt.temperature_c for pt in valid if pt.temperature_c is not None)
    max_t = max(pt.temperature_c for pt in valid if pt.temperature_c is not None)
    span_t = max_t - min_t
    buckets: dict[int | float, list[TimeSeriesPlotPoint]] = defaultdict(list)
    if span_t <= 1e-9:
        for pt in valid:
            buckets[0].append(pt)
    elif len(valid) <= max_points:
        for pt in valid:
            assert pt.temperature_c is not None
            buckets[round(pt.temperature_c, 1) + 0.0].append(pt)
    else:
        width = span_t / max_points
        for pt in valid:
            assert pt.temperature_c is not None
            idx = min(max_points - 1, int((pt.temperature_c - min_t) / width))
            buckets[idx].append(pt)

    scatter: list[TempScatterPoint] = []
    for key in sorted(buckets):
        grp = buckets[key]
        temps = [p.temperature_c for p in grp if p.temperature_c is not None]
        post_vals = [p.actual_kwh for p in grp if p.actual_kwh is not None]
        cf_vals = [p.counterfactual_kwh for p in grp if p.counterfactual_kwh is not None]
        rep_date = min(p.date for p in grp)
        scatter.append(
            TempScatterPoint(
                date=rep_date,
                temp_c=round(sum(temps) / len(temps), 1) + 0.0,
                pre_kwh=None,
                post_kwh=round(sum(post_vals) / len(post_vals), 2) + 0.0 if post_vals else None,
                cf_kwh=round(sum(cf_vals) / len(cf_vals), 2) + 0.0 if cf_vals else None,
            )
        )
    scatter.sort(key=lambda pt: (pt.temp_c, pt.date))
    return tuple(scatter), _build_cf_curve_from_samples(cf_samples, max_bins=max_curve_points)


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


def serialize_review_board_payload(payload: ReviewBoardPayload) -> str:
    """Serialize ``ReviewBoardPayload`` as compact, lossless JSON omitting default values.

    Uses ``exclude_defaults=True`` (without ``exclude_none=True``) so every optional
    ``= None`` / default field is omitted while required-nullable fields without defaults
    (e.g. ``ExploratoryDataPoint.observed_value``, ``EnergyTempPoint.observed_value``)
    preserve explicit ``null`` and round-trip cleanly via
    ``ReviewBoardPayload.model_validate_json(...)``.
    """
    return payload.model_dump_json(exclude_defaults=True)


def _payload_byte_size(payload: ReviewBoardPayload) -> int:
    return len(serialize_review_board_payload(payload).encode("utf-8"))


def build_review_board_payload(
    *,
    site_id: str | None = None,
    locale: LocaleCode = "en",
    executive_report: ExecutiveReportPayload | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
    exploratory_trend: ExploratoryTrendPayload | None = None,
    nre_result: NreDetectionResult | None = None,
    series: Sequence[TimeSeriesPlotPoint] | None = None,
    temp_scatter_points: Sequence[TempScatterPoint] | None = None,
    temp_cf_curve: Sequence[TempCounterfactualCurvePoint] | None = None,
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

        stripped_pre = strip_meter_profile_for_view(exploratory_trend.meter_profile)
        stripped_post = (
            strip_meter_profile_for_view(exploratory_trend.post_meter_profile)
            if exploratory_trend.post_meter_profile is not None
            else None
        )
        # Deduplicate inside ReviewBoardPayload: `series` carries all chart points, so keep
        # only a single anchor point in `raw_points` (`Field(min_length=1)`), drop
        # `post_raw_points`, and omit `chart` while preserving `post_meter_profile` and
        # `comparison_disclaimer` invariants.
        clean_exp = exploratory_trend.model_copy(
            update={
                "meter_profile": stripped_pre,
                "post_meter_profile": stripped_post,
                "raw_points": (exploratory_trend.raw_points[0],),
                "post_raw_points": (),
                "chart": None,
            }
        )

        resolved_series = _round_series_for_view(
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

        resolved_series = _round_series_for_view(
            aggregate_time_series_points(raw_series, agg_level)
            if agg_level != "raw"
            else raw_series
        )

        if executive_report is not None:
            clean_exec = sanitize_executive_report_for_view(executive_report)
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
    current_level: ReviewBoardAggregationLevel = agg_level
    current_full_res = full_res_available

    if exploratory_trend is not None:
        resolved_scatter: tuple[TempScatterPoint, ...] = (
            tuple(_round_scatter_point_for_view(pt) for pt in temp_scatter_points)
            if temp_scatter_points is not None
            else ()
        )
        resolved_cf_curve: tuple[TempCounterfactualCurvePoint, ...] = (
            tuple(_round_cf_curve_point_for_view(pt) for pt in temp_cf_curve)
            if temp_cf_curve is not None
            else ()
        )
    elif temp_scatter_points is not None or temp_cf_curve is not None:
        resolved_scatter = (
            tuple(_round_scatter_point_for_view(pt) for pt in temp_scatter_points)
            if temp_scatter_points is not None
            else ()
        )
        resolved_cf_curve = (
            tuple(_round_cf_curve_point_for_view(pt) for pt in temp_cf_curve)
            if temp_cf_curve is not None
            else ()
        )
    elif audit_comparison is not None and audit_comparison.energy_vs_temp_points:
        resolved_scatter, resolved_cf_curve = _derive_scatter_from_energy_temp_points(
            audit_comparison.energy_vs_temp_points
        )
    else:
        resolved_scatter, resolved_cf_curve = _derive_scatter_from_plot_series(resolved_series)

    while True:
        payload = ReviewBoardPayload(
            mode=mode,
            site_id=resolved_site_id,
            locale=locale,
            audit_ready=audit_ready,
            warning_banner=warning_banner,
            export_certified_report_allowed=export_certified_allowed,
            executive_report=clean_exec,
            exploratory_trend=clean_exp,
            audit_comparison=clean_cmp,
            nre_result=resolved_nre,
            series=current_series,
            temp_scatter_points=resolved_scatter,
            temp_cf_curve=resolved_cf_curve,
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
            current_series = _round_series_for_view(
                aggregate_time_series_points(raw_series, next_level)
            )
            continue

        raise ValueError(
            f"ReviewBoardPayload serialized size ({byte_size} bytes) exceeds budget "
            f"({max_payload_bytes} bytes) even with 0 initial_rows and '{current_level}' "
            "aggregation."
        )


def format_review_board_text_summary(payload: ReviewBoardPayload) -> str:
    """Render a concise deterministic, verbatim-grounded plain-text summary for non-Apps clients.

    Every numeric value traces verbatim to ``payload`` with zero extra computation or
    interpolation (Golden Rule).
    """
    if payload.mode == "exploratory":
        exp = payload.exploratory_trend
        lines: list[str] = [
            f"meter-audit Review Board [{payload.site_id}] — {NOT_AUDIT_READY_BANNER}",
            f"Mode: exploratory | Certified exports: LOCKED | Flags: {len(payload.flags)}",
        ]
        if exp is not None:
            suff = exp.meter_profile.sufficiency
            lines.append(
                f"Observed days: {suff.observed_days} (required: {suff.min_required_days}) | "
                f"Missing intervals: {suff.missing_interval_count} "
                f"({suff.missing_interval_pct:.2f}%) | "
                f"Missing months: {len(exp.missing_month_bands)} | "
                f"Date gaps: {len(exp.date_gaps)} | "
                f"Zero dropouts: {len(exp.zero_dropout_spans)}"
            )
            if exp.remediation_summary:
                summary_snippet = exp.remediation_summary.strip()
                if len(summary_snippet) > 220:
                    summary_snippet = summary_snippet[:217].rstrip() + "..."
                lines.append(f"Remediation: {summary_snippet}")
        lines.append(
            f"UI resource: {payload.resource_uri} (aggregation: {payload.aggregation_level})"
        )
        return "\n".join(lines)

    savings = (
        payload.audit_comparison.savings
        if payload.audit_comparison is not None
        else (payload.executive_report.savings if payload.executive_report is not None else None)
    )
    gof = (
        payload.audit_comparison.goodness_of_fit
        if payload.audit_comparison is not None
        else (
            payload.executive_report.goodness_of_fit
            if payload.executive_report is not None
            else None
        )
    )
    lines = [
        f"meter-audit Review Board [{payload.site_id}] — AUDIT-READY",
        f"Mode: audit_ready | Locale: {payload.locale} | Flags: {len(payload.flags)}",
    ]
    if savings is not None:
        sav_bits = [
            f"Avoided: {savings.avoided_kwh:.2f} {savings.unit.value} ({savings.savings_pct:.2f}%)",
            f"Actual: {savings.actual_kwh:.2f} {savings.unit.value}",
            f"Counterfactual: {savings.counterfactual_kwh:.2f} {savings.unit.value}",
        ]
        if savings.cost_saved is not None:
            sav_bits.append(f"Cost saved: {savings.cost_saved:.2f} {savings.currency}")
        if savings.co2_saved_kg is not None:
            sav_bits.append(f"CO2e saved: {savings.co2_saved_kg:.2f} kg")
        lines.append(" | ".join(sav_bits))
    if gof is not None:
        g14_label = "PASS" if gof.passes_ashrae_g14 else "CHECK"
        gof_line = (
            f"ASHRAE G14: {g14_label} (CV(RMSE)={gof.cv_rmse:.2f}%, "
            f"NMBE={gof.nmbe:.2f}%, R2={gof.r_squared:.4f})"
        )
        if gof.program_verdict is not None:
            gof_line += (
                f" | Profile: {gof.program_verdict.profile_id} "
                f"({'PASS' if gof.program_verdict.passed else 'CHECK'})"
            )
        lines.append(gof_line)
    lines.append(
        f"Rows: {len(payload.initial_rows)}/{payload.total_row_count} | "
        f"Aggregation: {payload.aggregation_level} | UI resource: {payload.resource_uri}"
    )
    return "\n".join(lines)


__all__ = [
    "HARD_SEP1865_LIMIT_BYTES",
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MAX_INITIAL_ROWS",
    "MAX_TEMP_BINS_PER_PERIOD",
    "MAX_VIEW_MARKDOWN_CHARS",
    "OMITTED_VIEW_HTML_PLACEHOLDER",
    "aggregate_time_series_points",
    "bin_energy_vs_temp_points",
    "build_review_board_payload",
    "format_review_board_text_summary",
    "sanitize_audit_comparison_for_view",
    "sanitize_executive_report_for_view",
    "sanitize_exploratory_trend_for_view",
    "serialize_review_board_payload",
    "strip_meter_profile_for_view",
]
