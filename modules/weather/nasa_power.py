"""NASA POWER API v2 client for historical hourly, daily, and monthly T2M temperatures."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from contracts import (
    Granularity,
    ProgramProfileId,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import LocationResolutionError, WeatherProviderError
from modules.weather.geocoding import ResolvedLocation

NASA_POWER_HOURLY_URL = "https://power.larc.nasa.gov/api/temporal/hourly/point"
NASA_POWER_DAILY_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
NASA_POWER_MONTHLY_URL = "https://power.larc.nasa.gov/api/temporal/monthly/point"
NASA_POWER_STATION_NAME = "NASA POWER MERRA-2/GEOS-5 Grid"
NASA_POWER_ATTRIBUTION = (
    "NASA Langley Research Center (LaRC) POWER Project "
    "(Sustainable Buildings Community, MERRA-2/GEOS-5)"
)
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_FILL_VALUE = -999.0
MIN_VALID_TEMP_C = -90.0
MAX_VALID_TEMP_C = 70.0
_SENTINEL_TOLERANCE = 1e-6
_EARTH_RADIUS_KM = 6371.0


def validate_timezone(timezone: str) -> ZoneInfo:
    """Validate an IANA timezone name and return its ZoneInfo instance."""
    tz_name = timezone.strip()
    if not tz_name:
        raise LocationResolutionError("Timezone must not be empty.")
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise LocationResolutionError(
            f"Invalid IANA timezone '{timezone}'. Examples: 'UTC', 'America/New_York', "
            "'America/Toronto'."
        ) from exc


def expected_hourly_timestamps(
    start_date: date,
    end_date: date,
    *,
    timezone: str = "UTC",
) -> tuple[datetime, ...]:
    """Return strictly increasing UTC-aware hourly instants covering [start_date, end_date].

    Date bounds are interpreted in ``timezone`` and converted to UTC instants so DST transitions
    produce exact physical interval counts (23 h spring-forward, 25 h fall-back) with no PEP 495
    ambiguous local-time ordering collisions.
    """
    if end_date <= start_date:
        raise ValueError("end_date must be strictly greater than start_date.")
    tz = validate_timezone(timezone)
    local_start = datetime(start_date.year, start_date.month, start_date.day, 0, 0, tzinfo=tz)
    end_exclusive_date = end_date + timedelta(days=1)
    local_end_exclusive = datetime(
        end_exclusive_date.year,
        end_exclusive_date.month,
        end_exclusive_date.day,
        0,
        0,
        tzinfo=tz,
    )
    start_utc = local_start.astimezone(UTC)
    end_exclusive_utc = local_end_exclusive.astimezone(UTC)

    hours: list[datetime] = []
    cursor = start_utc
    while cursor < end_exclusive_utc:
        hours.append(cursor)
        cursor += timedelta(hours=1)
    return tuple(hours)


def expected_daily_dates(start_date: date, end_date: date) -> tuple[date, ...]:
    """Return inclusive calendar dates from start_date through end_date."""
    if end_date <= start_date:
        raise ValueError("end_date must be strictly greater than start_date.")
    day_count = (end_date - start_date).days + 1
    return tuple(start_date + timedelta(days=offset) for offset in range(day_count))


def _next_month_start(month_start: date) -> date:
    if month_start.month == 12:
        return date(month_start.year + 1, 1, 1)
    return date(month_start.year, month_start.month + 1, 1)


def expected_month_starts(start_date: date, end_date: date) -> tuple[date, ...]:
    """Return 1st-of-month dates for every month overlapping [start_date, end_date)."""
    if end_date <= start_date:
        raise ValueError("end_date must be strictly greater than start_date.")
    months: list[date] = []
    current = date(start_date.year, start_date.month, 1)
    while current < end_date:
        nxt = _next_month_start(current)
        if nxt > start_date:
            months.append(current)
        current = nxt
    return tuple(months)


def scrub_temperature(raw_value: object, fill_value: float = DEFAULT_FILL_VALUE) -> float | None:
    """Convert raw provider temperature into a valid °C float or None.

    Rejects booleans, non-numeric values, non-finite values, NASA POWER fill sentinels
    (``fill_value`` / ``-999.0``), and readings outside ``[-90.0, 70.0]`` °C.
    """
    if raw_value is None or isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return None
    value = float(raw_value)
    if not math.isfinite(value):
        return None
    if math.isclose(value, fill_value, abs_tol=_SENTINEL_TOLERANCE):
        return None
    if math.isclose(value, DEFAULT_FILL_VALUE, abs_tol=_SENTINEL_TOLERANCE):
        return None
    if value < MIN_VALID_TEMP_C or value > MAX_VALID_TEMP_C:
        return None
    return value


def _scrub_elevation(raw_value: object, fill_value: float) -> float | None:
    if raw_value is None or isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return None
    value = float(raw_value)
    if not math.isfinite(value):
        return None
    if math.isclose(value, fill_value, abs_tol=_SENTINEL_TOLERANCE):
        return None
    if math.isclose(value, DEFAULT_FILL_VALUE, abs_tol=_SENTINEL_TOLERANCE):
        return None
    return value


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return _EARTH_RADIUS_KM * c


def _parse_retry_after(header_value: str | None) -> float | None:
    if header_value is None:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    if not math.isfinite(delay) or delay < 0.0:
        return None
    return delay


def _extract_fill_value(payload: dict[str, Any]) -> float:
    header = payload.get("header")
    if isinstance(header, dict):
        raw_fill = header.get("fill_value")
        if (
            not isinstance(raw_fill, bool)
            and isinstance(raw_fill, (int, float))
            and math.isfinite(float(raw_fill))
        ):
            return float(raw_fill)
    return DEFAULT_FILL_VALUE


def _extract_station_geometry(
    payload: dict[str, Any],
    fallback_lat: float,
    fallback_lon: float,
    fill_value: float,
) -> tuple[float, float, float | None]:
    geometry = payload.get("geometry")
    if isinstance(geometry, dict):
        coords = geometry.get("coordinates")
        if isinstance(coords, list) and len(coords) >= 2:
            raw_lon, raw_lat = coords[0], coords[1]
            if (
                not isinstance(raw_lon, bool)
                and isinstance(raw_lon, (int, float))
                and not isinstance(raw_lat, bool)
                and isinstance(raw_lat, (int, float))
                and math.isfinite(float(raw_lon))
                and math.isfinite(float(raw_lat))
                and -180.0 <= float(raw_lon) <= 180.0
                and -90.0 <= float(raw_lat) <= 90.0
            ):
                elev = _scrub_elevation(coords[2], fill_value) if len(coords) >= 3 else None
                return float(raw_lat), float(raw_lon), elev
    return fallback_lat, fallback_lon, None


class NasaPowerClient:
    """HTTP client wrapping NASA POWER temporal daily/monthly point APIs."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        cache: WeatherFileCache | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative.")
        if backoff_base_seconds < 0:
            raise ValueError("backoff_base_seconds must be non-negative.")
        self._client = client
        self._cache = cache
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep_fn = sleep_fn

    def _get_json_with_retries(self, url: str, params: dict[str, str]) -> dict[str, Any]:
        last_error: str | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:
                last_error = f"NASA POWER transport error: {exc}"
                if attempt < self._max_retries:
                    delay = self._backoff_base_seconds * (2**attempt)
                    self._sleep_fn(delay)
                    continue
                raise WeatherProviderError(last_error) from exc

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise WeatherProviderError(f"NASA POWER returned invalid JSON: {exc}") from exc
                if not isinstance(payload, dict):
                    raise WeatherProviderError("NASA POWER response root must be a JSON object.")
                return payload

            if response.status_code in RETRYABLE_STATUS_CODES:
                last_error = f"NASA POWER returned HTTP {response.status_code}."
                if attempt < self._max_retries:
                    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                    delay = (
                        retry_after
                        if retry_after is not None
                        else self._backoff_base_seconds * (2**attempt)
                    )
                    self._sleep_fn(delay)
                    continue
                raise WeatherProviderError(last_error)

            raise WeatherProviderError(
                f"NASA POWER request failed with HTTP {response.status_code}."
            )

        raise WeatherProviderError(last_error or "NASA POWER request failed after retries.")

    def _build_request(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        *,
        timezone: str = "UTC",
    ) -> tuple[str, dict[str, str], tuple[datetime, ...]]:
        lat_str = f"{location.latitude:.4f}"
        lon_str = f"{location.longitude:.4f}"
        if granularity == Granularity.HOURLY:
            hourly_ts = expected_hourly_timestamps(start_date, end_date, timezone=timezone)
            query_start = min(start_date, hourly_ts[0].date())
            query_end = max(end_date, hourly_ts[-1].date())
            params = {
                "latitude": lat_str,
                "longitude": lon_str,
                "start": query_start.strftime("%Y%m%d"),
                "end": query_end.strftime("%Y%m%d"),
                "parameters": "T2M",
                "community": "SB",
                "time-standard": "UTC",
                "format": "JSON",
            }
            return NASA_POWER_HOURLY_URL, params, hourly_ts

        if granularity == Granularity.DAILY:
            tz = validate_timezone(timezone)
            dates = expected_daily_dates(start_date, end_date)
            params = {
                "latitude": lat_str,
                "longitude": lon_str,
                "start": start_date.strftime("%Y%m%d"),
                "end": end_date.strftime("%Y%m%d"),
                "parameters": "T2M",
                "community": "SB",
                "time-standard": "UTC",
                "format": "JSON",
            }
            return (
                NASA_POWER_DAILY_URL,
                params,
                tuple(
                    datetime(dt.year, dt.month, dt.day, 0, 0, tzinfo=tz).astimezone(UTC)
                    for dt in dates
                ),
            )

        months = expected_month_starts(start_date, end_date)
        params = {
            "latitude": lat_str,
            "longitude": lon_str,
            "start": str(months[0].year),
            "end": str(months[-1].year),
            "parameters": "T2M",
            "community": "SB",
            "format": "JSON",
        }
        return (
            NASA_POWER_MONTHLY_URL,
            params,
            tuple(datetime(dt.year, dt.month, dt.day, tzinfo=UTC) for dt in months),
        )

    def fetch_series(
        self,
        location: ResolvedLocation,
        start_date: date,
        end_date: date,
        granularity: Granularity,
        *,
        timezone: str = "UTC",
        program_profile: ProgramProfileId | None = None,
    ) -> WeatherSeries:
        """Fetch and validate a WeatherSeries from NASA POWER (or local disk cache)."""
        tz_name = timezone.strip()
        tz = validate_timezone(tz_name)
        url, params, expected_timestamps = self._build_request(
            location, start_date, end_date, granularity, timezone=tz_name
        )
        cache_key: str | None = None
        payload: dict[str, Any] | None = None

        if self._cache is not None:
            cache_key = self._cache.make_key("nasa_power", {"url": url, "params": params})
            payload = self._cache.get("nasa_power", cache_key)

        if payload is None:
            payload = self._get_json_with_retries(url, params)
            if self._cache is not None and cache_key is not None:
                self._cache.set("nasa_power", cache_key, payload)

        properties = payload.get("properties")
        parameter = properties.get("parameter") if isinstance(properties, dict) else None
        t2m_values = parameter.get("T2M") if isinstance(parameter, dict) else None
        if not isinstance(t2m_values, dict):
            raise WeatherProviderError(
                "NASA POWER response is missing 'properties.parameter.T2M' mapping."
            )

        fill_value = _extract_fill_value(payload)
        station_lat, station_lon, elevation_m = _extract_station_geometry(
            payload,
            fallback_lat=location.latitude,
            fallback_lon=location.longitude,
            fill_value=fill_value,
        )

        if granularity == Granularity.HOURLY:
            key_format = "%Y%m%d%H"
        elif granularity == Granularity.DAILY:
            key_format = "%Y%m%d"
        else:
            key_format = "%Y%m"

        points: list[WeatherPoint] = []
        missing_count = 0
        for timestamp in expected_timestamps:
            # Monthly lookup uses strictly YYYYMM (01..12), ignoring YYYY13 annual avg keys.
            # Daily lookup uses local calendar date (timestamp converted to site timezone).
            lookup_ts = timestamp.astimezone(tz) if granularity == Granularity.DAILY else timestamp
            raw_temp = t2m_values.get(lookup_ts.strftime(key_format))
            temp_c = scrub_temperature(raw_temp, fill_value=fill_value)
            if temp_c is None:
                missing_count += 1
            points.append(WeatherPoint(timestamp=timestamp, temperature_c=temp_c))

        missing_pct = round((missing_count / len(points)) * 100.0, 4)
        coverage_pct = max(0.0, min(100.0, round(100.0 - missing_pct, 4)))
        warnings: list[str] = []
        if program_profile in {
            "ieso_epp_v1_2_2",
            "ieso_xlerate_v3_2",
            "cpuc_nmec_v2_1",
            "hq_sge_sem",
            "ens_p4p",
        }:
            warnings.append(
                "NASA POWER satellite reanalysis fallback used instead of an official "
                f"ground/airport station; program profile '{program_profile}' mandates "
                "ground/airport weather station data."
            )
        if coverage_pct + 1e-6 < 90.0:
            warnings.append(
                f"Weather coverage {coverage_pct:.2f}% is below the 90.00% minimum threshold."
            )
        compliance_warning = "; ".join(warnings) if warnings else None

        distance_km = round(
            haversine_km(location.latitude, location.longitude, station_lat, station_lon),
            3,
        )
        station_id = f"NASA-POWER-{station_lat:.2f}_{station_lon:.2f}"
        series_id = (
            f"weather-nasa_power-{granularity.value}-"
            f"{station_lat:.4f}_{station_lon:.4f}-"
            f"{start_date.isoformat()}_{end_date.isoformat()}"
        )
        station_meta = WeatherStationMetadata(
            provider="nasa_power",
            station_id=station_id,
            station_name=NASA_POWER_STATION_NAME,
            latitude=station_lat,
            longitude=station_lon,
            elevation_m=elevation_m,
            distance_km=distance_km,
            source_tier="satellite_fallback",
            backup_station_ids=(),
            compliance_warning=compliance_warning,
            attribution=NASA_POWER_ATTRIBUTION,
        )

        return WeatherSeries(
            weather_series_id=series_id,
            granularity=granularity,
            unit="degC",
            station=station_meta,
            start_date=start_date,
            end_date=end_date,
            timezone=tz_name,
            expected_interval_count=len(points),
            points=tuple(points),
            missing_temperature_count=missing_count,
            missing_temperature_pct=missing_pct,
            station_id=station_meta.station_id,
            station_name=station_meta.station_name,
            latitude=station_meta.latitude,
            longitude=station_meta.longitude,
            distance_km=station_meta.distance_km,
            coverage_pct=coverage_pct,
            source_tier="satellite_fallback",
            backup_station_ids=(),
            compliance_warning=compliance_warning,
        )
