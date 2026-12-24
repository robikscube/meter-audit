"""Unit tests for deterministic airport station matching and daily alignment."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from contracts import Granularity
from modules.weather.station_matching import (
    CandidateStation,
    StationMatchConfig,
    bounding_box_for_radius,
    build_weather_series_from_daily,
    compute_date_overlap_ratio,
    rank_candidate_stations,
)


def test_bounding_box_for_radius_valid_wgs84() -> None:
    min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(43.0481, -76.1474, 80.0)
    assert min_lat < 43.0481 < max_lat
    assert min_lon < -76.1474 < max_lon
    assert min_lat >= -90.0 and max_lat <= 90.0
    assert min_lon >= -180.0 and max_lon <= 180.0


def test_date_overlap_ratio_cases() -> None:
    assert compute_date_overlap_ratio(date(2024, 1, 1), date(2024, 1, 10), None, None) == 1.0
    assert (
        compute_date_overlap_ratio(
            date(2024, 1, 1),
            date(2024, 1, 10),
            date(2020, 1, 1),
            date(2025, 1, 1),
        )
        == 1.0
    )
    assert (
        compute_date_overlap_ratio(
            date(2024, 1, 1),
            date(2024, 1, 10),
            date(2024, 1, 6),
            date(2024, 1, 20),
        )
        == pytest.approx(0.5)
    )
    assert (
        compute_date_overlap_ratio(
            date(2024, 1, 1),
            date(2024, 1, 10),
            date(2020, 1, 1),
            date(2023, 12, 31),
        )
        == 0.0
    )


def test_rank_stations_radius_elevation_and_overlap() -> None:
    candidates = [
        # Very close, but huge elevation mismatch (800m delta -> +16km penalty)
        CandidateStation(
            provider="noaa_ncei",
            station_id="HIGH_NEAR",
            latitude=43.06,
            longitude=-76.15,
            elevation_m=920.0,
            active_start=date(2020, 1, 1),
            active_end=date(2025, 12, 31),
        ),
        # Slightly farther (~5km), exact elevation match, full active overlap
        CandidateStation(
            provider="noaa_ncei",
            station_id="MATCH_AIRPORT",
            latitude=43.09,
            longitude=-76.14,
            elevation_m=125.0,
            active_start=date(2015, 1, 1),
            active_end=date(2025, 12, 31),
        ),
        # Partial overlap (only half the requested period -> +25km penalty)
        CandidateStation(
            provider="noaa_ncei",
            station_id="PARTIAL_SPAN",
            latitude=43.05,
            longitude=-76.15,
            elevation_m=120.0,
            active_start=date(2024, 1, 1),
            active_end=date(2024, 1, 5),
        ),
        # Outside 80km radius -> excluded
        CandidateStation(
            provider="noaa_ncei",
            station_id="TOO_FAR",
            latitude=44.5,
            longitude=-76.15,
            elevation_m=120.0,
        ),
        # Zero date overlap -> excluded
        CandidateStation(
            provider="noaa_ncei",
            station_id="RETIRED",
            latitude=43.05,
            longitude=-76.15,
            elevation_m=120.0,
            active_start=date(1990, 1, 1),
            active_end=date(2010, 12, 31),
        ),
    ]

    ranked = rank_candidate_stations(
        candidates,
        target_latitude=43.0481,
        target_longitude=-76.1474,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 10),
        target_elevation_m=120.0,
        config=StationMatchConfig(max_radius_km=80.0, top_k=3),
    )

    assert [item.station.station_id for item in ranked] == [
        "MATCH_AIRPORT",
        "HIGH_NEAR",
        "PARTIAL_SPAN",
    ]
    assert ranked[0].elevation_delta_m == 5.0
    assert ranked[1].elevation_delta_m == 800.0
    assert ranked[2].overlap_ratio == pytest.approx(0.5)


def test_build_weather_series_monthly_aggregation() -> None:
    station = CandidateStation(
        provider="noaa_ncei",
        station_id="USW00014771",
        latitude=43.1111,
        longitude=-76.1039,
        elevation_m=125.9,
    )
    daily = {
        date(2024, 1, 1): -4.0,
        date(2024, 1, 2): -2.0,
        date(2024, 1, 3): None,
        # 2024-02 intentionally completely missing -> month must be None
    }
    series = build_weather_series_from_daily(
        station=station,
        daily_temps_c=daily,
        target_latitude=43.0481,
        target_longitude=-76.1474,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 2, 28),
        granularity=Granularity.MONTHLY,
        attribution="NOAA test",
    )

    assert series.is_tmy is False
    assert [p.timestamp for p in series.points] == [
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 2, 1, tzinfo=UTC),
    ]
    assert series.points[0].temperature_c == pytest.approx(-3.0)
    assert series.points[1].temperature_c is None
    assert series.missing_temperature_count == 1
    assert series.missing_temperature_pct == 50.0


def test_station_match_config_validation() -> None:
    with pytest.raises(ValueError, match="max_radius_km"):
        StationMatchConfig(max_radius_km=0.0)
    with pytest.raises(ValueError, match="top_k"):
        StationMatchConfig(top_k=0)
    with pytest.raises(ValueError, match="max_missing_pct"):
        StationMatchConfig(max_missing_pct=150.0)
