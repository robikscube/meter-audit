"""Shared base configuration, strict scalar types, and enums for meter-audit contracts.

Dependency rule: stdlib + Pydantic v2 only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

SCHEMA_VERSION: Final[Literal["2.8.1"]] = "2.8.1"
SchemaVersion = Literal[
    "1.0.0", "2.0.0", "2.1.0", "2.2.0", "2.5.0", "2.6.0", "2.7.0", "2.8.0", "2.8.1"
]


def _validate_finite_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a finite number (int or float); booleans and strings rejected.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Expected a finite number; NaN and Infinity are not allowed.")
    return result


def _validate_strict_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Expected an integer; booleans, floats, and strings are rejected.")
    return value


def _validate_non_empty_str(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a string.")
    stripped = value.strip()
    if not stripped:
        raise ValueError("String must not be empty or whitespace-only.")
    return stripped


def _validate_aware_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("Timestamp string must not be empty.")
        dt = datetime.fromisoformat(raw)
    else:
        raise ValueError("Expected a timezone-aware datetime or ISO-8601 timestamp string.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware (naive datetimes are rejected).")
    return dt


def _validate_strict_date(value: object) -> date:
    if isinstance(value, datetime):
        raise ValueError("Expected a calendar date (YYYY-MM-DD), not a datetime.")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("Date string must not be empty.")
        return date.fromisoformat(raw)
    raise ValueError("Expected a date or ISO-8601 date string (YYYY-MM-DD).")


def _validate_country_code(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a 2-letter uppercase ISO country code string.")
    code = value.strip().upper()
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        raise ValueError("country_code must be a 2-letter ASCII ISO code (e.g. 'US', 'CA').")
    return code


def _validate_year_month(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a calendar month string formatted as YYYY-MM.")
    raw = value.strip()
    if len(raw) != 7 or raw[4] != "-" or not raw[:4].isdigit() or not raw[5:].isdigit():
        raise ValueError("Expected a calendar month string formatted as YYYY-MM.")
    year = int(raw[:4])
    month = int(raw[5:])
    if not (1900 <= year <= 2100):
        raise ValueError(f"Year must be between 1900 and 2100 (got {year}).")
    if not (1 <= month <= 12):
        raise ValueError(f"Month must be between 01 and 12 (got {month:02d}).")
    return raw


def _validate_sha256_hex(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a 64-character lowercase hexadecimal SHA-256 string.")
    digest = value.strip()
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise ValueError("Expected a 64-character lowercase hexadecimal SHA-256 string.")
    return digest


FiniteFloat = Annotated[float, BeforeValidator(_validate_finite_float)]
NonNegativeFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(ge=0.0)]
PositiveFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(gt=0.0)]
PercentageFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(ge=0.0, le=100.0)]
LatitudeFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(ge=-90.0, le=90.0)]
LongitudeFloat = Annotated[
    float, BeforeValidator(_validate_finite_float), Field(ge=-180.0, le=180.0)
]
TemperatureC = Annotated[float, BeforeValidator(_validate_finite_float), Field(ge=-90.0, le=70.0)]
RSquaredFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(le=1.0)]
ConfidenceLevelFloat = Annotated[
    float, BeforeValidator(_validate_finite_float), Field(gt=0.0, lt=1.0)
]
UnitIntervalFloat = Annotated[float, BeforeValidator(_validate_finite_float), Field(ge=0.0, le=1.0)]

StrictInt = Annotated[int, BeforeValidator(_validate_strict_int)]
NonNegativeInt = Annotated[int, BeforeValidator(_validate_strict_int), Field(ge=0)]
PositiveInt = Annotated[int, BeforeValidator(_validate_strict_int), Field(gt=0)]

StrictNonEmptyStr = Annotated[str, BeforeValidator(_validate_non_empty_str), Field(min_length=1)]
CountryCode = Annotated[
    str, BeforeValidator(_validate_country_code), Field(min_length=2, max_length=2)
]
YearMonthStr = Annotated[
    str, BeforeValidator(_validate_year_month), Field(min_length=7, max_length=7)
]
Sha256Hex = Annotated[
    str,
    BeforeValidator(_validate_sha256_hex),
    Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"),
]

LocaleCode = Literal["en", "fr"]
MeterScope = Literal["whole_building", "submeter"]
EmissionFactorBasis = Literal["average", "marginal"]
DemandBillingUnit = Literal["kw", "kva"]
ComparisonAlignmentMode = Literal["calendar_month_day", "elapsed_day"]
AuditBundleFormat = Literal["zip", "directory"]
AuditBundleLayout = Literal["v2_1_flat", "v2_5_structured"]
WeatherSourceTier = Literal[
    "ground_station",
    "ground_station_gap_filled",
    "satellite_fallback",
    "tmy_local",
    "tmy_satellite",
]
ProgramProfileId = Literal[
    "ashrae_14_2023",
    "ieso_epp_v1_2_2",
    "ieso_xlerate_v3_2",
    "ens_p4p",
    "hq_sge_sem",
    "cpuc_nmec_v2_1",
]

AwareDatetime = Annotated[datetime, BeforeValidator(_validate_aware_datetime)]
StrictDate = Annotated[date, BeforeValidator(_validate_strict_date)]


class Granularity(StrEnum):
    """Supported meter and weather interval granularities."""

    MONTHLY = "monthly"
    DAILY = "daily"
    HOURLY = "hourly"


class FuelType(StrEnum):
    """Supported utility meter fuel types in V1."""

    ELECTRICITY = "electricity"
    NATURAL_GAS = "natural_gas"


class EnergyUnit(StrEnum):
    """Supported energy consumption units."""

    KWH = "kWh"
    WH = "Wh"
    MWH = "MWh"
    THERMS = "therms"
    CCF = "ccf"
    M3 = "m3"
    GJ = "GJ"


class TemperatureUnit(StrEnum):
    """Supported outdoor air temperature units."""

    DEG_C = "degC"
    DEG_F = "degF"


class ToolStatus(StrEnum):
    """Standard status envelope returned by all V1 MCP tools."""

    OK = "ok"
    INSUFFICIENT_DATA = "insufficient_data"
    VALIDATION_ERROR = "validation_error"
    ERROR = "error"


class DataSufficiencyStatus(StrEnum):
    """Data sufficiency evaluation outcome."""

    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"


class ContractModel(BaseModel):
    """Immutable, extra-forbidding base class for all frozen contracts."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        allow_inf_nan=False,
        str_strip_whitespace=True,
        validate_default=True,
    )


def validate_strictly_increasing_timestamps(timestamps: Sequence[datetime], label: str) -> None:
    """Validate that a sequence of timezone-aware timestamps is strictly increasing and unique."""
    for idx in range(1, len(timestamps)):
        prev = timestamps[idx - 1]
        curr = timestamps[idx]
        if curr <= prev:
            raise ValueError(
                f"{label} timestamps must be strictly increasing and unique "
                f"(found {curr.isoformat()} after {prev.isoformat()} at index {idx})."
            )
