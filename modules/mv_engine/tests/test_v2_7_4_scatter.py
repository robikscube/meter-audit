"""Gate 2.7.4 unit tests for deterministic Temp Scatter & OpenDSM CF curve builder."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from contracts.mcp_app import TimeSeriesPlotPoint
from contracts.reporting import EnergyTempPoint
from modules.mv_engine.scatter import (
    DEFAULT_CURVE_BINS,
    DEFAULT_MAX_SCATTER_POINTS,
    build_temp_scatter_from_series,
    build_temp_scatter_series,
)


def test_build_temp_scatter_series_bins_deterministically_and_sorts_curve() -> None:
    pre_start = datetime(2023, 1, 1, tzinfo=UTC)
    post_start = datetime(2024, 1, 1, tzinfo=UTC)
    pts: list[EnergyTempPoint] = []
    for day in range(365):
        temp_c = round(5.0 - 23.0 * math.cos(2.0 * math.pi * day / 365.0), 3)
        cf_kwh = round(250.0 + max(0.0, 18.0 - temp_c) * 4.5, 4)
        pts.append(
            EnergyTempPoint(
                period="pre",
                timestamp=pre_start + timedelta(days=day),
                observed_value=round(cf_kwh + 5.0, 3),
                temperature_c=temp_c,
            )
        )
        pts.append(
            EnergyTempPoint(
                period="post",
                timestamp=post_start + timedelta(days=day),
                observed_value=round(cf_kwh * 0.85, 3),
                temperature_c=temp_c,
                counterfactual_value=cf_kwh,
            )
        )

    scatter, curve = build_temp_scatter_series(pts)
    assert 1 <= len(scatter) <= DEFAULT_MAX_SCATTER_POINTS
    assert 1 <= len(curve) <= DEFAULT_CURVE_BINS
    assert [p.temp_c for p in scatter] == sorted(p.temp_c for p in scatter)
    assert [c.temp_c for c in curve] == sorted(c.temp_c for c in curve)
    assert any(p.temp_c < -15.0 for p in scatter)
    assert any(
        p.pre_kwh is not None and p.post_kwh is not None and p.cf_kwh is not None for p in scatter
    )

    # Identical call produces byte-for-byte identical output.
    scatter2, curve2 = build_temp_scatter_series(pts)
    assert scatter2 == scatter
    assert curve2 == curve


def test_build_temp_scatter_suppresses_counterfactual_when_requested() -> None:
    series = [
        TimeSeriesPlotPoint(
            date=f"2024-01-{day:02d}",
            label=f"Jan {day:02d}",
            actual_kwh=100.0 + day,
            counterfactual_kwh=120.0 + day,
            temperature_c=-18.0 + day * 0.5,
        )
        for day in range(1, 20)
    ]
    scatter, curve = build_temp_scatter_from_series(series, include_counterfactual=False)
    assert len(scatter) > 0
    assert curve == ()
    assert all(p.cf_kwh is None for p in scatter)
    assert all(p.pre_kwh is None for p in scatter)
