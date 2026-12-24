"""Tests for missing intervals, outlier/flatline detection, negatives, and sufficiency."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from contracts import DataSufficiencyStatus, Granularity
from modules.ingestion import profile_meter_file


def test_clean_365_day_series_passes_sufficiency(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    start = date(2024, 1, 1)
    for i in range(365):
        rows.append(f"{(start + timedelta(days=i)).isoformat()},{40.0 + (i % 7)}")
    path = tmp_path / "daily_clean.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.granularity == Granularity.DAILY
    assert profile.total_intervals == 365
    assert profile.missing_interval_count == 0
    assert profile.sufficiency.passed is True
    assert profile.sufficiency.status == DataSufficiencyStatus.PASS


def test_missing_intervals_never_interpolated_and_fail_sufficiency(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    for m in range(1, 13):
        if m in {3, 7}:
            continue  # omitted calendar months
        val = "N/A" if m == 5 else str(800 + m * 10)
        rows.append(f"2024-{m:02d}-01,{val}")
    path = tmp_path / "monthly_gaps.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.total_intervals == 12
    assert profile.missing_interval_count == 3  # Mar, Jul omitted + May N/A
    assert profile.sufficiency.passed is False
    assert profile.sufficiency.status == DataSufficiencyStatus.FAIL
    assert profile.normalized_series is not None
    may_pt = next(p for p in profile.normalized_series.points if p.timestamp.month == 5)
    assert may_pt.value is None  # Golden Rule: no interpolation!
    assert any(r.step == "gap_detection" for r in profile.audit_trail)
    assert any(r.step == "missing_value_sanitization" for r in profile.audit_trail)


def test_mad_outlier_flagged_while_preserving_original_value(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    for m in range(1, 13):
        val = 15000.0 if m == 6 else 1000.0 + (m % 3) * 15.0
        rows.append(f"2024-{m:02d}-01,{val}")
    path = tmp_path / "mad_outlier.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    june_pt = next(p for p in profile.normalized_series.points if p.timestamp.month == 6)
    assert june_pt.is_outlier is True
    assert june_pt.value == pytest.approx(15000.0)  # preserved, never altered!
    assert june_pt.timestamp in profile.outlier_timestamps
    assert profile.sufficiency.status == DataSufficiencyStatus.WARNING
    assert any(r.step == "outlier_detection" for r in profile.audit_trail)


def test_iqr_fallback_when_mad_is_zero(tmp_path: Path) -> None:
    # 7 months at 0 (MAD == 0), 4 moderate winter months, 1 extreme spike.
    values = [40, 35, 0, 0, 0, 0, 0, 0, 0, 30, 45, 500]
    rows = ["Date,Gas (therms)"] + [
        f"2024-{m:02d}-01,{v}" for m, v in enumerate(values, start=1)
    ]
    path = tmp_path / "seasonal_gas.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    dec_pt = profile.normalized_series.points[-1]
    assert dec_pt.is_outlier is True
    assert dec_pt.timestamp in profile.outlier_timestamps
    outlier_rec = next(r for r in profile.audit_trail if r.step == "outlier_detection")
    assert "IQR" in outlier_rec.description


def test_negative_values_flagged_not_zero_clipped(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    for m in range(1, 13):
        val = -120.0 if m == 4 else 900.0 + m * 5.0
        rows.append(f"2024-{m:02d}-01,{val}")
    path = tmp_path / "negative.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    apr_pt = next(p for p in profile.normalized_series.points if p.timestamp.month == 4)
    assert apr_pt.value is None  # not clipped to 0.0!
    assert apr_pt.is_outlier is True
    assert apr_pt.timestamp in profile.outlier_timestamps
    assert any(r.step == "negative_value_flag" for r in profile.audit_trail)


def test_flatline_and_estimated_read_flags(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh),Read Type"]
    for m in range(1, 13):
        val = 750.0 if m in {4, 5, 6, 7} else 800.0 + m * 10.0
        flag = "Estimated" if m in {5, 6} else "Actual"
        rows.append(f"2024-{m:02d}-01,{val},{flag}")
    path = tmp_path / "flatline_est.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    est_points = [p for p in profile.normalized_series.points if p.is_estimated]
    assert len(est_points) == 2
    assert profile.sufficiency.status == DataSufficiencyStatus.WARNING
    assert any(r.step == "flatline_detection" for r in profile.audit_trail)
    assert any(r.step == "estimated_read_flag" for r in profile.audit_trail)
