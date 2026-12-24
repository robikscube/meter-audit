"""V2 tests for Section 8 fail-closed guardrail and PELT NRE detection."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DetectNreInput,
    DetectNreOutput,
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
from modules.mv_engine import calculate_savings, detect_nre, fit_baseline
from modules.mv_engine._data_prep import fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime
from modules.mv_engine.nre import _robust_residual_scale

REPO_ROOT = Path(__file__).resolve().parents[3]
SYRACUSE_BEFORE_CSV = (
    REPO_ROOT / "evals" / "datasets" / "cache" / "syracuse" / "daily_341_1_before.csv"
)
BDG2_DIR = REPO_ROOT / "evals" / "datasets" / "cache" / "bdg2"


def _load_syracuse_daily(
    csv_path: Path,
    *,
    tz_name: str = "America/New_York",
) -> tuple[MeterSeries, WeatherSeries]:
    tz = ZoneInfo(tz_name)
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    dates = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
            ts = datetime(d.year, d.month, d.day, tzinfo=tz)
            dates.append(d)
            raw_val = row["hvac_kwh"].strip()
            raw_temp = row["outdoor_temp_c"].strip()
            m_pts.append(MeterPoint(timestamp=ts, value=float(raw_val) if raw_val else None))
            w_pts.append(
                WeatherPoint(timestamp=ts, temperature_c=float(raw_temp) if raw_temp else None)
            )
    missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
    station = WeatherStationMetadata(
        provider="nasa_power",
        station_id="SYR-FIGSHARE-27155988",
        latitude=43.0392,
        longitude=-76.1351,
        attribution=(
            "Syracuse University Dormitory Retrofit Dataset (doi:10.1038/s41597-025-05166-7)"
        ),
    )
    meter = MeterSeries(
        series_id="syracuse-341-1-before",
        site_id="syracuse-341-1",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id="w-syracuse-341-1-before",
        granularity=Granularity.DAILY,
        station=station,
        start_date=dates[0],
        end_date=dates[-1],
        points=tuple(w_pts),
        missing_temperature_count=missing_t,
        missing_temperature_pct=(missing_t / len(w_pts)) * 100.0,
    )
    return meter, weather


def _load_bdg2_daily(
    building_id: str,
    year: int,
    *,
    tz_name: str,
) -> tuple[MeterSeries, WeatherSeries]:
    csv_path = BDG2_DIR / f"daily_{building_id}_{year}.csv"
    tz = ZoneInfo(tz_name)
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    dates = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
            ts = datetime(d.year, d.month, d.day, tzinfo=tz)
            dates.append(d)
            raw_val = row["kwh"].strip()
            raw_temp = row["outdoor_temp_c"].strip()
            m_pts.append(MeterPoint(timestamp=ts, value=float(raw_val) if raw_val else None))
            w_pts.append(
                WeatherPoint(timestamp=ts, temperature_c=float(raw_temp) if raw_temp else None)
            )
    missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
    station = WeatherStationMetadata(
        provider="nasa_power",
        station_id=f"BDG2-{building_id}",
        latitude=39.0,
        longitude=-77.0,
        attribution="Building Data Genome Project 2 (doi:10.5281/zenodo.3887305)",
    )
    meter = MeterSeries(
        series_id=f"{building_id}-{year}",
        site_id=building_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-{building_id}-{year}",
        granularity=Granularity.DAILY,
        station=station,
        start_date=dates[0],
        end_date=dates[-1],
        points=tuple(w_pts),
        missing_temperature_count=missing_t,
        missing_temperature_pct=(missing_t / len(w_pts)) * 100.0,
    )
    return meter, weather


def _load_il_daily_sample() -> tuple[MeterSeries, WeatherSeries, MeterSeries, WeatherSeries]:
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
                site_id="il-sample",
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


def test_syracuse_real_dataset_fails_closed_with_actionable_diagnostics() -> None:
    assert SYRACUSE_BEFORE_CSV.exists(), f"Missing cached Syracuse CSV: {SYRACUSE_BEFORE_CSV}"
    meter, weather = _load_syracuse_daily(SYRACUSE_BEFORE_CSV)
    tz = ZoneInfo("America/New_York")
    out = fit_baseline(
        FitBaselineInput(
            meter_series=meter,
            weather_series=weather,
            baseline_start=meter.points[0].timestamp.astimezone(tz).date(),
            baseline_end=meter.points[-1].timestamp.astimezone(tz).date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.baseline_model is None
    assert out.error_message is not None
    # Verify actionable V2 diagnostics are emitted
    msg = out.error_message
    assert "294" in msg
    assert "329" in msg
    assert "2022-07" in msg
    assert "2021-08-02 to 2021-08-13" in msg
    assert "2022-06-04 to 2022-06-14" in msg
    assert "No counterfactual or savings estimates can be emitted" in msg


def test_calculate_savings_and_detect_nre_fail_closed_on_disqualified_artifact() -> None:
    bm, bw, rm, rw = _load_il_daily_sample()
    tz = ZoneInfo("America/Chicago")
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bw.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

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
    disqualified_artifact = fit_out.baseline_model.model_copy(
        update={"training_sufficiency": failed_suff}
    )

    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=disqualified_artifact.baseline_model_id,
            baseline_model=disqualified_artifact,
            post_meter_series=rm,
            post_weather_series=rw,
            rate_per_kwh=0.15,
            emission_region_code="US",
        )
    )
    assert sav_out.status == ToolStatus.INSUFFICIENT_DATA
    assert sav_out.savings is None
    assert sav_out.error_message is not None
    assert "Add July 2022 readings" in sav_out.error_message

    nre_out = detect_nre(
        DetectNreInput(
            baseline_model_id=disqualified_artifact.baseline_model_id,
            baseline_model=disqualified_artifact,
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    assert nre_out.status == ToolStatus.INSUFFICIENT_DATA
    assert nre_out.nre_result is None


@pytest.mark.parametrize("method", ["pelt_l2", "pelt_l1", "pelt_rbf"])
def test_bdg2_rat_office_adele_detects_real_nre_non_destructively(
    method: Literal["pelt_l2", "pelt_l1", "pelt_rbf"],
) -> None:
    bm, bw = _load_bdg2_daily("Rat_office_Adele", 2016, tz_name="US/Eastern")
    rm, rw = _load_bdg2_daily("Rat_office_Adele", 2017, tz_name="US/Eastern")
    tz = ZoneInfo("US/Eastern")

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bm.points[-1].timestamp.astimezone(tz).date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    sav_before = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    assert sav_before.status == ToolStatus.OK and sav_before.savings is not None

    nre_out = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            method=method,
        )
    )
    assert nre_out.status == ToolStatus.OK, nre_out.error_message
    assert nre_out.nre_result is not None
    assert DetectNreOutput.model_validate_json(nre_out.model_dump_json()) == nre_out
    assert nre_out.nre_result.nre_detected is True
    assert len(nre_out.nre_result.change_points) >= 1
    assert any(cp.severity in {"moderate", "high"} for cp in nre_out.nre_result.change_points)

    # Confirm NRE screening never modifies verified opendsm savings
    sav_after = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
        )
    )
    assert sav_after.status == ToolStatus.OK and sav_after.savings is not None
    assert sav_after.savings.avoided_kwh == sav_before.savings.avoided_kwh
    assert sav_after.savings.counterfactual_kwh == sav_before.savings.counterfactual_kwh


@pytest.mark.parametrize(
    ("building_id", "tz_name"),
    [
        ("Fox_office_Clayton", "US/Mountain"),
        ("Peacock_office_Effie", "US/Eastern"),
        ("Robin_office_Gayle", "Europe/London"),
    ],
)
def test_bdg2_stationary_controls_have_no_high_severity_nre(
    building_id: str,
    tz_name: str,
) -> None:
    bm, bw = _load_bdg2_daily(building_id, 2016, tz_name=tz_name)
    rm, rw = _load_bdg2_daily(building_id, 2017, tz_name=tz_name)
    tz = ZoneInfo(tz_name)

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bm.points[-1].timestamp.astimezone(tz).date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    nre_out = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            method="pelt_l2",
            penalty_multiplier=3.0,
        )
    )
    assert nre_out.status == ToolStatus.OK, nre_out.error_message
    assert nre_out.nre_result is not None
    # Stationary controls should not produce high-severity non-holiday regime shifts
    # (note: Robin_office_Gayle has a genuine 14-day year-end holiday dip starting Dec 18).
    high_non_holiday_cps = [
        cp
        for cp in nre_out.nre_result.change_points
        if cp.severity == "high"
        and not (cp.change_date.month == 12 and cp.change_date.day >= 15)
    ]
    assert len(high_non_holiday_cps) == 0, (
        f"Unexpected high-severity NRE on {building_id}: {nre_out.nre_result}"
    )


def test_nre_handles_short_series_and_mad_zero_fallback() -> None:
    bm, bw, rm, rw = _load_il_daily_sample()
    tz = ZoneInfo("America/Chicago")
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bw.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    # Short reporting window (< 2 * min_segment_size)
    nre_short = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            min_segment_size=500,
        )
    )
    assert nre_short.status == ToolStatus.OK
    assert nre_short.nre_result is not None
    assert nre_short.nre_result.nre_detected is False
    assert nre_short.nre_result.change_points == ()

    # Unit check on MAD == 0 fallback to baseline RMSE
    class _DummyMetrics:
        cvrmse_adj = 0.12
        observed_mean = 100.0

    class _DummyModel:
        baseline_metrics = _DummyMetrics()

    const_residuals = np.zeros(30, dtype=float)
    pred = np.full(30, 100.0, dtype=float)
    assert _robust_residual_scale(const_residuals, pred, _DummyModel()) == pytest.approx(12.0)

    # When both MAD == 0 and no baseline metrics, returns 0.0 safely
    assert _robust_residual_scale(const_residuals, pred, object()) == 0.0
