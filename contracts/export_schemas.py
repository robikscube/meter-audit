"""Deterministic Draft 2020-12 JSON Schema exporter for all frozen contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

from pydantic import BaseModel

from contracts.meter import MeterProfile, MeterSeries
from contracts.mv import (
    BaselineModelArtifact,
    GoodnessOfFitResult,
    NreDetectionResult,
    SavingsResult,
)
from contracts.reporting import ExecutiveReportPayload, ExploratoryTrendPayload
from contracts.tariffs import GridEmissionFactor, TariffSchedule
from contracts.tools import (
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
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
)
from contracts.weather import WeatherSeries

SCHEMA_DIR: Final[Path] = Path(__file__).resolve().parent / "schemas"

SCHEMA_MODELS: Final[dict[str, type[BaseModel]]] = {
    "meter_series": MeterSeries,
    "meter_profile": MeterProfile,
    "weather_series": WeatherSeries,
    "baseline_model_artifact": BaselineModelArtifact,
    "goodness_of_fit_result": GoodnessOfFitResult,
    "savings_result": SavingsResult,
    "executive_report_payload": ExecutiveReportPayload,
    "profile_meter_file_input": ProfileMeterFileInput,
    "profile_meter_file_output": ProfileMeterFileOutput,
    "fetch_weather_input": FetchWeatherInput,
    "fetch_weather_output": FetchWeatherOutput,
    "fit_baseline_input": FitBaselineInput,
    "fit_baseline_output": FitBaselineOutput,
    "evaluate_fit_input": EvaluateFitInput,
    "evaluate_fit_output": EvaluateFitOutput,
    "calculate_savings_input": CalculateSavingsInput,
    "calculate_savings_output": CalculateSavingsOutput,
    "exploratory_trend_payload": ExploratoryTrendPayload,
    "nre_detection_result": NreDetectionResult,
    "detect_nre_input": DetectNreInput,
    "detect_nre_output": DetectNreOutput,
    "tariff_schedule": TariffSchedule,
    "grid_emission_factor": GridEmissionFactor,
}


def render_schema_json(model: type[BaseModel]) -> str:
    """Render a deterministic JSON Schema string for the given Pydantic model."""
    schema = model.model_json_schema()
    return json.dumps(schema, sort_keys=True, indent=2) + "\n"


def export_all_schemas(output_dir: Path = SCHEMA_DIR) -> list[Path]:
    """Write all frozen Draft 2020-12 JSON Schema files to `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, model in SCHEMA_MODELS.items():
        path = output_dir / f"{name}.schema.json"
        content = render_schema_json(model)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written.append(path)
    return written


if __name__ == "__main__":
    paths = export_all_schemas()
    print(f"Exported {len(paths)} JSON Schemas to {SCHEMA_DIR}")
