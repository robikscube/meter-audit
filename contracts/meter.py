"""Frozen meter ingestion and time-series contracts."""

from __future__ import annotations

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    DataSufficiencyStatus,
    EnergyUnit,
    FiniteFloat,
    FuelType,
    Granularity,
    NonNegativeFloat,
    NonNegativeInt,
    PercentageFloat,
    PositiveInt,
    SchemaVersion,
    StrictDate,
    StrictNonEmptyStr,
    YearMonthStr,
    validate_strictly_increasing_timestamps,
)


class MeterPoint(ContractModel):
    """Single meter reading interval."""

    timestamp: AwareDatetime
    end_timestamp: AwareDatetime | None = None
    value: NonNegativeFloat | None
    is_estimated: StrictBool = False
    is_outlier: StrictBool = False

    @model_validator(mode="after")
    def _validate_interval(self) -> MeterPoint:
        if self.end_timestamp is not None and self.end_timestamp <= self.timestamp:
            raise ValueError("end_timestamp must be strictly greater than timestamp.")
        return self


class TransformationRecord(ContractModel):
    """Immutable audit-trail entry documenting an ingestion normalization step."""

    step: StrictNonEmptyStr
    description: StrictNonEmptyStr
    source_field: StrictNonEmptyStr | None = None
    target_field: StrictNonEmptyStr | None = None
    conversion_factor: FiniteFloat | None = None
    affected_rows: NonNegativeInt = 0


class DateGap(ContractModel):
    """Contiguous missing-data date range within a meter series."""

    gap_start: StrictDate
    gap_end: StrictDate
    missing_days: PositiveInt

    @model_validator(mode="after")
    def _validate_gap(self) -> DateGap:
        if self.gap_end < self.gap_start:
            raise ValueError("gap_end must be greater than or equal to gap_start.")
        span_days = (self.gap_end - self.gap_start).days + 1
        if self.missing_days > span_days:
            raise ValueError(
                f"missing_days ({self.missing_days}) cannot exceed calendar span ({span_days})."
            )
        return self


class DataSufficiencyReport(ContractModel):
    """Deterministic data-sufficiency verdict for a meter series."""

    status: DataSufficiencyStatus
    passed: StrictBool
    min_required_days: PositiveInt
    observed_days: NonNegativeInt
    missing_interval_count: NonNegativeInt
    missing_interval_pct: PercentageFloat
    reasons: tuple[StrictNonEmptyStr, ...] = ()
    missing_calendar_months: tuple[YearMonthStr, ...] = ()
    date_gaps: tuple[DateGap, ...] = ()
    observed_billing_periods: NonNegativeInt | None = None
    min_required_billing_periods: PositiveInt | None = None
    remediation_guidance: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_consistency(self) -> DataSufficiencyReport:
        if self.passed and self.status == DataSufficiencyStatus.FAIL:
            raise ValueError("status cannot be 'fail' when passed is True.")
        if not self.passed:
            if self.status != DataSufficiencyStatus.FAIL:
                raise ValueError("status must be 'fail' when passed is False.")
            if not self.reasons:
                raise ValueError("reasons must be non-empty when passed is False.")
        for idx in range(1, len(self.missing_calendar_months)):
            prev_m = self.missing_calendar_months[idx - 1]
            curr_m = self.missing_calendar_months[idx]
            if curr_m <= prev_m:
                raise ValueError(
                    "missing_calendar_months must be strictly sorted and unique "
                    f"(found '{curr_m}' after '{prev_m}')."
                )
        for idx in range(1, len(self.date_gaps)):
            prev_gap = self.date_gaps[idx - 1]
            curr_gap = self.date_gaps[idx]
            if curr_gap.gap_start <= prev_gap.gap_end:
                raise ValueError(
                    "date_gaps must be strictly sorted and non-overlapping "
                    f"(gap starting {curr_gap.gap_start} overlaps/precedes {prev_gap.gap_end})."
                )
        return self


class MeterSeries(ContractModel):
    """Normalized, timezone-aware meter consumption time series."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    series_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    fuel_type: FuelType
    granularity: Granularity
    unit: EnergyUnit
    source_timezone: StrictNonEmptyStr = "UTC"
    points: tuple[MeterPoint, ...] = Field(min_length=1)
    audit_trail: tuple[TransformationRecord, ...] = ()

    @model_validator(mode="after")
    def _validate_timestamps(self) -> MeterSeries:
        validate_strictly_increasing_timestamps(
            [point.timestamp for point in self.points],
            label="MeterSeries",
        )
        return self


class MeterProfile(ContractModel):
    """Structured inspection summary produced by `profile_meter_file`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    file_path: StrictNonEmptyStr
    detected_columns: tuple[StrictNonEmptyStr, ...] = Field(min_length=1)
    mapped_timestamp_column: StrictNonEmptyStr
    mapped_value_column: StrictNonEmptyStr
    detected_unit: EnergyUnit
    granularity: Granularity
    date_start: StrictDate
    date_end: StrictDate
    total_intervals: PositiveInt
    missing_interval_count: NonNegativeInt
    outlier_timestamps: tuple[AwareDatetime, ...] = ()
    sufficiency: DataSufficiencyReport
    audit_trail: tuple[TransformationRecord, ...] = ()
    normalized_series: MeterSeries | None = None

    @model_validator(mode="after")
    def _validate_profile(self) -> MeterProfile:
        if self.date_end <= self.date_start:
            raise ValueError("date_end must be strictly greater than date_start.")
        if self.missing_interval_count > self.total_intervals:
            raise ValueError("missing_interval_count cannot exceed total_intervals.")
        if (
            self.normalized_series is not None
            and self.normalized_series.granularity != self.granularity
        ):
            raise ValueError("normalized_series.granularity must match MeterProfile.granularity.")
        return self
