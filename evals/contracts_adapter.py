"""Pluggable contract models and pipeline adapter protocol for ``evals/``.

Because ``contracts/`` and ``modules/*`` are owned by sibling agents and may not yet
be present on disk, ``evals/`` isolates itself behind these frozen Pydantic v2 models
matching the V1 MCP tool outputs specified in ``prd.md`` Section 5. When ``contracts/``
and ``modules/*`` land, wire a thin concrete adapter implementing
``MV2PipelineAdapter`` without changing any evaluation or grounding logic.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class MeterProfileData(_FrozenModel):
    """Output mirror for ``profile_meter_file``."""

    file_path: str
    granularity: Literal["hourly", "daily", "monthly"]
    date_start: str
    date_end: str
    row_count: int = Field(ge=0)
    missing_interval_count: int = Field(ge=0)
    outlier_timestamps: tuple[str, ...] = ()
    data_sufficiency_passed: bool
    warnings: tuple[str, ...] = ()


class WeatherSeriesData(_FrozenModel):
    """Output mirror for ``fetch_weather``."""

    reference_id: str
    source: str
    granularity: Literal["hourly", "daily", "monthly"]
    start_date: str
    end_date: str
    missing_coverage_pct: float = Field(ge=0.0, le=100.0)


class BaselineModelData(_FrozenModel):
    """Output mirror for ``fit_baseline``."""

    baseline_model_id: str
    model_type: str
    baseline_start: str
    baseline_end: str
    data_sufficiency_passed: bool
    parameters: dict[str, Any] = Field(default_factory=dict)
    warnings: tuple[str, ...] = ()


class GoodnessOfFitData(_FrozenModel):
    """Output mirror for ``evaluate_fit``."""

    baseline_model_id: str
    cv_rmse: float
    nmbe: float
    r_squared: float
    passes_ashrae_g14: bool
    diagnostic_flags: tuple[str, ...] = ()


class MonthlyComparisonRow(_FrozenModel):
    """One monthly comparison record in ``calculate_savings``."""

    month: str
    counterfactual_kwh: float
    actual_kwh: float
    avoided_kwh: float


class SavingsData(_FrozenModel):
    """Output mirror for ``calculate_savings``."""

    baseline_model_id: str
    counterfactual_kwh: float
    actual_kwh: float
    avoided_kwh: float
    savings_pct: float
    uncertainty_pct: float = Field(ge=0.0)
    rate_per_kwh: float | None = None
    co2_factor: float | None = None
    cost_saved: float | None = None
    co2_saved_kg: float | None = None
    monthly_comparison: tuple[MonthlyComparisonRow, ...] = ()


class ExecutiveReportData(_FrozenModel):
    """Output mirror for generated executive M&V report (Markdown and/or HTML)."""

    format: Literal["markdown", "html"] = "markdown"
    content: str
    baseline_model_id: str


@runtime_checkable
class MV2PipelineAdapter(Protocol):
    """Protocol implemented by live MCP/module adapters and deterministic test stubs."""

    def profile_meter_file(
        self,
        file_path: Path,
        column_hints: dict[str, str] | None = None,
    ) -> MeterProfileData: ...

    def fetch_weather(
        self,
        location: str,
        start_date: str,
        end_date: str,
        granularity: Literal["hourly", "daily", "monthly"],
    ) -> WeatherSeriesData: ...

    def fit_baseline(
        self,
        meter_series_path: Path,
        weather_series: WeatherSeriesData,
        baseline_start: str,
        baseline_end: str,
        model_type: str,
    ) -> BaselineModelData: ...

    def evaluate_fit(self, baseline_model_id: str) -> GoodnessOfFitData: ...

    def calculate_savings(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        rate_per_kwh: float | None = None,
        co2_factor: float | None = None,
    ) -> SavingsData: ...

    def generate_report(
        self,
        fit_result: GoodnessOfFitData,
        savings_result: SavingsData,
        metadata: dict[str, Any] | None = None,
    ) -> ExecutiveReportData: ...


class PipelineNotAvailableError(RuntimeError):
    """Raised when live ``contracts/`` or ``modules/*`` packages are not yet present."""


def missing_live_modules() -> list[str]:
    """Return missing repository module names needed for live end-to-end evals."""
    required = ("contracts", "modules.mcp_server", "modules.mv_engine", "modules.reporting")
    missing: list[str] = []
    for mod in required:
        try:
            spec = importlib.util.find_spec(mod)
        except ModuleNotFoundError:
            spec = None
        if spec is None:
            missing.append(mod)
    return missing


def load_live_pipeline_adapter() -> MV2PipelineAdapter:
    """Resolve the live MCP-backed pipeline adapter once sibling modules land."""
    missing = missing_live_modules()
    if missing:
        raise PipelineNotAvailableError(
            "Live M&V 2.0 pipeline modules are not yet available in this workspace: "
            f"{', '.join(missing)}. Pass an explicit MV2PipelineAdapter instance or "
            "retry once contracts/ and modules/* are merged."
        )
    raise PipelineNotAvailableError(
        "Live modules were detected, but evals/contracts_adapter.py concrete binding "
        "has not yet been wired to the finalized contracts/ and modules/mcp_server/ API."
    )
