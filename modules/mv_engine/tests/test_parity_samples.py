"""Offline parity tests using bundled ``opendsm.eemeter.samples.load_sample`` fixtures."""

from __future__ import annotations

import math
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    EnergyUnit,
    EvaluateFitInput,
    FitBaselineInput,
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
from modules.mv_engine import (
    calculate_savings,
    evaluate_fit,
    fit_baseline,
    save_baseline_artifact,
)
from modules.mv_engine._data_prep import celsius_to_fahrenheit, fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime

TOL = 1e-6


def _station() -> WeatherStationMetadata:
    return WeatherStationMetadata(
        provider="nasa_power",
        station_id="OPENDSM-SAMPLE-IL",
        latitude=41.8781,
        longitude=-87.6298,
        elevation_m=181.0,
        distance_km=0.0,
        attribution="OpenDSM bundled sample fixture (Apache-2.0)",
    )


def _daily_sample_to_contracts(
    sample_name: str,
    *,
    fuel_type: FuelType,
    unit: EnergyUnit,
    tz_name: str = "America/Chicago",
) -> tuple[
    MeterSeries,
    WeatherSeries,
    MeterSeries,
    WeatherSeries,
    pd.DataFrame,
    pd.DataFrame,
]:
    load_opendsm_runtime()
    from opendsm.eemeter.samples import load_sample  # type: ignore[import-untyped]

    meter, temp, meta = load_sample(sample_name)
    tz = ZoneInfo(tz_name)
    # Normalize UTC midnight sample timestamps into calendar dates in local tz
    meter = meter.tz_convert(tz)
    meter.index = meter.index.normalize()
    daily_temp = temp.tz_convert(tz).resample("D").mean()
    daily_temp.index = daily_temp.index.normalize()

    bs = pd.Timestamp(meta["blackout_start_date"]).tz_convert(tz).normalize()
    be = pd.Timestamp(meta["blackout_end_date"]).tz_convert(tz).normalize()
    base_start = bs - pd.Timedelta(days=365)

    base_m = meter[(meter.index >= base_start) & (meter.index < bs)]
    rep_m = meter[meter.index >= be]

    def _pack(m_df: pd.DataFrame, sid: str) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
        idx = m_df.index
        t_aligned = daily_temp.reindex(idx)
        m_pts = tuple(
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                value=float(v) if pd.notna(v) else None,
            )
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
        ms = MeterSeries(
            series_id=sid,
            site_id=sample_name,
            fuel_type=fuel_type,
            granularity=Granularity.DAILY,
            unit=unit,
            source_timezone=tz_name,
            points=m_pts,
        )
        ws = WeatherSeries(
            weather_series_id=f"w-{sid}",
            granularity=Granularity.DAILY,
            station=_station(),
            start_date=idx.min().date(),
            end_date=(idx.max() + pd.Timedelta(days=1)).date(),
            points=w_pts,
            missing_temperature_count=missing_t,
            missing_temperature_pct=(missing_t / len(w_pts)) * 100.0,
        )
        ref_df = pd.DataFrame(
            {
                "observed": m_df["value"].values,
                "temperature": [
                    celsius_to_fahrenheit(wp.temperature_c)
                    if wp.temperature_c is not None
                    else np.nan
                    for wp in w_pts
                ],
            },
            index=idx,
            dtype="float64",
        )
        return ms, ws, ref_df

    bm, bw, ref_base = _pack(base_m, f"{sample_name}-base")
    rm, rw, ref_rep = _pack(rep_m, f"{sample_name}-rep")
    return bm, bw, rm, rw, ref_base, ref_rep


def test_daily_electricity_sample_parity_and_artifact_roundtrip(tmp_path: Path) -> None:
    runtime = load_opendsm_runtime()
    bm, bw, rm, rw, ref_base, ref_rep = _daily_sample_to_contracts(
        "il-electricity-cdd-hdd-daily",
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
    )
    tz = ZoneInfo("America/Chicago")
    base_start = ref_base.index.min().date()
    base_end = ref_base.index.max().date()

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=base_start,
            baseline_end=base_end,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK, fit_out.error_message
    assert fit_out.baseline_model is not None

    artifact_path = save_baseline_artifact(fit_out.baseline_model, tmp_path / "model.json")

    eval_mem = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
        )
    )
    eval_disk = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model_path=str(artifact_path),
        )
    )
    assert eval_mem.status == ToolStatus.OK and eval_disk.status == ToolStatus.OK
    assert eval_mem.fit_result is not None and eval_disk.fit_result is not None
    assert eval_mem.fit_result.cv_rmse == pytest.approx(eval_disk.fit_result.cv_rmse, abs=1e-12)
    assert eval_mem.fit_result.nmbe == pytest.approx(eval_disk.fit_result.nmbe, abs=1e-12)
    assert eval_mem.fit_result.r_squared == pytest.approx(eval_disk.fit_result.r_squared, abs=1e-12)

    sav_mem = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    sav_disk = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model_path=str(artifact_path),
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    assert sav_mem.status == ToolStatus.OK and sav_disk.status == ToolStatus.OK
    assert sav_mem.savings is not None and sav_disk.savings is not None
    assert sav_mem.savings.avoided_kwh == pytest.approx(sav_disk.savings.avoided_kwh, abs=1e-12)

    # Compare against direct OpenDSM
    bd = runtime.DailyBaselineData(ref_base, is_electricity_data=True)
    ref_model = runtime.DailyModel().fit(bd, ignore_disqualification=False)
    rd = runtime.DailyReportingData(ref_rep, is_electricity_data=True)
    ref_pred = ref_model.predict(rd, ignore_disqualification=False)
    rm_ref = runtime.ReportingMetrics(
        baseline_metrics=ref_model.baseline_metrics,
        reporting_df=ref_pred,
        data_frequency=runtime.ModelChoice.DAILY,
        confidence_level=0.90,
        t_tail=2,
    )

    assert eval_mem.fit_result.cv_rmse == pytest.approx(
        float(ref_model.baseline_metrics.cvrmse_adj) * 100.0, abs=TOL
    )
    assert eval_mem.fit_result.nmbe == pytest.approx(
        float(ref_model.baseline_metrics.nmbe) * 100.0, abs=TOL
    )
    assert eval_mem.fit_result.r_squared == pytest.approx(
        float(ref_model.baseline_metrics.r_squared), abs=TOL
    )
    assert sav_mem.savings.counterfactual_kwh == pytest.approx(float(rm_ref.predicted_sum), abs=TOL)
    assert sav_mem.savings.actual_kwh == pytest.approx(float(rm_ref.observed_sum), abs=TOL)
    assert sav_mem.savings.avoided_kwh == pytest.approx(float(rm_ref.savings), abs=TOL)
    assert sav_mem.savings.uncertainty_pct == pytest.approx(
        abs(float(rm_ref.total_savings_uncertainty)) / abs(float(rm_ref.predicted_sum)) * 100.0,
        abs=TOL,
    )
    assert ref_base.index.tz == tz


def test_monthly_electricity_sample_parity() -> None:
    runtime = load_opendsm_runtime()
    from opendsm.eemeter.samples import load_sample

    b_meter, b_temp, b_meta = load_sample("il-electricity-cdd-hdd-billing_monthly")
    tz = ZoneInfo("America/Chicago")
    b_meter = b_meter.tz_convert(tz)
    b_temp = b_temp.tz_convert(tz)
    b_bs = b_meta["blackout_start_date"].astimezone(tz)
    b_be = b_meta["blackout_end_date"].astimezone(tz)

    base_m = b_meter[(b_meter.index >= b_bs - pd.Timedelta(days=366)) & (b_meter.index <= b_bs)]
    rep_m = b_meter[b_meter.index >= b_be]
    monthly_temp = b_temp.resample("MS").mean()

    def _pack_billing(
        m_df: pd.DataFrame, sid: str
    ) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
        valid = m_df["value"].dropna()
        # Drop the final row as an open-ended bill read when the slice includes no trailing NaN
        if valid.index[-1] == m_df.index[-1]:
            period_ends = list(valid.index[1:]) + [m_df.index[-1] + pd.DateOffset(days=30)]
        else:
            period_ends = list(valid.index[1:]) + [m_df.index[-1]]

        m_pts: list[MeterPoint] = [
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                end_timestamp=end_ts.to_pydatetime(),
                value=float(val),
            )
            for (ts, val), end_ts in zip(valid.items(), period_ends, strict=True)
        ]
        w_pts = tuple(
            WeatherPoint(
                timestamp=ts.to_pydatetime(),
                temperature_c=fahrenheit_to_celsius(float(t)) if pd.notna(t) else None,
            )
            for ts, t in monthly_temp.items()
        )
        missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
        ms = MeterSeries(
            series_id=sid,
            site_id="il-electricity-cdd-hdd-billing_monthly",
            fuel_type=FuelType.ELECTRICITY,
            granularity=Granularity.MONTHLY,
            unit=EnergyUnit.KWH,
            source_timezone="America/Chicago",
            points=tuple(m_pts),
        )
        ws = WeatherSeries(
            weather_series_id=f"w-{sid}",
            granularity=Granularity.MONTHLY,
            station=_station(),
            start_date=monthly_temp.index.min().date(),
            end_date=(monthly_temp.index.max() + pd.DateOffset(months=1)).date(),
            points=w_pts,
            missing_temperature_count=missing_t,
            missing_temperature_pct=(missing_t / len(w_pts)) * 100.0,
        )

        # Aligned daily-indexed reference DataFrame using monthly temperatures
        start_d = valid.index[0].date()
        end_d = period_ends[-1].date()
        daily_idx = pd.date_range(
            start=pd.Timestamp(start_d.year, start_d.month, start_d.day, tz=tz),
            end=pd.Timestamp(end_d.year, end_d.month, end_d.day, tz=tz) - pd.Timedelta(days=1),
            freq="D",
            tz=tz,
            ambiguous=True,
            nonexistent="shift_forward",
        )
        obs_map = {ts.date(): float(v) for ts, v in valid.items()}
        t_map = {(ts.year, ts.month): float(v) for ts, v in monthly_temp.items() if pd.notna(v)}
        ref_df = pd.DataFrame(
            {
                "observed": [obs_map.get(ts.date(), np.nan) for ts in daily_idx],
                "temperature": [t_map.get((ts.year, ts.month), np.nan) for ts in daily_idx],
            },
            index=daily_idx,
            dtype="float64",
        )
        return ms, ws, ref_df

    bm, bw, ref_base = _pack_billing(base_m, "il-bill-base")
    rm, rw, ref_rep = _pack_billing(rep_m, "il-bill-rep")

    base_start = bm.points[0].timestamp.astimezone(tz).date()
    assert bm.points[-1].end_timestamp is not None
    base_end = bm.points[-1].end_timestamp.astimezone(tz).date()

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=base_start,
            baseline_end=base_end,
            model_type=ModelType.CALTRACK_BILLING,
        )
    )
    assert fit_out.status == ToolStatus.OK, fit_out.error_message
    assert fit_out.baseline_model is not None

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
        )
    )
    assert eval_out.status == ToolStatus.OK, eval_out.error_message
    assert eval_out.fit_result is not None

    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    assert sav_out.status == ToolStatus.OK, sav_out.error_message
    assert sav_out.savings is not None

    bbd = runtime.BillingBaselineData(ref_base, is_electricity_data=True)
    ref_model = runtime.BillingModel().fit(bbd, ignore_disqualification=False)
    brd = runtime.BillingReportingData(ref_rep, is_electricity_data=True)
    ref_pred = ref_model.predict(brd, ignore_disqualification=False)
    rm_ref = runtime.ReportingMetrics(
        baseline_metrics=ref_model.baseline_metrics,
        reporting_df=ref_pred,
        data_frequency=runtime.ModelChoice.BILLING,
        confidence_level=0.90,
        t_tail=2,
    )

    assert eval_out.fit_result.cv_rmse == pytest.approx(
        float(ref_model.baseline_metrics.cvrmse_adj) * 100.0, abs=TOL
    )
    assert eval_out.fit_result.nmbe == pytest.approx(
        float(ref_model.baseline_metrics.nmbe) * 100.0, abs=TOL
    )
    assert eval_out.fit_result.r_squared == pytest.approx(
        float(ref_model.baseline_metrics.r_squared), abs=TOL
    )
    assert sav_out.savings.counterfactual_kwh == pytest.approx(float(rm_ref.predicted_sum), abs=TOL)
    assert sav_out.savings.actual_kwh == pytest.approx(float(rm_ref.observed_sum), abs=TOL)
    assert sav_out.savings.avoided_kwh == pytest.approx(float(rm_ref.savings), abs=TOL)
    assert sav_out.savings.uncertainty_pct == pytest.approx(
        abs(float(rm_ref.total_savings_uncertainty)) / abs(float(rm_ref.predicted_sum)) * 100.0,
        abs=TOL,
    )


def test_gas_hdd_only_daily_preserves_zero_readings() -> None:
    runtime = load_opendsm_runtime()
    bm, bw, rm, rw, ref_base, ref_rep = _daily_sample_to_contracts(
        "il-gas-hdd-only-daily",
        fuel_type=FuelType.NATURAL_GAS,
        unit=EnergyUnit.THERMS,
    )
    base_start = ref_base.index.min().date()
    base_end = ref_base.index.max().date()

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=base_start,
            baseline_end=base_end,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK, fit_out.error_message
    assert fit_out.baseline_model is not None
    assert fit_out.baseline_model.fuel_type == FuelType.NATURAL_GAS

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
        )
    )
    assert eval_out.status == ToolStatus.OK and eval_out.fit_result is not None

    bd = runtime.DailyBaselineData(ref_base, is_electricity_data=False)
    ref_model = runtime.DailyModel().fit(bd, ignore_disqualification=False)
    assert eval_out.fit_result.n_observations == int(ref_model.baseline_metrics.n)
    assert eval_out.fit_result.cv_rmse == pytest.approx(
        float(ref_model.baseline_metrics.cvrmse_adj) * 100.0, abs=TOL
    )


def test_gas_intercept_only_daily_handles_undefined_r_squared() -> None:
    bm, bw, _, _, ref_base, _ = _daily_sample_to_contracts(
        "il-gas-intercept-only-daily",
        fuel_type=FuelType.NATURAL_GAS,
        unit=EnergyUnit.THERMS,
    )
    base_start = ref_base.index.min().date()
    base_end = ref_base.index.max().date()

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=base_start,
            baseline_end=base_end,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK, fit_out.error_message
    assert fit_out.baseline_model is not None

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
        )
    )
    assert eval_out.status == ToolStatus.OK, eval_out.error_message
    assert eval_out.fit_result is not None
    assert math.isfinite(eval_out.fit_result.r_squared)
    assert eval_out.fit_result.r_squared <= 1.0
    # Verify JSON round-trip passes strict allow_inf_nan=False
    roundtripped = eval_out.model_validate_json(eval_out.model_dump_json())
    assert roundtripped == eval_out
