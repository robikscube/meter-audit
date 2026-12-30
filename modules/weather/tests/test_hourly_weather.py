"""Unit tests for V2.1 hourly weather adapters, DST/timezone alignment, and cascade."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from contracts import (
    FetchWeatherInput,
    Granularity,
    LocationQuery,
    ToolStatus,
    WeatherSeries,
)
from modules.weather import (
    CandidateStation,
    EcccGeometClient,
    LocationResolutionError,
    NoaaGhcnhClient,
    ResolvedLocation,
    WeatherClientConfig,
    align_observation_to_hour_utc,
    build_weather_series_from_hourly,
    expected_hourly_timestamps,
    fetch_weather,
    fetch_weather_with_cascade,
    parse_eccc_hourly_geojson,
    parse_ghcnh_temperature,
    parse_noaa_hourly_csv,
)
from modules.weather.eccc_geomet import ECCC_HOURLY_ATTRIBUTION, parse_eccc_stations_geojson
from modules.weather.tests.conftest import make_nasa_power_payload

ALLOWED_WEATHER_HOSTS = frozenset(
    {
        "power.larc.nasa.gov",
        "www.ncei.noaa.gov",
        "ncei.noaa.gov",
        "api.weather.gc.ca",
        "re.jrc.ec.europa.eu",
    }
)


def _make_noaa_hourly_csv(
    rows: Sequence[tuple[str, str, float, float, float | str, str, str, str, str]],
) -> str:
    header = (
        "STATION,NAME,LATITUDE,LONGITUDE,ELEVATION,DATE,REPORT_TYPE,"
        "temperature,temperature_Quality_Code"
    )
    lines = [header]
    for row in rows:
        lines.append(",".join(f'"{col}"' for col in row))
    return "\n".join(lines)


def _eccc_hourly_feature(
    *,
    station_id: str,
    utc_date: str | None = None,
    local_date: str | None = None,
    temp: float | None = None,
    temp_flag: str = "",
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-75.669, 45.322]},
        "properties": {
            "CLIMATE_IDENTIFIER": station_id,
            "UTC_DATE": utc_date,
            "LOCAL_DATE": local_date,
            "TEMP": temp,
            "TEMP_FLAG": temp_flag,
        },
    }


def test_expected_hourly_timestamps_utc_leap_and_dst() -> None:
    utc_hours = expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2))
    assert len(utc_hours) == 48
    assert utc_hours[0] == datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    assert utc_hours[-1] == datetime(2024, 1, 2, 23, 0, tzinfo=UTC)

    leap_hours = expected_hourly_timestamps(date(2024, 2, 28), date(2024, 3, 1))
    assert len(leap_hours) == 72

    # 2024-03-10 is US spring-forward (23 h) + 2024-03-11 (24 h) = 47 UTC hours.
    spring = expected_hourly_timestamps(
        date(2024, 3, 10),
        date(2024, 3, 11),
        timezone="America/New_York",
    )
    assert len(spring) == 47
    assert spring[0] == datetime(2024, 3, 10, 5, 0, tzinfo=UTC)
    assert spring[-1] == datetime(2024, 3, 12, 3, 0, tzinfo=UTC)
    assert all(spring[i] - spring[i - 1] == timedelta(hours=1) for i in range(1, len(spring)))

    # 2024-11-03 is US fall-back (25 h) + 2024-11-04 (24 h) = 49 strictly increasing UTC hours.
    fall = expected_hourly_timestamps(
        date(2024, 11, 3),
        date(2024, 11, 4),
        timezone="America/New_York",
    )
    assert len(fall) == 49
    assert fall[0] == datetime(2024, 11, 3, 4, 0, tzinfo=UTC)
    assert fall[-1] == datetime(2024, 11, 5, 4, 0, tzinfo=UTC)
    assert all(fall[i] > fall[i - 1] for i in range(1, len(fall)))

    with pytest.raises(ValueError, match="strictly greater"):
        expected_hourly_timestamps(date(2024, 1, 2), date(2024, 1, 2))
    with pytest.raises(LocationResolutionError, match="Invalid IANA timezone"):
        expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2), timezone="Mars/Olympus")


def test_align_observation_to_hour_utc() -> None:
    hr_exact, off_exact = align_observation_to_hour_utc(datetime(2024, 1, 1, 12, 0, tzinfo=UTC))
    assert hr_exact == datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    assert off_exact == 0.0

    hr_up, off_up = align_observation_to_hour_utc(datetime(2024, 1, 1, 12, 54, tzinfo=UTC))
    assert hr_up == datetime(2024, 1, 1, 13, 0, tzinfo=UTC)
    assert off_up == 360.0

    hr_down, off_down = align_observation_to_hour_utc(datetime(2024, 1, 1, 12, 15, tzinfo=UTC))
    assert hr_down == datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    assert off_down == 900.0


def test_parse_ghcnh_temperature_qc_and_sentinels() -> None:
    assert parse_ghcnh_temperature("25.5", "1") == (25.5, 0)
    assert parse_ghcnh_temperature("-12.0", "5") == (-12.0, 0)
    assert parse_ghcnh_temperature(0.0, "1") == (0.0, 0)
    assert parse_ghcnh_temperature("10.0", "0") == (10.0, 1)
    assert parse_ghcnh_temperature("10.0", "C") == (10.0, 1)
    assert parse_ghcnh_temperature("10.0", "I") == (10.0, 1)
    assert parse_ghcnh_temperature("5.0", "") == (5.0, 2)

    # Sentinels, bad QC codes, out-of-range, blanks
    for bad_temp, bad_qc in (
        (None, "1"),
        ("", "1"),
        ("   ", "1"),
        ("999.9", "1"),
        ("-999.9", "1"),
        ("9999", "1"),
        ("-9999", "1"),
        ("-999", "1"),
        ("10.0", "2"),  # suspect
        ("10.0", "3"),  # erroneous
        ("10.0", "6"),  # legacy suspect
        ("10.0", "7"),  # legacy erroneous
        ("10.0", "9"),  # missing QC
        ("10.0", "M"),  # missing flag
        ("80.0", "1"),  # 80 °C > 70 °C bound
        ("-95.0", "1"),  # -95 °C < -90 °C bound
        ("abc", "1"),
    ):
        assert parse_ghcnh_temperature(bad_temp, bad_qc) == (None, None), (
            f"Expected rejection for ({bad_temp!r}, {bad_qc!r})"
        )


def test_parse_noaa_hourly_csv_snapping_tiebreak_and_summary_skip() -> None:
    csv_text = _make_noaa_hourly_csv(
        [
            # Exact :00 observation wins over :12
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T12:12:00",
                "FM-16",
                "2.0",
                "1",
            ),
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T12:00:00",
                "FM-15",
                "1.5",
                "1",
            ),
            # Routine :54 snaps to 13:00Z; invalid :58 sentinel must NOT overwrite valid :54
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T12:54:00",
                "FM-15",
                "-3.5",
                "1",
            ),
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T12:58:00",
                "FM-16",
                "999.9",
                "9",
            ),
            # Equal offset (6 min): QC '1' beats QC '0'
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T14:06:00",
                "FM-15",
                "4.0",
                "0",
            ),
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T13:54:00",
                "FM-15",
                "4.5",
                "1",
            ),
            # Hour with only invalid reading -> recorded as None
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T15:00:00",
                "FM-15",
                "1.0",
                "3",
            ),
            # Summary-of-day rows must be ignored completely
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T23:59:00",
                "SOD",
                "50.0",
                "1",
            ),
            (
                "USW00014771",
                "SYR AP",
                43.11,
                -76.10,
                125.0,
                "2024-01-01T23:59:00",
                "SOM",
                "50.0",
                "1",
            ),
        ]
    )
    parsed = parse_noaa_hourly_csv(csv_text)
    station, hourly = parsed["USW00014771"]
    assert station.provider == "noaa_ghcnh"
    assert station.station_id == "USW00014771"
    assert hourly[datetime(2024, 1, 1, 12, 0, tzinfo=UTC)] == pytest.approx(1.5)
    assert hourly[datetime(2024, 1, 1, 13, 0, tzinfo=UTC)] == pytest.approx(-3.5)
    assert hourly[datetime(2024, 1, 1, 14, 0, tzinfo=UTC)] == pytest.approx(4.5)
    assert hourly[datetime(2024, 1, 1, 15, 0, tzinfo=UTC)] is None
    assert datetime(2024, 1, 2, 0, 0, tzinfo=UTC) not in hourly


def test_noaa_hourly_dst_spring_forward_alignment() -> None:
    # 2024-03-10..2024-03-11 in America/New_York -> 47 UTC hours (ends 2024-03-12T03:00Z).
    expected_hours = expected_hourly_timestamps(
        date(2024, 3, 10),
        date(2024, 3, 11),
        timezone="America/New_York",
    )
    rows: list[tuple[str, str, float, float, float | str, str, str, str, str]] = []
    for idx, ts in enumerate(expected_hours):
        temp_val = "999.9" if idx in {5, 10} else f"{(idx - 10) * 0.5:.1f}"
        qc_val = "9" if idx in {5, 10} else "1"
        rows.append(
            (
                "USW00014771",
                "SYRACUSE AP",
                43.1111,
                -76.1039,
                125.9,
                ts.strftime("%Y-%m-%dT%H:%M:%S"),
                "FM-15",
                temp_val,
                qc_val,
            )
        )

    csv_text = _make_noaa_hourly_csv(rows)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host in ALLOWED_WEATHER_HOSTS
        assert request.url.params["dataset"] == "global-historical-climatology-network-hourly"
        assert "temperature" in request.url.params["dataTypes"]
        assert request.url.params["startDate"] == "2024-03-10"
        assert request.url.params["endDate"] == "2024-03-12"
        return httpx.Response(200, text=csv_text)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    noaa = NoaaGhcnhClient(client=client)
    series = noaa.fetch_hourly_station_series(
        CandidateStation(
            provider="noaa_ghcnh",
            station_id="USW00014771",
            latitude=43.1111,
            longitude=-76.1039,
        ),
        ResolvedLocation(latitude=43.0481, longitude=-76.1474, country_code="US"),
        date(2024, 3, 10),
        date(2024, 3, 11),
        timezone="America/New_York",
    )

    assert series.granularity == Granularity.HOURLY
    assert series.timezone == "America/New_York"
    assert series.expected_interval_count == 47
    assert len(series.points) == 47
    assert series.missing_temperature_count == 2
    assert series.missing_temperature_pct == pytest.approx((2 / 47) * 100.0, abs=1e-2)
    assert series.coverage_pct == pytest.approx(100.0 - series.missing_temperature_pct, abs=1e-2)
    assert series.source_tier == "ground_station"
    assert series.points[5].temperature_c is None
    assert series.points[10].temperature_c is None
    assert WeatherSeries.model_validate_json(series.model_dump_json()) == series


def test_nasa_power_hourly_fetch_sentinels_tz_and_cache(tmp_path: Path) -> None:
    expected = expected_hourly_timestamps(
        date(2024, 1, 1),
        date(2024, 1, 2),
        timezone="America/Toronto",
    )
    t2m: dict[str, float | int | None] = {
        ts.strftime("%Y%m%d%H"): round(-5.0 + 0.25 * idx, 2) for idx, ts in enumerate(expected)
    }
    t2m[expected[0].strftime("%Y%m%d%H")] = -999
    t2m[expected[1].strftime("%Y%m%d%H")] = -777.0  # custom fill_value
    t2m[expected[2].strftime("%Y%m%d%H")] = 90.0  # above 70 °C bound
    del t2m[expected[3].strftime("%Y%m%d%H")]  # omitted

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "power.larc.nasa.gov"
        calls.append(request.url.path)
        if request.url.path == "/api/temporal/hourly/point":
            assert request.url.params["time-standard"] == "UTC"
            assert request.url.params["start"] == "20240101"
            assert request.url.params["end"] == "20240103"  # padded for EST evening hours
            return httpx.Response(200, json=make_nasa_power_payload(t2m, fill_value=-777.0))
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -2.0, "20240102": -1.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = WeatherClientConfig(
        cache_dir=tmp_path,
        timezone="America/Toronto",
        enable_station_matching=False,
    )
    hourly_req = FetchWeatherInput(
        location=LocationQuery(latitude=43.6532, longitude=-79.3832, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.HOURLY,
    )
    out = fetch_weather(hourly_req, config=cfg, http_client=client)
    out_cached = fetch_weather(hourly_req, config=cfg, http_client=client)

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series == out_cached.weather_series
    series = out.weather_series
    assert series.granularity == Granularity.HOURLY
    assert series.timezone == "America/Toronto"
    assert series.expected_interval_count == 48
    assert series.missing_temperature_count == 4
    assert series.missing_temperature_pct == pytest.approx((4 / 48) * 100.0, abs=1e-2)
    assert all(pt.temperature_c is None for pt in series.points[:4])
    assert series.points[4].temperature_c == pytest.approx(-4.0)

    # Daily request for same dates must NOT hit hourly cache entry.
    daily_req = FetchWeatherInput(
        location=LocationQuery(latitude=43.6532, longitude=-79.3832, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    daily_out = fetch_weather(daily_req, config=cfg, http_client=client)
    assert daily_out.status == ToolStatus.OK
    assert calls == ["/api/temporal/hourly/point", "/api/temporal/daily/point"]


def test_nasa_power_hourly_all_missing_and_invalid_tz(tmp_path: Path) -> None:
    expected = expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2))
    t2m = {ts.strftime("%Y%m%d%H"): -999.0 for ts in expected}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=make_nasa_power_payload(t2m))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.HOURLY,
    )
    insufficient = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )
    assert insufficient.status == ToolStatus.INSUFFICIENT_DATA
    assert insufficient.weather_series is not None
    assert insufficient.weather_series.missing_temperature_pct == 100.0

    bad_tz = fetch_weather(
        req,
        config=WeatherClientConfig(
            cache_dir=tmp_path,
            timezone="Invalid/Zone",
            enable_station_matching=False,
        ),
        http_client=client,
    )
    assert bad_tz.status == ToolStatus.VALIDATION_ERROR
    assert bad_tz.weather_series is None


def test_eccc_hourly_station_discovery_parsing_and_pagination() -> None:
    stations_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-75.669, 45.322]},
                "properties": {
                    "CLIMATE_IDENTIFIER": "6106001",
                    "STATION_NAME": "OTTAWA INTL A",
                    "ELEVATION": 114.0,
                    "HOURLY_FIRST_DATE": "2010-01-01 00:00:00",
                    "HOURLY_LAST_DATE": "2026-01-01 00:00:00",
                },
            }
        ],
    }
    stations = parse_eccc_stations_geojson(stations_payload, granularity=Granularity.HOURLY)
    assert len(stations) == 1
    assert stations[0].active_start == date(2010, 1, 1)

    parsed_local = parse_eccc_hourly_geojson(
        {
            "type": "FeatureCollection",
            "features": [
                _eccc_hourly_feature(
                    station_id="6106001",
                    utc_date="2024-01-01T00:00:00Z",
                    temp=-6.2,
                ),
                _eccc_hourly_feature(
                    station_id="6106001",
                    utc_date="2024-01-01T01:00:00Z",
                    temp=-5.0,
                    temp_flag="M",  # marked missing
                ),
                _eccc_hourly_feature(
                    station_id="6106001",
                    utc_date=None,
                    local_date="2023-12-31 21:00:00",  # 02:00Z in America/Toronto (EST)
                    temp=-4.8,
                ),
                _eccc_hourly_feature(
                    station_id="6106001",
                    utc_date="2024-01-01T03:00:00Z",
                    temp=-999.0,  # sentinel
                ),
            ],
        },
        station_timezone="America/Toronto",
    )
    assert parsed_local[datetime(2024, 1, 1, 0, 0, tzinfo=UTC)] == pytest.approx(-6.2)
    assert parsed_local[datetime(2024, 1, 1, 1, 0, tzinfo=UTC)] is None
    assert parsed_local[datetime(2024, 1, 1, 2, 0, tzinfo=UTC)] == pytest.approx(-4.8)
    assert parsed_local[datetime(2024, 1, 1, 3, 0, tzinfo=UTC)] is None

    expected_hours = expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2))
    first_page_features = [
        _eccc_hourly_feature(
            station_id="6106001",
            utc_date=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            temp=round(-10.0 + 0.1 * idx, 2),
        )
        for idx, ts in enumerate(expected_hours[:24])
    ]
    second_page_features = [
        _eccc_hourly_feature(
            station_id="6106001",
            utc_date=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            temp=round(-10.0 + 0.1 * (idx + 24), 2),
        )
        for idx, ts in enumerate(expected_hours[24:])
    ]

    seen_offsets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.weather.gc.ca"
        assert request.url.path == "/collections/climate-hourly/items"
        offset = request.url.params["offset"]
        seen_offsets.append(offset)
        if offset == "0":
            return httpx.Response(
                200,
                json={
                    "type": "FeatureCollection",
                    "features": first_page_features,
                    "links": [
                        {
                            "rel": "next",
                            "href": (
                                "https://api.weather.gc.ca/collections/climate-hourly/items"
                                "?f=json&CLIMATE_IDENTIFIER=6106001&offset=24&limit=24"
                            ),
                        }
                    ],
                },
            )
        if offset == "24":
            return httpx.Response(
                200,
                json={"type": "FeatureCollection", "features": second_page_features, "links": []},
            )
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "links": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    eccc = EcccGeometClient(client=client)
    series = eccc.fetch_station_series(
        stations[0],
        ResolvedLocation(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        date(2024, 1, 1),
        date(2024, 1, 2),
        Granularity.HOURLY,
        page_limit=24,
    )

    assert seen_offsets == ["0", "24"]
    assert series.station.provider == "eccc_geomet"
    assert series.station.attribution == ECCC_HOURLY_ATTRIBUTION
    assert series.station.distance_km is not None and series.station.distance_km > 0.0
    assert series.expected_interval_count == 48
    assert series.missing_temperature_count == 0
    assert series.is_tmy is False


def test_hourly_cascade_us_multistation_and_nasa_fallback(tmp_path: Path) -> None:
    expected = expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2))
    rows_gappy_and_good: list[tuple[str, str, float, float, float | str, str, str, str, str]] = []
    for idx, ts in enumerate(expected):
        stamp = ts.strftime("%Y-%m-%dT%H:%M:%S")
        # Near station misses 6/48 = 12.5% (> 10% threshold)
        temp_a = "999.9" if idx < 6 else "2.0"
        qc_a = "9" if idx < 6 else "1"
        rows_gappy_and_good.append(
            ("USW00000001", "NEAR GAPPY", 43.05, -76.15, 120.0, stamp, "FM-15", temp_a, qc_a)
        )
        rows_gappy_and_good.append(
            ("USW00000002", "AP GOOD", 43.11, -76.10, 125.0, stamp, "FM-15", "3.0", "1")
        )

    def handler_noaa_fallback(request: httpx.Request) -> httpx.Response:
        assert request.url.host in ALLOWED_WEATHER_HOSTS
        assert request.url.params["dataset"] == "global-historical-climatology-network-hourly"
        return httpx.Response(200, text=_make_noaa_hourly_csv(rows_gappy_and_good))

    client = httpx.Client(transport=httpx.MockTransport(handler_noaa_fallback))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.HOURLY,
    )
    out = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, max_missing_pct=10.0),
        http_client=client,
    )
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider == "noaa_ghcnh"
    assert out.weather_series.station.station_id == "USW00000001"
    assert out.weather_series.source_tier == "ground_station_gap_filled"
    assert out.weather_series.backup_station_ids == ("USW00000002",)
    assert out.weather_series.missing_temperature_count == 0
    assert out.weather_series.coverage_pct == 100.0
    assert out.weather_series.expected_interval_count == 48
    assert out.weather_series.station.fallback_reason is not None
    assert "USW00000002" in out.weather_series.station.fallback_reason
    assert "filled 6" in out.weather_series.station.fallback_reason

    # Now fail NOAA completeness -> cascade to NASA POWER hourly
    nasa_t2m = {ts.strftime("%Y%m%d%H"): 1.5 for ts in expected}
    gappy_rows = [
        (
            "USW00000001",
            "ONLY GAPPY",
            43.05,
            -76.15,
            120.0,
            ts.strftime("%Y-%m-%dT%H:%M:%S"),
            "FM-15",
            "999.9",
            "9",
        )
        for ts in expected[:12]
    ]
    seen_hosts: list[str] = []

    def handler_to_nasa(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        assert request.url.host in ALLOWED_WEATHER_HOSTS
        if request.url.host == "www.ncei.noaa.gov":
            return httpx.Response(200, text=_make_noaa_hourly_csv(gappy_rows))
        assert request.url.path == "/api/temporal/hourly/point"
        return httpx.Response(200, json=make_nasa_power_payload(nasa_t2m))

    client2 = httpx.Client(transport=httpx.MockTransport(handler_to_nasa))
    out2 = fetch_weather_with_cascade(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path / "run2", max_missing_pct=10.0),
        http_client=client2,
    )
    assert seen_hosts == ["www.ncei.noaa.gov", "power.larc.nasa.gov"]
    assert out2.status == ToolStatus.OK
    assert out2.weather_series is not None
    assert out2.weather_series.station.provider == "nasa_power"
    assert out2.weather_series.source_tier == "satellite_fallback"
    assert out2.weather_series.expected_interval_count == 48
    assert out2.weather_series.station.fallback_reason is not None
    assert "USW00000001" in out2.weather_series.station.fallback_reason


def test_hourly_cascade_canada_eccc_to_noaa_to_nasa_and_other_country(tmp_path: Path) -> None:
    expected = expected_hourly_timestamps(date(2024, 1, 1), date(2024, 1, 2))
    nasa_t2m = {ts.strftime("%Y%m%d%H"): -4.0 for ts in expected}
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        assert request.url.host in ALLOWED_WEATHER_HOSTS
        if request.url.host in {"api.weather.gc.ca", "www.ncei.noaa.gov"}:
            return httpx.Response(503)
        return httpx.Response(200, json=make_nasa_power_payload(nasa_t2m))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    ca_req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.HOURLY,
    )
    out = fetch_weather_with_cascade(
        ca_req,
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

    gb_hosts: list[str] = []

    def gb_handler(request: httpx.Request) -> httpx.Response:
        gb_hosts.append(request.url.host)
        return httpx.Response(
            200,
            json=make_nasa_power_payload(nasa_t2m, latitude=51.5, longitude=-0.12),
        )

    gb_out = fetch_weather_with_cascade(
        FetchWeatherInput(
            location=LocationQuery(latitude=51.5074, longitude=-0.1278, country_code="GB"),
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 2),
            granularity=Granularity.HOURLY,
        ),
        config=WeatherClientConfig(cache_dir=tmp_path / "gb"),
        http_client=httpx.Client(transport=httpx.MockTransport(gb_handler)),
    )
    assert gb_hosts == ["power.larc.nasa.gov"]
    assert gb_out.status == ToolStatus.OK
    assert gb_out.weather_series is not None
    assert gb_out.weather_series.station.fallback_reason is None


def test_build_weather_series_from_hourly_enforces_bounds() -> None:
    station = CandidateStation(
        provider="noaa_ncei",
        station_id="TEST_STN",
        latitude=43.1,
        longitude=-76.1,
    )
    series = build_weather_series_from_hourly(
        station=station,
        hourly_temps_c={
            datetime(2024, 1, 1, 0, 0, tzinfo=UTC): 2.0,
            datetime(2024, 1, 1, 1, 0, tzinfo=UTC): -999.0,  # sentinel rejected
            datetime(2024, 1, 1, 2, 0, tzinfo=UTC): 95.0,  # above 70 °C rejected
        },
        target_latitude=43.05,
        target_longitude=-76.15,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        attribution="test",
    )
    assert series.expected_interval_count == 48
    assert series.points[0].temperature_c == 2.0
    assert series.points[1].temperature_c is None
    assert series.points[2].temperature_c is None
    assert series.missing_temperature_count == 47
    assert series.missing_temperature_pct == pytest.approx((47 / 48) * 100.0, abs=1e-2)
