"""Unit tests for deterministic period weather summaries and Pre-vs-Post comparisons."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from contracts import (
    Granularity,
    PeriodWeatherSummary,
    WeatherComparisonSummary,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.weather import (
    BASE_TEMPERATURE_C,
    compare_weather_periods,
    summarize_weather_period,
)


def _make_station() -> WeatherStationMetadata:
    return WeatherStationMetadata(
        provider="nasa_power",
        station_id="NASA-TEST",
        latitude=43.0481,
        longitude=-76.1474,
        elevation_m=120.0,
        attribution="Test attribution",
    )


def _build_series(
    *,
    granularity: Granularity,
    points: tuple[WeatherPoint, ...],
    start_date: date,
    end_date: date,
    timezone: str = "UTC",
    expected_interval_count: int | None = None,
    weather_series_id: str = "wx-test",
) -> WeatherSeries:
    missing_count = sum(1 for pt in points if pt.temperature_c is None)
    missing_pct = round((missing_count / len(points)) * 100.0, 4)
    return WeatherSeries(
        weather_series_id=weather_series_id,
        granularity=granularity,
        station=_make_station(),
        start_date=start_date,
        end_date=end_date,
        timezone=timezone,
        expected_interval_count=expected_interval_count,
        points=points,
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
    )


def test_daily_summary_exact_stats_and_roundtrip() -> None:
    assert BASE_TEMPERATURE_C == 18.0
    points = (
        WeatherPoint(timestamp=datetime(2023, 1, 1, tzinfo=UTC), temperature_c=10.0),
        WeatherPoint(timestamp=datetime(2023, 1, 2, tzinfo=UTC), temperature_c=18.0),
        WeatherPoint(timestamp=datetime(2023, 1, 3, tzinfo=UTC), temperature_c=23.0),
        WeatherPoint(timestamp=datetime(2023, 1, 4, tzinfo=UTC), temperature_c=15.0),
    )
    series = _build_series(
        granularity=Granularity.DAILY,
        points=points,
        start_date=date(2023, 1, 1),
        end_date=date(2023, 1, 4),
        expected_interval_count=4,
    )
    summary = summarize_weather_period(series)

    assert summary.period_start == date(2023, 1, 1)
    assert summary.period_end == date(2023, 1, 4)
    assert summary.observed_intervals == 4
    assert summary.expected_intervals == 4
    assert summary.coverage_pct == 100.0
    assert summary.mean_temp_c == pytest.approx(16.5)
    assert summary.min_temp_c == pytest.approx(10.0)
    assert summary.max_temp_c == pytest.approx(23.0)
    # HDD: (18-10) + 0 + 0 + (18-15) = 11.0
    assert summary.hdd_18c == pytest.approx(11.0)
    # CDD: 0 + 0 + (23-18) + 0 = 5.0
    assert summary.cdd_18c == pytest.approx(5.0)
    assert PeriodWeatherSummary.model_validate_json(summary.model_dump_json()) == summary


def test_hourly_summary_aggregates_daily_mean_before_degree_days() -> None:
    # Day 1 (UTC): 12h at 10 C + 12h at 26 C -> daily mean = 18.0 C -> 0 HDD, 0 CDD
    # (If computed hourly-without-daily-mean, it would wrongly yield 4 HDD and 4 CDD!)
    # Day 2 (UTC): 24h at 12 C -> daily mean = 12.0 C -> 6.0 HDD, 0 CDD
    day1_start = datetime(2023, 4, 1, 0, 0, tzinfo=UTC)
    day2_start = datetime(2023, 4, 2, 0, 0, tzinfo=UTC)
    points = tuple(
        [
            WeatherPoint(
                timestamp=day1_start + timedelta(hours=h),
                temperature_c=10.0 if h < 12 else 26.0,
            )
            for h in range(24)
        ]
        + [
            WeatherPoint(
                timestamp=day2_start + timedelta(hours=h),
                temperature_c=12.0,
            )
            for h in range(24)
        ]
    )
    series = _build_series(
        granularity=Granularity.HOURLY,
        points=points,
        start_date=date(2023, 4, 1),
        end_date=date(2023, 4, 2),
        expected_interval_count=48,
    )
    summary = summarize_weather_period(series)

    assert summary.observed_intervals == 48
    assert summary.coverage_pct == 100.0
    assert summary.mean_temp_c == pytest.approx(15.0)
    assert summary.min_temp_c == pytest.approx(10.0)
    assert summary.max_temp_c == pytest.approx(26.0)
    assert summary.hdd_18c == pytest.approx(6.0)
    assert summary.cdd_18c == pytest.approx(0.0)


def test_hourly_summary_respects_iana_timezone_and_falls_back_to_utc() -> None:
    # 2023-07-01 00:00Z .. 03:00Z -> 2023-06-30 20:00..23:00 EDT (America/New_York)
    # 2023-07-01 04:00Z .. 07:00Z -> 2023-07-01 00:00..03:00 EDT
    # In EDT: June 30 mean = 10 C (HDD=8), July 1 mean = 22 C (CDD=4)
    # In UTC: July 1 mean = 16 C (HDD=2, CDD=0)
    base = datetime(2023, 7, 1, 0, 0, tzinfo=UTC)
    points = tuple(
        WeatherPoint(
            timestamp=base + timedelta(hours=h),
            temperature_c=10.0 if h < 4 else 22.0,
        )
        for h in range(8)
    )
    series_ny = _build_series(
        granularity=Granularity.HOURLY,
        points=points,
        start_date=date(2023, 6, 30),
        end_date=date(2023, 7, 1),
        timezone="America/New_York",
        expected_interval_count=8,
    )
    summary_ny = summarize_weather_period(series_ny)
    assert summary_ny.hdd_18c == pytest.approx(8.0)
    assert summary_ny.cdd_18c == pytest.approx(4.0)

    series_bad_tz = _build_series(
        granularity=Granularity.HOURLY,
        points=points,
        start_date=date(2023, 7, 1),
        end_date=date(2023, 7, 2),
        timezone="Mars/Olympus_Mons",
        expected_interval_count=8,
    )
    summary_utc_fallback = summarize_weather_period(series_bad_tz)
    assert summary_utc_fallback.hdd_18c == pytest.approx(2.0)
    assert summary_utc_fallback.cdd_18c == pytest.approx(0.0)


def test_monthly_summary_weights_by_calendar_days_including_leap_february() -> None:
    # 2024 is a leap year: Jan=31d, Feb=29d, Jul=31d
    points = (
        WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=0.0),
        WeatherPoint(timestamp=datetime(2024, 2, 1, tzinfo=UTC), temperature_c=8.0),
        WeatherPoint(timestamp=datetime(2024, 7, 1, tzinfo=UTC), temperature_c=23.0),
    )
    series = _build_series(
        granularity=Granularity.MONTHLY,
        points=points,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 7, 31),
        timezone="America/New_York",  # Verify UTC month anchor is preserved
        expected_interval_count=3,
    )
    summary = summarize_weather_period(series)

    # HDD = (18-0)*31 + (18-8)*29 = 558 + 290 = 848.0
    # CDD = (23-18)*31 = 155.0
    assert summary.observed_intervals == 3
    assert summary.expected_intervals == 3
    assert summary.coverage_pct == 100.0
    assert summary.mean_temp_c == pytest.approx((0.0 + 8.0 + 23.0) / 3.0, abs=1e-4)
    assert summary.hdd_18c == pytest.approx(848.0)
    assert summary.cdd_18c == pytest.approx(155.0)
    assert PeriodWeatherSummary.model_validate_json(summary.model_dump_json()) == summary


def test_partial_and_all_null_series_have_zero_imputation() -> None:
    partial_points = (
        WeatherPoint(timestamp=datetime(2023, 3, 1, tzinfo=UTC), temperature_c=10.0),
        WeatherPoint(timestamp=datetime(2023, 3, 2, tzinfo=UTC), temperature_c=None),
        WeatherPoint(timestamp=datetime(2023, 3, 3, tzinfo=UTC), temperature_c=20.0),
        WeatherPoint(timestamp=datetime(2023, 3, 4, tzinfo=UTC), temperature_c=None),
    )
    partial = _build_series(
        granularity=Granularity.DAILY,
        points=partial_points,
        start_date=date(2023, 3, 1),
        end_date=date(2023, 3, 4),
        expected_interval_count=None,
    )
    partial_summary = summarize_weather_period(partial)
    assert partial_summary.observed_intervals == 2
    assert partial_summary.expected_intervals is None
    assert partial_summary.coverage_pct == pytest.approx(50.0)
    assert partial_summary.mean_temp_c == pytest.approx(15.0)
    assert partial_summary.hdd_18c == pytest.approx(8.0)
    assert partial_summary.cdd_18c == pytest.approx(2.0)

    all_null_points = (
        WeatherPoint(timestamp=datetime(2023, 3, 1, tzinfo=UTC), temperature_c=None),
        WeatherPoint(timestamp=datetime(2023, 3, 2, tzinfo=UTC), temperature_c=None),
    )
    all_null = _build_series(
        granularity=Granularity.DAILY,
        points=all_null_points,
        start_date=date(2023, 3, 1),
        end_date=date(2023, 3, 2),
        expected_interval_count=2,
    )
    null_summary = summarize_weather_period(all_null)
    assert null_summary.observed_intervals == 0
    assert null_summary.expected_intervals == 2
    assert null_summary.coverage_pct == 0.0
    assert null_summary.mean_temp_c is None
    assert null_summary.min_temp_c is None
    assert null_summary.max_temp_c is None
    assert null_summary.hdd_18c is None
    assert null_summary.cdd_18c is None
    assert PeriodWeatherSummary.model_validate_json(null_summary.model_dump_json()) == null_summary


def test_compare_weather_periods_warmer_colder_similar_and_null() -> None:
    pre = _build_series(
        weather_series_id="pre",
        granularity=Granularity.DAILY,
        points=(
            WeatherPoint(timestamp=datetime(2023, 1, 1, tzinfo=UTC), temperature_c=10.0),
            WeatherPoint(timestamp=datetime(2023, 1, 2, tzinfo=UTC), temperature_c=12.0),
            WeatherPoint(timestamp=datetime(2023, 1, 3, tzinfo=UTC), temperature_c=20.0),
        ),
        start_date=date(2023, 1, 1),
        end_date=date(2023, 1, 3),
    )
    post_warmer = _build_series(
        weather_series_id="post-warm",
        granularity=Granularity.DAILY,
        points=(
            WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=14.0),
            WeatherPoint(timestamp=datetime(2024, 1, 2, tzinfo=UTC), temperature_c=16.0),
            WeatherPoint(timestamp=datetime(2024, 1, 3, tzinfo=UTC), temperature_c=24.0),
        ),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
    )
    cmp_warmer = compare_weather_periods(pre, post_warmer)
    assert cmp_warmer.mean_temp_delta_c == pytest.approx(4.0)
    assert cmp_warmer.hdd_18c_delta == pytest.approx(-8.0)
    assert cmp_warmer.cdd_18c_delta == pytest.approx(4.0)
    assert "warmer" in cmp_warmer.summary_note
    assert "fewer HDD18" in cmp_warmer.summary_note
    assert "more CDD18" in cmp_warmer.summary_note
    assert WeatherComparisonSummary.model_validate_json(cmp_warmer.model_dump_json()) == cmp_warmer

    # Reverse: colder Post period
    cmp_colder = compare_weather_periods(post_warmer, pre)
    assert cmp_colder.mean_temp_delta_c == pytest.approx(-4.0)
    assert cmp_colder.hdd_18c_delta == pytest.approx(8.0)
    assert cmp_colder.cdd_18c_delta == pytest.approx(-4.0)
    assert "colder" in cmp_colder.summary_note
    assert "more HDD18" in cmp_colder.summary_note
    assert "fewer CDD18" in cmp_colder.summary_note
    assert WeatherComparisonSummary.model_validate_json(cmp_colder.model_dump_json()) == cmp_colder

    # Similar Post period (exact zero delta)
    cmp_similar = compare_weather_periods(pre, pre)
    assert cmp_similar.mean_temp_delta_c == 0.0
    assert cmp_similar.hdd_18c_delta == 0.0
    assert cmp_similar.cdd_18c_delta == 0.0
    assert "similar" in cmp_similar.summary_note
    assert "unchanged HDD18" in cmp_similar.summary_note

    # Repeating decimals verify rounding validator tolerance (<= 1e-3)
    pre_rep = _build_series(
        weather_series_id="pre-rep",
        granularity=Granularity.DAILY,
        points=(
            WeatherPoint(timestamp=datetime(2023, 2, 1, tzinfo=UTC), temperature_c=1.0),
            WeatherPoint(timestamp=datetime(2023, 2, 2, tzinfo=UTC), temperature_c=2.0),
            WeatherPoint(timestamp=datetime(2023, 2, 3, tzinfo=UTC), temperature_c=4.0),
        ),
        start_date=date(2023, 2, 1),
        end_date=date(2023, 2, 3),
    )
    post_rep = _build_series(
        weather_series_id="post-rep",
        granularity=Granularity.DAILY,
        points=(
            WeatherPoint(timestamp=datetime(2024, 2, 1, tzinfo=UTC), temperature_c=1.123456),
            WeatherPoint(timestamp=datetime(2024, 2, 2, tzinfo=UTC), temperature_c=2.654321),
            WeatherPoint(timestamp=datetime(2024, 2, 3, tzinfo=UTC), temperature_c=4.999999),
        ),
        start_date=date(2024, 2, 1),
        end_date=date(2024, 2, 3),
    )
    cmp_rep = compare_weather_periods(pre_rep, post_rep)
    assert cmp_rep.mean_temp_delta_c is not None
    assert cmp_rep.pre.mean_temp_c is not None
    assert cmp_rep.post.mean_temp_c is not None
    assert (
        abs((cmp_rep.post.mean_temp_c - cmp_rep.pre.mean_temp_c) - cmp_rep.mean_temp_delta_c)
        <= 1e-3
    )

    # All-null Post period -> None deltas
    all_null = _build_series(
        weather_series_id="post-null",
        granularity=Granularity.DAILY,
        points=(
            WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=None),
            WeatherPoint(timestamp=datetime(2024, 1, 2, tzinfo=UTC), temperature_c=None),
        ),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
    )
    cmp_null = compare_weather_periods(pre, all_null)
    assert cmp_null.mean_temp_delta_c is None
    assert cmp_null.hdd_18c_delta is None
    assert cmp_null.cdd_18c_delta is None
    assert "Insufficient" in cmp_null.summary_note
    assert WeatherComparisonSummary.model_validate_json(cmp_null.model_dump_json()) == cmp_null
