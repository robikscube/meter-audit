"""V2 tests for TOU + demand charge tariffs and EPA eGRID / ECCC NIR CO2 lookup."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import pandas as pd  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EnergyUnit,
    FitBaselineInput,
    FuelType,
    Granularity,
    MeterPoint,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    TariffSchedule,
    ToolStatus,
    TouPeriodRate,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mv_engine import (
    calculate_savings,
    calculate_tariff_savings,
    fit_baseline,
    list_supported_emission_regions,
    lookup_emission_factor,
)
from modules.mv_engine._data_prep import fahrenheit_to_celsius
from modules.mv_engine._opendsm_compat import load_opendsm_runtime


def _il_daily_fixture() -> tuple[MeterSeries, WeatherSeries, MeterSeries, WeatherSeries]:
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
                site_id="tariff-test",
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


def test_emission_factor_catalog_completeness_and_sources() -> None:
    regions = set(list_supported_emission_regions())
    expected_egrid_subregions = {
        "AKGD",
        "AKMS",
        "AZNM",
        "CAMX",
        "ERCT",
        "FRCC",
        "HIMS",
        "HIOA",
        "MROE",
        "MROW",
        "NEWE",
        "NWPP",
        "NYCW",
        "NYLI",
        "NYUP",
        "PRMS",
        "RFCE",
        "RFCM",
        "RFCW",
        "RMPA",
        "SPNO",
        "SPSO",
        "SRMV",
        "SRMW",
        "SRSO",
        "SRTV",
        "SRVC",
    }
    expected_ca = {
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
    }
    assert expected_egrid_subregions.issubset(regions)
    assert "US" in regions
    assert expected_ca.issubset(regions)

    nyup = lookup_emission_factor("nyup")
    assert nyup.source == "epa_egrid"
    assert nyup.edition == "eGRID2023"
    assert nyup.effective_year == 2023
    assert nyup.country_code == "US"
    assert nyup.kg_co2e_per_kwh == pytest.approx(242.776 * 0.45359237 / 1000.0, abs=1e-6)

    qc = lookup_emission_factor("ca-qc")
    on = lookup_emission_factor("CA-ON")
    ab = lookup_emission_factor("CA-AB")
    assert qc.source == "eccc_nir"
    assert qc.edition == "NIR2024"
    assert qc.effective_year == 2022
    assert qc.country_code == "CA"
    assert qc.kg_co2e_per_kwh < on.kg_co2e_per_kwh < ab.kg_co2e_per_kwh

    with pytest.raises(ValueError, match="Unsupported emission_region_code"):
        lookup_emission_factor("ZZ-INVALID")


def test_tou_and_demand_charge_math_unit() -> None:
    tariff = TariffSchedule(
        tariff_id="tou-comm-1",
        name="Commercial TOU + Demand",
        currency="USD",
        flat_demand_rate_per_kw=12.0,
        tou_periods=(
            TouPeriodRate(
                period_name="off_peak",
                rate_per_kwh=0.10,
                energy_share_weight=0.60,
                months=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12),
            ),
            TouPeriodRate(
                period_name="on_peak",
                rate_per_kwh=0.30,
                demand_rate_per_kw=8.0,
                energy_share_weight=0.40,
                months=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12),
            ),
        ),
    )
    rows = (
        MonthlyComparisonRow(
            period_start=date(2024, 1, 1),
            period_end=date(2024, 2, 1),
            counterfactual_kwh=1000.0,
            actual_kwh=800.0,
            avoided_kwh=200.0,
        ),
        MonthlyComparisonRow(
            period_start=date(2024, 2, 1),
            period_end=date(2024, 3, 1),
            counterfactual_kwh=1200.0,
            actual_kwh=900.0,
            avoided_kwh=300.0,
        ),
    )
    energy_saved, demand_saved, total_saved = calculate_tariff_savings(
        tariff=tariff,
        monthly_comparison=rows,
        baseline_peak_kw=50.0,
        reporting_peak_kw=40.0,
    )
    # Weighted energy rate = 0.60 * 0.10 + 0.40 * 0.30 = 0.18 $/kWh; avoided = 500 kWh -> $90
    assert energy_saved == pytest.approx(500.0 * 0.18, abs=1e-9)
    # Demand = (50 - 40) kW * (12 + 8) $/kW * 2 months = $400
    assert demand_saved == pytest.approx(10.0 * 20.0 * 2, abs=1e-9)
    assert total_saved == pytest.approx(energy_saved + demand_saved, abs=1e-9)

    with pytest.raises(ValueError, match="baseline_peak_kw"):
        calculate_tariff_savings(tariff=tariff, monthly_comparison=rows)

    ambiguous = TariffSchedule(
        tariff_id="tou-no-weights",
        name="Ambiguous TOU",
        tou_periods=(
            TouPeriodRate(period_name="off_peak", rate_per_kwh=0.10),
            TouPeriodRate(period_name="on_peak", rate_per_kwh=0.25),
        ),
    )
    with pytest.raises(ValueError, match="energy_share_weight"):
        calculate_tariff_savings(tariff=ambiguous, monthly_comparison=rows)


def test_calculate_savings_wired_tou_demand_and_regional_emissions() -> None:
    bm, bw, rm, rw = _il_daily_fixture()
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

    tariff = TariffSchedule(
        tariff_id="ca-on-tou-demo",
        name="Ontario Commercial TOU + Demand",
        currency="CAD",
        flat_demand_rate_per_kw=10.0,
        tou_periods=(
            TouPeriodRate(period_name="off_peak", rate_per_kwh=0.087, energy_share_weight=0.55),
            TouPeriodRate(period_name="mid_peak", rate_per_kwh=0.122, energy_share_weight=0.25),
            TouPeriodRate(period_name="on_peak", rate_per_kwh=0.182, energy_share_weight=0.20),
        ),
    )

    out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            tariff_schedule=tariff,
            baseline_peak_kw=25.0,
            reporting_peak_kw=20.0,
            emission_region_code="CA-ON",
        )
    )
    assert out.status == ToolStatus.OK, out.error_message
    assert out.savings is not None
    assert CalculateSavingsOutput.model_validate_json(out.model_dump_json()) == out

    s = out.savings
    assert s.tariff_id == "ca-on-tou-demo"
    assert s.energy_cost_saved is not None
    assert s.demand_cost_saved is not None
    assert s.cost_saved == pytest.approx(s.energy_cost_saved + s.demand_cost_saved, abs=1e-9)
    n_months = len(s.monthly_comparison)
    assert s.demand_cost_saved == pytest.approx(5.0 * 10.0 * n_months, abs=1e-9)
    assert s.emission_factor_metadata is not None
    assert s.emission_factor_metadata.source == "eccc_nir"
    assert s.emission_factor_metadata.region_code == "CA-ON"
    assert s.co2_factor_kg_per_kwh == s.emission_factor_metadata.kg_co2e_per_kwh
    assert s.co2_saved_kg == pytest.approx(s.avoided_kwh * s.co2_factor_kg_per_kwh, abs=1e-9)

    # Missing peak kW with demand tariff fails closed with VALIDATION_ERROR
    missing_peak = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            tariff_schedule=tariff,
        )
    )
    assert missing_peak.status == ToolStatus.VALIDATION_ERROR
    assert missing_peak.savings is None

    # Unknown emission region fails closed with VALIDATION_ERROR
    bad_region = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            emission_region_code="NO-SUCH-GRID",
        )
    )
    assert bad_region.status == ToolStatus.VALIDATION_ERROR
    assert bad_region.savings is None

    # User override backwards compatibility: without region code, metadata stays None
    v1_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            rate_per_kwh=0.14,
            co2_factor_kg_per_kwh=0.35,
        )
    )
    assert v1_out.status == ToolStatus.OK and v1_out.savings is not None
    assert v1_out.savings.tariff_id is None
    assert v1_out.savings.energy_cost_saved is None
    assert v1_out.savings.demand_cost_saved is None
    assert v1_out.savings.emission_factor_metadata is None
    assert v1_out.savings.co2_factor_kg_per_kwh == 0.35

    # User override + region code records source="user_override"
    override_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=rm,
            post_weather_series=rw,
            emission_region_code="CA-ON",
            co2_factor_kg_per_kwh=0.40,
        )
    )
    assert override_out.status == ToolStatus.OK and override_out.savings is not None
    assert override_out.savings.emission_factor_metadata is not None
    assert override_out.savings.emission_factor_metadata.source == "user_override"
    assert override_out.savings.co2_factor_kg_per_kwh == 0.40
