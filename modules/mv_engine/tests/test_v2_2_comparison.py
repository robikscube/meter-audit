"""Gate 2.2 unit & parity tests for ``predict_counterfactual_points`` and partial-Post periods."""

from __future__ import annotations

from datetime import UTC, date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyTempPoint,
    EnergyUnit,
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
    fit_baseline,
    predict_counterfactual_points,
)
from modules.mv_engine import engine as mv_engine_mod
from modules.mv_engine._data_prep import celsius_to_fahrenheit, fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime

TOL = 1e-6


def _station(station_id: str = "OPENDSM-SAMPLE-IL") -> WeatherStationMetadata:
    return WeatherStationMetadata(
        provider="nasa_power",
        station_id=station_id,
        latitude=41.8781,
        longitude=-87.6298,
        elevation_m=181.0,
        distance_km=0.0,
        attribution="OpenDSM bundled sample fixture (Apache-2.0)",
    )


def _daily_il_sample() -> tuple[
    MeterSeries, WeatherSeries, MeterSeries, WeatherSeries, pd.DataFrame, pd.DataFrame
]:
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
    base_m = meter[(meter.index >= bs - pd.Timedelta(days=365)) & (meter.index < bs)]
    rep_m = meter[meter.index >= be]

    def _pack(m_df: pd.DataFrame, sid: str) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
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
        ms = MeterSeries(
            series_id=sid,
            site_id="v2-2-daily-sample",
            fuel_type=FuelType.ELECTRICITY,
            granularity=Granularity.DAILY,
            unit=EnergyUnit.KWH,
            source_timezone="America/Chicago",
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

    bm, bw, ref_base = _pack(base_m, "daily-base")
    rm, rw, ref_rep = _pack(rep_m, "daily-rep")
    return bm, bw, rm, rw, ref_base, ref_rep


def _slice_series(
    meter: MeterSeries,
    weather: WeatherSeries,
    n_points: int,
    suffix: str,
) -> tuple[MeterSeries, WeatherSeries]:
    m_pts = meter.points[:n_points]
    w_pts = weather.points[:n_points]
    missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
    last_date = w_pts[-1].timestamp.astimezone(ZoneInfo(meter.source_timezone)).date()
    return (
        meter.model_copy(update={"series_id": f"{meter.series_id}-{suffix}", "points": m_pts}),
        weather.model_copy(
            update={
                "weather_series_id": f"{weather.weather_series_id}-{suffix}",
                "end_date": last_date + timedelta(days=1),
                "points": w_pts,
                "missing_temperature_count": missing_t,
                "missing_temperature_pct": (missing_t / len(w_pts)) * 100.0,
            }
        ),
    )


def _billing_il_sample() -> tuple[
    MeterSeries, WeatherSeries, MeterSeries, WeatherSeries, pd.DataFrame, pd.DataFrame
]:
    load_opendsm_runtime()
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
        if valid.index[-1] == m_df.index[-1]:
            period_ends = list(valid.index[1:]) + [m_df.index[-1] + pd.DateOffset(days=30)]
        else:
            period_ends = list(valid.index[1:]) + [m_df.index[-1]]

        m_pts = tuple(
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                end_timestamp=end_ts.to_pydatetime(),
                value=float(val),
            )
            for (ts, val), end_ts in zip(valid.items(), period_ends, strict=True)
        )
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
            site_id="v2-2-billing-sample",
            fuel_type=FuelType.ELECTRICITY,
            granularity=Granularity.MONTHLY,
            unit=EnergyUnit.KWH,
            source_timezone="America/Chicago",
            points=m_pts,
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

    bm, bw, ref_base = _pack_billing(base_m, "bill-base")
    rm, rw, ref_rep = _pack_billing(rep_m, "bill-rep")
    return bm, bw, rm, rw, ref_base, ref_rep


def _hourly_pair(
    *,
    start_year: int,
    n_days: int,
    scale: float = 1.0,
    seed: int = 11,
) -> tuple[MeterSeries, WeatherSeries, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    tz_name = "America/Toronto"
    tz = ZoneInfo(tz_name)
    start_local = pd.Timestamp(year=start_year, month=1, day=1, hour=0, tz=tz)
    end_local = start_local + pd.Timedelta(days=n_days) - pd.Timedelta(hours=1)
    idx_utc = pd.date_range(
        start=start_local.tz_convert("UTC"),
        end=end_local.tz_convert("UTC"),
        freq="h",
        tz="UTC",
    )
    idx_local = idx_utc.tz_convert(tz)
    hrs = np.arange(len(idx_local), dtype=float)
    temp_c = (
        4.0
        - 19.0 * np.cos(2.0 * np.pi * hrs / (365.0 * 24.0))
        + 4.5 * np.sin(2.0 * np.pi * hrs / 24.0)
    )
    occ = (
        (idx_local.hour.to_numpy() >= 8)
        & (idx_local.hour.to_numpy() < 18)
        & (idx_local.dayofweek.to_numpy() < 5)
    ).astype(float)
    load = (
        12.0
        + 7.0 * occ
        + 0.55 * np.maximum(18.0 - temp_c, 0.0)
        + 0.60 * np.maximum(temp_c - 18.0, 0.0)
        + rng.normal(0.0, 0.5, len(idx_local))
    )
    load = np.maximum(load * scale, 0.5)

    m_pts = tuple(
        MeterPoint(timestamp=ts.to_pydatetime(), value=float(v))
        for ts, v in zip(idx_utc, load, strict=True)
    )
    w_pts = tuple(
        WeatherPoint(timestamp=ts.to_pydatetime(), temperature_c=float(t))
        for ts, t in zip(idx_utc, temp_c, strict=True)
    )
    meter = MeterSeries(
        series_id=f"hourly-{start_year}",
        site_id="v2-2-hourly",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=m_pts,
    )
    weather = WeatherSeries(
        weather_series_id=f"w-hourly-{start_year}",
        granularity=Granularity.HOURLY,
        station=_station("ECCC-TORONTO-V22"),
        start_date=date(start_year, 1, 1),
        end_date=date(start_year, 1, 1) + timedelta(days=n_days),
        points=w_pts,
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    ref_df = pd.DataFrame(
        {
            "observed": load,
            "temperature": np.array([celsius_to_fahrenheit(float(t)) for t in temp_c]),
        },
        index=idx_local,
        dtype="float64",
    )
    return meter, weather, ref_df


def _assert_points_match_pred_df(
    points: tuple[EnergyTempPoint, ...],
    pred_df: pd.DataFrame,
) -> None:
    assert len(points) == len(pred_df)
    expected_items = sorted(
        (
            (
                pd.Timestamp(ts).tz_convert(UTC).to_pydatetime(),
                float(obs) if np.isfinite(obs) else None,
                fahrenheit_to_celsius(float(temp)) if np.isfinite(temp) else None,
                float(pred) if np.isfinite(pred) else None,
            )
            for ts, obs, temp, pred in zip(
                pred_df.index,
                pred_df["observed"].to_numpy(),
                pred_df["temperature"].to_numpy(),
                pred_df["predicted"].to_numpy(),
                strict=True,
            )
        ),
        key=lambda row: row[0],
    )

    for idx, (pt, (exp_ts, exp_obs, exp_temp, exp_pred)) in enumerate(
        zip(points, expected_items, strict=True)
    ):
        assert pt.period == "post"
        assert pt.timestamp.tzinfo is not None
        assert pt.timestamp.utcoffset() == timedelta(0)
        assert pt.timestamp == exp_ts
        if idx > 0:
            assert pt.timestamp > points[idx - 1].timestamp
        if exp_obs is None:
            assert pt.observed_value is None
        else:
            assert pt.observed_value == pytest.approx(exp_obs, abs=TOL)
        if exp_temp is None:
            assert pt.temperature_c is None
        else:
            assert pt.temperature_c == pytest.approx(exp_temp, abs=TOL)
        if exp_pred is None:
            assert pt.counterfactual_value is None
        else:
            assert pt.counterfactual_value == pytest.approx(exp_pred, abs=TOL)


def test_predict_counterfactual_points_daily_parity_and_json_roundtrip() -> None:
    runtime = load_opendsm_runtime()
    bm, bw, rm, rw, ref_base, ref_rep = _daily_il_sample()
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=ref_base.index.min().date(),
            baseline_end=ref_base.index.max().date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    points = predict_counterfactual_points(fit_out.baseline_model, rm, rw)

    ref_model = runtime.DailyModel().fit(
        runtime.DailyBaselineData(ref_base, is_electricity_data=True),
        ignore_disqualification=False,
    )
    ref_pred = ref_model.predict(
        runtime.DailyReportingData(ref_rep, is_electricity_data=True),
        ignore_disqualification=False,
    )
    _assert_points_match_pred_df(points, ref_pred)

    # JSON round-trip preserves exact fields and UTC timestamps
    roundtripped = tuple(EnergyTempPoint.model_validate_json(pt.model_dump_json()) for pt in points)
    assert roundtripped == points


def test_predict_counterfactual_points_billing_parity_and_partial_periods() -> None:
    runtime = load_opendsm_runtime()
    bm, bw, rm, rw, ref_base, ref_rep = _billing_il_sample()
    tz = ZoneInfo("America/Chicago")
    assert bm.points[-1].end_timestamp is not None
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bm.points[-1].end_timestamp.astimezone(tz).date(),
            model_type=ModelType.CALTRACK_BILLING,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None
    artifact = fit_out.baseline_model

    ref_model = runtime.BillingModel().fit(
        runtime.BillingBaselineData(ref_base, is_electricity_data=True),
        ignore_disqualification=False,
    )
    ref_pred_full = ref_model.predict(
        runtime.BillingReportingData(ref_rep, is_electricity_data=True),
        ignore_disqualification=False,
    )
    full_points = predict_counterfactual_points(artifact, rm, rw)
    _assert_points_match_pred_df(full_points, ref_pred_full)

    # Partial 3-month and 6-month billing reporting periods
    unc_by_months: dict[int, float] = {}
    cf_by_months: dict[int, float] = {}
    for n_bills in (3, 6, 12):
        sub_m = rm.model_copy(
            update={"series_id": f"{rm.series_id}-{n_bills}m", "points": rm.points[:n_bills]}
        )
        pts = predict_counterfactual_points(artifact, sub_m, rw)
        assert len(pts) > 0
        sav_out = calculate_savings(
            CalculateSavingsInput(
                baseline_model_id=artifact.baseline_model_id,
                baseline_model=artifact,
                post_meter_series=sub_m,
                post_weather_series=rw,
            )
        )
        assert sav_out.status == ToolStatus.OK and sav_out.savings is not None
        cf_sum = sum(pt.counterfactual_value for pt in pts if pt.counterfactual_value is not None)
        obs_sum = sum(pt.observed_value for pt in pts if pt.observed_value is not None)
        assert cf_sum == pytest.approx(sav_out.savings.counterfactual_kwh, abs=TOL)
        assert obs_sum == pytest.approx(sav_out.savings.actual_kwh, abs=TOL)
        unc_by_months[n_bills] = sav_out.savings.uncertainty_pct
        cf_by_months[n_bills] = sav_out.savings.counterfactual_kwh

    # Partial periods are NOT extrapolated to 12 months and carry higher relative uncertainty
    assert cf_by_months[3] < cf_by_months[6] < cf_by_months[12]
    assert unc_by_months[3] > unc_by_months[6] > unc_by_months[12]


def test_predict_counterfactual_points_hourly_parity() -> None:
    runtime = load_opendsm_runtime()
    bm, bw, ref_base = _hourly_pair(start_year=2023, n_days=365, scale=1.0, seed=7)
    rm, rw, ref_rep = _hourly_pair(start_year=2024, n_days=90, scale=0.88, seed=8)

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2024, 1, 1),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    points = predict_counterfactual_points(fit_out.baseline_model, rm, rw)

    ref_model = runtime.HourlyModel(settings=runtime.HourlyNonSolarSettings()).fit(
        runtime.HourlyBaselineData(ref_base, is_electricity_data=True),
        ignore_disqualification=False,
    )
    ref_pred = ref_model.predict(
        runtime.HourlyReportingData(ref_rep, is_electricity_data=True),
        ignore_disqualification=False,
    )
    _assert_points_match_pred_df(points, ref_pred)


def test_partial_post_daily_3m_6m_no_extrapolation_and_parity() -> None:
    bm, bw, rm, rw, ref_base, _ = _daily_il_sample()
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=ref_base.index.min().date(),
            baseline_end=ref_base.index.max().date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None
    artifact = fit_out.baseline_model

    unc_by_days: dict[int, float] = {}
    cf_by_days: dict[int, float] = {}
    for days in (90, 180, 365):
        sub_m, sub_w = _slice_series(rm, rw, days, f"{days}d")
        sav_out = calculate_savings(
            CalculateSavingsInput(
                baseline_model_id=artifact.baseline_model_id,
                baseline_model=artifact,
                post_meter_series=sub_m,
                post_weather_series=sub_w,
            )
        )
        assert sav_out.status == ToolStatus.OK, sav_out.error_message
        assert sav_out.savings is not None

        pts = predict_counterfactual_points(artifact, sub_m, sub_w)
        assert len(pts) == days
        cf_sum = sum(pt.counterfactual_value for pt in pts if pt.counterfactual_value is not None)
        obs_sum = sum(pt.observed_value for pt in pts if pt.observed_value is not None)
        assert cf_sum == pytest.approx(sav_out.savings.counterfactual_kwh, abs=TOL)
        assert obs_sum == pytest.approx(sav_out.savings.actual_kwh, abs=TOL)
        unc_by_days[days] = sav_out.savings.uncertainty_pct
        cf_by_days[days] = sav_out.savings.counterfactual_kwh

    assert cf_by_days[90] < cf_by_days[180] < cf_by_days[365]
    assert unc_by_days[90] > unc_by_days[180] > unc_by_days[365]


def test_predict_counterfactual_points_fail_closed_guardrails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bm, bw, rm, rw, ref_base, _ = _daily_il_sample()
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=ref_base.index.min().date(),
            baseline_end=ref_base.index.max().date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None
    artifact = fit_out.baseline_model

    # 1. Failed baseline training sufficiency
    failed_suff = DataSufficiencyReport(
        status=DataSufficiencyStatus.FAIL,
        passed=False,
        min_required_days=329,
        observed_days=294,
        missing_interval_count=23,
        missing_interval_pct=7.26,
        reasons=("Insufficient baseline days (294 < 329).",),
        missing_calendar_months=("2022-07",),
        remediation_guidance="Add July 2022 readings to qualify.",
    )
    bad_artifact = artifact.model_copy(update={"training_sufficiency": failed_suff})
    with pytest.raises(ValueError, match="failed training sufficiency"):
        predict_counterfactual_points(bad_artifact, rm, rw)

    # 2. Passed flag True but status FAIL (defensive guardrail)
    inconsistent_suff = failed_suff.model_copy(update={"passed": True})
    inconsistent_artifact = artifact.model_copy(update={"training_sufficiency": inconsistent_suff})
    with pytest.raises(ValueError, match="failed training sufficiency"):
        predict_counterfactual_points(inconsistent_artifact, rm, rw)

    # 3. Meter granularity mismatch
    wrong_gran_meter = rm.model_copy(update={"granularity": Granularity.HOURLY})
    with pytest.raises(ValueError, match="post_meter_series granularity"):
        predict_counterfactual_points(artifact, wrong_gran_meter, rw)

    # 4. Weather granularity mismatch
    wrong_gran_weather = rw.model_copy(update={"granularity": Granularity.HOURLY})
    with pytest.raises(ValueError, match="post_weather_series granularity"):
        predict_counterfactual_points(artifact, rm, wrong_gran_weather)

    # 5. Fuel type mismatch
    wrong_fuel = rm.model_copy(update={"fuel_type": FuelType.NATURAL_GAS})
    with pytest.raises(ValueError, match="fuel_type"):
        predict_counterfactual_points(artifact, wrong_fuel, rw)

    # 6. Unit mismatch
    wrong_unit = rm.model_copy(update={"unit": EnergyUnit.MWH})
    with pytest.raises(ValueError, match="unit"):
        predict_counterfactual_points(artifact, wrong_unit, rw)

    # 7. TMY weather rejected
    tmy_weather = rw.model_copy(update={"is_tmy": True})
    with pytest.raises(ValueError, match="is_tmy"):
        predict_counterfactual_points(artifact, rm, tmy_weather)

    # 8. Non-empty reporting_data.disqualification raises ValueError
    class _FakeWarning:
        qualified_name = "eemeter.test.disqualified_reporting_data"
        description = "Simulated reporting disqualification."

    class _FakeReportingData:
        disqualification = [_FakeWarning()]

    def _fake_build_reporting_data(*args: Any, **kwargs: Any) -> tuple[Any, Any]:
        return _FakeReportingData(), None

    monkeypatch.setattr(mv_engine_mod, "_build_reporting_data", _fake_build_reporting_data)
    with pytest.raises(ValueError, match="disqualified_reporting_data"):
        predict_counterfactual_points(artifact, rm, rw)
