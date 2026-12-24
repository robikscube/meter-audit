"""Historical outdoor air temperature retrieval and alignment module."""

from modules.weather.cache import WeatherFileCache, default_cache_dir
from modules.weather.errors import (
    LocationResolutionError,
    WeatherError,
    WeatherProviderError,
)
from modules.weather.geocoding import ResolvedLocation, normalize_postal_code, resolve_location
from modules.weather.nasa_power import NasaPowerClient
from modules.weather.service import (
    WeatherClientConfig,
    fetch_weather,
    fetch_weather_series,
)

__all__ = [
    "LocationResolutionError",
    "NasaPowerClient",
    "ResolvedLocation",
    "WeatherClientConfig",
    "WeatherError",
    "WeatherFileCache",
    "WeatherProviderError",
    "default_cache_dir",
    "fetch_weather",
    "fetch_weather_series",
    "normalize_postal_code",
    "resolve_location",
]
