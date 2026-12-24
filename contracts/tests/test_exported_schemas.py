"""Verify exported Draft 2020-12 JSON Schemas stay locked to Pydantic models."""

from __future__ import annotations

import json
from datetime import date

import jsonschema  # type: ignore[import-untyped]
import pytest

from contracts import (
    CalculateSavingsInput,
    CalculateSavingsOutput,
    DetectNreInput,
    DetectNreOutput,
    EvaluateFitInput,
    EvaluateFitOutput,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    Granularity,
    ModelType,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ToolStatus,
)
from contracts.export_schemas import SCHEMA_DIR, SCHEMA_MODELS, render_schema_json
from contracts.tests.factories import (
    make_baseline_artifact,
    make_executive_report,
    make_exploratory_trend_payload,
    make_goodness_of_fit,
    make_grid_emission_factor,
    make_location_query,
    make_meter_profile,
    make_meter_series,
    make_nre_detection_result,
    make_savings_result,
    make_tariff_schedule,
    make_weather_series,
)

EXPECTED_SAMPLE_INSTANCES: dict[str, object] = {
    "meter_series": make_meter_series(),
    "meter_profile": make_meter_profile(),
    "weather_series": make_weather_series(),
    "baseline_model_artifact": make_baseline_artifact(),
    "goodness_of_fit_result": make_goodness_of_fit(),
    "savings_result": make_savings_result(),
    "executive_report_payload": make_executive_report(),
    "profile_meter_file_input": ProfileMeterFileInput(file_path="data/meter.csv"),
    "profile_meter_file_output": ProfileMeterFileOutput(
        status=ToolStatus.OK, profile=make_meter_profile()
    ),
    "fetch_weather_input": FetchWeatherInput(
        location=make_location_query(),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        granularity=Granularity.MONTHLY,
    ),
    "fetch_weather_output": FetchWeatherOutput(
        status=ToolStatus.OK, weather_series=make_weather_series()
    ),
    "fit_baseline_input": FitBaselineInput(
        meter_series=make_meter_series(),
        weather_series=make_weather_series(),
        baseline_start=date(2024, 1, 1),
        baseline_end=date(2024, 3, 1),
        model_type=ModelType.CALTRACK_BILLING,
    ),
    "fit_baseline_output": FitBaselineOutput(
        status=ToolStatus.OK, baseline_model=make_baseline_artifact()
    ),
    "evaluate_fit_input": EvaluateFitInput(baseline_model_id="model-001"),
    "evaluate_fit_output": EvaluateFitOutput(
        status=ToolStatus.OK, fit_result=make_goodness_of_fit()
    ),
    "calculate_savings_input": CalculateSavingsInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(),
        post_weather_series=make_weather_series(),
    ),
    "calculate_savings_output": CalculateSavingsOutput(
        status=ToolStatus.OK, savings=make_savings_result()
    ),
    "exploratory_trend_payload": make_exploratory_trend_payload(),
    "nre_detection_result": make_nre_detection_result(),
    "detect_nre_input": DetectNreInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(granularity=Granularity.DAILY),
        post_weather_series=make_weather_series(granularity=Granularity.DAILY),
    ),
    "detect_nre_output": DetectNreOutput(
        status=ToolStatus.OK, nre_result=make_nre_detection_result()
    ),
    "tariff_schedule": make_tariff_schedule(),
    "grid_emission_factor": make_grid_emission_factor(),
}


def test_all_expected_schema_files_exist() -> None:
    expected = {f"{name}.schema.json" for name in SCHEMA_MODELS}
    actual = {path.name for path in SCHEMA_DIR.glob("*.schema.json")}
    assert actual == expected
    assert len(SCHEMA_MODELS) == 23


@pytest.mark.parametrize("name", sorted(SCHEMA_MODELS))
def test_exported_schema_matches_live_model_and_validates_sample(name: str) -> None:
    schema_path = SCHEMA_DIR / f"{name}.schema.json"
    exported_text = schema_path.read_text(encoding="utf-8")
    live_text = render_schema_json(SCHEMA_MODELS[name])
    assert exported_text == live_text, f"Schema drift detected for {name}; re-run export_schemas."

    schema = json.loads(exported_text)
    jsonschema.Draft202012Validator.check_schema(schema)

    sample = EXPECTED_SAMPLE_INSTANCES[name]
    payload = json.loads(sample.model_dump_json())  # type: ignore[attr-defined]
    jsonschema.validate(instance=payload, schema=schema)
