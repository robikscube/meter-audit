"""Gate 2.8 Phase 2 unit tests: ECCC pagination, gap fill, GHCNh SQLite, provenance, & ISD ban."""

from __future__ import annotations

import inspect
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
    GROUND_STATION_MANDATED_PROFILES,
    CandidateStation,
    EcccGeometClient,
    NoaaGhcnhClient,
    NoaaGhcnhSqliteCache,
    ResolvedLocation,
    WeatherClientConfig,
    WeatherProviderError,
    configure_eeweather_cache,
    expected_hourly_timestamps,
    fetch_weather,
    is_eeweather_available,
)
from modules.weather.station_matching import build_weather_series_from_daily
from modules.weather.tests.conftest import make_nasa_power_payload


def _eccc_hourly_feature(station_id: str, ts_utc: datetime, temp: float | None) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-79.63, 43.68]},
        "properties": {
            "CLIMATE_IDENTIFIER": station_id,
            "UTC_DATE": ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "TEMP": temp,
            "TEMP_FLAG": "M" if temp is None else "",
        },
    }


def _eccc_stations_payload(stations: list[tuple[str, str, float, float]]) -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "CLIMATE_IDENTIFIER": sid,
                    "STATION_NAME": name,
                    "ELEVATION": 173.0,
                    "HOURLY_FIRST_DATE": "2010-01-01 00:00:00",
                    "HOURLY_LAST_DATE": "2026-12-31 00:00:00",
                },
            }
            for sid, name, lat, lon in stations
        ],
    }


def test_fetch_weather_signature_and_default_ground_station_first(tmp_path: Path) -> None:
    sig = inspect.signature(fetch_weather)
    assert "program_profile" in sig.parameters
    assert sig.parameters["program_profile"].default is None
    assert "enable_station_matching" in sig.parameters
    assert sig.parameters["enable_station_matching"].default is True

    seen_hosts: list[str] = []
    start = date(2024, 1, 1)
    end = date(2024, 1, 2)
    hours = expected_hourly_timestamps(start, end)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.path == "/collections/climate-stations/items":
            return httpx.Response(
                200,
                json=_eccc_stations_payload([("6158733", "TORONTO PEARSON INTL A", 43.68, -79.63)]),
            )
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [_eccc_hourly_feature("6158733", ts, -2.0) for ts in hours],
                "links": [],
            },
        )

    out = fetch_weather(
        FetchWeatherInput(
            location=LocationQuery(latitude=43.65, longitude=-79.38, country_code="CA"),
            start_date=start,
            end_date=end,
            granularity=Granularity.HOURLY,
            program_profile="ieso_epp_v1_2_2",
        ),
        config=WeatherClientConfig(cache_dir=tmp_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert out.status == ToolStatus.OK
    assert "power.larc.nasa.gov" not in seen_hosts
    assert seen_hosts[0] == "api.weather.gc.ca"
    assert out.weather_series is not None
    s = out.weather_series
    assert s.station.provider == "eccc_geomet"
    assert s.station_id == s.station.station_id == "6158733"
    assert s.station_name == s.station.station_name == "TORONTO PEARSON INTL A"
    assert s.latitude == s.station.latitude == 43.68
    assert s.longitude == s.station.longitude == -79.63
    assert s.distance_km == s.station.distance_km
    assert s.coverage_pct == 100.0
    assert s.source_tier == s.station.source_tier == "ground_station"
    assert s.backup_station_ids == ()
    assert s.compliance_warning is None


def test_eccc_24mo_hourly_pagination_rel_next_no_10k_truncation() -> None:
    # 2023-01-01..2024-12-31 inclusive (2024 is leap year) = 17,544 hourly intervals (> 10,000!).
    start = date(2023, 1, 1)
    end = date(2024, 12, 31)
    hours = expected_hourly_timestamps(start, end)
    assert len(hours) >= 17_520

    chunk_size = 5000
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        offset = int(request.url.params.get("offset", "0"))
        batch = hours[offset : offset + chunk_size]
        next_offset = offset + len(batch)
        links: list[dict[str, str]] = []
        if next_offset < len(hours):
            links.append(
                {
                    "rel": "next",
                    "href": (
                        "https://api.weather.gc.ca/collections/climate-hourly/items"
                        f"?f=json&CLIMATE_IDENTIFIER=6158733&offset={next_offset}&limit={chunk_size}"
                    ),
                }
            )
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [
                    _eccc_hourly_feature("6158733", ts, round((idx % 20) - 5.0, 2))
                    for idx, ts in enumerate(batch)
                ],
                "links": links,
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    eccc = EcccGeometClient(client=client)
    station = CandidateStation(
        provider="eccc_geomet",
        station_id="6158733",
        name="TORONTO PEARSON INTL A",
        latitude=43.68,
        longitude=-79.63,
    )
    series = eccc.fetch_hourly_station_series(
        station,
        ResolvedLocation(latitude=43.65, longitude=-79.38, country_code="CA"),
        start,
        end,
        page_limit=chunk_size,
    )
    assert len(seen_urls) == 4
    assert len(series.points) == len(hours)
    assert series.missing_temperature_count == 0
    assert series.coverage_pct == 100.0
    assert series.source_tier == "ground_station"


def test_eccc_pagination_offset_fallback_and_ssrf_and_max_pages() -> None:
    start = date(2024, 1, 1)
    end = date(2024, 1, 4)
    hours = expected_hourly_timestamps(start, end)  # 96 hours
    offsets: list[int] = []

    def handler_offset_fallback(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        offsets.append(offset)
        batch = hours[offset : offset + 40]
        # Omit links[rel='next'] completely to verify offset += len(features) fallback.
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [_eccc_hourly_feature("6158733", ts, 1.0) for ts in batch],
            },
        )

    station = CandidateStation(
        provider="eccc_geomet",
        station_id="6158733",
        latitude=43.68,
        longitude=-79.63,
    )
    loc = ResolvedLocation(latitude=43.65, longitude=-79.38, country_code="CA")
    series = EcccGeometClient(
        client=httpx.Client(transport=httpx.MockTransport(handler_offset_fallback))
    ).fetch_hourly_station_series(station, loc, start, end, page_limit=40)
    assert offsets == [0, 40, 80]
    assert series.missing_temperature_count == 0

    # SSRF allowlist rejects rel="next" pointing off api.weather.gc.ca.
    def handler_evil_next(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [_eccc_hourly_feature("6158733", hours[0], 1.0)],
                "links": [{"rel": "next", "href": "https://evil.example.com/steal"}],
            },
        )

    with pytest.raises(WeatherProviderError, match="SSRF egress allowlist"):
        EcccGeometClient(
            client=httpx.Client(transport=httpx.MockTransport(handler_evil_next))
        ).fetch_hourly_station_series(station, loc, start, end, page_limit=1)

    # max_pages exhaustion raises cleanly rather than silently truncating.
    def handler_never_ends(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", "0"))
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [_eccc_hourly_feature("6158733", hours[0], 1.0)],
                "links": [
                    {
                        "rel": "next",
                        "href": (
                            "https://api.weather.gc.ca/collections/climate-hourly/items"
                            f"?offset={offset + 1}"
                        ),
                    }
                ],
            },
        )

    with pytest.raises(WeatherProviderError, match="exhausted max_pages"):
        EcccGeometClient(
            client=httpx.Client(transport=httpx.MockTransport(handler_never_ends))
        ).fetch_hourly_station_series(station, loc, start, end, page_limit=1, max_pages=2)


def test_eccc_three_station_gap_filling_preserves_primary() -> None:
    start = date(2024, 1, 1)
    end = date(2024, 1, 2)
    hours = expected_hourly_timestamps(start, end)  # 48 hours

    # Primary misses hours 0, 1, 2, 3. Backup 2 fills hours 0, 1. Backup 3 fills hours 2, 3.
    # Primary value (10.0) on hour 4 MUST NOT be overwritten by backup 2 (99.0) or backup 3 (88.0).
    station_data: dict[str, dict[datetime, float | None]] = {
        "STN_1": {ts: (None if idx in {0, 1, 2, 3} else 10.0) for idx, ts in enumerate(hours)},
        "STN_2": {
            ts: (20.0 if idx in {0, 1} else (None if idx in {2, 3} else 99.0))
            for idx, ts in enumerate(hours)
        },
        "STN_3": {ts: (30.0 if idx in {2, 3} else 88.0) for idx, ts in enumerate(hours)},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/collections/climate-stations/items":
            return httpx.Response(
                200,
                json=_eccc_stations_payload(
                    [
                        ("STN_1", "PRIMARY AP", 43.66, -79.40),
                        ("STN_2", "BACKUP TWO", 43.70, -79.45),
                        ("STN_3", "BACKUP THREE", 43.75, -79.50),
                    ]
                ),
            )
        sid = request.url.params["CLIMATE_IDENTIFIER"]
        temps = station_data[sid]
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [_eccc_hourly_feature(sid, ts, temps[ts]) for ts in hours],
                "links": [],
            },
        )

    eccc = EcccGeometClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    series, reasons = eccc.fetch_ranked_with_fallback(
        ResolvedLocation(latitude=43.65, longitude=-79.38, country_code="CA"),
        start,
        end,
        Granularity.HOURLY,
    )
    assert series is not None
    assert series.station_id == "STN_1"
    assert series.station_name == "PRIMARY AP"
    assert series.source_tier == "ground_station_gap_filled"
    assert series.backup_station_ids == ("STN_2", "STN_3")
    assert series.station.backup_station_ids == ("STN_2", "STN_3")
    assert series.missing_temperature_count == 0
    assert series.coverage_pct == 100.0
    assert series.points[0].temperature_c == 20.0
    assert series.points[1].temperature_c == 20.0
    assert series.points[2].temperature_c == 30.0
    assert series.points[3].temperature_c == 30.0
    assert series.points[4].temperature_c == 10.0  # primary NEVER overwritten
    assert any("STN_2" in r for r in reasons)
    assert any("STN_3" in r for r in reasons)


def test_noaa_ghcnh_sqlite_cache_hit_miss_and_eeweather_absent_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("METER_AUDIT_WEATHER_CACHE_DIR", str(tmp_path / "env_cache"))
    assert is_eeweather_available() is False
    assert configure_eeweather_cache(tmp_path / "env_cache") is None

    calls = 0
    start = date(2024, 1, 1)
    end = date(2024, 1, 2)
    hours = expected_hourly_timestamps(start, end)
    csv_lines = [
        "STATION,NAME,LATITUDE,LONGITUDE,ELEVATION,DATE,REPORT_TYPE,temperature,temperature_Quality_Code"
    ]
    for ts in hours:
        stamp = ts.strftime("%Y-%m-%dT%H:%M:%S")
        csv_lines.append(
            f"USW00014771,SYRACUSE AP,43.11,-76.10,125.9,{stamp},FM-15,3.5,1"
        )
    csv_text = "\n".join(csv_lines)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.params["dataset"] == "global-historical-climatology-network-hourly"
        return httpx.Response(200, text=csv_text)

    cache = NoaaGhcnhSqliteCache(cache_dir=tmp_path / "env_cache")
    ghcnh = NoaaGhcnhClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sqlite_cache=cache,
        prefer_eeweather=True,
    )
    assert ghcnh.using_eeweather is False

    loc = ResolvedLocation(latitude=43.05, longitude=-76.15, country_code="US")
    first, _ = ghcnh.fetch_ranked_with_fallback(loc, start, end, Granularity.HOURLY)
    second, _ = ghcnh.fetch_ranked_with_fallback(loc, start, end, Granularity.HOURLY)
    assert calls == 1
    assert cache.db_path.is_file()
    assert ".eeweather" not in str(cache.db_path)
    assert first is not None and second is not None
    assert first == second
    assert first.station.provider == "noaa_ghcnh"
    assert first.source_tier == "ground_station"
    assert first.coverage_pct == 100.0


def test_nasa_power_satellite_fallback_emits_compliance_warning_for_mandated_profiles(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"api.weather.gc.ca", "www.ncei.noaa.gov"}:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -5.0, "20240102": -4.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    for profile in sorted(GROUND_STATION_MANDATED_PROFILES):
        out = fetch_weather(
            FetchWeatherInput(
                location=LocationQuery(latitude=43.65, longitude=-79.38, country_code="CA"),
                start_date=date(2024, 1, 1),
                end_date=date(2024, 1, 2),
                granularity=Granularity.DAILY,
                program_profile=profile,
            ),
            config=WeatherClientConfig(
                cache_dir=tmp_path / profile,
                max_retries=0,
                backoff_base_seconds=0.0,
            ),
            http_client=client,
        )
        assert out.status == ToolStatus.OK
        assert out.weather_series is not None
        assert out.weather_series.station.provider == "nasa_power"
        assert out.weather_series.source_tier == "satellite_fallback"
        assert out.weather_series.station.source_tier == "satellite_fallback"
        assert out.weather_series.compliance_warning is not None
        assert profile in out.weather_series.compliance_warning
        assert (
            out.weather_series.compliance_warning == out.weather_series.station.compliance_warning
        )


def test_daily_local_midnight_alignment_and_under_90_coverage_flag() -> None:
    station = CandidateStation(
        provider="eccc_geomet",
        station_id="7025251",
        name="MONTREAL INTL A",
        latitude=45.47,
        longitude=-73.74,
    )
    # Spanning 2024-03-09..2024-03-11 in America/Montreal (EST -> EDT on 2024-03-10 02:00 local).
    daily = {
        date(2024, 3, 9): -2.0,
        date(2024, 3, 10): 0.5,
        date(2024, 3, 11): 3.0,
    }
    series = build_weather_series_from_daily(
        station=station,
        daily_temps_c=daily,
        target_latitude=45.50,
        target_longitude=-73.57,
        start_date=date(2024, 3, 9),
        end_date=date(2024, 3, 11),
        granularity=Granularity.DAILY,
        attribution="ECCC test",
        timezone="America/Montreal",
    )
    # Midnight local EST = 05:00Z; midnight local EDT = 04:00Z.
    assert series.points[0].timestamp == datetime(2024, 3, 9, 5, 0, tzinfo=UTC)
    assert series.points[1].timestamp == datetime(2024, 3, 10, 5, 0, tzinfo=UTC)
    assert series.points[2].timestamp == datetime(2024, 3, 11, 4, 0, tzinfo=UTC)
    assert series.points[2].timestamp - series.points[1].timestamp == timedelta(hours=23)
    assert series.coverage_pct == 100.0
    assert series.compliance_warning is None
    assert WeatherSeries.model_validate_json(series.model_dump_json()) == series

    # 20% missing (80% coverage < 90%) must emit deterministic compliance_warning.
    gappy_daily = {date(2024, 1, d): (None if d <= 2 else 1.0) for d in range(1, 11)}
    gappy_series = build_weather_series_from_daily(
        station=station,
        daily_temps_c=gappy_daily,
        target_latitude=45.50,
        target_longitude=-73.57,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 10),
        granularity=Granularity.DAILY,
        attribution="ECCC test",
        timezone="America/Toronto",
    )
    assert gappy_series.coverage_pct == 80.0
    assert gappy_series.compliance_warning is not None
    assert "80.00%" in gappy_series.compliance_warning
    assert "90.00%" in gappy_series.compliance_warning
    assert gappy_series.compliance_warning == gappy_series.station.compliance_warning


def test_zero_deprecated_noaa_isd_strings_in_weather_module() -> None:
    forbidden = (
        "global-hourly",
        "parse_noaa_isd_tmp",
        "VALID_ISD_TMP_QC_CODES",
        "_ISD_QC_RANK",
        "ISD /",
    )
    weather_dir = Path(__file__).resolve().parent.parent
    offenders: list[str] = []
    for py_file in sorted(weather_dir.glob("*.py")):
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden:
            if token in content:
                offenders.append(f"{py_file.name}: {token}")
    assert offenders == [], f"Deprecated NOAA ISD references remain: {offenders}"
