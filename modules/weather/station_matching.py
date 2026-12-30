"""Deterministic station ranking, gap filling, and daily/hourly WeatherSeries alignment."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

from contracts import (
    Granularity,
    ProgramProfileId,
    WeatherPoint,
    WeatherSeries,
    WeatherSourceTier,
    WeatherStationMetadata,
)
from modules.weather.nasa_power import (
    expected_daily_dates,
    expected_hourly_timestamps,
    expected_month_starts,
    haversine_km,
    scrub_temperature,
    validate_timezone,
)

StationProvider = Literal["noaa_ncei", "noaa_ghcnh", "eccc_geomet"]
_KM_PER_DEG_LAT = 111.32

MIN_REQUIRED_COVERAGE_PCT: Final[float] = 90.0

# Utility M&V program profiles that mandate official ground/airport weather station data
# (per Gate 2.8 spec §2): satellite reanalysis (NASA POWER) must emit a compliance_warning.
# `ashrae_14_2023` does not restrict weather to a specific utility airport network.
GROUND_STATION_MANDATED_PROFILES: Final[frozenset[ProgramProfileId]] = frozenset(
    {
        "ieso_epp_v1_2_2",
        "ieso_xlerate_v3_2",
        "cpuc_nmec_v2_1",
        "hq_sge_sem",
        "ens_p4p",
    }
)


def compute_coverage_pct(missing_temperature_pct: float) -> float:
    """Compute bounded coverage percentage consistent with WeatherSeries validator."""
    return max(0.0, min(100.0, round(100.0 - missing_temperature_pct, 4)))


def append_compliance_warning(existing: str | None, addition: str | None) -> str | None:
    """Merge non-empty compliance warnings deterministically without duplication."""
    parts: list[str] = []
    for candidate in (existing, addition):
        if candidate is None:
            continue
        cleaned = candidate.strip()
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    return "; ".join(parts) if parts else None


def coverage_compliance_warning(
    coverage_pct: float,
    *,
    min_coverage_pct: float = MIN_REQUIRED_COVERAGE_PCT,
) -> str | None:
    """Return a deterministic compliance warning when coverage is below min_coverage_pct."""
    if coverage_pct + 1e-6 < min_coverage_pct:
        return (
            f"Weather coverage {coverage_pct:.2f}% is below the "
            f"{min_coverage_pct:.2f}% minimum threshold."
        )
    return None


def satellite_fallback_warning(program_profile: ProgramProfileId | None) -> str | None:
    """Return a compliance warning when NASA POWER fallback runs under a ground-mandated profile."""
    if program_profile is not None and program_profile in GROUND_STATION_MANDATED_PROFILES:
        return (
            "NASA POWER satellite reanalysis fallback used instead of an official "
            f"ground/airport station; program profile '{program_profile}' mandates "
            "ground/airport weather station data."
        )
    return None


def apply_series_provenance(
    series: WeatherSeries,
    *,
    source_tier: WeatherSourceTier | None = None,
    backup_station_ids: tuple[str, ...] | None = None,
    compliance_warning: str | None = None,
    fallback_reason: str | None = None,
    min_coverage_pct: float = MIN_REQUIRED_COVERAGE_PCT,
) -> WeatherSeries:
    """Mirror all provenance fields consistently onto WeatherSeries and WeatherSeries.station."""
    eff_tier = source_tier if source_tier is not None else (
        series.source_tier if series.source_tier is not None else series.station.source_tier
    )
    eff_backups = (
        tuple(backup_station_ids)
        if backup_station_ids is not None
        else (series.backup_station_ids or series.station.backup_station_ids)
    )
    eff_coverage = compute_coverage_pct(series.missing_temperature_pct)
    eff_warning = append_compliance_warning(
        series.compliance_warning or series.station.compliance_warning,
        compliance_warning,
    )
    eff_warning = append_compliance_warning(
        eff_warning,
        coverage_compliance_warning(eff_coverage, min_coverage_pct=min_coverage_pct),
    )
    eff_fallback = (
        fallback_reason.strip()
        if fallback_reason is not None and fallback_reason.strip()
        else series.station.fallback_reason
    )
    updated_station = series.station.model_copy(
        update={
            "source_tier": eff_tier,
            "backup_station_ids": eff_backups,
            "compliance_warning": eff_warning,
            "fallback_reason": eff_fallback,
        }
    )
    return series.model_copy(
        update={
            "station": updated_station,
            "station_id": updated_station.station_id,
            "station_name": updated_station.station_name,
            "latitude": updated_station.latitude,
            "longitude": updated_station.longitude,
            "distance_km": updated_station.distance_km,
            "coverage_pct": eff_coverage,
            "source_tier": eff_tier,
            "backup_station_ids": eff_backups,
            "compliance_warning": eff_warning,
        }
    )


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
    source_tier: WeatherSourceTier = "ground_station",
    backup_station_ids: tuple[str, ...] = (),
    compliance_warning: str | None = None,
) -> WeatherSeries:
    """Align scrubbed hourly temperatures (°C) to a DST-safe hourly WeatherSeries."""
    tz_name = timezone.strip() or "UTC"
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
    coverage_pct = compute_coverage_pct(missing_pct)
    eff_warning = append_compliance_warning(
        compliance_warning,
        coverage_compliance_warning(coverage_pct),
    )
    distance_km = round(
        haversine_km(target_latitude, target_longitude, station.latitude, station.longitude),
        3,
    )
    series_id = (
        f"weather-{station.provider}-hourly-"
        f"{station.station_id}-{start_date.isoformat()}_{end_date.isoformat()}"
    )
    station_meta = WeatherStationMetadata(
        provider=station.provider,
        station_id=station.station_id,
        station_name=station.name,
        latitude=station.latitude,
        longitude=station.longitude,
        elevation_m=station.elevation_m,
        distance_km=distance_km,
        source_tier=source_tier,
        backup_station_ids=backup_station_ids,
        compliance_warning=eff_warning,
        attribution=attribution,
        fallback_reason=fallback_reason,
    )

    return WeatherSeries(
        weather_series_id=series_id,
        granularity=Granularity.HOURLY,
        unit="degC",
        station=station_meta,
        start_date=start_date,
        end_date=end_date,
        timezone=tz_name,
        expected_interval_count=len(points),
        points=tuple(points),
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
        is_tmy=False,
        station_id=station_meta.station_id,
        station_name=station_meta.station_name,
        latitude=station_meta.latitude,
        longitude=station_meta.longitude,
        distance_km=station_meta.distance_km,
        coverage_pct=coverage_pct,
        source_tier=source_tier,
        backup_station_ids=backup_station_ids,
        compliance_warning=eff_warning,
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
    source_tier: WeatherSourceTier = "ground_station",
    backup_station_ids: tuple[str, ...] = (),
    compliance_warning: str | None = None,
) -> WeatherSeries:
    """Align scrubbed daily temperatures (°C) to a daily or monthly WeatherSeries.

    Daily timestamps are anchored to local midnight in ``timezone`` converted to UTC
    (preserving strictly increasing UTC instants across DST transitions). Monthly timestamps
    remain anchored to YYYY-MM-01T00:00:00Z for unambiguous calendar-month grouping.
    """
    tz_name = timezone.strip() or "UTC"
    tz = validate_timezone(tz_name)
    points: list[WeatherPoint] = []
    missing_count = 0

    if granularity == Granularity.DAILY:
        for dt in expected_daily_dates(start_date, end_date):
            temp_c = daily_temps_c.get(dt)
            if temp_c is None:
                missing_count += 1
            local_midnight = datetime(dt.year, dt.month, dt.day, 0, 0, tzinfo=tz)
            points.append(
                WeatherPoint(
                    timestamp=local_midnight.astimezone(UTC),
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
    coverage_pct = compute_coverage_pct(missing_pct)
    eff_warning = append_compliance_warning(
        compliance_warning,
        coverage_compliance_warning(coverage_pct),
    )
    distance_km = round(
        haversine_km(target_latitude, target_longitude, station.latitude, station.longitude),
        3,
    )
    series_id = (
        f"weather-{station.provider}-{granularity.value}-"
        f"{station.station_id}-{start_date.isoformat()}_{end_date.isoformat()}"
    )
    station_meta = WeatherStationMetadata(
        provider=station.provider,
        station_id=station.station_id,
        station_name=station.name,
        latitude=station.latitude,
        longitude=station.longitude,
        elevation_m=station.elevation_m,
        distance_km=distance_km,
        source_tier=source_tier,
        backup_station_ids=backup_station_ids,
        compliance_warning=eff_warning,
        attribution=attribution,
        fallback_reason=fallback_reason,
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
        is_tmy=False,
        station_id=station_meta.station_id,
        station_name=station_meta.station_name,
        latitude=station_meta.latitude,
        longitude=station_meta.longitude,
        distance_km=station_meta.distance_km,
        coverage_pct=coverage_pct,
        source_tier=source_tier,
        backup_station_ids=backup_station_ids,
        compliance_warning=eff_warning,
    )


def merge_station_series_gap_fill(
    primary: WeatherSeries,
    backups: Sequence[WeatherSeries],
) -> tuple[WeatherSeries, tuple[str, ...], list[str]]:
    """Deterministically fill ONLY None slots in primary from backup stations in rank order.

    Never overwrites valid primary observations. Records contributing backup station IDs in
    ``backup_station_ids`` and sets ``source_tier="ground_station_gap_filled"`` iff at least
    one missing slot was filled.
    """
    current_points = list(primary.points)
    missing_indices = [idx for idx, pt in enumerate(current_points) if pt.temperature_c is None]
    if not missing_indices or not backups:
        final = apply_series_provenance(
            primary,
            source_tier="ground_station",
            backup_station_ids=(),
        )
        return final, (), []

    backup_ids: list[str] = []
    fill_notes: list[str] = []

    for backup in backups:
        if not missing_indices:
            break
        backup_id = backup.station.station_id
        if backup_id == primary.station.station_id or backup_id in backup_ids:
            continue

        backup_map = {
            pt.timestamp.astimezone(UTC): pt.temperature_c
            for pt in backup.points
            if pt.temperature_c is not None
        }
        filled_count = 0
        remaining_missing: list[int] = []
        for idx in missing_indices:
            pt = current_points[idx]
            replacement = backup_map.get(pt.timestamp.astimezone(UTC))
            if replacement is not None:
                current_points[idx] = WeatherPoint(
                    timestamp=pt.timestamp,
                    temperature_c=replacement,
                )
                filled_count += 1
            else:
                remaining_missing.append(idx)

        if filled_count > 0:
            backup_ids.append(backup_id)
            fill_notes.append(
                f"filled {filled_count} missing interval(s) in "
                f"{primary.station.provider} station {primary.station.station_id} "
                f"from backup station {backup_id}"
            )
        missing_indices = remaining_missing

    new_missing_count = len(missing_indices)
    new_missing_pct = round((new_missing_count / len(current_points)) * 100.0, 4)
    new_coverage_pct = compute_coverage_pct(new_missing_pct)
    source_tier: WeatherSourceTier = (
        "ground_station_gap_filled" if backup_ids else "ground_station"
    )
    eff_backups = tuple(backup_ids)
    # Recompute compliance warning freshly from post-fill coverage (do not keep stale <90% warning).
    eff_warning = coverage_compliance_warning(new_coverage_pct)

    updated_station = primary.station.model_copy(
        update={
            "source_tier": source_tier,
            "backup_station_ids": eff_backups,
            "compliance_warning": eff_warning,
        }
    )
    merged = primary.model_copy(
        update={
            "station": updated_station,
            "points": tuple(current_points),
            "missing_temperature_count": new_missing_count,
            "missing_temperature_pct": new_missing_pct,
            "station_id": updated_station.station_id,
            "station_name": updated_station.station_name,
            "latitude": updated_station.latitude,
            "longitude": updated_station.longitude,
            "distance_km": updated_station.distance_km,
            "coverage_pct": new_coverage_pct,
            "source_tier": source_tier,
            "backup_station_ids": eff_backups,
            "compliance_warning": eff_warning,
        }
    )
    return merged, eff_backups, fill_notes


def with_fallback_reason(series: WeatherSeries, reason: str | None) -> WeatherSeries:
    """Return a copy of a WeatherSeries with updated station fallback_reason & provenance."""
    if reason is None or not reason.strip():
        return apply_series_provenance(series)
    return apply_series_provenance(series, fallback_reason=reason.strip())
