"""Unit tests for NASA POWER client and high-level `fetch_weather`."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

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
    NasaPowerClient,
    ResolvedLocation,
    WeatherClientConfig,
    WeatherProviderError,
    fetch_weather,
)
from modules.weather.tests.conftest import make_nasa_power_payload, make_zippopotam_payload


def test_daily_fetch_leap_year_alignment_and_roundtrip(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "power.larc.nasa.gov"
        assert request.url.path == "/api/temporal/daily/point"
        assert request.url.params["start"] == "20240228"
        assert request.url.params["end"] == "20240301"
        assert request.url.params["time-standard"] == "UTC"
        return httpx.Response(
            200,
            json=make_nasa_power_payload(
                {
                    "20240228": -1.0,
                    "20240229": 0.5,
                    "20240301": 2.3,
                },
                latitude=43.0,
                longitude=-76.25,
                elevation_m=125.0,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 2, 28),
        end_date=date(2024, 3, 1),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.error_message is None
    assert out.weather_series is not None
    series = out.weather_series
    assert [p.timestamp for p in series.points] == [
        datetime(2024, 2, 28, tzinfo=UTC),
        datetime(2024, 2, 29, tzinfo=UTC),
        datetime(2024, 3, 1, tzinfo=UTC),
    ]
    assert [p.temperature_c for p in series.points] == [-1.0, 0.5, 2.3]
    assert series.missing_temperature_count == 0
    assert series.missing_temperature_pct == 0.0
    assert series.station.provider == "nasa_power"
    assert series.station.elevation_m == 125.0
    assert series.station.distance_km is not None and series.station.distance_km > 0.0
    assert WeatherSeries.model_validate_json(series.model_dump_json()) == series


def test_monthly_half_open_matches_contract_factory(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/temporal/monthly/point"
        return httpx.Response(
            200,
            json=make_nasa_power_payload(
                {
                    "202401": -3.2,
                    "202402": -1.5,
                    "202403": 3.0,
                    "202413": 9.8,  # annual average must be ignored
                }
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        granularity=Granularity.MONTHLY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert [p.timestamp for p in out.weather_series.points] == [
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 2, 1, tzinfo=UTC),
    ]
    assert [p.temperature_c for p in out.weather_series.points] == [-3.2, -1.5]


def test_monthly_full_year_ignores_yyyy13_key(tmp_path: Path) -> None:
    t2m = {f"2024{m:02d}": float(m - 5) for m in range(1, 13)}
    t2m["202413"] = 999.0  # must never be read or parsed as month 13

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["start"] == "2024"
        assert request.url.params["end"] == "2024"
        return httpx.Response(200, json=make_nasa_power_payload(t2m))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        granularity=Granularity.MONTHLY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert len(out.weather_series.points) == 12
    assert out.weather_series.points[0].timestamp == datetime(2024, 1, 1, tzinfo=UTC)
    assert out.weather_series.points[-1].timestamp == datetime(2024, 12, 1, tzinfo=UTC)


def test_monthly_multi_year_span(tmp_path: Path) -> None:
    t2m = {
        "202311": 4.2,
        "202312": 0.1,
        "202313": 8.0,
        "202401": -4.0,
        "202402": -2.1,
        "202413": 9.0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["start"] == "2023"
        assert request.url.params["end"] == "2024"
        return httpx.Response(200, json=make_nasa_power_payload(t2m))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2023, 11, 1),
        end_date=date(2024, 2, 28),
        granularity=Granularity.MONTHLY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert [p.temperature_c for p in out.weather_series.points] == [4.2, 0.1, -4.0, -2.1]


def test_missing_sentinels_scrubbed_never_interpolated(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=make_nasa_power_payload(
                {
                    "20240101": 1.5,
                    "20240102": -999,
                    "20240103": -999.0,
                    "20240104": -777.0,  # custom fill_value
                    "20240105": -95.0,  # below -90 °C
                    "20240106": 80.0,  # above 70 °C
                    # 20240107 intentionally omitted
                    "20240108": 3.0,
                },
                elevation_m=-999.0,
                fill_value=-777.0,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 8),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    series = out.weather_series
    assert series.station.elevation_m is None
    assert [p.temperature_c for p in series.points] == [
        1.5,
        None,
        None,
        None,
        None,
        None,
        None,
        3.0,
    ]
    assert series.missing_temperature_count == 6
    assert series.missing_temperature_pct == 75.0


def test_all_missing_returns_insufficient_data(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -999.0, "20240102": -999.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )

    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.weather_series is not None
    assert out.weather_series.missing_temperature_pct == 100.0
    assert out.error_message is not None


def test_cache_hit_and_bypass(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -2.0, "20240102": -1.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )

    first = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )
    second = fetch_weather(
        req,
        config=WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False),
        http_client=client,
    )
    assert calls == 1
    assert first.weather_series == second.weather_series

    third = fetch_weather(
        req,
        config=WeatherClientConfig(
            cache_dir=tmp_path,
            use_cache=False,
            enable_station_matching=False,
        ),
        http_client=client,
    )
    assert calls == 2
    assert third.weather_series == first.weather_series


def test_retry_on_429_and_503_then_succeed() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if attempts == 2:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": 0.0, "20240102": 1.0}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    nasa = NasaPowerClient(
        client=client,
        max_retries=3,
        backoff_base_seconds=0.1,
        sleep_fn=sleeps.append,
    )
    series = nasa.fetch_series(
        ResolvedLocation(latitude=43.0, longitude=-76.0, country_code="US"),
        date(2024, 1, 1),
        date(2024, 1, 2),
        Granularity.DAILY,
    )

    assert attempts == 3
    assert sleeps == [0.0, 0.2]
    assert len(series.points) == 2


def test_400_fails_fast_and_exhausted_retries_return_error(tmp_path: Path) -> None:
    bad_calls = 0

    def bad_handler(request: httpx.Request) -> httpx.Response:
        nonlocal bad_calls
        bad_calls += 1
        return httpx.Response(400)

    bad_client = httpx.Client(transport=httpx.MockTransport(bad_handler))
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0, longitude=-76.0),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 2),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather(
        req,
        config=WeatherClientConfig(
            cache_dir=tmp_path,
            max_retries=3,
            backoff_base_seconds=0.0,
            enable_station_matching=False,
        ),
        http_client=bad_client,
    )
    assert out.status == ToolStatus.ERROR
    assert bad_calls == 1

    retry_calls = 0

    def fail_handler(request: httpx.Request) -> httpx.Response:
        nonlocal retry_calls
        retry_calls += 1
        return httpx.Response(502)

    nasa = NasaPowerClient(
        client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
        max_retries=2,
        backoff_base_seconds=0.0,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(WeatherProviderError, match="502"):
        nasa.fetch_series(
            ResolvedLocation(latitude=43.0, longitude=-76.0, country_code="US"),
            date(2024, 1, 1),
            date(2024, 1, 2),
            Granularity.DAILY,
        )
    assert retry_calls == 3


def test_end_to_end_us_and_canadian_postal_fetch(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/us/13210":
            return httpx.Response(
                200,
                json=make_zippopotam_payload(
                    post_code="13210",
                    country="United States",
                    place_name="Syracuse",
                    latitude=43.0384,
                    longitude=-76.1269,
                ),
            )
        if request.url.path == "/ca/M5V":
            return httpx.Response(
                200,
                json=make_zippopotam_payload(
                    post_code="M5V",
                    country="Canada",
                    place_name="Toronto",
                    latitude=43.6426,
                    longitude=-79.3871,
                ),
            )
        return httpx.Response(
            200,
            json=make_nasa_power_payload({"20240101": -5.4, "20240102": -3.1}),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = WeatherClientConfig(cache_dir=tmp_path, enable_station_matching=False)

    us_out = fetch_weather(
        FetchWeatherInput(
            location=LocationQuery(postal_code="13210", country_code="US"),
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 2),
            granularity=Granularity.DAILY,
        ),
        config=cfg,
        http_client=client,
    )
    ca_out = fetch_weather(
        FetchWeatherInput(
            location=LocationQuery(postal_code="M5V 3L9", country_code="CA"),
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 2),
            granularity=Granularity.DAILY,
        ),
        config=cfg,
        http_client=client,
    )
    bad_out = fetch_weather(
        FetchWeatherInput(
            location=LocationQuery(postal_code="BAD!", country_code="CA"),
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 2),
            granularity=Granularity.DAILY,
        ),
        config=cfg,
        http_client=client,
    )

    assert us_out.status == ToolStatus.OK
    assert ca_out.status == ToolStatus.OK
    assert bad_out.status == ToolStatus.VALIDATION_ERROR
    assert bad_out.weather_series is None
    assert bad_out.error_message is not None
