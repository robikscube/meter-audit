"""Frozen V2 Time-of-Use (TOU) tariff, demand charge, and grid emission contracts.

Dependency rule: stdlib + Pydantic v2 + ``contracts.base`` only.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    ContractModel,
    CountryCode,
    DemandBillingUnit,
    EmissionFactorBasis,
    EnergyUnit,
    NonNegativeFloat,
    PositiveInt,
    SchemaVersion,
    StrictInt,
    StrictNonEmptyStr,
    UnitIntervalFloat,
)

TouPeriodName = Literal["off_peak", "mid_peak", "on_peak", "super_off_peak"]
DEFAULT_MONTHS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)


class TouPeriodRate(ContractModel):
    """Single Time-of-Use (TOU) energy and optional demand charge rate period."""

    period_name: TouPeriodName
    rate_per_kwh: NonNegativeFloat
    demand_rate_per_kw: NonNegativeFloat = 0.0
    demand_rate_per_kva: NonNegativeFloat = 0.0
    energy_share_weight: UnitIntervalFloat | None = None
    months: tuple[StrictInt, ...] = DEFAULT_MONTHS
    weekday_hours: tuple[StrictInt, ...] = ()
    weekend_hours: tuple[StrictInt, ...] = ()

    @model_validator(mode="after")
    def _validate_period(self) -> TouPeriodRate:
        if not self.months:
            raise ValueError("months must contain at least one calendar month (1..12).")
        if len(set(self.months)) != len(self.months):
            raise ValueError("months must not contain duplicates.")
        if any(not (1 <= m <= 12) for m in self.months):
            raise ValueError("months entries must be between 1 and 12.")

        if len(set(self.weekday_hours)) != len(self.weekday_hours):
            raise ValueError("weekday_hours must not contain duplicates.")
        if any(not (0 <= h <= 23) for h in self.weekday_hours):
            raise ValueError("weekday_hours entries must be between 0 and 23.")

        if len(set(self.weekend_hours)) != len(self.weekend_hours):
            raise ValueError("weekend_hours must not contain duplicates.")
        if any(not (0 <= h <= 23) for h in self.weekend_hours):
            raise ValueError("weekend_hours entries must be between 0 and 23.")
        return self


class TariffSchedule(ContractModel):
    """URDB-aligned electricity tariff with TOU rates and demand charges."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    tariff_id: StrictNonEmptyStr
    name: StrictNonEmptyStr
    currency: Literal["USD", "CAD"] = "USD"
    utility_name: StrictNonEmptyStr | None = None
    province_or_state: StrictNonEmptyStr | None = None
    country_code: CountryCode | None = None
    rate_class: StrictNonEmptyStr | None = None
    source: Literal["custom", "openei_urdb", "canadian_provincial_template"] = "custom"
    urdb_label: StrictNonEmptyStr | None = None
    fixed_monthly_charge: NonNegativeFloat = 0.0
    demand_unit: DemandBillingUnit = "kw"
    flat_demand_rate_per_kw: NonNegativeFloat = 0.0
    flat_demand_rate_per_kva: NonNegativeFloat = 0.0
    carbon_levy_per_unit: NonNegativeFloat = 0.0
    carbon_levy_unit: EnergyUnit | None = None
    power_factor_default: UnitIntervalFloat | None = None
    tou_periods: tuple[TouPeriodRate, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_schedule(self) -> TariffSchedule:
        if self.source == "openei_urdb" and self.urdb_label is None:
            raise ValueError("urdb_label is required when source is 'openei_urdb'.")

        weights = [p.energy_share_weight for p in self.tou_periods]
        has_any_weight = any(w is not None for w in weights)
        if has_any_weight:
            if not all(w is not None for w in weights):
                raise ValueError(
                    "If energy_share_weight is set on any TOU period, all periods must set it."
                )
            for month in range(1, 13):
                covering = [p.energy_share_weight for p in self.tou_periods if month in p.months]
                if covering:
                    total_weight = sum(w for w in covering if w is not None)
                    if abs(total_weight - 1.0) > 1e-4:
                        raise ValueError(
                            f"TOU energy_share_weight values covering month {month} must sum "
                            f"to 1.0 (got {total_weight:.6f})."
                        )
        return self


class GridEmissionFactor(ContractModel):
    """Versioned regional grid greenhouse-gas emission factor with audit provenance."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    source: Literal["epa_egrid", "eccc_nir", "user_override"]
    edition: StrictNonEmptyStr
    region_code: StrictNonEmptyStr
    country_code: CountryCode
    effective_year: PositiveInt
    kg_co2e_per_kwh: NonNegativeFloat
    factor_basis: EmissionFactorBasis = "average"
    attribution: StrictNonEmptyStr

    @model_validator(mode="after")
    def _validate_year(self) -> GridEmissionFactor:
        if not (1990 <= self.effective_year <= 2100):
            raise ValueError(
                f"effective_year must be between 1990 and 2100 (got {self.effective_year})."
            )
        return self
