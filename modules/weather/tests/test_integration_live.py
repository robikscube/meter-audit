"""Optional live HTTP smoke tests against NASA POWER, NOAA NCEI, ECCC GeoMet, and PVGIS TMY."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from contracts import FetchWeatherInput, Granularity, LocationQuery, ToolStatus
from modules.weather import (
    WeatherClientConfig,
    fetch_tmy_weather,
    fetch_weather,
    fetch_weather_with_cascade,
)


@pytest.mark.integration
def test_live_nasa_power_syracuse_daily_smoke(tmp_path: Path) -> None:
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 5),
        granularity=Granularity.DAILY,
    )
    cfg = WeatherClientConfig(cache_dir=tmp_path)

    first = fetch_weather(req, config=cfg)
    assert first.status == ToolStatus.OK
    assert first.weather_series is not None
    assert len(first.weather_series.points) == 5
    assert first.weather_series.missing_temperature_count == 0
    assert first.weather_series.station.provider == "nasa_power"

    second = fetch_weather(req, config=cfg)
    assert second.status == ToolStatus.OK
    assert second.weather_series == first.weather_series


@pytest.mark.integration
def test_live_noaa_ncei_syracuse_cascade_smoke(tmp_path: Path) -> None:
    req = FetchWeatherInput(
        location=LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 5),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(req, config=WeatherClientConfig(cache_dir=tmp_path))
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider in {"noaa_ghcnh", "noaa_ncei", "nasa_power"}
    assert len(out.weather_series.points) == 5


@pytest.mark.integration
def test_live_eccc_geomet_ottawa_cascade_smoke(tmp_path: Path) -> None:
    req = FetchWeatherInput(
        location=LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 5),
        granularity=Granularity.DAILY,
    )
    out = fetch_weather_with_cascade(req, config=WeatherClientConfig(cache_dir=tmp_path))
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.station.provider in {
        "eccc_geomet",
        "noaa_ghcnh",
        "noaa_ncei",
        "nasa_power",
    }
    assert len(out.weather_series.points) == 5


@pytest.mark.integration
def test_live_pvgis_tmy_syracuse_smoke(tmp_path: Path) -> None:
    out = fetch_tmy_weather(
        LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US"),
        granularity=Granularity.MONTHLY,
        config=WeatherClientConfig(cache_dir=tmp_path),
    )
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    assert out.weather_series.is_tmy is True
    assert out.weather_series.station.provider == "pvgis_tmy"
    assert len(out.weather_series.points) == 12
