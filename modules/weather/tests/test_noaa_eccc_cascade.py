"""Unit tests for NOAA NCEI, ECCC GeoMet, and country-aware fallback cascade."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from contracts import FetchWeatherInput, Granularity, LocationQuery, ToolStatus
from modules.weather import (
    EcccGeometClient,
    NoaaNceiClient,
    ResolvedLocation,
    StationMatchConfig,
    WeatherClientConfig,
    fetch_weather_with_cascade,
)
from modules.weather.eccc_geomet import parse_eccc_daily_geojson, parse_eccc_stations_geojson
from modules.weather.noaa_ncei import parse_noaa_daily_csv
from modules.weather.tests.conftest import make_nasa_power_payload


def _make_noaa_csv(
    rows: Sequence[tuple[str, str, float, float, float | str, str, str, str, str]],
) -> str:
    header = "STATION,NAME,LATITUDE,LONGITUDE,ELEVATION,DATE,TAVG,TMAX,TMIN"
    lines = [header]
    for row in rows:
        lines.append(",".join(f'"{col}"' for col in row))
    return "\n".join(lines)


def _make_eccc_stations_geojson(features: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": features}


def _eccc_station_feature(
    *,
    station_id: str,
    name: str,
    lat: float,
    lon: float,
    elevation_m: float = 114.0,
    first_date: str = "2010-01-01 00:00:00",
    last_date: str = "2026-01-01 00:00:00",
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "CLIMATE_IDENTIFIER": station_id,
            "STATION_NAME": name,
            "ELEVATION": elevation_m,
            "DAILY_FIRST_DATE": first_date,
            "DAILY_LAST_DATE": last_date,
        },
    }


def _eccc_daily_feature(
    *,
    station_id: str,
    local_date: str,
    mean_temp: float | None,
    max_temp: float | None = None,
    min_temp: float | None = None,
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-75.669, 45.322]},
        "properties": {
            "CLIMATE_IDENTIFIER": station_id,
            "LOCAL_DATE": f"{local_date} 00:00:00",
            "MEAN_TEMPERATURE": mean_temp,
            "MAX_TEMPERATURE": max_temp,
            "MIN_TEMPERATURE": min_temp,
        },
    }


def test_parse_noaa_daily_csv_metric_and_tenths() -> None:
    csv_metric = _make_noaa_csv(
        [
            (
                "USW00014771",
                "SYRACUSE AIRPORT, NY",
                43.1111,
                -76.1039,
                125.9,
                "2024-01-01",
                "-2.5",
                "0.0",
                "-5.0",
            ),
            (
                "USW00014771",
                "SYRACUSE AIRPORT, NY",
                43.1111,
                -76.1039,
                125.9,
                "2024-01-02",
                "",
                "4.0",
                "-2.0",
            ),
            (
                "USW00014771",
                "SYRACUSE AIRPORT, NY",
                43.1111,
                -76.1039,
                125.9,
                "2024-01-03",
                "-999",
                "",
                "",
            ),
        ]
    )
    parsed = parse_noaa_daily_csv(csv_metric, units_metric=True)
    station, temps = parsed["USW00014771"]
    assert station.station_id == "USW00014771"
    assert station.elevation_m == 125.9
    assert temps[date(2024, 1, 1)] == pytest.approx(-2.5)
    assert temps[date(2024, 1, 2)] == pytest.approx(1.0)  # (4.0 + -2.0) / 2
    assert temps[date(2024, 1, 3)] is None

    csv_tenths = _make_noaa_csv(
        [
            (
                "USW00014771",
                "SYRACUSE AIRPORT, NY",
                43.1111,
                -76.1039,
                -9999,
                "2024-01-01",
                "52",
                "80",
                "24",
            ),
            (
                "USW00014771",
                "SYRACUSE AIRPORT, NY",
                43.1111,
                -76.1039,
                -9999,
                "2024-01-02",
                "-9999",
                "",
                "",
            ),
        ]
    )
    parsed_tenths = parse_noaa_daily_csv(csv_tenths, units_metric=False)
    station_t, temps_t = parsed_tenths["USW00014771"]
    assert station_t.elevation_m is None
    assert temps_t[date(2024, 1, 1)] == pytest.approx(5.2)
    assert temps_t[date(2024, 1, 2)] is None


def test_parse_eccc_geojson_and_pagination(tmp_path: Path) -> None:
    stations_payload = _make_eccc_stations_geojson(
        [
            _eccc_station_feature(
                station_id="6106001",
                name="OTTAWA INTL A",
                lat=45.322,
                lon=-75.669,
                elevation_m=114.0,
            ),
        ]
    )
    stations = parse_eccc_stations_geojson(stations_payload)
    assert len(stations) == 1
    assert stations[0].station_id == "6106001"
    assert stations[0].elevation_m == 114.0

    page_1 = {
        "type": "FeatureCollection",
        "features": [
            _eccc_daily_feature(station_id="6106001", local_date="2024-01-01", mean_temp=-6.5),
            _eccc_daily_feature(
                station_id="6106001",
                local_date="2024-01-02",
                mean_temp=None,
                max_temp=-2.0,
                min_temp=-10.0,
            ),
        ],
        "links": [
            {
                "rel": "next",
                "href": "https://api.weather.gc.ca/collections/climate-daily/items?offset=2&limit=2",
            }
        ],
    }
    page_2 = {
        "type": "FeatureCollection",
        "features": [
            _eccc_daily_feature(station_id="6106001", local_date="2024-01-03", mean_temp=-4.0),
        ],
        "links": [],
    }
    assert parse_eccc_daily_geojson(page_1)[date(2024, 1, 2)] == pytest.approx(-6.0)

    seen_offsets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_offsets.append(request.url.params["offset"])
        if request.url.params["offset"] == "0":
            return httpx.Response(200, json=page_1)
        return httpx.Response(200, json=page_2)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    eccc = EcccGeometClient(client=client)
    series = eccc.fetch_station_series(
        stations[0],
        ResolvedLocation(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        date(2024, 1, 1),
        date(2024, 1, 3),
        Granularity.DAILY,
        page_limit=2,
    )
    assert seen_offsets == ["0", "2"]
    assert series.station.provider == "eccc_geomet"
    assert [p.temperature_c for p in series.points] == [-6.5, -6.0, -4.0]
    assert series.missing_temperature_count == 0
    assert series.is_tmy is False


def test_us_noaa_multistation_completeness_fallback(tmp_path: Path) -> None:
    # Station A is closer (43.05), but has 2/10 = 20% missing (> 10% threshold).
    # Station B is slightly farther (43.11), and has 0/10 = 0% missing.
    rows: list[tuple[str, str, float, float, float | str, str, str, str, str]] = []
    for day in range(1, 11):
        dt = f"2024-01-{day:02d}"
        temp_a = "" if day in {3, 4} else str(float(day))
        rows.append(("USW00000001", "NEAR GAPPY", 43.05, -76.15, 120.0, dt, temp_a, "", ""))
        rows.append(
            ("USW00000002", "AIRPORT COMPLETE", 43.11, -76.10, 125.0, dt, str(float(day)), "", "")
        )

    csv_text = _make_noaa_csv(rows)
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "www.ncei.noaa.gov":
            assert "boundingBox" in request.url.params
            assert request.url.params["units"] == "metric"
            return httpx.Response(200, text=csv_text)
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 10),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, max_missing_pct=10.0),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "noaa_ghcnh"
    # Primary closer station (USW00000001) kept, days 3 & 4 gap-filled from USW00000002.
    assert out.weather_series.station.station_id == "USW00000001"
    assert out.weather_series.source_tier == "ground_station_gap_filled"
    assert out.weather_series.backup_station_ids == ("USW00000002",)
    assert out.weather_series.missing_temperature_pct == 0.0
    assert out.weather_series.coverage_pct == 100.0
    assert out.weather_series.station.fallback_reason is not None
    assert "USW00000002" in out.weather_series.station.fallback_reason
    assert "filled 2" in out.weather_series.station.fallback_reason
    assert "power.larc.nasa.gov" not in seen_hosts


def test_us_cascade_falls_back_to_nasa_power_when_noaa_incomplete(tmp_path: Path) -> None:
    # Single NOAA station has 50% missing -> must fall back to NASA POWER.
    rows = [
        ("USW00014771", "SYRACUSE AP", 43.11, -76.10, 125.0, "2024-01-01", "1.0", "", ""),
        ("USW00014771", "SYRACUSE AP", 43.11, -76.10, 125.0, "2024-01-02", "", "", ""),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.ncei.noaa.gov":
            return httpx.Response(200, text=_make_noaa_csv(rows))
        if request.url.host == "power.larc.nasa.gov":
            return httpx.Response(
                200,
                json=make_nasa_power_payload({"20240101": 1.2, "20240102": 2.4}),
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, max_missing_pct=10.0),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "nasa_power"
    assert out.weather_series.station.fallback_reason is not None
    assert "USW00014771" in out.weather_series.station.fallback_reason
    assert "50.00%" in out.weather_series.station.fallback_reason


def test_canada_cascade_eccc_to_noaa_to_nasa(tmp_path: Path) -> None:
    seen_order: list[str] = []

    def handler_eccc_to_noaa(request: httpx.Request) -> httpx.Response:
        seen_order.append(request.url.host)
        if request.url.host == "api.weather.gc.ca":
            return httpx.Response(503)
        if request.url.host == "www.ncei.noaa.gov":
            return httpx.Response(
                200,
                text=_make_noaa_csv(
                    [
                        (
                            "CA006106001",
                            "OTTAWA INTL",
                            45.32,
                            -75.67,
                            114.0,
                            "2024-01-01",
                            "-8.0",
                            "",
                            "",
                        ),
                        (
                            "CA006106001",
                            "OTTAWA INTL",
                            45.32,
                            -75.67,
                            114.0,
                            "2024-01-02",
                            "-7.5",
                            "",
                            "",
                        ),
                    ]
                ),
            )
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(handler_eccc_to_noaa))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, max_retries=0, backoff_base_seconds=0.0),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "noaa_ghcnh"
    assert out.weather_series.station.fallback_reason is not None
    assert "eccc_geomet" in out.weather_series.station.fallback_reason
    assert "cross-border" in out.weather_series.station.fallback_reason
    assert seen_order == ["api.weather.gc.ca", "www.ncei.noaa.gov"]


def test_canada_cascade_all_ground_fail_to_nasa(tmp_path: Path) -> None:
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "api.weather.gc.ca":
            return httpx.Response(500)
        if request.url.host == "www.ncei.noaa.gov":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -9.0, "20240102": -6.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, max_retries=0, backoff_base_seconds=0.0),
        http_client=client,
    )

    assert seen_hosts == ["api.weather.gc.ca", "www.ncei.noaa.gov", "power.larc.nasa.gov"]
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "nasa_power"
    assert out.weather_series.source_tier == "satellite_fallback"
    assert out.weather_series.station.fallback_reason is not None
    assert "eccc_geomet" in out.weather_series.station.fallback_reason
    assert "noaa_ghcnh" in out.weather_series.station.fallback_reason


def test_other_country_skips_station_apis(tmp_path: Path) -> None:
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(
            200,
            json=make_nasa_power_payload(
                {"20240101": 6.0, "20240102": 7.5},
                latitude=51.5,
                longitude=-0.12,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=51.5074, longitude=-0.1278, country_code="GB"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path),
        http_client=client,
    )

    assert seen_hosts == ["power.larc.nasa.gov"]
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "nasa_power"
    assert out.weather_series.station.fallback_reason is None


def test_noaa_explicit_candidate_stations_fallback() -> None:
    from modules.weather.station_matching import CandidateStation

    candidates = [
        CandidateStation(
            provider="noaa_ncei", station_id="BAD_STN", latitude=43.05, longitude=-76.15
        ),
        CandidateStation(
            provider="noaa_ncei", station_id="GOOD_STN", latitude=43.11, longitude=-76.10
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("stations") == "BAD_STN":
            return httpx.Response(500)
        return httpx.Response(
            200,
            text=_make_noaa_csv(
                [
                    ("GOOD_STN", "GOOD AP", 43.11, -76.10, 125.0, "2024-01-01", "2.0", "", ""),
                    ("GOOD_STN", "GOOD AP", 43.11, -76.10, 125.0, "2024-01-02", "3.0", "", ""),
                ]
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    noaa = NoaaNceiClient(client=client, max_retries=0, backoff_base_seconds=0.0)
    series, reasons = noaa.fetch_ranked_with_fallback(
        ResolvedLocation(latitude=43.0481, longitude=-76.1474, country_code="US"),
        date(2024, 1, 1),
        date(2024, 1, 2),
        Granularity.DAILY,
        match_config=StationMatchConfig(max_radius_km=80.0, top_k=3),
        candidate_stations=candidates,
    )

    assert series is not None
    assert series.station.station_id == "GOOD_STN"
    assert len(reasons) == 1
    assert "BAD_STN" in reasons[0]
