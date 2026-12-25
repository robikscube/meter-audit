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
        "eccc_geomet",
        "meteostat",
        "pvgis_tmy",
        "tmy3_local",
    ]
    station_id: StrictNonEmptyStr
    latitude: LatitudeFloat
    longitude: LongitudeFloat
    elevation_m: FiniteFloat | None = None
    distance_km: NonNegativeFloat | None = None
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
        return self
