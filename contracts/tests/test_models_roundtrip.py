"""Round-trip serialization tests for all frozen domain and MCP tool contracts."""

from __future__ import annotations

from datetime import date

import pytest

from contracts import (
    AshraeG14Thresholds,
    BaselineModelArtifact,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EvaluateFitInput,
    EvaluateFitOutput,
    ExecutiveReportPayload,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    GoodnessOfFitResult,
    Granularity,
    MeterProfile,
    MeterSeries,
    ModelType,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    SavingsResult,
    ToolStatus,
    WeatherSeries,
)
from contracts.tests.factories import (
    make_baseline_artifact,
    make_executive_report,
    make_goodness_of_fit,
    make_location_query,
    make_meter_profile,
    make_meter_series,
    make_savings_result,
    make_weather_series,
)


@pytest.mark.parametrize(
    ("model_cls", "instance"),
    [
        (MeterSeries, make_meter_series()),
        (MeterProfile, make_meter_profile()),
        (WeatherSeries, make_weather_series()),
        (WeatherSeries, make_weather_series(include_missing=True)),
        (BaselineModelArtifact, make_baseline_artifact()),
        (GoodnessOfFitResult, make_goodness_of_fit()),
        (SavingsResult, make_savings_result()),
        (ExecutiveReportPayload, make_executive_report()),
        (
            ProfileMeterFileInput,
            ProfileMeterFileInput(file_path="data/meter.csv", column_hints={"date": "ts"}),
        ),
        (
            ProfileMeterFileOutput,
            ProfileMeterFileOutput(status=ToolStatus.OK, profile=make_meter_profile()),
        ),
        (
            FetchWeatherInput,
            FetchWeatherInput(
                location=make_location_query(),
                start_date=date(2024, 1, 1),
                end_date=date(2024, 3, 1),
                granularity=Granularity.MONTHLY,
            ),
        ),
        (
            FetchWeatherOutput,
            FetchWeatherOutput(status=ToolStatus.OK, weather_series=make_weather_series()),
        ),
        (
            FitBaselineInput,
            FitBaselineInput(
                meter_series=make_meter_series(),
                weather_series=make_weather_series(),
                baseline_start=date(2024, 1, 1),
                baseline_end=date(2024, 3, 1),
                model_type=ModelType.CALTRACK_BILLING,
            ),
        ),
        (
            FitBaselineOutput,
            FitBaselineOutput(status=ToolStatus.OK, baseline_model=make_baseline_artifact()),
        ),
        (
            EvaluateFitInput,
            EvaluateFitInput(
                baseline_model_id="model-001",
                baseline_model=make_baseline_artifact(),
            ),
        ),
        (
            EvaluateFitOutput,
            EvaluateFitOutput(status=ToolStatus.OK, fit_result=make_goodness_of_fit()),
        ),
        (
            CalculateSavingsInput,
            CalculateSavingsInput(
                baseline_model_id="model-001",
                post_meter_series=make_meter_series(),
                post_weather_series=make_weather_series(),
                baseline_model=make_baseline_artifact(),
                rate_per_kwh=0.15,
                co2_factor_kg_per_kwh=0.4,
            ),
        ),
        (
            CalculateSavingsOutput,
            CalculateSavingsOutput(status=ToolStatus.OK, savings=make_savings_result()),
        ),
    ],
)
def test_json_round_trip(model_cls: type[object], instance: object) -> None:
    dumped = instance.model_dump_json()  # type: ignore[attr-defined]
    restored = model_cls.model_validate_json(dumped)  # type: ignore[attr-defined]
    assert restored == instance


def test_ashrae_g14_threshold_defaults() -> None:
    monthly = AshraeG14Thresholds.for_granularity(Granularity.MONTHLY)
    assert monthly.max_cv_rmse == 15.0
    assert monthly.max_abs_nmbe == 5.0
    assert monthly.metric_unit == "percent"

    daily = AshraeG14Thresholds.for_granularity(Granularity.DAILY)
    assert daily.max_cv_rmse == 25.0
    assert daily.max_abs_nmbe == 10.0
    assert daily.metric_unit == "percent"
