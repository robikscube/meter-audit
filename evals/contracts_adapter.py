"""Pluggable contract models and live MCP pipeline adapter for ``evals/``.

``evals/`` isolates its evaluation and grounding logic behind frozen Pydantic v2
mirror models and the ``MV2PipelineAdapter`` protocol. ``LiveMCPPipelineAdapter``
wires the harness directly to the live 5-tool MCP server (``modules/mcp_server/``)
and report builder (``modules/reporting/``) without duplicating any M&V math.
"""

from __future__ import annotations

import asyncio
import csv
import importlib.util
import json
import tempfile
from datetime import UTC, date, datetime, timedelta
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
    confidence_level: float | None = Field(default=None, gt=0.0, lt=1.0)
    rate_per_kwh: float | None = None
    co2_factor: float | None = None
    cost_saved: float | None = None
    co2_saved_kg: float | None = None
    monthly_comparison: tuple[MonthlyComparisonRow, ...] = ()


class NreChangePointData(_FrozenModel):
    """Output mirror for one detected V2 PELT NRE change point."""

    change_date: str
    mean_shift: float
    z_score: float
    severity: Literal["low", "moderate", "high"]


class NreDetectionData(_FrozenModel):
    """Output mirror for V2 MCP tool ``detect_nre``."""

    baseline_model_id: str
    method: str
    n_observations: int = Field(ge=0)
    nre_detected: bool
    change_points: tuple[NreChangePointData, ...] = ()
    diagnostic_summary: str


class ExploratoryTrendData(_FrozenModel):
    """Output mirror for V2 MCP tool ``build_exploratory_trend``."""

    payload_id: str
    site_id: str
    audit_status: str
    warning_banner: str
    export_certified_report_allowed: bool
    missing_month_bands: tuple[str, ...] = ()
    date_gap_count: int = Field(ge=0)
    remediation_summary: str
    raw_json_keys: tuple[str, ...] = ()


class ExecutiveReportData(_FrozenModel):
    """Output mirror for generated executive M&V report (Markdown and/or HTML)."""

    format: Literal["markdown", "html"] = "markdown"
    content: str
    baseline_model_id: str
    extra_grounded_values: tuple[float, ...] = ()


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

    def detect_nre(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        *,
        method: str = "pelt_l2",
    ) -> NreDetectionData: ...

    def build_exploratory_trend(
        self,
        file_path: Path,
        weather_series: WeatherSeriesData,
        *,
        column_hints: dict[str, str] | None = None,
    ) -> ExploratoryTrendData: ...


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


def _load_bundled_weather_from_csv(
    csv_path: Path,
    granularity: Literal["hourly", "daily", "monthly"],
    *,
    weather_series_id: str,
    latitude: float = 0.0,
    longitude: float = 0.0,
) -> Any:
    """Load real ``outdoor_temp_c`` observations stored in a prepared dataset CSV."""
    from contracts import Granularity, WeatherPoint, WeatherSeries, WeatherStationMetadata

    points: list[WeatherPoint] = []
    dates: list[date] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "outdoor_temp_c" not in reader.fieldnames:
            raise ValueError(f"CSV missing 'outdoor_temp_c' column: {csv_path}")
        date_col = next(
            (c for c in ("date", "month", "timestamp") if c in reader.fieldnames),
            reader.fieldnames[0],
        )
        for row in reader:
            raw_d = (row.get(date_col) or "").strip()
            if not raw_d:
                continue
            parsed = (
                date.fromisoformat(f"{raw_d}-01")
                if len(raw_d) == 7
                else date.fromisoformat(raw_d[:10])
            )
            raw_t = (row.get("outdoor_temp_c") or "").strip()
            temp_c: float | None = float(raw_t) if raw_t else None
            points.append(
                WeatherPoint(
                    timestamp=datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )
            dates.append(parsed)

    missing = sum(1 for p in points if p.temperature_c is None)
    return WeatherSeries(
        weather_series_id=weather_series_id,
        granularity=Granularity(granularity),
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id=f"DATASET-{csv_path.stem}",
            latitude=latitude,
            longitude=longitude,
            attribution=f"Observed outdoor_temp_c from prepared dataset {csv_path.name}",
        ),
        start_date=min(dates),
        end_date=max(dates) + timedelta(days=1),
        points=tuple(points),
        missing_temperature_count=missing,
        missing_temperature_pct=round((missing / len(points)) * 100.0, 4),
    )


class LiveMCPPipelineAdapter:
    """Concrete ``MV2PipelineAdapter`` wired to ``modules/mcp_server/`` & ``modules/reporting/``."""

    def __init__(
        self,
        *,
        artifact_dir: Path | None = None,
        report_dir: Path | None = None,
        prefer_bundled_weather: bool = True,
        cache_dir: Path | None = None,
    ) -> None:
        self._tmp_ctx = tempfile.TemporaryDirectory(prefix="meter_audit_evals_")
        tmp_path = Path(self._tmp_ctx.name)
        self.artifact_dir = artifact_dir if artifact_dir is not None else (tmp_path / "models")
        self.report_dir = report_dir if report_dir is not None else (tmp_path / "reports")
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.prefer_bundled_weather = prefer_bundled_weather
        self.cache_dir = cache_dir

        self._profiles_by_path: dict[str, Any] = {}
        self._weather_by_ref: dict[str, Any] = {}
        self._fit_by_model: dict[str, Any] = {}
        self._savings_by_model: dict[str, Any] = {}
        self._nre_by_model: dict[str, Any] = {}
        self._model_profile: dict[str, Any] = {}
        self._last_hints: dict[str, dict[str, str] | None] = {}

    def _call_mcp_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from mcp import Client

        from modules.mcp_server import create_mcp_server

        server = create_mcp_server(artifact_dir=self.artifact_dir)

        async def _invoke() -> dict[str, Any]:
            async with Client(server) as client:
                result = await client.call_tool(tool_name, arguments)
                if result.structured_content is None:
                    raise RuntimeError(f"MCP tool {tool_name!r} returned no structured_content.")
                return dict(result.structured_content)

        return asyncio.run(_invoke())

    def profile_meter_file(
        self,
        file_path: Path,
        column_hints: dict[str, str] | None = None,
    ) -> MeterProfileData:
        from contracts import ProfileMeterFileOutput

        mapped_hints: dict[str, str] | None = None
        if column_hints is not None:
            mapped_hints = dict(column_hints)
            if "usage" in mapped_hints and "value" not in mapped_hints:
                mapped_hints["value"] = mapped_hints.pop("usage")

        raw = self._call_mcp_tool(
            "profile_meter_file",
            {"file_path": str(file_path), "column_hints": mapped_hints},
        )
        out = ProfileMeterFileOutput.model_validate(raw)
        if out.profile is None:
            raise ValueError(out.error_message or f"profile_meter_file failed for {file_path}")

        self._profiles_by_path[str(file_path)] = out.profile
        self._last_hints[str(file_path)] = mapped_hints

        return MeterProfileData(
            file_path=out.profile.file_path,
            granularity=out.profile.granularity.value,
            date_start=out.profile.date_start.isoformat(),
            date_end=out.profile.date_end.isoformat(),
            row_count=out.profile.total_intervals,
            missing_interval_count=out.profile.missing_interval_count,
            outlier_timestamps=tuple(ts.isoformat() for ts in out.profile.outlier_timestamps),
            data_sufficiency_passed=out.profile.sufficiency.passed,
            warnings=out.profile.sufficiency.reasons,
        )

    def fetch_weather(
        self,
        location: str,
        start_date: str,
        end_date: str,
        granularity: Literal["hourly", "daily", "monthly"],
    ) -> WeatherSeriesData:
        from contracts import FetchWeatherOutput

        ref_id = f"w_{location}_{start_date}_{end_date}_{granularity}"
        if location.startswith("csv_weather:"):
            csv_path = Path(location.removeprefix("csv_weather:"))
            ws = _load_bundled_weather_from_csv(csv_path, granularity, weather_series_id=ref_id)
            self._weather_by_ref[ref_id] = ws
            return WeatherSeriesData(
                reference_id=ref_id,
                source=ws.station.station_id,
                granularity=granularity,
                start_date=ws.start_date.isoformat(),
                end_date=ws.end_date.isoformat(),
                missing_coverage_pct=ws.missing_temperature_pct,
            )
        if location == "rmv2_fixture":
            rmv2_root = (
                (self.cache_dir / "rmv2")
                if self.cache_dir is not None
                else Path("evals/datasets/cache/rmv2")
            )
            manifest_path = rmv2_root / "manifest.json"
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                rec = manifest["records"][0]
                pre_start = str(rec["pre"]["daily"]["start"])
                csv_path = Path(
                    str(
                        rec["pre"]["daily"]["path"]
                        if start_date == pre_start
                        else rec["post"]["daily"]["path"]
                    )
                )
            else:
                csv_path = rmv2_root / "daily_rmv2_1_pre.csv"
            ws = _load_bundled_weather_from_csv(csv_path, granularity, weather_series_id=ref_id)
            self._weather_by_ref[ref_id] = ws
            return WeatherSeriesData(
                reference_id=ref_id,
                source=ws.station.station_id,
                granularity=granularity,
                start_date=ws.start_date.isoformat(),
                end_date=ws.end_date.isoformat(),
                missing_coverage_pct=ws.missing_temperature_pct,
            )

        lat_str, lon_str = (part.strip() for part in location.split(",", maxsplit=1))
        end_plus_one = (date.fromisoformat(end_date) + timedelta(days=1)).isoformat()
        raw = self._call_mcp_tool(
            "fetch_weather",
            {
                "location": {"latitude": float(lat_str), "longitude": float(lon_str)},
                "start_date": start_date,
                "end_date": end_plus_one,
                "granularity": granularity,
            },
        )
        out = FetchWeatherOutput.model_validate(raw)
        if out.weather_series is None:
            raise RuntimeError(out.error_message or f"fetch_weather failed for {location}")
        self._weather_by_ref[ref_id] = out.weather_series
        return WeatherSeriesData(
            reference_id=ref_id,
            source=out.weather_series.station.provider,
            granularity=out.weather_series.granularity.value,
            start_date=out.weather_series.start_date.isoformat(),
            end_date=out.weather_series.end_date.isoformat(),
            missing_coverage_pct=out.weather_series.missing_temperature_pct,
        )

    def _get_or_profile(self, path: Path, hints: dict[str, str] | None = None) -> Any:
        key = str(path)
        if key in self._profiles_by_path and hints is None:
            return self._profiles_by_path[key]
        self.profile_meter_file(path, column_hints=hints)
        return self._profiles_by_path[key]

    def fit_baseline(
        self,
        meter_series_path: Path,
        weather_series: WeatherSeriesData,
        baseline_start: str,
        baseline_end: str,
        model_type: str,
    ) -> BaselineModelData:
        from contracts import FitBaselineOutput

        profile = self._get_or_profile(meter_series_path)
        meter = profile.normalized_series
        if meter is None:
            raise ValueError(f"No normalized_series available for {meter_series_path}")

        ws = self._weather_by_ref.get(weather_series.reference_id)
        if ws is None:
            if self.prefer_bundled_weather:
                ws = _load_bundled_weather_from_csv(
                    meter_series_path,
                    weather_series.granularity,
                    weather_series_id=weather_series.reference_id,
                )
            else:
                raise KeyError(f"WeatherSeries not cached for {weather_series.reference_id}")

        raw = self._call_mcp_tool(
            "fit_baseline",
            {
                "meter_series": json.loads(meter.model_dump_json()),
                "weather_series": json.loads(ws.model_dump_json()),
                "baseline_start": baseline_start,
                "baseline_end": baseline_end,
                "model_type": model_type,
            },
        )
        out = FitBaselineOutput.model_validate(raw)
        if out.baseline_model is None:
            raise RuntimeError(out.error_message or f"fit_baseline failed for {meter_series_path}")

        model_id = out.baseline_model.baseline_model_id
        self._model_profile[model_id] = profile
        return BaselineModelData(
            baseline_model_id=model_id,
            model_type=out.baseline_model.model_type.value,
            baseline_start=out.baseline_model.baseline_start.isoformat(),
            baseline_end=out.baseline_model.baseline_end.isoformat(),
            data_sufficiency_passed=out.baseline_model.training_sufficiency.passed,
            parameters=dict(out.baseline_model.parameters),
            warnings=out.baseline_model.training_sufficiency.reasons,
        )

    def evaluate_fit(self, baseline_model_id: str) -> GoodnessOfFitData:
        from contracts import EvaluateFitOutput

        raw = self._call_mcp_tool("evaluate_fit", {"baseline_model_id": baseline_model_id})
        out = EvaluateFitOutput.model_validate(raw)
        if out.fit_result is None:
            raise RuntimeError(out.error_message or f"evaluate_fit failed for {baseline_model_id}")

        self._fit_by_model[baseline_model_id] = out.fit_result
        return GoodnessOfFitData(
            baseline_model_id=out.fit_result.baseline_model_id,
            cv_rmse=out.fit_result.cv_rmse,
            nmbe=out.fit_result.nmbe,
            r_squared=out.fit_result.r_squared,
            passes_ashrae_g14=out.fit_result.passes_ashrae_g14,
            diagnostic_flags=out.fit_result.diagnostic_flags,
        )

    def calculate_savings(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        rate_per_kwh: float | None = None,
        co2_factor: float | None = None,
    ) -> SavingsData:
        from contracts import CalculateSavingsOutput

        pre_profile = self._model_profile.get(baseline_model_id)
        hints = self._last_hints.get(pre_profile.file_path) if pre_profile is not None else None
        post_profile = self._get_or_profile(post_meter_series_path, hints=hints)
        post_meter = post_profile.normalized_series
        if post_meter is None:
            raise ValueError(f"No normalized_series available for {post_meter_series_path}")

        ws = self._weather_by_ref.get(post_weather_series.reference_id)
        if ws is None:
            if self.prefer_bundled_weather:
                ws = _load_bundled_weather_from_csv(
                    post_meter_series_path,
                    post_weather_series.granularity,
                    weather_series_id=post_weather_series.reference_id,
                )
            else:
                raise KeyError(f"WeatherSeries not cached for {post_weather_series.reference_id}")

        raw = self._call_mcp_tool(
            "calculate_savings",
            {
                "baseline_model_id": baseline_model_id,
                "post_meter_series": json.loads(post_meter.model_dump_json()),
                "post_weather_series": json.loads(ws.model_dump_json()),
                "rate_per_kwh": rate_per_kwh,
                "co2_factor_kg_per_kwh": co2_factor,
            },
        )
        out = CalculateSavingsOutput.model_validate(raw)
        if out.savings is None:
            raise RuntimeError(
                out.error_message or f"calculate_savings failed for {baseline_model_id}"
            )

        self._savings_by_model[baseline_model_id] = out.savings
        return SavingsData(
            baseline_model_id=out.savings.baseline_model_id,
            counterfactual_kwh=out.savings.counterfactual_kwh,
            actual_kwh=out.savings.actual_kwh,
            avoided_kwh=out.savings.avoided_kwh,
            savings_pct=out.savings.savings_pct,
            uncertainty_pct=out.savings.uncertainty_pct,
            confidence_level=out.savings.confidence_level,
            rate_per_kwh=out.savings.rate_per_kwh,
            co2_factor=out.savings.co2_factor_kg_per_kwh,
            cost_saved=out.savings.cost_saved,
            co2_saved_kg=out.savings.co2_saved_kg,
            monthly_comparison=tuple(
                MonthlyComparisonRow(
                    month=row.period_start.isoformat()[:7],
                    counterfactual_kwh=row.counterfactual_kwh,
                    actual_kwh=row.actual_kwh,
                    avoided_kwh=row.avoided_kwh,
                )
                for row in out.savings.monthly_comparison
            ),
        )

    def generate_report(
        self,
        fit_result: GoodnessOfFitData,
        savings_result: SavingsData,
        metadata: dict[str, Any] | None = None,
    ) -> ExecutiveReportData:
        from modules.reporting import build_executive_report

        mid = fit_result.baseline_model_id
        profile = self._model_profile[mid]
        fit = self._fit_by_model[mid]
        savings = self._savings_by_model[mid]
        nre = self._nre_by_model.get(mid)
        site_id = str(
            (metadata or {}).get("unit_id")
            or (metadata or {}).get("building_id")
            or (metadata or {}).get("meter_id")
            or profile.normalized_series.site_id
        )
        report_id = f"eval_{mid}"
        payload = build_executive_report(
            report_id=report_id,
            site_id=site_id,
            meter_profile=profile,
            goodness_of_fit=fit,
            savings=savings,
            output_dir=self.report_dir,
            nre_result=nre,
            strict=True,
        )
        extra_values: list[float] = [
            float(fit.n_observations),
            float(fit.thresholds.max_cv_rmse),
            float(fit.thresholds.max_abs_nmbe),
            float(profile.total_intervals),
            float(profile.missing_interval_count),
            float(len(profile.outlier_timestamps)),
            float(profile.sufficiency.min_required_days),
            float(profile.sufficiency.observed_days),
            float(profile.sufficiency.missing_interval_count),
            float(profile.sufficiency.missing_interval_pct),
        ]
        if nre is not None:
            extra_values.extend(
                [
                    float(nre.n_observations),
                    float(nre.penalty_value),
                    float(nre.min_segment_size),
                    float(len(nre.change_points)),
                ]
            )
            for cp in nre.change_points:
                for val in (
                    float(cp.mean_shift),
                    abs(float(cp.mean_shift)),
                    float(cp.z_score),
                    float(cp.pre_mean_residual),
                    float(cp.post_mean_residual),
                ):
                    extra_values.extend([val, round(val, 2), round(val, 4)])
            if nre.filtered_nre_summary is not None:
                fnre = nre.filtered_nre_summary
                extra_values.extend(
                    [
                        float(fnre.raw_pelt_break_count),
                        float(fnre.filtered_break_count),
                        float(fnre.suppressed_break_count),
                        float(fnre.slope_threshold),
                        float(fnre.min_segment_days),
                        float(fnre.proximity_k),
                    ]
                )
        for opt_fit in (fit.cv_rmse_autocorr, fit.n_prime):
            if opt_fit is not None:
                val = float(opt_fit)
                extra_values.extend([val, round(val, 2), round(val, 4)])
        if fit.program_verdict is not None:
            for gate in fit.program_verdict.gates:
                for opt_g in (gate.observed_value, gate.threshold_value):
                    if opt_g is not None:
                        val = float(opt_g)
                        extra_values.extend([val, round(val, 2), round(val, 4)])
        if fit.mds_triage is not None:
            mds = fit.mds_triage
            for mds_val in (
                mds.confidence_level * 100.0,
                mds.fsu_ceiling_pct,
                mds.t_statistic,
                float(mds.n_baseline),
                mds.n_prime_raw,
                mds.n_prime_effective,
                float(mds.m_reporting),
                float(mds.num_model_params),
                mds.lag1_autocorr,
                mds.cv_rmse_pct,
                mds.cv_rmse_autocorr_pct,
                mds.mds_pct,
                mds.mds_mwh_per_year,
                mds.target_savings_pct,
                mds.program_cliff_pct,
                mds.upgrade_to_daily_mds_pct,
                mds.upgrade_assumed_rho,
                mds.daily_aggregated_cv_rmse_pct,
                mds.daily_aggregated_mds_pct,
            ):
                if mds_val is not None:
                    val = float(mds_val)
                    extra_values.extend([val, round(val, 2), round(val, 4)])
        if fit.thresholds.min_r_squared is not None:
            extra_values.append(float(fit.thresholds.min_r_squared))
        for record in profile.audit_trail:
            extra_values.append(float(record.affected_rows))
            if record.conversion_factor is not None:
                extra_values.append(float(record.conversion_factor))
        for row in savings.monthly_comparison:
            if row.avg_temperature_c is not None:
                extra_values.append(float(row.avg_temperature_c))
        return ExecutiveReportData(
            format="markdown",
            content=payload.markdown_report,
            baseline_model_id=mid,
            extra_grounded_values=tuple(extra_values),
        )

    def detect_nre(
        self,
        baseline_model_id: str,
        post_meter_series_path: Path,
        post_weather_series: WeatherSeriesData,
        *,
        method: str = "pelt_l2",
    ) -> NreDetectionData:
        from contracts import DetectNreOutput

        pre_profile = self._model_profile.get(baseline_model_id)
        hints = self._last_hints.get(pre_profile.file_path) if pre_profile is not None else None
        post_profile = self._get_or_profile(post_meter_series_path, hints=hints)
        post_meter = post_profile.normalized_series
        if post_meter is None:
            raise ValueError(f"No normalized_series available for {post_meter_series_path}")

        ws = self._weather_by_ref.get(post_weather_series.reference_id)
        if ws is None:
            if self.prefer_bundled_weather:
                ws = _load_bundled_weather_from_csv(
                    post_meter_series_path,
                    post_weather_series.granularity,
                    weather_series_id=post_weather_series.reference_id,
                )
            else:
                raise KeyError(f"WeatherSeries not cached for {post_weather_series.reference_id}")

        raw = self._call_mcp_tool(
            "detect_nre",
            {
                "baseline_model_id": baseline_model_id,
                "post_meter_series": json.loads(post_meter.model_dump_json()),
                "post_weather_series": json.loads(ws.model_dump_json()),
                "method": method,
            },
        )
        out = DetectNreOutput.model_validate(raw)
        if out.nre_result is None:
            raise RuntimeError(out.error_message or f"detect_nre failed for {baseline_model_id}")

        self._nre_by_model[baseline_model_id] = out.nre_result
        return NreDetectionData(
            baseline_model_id=out.nre_result.baseline_model_id,
            method=out.nre_result.method,
            n_observations=out.nre_result.n_observations,
            nre_detected=out.nre_result.nre_detected,
            change_points=tuple(
                NreChangePointData(
                    change_date=cp.change_date.isoformat(),
                    mean_shift=cp.mean_shift,
                    z_score=cp.z_score,
                    severity=cp.severity,
                )
                for cp in out.nre_result.change_points
            ),
            diagnostic_summary=out.nre_result.diagnostic_summary,
        )

    def build_exploratory_trend(
        self,
        file_path: Path,
        weather_series: WeatherSeriesData,
        *,
        column_hints: dict[str, str] | None = None,
    ) -> ExploratoryTrendData:
        from contracts import ExploratoryTrendPayload

        profile = self._get_or_profile(file_path, hints=column_hints)
        ws = self._weather_by_ref.get(weather_series.reference_id)
        safe_id = (
            "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in file_path.stem).strip("-")
            or "partial"
        )
        site_id = (
            profile.normalized_series.site_id if profile.normalized_series is not None else safe_id
        )
        raw = self._call_mcp_tool(
            "build_exploratory_trend",
            {
                "payload_id": f"exp-{safe_id}",
                "site_id": site_id,
                "meter_profile": json.loads(profile.model_dump_json()),
                "weather_series": json.loads(ws.model_dump_json()) if ws is not None else None,
            },
        )
        payload = ExploratoryTrendPayload.model_validate(raw)
        raw_dict = json.loads(payload.model_dump_json())
        return ExploratoryTrendData(
            payload_id=payload.payload_id,
            site_id=payload.site_id,
            audit_status=payload.audit_status,
            warning_banner=payload.warning_banner,
            export_certified_report_allowed=payload.export_certified_report_allowed,
            missing_month_bands=payload.missing_month_bands,
            date_gap_count=len(payload.date_gaps),
            remediation_summary=payload.remediation_summary,
            raw_json_keys=tuple(sorted(raw_dict.keys())),
        )


def load_live_pipeline_adapter(*, cache_dir: Path | None = None) -> MV2PipelineAdapter:
    """Resolve the live MCP-backed pipeline adapter."""
    missing = missing_live_modules()
    if missing:
        raise PipelineNotAvailableError(
            "Live M&V 2.0 pipeline modules are not yet available in this workspace: "
            f"{', '.join(missing)}. Pass an explicit MV2PipelineAdapter instance or "
            "retry once contracts/ and modules/* are merged."
        )
    return LiveMCPPipelineAdapter(cache_dir=cache_dir)
