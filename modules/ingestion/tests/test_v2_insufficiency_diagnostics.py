"""V2 tests for Section 8 actionable insufficiency diagnostics and Syracuse Figshare 27155988."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from contracts import DataSufficiencyStatus, DateGap, Granularity, MeterProfile, ZeroDropoutSpan
from modules.ingestion import profile_meter_file

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SYRACUSE_DIR = _REPO_ROOT / "evals" / "datasets" / "cache" / "syracuse"


def test_syracuse_daily_341_1_before_actionable_diagnostics() -> None:
    csv_path = _SYRACUSE_DIR / "daily_341_1_before.csv"
    if not csv_path.exists():
        pytest.skip("Syracuse cache file not present locally.")

    profile = profile_meter_file(
        csv_path,
        column_hints={"timestamp": "date", "value": "overall_kwh", "unit": "kWh"},
    )
    suff = profile.sufficiency

    assert profile.granularity == Granularity.DAILY
    assert suff.passed is False
    assert suff.status == DataSufficiencyStatus.FAIL
    assert suff.observed_billing_periods is None
    assert suff.min_required_billing_periods is None

    # Exact leading (12 days) and trailing (11 days) null blocks preserved without imputation,
    # plus 47 exact 0.0 whole-building electricity days in 2022-04-06..2022-06-01 converted to
    # null per PRD Section 9 / CalTRACK §2.2.1.4 (10 intervening days carry ~0.000051 kWh).
    expected_zero_windows = (
        (date(2022, 4, 6), date(2022, 4, 10), 5),
        (date(2022, 4, 12), date(2022, 4, 16), 5),
        (date(2022, 4, 18), date(2022, 4, 24), 7),
        (date(2022, 4, 26), date(2022, 4, 30), 5),
        (date(2022, 5, 2), date(2022, 5, 6), 5),
        (date(2022, 5, 8), date(2022, 5, 9), 2),
        (date(2022, 5, 11), date(2022, 5, 16), 6),
        (date(2022, 5, 18), date(2022, 5, 19), 2),
        (date(2022, 5, 21), date(2022, 5, 24), 4),
        (date(2022, 5, 26), date(2022, 5, 29), 4),
        (date(2022, 5, 31), date(2022, 6, 1), 2),
    )
    expected_gaps = (
        DateGap(
            gap_start=date(2021, 8, 2),
            gap_end=date(2021, 8, 13),
            missing_days=12,
            reason="explicit_missing",
        ),
        *(
            DateGap(
                gap_start=start_d,
                gap_end=end_d,
                missing_days=days,
                reason="zero_electricity_to_null",
            )
            for start_d, end_d, days in expected_zero_windows
        ),
        DateGap(
            gap_start=date(2022, 6, 4),
            gap_end=date(2022, 6, 14),
            missing_days=11,
            reason="explicit_missing",
        ),
    )
    expected_spans = tuple(
        ZeroDropoutSpan(
            span_start=start_d,
            span_end=end_d,
            zero_days=days,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence=(
                "Whole-building electricity exact 0.0 reading(s) nulled per CalTRACK §2.2.1.4."
            ),
        )
        for start_d, end_d, days in expected_zero_windows
    )

    assert suff.observed_days == 317
    assert suff.date_gaps == expected_gaps
    assert suff.zero_dropout_spans == expected_spans
    assert profile.zero_dropout_spans == expected_spans
    # Trailing calendar months required to span 365 days from 2021-08-02 -> 2022-08-01
    assert suff.missing_calendar_months == ("2022-07", "2022-08")
    assert suff.remediation_guidance is not None
    assert "2022-07" in suff.remediation_guidance
    assert "2021-08-02 to 2021-08-13" in suff.remediation_guidance
    assert "2022-06-04 to 2022-06-14" in suff.remediation_guidance
    assert "zero_electricity_to_null" in suff.remediation_guidance

    # Golden Rule: no interpolation of explicit NaN (23) or nulled zero-dropout (47) values
    assert profile.normalized_series is not None
    null_count = sum(1 for pt in profile.normalized_series.points if pt.value is None)
    assert null_count == 70
    assert any(r.step == "zero_electricity_to_null" for r in profile.audit_trail)

    # Contract JSON round-trip
    assert MeterProfile.model_validate_json(profile.model_dump_json()) == profile


def test_syracuse_monthly_341_1_before_actionable_diagnostics() -> None:
    csv_path = _SYRACUSE_DIR / "monthly_341_1_before.csv"
    if not csv_path.exists():
        pytest.skip("Syracuse cache file not present locally.")

    profile = profile_meter_file(
        csv_path,
        column_hints={"timestamp": "month", "value": "overall_kwh", "unit": "kWh"},
    )
    suff = profile.sufficiency

    assert profile.granularity == Granularity.MONTHLY
    assert suff.passed is False
    assert suff.status == DataSufficiencyStatus.FAIL
    assert suff.observed_billing_periods == 11
    assert suff.min_required_billing_periods == 12
    assert suff.missing_calendar_months == ("2022-07",)
    assert suff.date_gaps == ()
    assert suff.remediation_guidance is not None
    assert "11 of 12" in suff.remediation_guidance
    assert "2022-07" in suff.remediation_guidance
    assert MeterProfile.model_validate_json(profile.model_dump_json()) == profile


def test_syracuse_after_files_report_missing_summer_months() -> None:
    daily_after = _SYRACUSE_DIR / "daily_341_1_after.csv"
    monthly_after = _SYRACUSE_DIR / "monthly_341_1_after.csv"
    if not (daily_after.exists() and monthly_after.exists()):
        pytest.skip("Syracuse after cache files not present locally.")

    d_profile = profile_meter_file(
        daily_after,
        column_hints={"timestamp": "date", "value": "overall_kwh", "unit": "kWh"},
    )
    assert d_profile.sufficiency.passed is False
    assert d_profile.sufficiency.date_gaps == (
        DateGap(gap_start=date(2023, 5, 9), gap_end=date(2023, 5, 9), missing_days=1),
    )
    assert d_profile.sufficiency.missing_calendar_months == ("2023-06", "2023-07", "2023-08")
    assert d_profile.sufficiency.remediation_guidance is not None
    assert "2023-06" in d_profile.sufficiency.remediation_guidance

    m_profile = profile_meter_file(
        monthly_after,
        column_hints={"timestamp": "month", "value": "overall_kwh", "unit": "kWh"},
    )
    assert m_profile.sufficiency.passed is False
    assert m_profile.sufficiency.observed_billing_periods == 10
    assert m_profile.sufficiency.min_required_billing_periods == 12
    assert m_profile.sufficiency.missing_calendar_months == ("2023-06", "2023-07")
    assert m_profile.sufficiency.remediation_guidance is not None
    assert "10 of 12" in m_profile.sufficiency.remediation_guidance


def test_synthetic_daily_interior_omitted_and_null_gaps_sorted(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"]
    start = date(2024, 1, 1)
    for i in range(365):
        d = start + timedelta(days=i)
        if date(2024, 6, 1) <= d <= date(2024, 6, 30):
            continue  # full omitted month
        if date(2024, 9, 10) <= d <= date(2024, 9, 12):
            rows.append(f"{d.isoformat()},N/A")  # null gap
            continue
        rows.append(f"{d.isoformat()},{50.0 + (i % 5)}")
    path = tmp_path / "daily_interior_gaps.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    suff = profile.sufficiency
    assert suff.missing_calendar_months == ("2024-06",)
    assert suff.date_gaps == (
        DateGap(gap_start=date(2024, 6, 1), gap_end=date(2024, 6, 30), missing_days=30),
        DateGap(gap_start=date(2024, 9, 10), gap_end=date(2024, 9, 12), missing_days=3),
    )
    assert suff.remediation_guidance is not None
    assert "2024-06" in suff.remediation_guidance


def test_synthetic_monthly_billing_windows_gap_and_null(tmp_path: Path) -> None:
    rows = [
        "Service Start,Service End,Usage (kWh)",
        "2024-01-01,2024-02-01,1000",
        "2024-02-01,2024-03-01,950",
        "2024-03-01,2024-04-01,N/A",  # null billing window
        # 2024-04-01 to 2024-05-01 omitted entirely
        "2024-05-01,2024-06-01,880",
        "2024-06-01,2024-07-01,920",
        "2024-07-01,2024-08-01,960",
        "2024-08-01,2024-09-01,910",
        "2024-09-01,2024-10-01,890",
        "2024-10-01,2024-11-01,970",
    ]
    path = tmp_path / "monthly_windows_gaps.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    suff = profile.sufficiency
    assert suff.passed is False
    assert suff.observed_billing_periods == 8
    assert suff.min_required_billing_periods == 12
    assert suff.missing_calendar_months == ("2024-03", "2024-04", "2024-12")
    assert suff.date_gaps == (
        DateGap(gap_start=date(2024, 3, 1), gap_end=date(2024, 4, 30), missing_days=61),
    )
    assert suff.remediation_guidance is not None
    assert "8 of 12" in suff.remediation_guidance


def test_clean_series_has_no_missing_months_gaps_or_remediation(tmp_path: Path) -> None:
    rows = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{900 + m * 10}" for m in range(1, 13)
    ]
    path = tmp_path / "clean_monthly.csv"
    path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(path)
    suff = profile.sufficiency
    assert suff.status == DataSufficiencyStatus.PASS
    assert suff.observed_billing_periods == 12
    assert suff.min_required_billing_periods == 12
    assert suff.missing_calendar_months == ()
    assert suff.date_gaps == ()
    assert suff.remediation_guidance is None


def test_remediation_guidance_non_empty_for_zero_dropout_only_deficit() -> None:
    from modules.ingestion.quality import _format_remediation_guidance

    single_span = (
        ZeroDropoutSpan(
            span_start=date(2024, 5, 10),
            span_end=date(2024, 5, 10),
            zero_days=1,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence="Single zero hour nulled per CalTRACK §2.2.1.4.",
        ),
    )
    msg = _format_remediation_guidance(
        Granularity.HOURLY,
        observed_days=730,
        min_required_days=365,
        observed_billing_periods=None,
        min_required_billing_periods=None,
        observed_hours=17519,
        min_required_hours=7884,
        missing_calendar_months=(),
        date_gaps=(),
        zero_dropout_spans=single_span,
        fail_reasons=(),
    )
    assert msg is not None
    assert msg != ""
    assert "2024-05-10" in msg
    assert "zero-dropout" in msg

    many_spans = tuple(
        ZeroDropoutSpan(
            span_start=date(2024, 5, d),
            span_end=date(2024, 5, d + 1),
            zero_days=2,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence="Sub-day zero reading nulled.",
        )
        for d in (1, 5, 9, 13, 17, 21)
    )
    msg_many = _format_remediation_guidance(
        Granularity.HOURLY,
        observed_days=730,
        min_required_days=365,
        observed_billing_periods=None,
        min_required_billing_periods=None,
        observed_hours=17500,
        min_required_hours=7884,
        missing_calendar_months=(),
        date_gaps=(),
        zero_dropout_spans=many_spans,
        fail_reasons=(),
    )
    assert msg_many is not None
    assert "(+1 more span(s))" in msg_many
