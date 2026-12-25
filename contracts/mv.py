"""Frozen deterministic M&V 2.0 model, goodness-of-fit, and savings contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ConfidenceLevelFloat,
    ContractModel,
    DemandBillingUnit,
    EnergyUnit,
    FiniteFloat,
    FuelType,
    Granularity,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    RSquaredFloat,
    SchemaVersion,
    StrictDate,
    StrictNonEmptyStr,
)
from contracts.meter import DataSufficiencyReport
from contracts.tariffs import GridEmissionFactor

NreMethod = Literal["pelt_l2", "pelt_l1", "pelt_rbf"]
NreSeverity = Literal["low", "moderate", "high"]
ManualNraCategory = Literal[
    "occupancy_change",
    "schedule_change",
    "equipment_addition",
    "equipment_removal",
    "floor_area_change",
    "weather_anomaly",
    "other",
]


class ModelType(StrEnum):
    """Supported OpenDSM baseline model families."""

    CALTRACK_BILLING = "caltrack_billing"
    CALTRACK_DAILY = "caltrack_daily"
    HOURLY_NON_SOLAR = "hourly_non_solar"


MODEL_TYPE_GRANULARITY: Final[dict[ModelType, Granularity]] = {
    ModelType.CALTRACK_BILLING: Granularity.MONTHLY,
    ModelType.CALTRACK_DAILY: Granularity.DAILY,
    ModelType.HOURLY_NON_SOLAR: Granularity.HOURLY,
}


class AshraeG14Thresholds(ContractModel):
    """ASHRAE Guideline 14 reliability thresholds expressed in percent."""

    granularity: Granularity
    metric_unit: Literal["percent"] = "percent"
    max_cv_rmse: PositiveFloat
    max_abs_nmbe: PositiveFloat
    min_r_squared: RSquaredFloat | None = None

    @classmethod
    def for_granularity(cls, granularity: Granularity) -> Self:
        """Return standard ASHRAE Guideline 14 thresholds for monthly, daily, or hourly models."""
        if granularity == Granularity.MONTHLY:
            return cls(granularity=granularity, max_cv_rmse=15.0, max_abs_nmbe=5.0)
        if granularity == Granularity.HOURLY:
            return cls(granularity=granularity, max_cv_rmse=30.0, max_abs_nmbe=10.0)
        return cls(granularity=granularity, max_cv_rmse=25.0, max_abs_nmbe=10.0)


class SlopeBreakDiagnostic(ContractModel):
    """Cold-climate heat-pump slope-break diagnostic (e.g. backup resistance switchover)."""

    detected: StrictBool
    threshold_temp_c: FiniteFloat = -15.0
    cold_observation_count: NonNegativeInt
    warm_slope_kwh_per_c: FiniteFloat | None = None
    cold_slope_kwh_per_c: FiniteFloat | None = None
    slope_ratio: FiniteFloat | None = None
    breakpoint_temp_c: FiniteFloat | None = None
    diagnostic_note: StrictNonEmptyStr


class ManualNraEntry(ContractModel):
    """Auditable manual Non-Routine Adjustment (NRA) site-event log entry."""

    entry_id: StrictNonEmptyStr
    event_date: StrictDate
    end_date: StrictDate | None = None
    category: ManualNraCategory
    description: StrictNonEmptyStr
    reported_by: StrictNonEmptyStr | None = None
    estimated_impact_note: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_dates(self) -> ManualNraEntry:
        if self.end_date is not None and self.end_date < self.event_date:
            raise ValueError("end_date must be greater than or equal to event_date.")
        return self


class BaselineModelArtifact(ContractModel):
    """Serialized OpenDSM baseline model artifact returned by `fit_baseline`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    baseline_model_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    model_type: ModelType
    granularity: Granularity
    fuel_type: FuelType
    unit: EnergyUnit
    baseline_start: StrictDate
    baseline_end: StrictDate
    opendsm_version: StrictNonEmptyStr
    selected_model_name: StrictNonEmptyStr
    parameters: dict[str, FiniteFloat | str | bool | None]
    serialized_model_json: StrictNonEmptyStr
    training_sufficiency: DataSufficiencyReport
    fitted_at: AwareDatetime

    @model_validator(mode="after")
    def _validate_artifact(self) -> BaselineModelArtifact:
        if self.baseline_end <= self.baseline_start:
            raise ValueError("baseline_end must be strictly greater than baseline_start.")
        expected_granularity = MODEL_TYPE_GRANULARITY[self.model_type]
        if self.granularity != expected_granularity:
            raise ValueError(
                f"model_type '{self.model_type}' requires granularity "
                f"'{expected_granularity}', got '{self.granularity}'."
            )
        return self


class GoodnessOfFitResult(ContractModel):
    """Deterministic ASHRAE Guideline 14 evaluation returned by `evaluate_fit`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    baseline_model_id: StrictNonEmptyStr
    granularity: Granularity
    cv_rmse: NonNegativeFloat
    nmbe: FiniteFloat
    r_squared: RSquaredFloat
    n_observations: PositiveInt
    thresholds: AshraeG14Thresholds
    passes_ashrae_g14: StrictBool
    diagnostic_flags: tuple[StrictNonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def _validate_fit(self) -> GoodnessOfFitResult:
        if self.thresholds.granularity != self.granularity:
            raise ValueError("thresholds.granularity must match GoodnessOfFitResult.granularity.")
        expected_pass = (
            self.cv_rmse <= self.thresholds.max_cv_rmse
            and abs(self.nmbe) <= self.thresholds.max_abs_nmbe
            and (
                self.thresholds.min_r_squared is None
                or self.r_squared >= self.thresholds.min_r_squared
            )
        )
        if self.passes_ashrae_g14 != expected_pass:
            raise ValueError(
                f"passes_ashrae_g14 ({self.passes_ashrae_g14}) is inconsistent with "
                f"metrics vs. thresholds (expected {expected_pass})."
            )
        return self


class MonthlyComparisonRow(ContractModel):
    """Single reporting-period comparison row: actual vs. counterfactual baseline."""

    period_start: StrictDate
    period_end: StrictDate
    counterfactual_kwh: FiniteFloat
    actual_kwh: FiniteFloat
    avoided_kwh: FiniteFloat
    avg_temperature_c: FiniteFloat | None = None

    @model_validator(mode="after")
    def _validate_row(self) -> MonthlyComparisonRow:
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be strictly greater than period_start.")
        expected_avoided = self.counterfactual_kwh - self.actual_kwh
        if abs(expected_avoided - self.avoided_kwh) > 1e-4:
            raise ValueError(
                f"avoided_kwh ({self.avoided_kwh}) must equal "
                f"counterfactual_kwh - actual_kwh ({expected_avoided:.6f})."
            )
        return self


class SavingsResult(ContractModel):
    """Deterministic savings and uncertainty output returned by `calculate_savings`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    baseline_model_id: StrictNonEmptyStr
    reporting_start: StrictDate
    reporting_end: StrictDate
    unit: EnergyUnit
    counterfactual_kwh: FiniteFloat
    actual_kwh: FiniteFloat
    avoided_kwh: FiniteFloat
    savings_pct: FiniteFloat
    uncertainty_pct: NonNegativeFloat
    confidence_level: ConfidenceLevelFloat = 0.90
    statistically_significant: StrictBool
    rate_per_kwh: NonNegativeFloat | None = None
    co2_factor_kg_per_kwh: NonNegativeFloat | None = None
    cost_saved: FiniteFloat | None = None
    currency: Literal["USD", "CAD"] | None = None
    co2_saved_kg: FiniteFloat | None = None
    energy_cost_saved: FiniteFloat | None = None
    demand_cost_saved: FiniteFloat | None = None
    carbon_levy_saved: FiniteFloat | None = None
    demand_billing_unit: DemandBillingUnit | None = None
    tariff_id: StrictNonEmptyStr | None = None
    emission_factor_metadata: GridEmissionFactor | None = None
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None
    manual_nra_entries: tuple[ManualNraEntry, ...] = ()
    monthly_comparison: tuple[MonthlyComparisonRow, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_savings(self) -> SavingsResult:
        if self.reporting_end <= self.reporting_start:
            raise ValueError("reporting_end must be strictly greater than reporting_start.")
        expected_avoided = self.counterfactual_kwh - self.actual_kwh
        if abs(expected_avoided - self.avoided_kwh) > 1e-4:
            raise ValueError(
                f"avoided_kwh ({self.avoided_kwh}) must equal "
                f"counterfactual_kwh - actual_kwh ({expected_avoided:.6f})."
            )
        if self.tariff_id is None:
            if self.cost_saved is not None:
                if self.rate_per_kwh is None:
                    raise ValueError("rate_per_kwh must be provided when cost_saved is set.")
                expected_cost = self.avoided_kwh * self.rate_per_kwh
                if abs(expected_cost - self.cost_saved) > 1e-2:
                    raise ValueError(
                        f"cost_saved ({self.cost_saved}) does not match "
                        f"avoided_kwh * rate_per_kwh ({expected_cost:.4f})."
                    )
        elif (
            self.cost_saved is not None
            and self.energy_cost_saved is not None
            and self.demand_cost_saved is not None
        ):
            expected_total = (
                self.energy_cost_saved + self.demand_cost_saved + (self.carbon_levy_saved or 0.0)
            )
            if abs(expected_total - self.cost_saved) > 1e-2:
                raise ValueError(
                    f"cost_saved ({self.cost_saved}) must equal "
                    "energy_cost_saved + demand_cost_saved + (carbon_levy_saved or 0.0) "
                    f"({expected_total:.4f})."
                )
        if (
            self.emission_factor_metadata is not None
            and self.co2_factor_kg_per_kwh is not None
            and abs(self.emission_factor_metadata.kg_co2e_per_kwh - self.co2_factor_kg_per_kwh)
            > 1e-6
        ):
            raise ValueError(
                "emission_factor_metadata.kg_co2e_per_kwh "
                f"({self.emission_factor_metadata.kg_co2e_per_kwh}) must match "
                f"co2_factor_kg_per_kwh ({self.co2_factor_kg_per_kwh})."
            )
        if self.co2_saved_kg is not None:
            if self.co2_factor_kg_per_kwh is None:
                raise ValueError("co2_factor_kg_per_kwh must be provided when co2_saved_kg is set.")
            expected_co2 = self.avoided_kwh * self.co2_factor_kg_per_kwh
            if abs(expected_co2 - self.co2_saved_kg) > 1e-2:
                raise ValueError(
                    f"co2_saved_kg ({self.co2_saved_kg}) does not match "
                    f"avoided_kwh * co2_factor_kg_per_kwh ({expected_co2:.4f})."
                )
        return self


class DualFuelAccountResult(ContractModel):
    """Combined electricity + natural gas net site M&V savings result."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    site_id: StrictNonEmptyStr
    reporting_start: StrictDate
    reporting_end: StrictDate
    electricity_savings: SavingsResult
    gas_savings: SavingsResult
    net_counterfactual_kwh: FiniteFloat
    net_actual_kwh: FiniteFloat
    net_avoided_kwh: FiniteFloat
    net_savings_pct: FiniteFloat
    currency: Literal["USD", "CAD"] = "USD"
    net_cost_saved: FiniteFloat | None = None
    net_co2_saved_kg: FiniteFloat | None = None

    @model_validator(mode="after")
    def _validate_dual_fuel(self) -> DualFuelAccountResult:
        if self.reporting_end <= self.reporting_start:
            raise ValueError("reporting_end must be strictly greater than reporting_start.")
        expected_cf = (
            self.electricity_savings.counterfactual_kwh + self.gas_savings.counterfactual_kwh
        )
        if abs(expected_cf - self.net_counterfactual_kwh) > 1e-4:
            raise ValueError(
                f"net_counterfactual_kwh ({self.net_counterfactual_kwh}) must equal "
                f"electricity + gas counterfactual_kwh ({expected_cf:.6f})."
            )
        expected_act = self.electricity_savings.actual_kwh + self.gas_savings.actual_kwh
        if abs(expected_act - self.net_actual_kwh) > 1e-4:
            raise ValueError(
                f"net_actual_kwh ({self.net_actual_kwh}) must equal "
                f"electricity + gas actual_kwh ({expected_act:.6f})."
            )
        expected_avoided = self.net_counterfactual_kwh - self.net_actual_kwh
        if abs(expected_avoided - self.net_avoided_kwh) > 1e-4:
            raise ValueError(
                f"net_avoided_kwh ({self.net_avoided_kwh}) must equal "
                f"net_counterfactual_kwh - net_actual_kwh ({expected_avoided:.6f})."
            )
        if self.net_cost_saved is not None:
            if self.electricity_savings.cost_saved is None or self.gas_savings.cost_saved is None:
                raise ValueError(
                    "Both electricity_savings.cost_saved and gas_savings.cost_saved must be "
                    "set when net_cost_saved is provided."
                )
            expected_cost = self.electricity_savings.cost_saved + self.gas_savings.cost_saved
            if abs(expected_cost - self.net_cost_saved) > 1e-2:
                raise ValueError(
                    f"net_cost_saved ({self.net_cost_saved}) must equal "
                    f"electricity + gas cost_saved ({expected_cost:.4f})."
                )
        if self.net_co2_saved_kg is not None:
            if (
                self.electricity_savings.co2_saved_kg is None
                or self.gas_savings.co2_saved_kg is None
            ):
                raise ValueError(
                    "Both electricity_savings.co2_saved_kg and gas_savings.co2_saved_kg must be "
                    "set when net_co2_saved_kg is provided."
                )
            expected_co2 = self.electricity_savings.co2_saved_kg + self.gas_savings.co2_saved_kg
            if abs(expected_co2 - self.net_co2_saved_kg) > 1e-2:
                raise ValueError(
                    f"net_co2_saved_kg ({self.net_co2_saved_kg}) must equal "
                    f"electricity + gas co2_saved_kg ({expected_co2:.4f})."
                )
        return self


class NreChangePoint(ContractModel):
    """Single detected Non-Routine Event (NRE) change point in post-retrofit residuals."""

    index: NonNegativeInt
    change_date: StrictDate
    segment_start: StrictDate
    segment_end: StrictDate
    pre_mean_residual: FiniteFloat
    post_mean_residual: FiniteFloat
    mean_shift: FiniteFloat
    z_score: FiniteFloat
    severity: NreSeverity
    explanation: StrictNonEmptyStr

    @model_validator(mode="after")
    def _validate_change_point(self) -> NreChangePoint:
        if self.segment_end < self.segment_start:
            raise ValueError("segment_end must be greater than or equal to segment_start.")
        if not (self.segment_start <= self.change_date <= self.segment_end):
            raise ValueError("change_date must lie within [segment_start, segment_end].")
        expected_shift = self.post_mean_residual - self.pre_mean_residual
        if abs(expected_shift - self.mean_shift) > 1e-4:
            raise ValueError(
                f"mean_shift ({self.mean_shift}) must equal "
                f"post_mean_residual - pre_mean_residual ({expected_shift:.6f})."
            )
        return self


class NreDetectionResult(ContractModel):
    """Deterministic PELT residual-based Non-Routine Event (NRE) screening output."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    baseline_model_id: StrictNonEmptyStr
    granularity: Granularity
    method: NreMethod = "pelt_l2"
    penalty_value: PositiveFloat
    min_segment_size: PositiveInt
    n_observations: PositiveInt
    change_points: tuple[NreChangePoint, ...] = ()
    nre_detected: StrictBool
    diagnostic_summary: StrictNonEmptyStr

    @model_validator(mode="after")
    def _validate_detection(self) -> NreDetectionResult:
        expected_detected = len(self.change_points) > 0
        if self.nre_detected != expected_detected:
            raise ValueError(
                f"nre_detected ({self.nre_detected}) must match whether "
                f"change_points is non-empty ({expected_detected})."
            )
        for idx in range(1, len(self.change_points)):
            prev_cp = self.change_points[idx - 1]
            curr_cp = self.change_points[idx]
            if curr_cp.index <= prev_cp.index:
                raise ValueError("change_points must have strictly increasing index values.")
            if curr_cp.change_date < prev_cp.change_date:
                raise ValueError("change_points must have non-decreasing change_date values.")
        return self
