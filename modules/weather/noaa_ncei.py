"""NOAA NCEI HTTPS Access Data Service v1 client (`daily-summaries` & `global-hourly`)."""

from __future__ import annotations

import csv
import io
import math
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime

import httpx

from contracts import Granularity, WeatherSeries
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import WeatherProviderError
from modules.weather.geocoding import ResolvedLocation
from modules.weather.http_utils import get_with_retries
from modules.weather.nasa_power import expected_hourly_timestamps, scrub_temperature
from modules.weather.station_matching import (
    CandidateStation,
    RankedStation,
    StationMatchConfig,
    align_observation_to_hour_utc,
    bounding_box_for_radius,
    build_weather_series_from_daily,
    build_weather_series_from_hourly,
    rank_candidate_stations,
)

NOAA_NCEI_DATA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
NOAA_NCEI_ATTRIBUTION = (
    "NOAA National Centers for Environmental Information (NCEI) "
    "Access Data Service v1 (GHCN-Daily / daily-summaries)"
)
NOAA_NCEI_HOURLY_ATTRIBUTION = (
    "NOAA National Centers for Environmental Information (NCEI) "
    "Access Data Service v1 (ISD / global-hourly)"
)
VALID_ISD_TMP_QC_CODES = frozenset({"0", "1", "4", "5", "C", "I"})
_SKIPPED_REPORT_TYPES = frozenset({"SOD", "SOM"})
_ISD_QC_RANK = {
    "1": 0,
    "5": 0,
    "0": 1,
    "4": 1,
    "C": 1,
    "I": 1,
    "": 2,
}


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


def parse_noaa_isd_tmp(raw: str | None) -> tuple[float | None, int | None]:
    """Parse a NOAA ISD `global-hourly` TMP field (e.g. `'+0255,1'` -> `(25.5, 0)`).

    Returns ``(temperature_c, qc_rank)`` where ``qc_rank`` orders full-QC codes (``1``/``5``)
    ahead of gross-limit/legacy codes (``0``/``4``/``C``/``I``). Rejects sentinel values
    (``±9999``, ``±999``), suspect/erroneous/missing QC codes (``2``, ``3``, ``6``, ``7``, ``9``),
    and out-of-range temperatures outside ``[-90.0, 70.0]`` °C.
    """
    if raw is None:
        return None, None
    stripped = raw.strip()
    if not stripped:
        return None, None

    if "," in stripped:
        temp_part, qc_part = stripped.split(",", 1)
        qc_code = qc_part.strip().upper()
        if qc_code and qc_code not in VALID_ISD_TMP_QC_CODES:
            return None, None
    else:
        temp_part = stripped
        qc_code = ""

    raw_val = _parse_optional_float(temp_part)
    if raw_val is None:
        return None, None
    if (
        math.isclose(abs(raw_val), 9999.0, abs_tol=1e-6)
        or math.isclose(abs(raw_val), 999.0, abs_tol=1e-6)
    ):
        return None, None

    temp_c = scrub_temperature(round(raw_val / 10.0, 4))
    if temp_c is None:
        return None, None
    return temp_c, _ISD_QC_RANK.get(qc_code, 2)


def _parse_noaa_utc_datetime(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        dt = datetime.fromisoformat(stripped)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_noaa_hourly_csv(
    csv_text: str,
) -> dict[str, tuple[CandidateStation, dict[datetime, float | None]]]:
    """Parse NOAA NCEI `global-hourly` CSV into per-station metadata and UTC hourly °C maps.

    Sub-hour observations (e.g., ASOS/METAR ``:51`` or ``:54``) are deterministically snapped to
    their nearest top-of-hour UTC slot without interpolation. When multiple valid readings fall
    into the same hour, the observation closest to ``:00`` wins (tie-broken by ISD QC rank, then
    earlier timestamp). Summary rows (``SOD``/``SOM``) are skipped.
    """
    stripped = csv_text.strip()
    if not stripped:
        return {}

    reader = csv.DictReader(io.StringIO(stripped))
    if reader.fieldnames is None:
        raise WeatherProviderError("NOAA NCEI global-hourly CSV response is missing header row.")

    stations: dict[str, CandidateStation] = {}
    best_by_station: dict[str, dict[datetime, tuple[float, float, int, datetime]]] = {}
    seen_hours_by_station: dict[str, set[datetime]] = {}

    for row in reader:
        station_id = (row.get("STATION") or "").strip()
        date_raw = (row.get("DATE") or "").strip()
        if not station_id or not date_raw:
            continue

        report_type = (row.get("REPORT_TYPE") or "").strip().upper()
        if report_type in _SKIPPED_REPORT_TYPES:
            continue

        obs_dt = _parse_noaa_utc_datetime(date_raw)
        if obs_dt is None:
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
            best_by_station[station_id] = {}
            seen_hours_by_station[station_id] = set()

        hour_utc, abs_offset = align_observation_to_hour_utc(obs_dt)
        seen_hours_by_station[station_id].add(hour_utc)

        temp_c, qc_rank = parse_noaa_isd_tmp(row.get("TMP"))
        if temp_c is None or qc_rank is None:
            continue

        prev = best_by_station[station_id].get(hour_utc)
        candidate = (temp_c, abs_offset, qc_rank, obs_dt)
        if prev is None or (candidate[1], candidate[2], candidate[3]) < (prev[1], prev[2], prev[3]):
            best_by_station[station_id][hour_utc] = candidate

    result: dict[str, tuple[CandidateStation, dict[datetime, float | None]]] = {}
    for sid, station in stations.items():
        hourly_map: dict[datetime, float | None] = {}
        for hour_utc in seen_hours_by_station[sid]:
            winner = best_by_station[sid].get(hour_utc)
            hourly_map[hour_utc] = winner[0] if winner is not None else None
        result[sid] = (station, hourly_map)
    return result


class NoaaNceiClient:
    """HTTP client for NOAA NCEI Access Data Service v1 daily and global-hourly summaries."""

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
        """Query NOAA NCEI within the configured radius and rank matching stations."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(
            location.latitude,
            location.longitude,
            cfg.max_radius_km,
        )
        # NOAA NCEI boundingBox order is north,west,south,east.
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
        """Query NOAA NCEI `global-hourly` within radius and rank matching stations."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        hourly_grid = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
        query_start = min(start_date, hourly_grid[0].date())
        query_end = max(end_date, hourly_grid[-1].date())
        min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(
            location.latitude,
            location.longitude,
            cfg.max_radius_km,
        )
        # NOAA NCEI boundingBox order is north,west,south,east.
        params = {
            "dataset": "global-hourly",
            "dataTypes": "TMP",
            "format": "csv",
            "includeStationName": "true",
            "includeStationLocation": "true",
            "boundingBox": f"{max_lat:.4f},{min_lon:.4f},{min_lat:.4f},{max_lon:.4f}",
            "startDate": query_start.isoformat(),
            "endDate": query_end.isoformat(),
        }
        csv_text = self._fetch_csv(params)
        parsed = parse_noaa_hourly_csv(csv_text)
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
        """Fetch an hourly WeatherSeries from NOAA NCEI `global-hourly` for one station."""
        hourly_temps: dict[datetime, float | None]
        effective_station = station

        if prefetched_hourly is not None:
            hourly_temps = prefetched_hourly
        else:
            hourly_grid = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
            query_start = min(start_date, hourly_grid[0].date())
            query_end = max(end_date, hourly_grid[-1].date())
            params = {
                "dataset": "global-hourly",
                "dataTypes": "TMP",
                "format": "csv",
                "includeStationName": "true",
                "includeStationLocation": "true",
                "stations": station.station_id,
                "startDate": query_start.isoformat(),
                "endDate": query_end.isoformat(),
            }
            csv_text = self._fetch_csv(params)
            parsed = parse_noaa_hourly_csv(csv_text)
            if station.station_id in parsed:
                effective_station, hourly_temps = parsed[station.station_id]
            elif len(parsed) == 1:
                effective_station, hourly_temps = next(iter(parsed.values()))
            else:
                hourly_temps = {}

        return build_weather_series_from_hourly(
            station=effective_station,
            hourly_temps_c=hourly_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            attribution=NOAA_NCEI_HOURLY_ATTRIBUTION,
            timezone=timezone,
            fallback_reason=fallback_reason,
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
        """Fetch hourly, daily, or monthly WeatherSeries for one NOAA NCEI station."""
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
        """Try top-k ranked NOAA NCEI stations, cascading on errors or >max_missing_pct gaps."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        reasons: list[str] = []
        prefetched_daily: dict[str, dict[date, float | None]] = {}
        prefetched_hourly: dict[str, dict[datetime, float | None]] = {}

        if candidate_stations is not None:
            ranked = rank_candidate_stations(
                candidate_stations,
                location.latitude,
                location.longitude,
                start_date,
                end_date,
                config=cfg,
            )
        elif granularity == Granularity.HOURLY:
            try:
                ranked, prefetched_hourly = self.discover_hourly_stations_and_data(
                    location,
                    start_date,
                    end_date,
                    timezone=timezone,
                    match_config=cfg,
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ncei hourly discovery failed: {exc}")
                return None, reasons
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

        best_series: WeatherSeries | None = None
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
                    prefetched_hourly=prefetched_hourly.get(station.station_id),
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ncei station {station.station_id} failed: {exc}")
                continue

            if (
                best_series is None
                or series.missing_temperature_pct < best_series.missing_temperature_pct
            ):
                best_series = series

            if series.missing_temperature_pct <= cfg.max_missing_pct:
                return series, reasons

            reasons.append(
                f"noaa_ncei station {station.station_id} had "
                f"{series.missing_temperature_pct:.2f}% missing (> {cfg.max_missing_pct:.2f}%)"
            )

        return best_series, reasons
