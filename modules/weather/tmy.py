"""TMY (Typical Meteorological Year) loaders: PVGIS v5.2 API, NREL TMY3 CSV, and EPW."""

from __future__ import annotations

import calendar
import csv
import math
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from contracts import (
    Granularity,
    WeatherPoint,
    WeatherSeries,
    WeatherSourceTier,
    WeatherStationMetadata,
)
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import WeatherProviderError
from modules.weather.geocoding import ResolvedLocation
from modules.weather.http_utils import get_json_with_retries
from modules.weather.nasa_power import expected_daily_dates, scrub_temperature

PVGIS_TMY_URL = "https://re.jrc.ec.europa.eu/api/v5_2/tmy"
PVGIS_ATTRIBUTION = (
    "European Commission Joint Research Centre (JRC) PVGIS v5.2 Typical Meteorological Year"
)
TMY3_ATTRIBUTION = "Local NREL TMY3 / EnergyPlus EPW Typical Meteorological Year file"
DEFAULT_TMY_REFERENCE_YEAR = 2023

_TMY_MISSING_SENTINELS = (99.9, 99.0, 999.0, -999.0)


@dataclass(frozen=True, slots=True)
class TmyHourlyPoint:
    """Single typical-year hourly dry-bulb temperature observation."""

    month: int
    day: int
    hour: int
    temperature_c: float | None


def scrub_tmy_temperature(raw_value: object) -> float | None:
    """Scrub TMY3/EPW/PVGIS dry-bulb temperature (°C), rejecting sentinels like 99.9."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
    elif isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return None
        try:
            val = float(stripped)
        except ValueError:
            return None
    else:
        return None

    if not math.isfinite(val):
        return None
    if any(math.isclose(val, sentinel, abs_tol=1e-6) for sentinel in _TMY_MISSING_SENTINELS):
        return None
    return scrub_temperature(val)


def _parse_float(raw: object) -> float | None:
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


def aggregate_tmy_hourly_to_series(
    hourly_points: Sequence[TmyHourlyPoint],
    *,
    provider: Literal["pvgis_tmy", "tmy3_local"],
    station_id: str,
    latitude: float,
    longitude: float,
    elevation_m: float | None,
    attribution: str,
    granularity: Granularity = Granularity.DAILY,
    reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
) -> WeatherSeries:
    """Aggregate typical-year hourly dry-bulb temps (°C) into a WeatherSeries with is_tmy=True."""
    if not hourly_points:
        raise WeatherProviderError(f"{provider} produced no hourly TMY observations.")

    start_date = date(reference_year, 1, 1)
    end_date = date(reference_year, 12, 31)
    is_leap = calendar.isleap(reference_year)

    points: list[WeatherPoint] = []
    missing_count = 0

    if granularity == Granularity.DAILY:
        by_md: dict[tuple[int, int], list[float]] = defaultdict(list)
        for pt in hourly_points:
            if pt.temperature_c is None:
                continue
            if pt.month == 2 and pt.day == 29 and not is_leap:
                continue
            by_md[(pt.month, pt.day)].append(pt.temperature_c)

        for dt in expected_daily_dates(start_date, end_date):
            vals = by_md.get((dt.month, dt.day), [])
            if vals:
                temp_c: float | None = round(sum(vals) / len(vals), 4)
            else:
                temp_c = None
                missing_count += 1
            points.append(
                WeatherPoint(
                    timestamp=datetime(dt.year, dt.month, dt.day, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )
    else:
        by_month: dict[int, list[float]] = defaultdict(list)
        for pt in hourly_points:
            if pt.temperature_c is not None and 1 <= pt.month <= 12:
                by_month[pt.month].append(pt.temperature_c)

        for month in range(1, 13):
            vals = by_month.get(month, [])
            if vals:
                temp_c = round(sum(vals) / len(vals), 4)
            else:
                temp_c = None
                missing_count += 1
            points.append(
                WeatherPoint(
                    timestamp=datetime(reference_year, month, 1, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )

    missing_pct = round((missing_count / len(points)) * 100.0, 4)
    coverage_pct = max(0.0, min(100.0, round(100.0 - missing_pct, 4)))
    source_tier: WeatherSourceTier = (
        "tmy_local" if provider == "tmy3_local" else "tmy_satellite"
    )
    series_id = (
        f"weather-{provider}-tmy-{granularity.value}-"
        f"{station_id}-{reference_year}"
    )
    station_meta = WeatherStationMetadata(
        provider=provider,
        station_id=station_id,
        station_name=station_id,
        latitude=latitude,
        longitude=longitude,
        elevation_m=elevation_m,
        distance_km=0.0,
        source_tier=source_tier,
        backup_station_ids=(),
        attribution=attribution,
    )
    return WeatherSeries(
        weather_series_id=series_id,
        granularity=granularity,
        unit="degC",
        station=station_meta,
        start_date=start_date,
        end_date=end_date,
        points=tuple(points),
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
        is_tmy=True,
        station_id=station_meta.station_id,
        station_name=station_meta.station_name,
        latitude=station_meta.latitude,
        longitude=station_meta.longitude,
        distance_km=0.0,
        coverage_pct=coverage_pct,
        source_tier=source_tier,
        backup_station_ids=(),
    )


def parse_pvgis_tmy_json(
    payload: dict[str, Any],
    *,
    fallback_latitude: float,
    fallback_longitude: float,
) -> tuple[list[TmyHourlyPoint], float, float, float | None]:
    """Parse PVGIS v5.2 TMY JSON into hourly points and location metadata."""
    outputs = payload.get("outputs")
    hourly = outputs.get("tmy_hourly") if isinstance(outputs, dict) else None
    if not isinstance(hourly, list) or not hourly:
        raise WeatherProviderError("PVGIS TMY response is missing 'outputs.tmy_hourly' rows.")

    lat = fallback_latitude
    lon = fallback_longitude
    elevation_m: float | None = None
    inputs = payload.get("inputs")
    loc = inputs.get("location") if isinstance(inputs, dict) else None
    if isinstance(loc, dict):
        parsed_lat = _parse_float(loc.get("latitude"))
        parsed_lon = _parse_float(loc.get("longitude"))
        if parsed_lat is not None and -90.0 <= parsed_lat <= 90.0:
            lat = parsed_lat
        if parsed_lon is not None and -180.0 <= parsed_lon <= 180.0:
            lon = parsed_lon
        elevation_m = _parse_float(loc.get("elevation"))

    points: list[TmyHourlyPoint] = []
    for row in hourly:
        if not isinstance(row, dict):
            continue
        time_raw = row.get("time(UTC)")
        if not isinstance(time_raw, str):
            continue
        stamp = time_raw.strip()
        # PVGIS format: YYYYMMDD:HHMM (e.g. 20050101:0010)
        if len(stamp) < 13 or stamp[8] != ":":
            continue
        try:
            month = int(stamp[4:6])
            day = int(stamp[6:8])
            hour = int(stamp[9:11])
        except ValueError:
            continue
        if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 24):
            continue
        temp_c = scrub_tmy_temperature(row.get("T2m"))
        points.append(TmyHourlyPoint(month=month, day=day, hour=hour, temperature_c=temp_c))

    if not points:
        raise WeatherProviderError("PVGIS TMY response contained no parseable hourly timestamps.")
    return points, lat, lon, elevation_m


class PvgisTmyClient:
    """HTTP client wrapping the keyless PVGIS v5.2 TMY JSON endpoint."""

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

    def fetch_tmy_series(
        self,
        location: ResolvedLocation,
        *,
        granularity: Granularity = Granularity.DAILY,
        reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
        raddatabase: str | None = None,
    ) -> WeatherSeries:
        """Fetch a PVGIS TMY projection aggregated to daily or monthly WeatherSeries."""
        params: dict[str, str] = {
            "lat": f"{location.latitude:.4f}",
            "lon": f"{location.longitude:.4f}",
            "outputformat": "json",
        }
        if raddatabase:
            params["raddatabase"] = raddatabase

        cache_key: str | None = None
        payload: dict[str, Any] | None = None
        if self._cache is not None:
            cache_key = self._cache.make_key("pvgis_tmy", {"url": PVGIS_TMY_URL, "params": params})
            payload = self._cache.get("pvgis_tmy", cache_key)

        if payload is None:
            payload = get_json_with_retries(
                self._client,
                PVGIS_TMY_URL,
                params=params,
                provider_label="PVGIS TMY",
                max_retries=self._max_retries,
                backoff_base_seconds=self._backoff_base_seconds,
                sleep_fn=self._sleep_fn,
            )
            if self._cache is not None and cache_key is not None:
                self._cache.set("pvgis_tmy", cache_key, payload)

        hourly, lat, lon, elev = parse_pvgis_tmy_json(
            payload,
            fallback_latitude=location.latitude,
            fallback_longitude=location.longitude,
        )
        station_id = f"PVGIS-TMY-{lat:.2f}_{lon:.2f}"
        return aggregate_tmy_hourly_to_series(
            hourly,
            provider="pvgis_tmy",
            station_id=station_id,
            latitude=lat,
            longitude=lon,
            elevation_m=elev,
            attribution=PVGIS_ATTRIBUTION,
            granularity=granularity,
            reference_year=reference_year,
        )


def load_tmy3_file(
    file_path: Path | str,
    *,
    granularity: Granularity = Granularity.DAILY,
    reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
) -> WeatherSeries:
    """Parse a local NREL TMY3 CSV file into a WeatherSeries with is_tmy=True."""
    path = Path(file_path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise WeatherProviderError(f"Failed to read TMY3 file '{path}': {exc}") from exc

    rows = list(csv.reader(text.splitlines()))
    if len(rows) < 3:
        raise WeatherProviderError(
            f"TMY3 file '{path}' must contain metadata line, header line, and data rows."
        )

    meta = rows[0]
    if len(meta) < 7:
        raise WeatherProviderError(f"TMY3 metadata header in '{path}' has fewer than 7 fields.")

    station_id = meta[0].strip() or path.stem
    lat = _parse_float(meta[4])
    lon = _parse_float(meta[5])
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise WeatherProviderError(f"Invalid coordinates in TMY3 header of '{path}'.")
    elevation_m = _parse_float(meta[6])

    headers = [h.strip() for h in rows[1]]
    date_idx = next((i for i, h in enumerate(headers) if "date" in h.lower()), 0)
    time_idx = next((i for i, h in enumerate(headers) if "time" in h.lower()), 1)
    dry_bulb_idx = next(
        (
            i
            for i, h in enumerate(headers)
            if "dry-bulb" in h.lower() or "dry bulb" in h.lower() or h.lower() == "temp_air"
        ),
        None,
    )
    if dry_bulb_idx is None:
        raise WeatherProviderError(
            f"TMY3 file '{path}' is missing a dry-bulb temperature column."
        )

    hourly: list[TmyHourlyPoint] = []
    for row in rows[2:]:
        if len(row) <= max(date_idx, time_idx, dry_bulb_idx):
            continue
        date_str = row[date_idx].strip()
        time_str = row[time_idx].strip()
        if not date_str:
            continue
        # NREL TMY3 uses MM/DD/YYYY (also accept YYYY-MM-DD defensively)
        try:
            if "/" in date_str:
                parts = date_str.split("/")
                month, day = int(parts[0]), int(parts[1])
            else:
                parsed_date = date.fromisoformat(date_str[:10])
                month, day = parsed_date.month, parsed_date.day
            hour = int(time_str.split(":")[0]) if ":" in time_str else 1
        except (ValueError, IndexError):
            continue
        temp_c = scrub_tmy_temperature(row[dry_bulb_idx])
        hourly.append(TmyHourlyPoint(month=month, day=day, hour=hour, temperature_c=temp_c))

    return aggregate_tmy_hourly_to_series(
        hourly,
        provider="tmy3_local",
        station_id=f"TMY3-{station_id}",
        latitude=lat,
        longitude=lon,
        elevation_m=elevation_m,
        attribution=TMY3_ATTRIBUTION,
        granularity=granularity,
        reference_year=reference_year,
    )


def load_epw_file(
    file_path: Path | str,
    *,
    granularity: Granularity = Granularity.DAILY,
    reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
) -> WeatherSeries:
    """Parse a local EnergyPlus EPW file into a WeatherSeries with is_tmy=True."""
    path = Path(file_path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise WeatherProviderError(f"Failed to read EPW file '{path}': {exc}") from exc

    rows = list(csv.reader(text.splitlines()))
    if len(rows) < 9:
        raise WeatherProviderError(
            f"EPW file '{path}' must contain 8 header lines followed by hourly data rows."
        )

    loc = rows[0]
    if len(loc) < 10 or loc[0].strip().upper() != "LOCATION":
        raise WeatherProviderError(f"EPW file '{path}' is missing a valid LOCATION header line.")

    station_id = loc[5].strip() or loc[1].strip() or path.stem
    lat = _parse_float(loc[6])
    lon = _parse_float(loc[7])
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise WeatherProviderError(f"Invalid coordinates in EPW LOCATION header of '{path}'.")
    elevation_m = _parse_float(loc[9])

    hourly: list[TmyHourlyPoint] = []
    for row in rows[8:]:
        if len(row) < 7:
            continue
        try:
            month = int(row[1].strip())
            day = int(row[2].strip())
            hour = int(row[3].strip())
        except ValueError:
            continue
        # EPW column 7 (0-indexed 6) is Dry Bulb Temperature [°C].
        temp_c = scrub_tmy_temperature(row[6])
        hourly.append(TmyHourlyPoint(month=month, day=day, hour=hour, temperature_c=temp_c))

    return aggregate_tmy_hourly_to_series(
        hourly,
        provider="tmy3_local",
        station_id=f"EPW-{station_id}",
        latitude=lat,
        longitude=lon,
        elevation_m=elevation_m,
        attribution=TMY3_ATTRIBUTION,
        granularity=granularity,
        reference_year=reference_year,
    )


def load_local_tmy_file(
    file_path: Path | str,
    *,
    granularity: Granularity = Granularity.DAILY,
    reference_year: int = DEFAULT_TMY_REFERENCE_YEAR,
) -> WeatherSeries:
    """Dispatch local TMY3 CSV or EnergyPlus EPW files by extension or header."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    if suffix == ".epw":
        return load_epw_file(path, granularity=granularity, reference_year=reference_year)
    if suffix in {".csv", ".tmy3"}:
        try:
            first_line = path.read_text(encoding="utf-8-sig").splitlines()[0]
        except (OSError, IndexError) as exc:
            raise WeatherProviderError(f"Failed to inspect TMY file '{path}': {exc}") from exc
        if first_line.strip().upper().startswith("LOCATION,"):
            return load_epw_file(path, granularity=granularity, reference_year=reference_year)
        return load_tmy3_file(path, granularity=granularity, reference_year=reference_year)
    raise WeatherProviderError(
        f"Unsupported local TMY file extension '{path.suffix}'. Expected .csv, .tmy3, or .epw."
    )
