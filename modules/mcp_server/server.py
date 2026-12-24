"""Thin stateless MCP server exposing the 5 V1 meter-audit tools.

Zero business logic, zero M&V math, zero ingestion parsing, and zero weather
fetching live inside these handlers. Every call validates against frozen
``contracts/`` schemas and delegates directly to the owning module.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Final

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from contracts import (
    BaselineModelArtifact,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    EvaluateFitInput,
    EvaluateFitOutput,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    Granularity,
    LocationQuery,
    MeterSeries,
    ModelType,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ToolStatus,
    WeatherSeries,
)
from modules.ingestion import profile_meter_file_tool
from modules.mv_engine import (
    calculate_savings as mv_calculate_savings,
)
from modules.mv_engine import (
    evaluate_fit as mv_evaluate_fit,
)
from modules.mv_engine import (
    fit_baseline as mv_fit_baseline,
)
from modules.mv_engine import (
    save_baseline_artifact,
)
from modules.weather.service import fetch_weather as weather_fetch_weather

DEFAULT_ARTIFACT_DIR: Final[Path] = Path("artifacts") / "baseline_models"


def _resolve_artifact_path(artifact_dir: Path | None, baseline_model_id: str) -> str | None:
    if artifact_dir is None:
        return None
    if not baseline_model_id or any(sep in baseline_model_id for sep in ("/", "\\", "..")):
        return None
    base = artifact_dir.resolve()
    candidate = (base / f"{baseline_model_id}.json").resolve()
    if candidate.parent != base:
        return None
    return str(candidate)


def create_mcp_server(
    *,
    name: str = "meter-audit",
    artifact_dir: Path | None = None,
) -> MCPServer:
    """Build a stateless ``MCPServer`` exposing the 5 V1 tools bound to ``contracts/``."""
    server = MCPServer(
        name=name,
        description=(
            "Deterministic Automated M&V 2.0 (OpenDSM) MCP server for retrofit "
            "savings verification. Zero business logic inside protocol handlers."
        ),
    )

    @server.tool()
    def profile_meter_file(
        file_path: str,
        column_hints: dict[str, str] | None = None,
    ) -> ProfileMeterFileOutput:
        """Inspect and normalize raw CSV/Excel utility meter data before modeling."""
        try:
            request = ProfileMeterFileInput(file_path=file_path, column_hints=column_hints)
        except ValidationError as exc:
            return ProfileMeterFileOutput(
                status=ToolStatus.VALIDATION_ERROR,
                profile=None,
                error_message=str(exc),
            )
        return profile_meter_file_tool(request)

    @server.tool()
    def fetch_weather(
        location: LocationQuery,
        start_date: date,
        end_date: date,
        granularity: Granularity,
    ) -> FetchWeatherOutput:
        """Retrieve historical outdoor air temperature aligned to the meter period."""
        try:
            request = FetchWeatherInput(
                location=location,
                start_date=start_date,
                end_date=end_date,
                granularity=granularity,
            )
        except ValidationError as exc:
            return FetchWeatherOutput(
                status=ToolStatus.VALIDATION_ERROR,
                weather_series=None,
                error_message=str(exc),
            )
        return weather_fetch_weather(request)

    @server.tool()
    def fit_baseline(
        meter_series: MeterSeries,
        weather_series: WeatherSeries,
        baseline_start: date,
        baseline_end: date,
        model_type: ModelType,
    ) -> FitBaselineOutput:
        """Train a weather-normalized pre-retrofit baseline model using OpenDSM."""
        try:
            request = FitBaselineInput(
                meter_series=meter_series,
                weather_series=weather_series,
                baseline_start=baseline_start,
                baseline_end=baseline_end,
                model_type=model_type,
            )
        except ValidationError as exc:
            return FitBaselineOutput(
                status=ToolStatus.VALIDATION_ERROR,
                baseline_model=None,
                error_message=str(exc),
            )

        output = mv_fit_baseline(request)
        if (
            artifact_dir is not None
            and output.status == ToolStatus.OK
            and output.baseline_model is not None
        ):
            target = artifact_dir.resolve() / f"{output.baseline_model.baseline_model_id}.json"
            save_baseline_artifact(output.baseline_model, target)
        return output

    @server.tool()
    def evaluate_fit(
        baseline_model_id: str,
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_path: str | None = None,
    ) -> EvaluateFitOutput:
        """Evaluate whether a fitted baseline model meets ASHRAE Guideline 14 thresholds."""
        resolved_path = baseline_model_path
        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = EvaluateFitInput(
                baseline_model_id=baseline_model_id,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
            )
        except ValidationError as exc:
            return EvaluateFitOutput(
                status=ToolStatus.VALIDATION_ERROR,
                fit_result=None,
                error_message=str(exc),
            )
        return mv_evaluate_fit(request)

    @server.tool()
    def calculate_savings(
        baseline_model_id: str,
        post_meter_series: MeterSeries,
        post_weather_series: WeatherSeries,
        baseline_model: BaselineModelArtifact | None = None,
        baseline_model_path: str | None = None,
        rate_per_kwh: float | None = None,
        co2_factor_kg_per_kwh: float | None = None,
    ) -> CalculateSavingsOutput:
        """Compute counterfactual energy use and weather-normalized savings via OpenDSM."""
        resolved_path = baseline_model_path
        if baseline_model is None and resolved_path is None:
            resolved_path = _resolve_artifact_path(artifact_dir, baseline_model_id)

        try:
            request = CalculateSavingsInput(
                baseline_model_id=baseline_model_id,
                post_meter_series=post_meter_series,
                post_weather_series=post_weather_series,
                baseline_model=baseline_model,
                baseline_model_path=resolved_path,
                rate_per_kwh=rate_per_kwh,
                co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
            )
        except ValidationError as exc:
            return CalculateSavingsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                savings=None,
                error_message=str(exc),
            )
        return mv_calculate_savings(request)

    return server
