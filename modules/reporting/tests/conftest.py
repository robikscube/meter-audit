"""Shared mock contract fixtures for modules/reporting unit tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from contracts import (
    AshraeG14Thresholds,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    MonthlyComparisonRow,
    SavingsResult,
    TransformationRecord,
)


@pytest.fixture
def sample_timestamp() -> datetime:
    return datetime(2025, 1, 16, 9, 30, tzinfo=UTC)


@pytest.fixture
def sample_meter_profile() -> MeterProfile:
    series = MeterSeries(
        series_id="meter-syr-01",
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.MONTHLY,
        unit=EnergyUnit.KWH,
        source_timezone="America/New_York",
        points=(
            MeterPoint(
                timestamp=datetime(2024, 1, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                value=1250.5,
            ),
            MeterPoint(
                timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 3, 1, tzinfo=UTC),
                value=1180.0,
            ),
        ),
        audit_trail=(
            TransformationRecord(
                step="unit_conversion",
                description="Converted Wh to kWh",
                source_field="usage_wh",
                target_field="value",
                conversion_factor=0.001,
                affected_rows=2,
            ),
        ),
    )
    return MeterProfile(
        file_path="data/syracuse_dorm_01.csv",
        detected_columns=("reading_date", "usage_kwh"),
        mapped_timestamp_column="reading_date",
        mapped_value_column="usage_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.MONTHLY,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 3, 1),
        total_intervals=2,
        missing_interval_count=0,
        outlier_timestamps=(),
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=365,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=(),
        ),
        audit_trail=(
            TransformationRecord(
                step="unit_conversion",
                description="Converted Wh to kWh",
                source_field="usage_wh",
                target_field="value",
                conversion_factor=0.001,
                affected_rows=2,
            ),
        ),
        normalized_series=series,
    )


@pytest.fixture
def sample_goodness_of_fit() -> GoodnessOfFitResult:
    return GoodnessOfFitResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        cv_rmse=9.4,
        nmbe=-0.8,
        r_squared=0.92,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.MONTHLY),
        passes_ashrae_g14=True,
        diagnostic_flags=(),
    )


@pytest.fixture
def failing_goodness_of_fit() -> GoodnessOfFitResult:
    return GoodnessOfFitResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        cv_rmse=19.2,
        nmbe=-6.4,
        r_squared=0.41,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.MONTHLY),
        passes_ashrae_g14=False,
        diagnostic_flags=("CV(RMSE) exceeds monthly ASHRAE limit.", "High negative bias."),
    )


@pytest.fixture
def sample_savings() -> SavingsResult:
    return SavingsResult(
        baseline_model_id="model-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=3000.0,
        actual_kwh=2430.5,
        avoided_kwh=569.5,
        savings_pct=18.98,
        uncertainty_pct=4.2,
        confidence_level=0.90,
        statistically_significant=True,
        rate_per_kwh=0.15,
        co2_factor_kg_per_kwh=0.40,
        cost_saved=85.425,
        co2_saved_kg=227.8,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=1550.0,
                actual_kwh=1250.5,
                avoided_kwh=299.5,
                avg_temperature_c=-3.2,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=1450.0,
                actual_kwh=1180.0,
                avoided_kwh=270.0,
                avg_temperature_c=-1.5,
            ),
        ),
    )


@pytest.fixture
def negative_savings() -> SavingsResult:
    return SavingsResult(
        baseline_model_id="model-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=2400.0,
        actual_kwh=2650.5,
        avoided_kwh=-250.5,
        savings_pct=-10.44,
        uncertainty_pct=14.8,
        confidence_level=0.90,
        statistically_significant=False,
        rate_per_kwh=0.15,
        co2_factor_kg_per_kwh=0.40,
        cost_saved=-37.575,
        co2_saved_kg=-100.2,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=1200.0,
                actual_kwh=1350.5,
                avoided_kwh=-150.5,
                avg_temperature_c=None,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=1200.0,
                actual_kwh=1300.0,
                avoided_kwh=-100.0,
                avg_temperature_c=None,
            ),
        ),
    )
