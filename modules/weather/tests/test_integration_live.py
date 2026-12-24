"""Optional live HTTP smoke test against NASA POWER API v2."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from contracts import FetchWeatherInput, Granularity, LocationQuery, ToolStatus
from modules.weather import WeatherClientConfig, fetch_weather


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
