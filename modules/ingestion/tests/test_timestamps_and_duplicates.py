"""Tests for timestamp parsing, timezone/DST handling, duplicates, and granularity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contracts import DataSufficiencyStatus, Granularity
from modules.ingestion import TimestampNormalizationError, profile_meter_file


def test_billing_start_end_periods_and_long_period_flag(tmp_path: Path) -> None:
    rows = [
        "Service Start,Service End,Usage (kWh)",
        "2024-01-01,2024-02-01,1000",
        "2024-02-01,2024-03-01,950",
        "2024-03-01,2024-05-20,2400",  # 80 days > 70-day CalTRACK threshold
        "2024-05-20,2024-06-20,880",
        "2024-06-20,2024-07-20,920",
        "2024-07-20,2024-08-20,960",
        "2024-08-20,2024-09-20,910",
        "2024-09-20,2024-10-20,890",
        "2024-10-20,2024-11-20,970",
        "2024-11-20,2024-12-20,1050",
        "2024-12-20,2025-01-20,1120",
    ]
    path = tmp_path / "billing_periods.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.granularity == Granularity.MONTHLY
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[0].end_timestamp == datetime(2024, 2, 1, tzinfo=UTC)
    assert profile.sufficiency.status == DataSufficiencyStatus.WARNING
    assert any(r.step == "billing_period_flag" for r in profile.audit_trail)


def test_dayfirst_disambiguation_and_ambiguity_warning(tmp_path: Path) -> None:
    # Unambiguous DD/MM/YYYY because day 15 > 12
    eu_rows = ["Date,Usage (kWh)"] + [
        f"15/{m:02d}/2024,{800 + m * 10}" for m in range(1, 13)
    ]
    eu_path = tmp_path / "ddmmyyyy.csv"
    eu_path.write_text("\n".join(eu_rows), encoding="utf-8")
    eu_profile = profile_meter_file(eu_path)
    assert eu_profile.date_start.day == 15
    assert eu_profile.date_start.month == 1
    assert any(r.step == "date_format_detection" for r in eu_profile.audit_trail)

    # Ambiguous dates where both day and month <= 12
    amb_rows = ["Date,Usage (kWh)"] + [
        f"01/{m:02d}/2024,{800 + m * 10}" for m in range(1, 13)
    ]
    amb_path = tmp_path / "ambiguous_dates.csv"
    amb_path.write_text("\n".join(amb_rows), encoding="utf-8")
    amb_profile = profile_meter_file(amb_path)
    assert any(r.step == "date_format_ambiguity" for r in amb_profile.audit_trail)


def test_timezone_localization_and_dst_transitions(tmp_path: Path) -> None:
    # Includes America/New_York spring-forward nonexistent (2024-03-10 02:30)
    # and fall-back ambiguous (2024-11-03 01:30) local timestamps.
    rows = ["Timestamp,Usage (kWh)"]
    base = datetime(2024, 3, 5, 1, 30)
    for i in range(10):
        dt = base + timedelta(days=i)
        if i == 5:
            dt = datetime(2024, 3, 10, 2, 30)  # nonexistent in America/New_York
        rows.append(f"{dt.strftime('%Y-%m-%d %H:%M:%S')},{100 + i}")
    rows.append("2024-11-03 01:30:00,115")  # ambiguous in America/New_York

    path = tmp_path / "dst_daily.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path, source_timezone="America/New_York", min_required_days=5)
    assert profile.normalized_series is not None
    assert profile.normalized_series.source_timezone == "America/New_York"
    assert all(p.timestamp.tzinfo == UTC for p in profile.normalized_series.points)
    dst_rec = next(r for r in profile.audit_trail if r.step == "dst_adjustment")
    assert dst_rec.affected_rows == 2


def test_exact_duplicate_timestamps_collapsed_and_logged(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    for i in range(12):
        d = f"2024-{i + 1:02d}-01"
        rows.append(f"{d},{500 + i * 10}")
        if i in {2, 5}:
            rows.append(f"{d},{500 + i * 10}")  # exact duplicate
    path = tmp_path / "exact_dups.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    assert len(profile.normalized_series.points) == 12
    assert profile.sufficiency.passed is True
    dup_rec = next(r for r in profile.audit_trail if r.step == "duplicate_handling")
    assert dup_rec.affected_rows == 2


def test_conflicting_duplicate_timestamps_flag_and_error_policies(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    for i in range(12):
        d = f"2024-{i + 1:02d}-01"
        rows.append(f"{d},{500 + i * 10}")
    rows.append("2024-04-01,999")  # conflicts with 530

    path = tmp_path / "conflict_dups.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    # Default 'flag' policy quarantines conflicting reading as null + fails sufficiency
    profile = profile_meter_file(path)
    assert profile.normalized_series is not None
    conflict_pt = next(
        p for p in profile.normalized_series.points if p.timestamp.month == 4
    )
    assert conflict_pt.value is None
    assert conflict_pt.is_outlier is True
    assert profile.sufficiency.passed is False
    assert profile.sufficiency.status == DataSufficiencyStatus.FAIL
    assert any("conflicting duplicate" in r.lower() for r in profile.sufficiency.reasons)
    assert any(r.step == "duplicate_conflict" for r in profile.audit_trail)

    # Strict 'error' policy raises TimestampNormalizationError
    with pytest.raises(TimestampNormalizationError, match="Conflicting duplicate"):
        profile_meter_file(path, duplicate_conflict_policy="error")


def test_unsorted_rows_sorted_chronologically(tmp_path: Path) -> None:
    rows = [
        "Date,Usage (kWh)",
        "2024-03-01,300",
        "2024-01-01,100",
        "2024-02-01,200",
    ]
    path = tmp_path / "unsorted.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path, min_required_days=30)
    assert profile.normalized_series is not None
    vals = [p.value for p in profile.normalized_series.points]
    assert vals == [100.0, 200.0, 300.0]
    assert any(r.step == "chronological_sort" for r in profile.audit_trail)


def test_hourly_ami_accepted_and_sub_hourly_rejected(tmp_path: Path) -> None:
    hourly_rows = ["Timestamp,Usage (kWh)"]
    base = datetime(2024, 1, 1, 0, 0)
    for h in range(48):
        hourly_rows.append(f"{(base + timedelta(hours=h)).isoformat()},{10.5 + h * 0.1}")
    hourly_path = tmp_path / "hourly.csv"
    hourly_path.write_text("\n".join(hourly_rows), encoding="utf-8")

    hourly_profile = profile_meter_file(hourly_path, min_required_days=2)
    assert hourly_profile.granularity == Granularity.HOURLY
    assert hourly_profile.sufficiency.observed_hours == 48
    assert hourly_profile.sufficiency.min_required_hours == 44  # ceil(2 * 24 * 0.90)
    assert hourly_profile.sufficiency.passed is True

    sub_rows = ["Timestamp,Usage (kWh)"]
    for q in range(48):
        sub_rows.append(f"{(base + timedelta(minutes=15 * q)).isoformat()},{2.5 + q * 0.05}")
    sub_path = tmp_path / "fifteen_min.csv"
    sub_path.write_text("\n".join(sub_rows), encoding="utf-8")

    with pytest.raises(TimestampNormalizationError, match="sub-hourly"):
        profile_meter_file(sub_path)
