"""Gate 2.1 ingestion tests: hourly AMI/DST, peak kW/kVA, gas HHV, inline base64,
and PRD Section 9 stuck-at-zero / meter-dropout detection.
"""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle  # type: ignore[import-untyped]

from contracts import (
    DataSufficiencyStatus,
    EnergyUnit,
    FuelType,
    Granularity,
    ProfileMeterFileInput,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.ingestion import (
    PROVINCIAL_GAS_HHV_MJ_PER_M3,
    extract_utility_bill_pdf,
    profile_meter_file,
    profile_meter_file_tool,
)


def _make_daily_weather_series(
    start: date,
    temps_c: list[float],
) -> WeatherSeries:
    points = tuple(
        WeatherPoint(
            timestamp=datetime(d.year, d.month, d.day, 0, 0, tzinfo=UTC),
            temperature_c=temp,
        )
        for offset, temp in enumerate(temps_c)
        for d in [start + timedelta(days=offset)]
    )
    end_d = start + timedelta(days=len(temps_c))
    return WeatherSeries(
        weather_series_id="wx-test",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="test-station",
            latitude=43.05,
            longitude=-76.15,
            attribution="Test weather",
        ),
        start_date=start,
        end_date=end_d,
        points=points,
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )


def test_hourly_ami_full_year_dst_and_sufficiency(tmp_path: Path) -> None:
    # Full 2024 leap year in America/New_York including spring-forward & fall-back
    rows = ["Timestamp,Usage (kWh)"]
    start_utc = datetime(2024, 1, 1, 5, 0, tzinfo=UTC)
    for h in range(8784):
        ts_utc = start_utc + timedelta(hours=h)
        rows.append(f"{ts_utc.isoformat()},{12.0 + (h % 24) * 0.5}")
    path = tmp_path / "ami_2024.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path, source_timezone="America/New_York")
    assert profile.granularity == Granularity.HOURLY
    assert profile.sufficiency.passed is True
    assert profile.sufficiency.observed_hours == 8784
    assert profile.sufficiency.min_required_hours == 7884  # ceil(365 * 24 * 0.90)

    # Naive fall-back repeated hour (2024-11-03 01:00:00 appears TWICE in local time)
    fb_rows = [
        "Timestamp,Usage (kWh)",
        "2024-11-03 00:00:00,10.0",
        "2024-11-03 01:00:00,11.0",  # EDT -> 05:00Z
        "2024-11-03 01:00:00,12.0",  # EST -> 06:00Z (must NOT collide!)
        "2024-11-03 02:00:00,13.0",  # EST -> 07:00Z
        "2024-11-03 03:00:00,14.0",  # EST -> 08:00Z
    ]
    fb_path = tmp_path / "dst_fallback.csv"
    fb_path.write_text("\n".join(fb_rows), encoding="utf-8")

    fb_profile = profile_meter_file(
        fb_path, source_timezone="America/New_York", min_required_days=1
    )
    assert fb_profile.granularity == Granularity.HOURLY
    assert fb_profile.normalized_series is not None
    assert len(fb_profile.normalized_series.points) == 5
    assert [p.value for p in fb_profile.normalized_series.points] == [
        10.0,
        11.0,
        12.0,
        13.0,
        14.0,
    ]
    assert fb_profile.normalized_series.points[1].timestamp == datetime(
        2024, 11, 3, 5, 0, tzinfo=UTC
    )
    assert fb_profile.normalized_series.points[2].timestamp == datetime(
        2024, 11, 3, 6, 0, tzinfo=UTC
    )


def test_hourly_ami_fails_closed_below_90_pct_coverage(tmp_path: Path) -> None:
    rows = ["Timestamp,Usage (kWh)"]
    start = datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    for h in range(8760):
        # Drop 1000 hours (>10% missing) -> 7760 valid < 7884 required
        val = "N/A" if h < 1000 else f"{10.0 + (h % 5):.1f}"
        rows.append(f"{(start + timedelta(hours=h)).isoformat()},{val}")
    path = tmp_path / "ami_gappy.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(path)))
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.profile is not None
    assert out.profile.sufficiency.passed is False
    assert out.profile.sufficiency.observed_hours == 7760
    assert out.profile.sufficiency.min_required_hours == 7884
    assert out.profile.sufficiency.remediation_guidance is not None
    assert "7760" in out.profile.sufficiency.remediation_guidance


def test_peak_kw_and_peak_kva_csv_and_pdf_extraction(tmp_path: Path) -> None:
    rows = [
        "Service Start,Service End,Usage (kWh),Peak Demand (kW),Peak Demand (kVA)",
        *[
            f"2024-{m:02d}-01,{2024 if m < 12 else 2025}-{m + 1 if m < 12 else 1:02d}-01,"
            f"{1000 + m * 10},{20.0 + m:.1f},{25.0 + m * 1.2:.1f}"
            for m in range(1, 13)
        ],
    ]
    csv_path = tmp_path / "peaks.csv"
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(csv_path)
    assert profile.peak_kw_column == "peak_kw"
    assert profile.peak_kva_column == "peak_kva"
    assert profile.detected_peak_kw == pytest.approx(32.0)
    assert profile.detected_peak_kva == pytest.approx(39.4)
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[0].peak_kw == pytest.approx(21.0)
    assert profile.normalized_series.points[0].peak_kva == pytest.approx(26.2)

    # PDF table bill extraction with both kW and kVA
    pdf_path = tmp_path / "peak_bill.pdf"
    doc = SimpleDocTemplate(str(pdf_path), pagesize=letter)
    styles = getSampleStyleSheet()
    tbl_rows = [
        ["Service Start", "Service End", "Usage (kWh)", "Peak kW", "Peak kVA", "Total Cost"],
        ["2024-01-01", "2024-02-01", "1200", "24.5", "30.8", "$190.00"],
        ["2024-02-01", "2024-03-01", "1150", "22.0", "27.5", "$180.00"],
    ]
    tbl = Table(tbl_rows)
    tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    doc.build([Paragraph("Provider: Ontario Hydro Test", styles["Heading2"]), tbl])

    pdf_res = extract_utility_bill_pdf(pdf_path)
    assert pdf_res.rows[0].peak_kw == pytest.approx(24.5)
    assert pdf_res.rows[0].peak_kva == pytest.approx(30.8)

    pdf_profile = profile_meter_file(pdf_path)
    assert pdf_profile.detected_peak_kw == pytest.approx(24.5)
    assert pdf_profile.detected_peak_kva == pytest.approx(30.8)

    # Text summary bill with kVA demand
    sum_pdf = tmp_path / "summary_kva.pdf"
    c = canvas.Canvas(str(sum_pdf), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Service Period: 2024-05-01 to 2024-06-01")
    c.drawString(72, 700, "Total Usage: 1,500 kWh")
    c.drawString(72, 680, "Billed Demand: 42.5 kVA")
    c.showPage()
    c.save()

    sum_res = extract_utility_bill_pdf(sum_pdf)
    assert sum_res.rows[0].peak_kva == pytest.approx(42.5)
    assert sum_res.rows[0].peak_kw is None


@pytest.mark.parametrize(
    ("region", "expected_key"),
    [
        ("ON", "CA-ON"),
        ("QC", "CA-QC"),
        ("BC", "CA-BC"),
        ("AB", "CA-AB"),
        ("MB", "CA-MB"),
        ("SK", "CA-SK"),
    ],
)
def test_canadian_provincial_gas_hhv_normalization(
    tmp_path: Path, region: str, expected_key: str
) -> None:
    rows = ["Date,Gas Usage (m3)"] + [f"2024-{m:02d}-01,100" for m in range(1, 13)]
    path = tmp_path / f"gas_{region}.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path, country_code="CA", region_code=region)
    assert profile.normalized_series is not None
    expected_factor = PROVINCIAL_GAS_HHV_MJ_PER_M3[expected_key] / 3.6
    assert profile.normalized_series.fuel_type == FuelType.NATURAL_GAS
    assert profile.normalized_series.source_unit == EnergyUnit.M3
    assert profile.normalized_series.hhv_region == expected_key
    assert profile.normalized_series.hhv_factor_kwh_per_unit == pytest.approx(expected_factor)
    assert profile.normalized_series.points[0].value == pytest.approx(100.0 * expected_factor)
    assert any(
        r.step == "unit_conversion" and expected_key in r.description for r in profile.audit_trail
    )


def test_inline_base64_csv_and_bad_base64_error() -> None:
    csv_text = "\n".join(
        ["Date,Usage (kWh)"] + [f"2024-{m:02d}-01,{900 + m * 15}" for m in range(1, 13)]
    )
    b64 = base64.b64encode(csv_text.encode("utf-8")).decode("ascii")
    out = profile_meter_file_tool(
        ProfileMeterFileInput(inline_content_base64=b64, filename="uploaded_bills.csv")
    )
    assert out.status == ToolStatus.OK
    assert out.profile is not None
    assert out.profile.file_path.startswith("raw/elec_src_")
    assert out.profile.file_path.endswith(".csv")
    assert "uploaded_bills" not in out.profile.file_path

    bad_out = profile_meter_file_tool(
        ProfileMeterFileInput(inline_content_base64="not-valid-base64!!!", filename="bad.csv")
    )
    assert bad_out.status == ToolStatus.ERROR


def test_section9_whole_building_electricity_zero_to_null(tmp_path: Path) -> None:
    start = date(2024, 1, 1)
    rows = ["Date,Usage (kWh)"]
    for i in range(365):
        d = start + timedelta(days=i)
        val = 0.0 if 50 <= i < 55 else 45.0 + (i % 7)
        rows.append(f"{d.isoformat()},{val}")
    path = tmp_path / "wb_elec_zeros.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path, fuel_type="electricity", meter_scope="whole_building")
    assert profile.normalized_series is not None
    nulled = [p for p in profile.normalized_series.points if p.value is None]
    assert len(nulled) == 5
    assert profile.missing_interval_count == 5
    assert any(r.step == "zero_electricity_to_null" for r in profile.audit_trail)
    assert any(g.reason == "zero_electricity_to_null" for g in profile.sufficiency.date_gaps)
    assert len(profile.zero_dropout_spans) == 1
    assert profile.zero_dropout_spans[0].converted_to_null is True


def test_section9_submeter_cross_channel_companion_dropout_fails_closed(tmp_path: Path) -> None:
    start = date(2024, 1, 1)
    rows = ["Date,hvac_kwh,overall_kwh,refrigerator_kwh"]
    for i in range(365):
        d = start + timedelta(days=i)
        if 100 <= i < 157:  # 57-day zero-filled communication outage across all channels
            rows.append(f"{d.isoformat()},0.0,0.0,0.0")
        elif i < 50:  # warm-season near-zero standby (~0.002) preserved
            rows.append(f"{d.isoformat()},0.002,25.0,1.5")
        else:
            rows.append(f"{d.isoformat()},8.0,32.0,1.5")
    path = tmp_path / "submeter_dropout.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    out = profile_meter_file_tool(
        ProfileMeterFileInput(
            file_path=str(path),
            column_hints={"timestamp": "Date", "value": "hvac_kwh", "unit": "kWh"},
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
    # Near-zero standby preserved
    assert out.profile.normalized_series is not None
    assert out.profile.normalized_series.points[0].value == pytest.approx(0.002)


def test_section9_weather_disambiguates_cold_dropout_vs_warm_seasonal_zero(
    tmp_path: Path,
) -> None:
    start = date(2024, 1, 1)
    temps_c: list[float] = []
    rows = ["Date,Gas (therms)"]
    for i in range(365):
        d = start + timedelta(days=i)
        if 15 <= i < 25:  # 10 cold days in January (2 degC) after active heating -> dropout!
            temps_c.append(2.0)
            rows.append(f"{d.isoformat()},0.0")
        elif 180 <= i < 210:  # 30 warm days in July (24 degC) -> valid seasonal zero!
            temps_c.append(24.0)
            rows.append(f"{d.isoformat()},0.0")
        elif i < 100 or i > 300:
            temps_c.append(3.0)
            rows.append(f"{d.isoformat()},40.0")
        else:
            temps_c.append(22.0)
            rows.append(f"{d.isoformat()},5.0")

    path = tmp_path / "gas_weather_check.csv"
    path.write_text("\n".join(rows), encoding="utf-8")
    wx = _make_daily_weather_series(start, temps_c)

    profile = profile_meter_file(
        path,
        fuel_type=FuelType.NATURAL_GAS,
        meter_scope="whole_building",
        weather_series=wx,
    )
    by_class = {s.classification: s for s in profile.zero_dropout_spans}
    assert "suspected_meter_dropout" in by_class
    assert by_class["suspected_meter_dropout"].converted_to_null is True
    assert by_class["suspected_meter_dropout"].zero_days == 10
    assert "valid_seasonal_zero" in by_class
    assert by_class["valid_seasonal_zero"].converted_to_null is False
    assert by_class["valid_seasonal_zero"].zero_days == 30

    assert any(g.reason == "suspected_meter_dropout" for g in profile.sufficiency.date_gaps)
    assert profile.normalized_series is not None
    # January zero-dropout nulled; July warm zero preserved
    assert profile.normalized_series.points[18].value is None
    assert profile.normalized_series.points[190].value == pytest.approx(0.0)
    assert profile.sufficiency.remediation_guidance is not None
    assert "suspected_meter_dropout" in profile.sufficiency.remediation_guidance
    assert "preserved" in profile.sufficiency.remediation_guidance.lower()
