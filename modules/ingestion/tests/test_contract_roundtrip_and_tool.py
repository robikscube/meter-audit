"""Tests for frozen contract JSON round-trips and profile_meter_file_tool envelopes."""

from __future__ import annotations

from pathlib import Path

from contracts import (
    MeterProfile,
    MeterSeries,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ToolStatus,
)
from modules.ingestion import clean_meter_file, profile_meter_file, profile_meter_file_tool


def test_contracts_json_roundtrip(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{1000 + m * 15}" for m in range(1, 13)
    ]
    path = tmp_path / "roundtrip.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    profile_json = profile.model_dump_json()
    reloaded_profile = MeterProfile.model_validate_json(profile_json)
    assert reloaded_profile == profile

    series = clean_meter_file(path)
    series_json = series.model_dump_json()
    reloaded_series = MeterSeries.model_validate_json(series_json)
    assert reloaded_series == series


def test_profile_meter_file_tool_envelopes(tmp_path: Path) -> None:
    # OK case (12 months)
    ok_path = tmp_path / "ok.csv"
    ok_rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{900 + m * 20}" for m in range(1, 13)
    ]
    ok_path.write_text("\n".join(ok_rows), encoding="utf-8")
    ok_out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(ok_path)))
    assert ok_out.status == ToolStatus.OK
    assert ok_out.profile is not None
    assert ProfileMeterFileOutput.model_validate_json(ok_out.model_dump_json()) == ok_out

    # INSUFFICIENT_DATA case (only 4 months)
    short_path = tmp_path / "short.csv"
    short_rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{900 + m * 20}" for m in range(1, 5)
    ]
    short_path.write_text("\n".join(short_rows), encoding="utf-8")
    short_out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(short_path)))
    assert short_out.status == ToolStatus.INSUFFICIENT_DATA
    assert short_out.profile is not None
    assert short_out.profile.sufficiency.passed is False

    # VALIDATION_ERROR case (non-energy unit kW)
    bad_unit_path = tmp_path / "kw.csv"
    bad_unit_path.write_text("Date,Demand (kW)\n2024-01-01,10\n2024-02-01,12\n", encoding="utf-8")
    val_err_out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(bad_unit_path)))
    assert val_err_out.status == ToolStatus.VALIDATION_ERROR
    assert val_err_out.error_message is not None

    # ERROR case (missing file)
    err_out = profile_meter_file_tool(
        ProfileMeterFileInput(file_path=str(tmp_path / "missing.csv"))
    )
    assert err_out.status == ToolStatus.ERROR
    assert err_out.error_message is not None
