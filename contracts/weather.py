"""Frozen historical weather contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    CountryCode,
    FiniteFloat,
    Granularity,
    LatitudeFloat,
    LongitudeFloat,
    NonNegativeFloat,
    NonNegativeInt,
    PercentageFloat,
    PositiveInt,
    SchemaVersion,
    StrictDate,
    StrictNonEmptyStr,
    TemperatureC,
    WeatherSourceTier,
    validate_strictly_increasing_timestamps,
)


class LocationQuery(ContractModel):
    """Geographic lookup input: either (latitude, longitude) or postal_code."""

    latitude: LatitudeFloat | None = None
    longitude: LongitudeFloat | None = None
    postal_code: StrictNonEmptyStr | None = None
    country_code: CountryCode = "US"

    @model_validator(mode="after")
    def _validate_location(self) -> LocationQuery:
        has_lat = self.latitude is not None
        has_lon = self.longitude is not None
        if has_lat != has_lon:
            raise ValueError("latitude and longitude must both be provided together.")
        if not has_lat and self.postal_code is None:
            raise ValueError("Either (latitude, longitude) or postal_code must be provided.")
        return self


class WeatherStationMetadata(ContractModel):
    """Provenance metadata for the weather data provider or station."""

    provider: Literal[
        "nasa_power",
        "eeweather_noaa",
        "noaa_ncei",
        "noaa_ghcnh",
        "eccc_geomet",
        "meteostat",
        "pvgis_tmy",
        "tmy3_local",
    ]
    station_id: StrictNonEmptyStr
    station_name: StrictNonEmptyStr | None = None
    latitude: LatitudeFloat
    longitude: LongitudeFloat
    elevation_m: FiniteFloat | None = None
    distance_km: NonNegativeFloat | None = None
    source_tier: WeatherSourceTier | None = None
    backup_station_ids: tuple[StrictNonEmptyStr, ...] = ()
    compliance_warning: StrictNonEmptyStr | None = None
    attribution: StrictNonEmptyStr
    fallback_reason: StrictNonEmptyStr | None = None


class WeatherPoint(ContractModel):
    """Single outdoor air temperature observation in degrees Celsius.

    Temperature bounds [-90, 70] °C automatically reject fill sentinels such as NASA POWER -999.
    """

    timestamp: AwareDatetime
    temperature_c: TemperatureC | None


class WeatherSeries(ContractModel):
    """Aligned historical outdoor air temperature series in degrees Celsius."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    weather_series_id: StrictNonEmptyStr
    granularity: Granularity
    unit: Literal["degC"] = "degC"
    station: WeatherStationMetadata
    start_date: StrictDate
    end_date: StrictDate
    timezone: StrictNonEmptyStr = "UTC"
    expected_interval_count: PositiveInt | None = None
    points: tuple[WeatherPoint, ...] = Field(min_length=1)
    missing_temperature_count: NonNegativeInt
    missing_temperature_pct: PercentageFloat
    is_tmy: StrictBool = False
    station_id: StrictNonEmptyStr | None = None
    station_name: StrictNonEmptyStr | None = None
    latitude: LatitudeFloat | None = None
    longitude: LongitudeFloat | None = None
    distance_km: NonNegativeFloat | None = None
    coverage_pct: PercentageFloat | None = None
    source_tier: WeatherSourceTier | None = None
    backup_station_ids: tuple[StrictNonEmptyStr, ...] = ()
    compliance_warning: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_series(self) -> WeatherSeries:
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be strictly greater than start_date.")
        validate_strictly_increasing_timestamps(
            [point.timestamp for point in self.points],
            label="WeatherSeries",
        )
        actual_missing = sum(1 for point in self.points if point.temperature_c is None)
        if self.missing_temperature_count != actual_missing:
            raise ValueError(
                f"missing_temperature_count ({self.missing_temperature_count}) does not match "
                f"null temperature points ({actual_missing})."
            )
        expected_pct = (actual_missing / len(self.points)) * 100.0
        if abs(self.missing_temperature_pct - expected_pct) > 1e-2:
            raise ValueError(
                f"missing_temperature_pct ({self.missing_temperature_pct}) does not match "
                f"computed missing percentage ({expected_pct:.4f})."
            )
        if self.coverage_pct is not None:
            expected_coverage = 100.0 - self.missing_temperature_pct
            if abs(self.coverage_pct - expected_coverage) > 1e-2:
                raise ValueError(
                    f"coverage_pct ({self.coverage_pct}) does not match "
                    f"100 - missing_temperature_pct ({expected_coverage:.4f})."
                )
        if self.station_id is not None and self.station_id != self.station.station_id:
            raise ValueError(
                f"station_id ({self.station_id}) must match "
                f"station.station_id ({self.station.station_id})."
            )
        if (
            self.station_name is not None
            and self.station.station_name is not None
            and self.station_name != self.station.station_name
        ):
            raise ValueError(
                f"station_name ({self.station_name}) must match "
                f"station.station_name ({self.station.station_name})."
            )
        if self.latitude is not None and abs(self.latitude - self.station.latitude) > 1e-6:
            raise ValueError(
                f"latitude ({self.latitude}) must match station.latitude ({self.station.latitude})."
            )
        if self.longitude is not None and abs(self.longitude - self.station.longitude) > 1e-6:
            raise ValueError(
                f"longitude ({self.longitude}) must match "
                f"station.longitude ({self.station.longitude})."
            )
        if (
            self.distance_km is not None
            and self.station.distance_km is not None
            and abs(self.distance_km - self.station.distance_km) > 1e-3
        ):
            raise ValueError(
                f"distance_km ({self.distance_km}) must match "
                f"station.distance_km ({self.station.distance_km})."
            )
        if (
            self.source_tier is not None
            and self.station.source_tier is not None
            and self.source_tier != self.station.source_tier
        ):
            raise ValueError(
                f"source_tier ({self.source_tier}) must match "
                f"station.source_tier ({self.station.source_tier})."
            )
        if (
            self.backup_station_ids
            and self.station.backup_station_ids
            and self.backup_station_ids != self.station.backup_station_ids
        ):
            raise ValueError(
                f"backup_station_ids ({self.backup_station_ids}) must match "
                f"station.backup_station_ids ({self.station.backup_station_ids})."
            )
        if (
            self.compliance_warning is not None
            and self.station.compliance_warning is not None
            and self.compliance_warning != self.station.compliance_warning
        ):
            raise ValueError(
                "compliance_warning must match station.compliance_warning when both are provided."
            )
        return self


class PeriodWeatherSummary(ContractModel):
    """Deterministic outdoor temperature & degree-day (18 °C) summary for a single period."""

    period_start: StrictDate
    period_end: StrictDate
    observed_intervals: NonNegativeInt
    expected_intervals: PositiveInt | None = None
    coverage_pct: PercentageFloat
    mean_temp_c: TemperatureC | None = None
    min_temp_c: TemperatureC | None = None
    max_temp_c: TemperatureC | None = None
    hdd_18c: NonNegativeFloat | None = None
    cdd_18c: NonNegativeFloat | None = None

    @model_validator(mode="after")
    def _validate_summary(self) -> PeriodWeatherSummary:
        if self.period_end < self.period_start:
            raise ValueError("period_end must be greater than or equal to period_start.")
        if (
            self.min_temp_c is not None
            and self.max_temp_c is not None
            and self.min_temp_c > self.max_temp_c
        ):
            raise ValueError(
                f"min_temp_c ({self.min_temp_c}) must be <= max_temp_c ({self.max_temp_c})."
            )
        if (
            self.min_temp_c is not None
            and self.mean_temp_c is not None
            and self.mean_temp_c < self.min_temp_c
        ):
            raise ValueError(
                f"mean_temp_c ({self.mean_temp_c}) must be >= min_temp_c ({self.min_temp_c})."
            )
        if (
            self.mean_temp_c is not None
            and self.max_temp_c is not None
            and self.mean_temp_c > self.max_temp_c
        ):
            raise ValueError(
                f"mean_temp_c ({self.mean_temp_c}) must be <= max_temp_c ({self.max_temp_c})."
            )
        return self


class WeatherComparisonSummary(ContractModel):
    """Pre-vs-Post weather severity comparison (deltas are post - pre; zero kWh math)."""

    pre: PeriodWeatherSummary
    post: PeriodWeatherSummary
    mean_temp_delta_c: FiniteFloat | None = None
    hdd_18c_delta: FiniteFloat | None = None
    cdd_18c_delta: FiniteFloat | None = None
    summary_note: StrictNonEmptyStr

    @model_validator(mode="after")
    def _validate_deltas(self) -> WeatherComparisonSummary:
        checks = (
            (
                "mean_temp_delta_c",
                self.pre.mean_temp_c,
                self.post.mean_temp_c,
                self.mean_temp_delta_c,
            ),
            ("hdd_18c_delta", self.pre.hdd_18c, self.post.hdd_18c, self.hdd_18c_delta),
            ("cdd_18c_delta", self.pre.cdd_18c, self.post.cdd_18c, self.cdd_18c_delta),
        )
        for field_name, pre_val, post_val, delta in checks:
            if delta is not None and pre_val is not None and post_val is not None:
                expected = post_val - pre_val
                if abs(expected - delta) > 1e-3:
                    raise ValueError(
                        f"{field_name} ({delta}) must equal post - pre ({expected:.6f})."
                    )
        return self
