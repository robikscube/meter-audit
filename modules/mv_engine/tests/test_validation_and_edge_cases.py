"""Validation, sufficiency gating, JSON round-trip, and edge-case tests for ``mv_engine``."""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EnergyUnit,
    EvaluateFitInput,
    EvaluateFitOutput,
    FitBaselineInput,
    FitBaselineOutput,
    FuelType,
    Granularity,
    MeterPoint,
    MeterSeries,
    ModelType,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mv_engine import calculate_savings, evaluate_fit, fit_baseline
from modules.mv_engine._data_prep import fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime


def _load_daily_sample_slice(
    days: int,
) -> tuple[MeterSeries, WeatherSeries, MeterSeries, WeatherSeries]:
    load_opendsm_runtime()
    from opendsm.eemeter.samples import load_sample  # type: ignore[import-untyped]

    meter, temp, meta = load_sample("il-electricity-cdd-hdd-daily")
    tz = ZoneInfo("America/Chicago")
    meter = meter.tz_convert(tz)
    meter.index = meter.index.normalize()
    daily_temp = temp.tz_convert(tz).resample("D").mean()
    daily_temp.index = daily_temp.index.normalize()

    bs = pd.Timestamp(meta["blackout_start_date"]).tz_convert(tz).normalize()
    be = pd.Timestamp(meta["blackout_end_date"]).tz_convert(tz).normalize()
    base_start = bs - pd.Timedelta(days=365)
    base_m = meter[
        (meter.index >= base_start) & (meter.index < base_start + pd.Timedelta(days=days))
    ]
    rep_m = meter[meter.index >= be]

    station = WeatherStationMetadata(
        provider="nasa_power",
        station_id="OPENDSM-SAMPLE-IL",
        latitude=41.8781,
        longitude=-87.6298,
        attribution="OpenDSM bundled sample fixture (Apache-2.0)",
    )

    def _pack(m_df: pd.DataFrame, sid: str) -> tuple[MeterSeries, WeatherSeries]:
        idx = m_df.index
        t_aligned = daily_temp.reindex(idx)
        m_pts = tuple(
            MeterPoint(timestamp=ts.to_pydatetime(), value=float(v) if pd.notna(v) else None)
            for ts, v in m_df["value"].items()
        )
        w_pts = tuple(
            WeatherPoint(
                timestamp=ts.to_pydatetime(),
                temperature_c=fahrenheit_to_celsius(float(t)) if pd.notna(t) else None,
            )
            for ts, t in t_aligned.items()
        )
        missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
        return (
            MeterSeries(
                series_id=sid,
                site_id="edge-test",
                fuel_type=FuelType.ELECTRICITY,
                granularity=Granularity.DAILY,
                unit=EnergyUnit.KWH,
                source_timezone="America/Chicago",
                points=m_pts,
            ),
            WeatherSeries(
                weather_series_id=f"w-{sid}",
                granularity=Granularity.DAILY,
                station=station,
                start_date=idx.min().date(),
                end_date=(idx.max() + pd.Timedelta(days=1)).date(),
                points=w_pts,
                missing_temperature_count=missing_t,
                missing_temperature_pct=(missing_t / len(w_pts)) * 100.0,
            ),
        )

    bm, bw = _pack(base_m, "base")
    rm, rw = _pack(rep_m, "rep")
    return bm, bw, rm, rw


@pytest.mark.parametrize("span_days", [180, 400])
def test_fit_baseline_rejects_invalid_baseline_span(span_days: int) -> None:
    bm, bw, _, _ = _load_daily_sample_slice(span_days)
    out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(ZoneInfo("America/Chicago")).date(),
            baseline_end=bw.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.baseline_model is None
    assert out.error_message is not None


def test_fit_baseline_rejects_excessive_missing_meter_data() -> None:
    bm, bw, _, _ = _load_daily_sample_slice(365)
    # Drop a contiguous 50-day block (>10% missing) while preserving daily frequency
    sparse_points = tuple(
        MeterPoint(timestamp=pt.timestamp, value=None if 100 <= i < 150 else pt.value)
        for i, pt in enumerate(bm.points)
    )
    sparse_meter = bm.model_copy(update={"points": sparse_points})
    out = fit_baseline(
        FitBaselineInput(
            meter_series=sparse_meter,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(ZoneInfo("America/Chicago")).date(),
            baseline_end=bm.points[-1].timestamp.astimezone(ZoneInfo("America/Chicago")).date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.baseline_model is None


def test_evaluate_fit_missing_and_nonexistent_artifact(tmp_path: Path) -> None:
    missing = evaluate_fit(EvaluateFitInput(baseline_model_id="mv-missing"))
    assert missing.status == ToolStatus.VALIDATION_ERROR
    assert missing.fit_result is None

    not_found = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id="mv-missing",
            baseline_model_path=str(tmp_path / "does_not_exist.json"),
        )
    )
    assert not_found.status == ToolStatus.ERROR
    assert not_found.fit_result is None


def test_calculate_savings_rejects_unit_and_fuel_mismatch() -> None:
    bm, bw, rm, rw = _load_daily_sample_slice(365)
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(ZoneInfo("America/Chicago")).date(),
            baseline_end=bw.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    wrong_unit = rm.model_copy(update={"unit": EnergyUnit.MWH})
    out_unit = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=wrong_unit,
            post_weather_series=rw,
        )
    )
    assert out_unit.status == ToolStatus.VALIDATION_ERROR

    wrong_fuel = rm.model_copy(update={"fuel_type": FuelType.NATURAL_GAS})
    out_fuel = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=wrong_fuel,
            post_weather_series=rw,
        )
    )
    assert out_fuel.status == ToolStatus.VALIDATION_ERROR


def test_cost_carbon_monthly_sums_and_json_roundtrip() -> None:
    bm, bw, rm, rw = _load_daily_sample_slice(365)
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(ZoneInfo("America/Chicago")).date(),
            baseline_end=bw.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None
    assert FitBaselineOutput.model_validate_json(fit_out.model_dump_json()) == fit_out

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
        )
    )
    assert eval_out.status == ToolStatus.OK
    assert EvaluateFitOutput.model_validate_json(eval_out.model_dump_json()) == eval_out

    rate = 0.145
    co2_factor = 0.382
    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            rate_per_kwh=rate,
            co2_factor_kg_per_kwh=co2_factor,
        )
    )
    assert sav_out.status == ToolStatus.OK and sav_out.savings is not None
    assert CalculateSavingsOutput.model_validate_json(sav_out.model_dump_json()) == sav_out

    s = sav_out.savings
    assert s.cost_saved == pytest.approx(s.avoided_kwh * rate, abs=1e-9)
    assert s.co2_saved_kg == pytest.approx(s.avoided_kwh * co2_factor, abs=1e-9)

    sum_cf = sum(row.counterfactual_kwh for row in s.monthly_comparison)
    sum_act = sum(row.actual_kwh for row in s.monthly_comparison)
    sum_av = sum(row.avoided_kwh for row in s.monthly_comparison)
    assert sum_cf == pytest.approx(s.counterfactual_kwh, abs=1e-6)
    assert sum_act == pytest.approx(s.actual_kwh, abs=1e-6)
    assert sum_av == pytest.approx(s.avoided_kwh, abs=1e-6)
