"""Historical outdoor air temperature retrieval, station matching, and TMY projections."""

from modules.weather.cache import WeatherFileCache, default_cache_dir
from modules.weather.eccc_geomet import EcccGeometClient, parse_eccc_hourly_geojson
from modules.weather.errors import (
    LocationResolutionError,
    WeatherError,
    WeatherProviderError,
)
from modules.weather.geocoding import ResolvedLocation, normalize_postal_code, resolve_location
from modules.weather.nasa_power import (
    NasaPowerClient,
    expected_hourly_timestamps,
    validate_timezone,
)
from modules.weather.noaa_ghcnh import (
    NoaaGhcnhClient,
    NoaaGhcnhSqliteCache,
    configure_eeweather_cache,
    is_eeweather_available,
    parse_ghcnh_temperature,
    parse_noaa_ghcnh_csv,
    parse_noaa_ghcnh_parquet,
)
from modules.weather.noaa_ncei import NoaaNceiClient, parse_noaa_hourly_csv
from modules.weather.service import (
    WeatherClientConfig,
    fetch_tmy_weather,
    fetch_weather,
    fetch_weather_series,
    fetch_weather_with_cascade,
)
from modules.weather.station_matching import (
    GROUND_STATION_MANDATED_PROFILES,
    MIN_REQUIRED_COVERAGE_PCT,
    CandidateStation,
    RankedStation,
    StationMatchConfig,
    align_observation_to_hour_utc,
    apply_series_provenance,
    build_weather_series_from_hourly,
    merge_station_series_gap_fill,
    rank_candidate_stations,
)
from modules.weather.summary import (
    BASE_TEMPERATURE_C,
    compare_weather_periods,
    summarize_weather_period,
)
from modules.weather.tmy import (
    PvgisTmyClient,
    TmyHourlyPoint,
    load_epw_file,
    load_local_tmy_file,
    load_tmy3_file,
)

__all__ = [
    "BASE_TEMPERATURE_C",
    "GROUND_STATION_MANDATED_PROFILES",
    "MIN_REQUIRED_COVERAGE_PCT",
    "CandidateStation",
    "EcccGeometClient",
    "LocationResolutionError",
    "NasaPowerClient",
    "NoaaGhcnhClient",
    "NoaaGhcnhSqliteCache",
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
    "align_observation_to_hour_utc",
    "apply_series_provenance",
    "build_weather_series_from_hourly",
    "compare_weather_periods",
    "configure_eeweather_cache",
    "default_cache_dir",
    "expected_hourly_timestamps",
    "fetch_tmy_weather",
    "fetch_weather",
    "fetch_weather_series",
    "fetch_weather_with_cascade",
    "is_eeweather_available",
    "load_epw_file",
    "load_local_tmy_file",
    "load_tmy3_file",
    "merge_station_series_gap_fill",
    "normalize_postal_code",
    "parse_eccc_hourly_geojson",
    "parse_ghcnh_temperature",
    "parse_noaa_ghcnh_csv",
    "parse_noaa_ghcnh_parquet",
    "parse_noaa_hourly_csv",
    "rank_candidate_stations",
    "resolve_location",
    "summarize_weather_period",
    "validate_timezone",
]
