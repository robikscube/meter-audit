"""Tests for messy CSV/Excel loading, encoding, preambles, footers, and column mapping."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import openpyxl  # type: ignore[import-untyped]
import pytest

from contracts import EnergyUnit, Granularity
from modules.ingestion import (
    FileLoadError,
    SchemaMappingError,
    profile_meter_file,
)


def _monthly_dates(count: int = 12, start_year: int = 2024) -> list[str]:
    dates: list[str] = []
    year = start_year
    month = 1
    for _ in range(count):
        dates.append(f"{year:04d}-{month:02d}-01")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return dates


def test_utf8_bom_preamble_footer_and_audit_trail(tmp_path: Path) -> None:
    lines = [
        "Account Number:,99887766",
        "Service Address:,123 Main St",
        "",
        "Billing Date,Total Usage (kWh),Cost ($)",
    ]
    for i, d in enumerate(_monthly_dates(12)):
        lines.append(f"{d},{1000 + i * 20},{150 + i}")
    lines.append("Total,13320,1866")
    lines.append("Notes:,Estimated summary footer")

    csv_path = tmp_path / "utility_messy.csv"
    csv_path.write_bytes(("\n".join(lines)).encode("utf-8-sig"))

    profile = profile_meter_file(csv_path)

    assert profile.mapped_timestamp_column == "timestamp_start"
    assert profile.mapped_value_column == "value"
    assert "Billing Date" not in profile.detected_columns
    assert "Cost ($)" not in profile.detected_columns
    assert profile.detected_unit == EnergyUnit.KWH
    assert profile.granularity == Granularity.MONTHLY
    assert profile.total_intervals == 12
    assert profile.missing_interval_count == 0
    assert profile.sufficiency.passed is True

    steps = [r.step for r in profile.audit_trail]
    assert "encoding_detection" in steps
    assert "preamble_trim" in steps
    assert "footer_trim" in steps
    assert "column_mapping" in steps

    preamble_rec = next(r for r in profile.audit_trail if r.step == "preamble_trim")
    assert preamble_rec.affected_rows == 3
    footer_rec = next(r for r in profile.audit_trail if r.step == "footer_trim")
    assert footer_rec.affected_rows == 2


def test_semicolon_delimiter_european_decimals_and_cp1252_m3(tmp_path: Path) -> None:
    lines = ["Reading Date;Gas Volume (m³)"]
    for i, d in enumerate(_monthly_dates(12)):
        val = f"{120 + i},50"
        lines.append(f"{d};{val}")

    csv_path = tmp_path / "eu_gas.csv"
    csv_path.write_bytes("\n".join(lines).encode("cp1252"))

    profile = profile_meter_file(csv_path)
    assert profile.granularity == Granularity.MONTHLY
    assert profile.detected_unit == EnergyUnit.M3
    assert profile.normalized_series is not None
    assert profile.normalized_series.unit == EnergyUnit.KWH
    # First reading: 120.5 m³ * (38.5 / 3.6) kWh/m³
    first_val = profile.normalized_series.points[0].value
    assert first_val is not None
    assert first_val == pytest.approx(120.5 * (38.5 / 3.6), rel=1e-6)

    steps = [r.step for r in profile.audit_trail]
    assert "encoding_detection" in steps
    assert "delimiter_detection" in steps
    assert "decimal_normalization" in steps


def test_excel_multisheet_and_serial_dates_1900_and_1904(tmp_path: Path) -> None:
    for epoch_iso, origin in [
        ("1899-12-30", datetime(1899, 12, 30)),
        ("1904-01-01", datetime(1904, 1, 1)),
    ]:
        wb = openpyxl.Workbook()
        notes = wb.active
        assert notes is not None
        notes.title = "Cover Notes"
        notes.append(["Utility Export Report"])
        notes.append(["See MeterData tab for readings"])

        ws = wb.create_sheet("MeterData")
        if epoch_iso == "1904-01-01":
            wb.epoch = datetime(1904, 1, 1)
        ws.append(["Customer Name", "Acme Corp"])
        ws.append(["Date", "Electricity Consumption (kWh)"])
        for i in range(12):
            dt = datetime(2024, i + 1, 1)
            serial = (dt - origin).days
            ws.append([serial, 900.0 + i * 10.0])

        xlsx_path = tmp_path / f"meter_{epoch_iso}.xlsx"
        wb.save(xlsx_path)

        profile = profile_meter_file(xlsx_path)
        assert profile.date_start.year == 2024
        assert profile.date_start.month == 1
        assert profile.total_intervals == 12
        assert profile.sufficiency.passed is True
        steps = [r.step for r in profile.audit_trail]
        assert "sheet_selection" in steps
        assert "excel_serial_date" in steps
        if epoch_iso == "1904-01-01":
            assert "excel_epoch_detection" in steps


def test_column_hints_override_ambiguous_headers(tmp_path: Path) -> None:
    lines = ["dt_col,metric_a,metric_b"]
    for i, d in enumerate(_monthly_dates(12)):
        lines.append(f"{d},{500 + i},{1200 + i}")

    csv_path = tmp_path / "ambiguous.csv"
    csv_path.write_text("\n".join(lines), encoding="utf-8")

    # Without hints, neither metric_a nor metric_b matches consumption aliases.
    with pytest.raises(SchemaMappingError):
        profile_meter_file(csv_path)

    profile = profile_meter_file(
        csv_path,
        column_hints={"timestamp": "dt_col", "value": "metric_b", "unit": "kWh"},
    )
    assert profile.mapped_timestamp_column == "timestamp_start"
    assert profile.mapped_value_column == "value"
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[0].value == pytest.approx(1200.0)


def test_missing_value_header_ambiguity_and_file_errors(tmp_path: Path) -> None:
    # Two equally ranked ambiguous consumption columns
    csv_path = tmp_path / "two_usage_cols.csv"
    csv_path.write_text(
        "Date,Building A Usage,Building B Usage\n2024-01-01,100,200\n2024-02-01,110,210\n",
        encoding="utf-8",
    )
    with pytest.raises(SchemaMappingError, match="Ambiguous"):
        profile_meter_file(csv_path)

    # Nonexistent file
    with pytest.raises(FileLoadError, match="not found"):
        profile_meter_file(tmp_path / "does_not_exist.csv")

    # Unsupported extension
    bad_ext = tmp_path / "meter.bin"
    bad_ext.write_text("dummy", encoding="utf-8")
    with pytest.raises(FileLoadError, match="Unsupported file extension"):
        profile_meter_file(bad_ext)


def test_excel_with_datetime_cells_and_duplicate_headers(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Data"
    ws.append(["Date", "Usage (kWh)", "Note", "Note"])
    base = datetime(2024, 1, 1)
    for i in range(15):
        ws.append([base + timedelta(days=i), 50.0 + i, "ok", "extra"])
    path = tmp_path / "dup_headers.xlsx"
    wb.save(path)

    profile = profile_meter_file(path, min_required_days=10)
    # v2.8.3 strict allowlist drops unmapped free-text Note columns while preserving audit step.
    assert "Note_2" not in profile.detected_columns
    assert profile.detected_columns == ("timestamp_start", "value")
    assert any(r.step == "header_sanitization" for r in profile.audit_trail)
