"""Environment and Climate Change Canada (ECCC) MSC GeoMet OGC API client."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from contracts import Granularity, WeatherSeries
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import WeatherProviderError
from modules.weather.geocoding import ResolvedLocation
from modules.weather.http_utils import get_json_with_retries, validate_allowed_https_url
from modules.weather.nasa_power import expected_hourly_timestamps, scrub_temperature
from modules.weather.station_matching import (
    CandidateStation,
    RankedStation,
    StationMatchConfig,
    align_observation_to_hour_utc,
    bounding_box_for_radius,
    build_weather_series_from_daily,
    build_weather_series_from_hourly,
    merge_station_series_gap_fill,
    rank_candidate_stations,
)

ECCC_ALLOWED_HOSTS: frozenset[str] = frozenset({"api.weather.gc.ca"})
ECCC_STATIONS_URL = "https://api.weather.gc.ca/collections/climate-stations/items"
ECCC_DAILY_URL = "https://api.weather.gc.ca/collections/climate-daily/items"
ECCC_HOURLY_URL = "https://api.weather.gc.ca/collections/climate-hourly/items"
DEFAULT_ECCC_PAGE_LIMIT = 5000
DEFAULT_ECCC_MAX_PAGES = 50
ECCC_ATTRIBUTION = (
    "Environment and Climate Change Canada (ECCC) MSC GeoMet OGC API "
    "(Open Government Licence - Canada)"
)
ECCC_HOURLY_ATTRIBUTION = (
    "Environment and Climate Change Canada (ECCC) MSC GeoMet OGC API — climate-hourly "
    "(Open Government Licence - Canada)"
)


def _parse_iso_date(raw: object) -> date | None:
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if len(stripped) < 10:
        return None
    try:
        return date.fromisoformat(stripped[:10])
    except ValueError:
        return None


def _parse_optional_float(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            val = float(stripped)
        except ValueError:
            return None
    else:
        return None
    return val if math.isfinite(val) else None


def _parse_eccc_datetime(
    props: dict[str, Any],
    *,
    station_timezone: str | None = None,
) -> datetime | None:
    utc_raw = props.get("UTC_DATE")
    if isinstance(utc_raw, str) and utc_raw.strip():
        try:
            dt = datetime.fromisoformat(utc_raw.strip())
            return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            pass

    local_raw = props.get("LOCAL_DATE")
    if isinstance(local_raw, str) and local_raw.strip():
        try:
            dt = datetime.fromisoformat(local_raw.strip())
        except ValueError:
            return None
        if dt.tzinfo is not None:
            return dt.astimezone(UTC)
        if station_timezone is not None:
            return dt.replace(tzinfo=ZoneInfo(station_timezone)).astimezone(UTC)
    return None


def parse_eccc_stations_geojson(
    payload: dict[str, Any],
    *,
    granularity: Granularity = Granularity.DAILY,
) -> list[CandidateStation]:
    """Parse ECCC `climate-stations` GeoJSON FeatureCollection into CandidateStations."""
    features = payload.get("features")
    if not isinstance(features, list):
        raise WeatherProviderError("ECCC climate-stations GeoJSON is missing 'features' list.")

    stations: list[CandidateStation] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties")
        geom = feature.get("geometry")
        if not isinstance(props, dict) or not isinstance(geom, dict):
            continue

        coords = geom.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        lon = _parse_optional_float(coords[0])
        lat = _parse_optional_float(coords[1])
        if lat is None or lon is None or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
            continue

        raw_id = props.get("CLIMATE_IDENTIFIER") or props.get("STN_ID")
        if raw_id is None:
            continue
        station_id = str(raw_id).strip()
        if not station_id:
            continue

        raw_name = props.get("STATION_NAME")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        elev = _parse_optional_float(props.get("ELEVATION"))
        if granularity == Granularity.HOURLY:
            active_start = _parse_iso_date(
                props.get("HOURLY_FIRST_DATE") or props.get("FIRST_DATE")
            )
            active_end = _parse_iso_date(props.get("HOURLY_LAST_DATE") or props.get("LAST_DATE"))
        else:
            active_start = _parse_iso_date(props.get("DAILY_FIRST_DATE") or props.get("FIRST_DATE"))
            active_end = _parse_iso_date(props.get("DAILY_LAST_DATE") or props.get("LAST_DATE"))

        stations.append(
            CandidateStation(
                provider="eccc_geomet",
                station_id=station_id,
                name=name,
                latitude=lat,
                longitude=lon,
                elevation_m=elev,
                active_start=active_start,
                active_end=active_end,
            )
        )
    return stations


def parse_eccc_hourly_geojson(
    payload: dict[str, Any],
    *,
    station_timezone: str | None = None,
) -> dict[datetime, float | None]:
    """Parse ECCC `climate-hourly` GeoJSON FeatureCollection into UTC hourly °C map."""
    features = payload.get("features")
    if not isinstance(features, list):
        raise WeatherProviderError("ECCC climate-hourly GeoJSON is missing 'features' list.")

    best_by_hour: dict[datetime, tuple[float, float, datetime]] = {}
    seen_hours: set[datetime] = set()

    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties")
        if not isinstance(props, dict):
            continue

        obs_dt = _parse_eccc_datetime(props, station_timezone=station_timezone)
        if obs_dt is None:
            continue

        hour_utc, abs_offset = align_observation_to_hour_utc(obs_dt)
        seen_hours.add(hour_utc)

        temp_flag = str(props.get("TEMP_FLAG") or "").strip().upper()
        if temp_flag == "M":
            continue

        temp_c = scrub_temperature(_parse_optional_float(props.get("TEMP")))
        if temp_c is None:
            continue

        prev = best_by_hour.get(hour_utc)
        candidate = (temp_c, abs_offset, obs_dt)
        if prev is None or (candidate[1], candidate[2]) < (prev[1], prev[2]):
            best_by_hour[hour_utc] = candidate

    return {
        hour_utc: (best_by_hour[hour_utc][0] if hour_utc in best_by_hour else None)
        for hour_utc in seen_hours
    }


def parse_eccc_daily_geojson(payload: dict[str, Any]) -> dict[date, float | None]:
    """Parse ECCC `climate-daily` GeoJSON FeatureCollection into daily °C map."""
    features = payload.get("features")
    if not isinstance(features, list):
        raise WeatherProviderError("ECCC climate-daily GeoJSON is missing 'features' list.")

    daily: dict[date, float | None] = {}
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties")
        if not isinstance(props, dict):
            continue

        obs_date = _parse_iso_date(props.get("LOCAL_DATE"))
        if obs_date is None:
            continue

        mean_temp = scrub_temperature(_parse_optional_float(props.get("MEAN_TEMPERATURE")))
        if mean_temp is None:
            tmax = scrub_temperature(_parse_optional_float(props.get("MAX_TEMPERATURE")))
            tmin = scrub_temperature(_parse_optional_float(props.get("MIN_TEMPERATURE")))
            if tmax is not None and tmin is not None:
                mean_temp = round((tmax + tmin) / 2.0, 4)

        daily[obs_date] = mean_temp
    return daily


def _find_next_link_href(payload: dict[str, Any]) -> str | None:
    links = payload.get("links")
    if not isinstance(links, list):
        return None
    for link in links:
        if isinstance(link, dict) and link.get("rel") == "next":
            href = link.get("href")
            if isinstance(href, str) and href.strip():
                return href.strip()
    return None


class EcccGeometClient:
    """HTTP client for ECCC MSC GeoMet `climate-stations`, `climate-daily`, and `climate-hourly`."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        cache: WeatherFileCache | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._cache = cache
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep_fn = sleep_fn

    def _get_cached_json(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        validate_allowed_https_url(
            url,
            allowed_hosts=ECCC_ALLOWED_HOSTS,
            provider_label="ECCC GeoMet",
        )
        cache_key: str | None = None
        if self._cache is not None:
            cache_key = self._cache.make_key(
                "eccc_geomet",
                {"url": url, "params": params or {}},
            )
            cached = self._cache.get("eccc_geomet", cache_key)
            if cached is not None:
                return cached

        payload = get_json_with_retries(
            self._client,
            url,
            params=params,
            provider_label="ECCC GeoMet",
            max_retries=self._max_retries,
            backoff_base_seconds=self._backoff_base_seconds,
            sleep_fn=self._sleep_fn,
        )
        if self._cache is not None and cache_key is not None:
            self._cache.set("eccc_geomet", cache_key, payload)
        return payload

    def _paginate_features(
        self,
        *,
        base_url: str,
        initial_params: dict[str, str],
        station_id: str,
        page_limit: int,
        max_pages: int,
    ) -> list[dict[str, Any]]:
        """Fetch all GeoJSON pages following `links[rel='next'].href` verbatim.

        Falls back to advancing ``offset += len(features)`` (never ``page_idx * page_limit``)
        when a server omits ``links[rel='next']`` yet returns a full page. Raises
        ``WeatherProviderError`` if ``max_pages`` is exhausted before pagination finishes.
        """
        if page_limit <= 0:
            raise ValueError("page_limit must be positive.")
        if max_pages <= 0:
            raise ValueError("max_pages must be positive.")

        pages: list[dict[str, Any]] = []
        next_url: str = base_url
        next_params: dict[str, str] | None = {
            **initial_params,
            "limit": str(page_limit),
            "offset": "0",
        }
        offset = 0
        seen_hrefs: set[str] = set()

        for page_idx in range(max_pages):
            payload = self._get_cached_json(next_url, params=next_params)
            pages.append(payload)

            features = payload.get("features")
            if not isinstance(features, list):
                raise WeatherProviderError(
                    f"ECCC GeoMet response for station {station_id} is missing 'features' list."
                )
            feature_count = len(features)
            rel_next = _find_next_link_href(payload)

            if rel_next is not None:
                validated_next = validate_allowed_https_url(
                    rel_next,
                    allowed_hosts=ECCC_ALLOWED_HOSTS,
                    provider_label="ECCC GeoMet",
                )
                if validated_next in seen_hrefs:
                    raise WeatherProviderError(
                        f"ECCC GeoMet pagination loop detected for station {station_id} "
                        f"at URL '{validated_next}'."
                    )
                if page_idx + 1 >= max_pages:
                    raise WeatherProviderError(
                        f"ECCC GeoMet pagination exhausted max_pages={max_pages} for station "
                        f"{station_id} while rel='next' link remained."
                    )
                seen_hrefs.add(validated_next)
                offset += feature_count
                next_url = validated_next
                next_params = None
                continue

            if feature_count == 0 or feature_count < page_limit:
                return pages

            # In OGC API Features, an explicit `links` array without `rel='next'` signals
            # the final page even when `len(features) == page_limit`.
            if isinstance(payload.get("links"), list):
                return pages

            # Fallback when `links` is omitted and server returned a full page.
            if page_idx + 1 >= max_pages:
                raise WeatherProviderError(
                    f"ECCC GeoMet pagination exhausted max_pages={max_pages} for station "
                    f"{station_id} after receiving a full page ({feature_count} features)."
                )
            offset += feature_count
            next_url = base_url
            next_params = {
                **initial_params,
                "limit": str(page_limit),
                "offset": str(offset),
            }

        return pages

    def discover_stations(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        *,
        granularity: Granularity = Granularity.DAILY,
        match_config: StationMatchConfig | None = None,
        limit: int = 200,
    ) -> tuple[RankedStation, ...]:
        """Discover and rank Canadian climate stations within max_radius_km."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(
            location.latitude,
            location.longitude,
            cfg.max_radius_km,
        )
        # OGC API bbox order is min_lon,min_lat,max_lon,max_lat.
        params = {
            "f": "json",
            "bbox": f"{min_lon:.4f},{min_lat:.4f},{max_lon:.4f},{max_lat:.4f}",
            "limit": str(limit),
        }
        payload = self._get_cached_json(ECCC_STATIONS_URL, params)
        candidates = parse_eccc_stations_geojson(payload, granularity=granularity)
        return rank_candidate_stations(
            candidates,
            location.latitude,
            location.longitude,
            start_date,
            end_date,
            config=cfg,
        )

    def fetch_hourly_station_series(
        self,
        station: CandidateStation,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        *,
        timezone: str = "UTC",
        fallback_reason: str | None = None,
        page_limit: int = DEFAULT_ECCC_PAGE_LIMIT,
        max_pages: int = DEFAULT_ECCC_MAX_PAGES,
    ) -> WeatherSeries:
        """Fetch paginated `climate-hourly` observations for one ECCC station."""
        hourly_temps: dict[datetime, float | None] = {}
        hourly_grid = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
        datetime_range = (
            f"{hourly_grid[0].strftime('%Y-%m-%dT%H:%M:%SZ')}/"
            f"{hourly_grid[-1].strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )

        pages = self._paginate_features(
            base_url=ECCC_HOURLY_URL,
            initial_params={
                "f": "json",
                "CLIMATE_IDENTIFIER": station.station_id,
                "datetime": datetime_range,
            },
            station_id=station.station_id,
            page_limit=page_limit,
            max_pages=max_pages,
        )
        for payload in pages:
            page_hourly = parse_eccc_hourly_geojson(payload, station_timezone=timezone)
            hourly_temps.update(page_hourly)

        return build_weather_series_from_hourly(
            station=station,
            hourly_temps_c=hourly_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            attribution=ECCC_HOURLY_ATTRIBUTION,
            timezone=timezone,
            fallback_reason=fallback_reason,
            source_tier="ground_station",
        )

    def fetch_station_series(
        self,
        station: CandidateStation,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        *,
        timezone: str = "UTC",
        fallback_reason: str | None = None,
        page_limit: int = DEFAULT_ECCC_PAGE_LIMIT,
        max_pages: int = DEFAULT_ECCC_MAX_PAGES,
    ) -> WeatherSeries:
        """Fetch paginated `climate-hourly` or `climate-daily` observations for one station."""
        if granularity == Granularity.HOURLY:
            return self.fetch_hourly_station_series(
                station,
                location,
                start_date,
                end_date,
                timezone=timezone,
                fallback_reason=fallback_reason,
                page_limit=page_limit,
                max_pages=max_pages,
            )

        daily_temps: dict[date, float | None] = {}
        datetime_range = f"{start_date.isoformat()}T00:00:00Z/{end_date.isoformat()}T23:59:59Z"

        pages = self._paginate_features(
            base_url=ECCC_DAILY_URL,
            initial_params={
                "f": "json",
                "CLIMATE_IDENTIFIER": station.station_id,
                "datetime": datetime_range,
            },
            station_id=station.station_id,
            page_limit=page_limit,
            max_pages=max_pages,
        )
        for payload in pages:
            page_daily = parse_eccc_daily_geojson(payload)
            daily_temps.update(page_daily)

        return build_weather_series_from_daily(
            station=station,
            daily_temps_c=daily_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            granularity=granularity,
            attribution=ECCC_ATTRIBUTION,
            timezone=timezone,
            fallback_reason=fallback_reason,
            source_tier="ground_station",
        )

    def fetch_ranked_with_fallback(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        *,
        timezone: str = "UTC",
        match_config: StationMatchConfig | None = None,
        candidate_stations: Sequence[CandidateStation] | None = None,
    ) -> tuple[WeatherSeries | None, list[str]]:
        """Fetch top-k ranked ECCC stations with 1st/2nd/3rd nearest-station gap filling.

        Fetches the primary ranked station first. If any timestamp slots are ``None``,
        fetches the 2nd and 3rd nearest stations and fills ONLY missing slots without
        overwriting primary observations.
        """
        cfg = match_config if match_config is not None else StationMatchConfig()
        reasons: list[str] = []

        if candidate_stations is not None:
            ranked = rank_candidate_stations(
                candidate_stations,
                location.latitude,
                location.longitude,
                start_date,
                end_date,
                config=cfg,
            )
        else:
            try:
                ranked = self.discover_stations(
                    location,
                    start_date,
                    end_date,
                    granularity=granularity,
                    match_config=cfg,
                )
            except WeatherProviderError as exc:
                reasons.append(f"eccc_geomet discovery failed: {exc}")
                return None, reasons

        if not ranked:
            reasons.append(
                f"eccc_geomet found no stations within {cfg.max_radius_km:.0f} km "
                "overlapping date range"
            )
            return None, reasons

        primary_series: WeatherSeries | None = None
        backup_series: list[WeatherSeries] = []

        for item in ranked:
            station = item.station
            try:
                series = self.fetch_station_series(
                    station,
                    location,
                    start_date,
                    end_date,
                    granularity,
                    timezone=timezone,
                )
            except WeatherProviderError as exc:
                reasons.append(f"eccc_geomet station {station.station_id} failed: {exc}")
                continue

            if primary_series is None:
                if series.missing_temperature_count == len(series.points):
                    reasons.append(
                        f"eccc_geomet station {station.station_id} had 100.00% missing"
                    )
                    backup_series.append(series)
                    continue
                primary_series = series
                if primary_series.missing_temperature_count == 0:
                    return primary_series, reasons
                continue

            backup_series.append(series)

        if primary_series is None:
            return (backup_series[0], reasons) if backup_series else (None, reasons)

        merged, _, fill_notes = merge_station_series_gap_fill(primary_series, backup_series)
        reasons.extend(fill_notes)
        if merged.missing_temperature_pct > cfg.max_missing_pct:
            reasons.append(
                f"eccc_geomet station {merged.station.station_id} had "
                f"{merged.missing_temperature_pct:.2f}% missing (> {cfg.max_missing_pct:.2f}%)"
            )
        return merged, reasons
