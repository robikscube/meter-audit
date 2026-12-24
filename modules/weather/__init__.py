"""Historical outdoor air temperature retrieval, station matching, and TMY projections."""

from modules.weather.cache import WeatherFileCache, default_cache_dir
from modules.weather.eccc_geomet import EcccGeometClient
from modules.weather.errors import (
    LocationResolutionError,
    WeatherError,
    WeatherProviderError,
)
from modules.weather.geocoding import ResolvedLocation, normalize_postal_code, resolve_location
from modules.weather.nasa_power import NasaPowerClient
from modules.weather.noaa_ncei import NoaaNceiClient
from modules.weather.service import (
    WeatherClientConfig,
    fetch_tmy_weather,
    fetch_weather,
    fetch_weather_series,
    fetch_weather_with_cascade,
)
from modules.weather.station_matching import (
    CandidateStation,
    RankedStation,
    StationMatchConfig,
    rank_candidate_stations,
)
from modules.weather.tmy import (
    PvgisTmyClient,
    TmyHourlyPoint,
    load_epw_file,
    load_local_tmy_file,
    load_tmy3_file,
)

__all__ = [
    "CandidateStation",
    "EcccGeometClient",
    "LocationResolutionError",
    "NasaPowerClient",
    "NoaaNceiClient",
    "PvgisTmyClient",
    "RankedStation",
    "ResolvedLocation",
    "StationMatchConfig",
    "TmyHourlyPoint",
    "WeatherClientConfig",
    "WeatherError",
    "WeatherFileCache",
    "WeatherProviderError",
    "default_cache_dir",
    "fetch_tmy_weather",
    "fetch_weather",
    "fetch_weather_series",
    "fetch_weather_with_cascade",
    "load_epw_file",
    "load_local_tmy_file",
    "load_tmy3_file",
    "normalize_postal_code",
    "rank_candidate_stations",
    "resolve_location",
]
