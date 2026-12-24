"""High-level stateless weather retrieval entry points matching frozen contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

from contracts import (
    FetchWeatherInput,
    FetchWeatherOutput,
    Granularity,
    LocationQuery,
    ToolStatus,
    WeatherSeries,
)
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import LocationResolutionError, WeatherProviderError
from modules.weather.geocoding import DEFAULT_USER_AGENT, resolve_location
from modules.weather.nasa_power import NasaPowerClient


@dataclass(frozen=True, slots=True)
class WeatherClientConfig:
    """Configuration options for weather fetching and local response caching."""

    cache_dir: Path | str | None = None
    use_cache: bool = True
    cache_ttl_seconds: float | None = None
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_base_seconds: float = 0.5
    user_agent: str = DEFAULT_USER_AGENT


def _build_cache(config: WeatherClientConfig) -> WeatherFileCache | None:
    if not config.use_cache:
        return None
    return WeatherFileCache(
        cache_dir=config.cache_dir,
        ttl_seconds=config.cache_ttl_seconds,
    )


def _fetch_with_client(
    validated: FetchWeatherInput,
    *,
    config: WeatherClientConfig,
    client: httpx.Client,
) -> WeatherSeries:
    cache = _build_cache(config)
    resolved = resolve_location(
        validated.location,
        client=client,
        cache=cache,
        user_agent=config.user_agent,
    )
    provider = NasaPowerClient(
        client=client,
        cache=cache,
        max_retries=config.max_retries,
        backoff_base_seconds=config.backoff_base_seconds,
    )
    return provider.fetch_series(
        resolved,
        validated.start_date,
        validated.end_date,
        validated.granularity,
    )


def fetch_weather_series(
    location: LocationQuery,
    start_date: date,
    end_date: date,
    granularity: Granularity,
    *,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
) -> WeatherSeries:
    """Fetch an aligned historical WeatherSeries for a US or Canadian location."""
    validated = FetchWeatherInput(
        location=location,
        start_date=start_date,
        end_date=end_date,
        granularity=granularity,
    )
    cfg = config if config is not None else WeatherClientConfig()
    if http_client is not None:
        return _fetch_with_client(validated, config=cfg, client=http_client)
    with httpx.Client(timeout=cfg.timeout_seconds) as client:
        return _fetch_with_client(validated, config=cfg, client=client)


def fetch_weather(
    request: FetchWeatherInput,
    *,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
) -> FetchWeatherOutput:
    """Execute the `fetch_weather` contract and return a FetchWeatherOutput envelope."""
    cfg = config if config is not None else WeatherClientConfig()
    try:
        series = fetch_weather_series(
            request.location,
            request.start_date,
            request.end_date,
            request.granularity,
            config=cfg,
            http_client=http_client,
        )
    except LocationResolutionError as exc:
        return FetchWeatherOutput(
            status=ToolStatus.VALIDATION_ERROR,
            weather_series=None,
            error_message=str(exc),
        )
    except WeatherProviderError as exc:
        return FetchWeatherOutput(
            status=ToolStatus.ERROR,
            weather_series=None,
            error_message=str(exc),
        )

    if series.missing_temperature_count == len(series.points):
        return FetchWeatherOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            weather_series=series,
            error_message=(
                "No valid temperature observations returned by NASA POWER "
                "for the requested location and date range."
            ),
        )

    return FetchWeatherOutput(
        status=ToolStatus.OK,
        weather_series=series,
    )
