"""MCP-only workflow orchestrator for the meter-audit demo CLI and web UI.

Dependency rule: imports strictly from ``contracts/``, ``modules/mcp_server/``,
guarded public exports from ``modules/reporting/`` and ``modules/mv_engine/``
(no private sibling imports, zero custom M&V math), ``mcp``, and Python stdlib.
"""

from __future__ import annotations

import csv
import importlib
import inspect
import json
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from mcp import Client
from pydantic import BaseModel, ConfigDict

import modules.mv_engine as mv_engine
from contracts import (
    AuditComparisonPayload,
    BaselineModelArtifact,
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsOutput,
    CompareRetrofitPeriodsInput,
    CompareRetrofitPeriodsOutput,
    ComparisonAlignmentMode,
    DetectNreOutput,
    DualFuelAccountResult,
    EmissionFactorBasis,
    EnergyTempPoint,
    EvaluateFitOutput,
    ExploratoryTrendPayload,
    FetchWeatherOutput,
    FitBaselineOutput,
    GoodnessOfFitResult,
    Granularity,
    LocaleCode,
    LocationQuery,
    ManualNraEntry,
    MeterProfile,
    MeterSeries,
    ModelType,
    NreDetectionResult,
    PeriodWeatherSummary,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    ReportBrandingConfig,
    SavingsResult,
    SlopeBreakDiagnostic,
    TariffSchedule,
    ToolStatus,
    WeatherComparisonSummary,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mcp_server import create_mcp_server
from modules.reporting import build_exploratory_trend_payload

UiFuelMode = Literal["electricity", "natural_gas", "dual_fuel"]


class ToolTraceEntry(BaseModel):
    """Single logged MCP tool invocation shown in the demo UI audit panel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str
    status: str
    detail: str


class DemoRunResult(BaseModel):
    """Deterministic bundle returned verbatim from the MCP pipeline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    label: str
    weather_source: str
    error_message: str | None = None
    audit_ready: bool = True
    locale: LocaleCode = "en"
    fuel_type: UiFuelMode = "electricity"
    branding: ReportBrandingConfig | None = None
    pre_profile: MeterProfile | None = None
    post_profile: MeterProfile | None = None
    baseline_model_id: str | None = None
    baseline_model: BaselineModelArtifact | None = None
    weather_series_pre: WeatherSeries | None = None
    weather_series_post: WeatherSeries | None = None
    goodness_of_fit: GoodnessOfFitResult | None = None
    savings: SavingsResult | None = None
    nre_result: NreDetectionResult | None = None
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None
    manual_nra_entries: tuple[ManualNraEntry, ...] = ()
    dual_fuel_summary: DualFuelAccountResult | None = None
    exploratory_trend: ExploratoryTrendPayload | None = None
    audit_comparison: AuditComparisonPayload | None = None
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day"
    tool_trace: tuple[ToolTraceEntry, ...] = ()


def get_available_canadian_tariff_templates() -> list[str]:
    """Return Canadian tariff template IDs exposed by ``modules.mv_engine`` (if merged)."""
    fn = getattr(mv_engine, "list_canadian_tariff_templates", None)
    if not callable(fn):
        return []
    result = fn()
    return [str(item) for item in result]


def resolve_tariff_template(template_id: str | None) -> TariffSchedule | None:
    """Resolve a Canadian tariff template ID via ``modules.mv_engine`` when available."""
    if not template_id:
        return None
    fn = getattr(mv_engine, "get_canadian_tariff_template", None)
    if not callable(fn):
        raise ValueError(
            f"Tariff template {template_id!r} is unavailable in this runtime "
            "(modules.mv_engine.get_canadian_tariff_template not loaded)."
        )
    schedule = fn(template_id)
    if not isinstance(schedule, TariffSchedule):
        return TariffSchedule.model_validate(schedule)
    return schedule


def _get_dual_fuel_helper() -> (
    Callable[[CalculateDualFuelSavingsInput], CalculateDualFuelSavingsOutput] | None
):
    fn = getattr(mv_engine, "calculate_dual_fuel_savings", None)
    if callable(fn):
        return cast(
            Callable[[CalculateDualFuelSavingsInput], CalculateDualFuelSavingsOutput],
            fn,
        )
    return None


def _try_compute_weather_comparison(
    pre_weather: WeatherSeries | None,
    post_weather: WeatherSeries | None,
) -> tuple[
    PeriodWeatherSummary | None,
    PeriodWeatherSummary | None,
    WeatherComparisonSummary | None,
]:
    """Lazily delegate weather summary/comparison to ``modules.weather`` (zero local HDD math)."""
    if pre_weather is None and post_weather is None:
        return None, None, None
    try:
        weather_mod = importlib.import_module("modules.weather")
    except ImportError:
        return None, None, None
    summarize_fn = getattr(weather_mod, "summarize_weather_period", None)
    compare_fn = getattr(weather_mod, "compare_weather_periods", None)
    if not callable(summarize_fn):
        return None, None, None
    pre_sum = summarize_fn(pre_weather) if pre_weather is not None else None
    post_sum = summarize_fn(post_weather) if post_weather is not None else None
    cmp_sum = (
        compare_fn(pre_weather, post_weather)
        if pre_weather is not None and post_weather is not None and callable(compare_fn)
        else None
    )
    return pre_sum, post_sum, cmp_sum


def _try_predict_counterfactual_points(
    baseline_model: BaselineModelArtifact,
    post_series: MeterSeries,
    post_weather: WeatherSeries,
) -> tuple[EnergyTempPoint, ...]:
    """Lazily delegate counterfactual scatter prediction to ``modules.mv_engine``."""
    fn = getattr(mv_engine, "predict_counterfactual_points", None)
    if not callable(fn):
        return ()
    result = fn(baseline_model, post_series, post_weather)
    return tuple(result)


def _try_build_audit_comparison(
    *,
    comparison_id: str,
    site_id: str,
    baseline_profile: MeterProfile,
    reporting_profile: MeterProfile,
    pre_weather: WeatherSeries,
    post_weather: WeatherSeries,
    baseline_model: BaselineModelArtifact,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    post_series: MeterSeries,
    nre_result: NreDetectionResult | None,
    alignment_mode: ComparisonAlignmentMode,
) -> AuditComparisonPayload | None:
    """Lazily assemble ``AuditComparisonPayload`` via sibling v2.2 helpers when available."""
    try:
        reporting_mod = importlib.import_module("modules.reporting")
    except ImportError:
        return None
    build_fn = getattr(reporting_mod, "build_audit_comparison_payload", None)
    if not callable(build_fn):
        return None
    pre_sum, post_sum, weather_cmp = _try_compute_weather_comparison(pre_weather, post_weather)
    if pre_sum is None or post_sum is None or weather_cmp is None:
        return None
    post_points = _try_predict_counterfactual_points(baseline_model, post_series, post_weather)
    payload = build_fn(
        comparison_id=comparison_id,
        site_id=site_id,
        baseline_profile=baseline_profile,
        reporting_profile=reporting_profile,
        pre_weather_summary=pre_sum,
        post_weather_summary=post_sum,
        weather_comparison=weather_cmp,
        goodness_of_fit=goodness_of_fit,
        savings=savings,
        pre_weather_series=pre_weather,
        post_energy_temp_points=post_points,
        nre_result=nre_result,
        alignment_mode=alignment_mode,
    )
    return cast(AuditComparisonPayload, payload)


def _build_exploratory_payload(
    *,
    payload_id: str,
    site_id: str,
    pre_profile: MeterProfile,
    pre_weather: WeatherSeries | None,
    post_profile: MeterProfile | None,
    post_weather: WeatherSeries | None,
    alignment_mode: ComparisonAlignmentMode,
) -> ExploratoryTrendPayload:
    """Build single- or dual-period ``ExploratoryTrendPayload`` via ``modules.reporting``."""
    kwargs: dict[str, Any] = {
        "payload_id": payload_id,
        "site_id": site_id,
        "meter_profile": pre_profile,
        "weather_series": pre_weather,
        "include_chart": False,
    }
    accepted = set(inspect.signature(build_exploratory_trend_payload).parameters)
    if "post_meter_profile" in accepted and post_profile is not None:
        pre_sum, post_sum, weather_cmp = _try_compute_weather_comparison(pre_weather, post_weather)
        kwargs["post_meter_profile"] = post_profile
        if "post_weather_series" in accepted and post_weather is not None:
            kwargs["post_weather_series"] = post_weather
        if "pre_weather_summary" in accepted and pre_sum is not None:
            kwargs["pre_weather_summary"] = pre_sum
        if "post_weather_summary" in accepted and post_sum is not None:
            kwargs["post_weather_summary"] = post_sum
        if "weather_comparison" in accepted and weather_cmp is not None:
            kwargs["weather_comparison"] = weather_cmp
        if "alignment_mode" in accepted:
            kwargs["alignment_mode"] = alignment_mode
    return build_exploratory_trend_payload(**kwargs)


def _safe_payload_stem(path: Path) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in path.stem).strip("-") or (
        "partial"
    )


def _result_from_compare_output(
    *,
    cmp_out: CompareRetrofitPeriodsOutput,
    label: str,
    weather_source: str,
    fuel_type: Literal["electricity", "natural_gas"],
    model_type: ModelType,
    alignment_mode: ComparisonAlignmentMode,
    locale: LocaleCode,
    branding: ReportBrandingConfig | None,
    manual_nra_entries: tuple[ManualNraEntry, ...],
    pre_weather: WeatherSeries | None,
    post_weather: WeatherSeries | None,
    trace: list[ToolTraceEntry],
    suffix: str,
) -> DemoRunResult:
    """Convert ``CompareRetrofitPeriodsOutput`` into ``DemoRunResult`` cleanly."""
    if cmp_out.audit_ready and cmp_out.audit_comparison is not None:
        ac = cmp_out.audit_comparison
        fit = ac.goodness_of_fit
        sav = ac.savings
        bm = cmp_out.baseline_model
        trace.extend(
            [
                ToolTraceEntry(
                    tool=f"profile_meter_file (pre){suffix}",
                    status="ok",
                    detail=(
                        f"via compare_retrofit_periods: {ac.baseline_profile.granularity.value}, "
                        f"{ac.baseline_profile.date_start}..{ac.baseline_profile.date_end}"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"profile_meter_file (post){suffix}",
                    status="ok",
                    detail=(
                        f"via compare_retrofit_periods: {ac.reporting_profile.granularity.value}, "
                        f"{ac.reporting_profile.date_start}..{ac.reporting_profile.date_end}"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"fit_baseline{suffix}",
                    status="ok",
                    detail=(
                        f"via compare_retrofit_periods: {bm.baseline_model_id} "
                        f"({bm.selected_model_name})"
                        if bm is not None
                        else f"via compare_retrofit_periods: {model_type.value}"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"evaluate_fit{suffix}",
                    status="ok",
                    detail=(
                        f"via compare_retrofit_periods: CV(RMSE)={fit.cv_rmse:.2f}%, "
                        f"NMBE={fit.nmbe:.2f}%, R²={fit.r_squared:.3f}, "
                        f"G14={'PASS' if fit.passes_ashrae_g14 else 'FAIL'}"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"calculate_savings{suffix}",
                    status="ok",
                    detail=(
                        f"via compare_retrofit_periods: avoided={sav.avoided_kwh:.2f} kWh "
                        f"({sav.savings_pct:.2f}% ± {sav.uncertainty_pct:.2f}%)"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"detect_nre{suffix}",
                    status="ok" if ac.nre_result is not None else "skipped",
                    detail=(
                        f"via compare_retrofit_periods: {ac.nre_result.method}, "
                        f"change_points={len(ac.nre_result.change_points)}, "
                        f"nre_detected={ac.nre_result.nre_detected}"
                        if ac.nre_result is not None
                        else "via compare_retrofit_periods: not returned"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"compare_retrofit_periods{suffix}",
                    status=cmp_out.status.value,
                    detail=(
                        f"audit_ready=True, span={ac.reporting_span_days}d, "
                        f"partial={ac.is_partial_reporting_period}, "
                        f"scatter_pts={len(ac.energy_vs_temp_points)}"
                    ),
                ),
            ]
        )
        return DemoRunResult(
            ok=True,
            label=label,
            weather_source=weather_source,
            audit_ready=True,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            pre_profile=ac.baseline_profile,
            post_profile=ac.reporting_profile,
            baseline_model_id=bm.baseline_model_id if bm is not None else sav.baseline_model_id,
            baseline_model=bm,
            weather_series_pre=pre_weather,
            weather_series_post=post_weather,
            goodness_of_fit=fit,
            savings=sav,
            nre_result=ac.nre_result,
            slope_break_diagnostic=sav.slope_break_diagnostic,
            manual_nra_entries=manual_nra_entries or sav.manual_nra_entries,
            audit_comparison=ac,
            alignment_mode=ac.alignment_mode,
            tool_trace=tuple(trace),
        )

    if cmp_out.exploratory_trend is not None:
        exp = cmp_out.exploratory_trend
        trace.extend(
            [
                ToolTraceEntry(
                    tool=f"profile_meter_file (pre){suffix}",
                    status="insufficient_data",
                    detail=(
                        f"via compare_retrofit_periods: {exp.meter_profile.date_start}.."
                        f"{exp.meter_profile.date_end}"
                    ),
                ),
                ToolTraceEntry(
                    tool=f"compare_retrofit_periods{suffix}",
                    status=cmp_out.status.value,
                    detail=(
                        f"audit_ready=False, missing_months={len(exp.missing_month_bands)}, "
                        f"post_pts={len(exp.post_raw_points)}"
                    ),
                ),
            ]
        )
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_source,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=cmp_out.error_message or exp.remediation_summary,
            pre_profile=exp.meter_profile,
            post_profile=exp.post_meter_profile,
            weather_series_pre=pre_weather,
            weather_series_post=post_weather,
            baseline_model_id=None,
            baseline_model=None,
            goodness_of_fit=None,
            savings=None,
            exploratory_trend=exp,
            audit_comparison=None,
            alignment_mode=exp.alignment_mode,
            tool_trace=tuple(trace),
        )

    trace.append(
        ToolTraceEntry(
            tool=f"compare_retrofit_periods{suffix}",
            status=cmp_out.status.value,
            detail=cmp_out.error_message or "Retrofit comparison failed.",
        )
    )
    return DemoRunResult(
        ok=False,
        label=label,
        weather_source=weather_source,
        audit_ready=False,
        locale=locale,
        fuel_type=fuel_type,
        branding=branding,
        manual_nra_entries=manual_nra_entries,
        error_message=cmp_out.error_message or "Retrofit comparison failed.",
        weather_series_pre=pre_weather,
        weather_series_post=post_weather,
        alignment_mode=alignment_mode,
        tool_trace=tuple(trace),
    )


def _tool_accepts(tool: Any, param_name: str) -> bool:
    schema = getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        return False
    props = schema.get("properties")
    return isinstance(props, dict) and param_name in props


def _load_bundled_weather_series(
    csv_path: Path,
    *,
    weather_col: str,
    granularity: Granularity,
    series_id: str,
    latitude: float | None,
    longitude: float | None,
) -> WeatherSeries:
    points: list[WeatherPoint] = []
    dates: list[date] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or weather_col not in reader.fieldnames:
            raise ValueError(f"Bundled weather column {weather_col!r} missing from {csv_path}.")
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
            raw_t = (row.get(weather_col) or "").strip()
            temp_c: float | None = float(raw_t) if raw_t else None
            points.append(
                WeatherPoint(
                    timestamp=datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )
            dates.append(parsed)

    if not points:
        raise ValueError(f"No temperature rows found in {csv_path}.")
    missing = sum(1 for p in points if p.temperature_c is None)
    start_d = min(dates)
    end_d = max(dates) + timedelta(days=1)
    return WeatherSeries(
        weather_series_id=series_id,
        granularity=granularity,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id=f"BUNDLED-{csv_path.stem}",
            latitude=latitude if latitude is not None else 0.0,
            longitude=longitude if longitude is not None else 0.0,
            attribution=f"Bundled observed outdoor temperature from {csv_path.name}",
        ),
        start_date=start_d,
        end_date=end_d,
        points=tuple(points),
        missing_temperature_count=missing,
        missing_temperature_pct=round((missing / len(points)) * 100.0, 4),
    )


async def _run_single_fuel_leg(
    *,
    client: Client,
    tools_by_name: dict[str, Any],
    trace: list[ToolTraceEntry],
    leg_prefix: str,
    label: str,
    pre_csv: Path,
    post_csv: Path,
    fuel_type: Literal["electricity", "natural_gas"],
    model_type: ModelType,
    value_column: str | None,
    location: LocationQuery | None,
    weather_mode: Literal["mcp_weather", "bundled"],
    bundled_weather_col: str,
    rate_per_kwh: float | None,
    co2_factor_kg_per_kwh: float | None,
    tariff_schedule: TariffSchedule | None,
    emission_region_code: str | None,
    emission_factor_basis: EmissionFactorBasis,
    baseline_peak_kw: float | None,
    reporting_peak_kw: float | None,
    baseline_peak_kva: float | None,
    reporting_peak_kva: float | None,
    manual_nra_entries: tuple[ManualNraEntry, ...],
    check_cold_climate_slope_break: bool,
    locale: LocaleCode,
    branding: ReportBrandingConfig | None,
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
) -> DemoRunResult:
    hints = {"value": value_column} if value_column else None
    suffix = f" [{leg_prefix}]" if leg_prefix else ""

    # V2.2 fast path: delegate directly to composite MCP tool `compare_retrofit_periods`
    if "compare_retrofit_periods" in tools_by_name:
        cmp_pre_weather: WeatherSeries | None = None
        cmp_post_weather: WeatherSeries | None = None
        cmp_weather_source: str = "bundled_csv" if weather_mode == "bundled" else "nasa_power"
        if weather_mode == "bundled":
            try:
                tmp_gran = (
                    Granularity.MONTHLY
                    if model_type == ModelType.CALTRACK_BILLING
                    else (
                        Granularity.HOURLY
                        if model_type == ModelType.HOURLY_NON_SOLAR
                        else Granularity.DAILY
                    )
                )
                cmp_pre_weather = _load_bundled_weather_series(
                    pre_csv,
                    weather_col=bundled_weather_col,
                    granularity=tmp_gran,
                    series_id=f"bundled-pre-{pre_csv.stem}",
                    latitude=location.latitude if location else None,
                    longitude=location.longitude if location else None,
                )
                cmp_post_weather = _load_bundled_weather_series(
                    post_csv,
                    weather_col=bundled_weather_col,
                    granularity=tmp_gran,
                    series_id=f"bundled-post-{post_csv.stem}",
                    latitude=location.latitude if location else None,
                    longitude=location.longitude if location else None,
                )
            except ValueError as exc:
                return DemoRunResult(
                    ok=False,
                    label=label,
                    weather_source="bundled_csv",
                    audit_ready=False,
                    locale=locale,
                    fuel_type=fuel_type,
                    branding=branding,
                    manual_nra_entries=manual_nra_entries,
                    error_message=str(exc),
                    alignment_mode=alignment_mode,
                    tool_trace=tuple(trace),
                )
        elif location is None:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source="nasa_power",
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message="Location (lat/lon or postal_code) is required for fetch_weather.",
                alignment_mode=alignment_mode,
                tool_trace=tuple(trace),
            )

        country = location.country_code if location is not None else None
        cmp_input = CompareRetrofitPeriodsInput(
            pre_profile_input=ProfileMeterFileInput(
                file_path=str(pre_csv),
                column_hints=hints,
                fuel_type=fuel_type,
                country_code=country,
            ),
            post_profile_input=ProfileMeterFileInput(
                file_path=str(post_csv),
                column_hints=hints,
                fuel_type=fuel_type,
                country_code=country,
            ),
            pre_weather_series=cmp_pre_weather,
            post_weather_series=cmp_post_weather,
            location=location if weather_mode != "bundled" else None,
            model_type=model_type,
            alignment_mode=alignment_mode,
            rate_per_kwh=rate_per_kwh,
            co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
            tariff_schedule=tariff_schedule,
            emission_region_code=emission_region_code,
            emission_factor_basis=emission_factor_basis,
            baseline_peak_kw=baseline_peak_kw,
            reporting_peak_kw=reporting_peak_kw,
            baseline_peak_kva=baseline_peak_kva,
            reporting_peak_kva=reporting_peak_kva,
            manual_nra_entries=manual_nra_entries,
            check_cold_climate_slope_break=check_cold_climate_slope_break,
            run_nre_detection=True,
        )
        cmp_raw = await client.call_tool(
            "compare_retrofit_periods",
            json.loads(cmp_input.model_dump_json()),
        )
        cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_raw.structured_content)
        return _result_from_compare_output(
            cmp_out=cmp_out,
            label=label,
            weather_source=cmp_weather_source,
            fuel_type=fuel_type,
            model_type=model_type,
            alignment_mode=alignment_mode,
            locale=locale,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            pre_weather=cmp_pre_weather,
            post_weather=cmp_post_weather,
            trace=trace,
            suffix=suffix,
        )

    profile_tool = tools_by_name.get("profile_meter_file")
    pre_args: dict[str, Any] = {"file_path": str(pre_csv), "column_hints": hints}
    if profile_tool is not None and _tool_accepts(profile_tool, "fuel_type"):
        pre_args["fuel_type"] = fuel_type
    if (
        profile_tool is not None
        and location is not None
        and _tool_accepts(profile_tool, "country_code")
    ):
        pre_args["country_code"] = location.country_code

    # 1. Profile pre-retrofit meter file
    pre_raw = await client.call_tool("profile_meter_file", pre_args)
    pre_out = ProfileMeterFileOutput.model_validate(pre_raw.structured_content)
    trace.append(
        ToolTraceEntry(
            tool=f"profile_meter_file (pre){suffix}",
            status=pre_out.status.value,
            detail=pre_out.error_message
            or (
                f"{pre_out.profile.granularity.value}, "
                f"{pre_out.profile.date_start}..{pre_out.profile.date_end}, "
                f"missing={pre_out.profile.missing_interval_count}"
                if pre_out.profile
                else ""
            ),
        )
    )
    if pre_out.profile is None or pre_out.profile.normalized_series is None:
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_mode,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=pre_out.error_message or "Pre-retrofit profiling failed.",
            pre_profile=pre_out.profile,
            tool_trace=tuple(trace),
        )

    # 2. Profile post-retrofit meter file
    post_args: dict[str, Any] = {"file_path": str(post_csv), "column_hints": hints}
    if profile_tool is not None and _tool_accepts(profile_tool, "fuel_type"):
        post_args["fuel_type"] = fuel_type
    if (
        profile_tool is not None
        and location is not None
        and _tool_accepts(profile_tool, "country_code")
    ):
        post_args["country_code"] = location.country_code

    post_raw = await client.call_tool("profile_meter_file", post_args)
    post_out = ProfileMeterFileOutput.model_validate(post_raw.structured_content)
    trace.append(
        ToolTraceEntry(
            tool=f"profile_meter_file (post){suffix}",
            status=post_out.status.value,
            detail=post_out.error_message
            or (
                f"{post_out.profile.granularity.value}, "
                f"{post_out.profile.date_start}..{post_out.profile.date_end}, "
                f"missing={post_out.profile.missing_interval_count}"
                if post_out.profile
                else ""
            ),
        )
    )
    if post_out.profile is None or post_out.profile.normalized_series is None:
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_mode,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=post_out.error_message or "Post-retrofit profiling failed.",
            pre_profile=pre_out.profile,
            post_profile=post_out.profile,
            tool_trace=tuple(trace),
        )

    pre_profile = pre_out.profile
    post_profile = post_out.profile
    pre_series = pre_out.profile.normalized_series
    post_series = post_out.profile.normalized_series
    granularity = pre_profile.granularity

    # 3. Weather retrieval (via MCP fetch_weather or bundled observed CSV column)
    if weather_mode == "bundled":
        try:
            pre_weather = _load_bundled_weather_series(
                pre_csv,
                weather_col=bundled_weather_col,
                granularity=granularity,
                series_id=f"bundled-pre-{pre_csv.stem}",
                latitude=location.latitude if location else None,
                longitude=location.longitude if location else None,
            )
            post_weather = _load_bundled_weather_series(
                post_csv,
                weather_col=bundled_weather_col,
                granularity=granularity,
                series_id=f"bundled-post-{post_csv.stem}",
                latitude=location.latitude if location else None,
                longitude=location.longitude if location else None,
            )
        except ValueError as exc:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source="bundled_csv",
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message=str(exc),
                pre_profile=pre_profile,
                post_profile=post_profile,
                tool_trace=tuple(trace),
            )
        weather_source = "bundled_csv"
        trace.append(
            ToolTraceEntry(
                tool=f"fetch_weather (bundled){suffix}",
                status="ok",
                detail=(
                    f"Loaded observed {bundled_weather_col} from dataset CSVs "
                    f"(pre missing={pre_weather.missing_temperature_pct}%, "
                    f"post missing={post_weather.missing_temperature_pct}%)"
                ),
            )
        )
    else:
        if location is None:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source="nasa_power",
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message="Location (lat/lon or postal_code) is required for fetch_weather.",
                pre_profile=pre_profile,
                post_profile=post_profile,
                tool_trace=tuple(trace),
            )
        loc_payload = json.loads(location.model_dump_json())
        w_pre_raw = await client.call_tool(
            "fetch_weather",
            {
                "location": loc_payload,
                "start_date": pre_profile.date_start.isoformat(),
                "end_date": (pre_profile.date_end + timedelta(days=1)).isoformat(),
                "granularity": granularity.value,
            },
        )
        w_pre_out = FetchWeatherOutput.model_validate(w_pre_raw.structured_content)
        trace.append(
            ToolTraceEntry(
                tool=f"fetch_weather (pre){suffix}",
                status=w_pre_out.status.value,
                detail=w_pre_out.error_message
                or (
                    f"{w_pre_out.weather_series.station.station_id}, "
                    f"missing={w_pre_out.weather_series.missing_temperature_pct}%"
                    if w_pre_out.weather_series
                    else ""
                ),
            )
        )
        if w_pre_out.status != ToolStatus.OK or w_pre_out.weather_series is None:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source="nasa_power",
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message=w_pre_out.error_message or "Pre-retrofit weather fetch failed.",
                pre_profile=pre_profile,
                post_profile=post_profile,
                tool_trace=tuple(trace),
            )

        w_post_raw = await client.call_tool(
            "fetch_weather",
            {
                "location": loc_payload,
                "start_date": post_profile.date_start.isoformat(),
                "end_date": (post_profile.date_end + timedelta(days=1)).isoformat(),
                "granularity": granularity.value,
            },
        )
        w_post_out = FetchWeatherOutput.model_validate(w_post_raw.structured_content)
        trace.append(
            ToolTraceEntry(
                tool=f"fetch_weather (post){suffix}",
                status=w_post_out.status.value,
                detail=w_post_out.error_message
                or (
                    f"{w_post_out.weather_series.station.station_id}, "
                    f"missing={w_post_out.weather_series.missing_temperature_pct}%"
                    if w_post_out.weather_series
                    else ""
                ),
            )
        )
        if w_post_out.status != ToolStatus.OK or w_post_out.weather_series is None:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source="nasa_power",
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message=w_post_out.error_message or "Post-retrofit weather fetch failed.",
                pre_profile=pre_profile,
                post_profile=post_profile,
                tool_trace=tuple(trace),
            )
        pre_weather = w_pre_out.weather_series
        post_weather = w_post_out.weather_series
        weather_source = pre_weather.station.provider

    # 4. Fit baseline
    fit_raw = await client.call_tool(
        "fit_baseline",
        {
            "meter_series": json.loads(pre_series.model_dump_json()),
            "weather_series": json.loads(pre_weather.model_dump_json()),
            "baseline_start": pre_profile.date_start.isoformat(),
            "baseline_end": pre_profile.date_end.isoformat(),
            "model_type": model_type.value,
        },
    )
    fit_out = FitBaselineOutput.model_validate(fit_raw.structured_content)
    trace.append(
        ToolTraceEntry(
            tool=f"fit_baseline{suffix}",
            status=fit_out.status.value,
            detail=fit_out.error_message
            or (
                f"{fit_out.baseline_model.baseline_model_id} "
                f"({fit_out.baseline_model.selected_model_name})"
                if fit_out.baseline_model
                else ""
            ),
        )
    )
    if fit_out.status != ToolStatus.OK or fit_out.baseline_model is None:
        exploratory: ExploratoryTrendPayload | None = None
        if not pre_profile.sufficiency.passed and pre_profile.normalized_series is not None:
            safe_id = _safe_payload_stem(pre_csv)
            exploratory = _build_exploratory_payload(
                payload_id=f"exp-{safe_id}",
                site_id=pre_series.site_id,
                pre_profile=pre_profile,
                pre_weather=pre_weather,
                post_profile=post_profile,
                post_weather=post_weather,
                alignment_mode=alignment_mode,
            )
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_source,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=fit_out.error_message or "Baseline fitting failed.",
            pre_profile=pre_profile,
            post_profile=post_profile,
            weather_series_pre=pre_weather,
            weather_series_post=post_weather,
            baseline_model_id=None,
            goodness_of_fit=None,
            savings=None,
            exploratory_trend=exploratory,
            audit_comparison=None,
            alignment_mode=alignment_mode,
            tool_trace=tuple(trace),
        )
    baseline_model = fit_out.baseline_model
    model_id = baseline_model.baseline_model_id

    # 5. Evaluate ASHRAE Guideline 14 fit
    eval_raw = await client.call_tool(
        "evaluate_fit",
        {"baseline_model_id": model_id},
    )
    eval_out = EvaluateFitOutput.model_validate(eval_raw.structured_content)
    trace.append(
        ToolTraceEntry(
            tool=f"evaluate_fit{suffix}",
            status=eval_out.status.value,
            detail=eval_out.error_message
            or (
                f"CV(RMSE)={eval_out.fit_result.cv_rmse:.2f}%, "
                f"NMBE={eval_out.fit_result.nmbe:.2f}%, "
                f"R²={eval_out.fit_result.r_squared:.3f}, "
                f"G14={'PASS' if eval_out.fit_result.passes_ashrae_g14 else 'FAIL'}"
                if eval_out.fit_result
                else ""
            ),
        )
    )
    if eval_out.status != ToolStatus.OK or eval_out.fit_result is None:
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_source,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=eval_out.error_message or "Fit evaluation failed.",
            pre_profile=pre_profile,
            post_profile=post_profile,
            baseline_model_id=model_id,
            baseline_model=baseline_model,
            weather_series_pre=pre_weather,
            weather_series_post=post_weather,
            tool_trace=tuple(trace),
        )

    # 6. Calculate savings (dynamically pass v2.1 kwargs when exposed by MCP server)
    sav_tool = tools_by_name.get("calculate_savings")
    sav_args: dict[str, Any] = {
        "baseline_model_id": model_id,
        "post_meter_series": json.loads(post_series.model_dump_json()),
        "post_weather_series": json.loads(post_weather.model_dump_json()),
        "rate_per_kwh": rate_per_kwh,
        "co2_factor_kg_per_kwh": co2_factor_kg_per_kwh,
    }
    if sav_tool is not None:
        if tariff_schedule is not None and _tool_accepts(sav_tool, "tariff_schedule"):
            sav_args["tariff_schedule"] = json.loads(tariff_schedule.model_dump_json())
        if emission_region_code and _tool_accepts(sav_tool, "emission_region_code"):
            sav_args["emission_region_code"] = emission_region_code
        if _tool_accepts(sav_tool, "emission_factor_basis"):
            sav_args["emission_factor_basis"] = emission_factor_basis
        if baseline_peak_kw is not None and _tool_accepts(sav_tool, "baseline_peak_kw"):
            sav_args["baseline_peak_kw"] = baseline_peak_kw
        if reporting_peak_kw is not None and _tool_accepts(sav_tool, "reporting_peak_kw"):
            sav_args["reporting_peak_kw"] = reporting_peak_kw
        if baseline_peak_kva is not None and _tool_accepts(sav_tool, "baseline_peak_kva"):
            sav_args["baseline_peak_kva"] = baseline_peak_kva
        if reporting_peak_kva is not None and _tool_accepts(sav_tool, "reporting_peak_kva"):
            sav_args["reporting_peak_kva"] = reporting_peak_kva
        if manual_nra_entries and _tool_accepts(sav_tool, "manual_nra_entries"):
            sav_args["manual_nra_entries"] = [
                json.loads(entry.model_dump_json()) for entry in manual_nra_entries
            ]
        if _tool_accepts(sav_tool, "check_cold_climate_slope_break"):
            sav_args["check_cold_climate_slope_break"] = check_cold_climate_slope_break

    sav_raw = await client.call_tool("calculate_savings", sav_args)
    sav_out = CalculateSavingsOutput.model_validate(sav_raw.structured_content)
    trace.append(
        ToolTraceEntry(
            tool=f"calculate_savings{suffix}",
            status=sav_out.status.value,
            detail=sav_out.error_message
            or (
                f"avoided={sav_out.savings.avoided_kwh:.2f} kWh "
                f"({sav_out.savings.savings_pct:.2f}% ± "
                f"{sav_out.savings.uncertainty_pct:.2f}%)"
                if sav_out.savings
                else ""
            ),
        )
    )
    if sav_out.status != ToolStatus.OK or sav_out.savings is None:
        return DemoRunResult(
            ok=False,
            label=label,
            weather_source=weather_source,
            audit_ready=False,
            locale=locale,
            fuel_type=fuel_type,
            branding=branding,
            manual_nra_entries=manual_nra_entries,
            error_message=sav_out.error_message or "Savings calculation failed.",
            pre_profile=pre_profile,
            post_profile=post_profile,
            baseline_model_id=model_id,
            baseline_model=baseline_model,
            weather_series_pre=pre_weather,
            weather_series_post=post_weather,
            goodness_of_fit=eval_out.fit_result,
            tool_trace=tuple(trace),
        )

    # 7. Optional V2 NRE screening (only when detect_nre is exposed by MCP server)
    nre_result: NreDetectionResult | None = None
    if "detect_nre" in tools_by_name:
        nre_raw = await client.call_tool(
            "detect_nre",
            {
                "baseline_model_id": model_id,
                "post_meter_series": json.loads(post_series.model_dump_json()),
                "post_weather_series": json.loads(post_weather.model_dump_json()),
            },
        )
        nre_out = DetectNreOutput.model_validate(nre_raw.structured_content)
        if nre_out.status == ToolStatus.OK and nre_out.nre_result is not None:
            nre_result = nre_out.nre_result
        trace.append(
            ToolTraceEntry(
                tool=f"detect_nre{suffix}",
                status=nre_out.status.value,
                detail=nre_out.error_message
                or (
                    f"{nre_out.nre_result.method}, "
                    f"change_points={len(nre_out.nre_result.change_points)}, "
                    f"nre_detected={nre_out.nre_result.nre_detected}"
                    if nre_out.nre_result
                    else ""
                ),
            )
        )
    else:
        trace.append(
            ToolTraceEntry(
                tool=f"detect_nre{suffix}",
                status="skipped",
                detail="Not exposed by MCP server (V1 5-tool compatibility mode).",
            )
        )

    audit_comparison = _try_build_audit_comparison(
        comparison_id=f"cmp-{_safe_payload_stem(pre_csv)}",
        site_id=pre_series.site_id,
        baseline_profile=pre_profile,
        reporting_profile=post_profile,
        pre_weather=pre_weather,
        post_weather=post_weather,
        baseline_model=baseline_model,
        goodness_of_fit=eval_out.fit_result,
        savings=sav_out.savings,
        post_series=post_series,
        nre_result=nre_result,
        alignment_mode=alignment_mode,
    )

    return DemoRunResult(
        ok=True,
        label=label,
        weather_source=weather_source,
        audit_ready=True,
        locale=locale,
        fuel_type=fuel_type,
        branding=branding,
        pre_profile=pre_profile,
        post_profile=post_profile,
        baseline_model_id=model_id,
        baseline_model=baseline_model,
        weather_series_pre=pre_weather,
        weather_series_post=post_weather,
        goodness_of_fit=eval_out.fit_result,
        savings=sav_out.savings,
        nre_result=nre_result,
        slope_break_diagnostic=sav_out.savings.slope_break_diagnostic,
        manual_nra_entries=manual_nra_entries or sav_out.savings.manual_nra_entries,
        audit_comparison=audit_comparison,
        alignment_mode=alignment_mode,
        tool_trace=tuple(trace),
    )


async def run_mcp_workflow(
    *,
    label: str,
    pre_csv: Path,
    post_csv: Path,
    model_type: ModelType = ModelType.CALTRACK_DAILY,
    value_column: str | None = None,
    location: LocationQuery | None = None,
    weather_mode: Literal["mcp_weather", "bundled"] = "mcp_weather",
    bundled_weather_col: str = "outdoor_temp_c",
    rate_per_kwh: float | None = None,
    co2_factor_kg_per_kwh: float | None = None,
    fuel_type: UiFuelMode = "electricity",
    companion_gas_pre_csv: Path | None = None,
    companion_gas_post_csv: Path | None = None,
    tariff_template_id: str | None = None,
    tariff_schedule: TariffSchedule | None = None,
    emission_region_code: str | None = None,
    emission_factor_basis: EmissionFactorBasis = "average",
    baseline_peak_kw: float | None = None,
    reporting_peak_kw: float | None = None,
    baseline_peak_kva: float | None = None,
    reporting_peak_kva: float | None = None,
    manual_nra_entries: tuple[ManualNraEntry, ...] = (),
    check_cold_climate_slope_break: bool = True,
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day",
    artifact_dir: Path | None = None,
) -> DemoRunResult:
    """Execute the full M&V pipeline strictly via in-memory MCP tool calls."""
    trace: list[ToolTraceEntry] = []

    resolved_tariff = tariff_schedule
    if resolved_tariff is None and tariff_template_id:
        try:
            resolved_tariff = resolve_tariff_template(tariff_template_id)
        except ValueError as exc:
            return DemoRunResult(
                ok=False,
                label=label,
                weather_source=weather_mode,
                audit_ready=False,
                locale=locale,
                fuel_type=fuel_type,
                branding=branding,
                manual_nra_entries=manual_nra_entries,
                error_message=str(exc),
                tool_trace=(
                    ToolTraceEntry(
                        tool="resolve_tariff_template",
                        status="error",
                        detail=str(exc),
                    ),
                ),
            )

    with tempfile.TemporaryDirectory(prefix="meter_audit_demo_") as tmp_dir:
        active_artifact_dir = artifact_dir if artifact_dir is not None else Path(tmp_dir)
        server = create_mcp_server(artifact_dir=active_artifact_dir)

        async with Client(server) as client:
            tools_listing = await client.list_tools()
            tools_by_name = {t.name: t for t in tools_listing.tools}

            if fuel_type == "dual_fuel":
                if companion_gas_pre_csv is None or companion_gas_post_csv is None:
                    return DemoRunResult(
                        ok=False,
                        label=label,
                        weather_source=weather_mode,
                        audit_ready=False,
                        locale=locale,
                        fuel_type="dual_fuel",
                        branding=branding,
                        manual_nra_entries=manual_nra_entries,
                        error_message=(
                            "Dual-fuel mode requires both companion gas pre and post files."
                        ),
                        tool_trace=tuple(trace),
                    )
                elec_res = await _run_single_fuel_leg(
                    client=client,
                    tools_by_name=tools_by_name,
                    trace=trace,
                    leg_prefix="electricity",
                    label=label,
                    pre_csv=pre_csv,
                    post_csv=post_csv,
                    fuel_type="electricity",
                    model_type=model_type,
                    value_column=value_column,
                    location=location,
                    weather_mode=weather_mode,
                    bundled_weather_col=bundled_weather_col,
                    rate_per_kwh=rate_per_kwh,
                    co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
                    tariff_schedule=resolved_tariff,
                    emission_region_code=emission_region_code,
                    emission_factor_basis=emission_factor_basis,
                    baseline_peak_kw=baseline_peak_kw,
                    reporting_peak_kw=reporting_peak_kw,
                    baseline_peak_kva=baseline_peak_kva,
                    reporting_peak_kva=reporting_peak_kva,
                    manual_nra_entries=manual_nra_entries,
                    check_cold_climate_slope_break=check_cold_climate_slope_break,
                    locale=locale,
                    branding=branding,
                    alignment_mode=alignment_mode,
                )
                if not elec_res.ok or elec_res.savings is None:
                    return elec_res.model_copy(
                        update={"fuel_type": "dual_fuel", "tool_trace": tuple(trace)}
                    )

                gas_res = await _run_single_fuel_leg(
                    client=client,
                    tools_by_name=tools_by_name,
                    trace=trace,
                    leg_prefix="natural_gas",
                    label=label,
                    pre_csv=companion_gas_pre_csv,
                    post_csv=companion_gas_post_csv,
                    fuel_type="natural_gas",
                    model_type=model_type,
                    value_column=None,
                    location=location,
                    weather_mode=weather_mode,
                    bundled_weather_col=bundled_weather_col,
                    rate_per_kwh=rate_per_kwh,
                    co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
                    tariff_schedule=None,
                    emission_region_code=emission_region_code,
                    emission_factor_basis=emission_factor_basis,
                    baseline_peak_kw=None,
                    reporting_peak_kw=None,
                    baseline_peak_kva=None,
                    reporting_peak_kva=None,
                    manual_nra_entries=manual_nra_entries,
                    check_cold_climate_slope_break=False,
                    locale=locale,
                    branding=branding,
                    alignment_mode=alignment_mode,
                )
                if not gas_res.ok or gas_res.savings is None:
                    return gas_res.model_copy(
                        update={"fuel_type": "dual_fuel", "tool_trace": tuple(trace)}
                    )

                site_id = (
                    elec_res.pre_profile.normalized_series.site_id
                    if elec_res.pre_profile is not None
                    and elec_res.pre_profile.normalized_series is not None
                    else label
                )
                currency: Literal["USD", "CAD"] = (
                    "CAD"
                    if (
                        (resolved_tariff is not None and resolved_tariff.currency == "CAD")
                        or (location is not None and location.country_code == "CA")
                    )
                    else "USD"
                )
                df_input = CalculateDualFuelSavingsInput(
                    site_id=site_id,
                    electricity_savings=elec_res.savings,
                    gas_savings=gas_res.savings,
                    currency=currency,
                )
                df_summary: DualFuelAccountResult | None = None
                if "calculate_dual_fuel_savings" in tools_by_name:
                    df_raw = await client.call_tool(
                        "calculate_dual_fuel_savings",
                        json.loads(df_input.model_dump_json()),
                    )
                    df_out = CalculateDualFuelSavingsOutput.model_validate(
                        df_raw.structured_content
                    )
                    trace.append(
                        ToolTraceEntry(
                            tool="calculate_dual_fuel_savings",
                            status=df_out.status.value,
                            detail=df_out.error_message
                            or (
                                f"net_avoided={df_out.dual_fuel_result.net_avoided_kwh:.2f} kWh "
                                f"({df_out.dual_fuel_result.net_savings_pct:.2f}%)"
                                if df_out.dual_fuel_result
                                else ""
                            ),
                        )
                    )
                    if df_out.status == ToolStatus.OK:
                        df_summary = df_out.dual_fuel_result
                else:
                    helper = _get_dual_fuel_helper()
                    if helper is not None:
                        df_out = helper(df_input)
                        trace.append(
                            ToolTraceEntry(
                                tool="calculate_dual_fuel_savings",
                                status=df_out.status.value,
                                detail=df_out.error_message
                                or (
                                    f"net_avoided={df_out.dual_fuel_result.net_avoided_kwh:.2f} "
                                    f"kWh ({df_out.dual_fuel_result.net_savings_pct:.2f}%)"
                                    if df_out.dual_fuel_result
                                    else ""
                                ),
                            )
                        )
                        if df_out.status == ToolStatus.OK:
                            df_summary = df_out.dual_fuel_result
                    else:
                        trace.append(
                            ToolTraceEntry(
                                tool="calculate_dual_fuel_savings",
                                status="skipped",
                                detail="Dual-fuel helper not yet available in this runtime.",
                            )
                        )

                updated_comparison = (
                    elec_res.audit_comparison.model_copy(
                        update={"dual_fuel_summary": df_summary}
                    )
                    if elec_res.audit_comparison is not None
                    else None
                )
                return elec_res.model_copy(
                    update={
                        "fuel_type": "dual_fuel",
                        "dual_fuel_summary": df_summary,
                        "audit_comparison": updated_comparison,
                        "tool_trace": tuple(trace),
                    }
                )

            single_fuel: Literal["electricity", "natural_gas"] = (
                "natural_gas" if fuel_type == "natural_gas" else "electricity"
            )
            return await _run_single_fuel_leg(
                client=client,
                tools_by_name=tools_by_name,
                trace=trace,
                leg_prefix="",
                label=label,
                pre_csv=pre_csv,
                post_csv=post_csv,
                fuel_type=single_fuel,
                model_type=model_type,
                value_column=value_column,
                location=location,
                weather_mode=weather_mode,
                bundled_weather_col=bundled_weather_col,
                rate_per_kwh=rate_per_kwh,
                co2_factor_kg_per_kwh=co2_factor_kg_per_kwh,
                tariff_schedule=resolved_tariff,
                emission_region_code=emission_region_code,
                emission_factor_basis=emission_factor_basis,
                baseline_peak_kw=baseline_peak_kw,
                reporting_peak_kw=reporting_peak_kw,
                baseline_peak_kva=baseline_peak_kva,
                reporting_peak_kva=reporting_peak_kva,
                manual_nra_entries=manual_nra_entries,
                check_cold_climate_slope_break=check_cold_climate_slope_break,
                locale=locale,
                branding=branding,
                alignment_mode=alignment_mode,
            )
