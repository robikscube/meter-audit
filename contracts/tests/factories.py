"""Reusable sample payload builders for contract unit tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

from contracts import (
    AshraeG14Thresholds,
    BaselineModelArtifact,
    ChartArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    ExecutiveReportPayload,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    GroundedMetricClaim,
    LocationQuery,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    SavingsResult,
    TransformationRecord,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)


def make_sufficiency(passed: bool = True) -> DataSufficiencyReport:
    if passed:
        return DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=365,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=(),
        )
    return DataSufficiencyReport(
        status=DataSufficiencyStatus.FAIL,
        passed=False,
        min_required_days=365,
        observed_days=180,
        missing_interval_count=20,
        missing_interval_pct=10.0,
        reasons=("Insufficient baseline span: 180 days < 365 required.",),
    )


def make_meter_series(
    granularity: Granularity = Granularity.MONTHLY,
    series_id: str = "meter-001",
) -> MeterSeries:
    return MeterSeries(
        series_id=series_id,
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=granularity,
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


def make_meter_profile(granularity: Granularity = Granularity.MONTHLY) -> MeterProfile:
    return MeterProfile(
        file_path="data/sample_meter.csv",
        detected_columns=("reading_date", "usage_kwh"),
        mapped_timestamp_column="reading_date",
        mapped_value_column="usage_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=granularity,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 3, 1),
        total_intervals=2,
        missing_interval_count=0,
        outlier_timestamps=(),
        sufficiency=make_sufficiency(True),
        audit_trail=(),
        normalized_series=make_meter_series(granularity=granularity),
    )


def make_location_query() -> LocationQuery:
    return LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US")


def make_weather_series(
    granularity: Granularity = Granularity.MONTHLY,
    include_missing: bool = False,
) -> WeatherSeries:
    points = (
        WeatherPoint(timestamp=datetime(2024, 1, 1, tzinfo=UTC), temperature_c=-3.2),
        WeatherPoint(
            timestamp=datetime(2024, 2, 1, tzinfo=UTC),
            temperature_c=None if include_missing else -1.5,
        ),
    )
    missing_count = 1 if include_missing else 0
    missing_pct = 50.0 if include_missing else 0.0
    return WeatherSeries(
        weather_series_id="weather-001",
        granularity=granularity,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="NASA-POWER-43.05_-76.15",
            latitude=43.0481,
            longitude=-76.1474,
            elevation_m=120.0,
            distance_km=0.0,
            attribution="NASA Langley Research Center POWER Project",
        ),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        points=points,
        missing_temperature_count=missing_count,
        missing_temperature_pct=missing_pct,
    )


def make_baseline_artifact(
    baseline_model_id: str = "model-001",
    model_type: ModelType = ModelType.CALTRACK_BILLING,
    granularity: Granularity = Granularity.MONTHLY,
) -> BaselineModelArtifact:
    return BaselineModelArtifact(
        baseline_model_id=baseline_model_id,
        site_id="site-syr-01",
        model_type=model_type,
        granularity=granularity,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2024, 1, 1),
        opendsm_version="1.2.7",
        selected_model_name="cdd_hdd_linear",
        parameters={"intercept": 850.0, "hdd_slope": 12.4, "balance_point_c": 18.3},
        serialized_model_json='{"model": "stub"}',
        training_sufficiency=make_sufficiency(True),
        fitted_at=datetime(2025, 1, 15, 12, 0, tzinfo=UTC),
    )


def make_goodness_of_fit(
    baseline_model_id: str = "model-001",
    granularity: Granularity = Granularity.MONTHLY,
) -> GoodnessOfFitResult:
    return GoodnessOfFitResult(
        baseline_model_id=baseline_model_id,
        granularity=granularity,
        cv_rmse=9.4,
        nmbe=-0.8,
        r_squared=0.92,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(granularity),
        passes_ashrae_g14=True,
        diagnostic_flags=(),
    )


def make_savings_result(baseline_model_id: str = "model-001") -> SavingsResult:
    return SavingsResult(
        baseline_model_id=baseline_model_id,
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


def make_executive_report(
    baseline_model_id: str = "model-001",
    grounding_passed: bool = True,
) -> ExecutiveReportPayload:
    return ExecutiveReportPayload(
        report_id="report-001",
        site_id="site-syr-01",
        generated_at=datetime(2025, 1, 16, 9, 30, tzinfo=UTC),
        meter_profile=make_meter_profile(),
        goodness_of_fit=make_goodness_of_fit(baseline_model_id=baseline_model_id),
        savings=make_savings_result(baseline_model_id=baseline_model_id),
        charts=(
            ChartArtifact(
                chart_type="actual_vs_counterfactual",
                file_path="reports/actual_vs_counterfactual.png",
                mime_type="image/png",
                caption="Actual consumption vs. weather-normalized counterfactual baseline.",
            ),
        ),
        markdown_report="# M&V Summary\nAvoided energy: 569.5 kWh (18.98%).",
        html_report="<h1>M&amp;V Summary</h1><p>Avoided energy: 569.5 kWh (18.98%).</p>",
        grounded_claims=(
            GroundedMetricClaim(
                claim_id="claim-001",
                source_tool="calculate_savings",
                source_field="avoided_kwh",
                expected_value=569.5,
                rendered_text="569.5 kWh",
                verified=True,
            ),
            GroundedMetricClaim(
                claim_id="claim-002",
                source_tool="evaluate_fit",
                source_field="cv_rmse",
                expected_value=9.4,
                rendered_text="9.4%",
                verified=True,
            ),
        ),
        grounding_passed=grounding_passed,
    )
