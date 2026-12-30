"""Gate 2.7 unit & integration tests for compliance profiles, MDS triage, and LBNL Rule 1 NRE."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    DetectNreInput,
    EnergyUnit,
    EvaluateFitInput,
    EvaluateFitOutput,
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
    HOURLY_AUTOCORR_CAVEAT,
    apply_lbnl_rule_1_filter,
    build_mds_triage,
    compute_annex_b_fsu,
    compute_annex_b_mds,
    compute_daily_aggregated_hourly_metrics,
    detect_nre,
    evaluate_fit,
    evaluate_program_compliance,
    fit_baseline,
    list_program_profiles,
)
from modules.mv_engine._opendsm_compat import load_opendsm_runtime
from modules.mv_engine.tests.test_v2_1_features import _make_hourly_series
from modules.mv_engine.tests.test_v2_guardrail_and_nre import _load_bdg2_daily

REPO_ROOT = Path(__file__).resolve().parents[3]
RMV2_DIR = REPO_ROOT / "evals" / "datasets" / "cache" / "rmv2"


def _load_rmv2_daily(split: str) -> tuple[MeterSeries, WeatherSeries]:
    csv_path = RMV2_DIR / f"daily_rmv2_1_{split}.csv"
    tz = ZoneInfo("UTC")
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    dates: list[date] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
            ts = datetime(d.year, d.month, d.day, tzinfo=tz)
            dates.append(d)
            m_pts.append(MeterPoint(timestamp=ts, value=float(row["kwh"])))
            w_pts.append(WeatherPoint(timestamp=ts, temperature_c=float(row["outdoor_temp_c"])))
    station = WeatherStationMetadata(
        provider="nasa_power",
        station_id="RMV2-1-FIXTURE",
        latitude=37.8715,
        longitude=-122.2730,
        attribution="LBNL RMV2.0 commercial fixture (BSD-3-Clause)",
    )
    meter = MeterSeries(
        series_id=f"rmv2-1-{split}",
        site_id="rmv2-1",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-rmv2-1-{split}",
        granularity=Granularity.DAILY,
        station=station,
        start_date=dates[0],
        end_date=dates[-1] + timedelta(days=1),
        points=tuple(w_pts),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def _make_monthly_series(year: int = 2023) -> tuple[MeterSeries, WeatherSeries]:
    tz = ZoneInfo("America/New_York")
    temps_c = [-3.0, -1.0, 4.5, 11.0, 17.5, 22.5, 25.5, 24.5, 20.0, 13.5, 7.0, 0.5]
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    for month_idx, temp_c in enumerate(temps_c, start=1):
        start_dt = datetime(year, month_idx, 1, tzinfo=tz)
        end_dt = (
            datetime(year + 1, 1, 1, tzinfo=tz)
            if month_idx == 12
            else datetime(year, month_idx + 1, 1, tzinfo=tz)
        )
        hdd = max(18.0 - temp_c, 0.0)
        cdd = max(temp_c - 18.0, 0.0)
        kwh = 10000.0 + 420.0 * hdd + 510.0 * cdd
        m_pts.append(MeterPoint(timestamp=start_dt, end_timestamp=end_dt, value=kwh))
        w_pts.append(WeatherPoint(timestamp=start_dt, temperature_c=temp_c))
    station = WeatherStationMetadata(
        provider="nasa_power",
        station_id="SYNTH-MONTHLY",
        latitude=40.7128,
        longitude=-74.0060,
        attribution="Synthetic monthly test fixture",
    )
    meter = MeterSeries(
        series_id=f"monthly-{year}",
        site_id="monthly-site",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.MONTHLY,
        unit=EnergyUnit.KWH,
        source_timezone="America/New_York",
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-monthly-{year}",
        granularity=Granularity.MONTHLY,
        station=station,
        start_date=date(year, 1, 1),
        end_date=date(year + 1, 1, 1),
        points=tuple(w_pts),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def test_episensor_worked_example_annex_b_fsu_and_mds_parity() -> None:
    """Reproduce EpiSensor worked example: n=24, m=12, p=2, CV=4.5%, F=10.7% -> FSU=27.3%."""
    fsu_pct, t_stat = compute_annex_b_fsu(
        cv_rmse_pct=4.5,
        savings_pct=10.7,
        n_baseline=24,
        m_reporting=12,
        num_model_params=2,
        confidence_level=0.90,
        lag1_autocorr=0.0,
    )
    assert t_stat == pytest.approx(1.717144, abs=1e-4)
    assert fsu_pct == pytest.approx(27.34, abs=0.05)

    # Exact algebraic inversion recovers F_min = 10.70%.
    mds_pct, t_stat_inv = compute_annex_b_mds(
        cv_rmse_pct=4.5,
        fsu_ceiling_pct=fsu_pct,
        n_baseline=24,
        m_reporting=12,
        num_model_params=2,
        confidence_level=0.90,
        lag1_autocorr=0.0,
    )
    assert t_stat_inv == pytest.approx(t_stat, abs=1e-9)
    assert mds_pct == pytest.approx(10.7, abs=1e-6)


def test_monthly_to_daily_granularity_upgrade_projection_and_negative_rho_clamp() -> None:
    """Monthly 15% CV drops from ~12.4% to ~3.5% daily at rho=0.5; negative rho clamps n'."""
    triage_monthly = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=15.0,
        cv_rmse_autocorr_pct=15.0,
        n_baseline=12,
        n_prime_raw=12.0,
        num_model_params=2,
        annual_baseline_mwh=1000.0,
        target_savings_pct=8.0,
    )
    assert triage_monthly.mds_pct == pytest.approx(12.33, abs=0.15)
    assert triage_monthly.upgrade_assumed_rho == pytest.approx(0.5)
    assert triage_monthly.upgrade_to_daily_mds_pct == pytest.approx(3.44, abs=0.15)
    assert triage_monthly.clears_mds is False
    assert triage_monthly.mds_mwh_per_year == pytest.approx(triage_monthly.mds_pct * 10.0, abs=1e-4)

    # Negative lag-1 autocorrelation (n_prime_raw > n_baseline) must clamp n_prime_effective <= n.
    triage_neg_rho = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=13.2,
        cv_rmse_autocorr_pct=9.76,
        n_baseline=365,
        n_prime_raw=647.0,
        num_model_params=2,
        target_savings_pct=5.0,
    )
    assert triage_neg_rho.n_prime_raw == pytest.approx(647.0)
    assert triage_neg_rho.n_prime_effective == pytest.approx(365.0)
    assert triage_neg_rho.lag1_autocorr is not None and triage_neg_rho.lag1_autocorr < 0.0


def test_all_six_program_profiles_pass_and_fail_closed() -> None:
    """Verify exact binding & informational gates across all 6 North American presets."""
    assert len(list_program_profiles()) == 6

    # 1. ASHRAE 14-2023 (2024 Errata <= 0.5% binding; legacy 0.005% informational)
    mds_ashrae = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        cv_rmse_autocorr_pct=14.0,
        n_baseline=365,
        n_prime_raw=200.0,
        target_savings_pct=12.0,
    )
    v_ashrae_pass = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.35,
        r_squared=0.82,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_ashrae,
        target_savings_pct=12.0,
        iv_coverage_pct=98.0,
        excluded_data_pct=5.0,
    )
    assert v_ashrae_pass.passed is True
    assert v_ashrae_pass.failure_diagnosis == "none"
    legacy_gate = next(g for g in v_ashrae_pass.gates if g.gate_id == "nmbe_legacy_0005")
    assert legacy_gate.binding is False
    assert legacy_gate.status == "informational"

    v_ashrae_fail = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.65,
        r_squared=0.82,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_ashrae,
        target_savings_pct=12.0,
    )
    assert v_ashrae_fail.passed is False

    # 2. IESO EPP v1.2.2 (>= 90% coverage, hourly, 5% cliff, -0.5% < NMBE < +0.5%)
    mds_epp = build_mds_triage(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=14.0,
        cv_rmse_autocorr_pct=18.0,
        n_baseline=8760,
        n_prime_raw=2000.0,
        target_savings_pct=8.0,
    )
    v_epp_pass = evaluate_program_compliance(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=14.0,
        nmbe_pct=0.12,
        r_squared=0.80,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=5.0,
        mds_triage=mds_epp,
        target_savings_pct=8.0,
    )
    assert v_epp_pass.passed is True

    v_epp_fail_cov_cliff = evaluate_program_compliance(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=14.0,
        nmbe_pct=0.5,  # strict inequality fails at 0.5
        r_squared=0.80,
        n_observations=12,
        observed_days=365,
        missing_interval_pct=15.0,  # 85% coverage < 90%
        mds_triage=mds_epp,
        target_savings_pct=4.0,  # < 5% cliff
    )
    assert v_epp_fail_cov_cliff.passed is False
    assert v_epp_fail_cov_cliff.failure_diagnosis == "multiple"

    # 3. IESO XLerate v3.2 (±25% at 90% CL, >= 600 MWh/yr, Y1 <50% cliff)
    mds_xl = build_mds_triage(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        cv_rmse_autocorr_pct=12.0,
        n_baseline=365,
        n_prime_raw=220.0,
        annual_baseline_mwh=1200.0,
        target_savings_pct=15.0,
    )
    v_xl_pass = evaluate_program_compliance(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        nmbe_pct=0.1,
        r_squared=0.85,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_xl,
        target_savings_pct=15.0,
        annual_baseline_mwh=1200.0,
    )
    assert v_xl_pass.passed is True

    v_xl_fail = evaluate_program_compliance(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        nmbe_pct=0.1,
        r_squared=0.85,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_xl,
        target_savings_pct=2.0,  # fails ±25% FSU at 90% CL
        annual_baseline_mwh=450.0,  # < 600 MWh/yr
    )
    assert v_xl_fail.passed is False
    assert v_xl_fail.failure_diagnosis == "scale_or_cliff"

    # 4. Efficiency Nova Scotia P4P (hourly, R² > 0.75, CV < 20%, >= 1 GWh/yr, 10% cliff)
    mds_ens = build_mds_triage(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=16.0,
        cv_rmse_autocorr_pct=20.0,
        n_baseline=8760,
        n_prime_raw=2000.0,
        annual_baseline_mwh=1500.0,
        target_savings_pct=12.0,
    )
    v_ens_pass = evaluate_program_compliance(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=16.0,
        nmbe_pct=0.1,
        r_squared=0.82,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_ens,
        target_savings_pct=12.0,
        annual_baseline_mwh=1500.0,
    )
    assert v_ens_pass.passed is True

    v_ens_fail = evaluate_program_compliance(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=21.0,
        nmbe_pct=0.1,
        r_squared=0.68,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_ens,
        target_savings_pct=8.0,
        annual_baseline_mwh=800.0,
    )
    assert v_ens_fail.passed is False
    failed_ens_ids = {g.gate_id for g in v_ens_fail.gates if g.binding and g.status == "fail"}
    assert {
        "r_squared",
        "cv_rmse",
        "min_facility_scale_1gwh",
        "savings_cliff_10pct",
    } <= failed_ens_ids

    # 5. Hydro-Quebec SGE (monthly F >= 3*CV; daily F >= 0.5*CV)
    mds_hq_mo = build_mds_triage(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=5.0,
        cv_rmse_autocorr_pct=5.0,
        n_baseline=24,
        n_prime_raw=24.0,
        target_savings_pct=16.0,
    )
    v_hq_mo_pass = evaluate_program_compliance(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=5.0,
        nmbe_pct=0.1,
        r_squared=0.88,
        n_observations=24,
        observed_days=730,
        missing_interval_pct=0.0,
        mds_triage=mds_hq_mo,
        target_savings_pct=16.0,  # >= 3 * 5.0 = 15.0%
    )
    assert v_hq_mo_pass.passed is True

    v_hq_mo_fail = evaluate_program_compliance(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=8.0,
        nmbe_pct=0.1,
        r_squared=0.88,
        n_observations=24,
        observed_days=730,
        missing_interval_pct=0.0,
        mds_triage=build_mds_triage(
            profile_id="hq_sge_sem",
            granularity=Granularity.MONTHLY,
            cv_rmse_pct=8.0,
            cv_rmse_autocorr_pct=8.0,
            n_baseline=24,
            n_prime_raw=24.0,
            target_savings_pct=15.0,
        ),
        target_savings_pct=15.0,  # < 3 * 8.0 = 24.0%
    )
    assert v_hq_mo_fail.passed is False
    assert v_hq_mo_fail.failure_diagnosis == "insufficient_granularity"

    mds_hq_daily = build_mds_triage(
        profile_id="hq_sge_sem",
        granularity=Granularity.DAILY,
        cv_rmse_pct=14.0,
        cv_rmse_autocorr_pct=16.0,
        n_baseline=365,
        n_prime_raw=200.0,
        target_savings_pct=9.0,
    )
    v_hq_daily_pass = evaluate_program_compliance(
        profile_id="hq_sge_sem",
        granularity=Granularity.DAILY,
        cv_rmse_pct=14.0,
        nmbe_pct=0.1,
        r_squared=0.85,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=0.0,
        mds_triage=mds_hq_daily,
        target_savings_pct=9.0,  # >= 0.5 * 14.0 = 7.0%
    )
    assert v_hq_daily_pass.passed is True

    # 6. CPUC NMEC v2.1 (90-110% IV coverage, 25% NRE cap, SCE >= 100 MWh & >= 10%)
    mds_cpuc = build_mds_triage(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        cv_rmse_autocorr_pct=14.0,
        n_baseline=365,
        n_prime_raw=240.0,
        annual_baseline_mwh=250.0,
        target_savings_pct=12.0,
    )
    v_cpuc_pass = evaluate_program_compliance(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.2,
        r_squared=0.80,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_cpuc,
        target_savings_pct=12.0,
        annual_baseline_mwh=250.0,
        nre_excluded_pct=10.0,
        iv_coverage_pct=95.0,
    )
    assert v_cpuc_pass.passed is True

    v_cpuc_fail = evaluate_program_compliance(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.2,
        r_squared=0.80,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_cpuc,
        target_savings_pct=8.0,  # < 10%
        annual_baseline_mwh=80.0,  # < 100 MWh
        nre_excluded_pct=30.0,  # > 25% NRE cap
        iv_coverage_pct=82.0,  # < 90%
    )
    assert v_cpuc_fail.passed is False
    failed_cpuc = {g.gate_id for g in v_cpuc_fail.gates if g.binding and g.status == "fail"}
    assert {
        "iv_coverage",
        "nre_data_cap_25pct",
        "sce_min_scale_100mwh",
        "sce_savings_cliff_10pct",
    } <= failed_cpuc


def test_failure_diagnosis_and_routing_guidance_for_solar_and_non_weather() -> None:
    """Verify deterministic routing guidance for net-export solar and non-weather loads."""
    mds = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=34.0,
        cv_rmse_autocorr_pct=38.0,
        n_baseline=365,
        n_prime_raw=200.0,
    )
    v_non_weather = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=34.0,
        nmbe_pct=0.1,
        r_squared=0.25,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=0.0,
        mds_triage=mds,
    )
    assert v_non_weather.passed is False
    assert v_non_weather.failure_diagnosis == "non_weather_load"
    assert any("IPMVP Option B" in g for g in v_non_weather.routing_guidance)

    v_solar = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=34.0,
        nmbe_pct=0.1,
        r_squared=0.25,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=0.0,
        mds_triage=mds,
        has_net_export_solar=True,
    )
    assert v_solar.passed is False
    assert v_solar.failure_diagnosis == "multiple"
    assert any("solar" in g.lower() for g in v_solar.routing_guidance)


def test_evaluate_fit_hourly_emits_caveat_and_daily_aggregated_fsu() -> None:
    """Hourly evaluate_fit exposes cv_rmse_autocorr, n_prime, caveat, and daily-aggregated MDS."""
    meter, weather = _make_hourly_series(start_year=2023, n_days=365, seed=77)
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=meter,
            weather_series=weather,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2024, 1, 1),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            program_profile="ieso_epp_v1_2_2",
            target_savings_pct=10.0,
        )
    )
    assert eval_out.status == ToolStatus.OK and eval_out.fit_result is not None
    assert EvaluateFitOutput.model_validate_json(eval_out.model_dump_json()) == eval_out

    res = eval_out.fit_result
    assert res.passes_ashrae_g14 is True
    assert res.cv_rmse_autocorr is not None and res.cv_rmse_autocorr >= 0.0
    assert res.n_prime is not None and res.n_prime > 0.0
    assert res.mds_triage is not None
    assert res.mds_triage.hourly_autocorr_caveat == HOURLY_AUTOCORR_CAVEAT
    assert res.mds_triage.daily_aggregated_cv_rmse_pct is not None
    assert res.mds_triage.daily_aggregated_mds_pct is not None
    assert res.program_verdict is not None
    assert res.program_verdict.profile_id == "ieso_epp_v1_2_2"
    assert res.program_verdict.passed is True


def test_daily_aggregated_hourly_caps_params_to_prevent_ddof_inflation() -> None:
    """Hourly TOWT model with num_model_params=400 and n_days=365 must not inflate CV via ddof=1."""
    rng = np.random.default_rng(2027)
    idx = pd.date_range("2023-01-01", periods=365 * 24, freq="h", tz="UTC")
    # Daily load ~240 kWh/day (10 kWh/h) with ~10% daily-level residual noise.
    day_noise = np.repeat(rng.normal(0.0, 1.0, 365), 24)
    predicted = np.full(len(idx), 10.0, dtype=float)
    observed = predicted + day_noise
    hourly_df = pd.DataFrame({"observed": observed, "predicted": predicted}, index=idx)

    runtime = load_opendsm_runtime()
    hourly_bm = runtime.BaselineMetrics(df=hourly_df, num_model_params=400)

    daily_cv_pct, daily_mds_pct = compute_daily_aggregated_hourly_metrics(
        hourly_metrics=hourly_bm,
        runtime=runtime,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        num_model_params=400,
    )
    assert daily_cv_pct is not None and daily_mds_pct is not None
    # True daily CV(RMSE) is ~10%; without the DAILY_AGGREGATED_MAX_PARAMS cap, ddof=1
    # would inflate CV(RMSE) by sqrt(365) ~= 19x to ~190%.
    assert 6.0 <= daily_cv_pct <= 15.0
    assert 0.5 <= daily_mds_pct <= 10.0


def test_evaluate_fit_monthly_emits_daily_upgrade_projection() -> None:
    """Monthly evaluate_fit populates upgrade_to_daily_mds_pct at rho=0.5."""
    meter, weather = _make_monthly_series(2023)
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=meter,
            weather_series=weather,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2024, 1, 1),
            model_type=ModelType.CALTRACK_BILLING,
        )
    )
    assert fit_out.status == ToolStatus.OK and fit_out.baseline_model is not None

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            program_profile="ashrae_14_2023",
            target_savings_pct=10.0,
        )
    )
    assert eval_out.status == ToolStatus.OK and eval_out.fit_result is not None
    triage = eval_out.fit_result.mds_triage
    assert triage is not None
    assert triage.upgrade_assumed_rho == pytest.approx(0.5)
    assert triage.upgrade_to_daily_mds_pct is not None
    assert triage.upgrade_to_daily_mds_pct < triage.mds_pct
    assert triage.hourly_autocorr_caveat is None


def test_lbnl_rule_1_filter_unit_suppresses_short_and_low_slope_breaks() -> None:
    """Unit check: Rule 1 suppresses slope < 0.75 and segment < 14d while retaining true steps."""
    n = 120
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(n)]
    residuals = np.zeros(n, dtype=float)
    # Break 1 at day 10 (too short: 10d < 14d) with big jump
    residuals[10:40] = 3.0
    # Break 2 at day 40 (30d pre, 30d post) with low jump (0.5 / 2.5 = 0.20 < 0.75)
    residuals[40:70] = 3.5
    # Break 3 at day 70 (30d pre, 50d post) with steep sustained step (|diff|=3.0 -> slope 1.2)
    residuals[70:] = 0.5

    kept, summary = apply_lbnl_rule_1_filter(
        residuals=residuals,
        dates=dates,
        interior_bkps=[10, 40, 70],
        z_scale=1.0,
        granularity=Granularity.DAILY,
        slope_threshold=0.75,
        min_segment_days=14,
        proximity_k=2.5,
    )
    assert kept == [70]
    assert summary.raw_pelt_break_count == 3
    assert summary.filtered_break_count == 1
    assert summary.suppressed_break_count == 2


def test_lbnl_rule_1_suppresses_rmv2_1_noise_and_preserves_rat_office_adele() -> None:
    """Empirical check: Rule 1 suppresses noisy rmv2_1 ripples and preserves Rat_office_Adele."""
    # 1. rmv2_1 commercial fixture: noisy low-z breaks suppressed by Rule 1
    rmv_pre_m, rmv_pre_w = _load_rmv2_daily("pre")
    rmv_post_m, rmv_post_w = _load_rmv2_daily("post")
    fit_rmv = fit_baseline(
        FitBaselineInput(
            meter_series=rmv_pre_m,
            weather_series=rmv_pre_w,
            baseline_start=rmv_pre_w.start_date,
            baseline_end=rmv_pre_w.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_rmv.status == ToolStatus.OK and fit_rmv.baseline_model is not None

    nre_raw = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_rmv.baseline_model.baseline_model_id,
            baseline_model=fit_rmv.baseline_model,
            post_meter_series=rmv_post_m,
            post_weather_series=rmv_post_w,
            apply_lbnl_rule_1=False,
        )
    )
    assert nre_raw.status == ToolStatus.OK and nre_raw.nre_result is not None
    assert nre_raw.nre_result.filtered_nre_summary is not None
    assert nre_raw.nre_result.filtered_nre_summary.filter_applied is False
    raw_count = nre_raw.nre_result.filtered_nre_summary.raw_pelt_break_count
    assert raw_count > 0

    nre_filtered = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_rmv.baseline_model.baseline_model_id,
            baseline_model=fit_rmv.baseline_model,
            post_meter_series=rmv_post_m,
            post_weather_series=rmv_post_w,
            apply_lbnl_rule_1=True,
        )
    )
    assert nre_filtered.status == ToolStatus.OK and nre_filtered.nre_result is not None
    summary_rmv = nre_filtered.nre_result.filtered_nre_summary
    assert summary_rmv is not None
    assert summary_rmv.filter_applied is True
    assert summary_rmv.raw_pelt_break_count == raw_count
    assert summary_rmv.suppressed_break_count > 0
    assert summary_rmv.filtered_break_count < raw_count
    assert len(nre_filtered.nre_result.change_points) == summary_rmv.filtered_break_count

    # 2. BDG2 Rat_office_Adele: genuine major regime shifts preserved
    bm, bw = _load_bdg2_daily("Rat_office_Adele", 2016, tz_name="US/Eastern")
    rm, rw = _load_bdg2_daily("Rat_office_Adele", 2017, tz_name="US/Eastern")
    tz = ZoneInfo("US/Eastern")
    fit_adele = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=bm.points[0].timestamp.astimezone(tz).date(),
            baseline_end=bm.points[-1].timestamp.astimezone(tz).date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    assert fit_adele.status == ToolStatus.OK and fit_adele.baseline_model is not None

    nre_adele = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_adele.baseline_model.baseline_model_id,
            baseline_model=fit_adele.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            apply_lbnl_rule_1=True,
        )
    )
    assert nre_adele.status == ToolStatus.OK and nre_adele.nre_result is not None
    assert nre_adele.nre_result.nre_detected is True
    assert nre_adele.nre_result.filtered_nre_summary is not None
    assert nre_adele.nre_result.filtered_nre_summary.filtered_break_count >= 1
