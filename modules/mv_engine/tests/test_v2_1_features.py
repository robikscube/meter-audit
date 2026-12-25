"""Gate 2.1 unit & integration tests for ``modules.mv_engine``.

Covers:
1. Hourly non-solar ``opendsm`` modeling (``fit_baseline``, ``evaluate_fit``,
   ``calculate_savings``, DST timezone handling, ASHRAE G14 hourly thresholds,
   fail-closed sufficiency checks with ``observed_hours`` / ``min_required_hours``).
2. Dual-fuel / fuel-switching net site accounting (``calculate_dual_fuel_savings``).
3. Cold-climate heat-pump slope-break diagnostic (flag-only, zero savings impact).
4. Manual NRA log attachment (non-destructive).
5. Canadian provincial tariff templates (11 templates), ``$/kVA`` demand billing,
   and additive ``carbon_levy_saved`` line item.
6. ECCC NIR2024 average vs. marginal emission factor toggle.
"""

from __future__ import annotations

from datetime import UTC, date, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EnergyUnit,
    EvaluateFitInput,
    FitBaselineInput,
    FuelType,
    Granularity,
    ManualNraEntry,
    MeterPoint,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    SavingsResult,
    TariffSchedule,
    ToolStatus,
    TouPeriodRate,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mv_engine import (
    calculate_dual_fuel_savings,
    calculate_savings,
    calculate_tariff_breakdown,
    detect_cold_climate_slope_break,
    evaluate_fit,
    fit_baseline,
    get_canadian_tariff_template,
    list_canadian_tariff_templates,
    lookup_emission_factor,
)
from modules.mv_engine._data_prep import celsius_to_fahrenheit, fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime


def _make_hourly_series(
    *,
    start_year: int,
    n_days: int = 365,
    tz_name: str = "America/Toronto",
    scale: float = 1.0,
    drop_fraction: float = 0.0,
    cold_snap_switchover: bool = False,
    seed: int = 123,
) -> tuple[MeterSeries, WeatherSeries]:
    rng = np.random.default_rng(seed)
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
    n = len(idx_local)
    hours_arr = np.arange(n, dtype=float)

    # Realistic Canadian climate swing (-22 degC in winter to +26 degC in summer).
    temp_c = (
        4.0
        - 19.0 * np.cos(2.0 * np.pi * hours_arr / (365.0 * 24.0))
        + 4.5 * np.sin(2.0 * np.pi * hours_arr / 24.0)
    )
    hdd_c = np.maximum(18.0 - temp_c, 0.0)
    cdd_c = np.maximum(temp_c - 18.0, 0.0)
    occ = (
        (idx_local.hour.to_numpy() >= 8)
        & (idx_local.hour.to_numpy() < 18)
        & (idx_local.dayofweek.to_numpy() < 5)
    ).astype(float)

    load = 12.0 + 7.0 * occ + 0.55 * hdd_c + 0.60 * cdd_c + rng.normal(0.0, 0.6, n)
    if cold_snap_switchover:
        below_15 = np.maximum(-15.0 - temp_c, 0.0)
        load = load + 2.2 * below_15
    load = np.maximum(load * scale, 0.5)

    drop_mask = np.zeros(n, dtype=bool)
    if drop_fraction > 0.0:
        n_drop = int(round(n * drop_fraction))
        drop_indices = rng.choice(n, size=n_drop, replace=False)
        drop_mask[drop_indices] = True

    # Store UTC instants on MeterPoint/WeatherPoint while preserving source_timezone;
    # Python PEP 495 compares fold=0 and fold=1 datetimes in the same ZoneInfo as equal
    # inside contracts.base.validate_strictly_increasing_timestamps.
    m_pts = tuple(
        MeterPoint(
            timestamp=ts.to_pydatetime(),
            value=None if drop_mask[i] else float(load[i]),
        )
        for i, ts in enumerate(idx_utc)
    )
    w_pts = tuple(
        WeatherPoint(timestamp=ts.to_pydatetime(), temperature_c=float(temp_c[i]))
        for i, ts in enumerate(idx_utc)
    )
    station = WeatherStationMetadata(
        provider="eccc_geomet",
        station_id="ECCC-TORONTO-TEST",
        latitude=43.6532,
        longitude=-79.3832,
        attribution="Test hourly weather series.",
    )
    meter = MeterSeries(
        series_id=f"hourly-{start_year}",
        site_id="ca-on-hourly-site",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone=tz_name,
        points=m_pts,
    )
    weather = WeatherSeries(
        weather_series_id=f"w-hourly-{start_year}",
        granularity=Granularity.HOURLY,
        station=station,
        start_date=date(start_year, 1, 1),
        end_date=date(start_year, 1, 1) + timedelta(days=n_days),
        points=w_pts,
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def _make_daily_il_sample() -> tuple[MeterSeries, WeatherSeries, MeterSeries, WeatherSeries]:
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
                site_id="v2-1-test",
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


def test_hourly_non_solar_fit_eval_savings_and_nra_and_slope_break() -> None:
    bm, bw = _make_hourly_series(start_year=2023, tz_name="America/Toronto", scale=1.0, seed=7)
    rm, rw = _make_hourly_series(
        start_year=2024,
        n_days=365,
        tz_name="America/Toronto",
        scale=0.85,
        cold_snap_switchover=True,
        seed=8,
    )

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm,
            weather_series=bw,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2024, 1, 1),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    assert fit_out.status == ToolStatus.OK, fit_out.error_message
    artifact = fit_out.baseline_model
    assert artifact is not None
    assert artifact.model_type == ModelType.HOURLY_NON_SOLAR
    assert artifact.granularity == Granularity.HOURLY
    assert artifact.selected_model_name == "hourly_non_solar"
    assert artifact.training_sufficiency.passed is True
    assert artifact.training_sufficiency.observed_hours == 8760
    assert artifact.training_sufficiency.min_required_hours == 329 * 24

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=artifact.baseline_model_id,
            baseline_model=artifact,
        )
    )
    assert eval_out.status == ToolStatus.OK, eval_out.error_message
    fit = eval_out.fit_result
    assert fit is not None
    assert fit.granularity == Granularity.HOURLY
    assert fit.thresholds.max_cv_rmse == 30.0
    assert fit.thresholds.max_abs_nmbe == 10.0
    assert fit.passes_ashrae_g14 is True
    assert fit.n_observations == 8760

    # Baseline run without diagnostics or NRA entries
    sav_plain = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=artifact.baseline_model_id,
            baseline_model=artifact,
            post_meter_series=rm,
            post_weather_series=rw,
            emission_region_code="CA-ON",
            emission_factor_basis="marginal",
        )
    )
    assert sav_plain.status == ToolStatus.OK, sav_plain.error_message
    assert sav_plain.savings is not None
    assert sav_plain.savings.slope_break_diagnostic is None
    assert sav_plain.savings.manual_nra_entries == ()
    assert sav_plain.savings.emission_factor_metadata is not None
    assert sav_plain.savings.emission_factor_metadata.factor_basis == "marginal"
    assert sav_plain.savings.co2_factor_kg_per_kwh == pytest.approx(0.207, abs=1e-6)

    # Run with cold-climate slope break + manual NRA entries: savings MUST be identical!
    nra = ManualNraEntry(
        entry_id="nra-001",
        event_date=date(2024, 6, 15),
        end_date=date(2024, 6, 20),
        category="equipment_addition",
        description="Added temporary dehumidifier bank on 3rd floor.",
        reported_by="Site Engineer",
        estimated_impact_note="Flagged for auditor review; raw model unchanged.",
    )
    sav_diag = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=artifact.baseline_model_id,
            baseline_model=artifact,
            post_meter_series=rm,
            post_weather_series=rw,
            emission_region_code="CA-ON",
            emission_factor_basis="marginal",
            manual_nra_entries=(nra,),
            check_cold_climate_slope_break=True,
        )
    )
    assert sav_diag.status == ToolStatus.OK, sav_diag.error_message
    assert sav_diag.savings is not None
    assert CalculateSavingsOutput.model_validate_json(sav_diag.model_dump_json()) == sav_diag

    s0 = sav_plain.savings
    s1 = sav_diag.savings
    assert s1.counterfactual_kwh == s0.counterfactual_kwh
    assert s1.actual_kwh == s0.actual_kwh
    assert s1.avoided_kwh == s0.avoided_kwh
    assert s1.savings_pct == s0.savings_pct
    assert s1.uncertainty_pct == s0.uncertainty_pct
    assert s1.co2_saved_kg == s0.co2_saved_kg
    assert s1.manual_nra_entries == (nra,)
    assert s1.slope_break_diagnostic is not None
    assert s1.slope_break_diagnostic.detected is True
    assert s1.slope_break_diagnostic.threshold_temp_c == -15.0
    assert s1.slope_break_diagnostic.cold_observation_count > 0
    assert s1.slope_break_diagnostic.slope_ratio is not None
    assert s1.slope_break_diagnostic.slope_ratio >= 1.5


def test_hourly_non_solar_fails_closed_on_gaps_and_short_period() -> None:
    # 15% randomly missing hours -> fails closed (< 90% coverage)
    bm_gap, bw_gap = _make_hourly_series(
        start_year=2023,
        tz_name="America/Toronto",
        drop_fraction=0.15,
        seed=99,
    )
    gap_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm_gap,
            weather_series=bw_gap,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2024, 1, 1),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    assert gap_out.status == ToolStatus.INSUFFICIENT_DATA
    assert gap_out.baseline_model is None
    assert gap_out.error_message is not None
    assert "required valid hourly readings" in gap_out.error_message

    # Only 200 days -> fails closed (< 329 days / 7896 hours)
    bm_short, bw_short = _make_hourly_series(
        start_year=2023,
        n_days=200,
        tz_name="America/Toronto",
        seed=100,
    )
    short_out = fit_baseline(
        FitBaselineInput(
            meter_series=bm_short,
            weather_series=bw_short,
            baseline_start=date(2023, 1, 1),
            baseline_end=date(2023, 7, 20),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    assert short_out.status == ToolStatus.INSUFFICIENT_DATA
    assert short_out.baseline_model is None


def test_slope_break_diagnostic_unit_triggered_and_not_triggered() -> None:
    temps_c = np.linspace(-25.0, 10.0, 140)
    temps_f = np.array([celsius_to_fahrenheit(float(t)) for t in temps_c])
    idx = pd.date_range("2024-01-01", periods=len(temps_c), freq="h", tz=UTC)

    # Linear heating load (no backup switchover below -15 degC)
    linear_obs = 20.0 + 1.0 * np.maximum(18.0 - temps_c, 0.0)
    df_linear = pd.DataFrame({"observed": linear_obs, "temperature": temps_f}, index=idx)
    res_linear = detect_cold_climate_slope_break(df_linear, threshold_temp_c=-15.0)
    assert res_linear.detected is False
    assert res_linear.cold_observation_count > 5
    assert res_linear.slope_ratio is not None
    assert res_linear.slope_ratio == pytest.approx(1.0, abs=0.05)

    # Backup resistance switchover below -15 degC (slope jumps from -1.0 to -3.5 kWh/degC)
    switch_obs = linear_obs + 2.5 * np.maximum(-15.0 - temps_c, 0.0)
    df_switch = pd.DataFrame({"observed": switch_obs, "temperature": temps_f}, index=idx)
    res_switch = detect_cold_climate_slope_break(df_switch, threshold_temp_c=-15.0)
    assert res_switch.detected is True
    assert res_switch.slope_ratio == pytest.approx(3.5, abs=0.1)
    assert res_switch.warm_slope_kwh_per_c == pytest.approx(-1.0, abs=0.05)
    assert res_switch.cold_slope_kwh_per_c == pytest.approx(-3.5, abs=0.05)
    assert res_switch.breakpoint_temp_c == pytest.approx(-15.0, abs=0.5)

    # Mild climate (zero observations below -15 degC)
    mild_f = np.array([celsius_to_fahrenheit(float(t)) for t in np.linspace(-5.0, 20.0, 50)])
    df_mild = pd.DataFrame(
        {"observed": np.full(50, 15.0), "temperature": mild_f},
        index=pd.date_range("2024-01-01", periods=50, freq="h", tz=UTC),
    )
    res_mild = detect_cold_climate_slope_break(df_mild, threshold_temp_c=-15.0)
    assert res_mild.detected is False
    assert res_mild.cold_observation_count == 0


def _dummy_savings_result(
    *,
    model_id: str,
    unit: EnergyUnit = EnergyUnit.KWH,
    counterfactual: float,
    actual: float,
    currency: Literal["USD", "CAD"] | None = "CAD",
    cost_saved: float | None = None,
    rate_per_kwh: float | None = None,
    co2_factor: float | None = None,
) -> SavingsResult:
    avoided = counterfactual - actual
    co2_saved = avoided * co2_factor if co2_factor is not None else None
    return SavingsResult(
        baseline_model_id=model_id,
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2025, 1, 1),
        unit=unit,
        counterfactual_kwh=counterfactual,
        actual_kwh=actual,
        avoided_kwh=avoided,
        savings_pct=(avoided / counterfactual) * 100.0,
        uncertainty_pct=2.0,
        statistically_significant=True,
        rate_per_kwh=rate_per_kwh,
        cost_saved=cost_saved,
        currency=currency,
        co2_factor_kg_per_kwh=co2_factor,
        co2_saved_kg=co2_saved,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2025, 1, 1),
                counterfactual_kwh=counterfactual,
                actual_kwh=actual,
                avoided_kwh=avoided,
            ),
        ),
    )


def test_dual_fuel_net_site_accounting_and_validation() -> None:
    # Typical heat-pump electrification in Ontario: elec rises (-2,000 kWh avoided),
    # natural gas drops (+10,000 kWh avoided) -> net +8,000 kWh saved!
    elec = _dummy_savings_result(
        model_id="m-elec",
        counterfactual=15000.0,
        actual=17000.0,
        currency="CAD",
        rate_per_kwh=0.12,
        cost_saved=-2000.0 * 0.12,
        co2_factor=0.030,
    )
    gas = _dummy_savings_result(
        model_id="m-gas",
        counterfactual=20000.0,
        actual=10000.0,
        currency="CAD",
        rate_per_kwh=0.05,
        cost_saved=10000.0 * 0.05,
        co2_factor=0.181,
    )
    out = calculate_dual_fuel_savings(
        CalculateDualFuelSavingsInput(
            site_id="qc-hp-retrofit",
            electricity_savings=elec,
            gas_savings=gas,
            currency="CAD",
        )
    )
    assert out.status == ToolStatus.OK, out.error_message
    assert out.dual_fuel_result is not None
    assert CalculateDualFuelSavingsOutput.model_validate_json(out.model_dump_json()) == out
    df = out.dual_fuel_result
    assert df.net_counterfactual_kwh == pytest.approx(35000.0)
    assert df.net_actual_kwh == pytest.approx(27000.0)
    assert df.net_avoided_kwh == pytest.approx(8000.0)
    assert df.net_savings_pct == pytest.approx((8000.0 / 35000.0) * 100.0)
    assert df.currency == "CAD"
    assert df.net_cost_saved == pytest.approx(-240.0 + 500.0)
    assert df.net_co2_saved_kg == pytest.approx(-60.0 + 1810.0)

    # Missing cost on one carrier leaves net_cost_saved as None
    gas_no_cost = _dummy_savings_result(
        model_id="m-gas-nc",
        counterfactual=20000.0,
        actual=10000.0,
        currency=None,
        co2_factor=0.181,
    )
    partial_out = calculate_dual_fuel_savings(
        CalculateDualFuelSavingsInput(
            site_id="partial",
            electricity_savings=elec,
            gas_savings=gas_no_cost,
            currency="CAD",
        )
    )
    assert partial_out.status == ToolStatus.OK and partial_out.dual_fuel_result is not None
    assert partial_out.dual_fuel_result.net_cost_saved is None
    assert partial_out.dual_fuel_result.net_co2_saved_kg == pytest.approx(1750.0)

    # Non-kWh gas unit rejected cleanly
    gas_gj = _dummy_savings_result(
        model_id="m-gas-gj",
        unit=EnergyUnit.GJ,
        counterfactual=72.0,
        actual=36.0,
        currency="CAD",
    )
    bad_unit = calculate_dual_fuel_savings(
        CalculateDualFuelSavingsInput(
            site_id="bad-unit",
            electricity_savings=elec,
            gas_savings=gas_gj,
            currency="CAD",
        )
    )
    assert bad_unit.status == ToolStatus.VALIDATION_ERROR
    assert bad_unit.dual_fuel_result is None

    # Mismatched currency rejected cleanly
    gas_usd = _dummy_savings_result(
        model_id="m-gas-usd",
        counterfactual=20000.0,
        actual=10000.0,
        currency="USD",
    )
    bad_curr = calculate_dual_fuel_savings(
        CalculateDualFuelSavingsInput(
            site_id="bad-curr",
            electricity_savings=elec,
            gas_savings=gas_usd,
            currency="CAD",
        )
    )
    assert bad_curr.status == ToolStatus.VALIDATION_ERROR
    assert bad_curr.dual_fuel_result is None


def test_canadian_tariff_templates_kva_and_carbon_levy() -> None:
    expected_ids = {
        "on_tou",
        "on_ulo",
        "on_class_a",
        "on_class_b",
        "qc_rate_g",
        "qc_rate_m",
        "qc_rate_dt",
        "bc_small_general",
        "bc_medium_general",
        "ab_commercial",
        "ab_rro",
    }
    ids = list_canadian_tariff_templates()
    assert expected_ids.issubset(set(ids))

    for tid in expected_ids:
        tpl = get_canadian_tariff_template(tid)
        assert tpl.source == "canadian_provincial_template"
        assert tpl.currency == "CAD"
        assert tpl.country_code == "CA"
        assert tpl.tariff_id == tid

    with pytest.raises(ValueError, match="Unknown Canadian tariff template"):
        get_canadian_tariff_template("xx_unknown")

    rows = (
        MonthlyComparisonRow(
            period_start=date(2024, 1, 1),
            period_end=date(2024, 2, 1),
            counterfactual_kwh=10000.0,
            actual_kwh=8000.0,
            avoided_kwh=2000.0,
        ),
        MonthlyComparisonRow(
            period_start=date(2024, 2, 1),
            period_end=date(2024, 3, 1),
            counterfactual_kwh=12000.0,
            actual_kwh=9000.0,
            avoided_kwh=3000.0,
        ),
    )

    # $/kVA template requires baseline_peak_kva & reporting_peak_kva
    ab_comm = get_canadian_tariff_template("ab_commercial")
    assert ab_comm.demand_unit == "kva"
    with pytest.raises(ValueError, match="baseline_peak_kva"):
        calculate_tariff_breakdown(tariff=ab_comm, monthly_comparison=rows)

    bd_kva = calculate_tariff_breakdown(
        tariff=ab_comm,
        monthly_comparison=rows,
        baseline_peak_kva=120.0,
        reporting_peak_kva=100.0,
        meter_unit=EnergyUnit.KWH,
    )
    assert bd_kva.demand_billing_unit == "kva"
    assert bd_kva.energy_cost_saved == pytest.approx(5000.0 * 0.115)
    assert bd_kva.demand_cost_saved == pytest.approx(20.0 * 11.50 * 2)
    assert bd_kva.carbon_levy_saved is None
    assert bd_kva.total_cost_saved == pytest.approx(
        bd_kva.energy_cost_saved + bd_kva.demand_cost_saved
    )

    # Carbon levy line item + $/kVA wired through calculate_savings
    levy_tariff = TariffSchedule(
        tariff_id="ab-gas-levy-demo",
        name="Alberta Benchmark + Carbon Levy",
        currency="CAD",
        country_code="CA",
        province_or_state="AB",
        source="canadian_provincial_template",
        demand_unit="kva",
        flat_demand_rate_per_kva=10.0,
        carbon_levy_per_unit=0.015,
        carbon_levy_unit=EnergyUnit.KWH,
        tou_periods=(TouPeriodRate(period_name="off_peak", rate_per_kwh=0.10),),
    )
    bd_levy = calculate_tariff_breakdown(
        tariff=levy_tariff,
        monthly_comparison=rows,
        baseline_peak_kva=80.0,
        reporting_peak_kva=70.0,
        meter_unit=EnergyUnit.KWH,
    )
    assert bd_levy.carbon_levy_saved is not None
    assert bd_levy.carbon_levy_saved == pytest.approx(5000.0 * 0.015)
    assert bd_levy.total_cost_saved == pytest.approx(
        bd_levy.energy_cost_saved + bd_levy.demand_cost_saved + bd_levy.carbon_levy_saved
    )

    # Unit mismatch on carbon_levy_unit fails closed
    bad_levy = levy_tariff.model_copy(update={"carbon_levy_unit": EnergyUnit.M3})
    with pytest.raises(ValueError, match="carbon_levy_unit"):
        calculate_tariff_breakdown(
            tariff=bad_levy,
            monthly_comparison=rows,
            baseline_peak_kva=80.0,
            reporting_peak_kva=70.0,
            meter_unit=EnergyUnit.KWH,
        )

    # Wire $/kVA + carbon levy into calculate_savings
    bm, bw, rm, rw = _make_daily_il_sample()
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

    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            tariff_schedule=levy_tariff,
            baseline_peak_kva=30.0,
            reporting_peak_kva=25.0,
        )
    )
    assert sav_out.status == ToolStatus.OK, sav_out.error_message
    assert sav_out.savings is not None
    s = sav_out.savings
    assert s.currency == "CAD"
    assert s.demand_billing_unit == "kva"
    assert s.carbon_levy_saved is not None
    assert s.carbon_levy_saved == pytest.approx(s.avoided_kwh * 0.015, abs=1e-6)
    assert s.energy_cost_saved is not None and s.demand_cost_saved is not None
    assert s.cost_saved == pytest.approx(
        s.energy_cost_saved + s.demand_cost_saved + s.carbon_levy_saved,
        abs=1e-6,
    )


def test_eccc_nir2024_average_vs_marginal_emission_factors() -> None:
    on_avg = lookup_emission_factor("CA-ON", factor_basis="average")
    on_mrg = lookup_emission_factor("CA-ON", factor_basis="marginal")
    assert on_avg.factor_basis == "average"
    assert on_mrg.factor_basis == "marginal"
    assert on_avg.kg_co2e_per_kwh == pytest.approx(0.030, abs=1e-6)
    assert on_mrg.kg_co2e_per_kwh == pytest.approx(0.207, abs=1e-6)
    assert on_mrg.kg_co2e_per_kwh > on_avg.kg_co2e_per_kwh
    assert "NIR2024" in on_mrg.attribution
    assert "does not publish marginal" in on_mrg.attribution.lower() or (
        "not marginal" in on_mrg.attribution.lower()
    )

    ab_avg = lookup_emission_factor("CA-AB", factor_basis="average")
    ab_mrg = lookup_emission_factor("CA-AB", factor_basis="marginal")
    assert ab_mrg.kg_co2e_per_kwh > ab_avg.kg_co2e_per_kwh

    for code in (
        "CA",
        "CA-AB",
        "CA-BC",
        "CA-MB",
        "CA-NB",
        "CA-NL",
        "CA-NS",
        "CA-NT",
        "CA-NU",
        "CA-ON",
        "CA-PE",
        "CA-QC",
        "CA-SK",
        "CA-YT",
    ):
        avg = lookup_emission_factor(code, factor_basis="average")
        mrg = lookup_emission_factor(code, factor_basis="marginal")
        assert avg.factor_basis == "average"
        assert mrg.factor_basis == "marginal"
        assert mrg.kg_co2e_per_kwh >= avg.kg_co2e_per_kwh

    # Marginal lookup on US region fails closed
    with pytest.raises(ValueError, match="only supported for Canadian regions"):
        lookup_emission_factor("NYUP", factor_basis="marginal")
