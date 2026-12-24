"""Tests for two-tier unit conversions, mixed-unit rows, and non-energy unit rejection."""

from __future__ import annotations

from pathlib import Path

import pytest

from contracts import EnergyUnit, FuelType
from modules.ingestion import (
    DEFAULT_EIA_THERM_FACTOR_PER_CCF,
    DEFAULT_NRCAN_HHV_KWH_PER_M3,
    UnsupportedUnitError,
    convert_energy_value,
    profile_meter_file,
)


def test_tier1_exact_energy_conversions() -> None:
    val, factor, _ = convert_energy_value(1500.0, "Wh", EnergyUnit.KWH)
    assert factor == pytest.approx(0.001)
    assert val == pytest.approx(1.5)

    val, factor, _ = convert_energy_value(2.5, "MWh", EnergyUnit.KWH)
    assert factor == pytest.approx(1000.0)
    assert val == pytest.approx(2500.0)

    val, factor, _ = convert_energy_value(3.6, "MJ", EnergyUnit.KWH)
    assert val == pytest.approx(1.0, rel=1e-9)

    val, factor, _ = convert_energy_value(1.0, "GJ", EnergyUnit.KWH)
    assert val == pytest.approx(1000.0 / 3.6, rel=1e-9)

    val, factor, _ = convert_energy_value(10.0, "therms", EnergyUnit.KWH)
    assert val == pytest.approx(293.0710701722222, rel=1e-6)

    val, _, _ = convert_energy_value(1.0, "MMBtu", EnergyUnit.THERMS)
    assert val == pytest.approx(10.0, rel=1e-9)


def test_tier2_natural_gas_hhv_defaults_and_overrides() -> None:
    val_m3, f_m3, cite_m3 = convert_energy_value(100.0, "m³", EnergyUnit.KWH)
    assert f_m3 == pytest.approx(DEFAULT_NRCAN_HHV_KWH_PER_M3)
    assert val_m3 == pytest.approx(100.0 * DEFAULT_NRCAN_HHV_KWH_PER_M3)
    assert "NRCan" in cite_m3

    val_m3_custom, f_m3_custom, _ = convert_energy_value(
        100.0, "m3", EnergyUnit.KWH, hhv_kwh_per_m3=10.55
    )
    assert f_m3_custom == pytest.approx(10.55)
    assert val_m3_custom == pytest.approx(1055.0)

    val_ccf, _, cite_ccf = convert_energy_value(10.0, "CCF", EnergyUnit.THERMS)
    assert val_ccf == pytest.approx(10.0 * DEFAULT_EIA_THERM_FACTOR_PER_CCF, rel=1e-6)
    assert "EIA" in cite_ccf

    val_ccf_custom, _, _ = convert_energy_value(10.0, "CCF", EnergyUnit.THERMS, therm_factor=1.02)
    assert val_ccf_custom == pytest.approx(10.2, rel=1e-6)

    val_mcf, _, _ = convert_energy_value(1.0, "MCF", EnergyUnit.THERMS, therm_factor=1.05)
    assert val_mcf == pytest.approx(10.5, rel=1e-6)


def test_mixed_units_via_unit_column_and_audit_trail(tmp_path: Path) -> None:
    rows = [
        "Date,Consumption,Unit",
        "2024-01-01,1500000,Wh",   # 1500 kWh
        "2024-02-01,1200,kWh",     # 1200 kWh
        "2024-03-01,1.5,MWh",      # 1500 kWh
        "2024-04-01,1100,kWh",     # 1100 kWh
        "2024-05-01,1050000,Wh",   # 1050 kWh
        "2024-06-01,1.3,MWh",      # 1300 kWh
        "2024-07-01,1400,kWh",     # 1400 kWh
        "2024-08-01,1350,kWh",     # 1350 kWh
        "2024-09-01,1250000,Wh",   # 1250 kWh
        "2024-10-01,1150,kWh",     # 1150 kWh
        "2024-11-01,1.1,MWh",      # 1100 kWh
        "2024-12-01,1450,kWh",     # 1450 kWh
    ]
    path = tmp_path / "mixed_elec.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    assert profile.normalized_series.unit == EnergyUnit.KWH
    assert profile.normalized_series.fuel_type == FuelType.ELECTRICITY

    vals = [p.value for p in profile.normalized_series.points]
    assert vals == pytest.approx(
        [1500, 1200, 1500, 1100, 1050, 1300, 1400, 1350, 1250, 1150, 1100, 1450]
    )

    conv_records = {
        r.source_field: r for r in profile.audit_trail if r.step == "unit_conversion"
    }
    assert "wh" in conv_records
    assert conv_records["wh"].conversion_factor == pytest.approx(0.001)
    assert conv_records["wh"].affected_rows == 3
    assert "mwh" in conv_records
    assert conv_records["mwh"].conversion_factor == pytest.approx(1000.0)
    assert conv_records["mwh"].affected_rows == 3


def test_mixed_gas_units_inline_suffixes(tmp_path: Path) -> None:
    rows = [
        "Date,Gas Usage",
        '2024-01-01,"100 m3"',
        '2024-02-01,"50 therms"',
        '2024-03-01,"120 m³"',
        '2024-04-01,"40 therms"',
        '2024-05-01,"30 therms"',
        '2024-06-01,"25 therms"',
        '2024-07-01,"20 therms"',
        '2024-08-01,"20 therms"',
        '2024-09-01,"35 therms"',
        '2024-10-01,"60 therms"',
        '2024-11-01,"90 m3"',
        '2024-12-01,"110 m3"',
    ]
    path = tmp_path / "mixed_gas.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(
        path,
        target_unit=EnergyUnit.KWH,
        column_hints={"hhv_kwh_per_m3": "10.6"},
    )
    assert profile.normalized_series is not None
    assert profile.normalized_series.fuel_type == FuelType.NATURAL_GAS
    assert profile.normalized_series.points[0].value == pytest.approx(1060.0)
    assert profile.normalized_series.points[1].value == pytest.approx(50 * 29.307107017222222)


def test_non_energy_demand_unit_rejected(tmp_path: Path) -> None:
    csv_path = tmp_path / "demand.csv"
    csv_path.write_text("Date,Usage (kW)\n2024-01-01,45\n2024-02-01,48\n", encoding="utf-8")
    with pytest.raises(UnsupportedUnitError, match="power/electrical demand"):
        profile_meter_file(csv_path)

    peak_path = tmp_path / "peak_demand.csv"
    peak_path.write_text("Date,Peak Demand (kW)\n2024-01-01,45\n2024-02-01,48\n", encoding="utf-8")
    with pytest.raises(UnsupportedUnitError, match="power/electrical demand"):
        profile_meter_file(peak_path, column_hints={"value": "Peak Demand (kW)"})
