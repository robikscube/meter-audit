"""Deterministic Energy-vs-Temperature scatter & OpenDSM counterfactual curve builder (v2.7.4).

Strictly zero custom regression or curve-fitting math: reshapes and deterministically bins
already-computed ``opendsm`` observations/predictions into compact ``TempScatterPoint`` and
``TempCounterfactualCurvePoint`` tuples for the read-only MCP App Temp Scatter lens.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from contracts.mcp_app import (
    TempCounterfactualCurvePoint,
    TempScatterPoint,
    TimeSeriesPlotPoint,
)
from contracts.meter import MeterSeries
from contracts.mv import BaselineModelArtifact
from contracts.reporting import EnergyTempPoint
from contracts.weather import WeatherSeries
from modules.mv_engine.engine import predict_counterfactual_points

DEFAULT_MAX_SCATTER_POINTS: int = 60
DEFAULT_CURVE_BINS: int = 24


def _round_temp(val: float) -> float:
    return round(val, 1) + 0.0


def _round_energy(val: float) -> float:
    return round(val, 2) + 0.0


def _mean_energy(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return _round_energy(sum(values) / len(values))


def _build_cf_curve(
    samples: Sequence[tuple[float, float]],
    *,
    max_bins: int = DEFAULT_CURVE_BINS,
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
            by_temp[_round_temp(temp_c)].append(cf_kwh)
        return tuple(
            TempCounterfactualCurvePoint(
                temp_c=temp_key,
                cf_kwh=_round_energy(sum(vals) / len(vals)),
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
        mean_t = _round_temp(sum(t for t, _ in grp) / len(grp))
        mean_cf = _round_energy(sum(c for _, c in grp) / len(grp))
        curve.append(TempCounterfactualCurvePoint(temp_c=mean_t, cf_kwh=mean_cf))
    curve.sort(key=lambda pt: pt.temp_c)
    return tuple(curve)


def build_temp_scatter_series(
    energy_vs_temp_points: Sequence[EnergyTempPoint],
    *,
    max_points: int = DEFAULT_MAX_SCATTER_POINTS,
    curve_bins: int = DEFAULT_CURVE_BINS,
    include_counterfactual: bool = True,
) -> tuple[tuple[TempScatterPoint, ...], tuple[TempCounterfactualCurvePoint, ...]]:
    """Build compact deterministic scatter points & OpenDSM counterfactual curve vertices."""
    if max_points <= 0:
        return (), ()

    valid = [pt for pt in energy_vs_temp_points if pt.temperature_c is not None]
    if not valid:
        return (), ()

    cf_samples: list[tuple[float, float]] = []
    if include_counterfactual:
        for pt in valid:
            if (
                pt.period == "post"
                and pt.temperature_c is not None
                and pt.counterfactual_value is not None
            ):
                cf_samples.append((pt.temperature_c, pt.counterfactual_value))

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
            buckets[_round_temp(pt.temperature_c)].append(pt)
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
        cf_vals = (
            [
                p.counterfactual_value
                for p in grp
                if p.period == "post" and p.counterfactual_value is not None
            ]
            if include_counterfactual
            else []
        )
        post_pts = [p for p in grp if p.period == "post"]
        rep_source = post_pts if post_pts else grp
        rep_date = min(p.timestamp for p in rep_source).date().isoformat()
        scatter.append(
            TempScatterPoint(
                date=rep_date,
                temp_c=_round_temp(sum(temps) / len(temps)),
                pre_kwh=_mean_energy(pre_vals),
                post_kwh=_mean_energy(post_vals),
                cf_kwh=_mean_energy(cf_vals),
            )
        )

    scatter.sort(key=lambda pt: (pt.temp_c, pt.date))
    curve = _build_cf_curve(cf_samples, max_bins=curve_bins) if include_counterfactual else ()
    return tuple(scatter), curve


def build_temp_scatter_from_series(
    series: Sequence[TimeSeriesPlotPoint],
    *,
    max_points: int = DEFAULT_MAX_SCATTER_POINTS,
    curve_bins: int = DEFAULT_CURVE_BINS,
    include_counterfactual: bool = True,
) -> tuple[tuple[TempScatterPoint, ...], tuple[TempCounterfactualCurvePoint, ...]]:
    """Build deterministic scatter & curve tuples from ``TimeSeriesPlotPoint`` entries."""
    if max_points <= 0:
        return (), ()

    valid = [pt for pt in series if pt.temperature_c is not None]
    if not valid:
        return (), ()

    cf_samples: list[tuple[float, float]] = []
    if include_counterfactual:
        for pt in valid:
            if pt.temperature_c is not None and pt.counterfactual_kwh is not None:
                cf_samples.append((pt.temperature_c, pt.counterfactual_kwh))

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
            buckets[_round_temp(pt.temperature_c)].append(pt)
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
        cf_vals = (
            [p.counterfactual_kwh for p in grp if p.counterfactual_kwh is not None]
            if include_counterfactual
            else []
        )
        rep_date = min(p.date for p in grp)
        scatter.append(
            TempScatterPoint(
                date=rep_date,
                temp_c=_round_temp(sum(temps) / len(temps)),
                pre_kwh=None,
                post_kwh=_mean_energy(post_vals),
                cf_kwh=_mean_energy(cf_vals),
            )
        )

    scatter.sort(key=lambda pt: (pt.temp_c, pt.date))
    curve = _build_cf_curve(cf_samples, max_bins=curve_bins) if include_counterfactual else ()
    return tuple(scatter), curve


def build_temp_scatter_from_model(
    baseline_model: BaselineModelArtifact,
    post_meter_series: MeterSeries,
    post_weather_series: WeatherSeries,
    *,
    pre_points: Sequence[EnergyTempPoint] = (),
    max_points: int = DEFAULT_MAX_SCATTER_POINTS,
    curve_bins: int = DEFAULT_CURVE_BINS,
) -> tuple[tuple[TempScatterPoint, ...], tuple[TempCounterfactualCurvePoint, ...]]:
    """Predict post counterfactual points via ``opendsm`` and return binned scatter + curve."""
    post_points = predict_counterfactual_points(
        baseline_model,
        post_meter_series,
        post_weather_series,
    )
    combined = tuple(pre_points) + post_points
    return build_temp_scatter_series(
        combined,
        max_points=max_points,
        curve_bins=curve_bins,
        include_counterfactual=True,
    )


__all__ = [
    "DEFAULT_CURVE_BINS",
    "DEFAULT_MAX_SCATTER_POINTS",
    "build_temp_scatter_from_model",
    "build_temp_scatter_from_series",
    "build_temp_scatter_series",
]
