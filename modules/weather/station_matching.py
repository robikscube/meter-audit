"""Deterministic airport station ranking and daily/hourly WeatherSeries alignment."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from contracts import Granularity, WeatherPoint, WeatherSeries, WeatherStationMetadata
from modules.weather.nasa_power import (
    expected_daily_dates,
    expected_hourly_timestamps,
    expected_month_starts,
    haversine_km,
    scrub_temperature,
)

StationProvider = Literal["noaa_ncei", "eccc_geomet"]
_KM_PER_DEG_LAT = 111.32


@dataclass(frozen=True, slots=True)
class CandidateStation:
    """Normalized metadata for a candidate surface weather station."""

    provider: StationProvider
    station_id: str
    latitude: float
    longitude: float
    name: str | None = None
    elevation_m: float | None = None
    active_start: date | None = None
    active_end: date | None = None


@dataclass(frozen=True, slots=True)
class RankedStation:
    """Candidate station annotated with deterministic matching diagnostics."""

    station: CandidateStation
    distance_km: float
    overlap_ratio: float
    elevation_delta_m: float | None
    score: float


@dataclass(frozen=True, slots=True)
class StationMatchConfig:
    """Scoring and completeness fallback settings for station matching."""

    max_radius_km: float = 80.0
    top_k: int = 3
    elevation_penalty_per_100m: float = 2.0
    incomplete_overlap_penalty_km: float = 50.0
    max_missing_pct: float = 10.0

    def __post_init__(self) -> None:
        if self.max_radius_km <= 0:
            raise ValueError("max_radius_km must be positive.")
        if self.top_k <= 0:
            raise ValueError("top_k must be positive.")
        if self.elevation_penalty_per_100m < 0:
            raise ValueError("elevation_penalty_per_100m must be non-negative.")
        if self.incomplete_overlap_penalty_km < 0:
            raise ValueError("incomplete_overlap_penalty_km must be non-negative.")
        if not (0.0 <= self.max_missing_pct <= 100.0):
            raise ValueError("max_missing_pct must be between 0.0 and 100.0.")


def bounding_box_for_radius(
    latitude: float,
    longitude: float,
    radius_km: float,
) -> tuple[float, float, float, float]:
    """Compute a conservative WGS84 bounding box (min_lat, min_lon, max_lat, max_lon)."""
    if radius_km <= 0:
        raise ValueError("radius_km must be positive.")
    lat_delta = radius_km / _KM_PER_DEG_LAT
    cos_lat = max(0.01, math.cos(math.radians(latitude)))
    lon_delta = min(180.0, radius_km / (_KM_PER_DEG_LAT * cos_lat))

    min_lat = max(-90.0, latitude - lat_delta)
    max_lat = min(90.0, latitude + lat_delta)
    min_lon = max(-180.0, longitude - lon_delta)
    max_lon = min(180.0, longitude + lon_delta)
    return min_lat, min_lon, max_lat, max_lon


def compute_date_overlap_ratio(
    start_date: date,
    end_date: date,
    active_start: date | None,
    active_end: date | None,
) -> float:
    """Return fraction [0.0, 1.0] of requested inclusive dates covered by station active span."""
    if end_date < start_date:
        raise ValueError("end_date must not precede start_date.")
    if active_start is None and active_end is None:
        return 1.0

    req_days = (end_date - start_date).days + 1
    eff_start = max(start_date, active_start) if active_start is not None else start_date
    eff_end = min(end_date, active_end) if active_end is not None else end_date
    if eff_end < eff_start:
        return 0.0
    overlap_days = (eff_end - eff_start).days + 1
    return overlap_days / req_days


def rank_candidate_stations(
    candidates: Sequence[CandidateStation],
    target_latitude: float,
    target_longitude: float,
    start_date: date,
    end_date: date,
    *,
    target_elevation_m: float | None = None,
    config: StationMatchConfig | None = None,
) -> tuple[RankedStation, ...]:
    """Filter and deterministically rank candidate stations by distance, elevation, and overlap."""
    cfg = config if config is not None else StationMatchConfig()
    ranked: list[RankedStation] = []

    for station in candidates:
        distance_km = haversine_km(
            target_latitude,
            target_longitude,
            station.latitude,
            station.longitude,
        )
        if distance_km > cfg.max_radius_km:
            continue

        overlap = compute_date_overlap_ratio(
            start_date,
            end_date,
            station.active_start,
            station.active_end,
        )
        if overlap <= 0.0:
            continue

        elev_delta: float | None = None
        elev_penalty = 0.0
        if target_elevation_m is not None and station.elevation_m is not None:
            elev_delta = abs(station.elevation_m - target_elevation_m)
            elev_penalty = cfg.elevation_penalty_per_100m * (elev_delta / 100.0)

        overlap_penalty = cfg.incomplete_overlap_penalty_km * (1.0 - overlap)
        score = distance_km + elev_penalty + overlap_penalty

        ranked.append(
            RankedStation(
                station=station,
                distance_km=round(distance_km, 3),
                overlap_ratio=round(overlap, 4),
                elevation_delta_m=round(elev_delta, 2) if elev_delta is not None else None,
                score=round(score, 4),
            )
        )

    ranked.sort(key=lambda item: (item.score, item.distance_km, item.station.station_id))
    return tuple(ranked[: cfg.top_k])


def _next_month_start(month_start: date) -> date:
    if month_start.month == 12:
        return date(month_start.year + 1, 1, 1)
    return date(month_start.year, month_start.month + 1, 1)


def align_observation_to_hour_utc(obs_dt: datetime) -> tuple[datetime, float]:
    """Snap an observation timestamp to its nearest top-of-hour UTC instant.

    Naive datetimes are treated as UTC. Returns ``(nearest_hour_utc, abs_offset_seconds)``
    with ``0.0 <= abs_offset_seconds <= 1800.0``. Never interpolates temperatures.
    """
    dt_utc = obs_dt.replace(tzinfo=UTC) if obs_dt.tzinfo is None else obs_dt.astimezone(UTC)
    hour_floor = dt_utc.replace(minute=0, second=0, microsecond=0)
    offset_seconds = (dt_utc - hour_floor).total_seconds()
    if offset_seconds >= 1800.0:
        return hour_floor + timedelta(hours=1), 3600.0 - offset_seconds
    return hour_floor, offset_seconds


def build_weather_series_from_hourly(
    *,
    station: CandidateStation,
    hourly_temps_c: Mapping[datetime, float | None],
    target_latitude: float,
    target_longitude: float,
    start_date: date,
    end_date: date,
    attribution: str,
    timezone: str = "UTC",
    fallback_reason: str | None = None,
) -> WeatherSeries:
    """Align scrubbed hourly temperatures (°C) to a DST-safe hourly WeatherSeries."""
    tz_name = timezone.strip()
    expected_hours = expected_hourly_timestamps(start_date, end_date, timezone=tz_name)

    normalized: dict[datetime, float | None] = {}
    for ts, temp in hourly_temps_c.items():
        ts_utc = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
        normalized[ts_utc] = scrub_temperature(temp)

    points: list[WeatherPoint] = []
    missing_count = 0
    for hour_utc in expected_hours:
        temp_c = normalized.get(hour_utc)
        if temp_c is None:
            missing_count += 1
        points.append(WeatherPoint(timestamp=hour_utc, temperature_c=temp_c))

    missing_pct = round((missing_count / len(points)) * 100.0, 4)
    distance_km = round(
        haversine_km(target_latitude, target_longitude, station.latitude, station.longitude),
        3,
    )
    series_id = (
        f"weather-{station.provider}-hourly-"
        f"{station.station_id}-{start_date.isoformat()}_{end_date.isoformat()}"
    )

    return WeatherSeries(
        weather_series_id=series_id,
        granularity=Granularity.HOURLY,
        unit="degC",
        station=WeatherStationMetadata(
            provider=station.provider,
            station_id=station.station_id,
            latitude=station.latitude,
            longitude=station.longitude,
            elevation_m=station.elevation_m,
            distance_km=distance_km,
            attribution=attribution,
            fallback_reason=fallback_reason,
        ),
        start_date=start_date,
        end_date=end_date,
        timezone=tz_name,
        expected_interval_count=len(points),
        points=tuple(points),
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
        is_tmy=False,
    )


def build_weather_series_from_daily(
    *,
    station: CandidateStation,
    daily_temps_c: Mapping[date, float | None],
    target_latitude: float,
    target_longitude: float,
    start_date: date,
    end_date: date,
    granularity: Granularity,
    attribution: str,
    timezone: str = "UTC",
    fallback_reason: str | None = None,
) -> WeatherSeries:
    """Align scrubbed daily temperatures (°C) to a daily or monthly WeatherSeries."""
    points: list[WeatherPoint] = []
    missing_count = 0

    if granularity == Granularity.DAILY:
        for dt in expected_daily_dates(start_date, end_date):
            temp_c = daily_temps_c.get(dt)
            if temp_c is None:
                missing_count += 1
            points.append(
                WeatherPoint(
                    timestamp=datetime(dt.year, dt.month, dt.day, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )
    else:
        for month_start in expected_month_starts(start_date, end_date):
            month_end_exclusive = min(_next_month_start(month_start), end_date + timedelta(days=1))
            day_cursor = max(month_start, start_date)
            valid_vals: list[float] = []
            while day_cursor < month_end_exclusive:
                temp_c = daily_temps_c.get(day_cursor)
                if temp_c is not None:
                    valid_vals.append(temp_c)
                day_cursor += timedelta(days=1)

            if valid_vals:
                monthly_temp: float | None = round(sum(valid_vals) / len(valid_vals), 4)
            else:
                monthly_temp = None
                missing_count += 1

            points.append(
                WeatherPoint(
                    timestamp=datetime(month_start.year, month_start.month, 1, tzinfo=UTC),
                    temperature_c=monthly_temp,
                )
            )

    missing_pct = round((missing_count / len(points)) * 100.0, 4)
    distance_km = round(
        haversine_km(target_latitude, target_longitude, station.latitude, station.longitude),
        3,
    )
    series_id = (
        f"weather-{station.provider}-{granularity.value}-"
        f"{station.station_id}-{start_date.isoformat()}_{end_date.isoformat()}"
    )

    return WeatherSeries(
        weather_series_id=series_id,
        granularity=granularity,
        unit="degC",
        station=WeatherStationMetadata(
            provider=station.provider,
            station_id=station.station_id,
            latitude=station.latitude,
            longitude=station.longitude,
            elevation_m=station.elevation_m,
            distance_km=distance_km,
            attribution=attribution,
            fallback_reason=fallback_reason,
        ),
        start_date=start_date,
        end_date=end_date,
        timezone=timezone.strip() or "UTC",
        expected_interval_count=len(points),
        points=tuple(points),
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
        is_tmy=False,
    )


def with_fallback_reason(series: WeatherSeries, reason: str | None) -> WeatherSeries:
    """Return a copy of a WeatherSeries with updated station fallback_reason."""
    if reason is None or not reason.strip():
        return series
    return series.model_copy(
        update={
            "station": series.station.model_copy(update={"fallback_reason": reason.strip()})
        }
    )
