"""High-level stateless weather retrieval entry points matching frozen contracts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import httpx

from contracts import (
    FetchWeatherInput,
    FetchWeatherOutput,
    Granularity,
    LocationQuery,
    ProgramProfileId,
    ToolStatus,
    WeatherSeries,
)
from modules.weather.cache import WeatherFileCache
from modules.weather.eccc_geomet import EcccGeometClient
from modules.weather.errors import LocationResolutionError, WeatherProviderError
from modules.weather.geocoding import DEFAULT_USER_AGENT, resolve_location
from modules.weather.nasa_power import NasaPowerClient, validate_timezone
from modules.weather.noaa_ghcnh import NoaaGhcnhClient
from modules.weather.station_matching import (
    StationMatchConfig,
    apply_series_provenance,
    satellite_fallback_warning,
)
from modules.weather.tmy import (
    DEFAULT_TMY_REFERENCE_YEAR,
    PvgisTmyClient,
    load_local_tmy_file,
)


@dataclass(frozen=True, slots=True)
class WeatherClientConfig:
    """Configuration options for weather fetching, station matching, and caching."""

    cache_dir: Path | str | None = None
    use_cache: bool = True
    cache_ttl_seconds: float | None = None
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_base_seconds: float = 0.5
    user_agent: str = DEFAULT_USER_AGENT
    enable_station_matching: bool = True
    max_station_radius_km: float = 80.0
    top_k_stations: int = 3
    max_missing_pct: float = 10.0
    elevation_penalty_per_100m: float = 2.0
    incomplete_overlap_penalty_km: float = 50.0
    timezone: str = "UTC"


def _build_cache(config: WeatherClientConfig) -> WeatherFileCache | None:
    if not config.use_cache:
        return None
    return WeatherFileCache(
        cache_dir=config.cache_dir,
        ttl_seconds=config.cache_ttl_seconds,
    )


def _build_match_config(config: WeatherClientConfig) -> StationMatchConfig:
    return StationMatchConfig(
        max_radius_km=config.max_station_radius_km,
        top_k=config.top_k_stations,
        elevation_penalty_per_100m=config.elevation_penalty_per_100m,
        incomplete_overlap_penalty_km=config.incomplete_overlap_penalty_km,
        max_missing_pct=config.max_missing_pct,
    )


def _join_reasons(reasons: list[str]) -> str | None:
    if not reasons:
        return None
    return "; ".join(reasons)


def _fetch_with_cascade(
    validated: FetchWeatherInput,
    *,
    config: WeatherClientConfig,
    client: httpx.Client,
    effective_profile: ProgramProfileId | None = None,
) -> WeatherSeries:
    tz_name = config.timezone.strip()
    validate_timezone(tz_name)
    cache = _build_cache(config)
    resolved = resolve_location(
        validated.location,
        client=client,
        cache=cache,
        user_agent=config.user_agent,
    )
    match_config = _build_match_config(config)
    fallback_reasons: list[str] = []
    best_series: WeatherSeries | None = None

    if resolved.country_code == "CA":
        eccc = EcccGeometClient(
            client=client,
            cache=cache,
            max_retries=config.max_retries,
            backoff_base_seconds=config.backoff_base_seconds,
        )
        eccc_series, eccc_reasons = eccc.fetch_ranked_with_fallback(
            resolved,
            validated.start_date,
            validated.end_date,
            validated.granularity,
            timezone=tz_name,
            match_config=match_config,
        )
        fallback_reasons.extend(eccc_reasons)
        if eccc_series is not None:
            best_series = eccc_series
            if eccc_series.missing_temperature_pct <= match_config.max_missing_pct:
                return apply_series_provenance(
                    eccc_series,
                    fallback_reason=_join_reasons(fallback_reasons),
                    min_coverage_pct=100.0 - match_config.max_missing_pct,
                )

    if resolved.country_code in {"CA", "US"}:
        ghcnh = NoaaGhcnhClient(
            client=client,
            cache=cache,
            max_retries=config.max_retries,
            backoff_base_seconds=config.backoff_base_seconds,
        )
        noaa_series, noaa_reasons = ghcnh.fetch_ranked_with_fallback(
            resolved,
            validated.start_date,
            validated.end_date,
            validated.granularity,
            timezone=tz_name,
            match_config=match_config,
        )
        if resolved.country_code == "CA" and noaa_series is not None:
            fallback_reasons.append(
                "cross-border fallback to US NOAA GHCNh after ECCC GeoMet "
                "was unavailable or incomplete"
            )
        fallback_reasons.extend(noaa_reasons)
        if noaa_series is not None:
            if (
                best_series is None
                or noaa_series.missing_temperature_pct < best_series.missing_temperature_pct
            ):
                best_series = noaa_series
            if noaa_series.missing_temperature_pct <= match_config.max_missing_pct:
                return apply_series_provenance(
                    noaa_series,
                    fallback_reason=_join_reasons(fallback_reasons),
                    min_coverage_pct=100.0 - match_config.max_missing_pct,
                )

    nasa = NasaPowerClient(
        client=client,
        cache=cache,
        max_retries=config.max_retries,
        backoff_base_seconds=config.backoff_base_seconds,
    )
    try:
        nasa_series = nasa.fetch_series(
            resolved,
            validated.start_date,
            validated.end_date,
            validated.granularity,
            timezone=tz_name,
            program_profile=effective_profile,
        )
    except WeatherProviderError as exc:
        if best_series is not None:
            fallback_reasons.append(f"nasa_power fallback failed: {exc}")
            return apply_series_provenance(
                best_series,
                fallback_reason=_join_reasons(fallback_reasons),
                min_coverage_pct=100.0 - match_config.max_missing_pct,
            )
        raise

    if (
        best_series is not None
        and best_series.missing_temperature_pct < nasa_series.missing_temperature_pct
    ):
        fallback_reasons.append(
            f"nasa_power had {nasa_series.missing_temperature_pct:.2f}% missing "
            f"(worse than {best_series.station.provider} station "
            f"{best_series.station.station_id} at {best_series.missing_temperature_pct:.2f}%)"
        )
        return apply_series_provenance(
            best_series,
            fallback_reason=_join_reasons(fallback_reasons),
            min_coverage_pct=100.0 - match_config.max_missing_pct,
        )

    return apply_series_provenance(
        nasa_series,
        source_tier="satellite_fallback",
        compliance_warning=satellite_fallback_warning(effective_profile),
        fallback_reason=_join_reasons(fallback_reasons),
        min_coverage_pct=100.0 - match_config.max_missing_pct,
    )


def _fetch_with_client(
    validated: FetchWeatherInput,
    *,
    config: WeatherClientConfig,
    client: httpx.Client,
    effective_profile: ProgramProfileId | None = None,
) -> WeatherSeries:
    tz_name = config.timezone.strip()
    validate_timezone(tz_name)
    if config.enable_station_matching:
        return _fetch_with_cascade(
            validated,
            config=config,
            client=client,
            effective_profile=effective_profile,
        )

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
    nasa_series = provider.fetch_series(
        resolved,
        validated.start_date,
        validated.end_date,
        validated.granularity,
        timezone=tz_name,
        program_profile=effective_profile,
    )
    return apply_series_provenance(
        nasa_series,
        source_tier="satellite_fallback",
        compliance_warning=satellite_fallback_warning(effective_profile),
        min_coverage_pct=100.0 - config.max_missing_pct,
    )


def fetch_weather_series(
    location: LocationQuery,
    start_date: date,
    end_date: date,
    granularity: Granularity,
    *,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
    program_profile: ProgramProfileId | None = None,
    enable_station_matching: bool = True,
) -> WeatherSeries:
    """Fetch an aligned historical WeatherSeries for a US or Canadian location."""
    validated = FetchWeatherInput(
        location=location,
        start_date=start_date,
        end_date=end_date,
        granularity=granularity,
        program_profile=program_profile,
    )
    cfg = config if config is not None else WeatherClientConfig()
    if not enable_station_matching and cfg.enable_station_matching:
        cfg = replace(cfg, enable_station_matching=False)
    if http_client is not None:
        return _fetch_with_client(
            validated,
            config=cfg,
            client=http_client,
            effective_profile=validated.program_profile,
        )
    with httpx.Client(timeout=cfg.timeout_seconds) as client:
        return _fetch_with_client(
            validated,
            config=cfg,
            client=client,
            effective_profile=validated.program_profile,
        )


def fetch_weather(
    request: FetchWeatherInput,
    *,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
    program_profile: ProgramProfileId | None = None,
    enable_station_matching: bool = True,
) -> FetchWeatherOutput:
    """Execute the `fetch_weather` contract (ground-station-first by default)."""
    cfg = config if config is not None else WeatherClientConfig()
    effective_profile = program_profile if program_profile is not None else request.program_profile
    effective_station_matching = cfg.enable_station_matching if enable_station_matching else False
    try:
        series = fetch_weather_series(
            request.location,
            request.start_date,
            request.end_date,
            request.granularity,
            config=cfg,
            http_client=http_client,
            program_profile=effective_profile,
            enable_station_matching=effective_station_matching,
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
                f"No valid temperature observations returned by {series.station.provider} "
                "for the requested location and date range."
            ),
        )

    return FetchWeatherOutput(
        status=ToolStatus.OK,
        weather_series=series,
    )


def fetch_weather_with_cascade(
    request: FetchWeatherInput,
    *,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
    program_profile: ProgramProfileId | None = None,
) -> FetchWeatherOutput:
    """Execute `fetch_weather` using the ground-station-first station-matching cascade."""
    base_cfg = config if config is not None else WeatherClientConfig()
    cascade_cfg = replace(base_cfg, enable_station_matching=True)
    return fetch_weather(
        request,
        config=cascade_cfg,
        http_client=http_client,
        program_profile=program_profile,
        enable_station_matching=True,
    )


def fetch_tmy_weather(
    location: LocationQuery | None = None,
    *,
    tmy_file_path: Path | str | None = None,
    granularity: Granularity = Granularity.DAILY,
    reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
    raddatabase: str | None = None,
    config: WeatherClientConfig | None = None,
    http_client: httpx.Client | None = None,
) -> FetchWeatherOutput:
    """Fetch a normalized TMY WeatherSeries (is_tmy=True) from a local file or PVGIS API."""
    if tmy_file_path is not None:
        try:
            series = load_local_tmy_file(
                tmy_file_path,
                granularity=granularity,
                reference_year=reference_year,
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
                error_message=f"No valid TMY temperature observations found in '{tmy_file_path}'.",
            )
        return FetchWeatherOutput(status=ToolStatus.OK, weather_series=series)

    if location is None:
        return FetchWeatherOutput(
            status=ToolStatus.VALIDATION_ERROR,
            weather_series=None,
            error_message="Either location or tmy_file_path must be provided for TMY weather.",
        )

    cfg = config if config is not None else WeatherClientConfig()
    cache = _build_cache(cfg)

    def _run(client: httpx.Client) -> WeatherSeries:
        resolved = resolve_location(
            location,
            client=client,
            cache=cache,
            user_agent=cfg.user_agent,
        )
        pvgis = PvgisTmyClient(
            client=client,
            cache=cache,
            max_retries=cfg.max_retries,
            backoff_base_seconds=cfg.backoff_base_seconds,
        )
        return pvgis.fetch_tmy_series(
            resolved,
            granularity=granularity,
            reference_year=reference_year,
            raddatabase=raddatabase,
        )

    try:
        if http_client is not None:
            series = _run(http_client)
        else:
            with httpx.Client(timeout=cfg.timeout_seconds) as client:
                series = _run(client)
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
            error_message="No valid temperature observations returned by PVGIS TMY.",
        )

    return FetchWeatherOutput(status=ToolStatus.OK, weather_series=series)
