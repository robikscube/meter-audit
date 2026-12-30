"""Zero-dependency NOAA NCEI GHCNh hourly client with stdlib SQLite cache.

Queries NOAA NCEI Access Data Service v1 using the modern Global Historical Climatology
Network hourly dataset (``global-historical-climatology-network-hourly``). Also supports
GHCNh Parquet bytes (via optional lazy ``pyarrow`` import) and exposes a safe lazy
``eeweather`` cache-redirection hook when ``eeweather`` is installed at runtime.
"""

from __future__ import annotations

import csv
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from contracts import Granularity, WeatherSeries
from modules.weather.cache import WeatherFileCache, default_cache_dir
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
    merge_station_series_gap_fill,
    rank_candidate_stations,
)

NOAA_GHCNH_DATA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
NOAA_GHCNH_DATASET = "global-historical-climatology-network-hourly"
NOAA_GHCNH_DAILY_DATASET = "daily-summaries"
NOAA_GHCNH_ATTRIBUTION = (
    "NOAA National Centers for Environmental Information (NCEI) "
    "Global Historical Climatology Network hourly (GHCNh)"
)
NOAA_GHCNH_DAILY_ATTRIBUTION = (
    "NOAA National Centers for Environmental Information (NCEI) "
    "Access Data Service v1 (GHCN-Daily / daily-summaries)"
)

# GHCNh temperature quality codes accepted for M&V baseline modeling:
# 1/5 = passed all QC checks; 0/4 = passed gross limits; C/I = legacy pass; "" = unflagged.
VALID_GHCNH_TEMP_QC_CODES: frozenset[str] = frozenset({"", "0", "1", "4", "5", "C", "I"})
_GHCNH_QC_RANK: dict[str, int] = {
    "1": 0,
    "5": 0,
    "0": 1,
    "4": 1,
    "C": 1,
    "I": 1,
    "": 2,
}
_SKIPPED_REPORT_TYPES: frozenset[str] = frozenset({"SOD", "SOM"})


def is_eeweather_available() -> bool:
    """Return True when the optional ``eeweather`` package is importable at runtime."""
    return importlib.util.find_spec("eeweather") is not None


def configure_eeweather_cache(cache_dir: Path | str | None = None) -> Path | None:
    """Redirect optional ``eeweather`` SQLite cache under METER_AUDIT_WEATHER_CACHE_DIR.

    Returns the configured SQLite DB path when ``eeweather`` is installed, else ``None``.
    Always prevents writes under ``~/.eeweather/`` and disables background GitHub
    station-registry auto-updates so strict SSRF egress allowlisting remains intact.
    """
    if not is_eeweather_available():
        return None

    root = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    db_path = root / "eeweather" / "cache.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    os.environ["EEWEATHER_CACHE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["EEWEATHER_AUTO_UPDATE_METADATA"] = "0"

    try:
        eeweather_mod = importlib.import_module("eeweather")
        cache_mod = getattr(eeweather_mod, "cache", None)
        set_path = getattr(cache_mod, "set_path", None) if cache_mod is not None else None
        if callable(set_path):
            set_path(str(db_path))
        # Disable background GitHub metadata fetches if exposed by installed version.
        for attr in ("connections", "metadata"):
            sub = getattr(eeweather_mod, attr, None)
            if sub is not None and hasattr(sub, "AUTO_UPDATE_METADATA"):
                sub.AUTO_UPDATE_METADATA = False
    except Exception:
        return None
    return db_path


class NoaaGhcnhSqliteCache:
    """Local stdlib ``sqlite3`` cache for NOAA GHCNh payloads under the weather cache dir."""

    def __init__(
        self,
        cache_dir: Path | str | None = None,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive when provided.")
        root = Path(cache_dir) if cache_dir is not None else default_cache_dir()
        self._db_path = root / "noaa_ghcnh" / "ghcnh_cache.db"
        self._ttl_seconds = ttl_seconds
        self._initialized = False

    @property
    def db_path(self) -> Path:
        """Absolute path to the SQLite cache database."""
        return self._db_path

    def _ensure_schema(self) -> None:
        if self._initialized and self._db_path.is_file():
            return
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    cached_at_epoch REAL NOT NULL
                )
                """
            )
            conn.commit()
        self._initialized = True

    @staticmethod
    def make_key(url: str, params: Mapping[str, str]) -> str:
        """Compute deterministic SHA-256 hex key for a GHCNh HTTP request."""
        canonical = json.dumps(
            {"url": url, "params": dict(params)},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def get(self, key: str) -> str | None:
        """Return cached text payload or None on miss, expiry, or corruption."""
        if not self._db_path.is_file():
            return None
        try:
            self._ensure_schema()
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                row = conn.execute(
                    "SELECT payload, cached_at_epoch FROM http_cache WHERE cache_key = ?",
                    (key,),
                ).fetchone()
        except sqlite3.Error:
            return None

        if row is None:
            return None
        payload, cached_at = row
        if not isinstance(payload, str) or isinstance(cached_at, bool):
            return None
        if not isinstance(cached_at, (int, float)):
            return None
        if self._ttl_seconds is not None and (time.time() - float(cached_at)) > self._ttl_seconds:
            return None
        return payload

    def set(self, key: str, payload: str) -> Path:
        """Persist a text payload under the given SHA-256 cache key."""
        self._ensure_schema()
        with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
            conn.execute(
                """
                INSERT INTO http_cache (cache_key, payload, cached_at_epoch)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    cached_at_epoch = excluded.cached_at_epoch
                """,
                (key, payload, time.time()),
            )
            conn.commit()
        return self._db_path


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


def _scrub_elevation(raw: object) -> float | None:
    value = _parse_optional_float(raw)
    if value is None:
        return None
    if math.isclose(value, -999.0, abs_tol=1e-6) or math.isclose(value, -9999.0, abs_tol=1e-6):
        return None
    return value


def _parse_ghcnh_utc_datetime(raw: object) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        dt = datetime.fromisoformat(stripped)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_ghcnh_temperature(
    raw_temp: object,
    raw_qc: object = None,
) -> tuple[float | None, int | None]:
    """Parse a GHCNh temperature value (°C) and optional quality code.

    GHCNh reports dry-bulb temperature directly in degrees Celsius. Rejects sentinel
    values (``±999.9``, ``±999``, ``±9999``), non-accepted QC flags, and temperatures
    outside ``[-90.0, 70.0]`` °C.
    """
    qc_code = ""
    if raw_qc is not None:
        qc_code = str(raw_qc).strip().upper()
        if qc_code and qc_code not in VALID_GHCNH_TEMP_QC_CODES:
            return None, None

    value = _parse_optional_float(raw_temp)
    if value is None:
        return None, None
    for sentinel in (-9999.0, 9999.0, -999.9, 999.9, -999.0, 999.0):
        if math.isclose(value, sentinel, abs_tol=1e-6):
            return None, None

    temp_c = scrub_temperature(round(value, 4))
    if temp_c is None:
        return None, None
    return temp_c, _GHCNH_QC_RANK.get(qc_code, 2)


def _row_get(row: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _ingest_ghcnh_rows(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[CandidateStation, dict[datetime, float | None]]]:
    stations: dict[str, CandidateStation] = {}
    best_by_station: dict[str, dict[datetime, tuple[float, float, int, datetime]]] = {}
    seen_hours_by_station: dict[str, set[datetime]] = {}

    for row in rows:
        raw_sid = _row_get(row, "STATION", "Station_ID", "STATION_ID")
        raw_date = _row_get(row, "DATE", "Date")
        if raw_sid is None or raw_date is None:
            continue
        station_id = str(raw_sid).strip()
        if not station_id:
            continue

        report_type = str(_row_get(row, "REPORT_TYPE", "Report_Type") or "").strip().upper()
        if report_type in _SKIPPED_REPORT_TYPES:
            continue

        obs_dt = _parse_ghcnh_utc_datetime(raw_date)
        if obs_dt is None:
            continue

        if station_id not in stations:
            lat = _parse_optional_float(_row_get(row, "LATITUDE", "Latitude"))
            lon = _parse_optional_float(_row_get(row, "LONGITUDE", "Longitude"))
            if (
                lat is None
                or lon is None
                or not (-90.0 <= lat <= 90.0)
                or not (-180.0 <= lon <= 180.0)
            ):
                continue
            name_raw = _row_get(row, "NAME", "Station_Name", "STATION_NAME")
            name = str(name_raw).strip() if name_raw is not None else ""
            stations[station_id] = CandidateStation(
                provider="noaa_ghcnh",
                station_id=station_id,
                name=name or None,
                latitude=lat,
                longitude=lon,
                elevation_m=_scrub_elevation(_row_get(row, "ELEVATION", "Elevation")),
            )
            best_by_station[station_id] = {}
            seen_hours_by_station[station_id] = set()

        hour_utc, abs_offset = align_observation_to_hour_utc(obs_dt)
        seen_hours_by_station[station_id].add(hour_utc)

        temp_c, qc_rank = parse_ghcnh_temperature(
            _row_get(row, "temperature", "TEMPERATURE", "TEMP"),
            _row_get(row, "temperature_Quality_Code", "TEMPERATURE_QUALITY_CODE"),
        )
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


def parse_noaa_ghcnh_csv(
    csv_text: str,
    *,
    delimiter: str | None = None,
) -> dict[str, tuple[CandidateStation, dict[datetime, float | None]]]:
    """Parse NOAA NCEI GHCNh CSV or PSV text into station metadata and UTC hourly °C maps."""
    stripped = csv_text.strip()
    if not stripped:
        return {}
    first_line = stripped.splitlines()[0]
    eff_delim = delimiter if delimiter is not None else ("|" if "|" in first_line else ",")
    reader = csv.DictReader(io.StringIO(stripped), delimiter=eff_delim)
    if reader.fieldnames is None:
        raise WeatherProviderError("NOAA GHCNh response is missing header row.")
    return _ingest_ghcnh_rows(list(reader))


def parse_noaa_ghcnh_parquet(
    parquet_bytes: bytes,
) -> dict[str, tuple[CandidateStation, dict[datetime, float | None]]]:
    """Parse NOAA NCEI GHCNh Parquet bytes using optional lazy ``pyarrow`` import."""
    if importlib.util.find_spec("pyarrow") is None:
        raise WeatherProviderError("pyarrow is required to parse GHCNh Parquet files.")
    pq = importlib.import_module("pyarrow.parquet")
    try:
        table = pq.read_table(io.BytesIO(parquet_bytes))
    except Exception as exc:
        raise WeatherProviderError(f"Failed to read NOAA GHCNh Parquet payload: {exc}") from exc
    return _ingest_ghcnh_rows(table.to_pylist())


def _parse_noaa_daily_csv_ghcnh(
    csv_text: str,
) -> dict[str, tuple[CandidateStation, dict[date, float | None]]]:
    stripped = csv_text.strip()
    if not stripped:
        return {}
    reader = csv.DictReader(io.StringIO(stripped))
    if reader.fieldnames is None:
        raise WeatherProviderError("NOAA NCEI daily CSV response is missing header row.")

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
                provider="noaa_ghcnh",
                station_id=station_id,
                name=name_raw or None,
                latitude=lat,
                longitude=lon,
                elevation_m=_scrub_elevation(row.get("ELEVATION")),
            )
            daily_by_station[station_id] = {}

        tavg = scrub_temperature(_parse_optional_float(row.get("TAVG")))
        if tavg is None:
            tmax = scrub_temperature(_parse_optional_float(row.get("TMAX")))
            tmin = scrub_temperature(_parse_optional_float(row.get("TMIN")))
            if tmax is not None and tmin is not None:
                tavg = round((tmax + tmin) / 2.0, 4)
        daily_by_station[station_id][obs_date] = tavg

    return {sid: (stations[sid], daily_by_station[sid]) for sid in stations}


class NoaaGhcnhClient:
    """Zero-dep HTTP client for NOAA NCEI GHCNh hourly (and GHCN-Daily) with SQLite cache."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        sqlite_cache: NoaaGhcnhSqliteCache | None = None,
        cache: WeatherFileCache | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        prefer_eeweather: bool = False,
    ) -> None:
        self._client = client
        if sqlite_cache is not None:
            self._sqlite_cache: NoaaGhcnhSqliteCache | None = sqlite_cache
        elif cache is not None:
            self._sqlite_cache = NoaaGhcnhSqliteCache(cache_dir=cache.cache_dir)
        else:
            self._sqlite_cache = None
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep_fn = sleep_fn
        self._eeweather_cache_db: Path | None = None
        if prefer_eeweather and is_eeweather_available():
            cache_dir = cache.cache_dir if cache is not None else None
            self._eeweather_cache_db = configure_eeweather_cache(cache_dir)

    @property
    def sqlite_cache(self) -> NoaaGhcnhSqliteCache | None:
        """Configured local SQLite cache, if enabled."""
        return self._sqlite_cache

    @property
    def using_eeweather(self) -> bool:
        """True only when optional ``eeweather`` was detected and cache-redirected."""
        return self._eeweather_cache_db is not None

    def _fetch_text(self, params: dict[str, str]) -> str:
        cache_key: str | None = None
        if self._sqlite_cache is not None:
            cache_key = self._sqlite_cache.make_key(NOAA_GHCNH_DATA_URL, params)
            cached = self._sqlite_cache.get(cache_key)
            if cached is not None:
                return cached

        response = get_with_retries(
            self._client,
            NOAA_GHCNH_DATA_URL,
            params=params,
            provider_label="NOAA GHCNh",
            max_retries=self._max_retries,
            backoff_base_seconds=self._backoff_base_seconds,
            sleep_fn=self._sleep_fn,
        )
        text = response.text
        if self._sqlite_cache is not None and cache_key is not None:
            self._sqlite_cache.set(cache_key, text)
        return text

    def discover_hourly_stations_and_data(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        *,
        timezone: str = "UTC",
        match_config: StationMatchConfig | None = None,
    ) -> tuple[tuple[RankedStation, ...], dict[str, dict[datetime, float | None]]]:
        """Query NOAA NCEI GHCNh within radius and rank matching stations."""
        cfg = match_config if match_config is not None else StationMatchConfig()
        hourly_grid = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
        query_start = min(start_date, hourly_grid[0].date())
        query_end = max(end_date, hourly_grid[-1].date())
        min_lat, min_lon, max_lat, max_lon = bounding_box_for_radius(
            location.latitude,
            location.longitude,
            cfg.max_radius_km,
        )
        params = {
            "dataset": NOAA_GHCNH_DATASET,
            "dataTypes": "temperature,temperature_Quality_Code",
            "format": "csv",
            "includeStationName": "true",
            "includeStationLocation": "true",
            "boundingBox": f"{max_lat:.4f},{min_lon:.4f},{min_lat:.4f},{max_lon:.4f}",
            "startDate": query_start.isoformat(),
            "endDate": query_end.isoformat(),
        }
        csv_text = self._fetch_text(params)
        parsed = parse_noaa_ghcnh_csv(csv_text)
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

    def discover_daily_stations_and_data(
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
            "dataset": NOAA_GHCNH_DAILY_DATASET,
            "dataTypes": "TAVG,TMAX,TMIN",
            "units": "metric",
            "format": "csv",
            "includeStationName": "true",
            "includeStationLocation": "true",
            "boundingBox": f"{max_lat:.4f},{min_lon:.4f},{min_lat:.4f},{max_lon:.4f}",
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }
        csv_text = self._fetch_text(params)
        parsed = _parse_noaa_daily_csv_ghcnh(csv_text)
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
        """Fetch an hourly WeatherSeries from NOAA NCEI GHCNh for one station."""
        effective_station = station
        if prefetched_hourly is not None:
            hourly_temps = prefetched_hourly
        else:
            hourly_grid = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
            query_start = min(start_date, hourly_grid[0].date())
            query_end = max(end_date, hourly_grid[-1].date())
            params = {
                "dataset": NOAA_GHCNH_DATASET,
                "dataTypes": "temperature,temperature_Quality_Code",
                "format": "csv",
                "includeStationName": "true",
                "includeStationLocation": "true",
                "stations": station.station_id,
                "startDate": query_start.isoformat(),
                "endDate": query_end.isoformat(),
            }
            csv_text = self._fetch_text(params)
            parsed = parse_noaa_ghcnh_csv(csv_text)
            if station.station_id in parsed:
                effective_station, hourly_temps = parsed[station.station_id]
            elif len(parsed) == 1:
                effective_station, hourly_temps = next(iter(parsed.values()))
            else:
                hourly_temps = {}

        if effective_station.provider != "noaa_ghcnh":
            effective_station = CandidateStation(
                provider="noaa_ghcnh",
                station_id=effective_station.station_id,
                latitude=effective_station.latitude,
                longitude=effective_station.longitude,
                name=effective_station.name,
                elevation_m=effective_station.elevation_m,
                active_start=effective_station.active_start,
                active_end=effective_station.active_end,
            )

        return build_weather_series_from_hourly(
            station=effective_station,
            hourly_temps_c=hourly_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            attribution=NOAA_GHCNH_ATTRIBUTION,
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
        prefetched_daily: dict[date, float | None] | None = None,
        prefetched_hourly: dict[datetime, float | None] | None = None,
    ) -> WeatherSeries:
        """Fetch hourly, daily, or monthly WeatherSeries for one NOAA GHCNh station."""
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

        effective_station = station
        if prefetched_daily is not None:
            daily_temps = prefetched_daily
        else:
            params = {
                "dataset": NOAA_GHCNH_DAILY_DATASET,
                "dataTypes": "TAVG,TMAX,TMIN",
                "units": "metric",
                "format": "csv",
                "includeStationName": "true",
                "includeStationLocation": "true",
                "stations": station.station_id,
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            }
            csv_text = self._fetch_text(params)
            parsed = _parse_noaa_daily_csv_ghcnh(csv_text)
            if station.station_id in parsed:
                effective_station, daily_temps = parsed[station.station_id]
            elif len(parsed) == 1:
                effective_station, daily_temps = next(iter(parsed.values()))
            else:
                daily_temps = {}

        if effective_station.provider != "noaa_ghcnh":
            effective_station = CandidateStation(
                provider="noaa_ghcnh",
                station_id=effective_station.station_id,
                latitude=effective_station.latitude,
                longitude=effective_station.longitude,
                name=effective_station.name,
                elevation_m=effective_station.elevation_m,
                active_start=effective_station.active_start,
                active_end=effective_station.active_end,
            )

        return build_weather_series_from_daily(
            station=effective_station,
            daily_temps_c=daily_temps,
            target_latitude=location.latitude,
            target_longitude=location.longitude,
            start_date=start_date,
            end_date=end_date,
            granularity=granularity,
            attribution=NOAA_GHCNH_DAILY_ATTRIBUTION,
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
        """Fetch top-k ranked NOAA GHCNh stations with 1st/2nd/3rd nearest gap filling."""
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
                reasons.append(f"noaa_ghcnh hourly discovery failed: {exc}")
                return None, reasons
        else:
            try:
                ranked, prefetched_daily = self.discover_daily_stations_and_data(
                    location,
                    start_date,
                    end_date,
                    match_config=cfg,
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ghcnh discovery failed: {exc}")
                return None, reasons

        if not ranked:
            reasons.append(
                f"noaa_ghcnh found no stations within {cfg.max_radius_km:.0f} km "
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
                    prefetched_hourly=prefetched_hourly.get(station.station_id),
                )
            except WeatherProviderError as exc:
                reasons.append(f"noaa_ghcnh station {station.station_id} failed: {exc}")
                continue
            fetched_series.append(series)

        if not fetched_series:
            return None, reasons

        # Prefer the highest-ranked station that has at least one valid observation,
        # falling back to whole-series comparison if a closer station is completely empty.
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
                    f"noaa_ghcnh station {skipped.station.station_id} had 100.00% missing"
                )
        backups = fetched_series[primary_idx + 1 :]
        merged, _, fill_notes = merge_station_series_gap_fill(primary, backups)
        reasons.extend(fill_notes)

        if merged.missing_temperature_pct > cfg.max_missing_pct:
            reasons.append(
                f"noaa_ghcnh station {merged.station.station_id} had "
                f"{merged.missing_temperature_pct:.2f}% missing (> {cfg.max_missing_pct:.2f}%)"
            )
            # Check if a single backup station alone is cleaner than merged primary.
            best_single = min(fetched_series, key=lambda s: s.missing_temperature_pct)
            if best_single.missing_temperature_pct < merged.missing_temperature_pct:
                return best_single, reasons

        return merged, reasons
