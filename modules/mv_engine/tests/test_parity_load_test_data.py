"""Reference-engine parity tests against ``opendsm.common.test_data.load_test_data``.

Verifies that ``fit_baseline``, ``evaluate_fit``, and ``calculate_savings`` match
direct ``opendsm`` library calls within ``1e-6`` floating-point tolerance.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import date
from typing import Any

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
from modules.mv_engine import calculate_savings, evaluate_fit, fit_baseline
from modules.mv_engine._data_prep import celsius_to_fahrenheit, fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime

TOL = 1e-6


@pytest.fixture(scope="module", autouse=True)
def _patch_opendsm_test_data_ref(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Point ``opendsm 1.2.7`` ``test_data`` at its matching release tag and temp cache.

    Installed ``opendsm 1.2.7`` hardcodes ``branch = "master"``, which returns HTTP 404
    for ``hourly_data_2.parquet`` after upstream renamed it to ``hourly_data_0.parquet``.
    Upstream fixed this by fetching from ``v{__version__}``.
    """
    runtime = load_opendsm_runtime()
    from opendsm.common import test_data as td  # type: ignore[import-untyped]

    orig_branch = td.branch
    orig_data_dir = td.data_dir
    if td.branch == "master" and runtime.opendsm_version != "unknown":
        td.branch = f"v{runtime.opendsm_version}"
    td.data_dir = tmp_path_factory.mktemp("opendsm_data")
    try:
        yield
    finally:
        td.branch = orig_branch
        td.data_dir = orig_data_dir


def _station() -> WeatherStationMetadata:
    return WeatherStationMetadata(
        provider="nasa_power",
        station_id="OPENDSM-TEST-DATA",
        latitude=41.8781,
        longitude=-87.6298,
        elevation_m=181.0,
        distance_km=0.0,
        attribution="OpenDSM built-in load_test_data fixture (Apache-2.0)",
    )


def _select_valid_meter_id(df_base: pd.DataFrame, df_rep: pd.DataFrame) -> Any:
    base_ids = list(df_base.index.get_level_values(0).unique())
    rep_ids = set(df_rep.index.get_level_values(0).unique())
    for meter_id in base_ids:
        if meter_id not in rep_ids:
            continue
        sub_b = df_base.loc[meter_id]
        sub_r = df_rep.loc[meter_id]
        if (
            sub_b["observed"].notna().sum() >= 12
            and sub_b["temperature"].notna().mean() >= 0.95
            and sub_r["observed"].notna().sum() >= 12
            and sub_r["temperature"].notna().mean() >= 0.95
            and (sub_b["observed"].dropna() >= 0).all()
            and (sub_r["observed"].dropna() >= 0).all()
        ):
            return meter_id
    raise AssertionError("No meter ID in load_test_data met completeness criteria.")


def _df_to_daily_contracts(
    df: pd.DataFrame,
    *,
    site_id: str,
    series_id: str,
) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
    tz_name = str(df.index.tz)
    meter_points = tuple(
        MeterPoint(
            timestamp=ts.to_pydatetime(),
            value=(float(val) if pd.notna(val) and float(val) >= 0.0 else None),
        )
        for ts, val in df["observed"].items()
    )
    weather_points = tuple(
        WeatherPoint(
            timestamp=ts.to_pydatetime(),
            temperature_c=(fahrenheit_to_celsius(float(temp_f)) if pd.notna(temp_f) else None),
        )
        for ts, temp_f in df["temperature"].items()
    )
    missing_t = sum(1 for wp in weather_points if wp.temperature_c is None)
    start_d = df.index.min().date()
    end_d = df.index.max().date() + pd.Timedelta(days=1)
    if isinstance(end_d, pd.Timestamp):
        end_d = end_d.date()

    meter = MeterSeries(
        series_id=series_id,
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=meter_points,
    )
    weather = WeatherSeries(
        weather_series_id=f"w-{series_id}",
        granularity=Granularity.DAILY,
        station=_station(),
        start_date=start_d,
        end_date=end_d,
        points=weather_points,
        missing_temperature_count=missing_t,
        missing_temperature_pct=(missing_t / len(weather_points)) * 100.0,
    )
    # Use the exact °F values decoded from WeatherSeries (°C -> °F) so direct opendsm
    # parity is tested independently of 1-ULP IEEE-754 F->C->F sensitivity in NLOPT_DIRECT.
    temp_f_from_contract = [
        celsius_to_fahrenheit(wp.temperature_c) if wp.temperature_c is not None else np.nan
        for wp in weather_points
    ]
    ref_daily_df = pd.DataFrame(
        {"observed": df["observed"].values, "temperature": temp_f_from_contract},
        index=df.index,
        dtype="float64",
    )
    return meter, weather, ref_daily_df


def _df_to_monthly_contracts(
    df: pd.DataFrame,
    *,
    site_id: str,
    series_id: str,
) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
    """Convert ``monthly_treatment_data`` slice into monthly contracts + reference DataFrame."""
    tz = df.index.tz
    tz_name = str(tz)
    non_null_obs = df["observed"].dropna()
    meter_points: list[MeterPoint] = []
    for idx, (ts, val) in enumerate(non_null_obs.items()):
        if idx + 1 < len(non_null_obs):
            end_ts = non_null_obs.index[idx + 1].to_pydatetime()
        else:
            next_m = ts + pd.DateOffset(months=1)
            end_ts = next_m.to_pydatetime()
        meter_points.append(
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                end_timestamp=end_ts,
                value=float(val) if float(val) >= 0.0 else None,
            )
        )

    monthly_temp = df["temperature"].resample("MS").mean()
    weather_points = tuple(
        WeatherPoint(
            timestamp=ts.to_pydatetime(),
            temperature_c=(fahrenheit_to_celsius(float(temp_f)) if pd.notna(temp_f) else None),
        )
        for ts, temp_f in monthly_temp.items()
    )
    missing_t = sum(1 for wp in weather_points if wp.temperature_c is None)
    start_d = monthly_temp.index.min().date()
    end_d = (monthly_temp.index.max() + pd.DateOffset(months=1)).date()

    # Construct the exact aligned daily-indexed reference DataFrame using monthly temperatures
    first_date = non_null_obs.index[0].date()
    last_end_date = (non_null_obs.index[-1] + pd.DateOffset(months=1)).date()
    daily_idx = pd.date_range(
        start=pd.Timestamp(first_date.year, first_date.month, first_date.day, tz=tz),
        end=pd.Timestamp(last_end_date.year, last_end_date.month, last_end_date.day, tz=tz)
        - pd.Timedelta(days=1),
        freq="D",
        tz=tz,
        ambiguous=True,
        nonexistent="shift_forward",
    )
    obs_map = {ts.date(): float(v) for ts, v in non_null_obs.items()}
    t_map = {
        (wp.timestamp.astimezone(tz).year, wp.timestamp.astimezone(tz).month): (
            celsius_to_fahrenheit(wp.temperature_c)
        )
        for wp in weather_points
        if wp.temperature_c is not None
    }
    ref_df = pd.DataFrame(
        {
            "observed": [obs_map.get(ts.date(), np.nan) for ts in daily_idx],
            "temperature": [t_map.get((ts.year, ts.month), np.nan) for ts in daily_idx],
        },
        index=daily_idx,
        dtype="float64",
    )

    meter = MeterSeries(
        series_id=series_id,
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.MONTHLY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=tuple(meter_points),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-{series_id}",
        granularity=Granularity.MONTHLY,
        station=_station(),
        start_date=start_d,
        end_date=end_d,
        points=weather_points,
        missing_temperature_count=missing_t,
        missing_temperature_pct=(missing_t / len(weather_points)) * 100.0,
    )
    return meter, weather, ref_df


def _slice_365_days(df: pd.DataFrame) -> pd.DataFrame:
    start = df.index.min()
    end = start + pd.Timedelta(days=365)
    return df[(df.index >= start) & (df.index < end)].copy()


def _assert_parity_with_direct_opendsm(
    *,
    fit_out_result: object,
    savings_out_result: object,
    ref_model: object,
    ref_pred_df: pd.DataFrame,
    ref_freq: object,
    granularity: Granularity,
) -> None:
    runtime = load_opendsm_runtime()
    rm = runtime.ReportingMetrics(
        baseline_metrics=ref_model.baseline_metrics,  # type: ignore[attr-defined]
        reporting_df=ref_pred_df,
        data_frequency=ref_freq,
        confidence_level=0.90,
        t_tail=2,
    )
    bm = ref_model.baseline_metrics  # type: ignore[attr-defined]
    ref_cv_rmse = float(bm.cvrmse_adj) * 100.0
    ref_nmbe = float(bm.nmbe) * 100.0
    ref_r2_raw = float(bm.r_squared)
    ref_r2 = 0.0 if not math.isfinite(ref_r2_raw) else ref_r2_raw
    ref_n = int(bm.n)

    ref_cf = float(rm.predicted_sum)
    ref_act = float(rm.observed_sum)
    ref_sav = float(rm.savings)
    ref_sav_pct = (ref_sav / ref_cf) * 100.0
    ref_unc = abs(float(rm.total_savings_uncertainty))
    ref_unc_pct = (ref_unc / abs(ref_cf)) * 100.0
    ref_sig = abs(ref_sav) > ref_unc

    max_cv, max_nmbe = (15.0, 5.0) if granularity == Granularity.MONTHLY else (25.0, 10.0)
    ref_pass = ref_cv_rmse <= max_cv and abs(ref_nmbe) <= max_nmbe

    assert fit_out_result.cv_rmse == pytest.approx(ref_cv_rmse, abs=TOL)  # type: ignore[attr-defined]
    assert fit_out_result.nmbe == pytest.approx(ref_nmbe, abs=TOL)  # type: ignore[attr-defined]
    assert fit_out_result.r_squared == pytest.approx(ref_r2, abs=TOL)  # type: ignore[attr-defined]
    assert fit_out_result.n_observations == ref_n  # type: ignore[attr-defined]
    assert fit_out_result.passes_ashrae_g14 == ref_pass  # type: ignore[attr-defined]

    assert savings_out_result.counterfactual_kwh == pytest.approx(ref_cf, abs=TOL)  # type: ignore[attr-defined]
    assert savings_out_result.actual_kwh == pytest.approx(ref_act, abs=TOL)  # type: ignore[attr-defined]
    assert savings_out_result.avoided_kwh == pytest.approx(ref_sav, abs=TOL)  # type: ignore[attr-defined]
    assert savings_out_result.savings_pct == pytest.approx(ref_sav_pct, abs=TOL)  # type: ignore[attr-defined]
    assert savings_out_result.uncertainty_pct == pytest.approx(ref_unc_pct, abs=TOL)  # type: ignore[attr-defined]
    assert savings_out_result.statistically_significant == ref_sig  # type: ignore[attr-defined]


def test_daily_treatment_data_parity() -> None:
    runtime = load_opendsm_runtime()
    from opendsm.common.test_data import load_test_data  # type: ignore[import-untyped]

    df_base_all, df_rep_all = load_test_data("daily_treatment_data")
    meter_id = _select_valid_meter_id(df_base_all, df_rep_all)
    df_base = _slice_365_days(df_base_all.loc[meter_id])
    df_rep = df_rep_all.loc[meter_id].copy()

    # Ensure strictly non-negative observed values for contract MeterPoint validation
    # (negative values would represent net export, outside V1 non-solar contract).
    assert (df_base["observed"].dropna() >= 0).all()
    assert (df_rep["observed"].dropna() >= 0).all()

    base_meter, base_weather, ref_base_df = _df_to_daily_contracts(
        df_base, site_id=str(meter_id), series_id=f"{meter_id}-base"
    )
    rep_meter, rep_weather, ref_rep_df = _df_to_daily_contracts(
        df_rep, site_id=str(meter_id), series_id=f"{meter_id}-rep"
    )
    base_start: date = df_base.index.min().date()
    base_end: date = df_base.index.max().date()

    # Engine path
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=base_meter,
            weather_series=base_weather,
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

    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rep_meter,
            post_weather_series=rep_weather,
        )
    )
    assert sav_out.status == ToolStatus.OK, sav_out.error_message
    assert sav_out.savings is not None

    # Direct OpenDSM reference path
    bd = runtime.DailyBaselineData(ref_base_df, is_electricity_data=True)
    ref_model = runtime.DailyModel().fit(bd, ignore_disqualification=False)
    rd = runtime.DailyReportingData(ref_rep_df, is_electricity_data=True)
    ref_pred = ref_model.predict(rd, ignore_disqualification=False)

    _assert_parity_with_direct_opendsm(
        fit_out_result=eval_out.fit_result,
        savings_out_result=sav_out.savings,
        ref_model=ref_model,
        ref_pred_df=ref_pred,
        ref_freq=runtime.ModelChoice.DAILY,
        granularity=Granularity.DAILY,
    )


def test_monthly_treatment_data_parity() -> None:
    runtime = load_opendsm_runtime()
    from opendsm.common.test_data import load_test_data

    df_base_all, df_rep_all = load_test_data("monthly_treatment_data")
    meter_id = _select_valid_meter_id(df_base_all, df_rep_all)
    df_base = _slice_365_days(df_base_all.loc[meter_id])
    df_rep = df_rep_all.loc[meter_id].copy()

    base_meter, base_weather, ref_base_df = _df_to_monthly_contracts(
        df_base, site_id=str(meter_id), series_id=f"{meter_id}-m-base"
    )
    rep_meter, rep_weather, ref_rep_df = _df_to_monthly_contracts(
        df_rep, site_id=str(meter_id), series_id=f"{meter_id}-m-rep"
    )
    base_start: date = base_meter.points[0].timestamp.astimezone(df_base.index.tz).date()
    assert base_meter.points[-1].end_timestamp is not None
    base_end: date = base_meter.points[-1].end_timestamp.astimezone(df_base.index.tz).date()

    # Engine path
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=base_meter,
            weather_series=base_weather,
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
            post_meter_series=rep_meter,
            post_weather_series=rep_weather,
        )
    )
    assert sav_out.status == ToolStatus.OK, sav_out.error_message
    assert sav_out.savings is not None

    # Direct OpenDSM reference path
    bbd = runtime.BillingBaselineData(ref_base_df, is_electricity_data=True)
    ref_model = runtime.BillingModel().fit(bbd, ignore_disqualification=False)
    brd = runtime.BillingReportingData(ref_rep_df, is_electricity_data=True)
    ref_pred = ref_model.predict(brd, ignore_disqualification=False)

    _assert_parity_with_direct_opendsm(
        fit_out_result=eval_out.fit_result,
        savings_out_result=sav_out.savings,
        ref_model=ref_model,
        ref_pred_df=ref_pred,
        ref_freq=runtime.ModelChoice.BILLING,
        granularity=Granularity.MONTHLY,
    )
