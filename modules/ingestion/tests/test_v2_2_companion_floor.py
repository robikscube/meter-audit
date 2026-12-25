"""Gate 2.2 ingestion tests: cross-channel companion ADC zero-floor noise tolerance
while keeping the target meter exact-0.0 check untouched.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from contracts import (
    DataSufficiencyStatus,
    FuelType,
    ProfileMeterFileInput,
    ToolStatus,
)
from modules.ingestion import profile_meter_file, profile_meter_file_tool

_SYRACUSE_341_1_CSV = (
    Path(__file__).resolve().parents[3]
    / "evals"
    / "datasets"
    / "cache"
    / "syracuse"
    / "daily_341_1_before.csv"
)


def test_synthetic_syracuse_341_1_companion_flicker_flags_all_57_days(tmp_path: Path) -> None:
    """Weather-less hvac_kwh with 57 exact-0.0 days where companions have 47 exact 0.0 +
    10 ADC-flicker days (0.000029-0.000052) must flag all 57 days as meter_dropout_zero_filled
    while preserving valid warm standby (0.000638-0.001583 kWh/d)."""
    start = date(2021, 8, 2)
    rows = ["date,hvac_kwh,overall_kwh,refrigerator_kwh"]
    standby_expected: dict[int, float] = {}

    for i in range(317):
        d = start + timedelta(days=i)
        if 200 <= i < 247:  # 47 exact-zero companion outage days
            rows.append(f"{d.isoformat()},0.0,0.0,0.0")
        elif 247 <= i < 257:  # 10 ADC-flicker companion outage days (57 contiguous total)
            ov_flicker = 0.000051 if i % 2 == 0 else 0.000052
            ref_flicker = 0.000029 if i % 2 == 0 else 0.000031
            rows.append(f"{d.isoformat()},0.0,{ov_flicker:.6f},{ref_flicker:.6f}")
        elif i < 20:  # valid warm-season standby in 0.000638-0.001583 kWh/d
            standby_val = round(0.000638 + (i / 19.0) * (0.001583 - 0.000638), 6)
            standby_expected[i] = standby_val
            rows.append(f"{d.isoformat()},{standby_val:.6f},13.4,0.86")
        else:
            rows.append(f"{d.isoformat()},9.5,13.4,0.86")

    path = tmp_path / "synthetic_341_1.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    out = profile_meter_file_tool(
        ProfileMeterFileInput(
            file_path=str(path),
            column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
            fuel_type=FuelType.ELECTRICITY,
            meter_scope="submeter",
            companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        )
    )
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.profile is not None
    assert out.profile.sufficiency.passed is False
    assert out.profile.sufficiency.status == DataSufficiencyStatus.FAIL
    assert out.profile.missing_interval_count == 57
    assert any(g.reason == "meter_dropout_zero_filled" for g in out.profile.sufficiency.date_gaps)

    assert len(out.profile.zero_dropout_spans) == 1
    span = out.profile.zero_dropout_spans[0]
    assert span.classification == "meter_dropout_zero_filled"
    assert span.converted_to_null is True
    assert span.zero_days == 57
    assert "<= 1e-4" in span.evidence
    assert "active_median=" in span.evidence
    assert "max=" in span.evidence
    assert "0.000052" in span.evidence
    assert "0.000031" in span.evidence
    assert "13.4000" in span.evidence
    assert "0.8600" in span.evidence

    # Verify all 57 outage days nulled and all warm standby readings preserved verbatim
    assert out.profile.normalized_series is not None
    pts = out.profile.normalized_series.points
    for i in range(200, 257):
        assert pts[i].value is None
    for i, expected in standby_expected.items():
        assert pts[i].value == pytest.approx(expected, abs=1e-12)


def test_real_syracuse_341_1_csv_if_present() -> None:
    """Validate against cached Syracuse Figshare 27155988 341_1 CSV when available."""
    if not _SYRACUSE_341_1_CSV.exists():
        pytest.skip(f"Syracuse cache not present in this checkout: {_SYRACUSE_341_1_CSV}")

    profile = profile_meter_file(
        _SYRACUSE_341_1_CSV,
        column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        companion_value_columns=("overall_kwh", "refrigerator_kwh"),
    )
    assert len(profile.zero_dropout_spans) == 1
    span = profile.zero_dropout_spans[0]
    assert span.classification == "meter_dropout_zero_filled"
    assert span.converted_to_null is True
    assert span.zero_days == 57
    assert span.span_start == date(2022, 4, 6)
    assert span.span_end == date(2022, 6, 1)
    assert "<= 1e-4" in span.evidence
    assert "0.000052" in span.evidence
    assert "0.000031" in span.evidence
    assert profile.normalized_series is not None
    warm_standby = [
        p.value
        for p in profile.normalized_series.points
        if p.value is not None and 0.000638 <= p.value <= 0.001583
    ]
    assert len(warm_standby) > 0


def test_negative_low_active_median_companion_does_not_trigger(tmp_path: Path) -> None:
    """Companion with active median < 0.1 kWh must NOT trigger meter_dropout_zero_filled."""
    start = date(2024, 1, 1)
    rows = ["date,hvac_kwh,tiny_sensor_kwh"]
    for i in range(60):
        d = start + timedelta(days=i)
        if 20 <= i < 30:
            rows.append(f"{d.isoformat()},0.0,0.0")
        else:
            rows.append(f"{d.isoformat()},5.0,0.05")
    path = tmp_path / "low_median_companion.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(
        path,
        column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        companion_value_columns=("tiny_sensor_kwh",),
        min_required_days=30,
    )
    assert len(profile.zero_dropout_spans) == 1
    span = profile.zero_dropout_spans[0]
    assert span.classification == "valid_seasonal_zero"
    assert span.converted_to_null is False
    assert all(g.reason != "meter_dropout_zero_filled" for g in profile.sufficiency.date_gaps)
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[25].value == pytest.approx(0.0)


def test_negative_companion_reading_above_floor_does_not_trigger(tmp_path: Path) -> None:
    """Even a single companion reading > 1e-4 kWh (e.g. 0.001) during the span must NOT
    trigger meter_dropout_zero_filled."""
    start = date(2024, 1, 1)
    rows = ["date,hvac_kwh,overall_kwh,refrigerator_kwh"]
    for i in range(60):
        d = start + timedelta(days=i)
        if i == 25:
            rows.append(f"{d.isoformat()},0.0,0.001,0.001")
        elif 20 <= i < 30:
            rows.append(f"{d.isoformat()},0.0,0.0,0.0")
        else:
            rows.append(f"{d.isoformat()},6.0,13.4,0.86")
    path = tmp_path / "above_floor_companion.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(
        path,
        column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        min_required_days=30,
    )
    assert len(profile.zero_dropout_spans) == 1
    span = profile.zero_dropout_spans[0]
    assert span.classification == "valid_seasonal_zero"
    assert span.converted_to_null is False
    assert all(g.reason != "meter_dropout_zero_filled" for g in profile.sufficiency.date_gaps)
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[25].value == pytest.approx(0.0)


def test_target_meter_tiny_positive_never_rounded_to_zero(tmp_path: Path) -> None:
    """Target meter values below 1e-4 (e.g. 0.00003) are NOT exact 0.0 and must be preserved."""
    start = date(2024, 1, 1)
    rows = ["date,hvac_kwh,overall_kwh"]
    for i in range(60):
        d = start + timedelta(days=i)
        if 20 <= i < 30:
            rows.append(f"{d.isoformat()},0.00003,0.0")
        else:
            rows.append(f"{d.isoformat()},6.0,13.4")
    path = tmp_path / "target_tiny_pos.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(
        path,
        column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        companion_value_columns=("overall_kwh",),
        min_required_days=30,
    )
    assert profile.zero_dropout_spans == ()
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[25].value == pytest.approx(0.00003, abs=1e-12)


def test_boundary_exact_floor_and_active_median_triggers(tmp_path: Path) -> None:
    """Companion with active_median == 0.1 and span reading == 1e-4 triggers dropout."""
    start = date(2024, 1, 1)
    rows = ["date,hvac_kwh,companion_kwh"]
    for i in range(60):
        d = start + timedelta(days=i)
        if 20 <= i < 25:
            rows.append(f"{d.isoformat()},0.0,0.0001")
        else:
            rows.append(f"{d.isoformat()},4.0,0.1")
    path = tmp_path / "boundary_companion.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(
        path,
        column_hints={"timestamp": "date", "value": "hvac_kwh", "unit": "kWh"},
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        companion_value_columns=("companion_kwh",),
        min_required_days=30,
    )
    assert len(profile.zero_dropout_spans) == 1
    span = profile.zero_dropout_spans[0]
    assert span.classification == "meter_dropout_zero_filled"
    assert span.converted_to_null is True
    assert span.zero_days == 5
    assert "<= 1e-4" in span.evidence
    assert "0.1000" in span.evidence
    assert "0.000100" in span.evidence
