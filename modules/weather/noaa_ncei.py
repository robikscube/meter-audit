"""NOAA NCEI Access Data Service v1 client (`daily-summaries` + GHCNh hourly delegation)."""

from __future__ import annotations

import csv
import io
import math
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime

import httpx

from contracts import Granularity, WeatherSeries
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import WeatherProviderError
from modules.weather.geocoding import ResolvedLocation
from modules.weather.http_utils import get_with_retries
from modules.weather.nasa_power import scrub_temperature
from modules.weather.noaa_ghcnh import (
    NoaaGhcnhClient,
    parse_noaa_ghcnh_csv,
)
from modules.weather.station_matching import (
    CandidateStation,
    RankedStation,
    StationMatchConfig,
    bounding_box_for_radius,
    build_weather_series_from_daily,
    merge_station_series_gap_fill,
    rank_candidate_stations,
)

NOAA_NCEI_DATA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
NOAA_NCEI_ATTRIBUTION = (
    "NOAA National Centers for Environmental Information (NCEI) "
    "Access Data Service v1 (GHCN-Daily / daily-summaries)"
)


def _parse_optional_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        value = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value


def _parse_noaa_temp(raw: str | None, *, units_metric: bool) -> float | None:
    value = _parse_optional_float(raw)
    if value is None:
        return None
    if not units_metric:
        # Legacy GHCN-Daily responses without units=metric report tenths of °C.
        if math.isclose(value, -999.0, abs_tol=1e-6) or math.isclose(value, -9999.0, abs_tol=1e-6):
            return None
        value = value / 10.0
    return scrub_temperature(value)


def _scrub_elevation(raw: str | None) -> float | None:
    value = _parse_optional_float(raw)
    if value is None:
        return None
    if math.isclose(value, -999.0, abs_tol=1e-6) or math.isclose(value, -9999.0, abs_tol=1e-6):
        return None
    return value


def parse_noaa_daily_csv(
    csv_text: str,
    *,
    units_metric: bool = True,
) -> dict[str, tuple[CandidateStation, dict[date, float | None]]]:
    """Parse NOAA NCEI `daily-summaries` CSV into per-station metadata and daily °C maps."""
    stripped = csv_text.strip()
    if not stripped:
        return {}

    reader = csv.DictReader(io.StringIO(stripped))
    if reader.fieldnames is None:
        raise WeatherProviderError("NOAA NCEI CSV response is missing header row.")

    stations: dict[str, CandidateStation] = {}
    daily_by_station: dict[str, dict[date, float | None]] = {}

    for row in reader:
        station_id = (row.get("STATION") or "").strip()
        date_raw = (row.get("DATE") or "").strip()
        if not station_id or not date_raw:
            continue

        try:
            obs_date = date.fromisoformat(date_raw[:10])
        except ValueError:
            continue

        if station_id not in stations:
            lat = _parse_optional_float(row.get("LATITUDE"))
            lon = _parse_optional_float(row.get("LONGITUDE"))
            if (
                lat is None
                or lon is None
                or not (-90.0 <= lat <= 90.0)
                or not (-180.0 <= lon <= 180.0)
            ):
                continue
            name_raw = (row.get("NAME") or "").strip()
            stations[station_id] = CandidateStation(
                provider="noaa_ncei",
                station_id=station_id,
                name=name_raw or None,
                latitude=lat,
                longitude=lon,
                elevation_m=_scrub_elevation(row.get("ELEVATION")),
            )
            daily_by_station[station_id] = {}

        tavg = _parse_noaa_temp(row.get("TAVG"), units_metric=units_metric)
        if tavg is None:
            tmax = _parse_noaa_temp(row.get("TMAX"), units_metric=units_metric)
            tmin = _parse_noaa_temp(row.get("TMIN"), units_metric=units_metric)
            if tmax is not None and tmin is not None:
                tavg = round((tmax + tmin) / 2.0, 4)

        daily_by_station[station_id][obs_date] = tavg

    return {sid: (stations[sid], daily_by_station[sid]) for sid in stations}


def parse_noaa_hourly_csv(
    csv_text: str,
) -> dict[str, tuple[CandidateStation, dict[datetime, float | None]]]:
    """Parse NOAA NCEI GHCNh hourly CSV/PSV text (delegates to ``parse_noaa_ghcnh_csv``)."""
    return parse_noaa_ghcnh_csv(csv_text)


class NoaaNceiClient:
    """HTTP client for NOAA NCEI GHCN-Daily summaries and delegated GHCNh hourly fetches."""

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
        self._ghcnh = NoaaGhcnhClient(
            client=client,
            cache=cache,
            max_retries=max_retries,
            backoff_base_seconds=backoff_base_seconds,
            sleep_fn=sleep_fn,
        )

    def _fetch_csv(self, params: dict[str, str]) -> str:
        cache_key: str | None = None
        if self._cache is not None:
            cache_key = self._cache.make_key(
                "noaa_ncei",
                {"url": NOAA_NCEI_DATA_URL, "params": params},
            )
            cached = self._cache.get("noaa_ncei", cache_key)
            if cached is not None and isinstance(cached.get("csv_text"), str):
                return str(cached["csv_text"])

        response = get_with_retries(
            self._client,
            NOAA_NCEI_DATA_URL,
            params=params,
            provider_label="NOAA NCEI",
            max_retries=self._max_retries,
            backoff_base_seconds=self._backoff_base_seconds,
            sleep_fn=self._sleep_fn,
        )
        csv_text = response.text
        if self._cache is not None and cache_key is not None:
            self._cache.set("noaa_ncei", cache_key, {"csv_text": csv_text})
        return csv_text

    def discover_stations_and_data(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        *,
        match_config: StationMatchConfig | None = None,
    ) -> tuple[tuple[RankedStation, ...], dict[str, dict[date, float | None]]]:
        """Query NOAA NCEI GHCN-Daily within radius and rank matching stations."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(
            location.latitude,
            location.longitude,
            cfg.max_radius_km,
        )
        params = {
            "dataset": "daily-summaries",
            "dataTypes": "TAVG,TMAX,TMIN",
            "units": "metric",
            "format": "csv",
            "includeStationName": "true",
            "includeStationLocation": "true",
            "boundingBox": f"{max_lat:.4f},{min_lon:.4f},{min_lat:.4f},{max_lon:.4f}",
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }
        csv_text = self._fetch_csv(params)
        parsed = parse_noaa_daily_csv(csv_text, units_metric=True)
        candidates = [entry[0] for entry in parsed.values()]
        ranked = rank_candidate_stations(
            candidates,
            location.latitude,
            location.longitude,
            start_date,
            end_date,
            config=cfg,
        )
        prefetched = {sid: entry[1] for sid, entry in parsed.items()}
        return ranked, prefetched

    def discover_hourly_stations_and_data(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        *,
        timezone: str = "UTC",
        match_config: StationMatchConfig | None = None,
    ) -> tuple[tuple[RankedStation, ...], dict[str, dict[datetime, float | None]]]:
        """Delegate hourly station discovery to NOAA NCEI GHCNh."""
        return self._ghcnh.discover_hourly_stations_and_data(
            location,
            start_date,
            end_date,
            timezone=timezone,
            match_config=match_config,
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
        prefetched_hourly: dict[datetime, float | None] | None = None,
    ) -> WeatherSeries:
        """Delegate hourly station fetching to NOAA NCEI GHCNh."""
        return self._ghcnh.fetch_hourly_station_series(
            station,
            location,
            start_date,
            end_date,
            timezone=timezone,
            fallback_reason=fallback_reason,
            prefetched_hourly=prefetched_hourly,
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
        prefetched_daily: dict[date, float | None] | None = None,
        prefetched_hourly: dict[datetime, float | None] | None = None,
    ) -> WeatherSeries:
        """Fetch hourly (GHCNh), daily, or monthly (GHCN-Daily) WeatherSeries."""
        if granularity == Granularity.HOURLY:
            return self.fetch_hourly_station_series(
                station,
                location,
                start_date,
                end_date,
                timezone=timezone,
                fallback_reason=fallback_reason,
                prefetched_hourly=prefetched_hourly,
            )

        daily_temps: dict[date, float | None]
        effective_station = station

        if prefetched_daily is not None:
            daily_temps = prefetched_daily
        else:
            params = {
                "dataset": "daily-summaries",
                "dataTypes": "TAVG,TMAX,TMIN",
                "units": "metric",
                "format": "csv",
                "includeStationName": "true",
                "includeStationLocation": "true",
                "stations": station.station_id,
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            }
            csv_text = self._fetch_csv(params)
            parsed = parse_noaa_daily_csv(csv_text, units_metric=True)
            if station.station_id in parsed:
                effective_station, daily_temps = parsed[station.station_id]
            elif len(parsed) == 1:
                effective_station, daily_temps = next(iter(parsed.values()))
            else:
                daily_temps = {}

        return build_weather_series_from_daily(
            station=effective_station,
            daily_temps_c=daily_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            granularity=granularity,
            attribution=NOAA_NCEI_ATTRIBUTION,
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
        """Try top-k ranked NOAA stations with deterministic nearest-station gap filling."""
        if granularity == Granularity.HOURLY:
            return self._ghcnh.fetch_ranked_with_fallback(
                location,
                start_date,
                end_date,
                granularity,
                timezone=timezone,
                match_config=match_config,
                candidate_stations=candidate_stations,
            )

        cfg = match_config if match_config is not None else StationMatchConfig()
        reasons: list[str] = []
        prefetched_daily: dict[str, dict[date, float | None]] = {}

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
                ranked, prefetched_daily = self.discover_stations_and_data(
                    location,
                    start_date,
                    end_date,
                    match_config=cfg,
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ncei discovery failed: {exc}")
                return None, reasons

        if not ranked:
            reasons.append(
                f"noaa_ncei found no stations within {cfg.max_radius_km:.0f} km "
                "overlapping date range"
            )
            return None, reasons

        fetched_series: list[WeatherSeries] = []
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
                    prefetched_daily=prefetched_daily.get(station.station_id),
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ncei station {station.station_id} failed: {exc}")
                continue
            fetched_series.append(series)

        if not fetched_series:
            return None, reasons

        primary_idx = next(
            (
                i
                for i, s in enumerate(fetched_series)
                if s.missing_temperature_count < len(s.points)
            ),
            0,
        )
        primary = fetched_series[primary_idx]
        if primary_idx > 0:
            for skipped in fetched_series[:primary_idx]:
                reasons.append(
                    f"noaa_ncei station {skipped.station.station_id} had 100.00% missing"
                )
        merged, _, fill_notes = merge_station_series_gap_fill(
            primary, fetched_series[primary_idx + 1 :]
        )
        reasons.extend(fill_notes)
        if merged.missing_temperature_pct > cfg.max_missing_pct:
            reasons.append(
                f"noaa_ncei station {merged.station.station_id} had "
                f"{merged.missing_temperature_pct:.2f}% missing (> {cfg.max_missing_pct:.2f}%)"
            )
            best_single = min(fetched_series, key=lambda s: s.missing_temperature_pct)
            if best_single.missing_temperature_pct < merged.missing_temperature_pct:
                return best_single, reasons
        return merged, reasons
