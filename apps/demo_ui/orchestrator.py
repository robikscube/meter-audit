"""MCP-only workflow orchestrator for the meter-audit demo CLI and web UI.

Dependency rule: imports strictly from ``contracts/``, ``modules/mcp_server/``,
``modules/reporting/`` (exploratory payload helper only), ``mcp``, and Python
stdlib. Zero M&V math or direct sibling imports (``ingestion``, ``weather``,
``mv_engine``).
"""

from __future__ import annotations

import csv
import json
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from mcp import Client
from pydantic import BaseModel, ConfigDict

from contracts import (
    CalculateSavingsOutput,
    DetectNreOutput,
    EvaluateFitOutput,
    ExploratoryTrendPayload,
    FetchWeatherOutput,
    FitBaselineOutput,
    GoodnessOfFitResult,
    Granularity,
    LocationQuery,
    MeterProfile,
    ModelType,
    NreDetectionResult,
    ProfileMeterFileOutput,
    SavingsResult,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mcp_server import create_mcp_server
from modules.reporting import build_exploratory_trend_payload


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
    pre_profile: MeterProfile | None = None
    post_profile: MeterProfile | None = None
    baseline_model_id: str | None = None
    goodness_of_fit: GoodnessOfFitResult | None = None
    savings: SavingsResult | None = None
    nre_result: NreDetectionResult | None = None
    exploratory_trend: ExploratoryTrendPayload | None = None
    tool_trace: tuple[ToolTraceEntry, ...] = ()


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
    artifact_dir: Path | None = None,
) -> DemoRunResult:
    """Execute the full V1 pipeline strictly via in-memory MCP tool calls."""
    trace: list[ToolTraceEntry] = []
    hints = {"value": value_column} if value_column else None

    with tempfile.TemporaryDirectory(prefix="meter_audit_demo_") as tmp_dir:
        active_artifact_dir = artifact_dir if artifact_dir is not None else Path(tmp_dir)
        server = create_mcp_server(artifact_dir=active_artifact_dir)

        async with Client(server) as client:
            # 1. Profile pre-retrofit meter file
            pre_raw = await client.call_tool(
                "profile_meter_file",
                {"file_path": str(pre_csv), "column_hints": hints},
            )
            pre_out = ProfileMeterFileOutput.model_validate(pre_raw.structured_content)
            trace.append(
                ToolTraceEntry(
                    tool="profile_meter_file (pre)",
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
                    error_message=pre_out.error_message or "Pre-retrofit profiling failed.",
                    pre_profile=pre_out.profile,
                    tool_trace=tuple(trace),
                )

            # 2. Profile post-retrofit meter file
            post_raw = await client.call_tool(
                "profile_meter_file",
                {"file_path": str(post_csv), "column_hints": hints},
            )
            post_out = ProfileMeterFileOutput.model_validate(post_raw.structured_content)
            trace.append(
                ToolTraceEntry(
                    tool="profile_meter_file (post)",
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
                        error_message=str(exc),
                        pre_profile=pre_profile,
                        post_profile=post_profile,
                        tool_trace=tuple(trace),
                    )
                weather_source = "bundled_csv"
                trace.append(
                    ToolTraceEntry(
                        tool="fetch_weather (bundled)",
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
                        error_message=(
                            "Location (lat/lon or postal_code) is required for fetch_weather."
                        ),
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
                        tool="fetch_weather (pre)",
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
                        error_message=(
                            w_pre_out.error_message or "Pre-retrofit weather fetch failed."
                        ),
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
                        tool="fetch_weather (post)",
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
                        error_message=(
                            w_post_out.error_message or "Post-retrofit weather fetch failed."
                        ),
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
                    tool="fit_baseline",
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
                    safe_id = "".join(
                        ch if ch.isalnum() or ch in "-_" else "-" for ch in pre_csv.stem
                    ).strip("-") or "partial"
                    exploratory = build_exploratory_trend_payload(
                        payload_id=f"exp-{safe_id}",
                        site_id=pre_series.site_id,
                        meter_profile=pre_profile,
                        weather_series=pre_weather,
                        include_chart=False,
                    )
                return DemoRunResult(
                    ok=False,
                    label=label,
                    weather_source=weather_source,
                    audit_ready=False,
                    error_message=fit_out.error_message or "Baseline fitting failed.",
                    pre_profile=pre_profile,
                    post_profile=post_profile,
                    baseline_model_id=None,
                    goodness_of_fit=None,
                    savings=None,
                    exploratory_trend=exploratory,
                    tool_trace=tuple(trace),
                )
            model_id = fit_out.baseline_model.baseline_model_id

            # 5. Evaluate ASHRAE Guideline 14 fit
            eval_raw = await client.call_tool(
                "evaluate_fit",
                {"baseline_model_id": model_id},
            )
            eval_out = EvaluateFitOutput.model_validate(eval_raw.structured_content)
            trace.append(
                ToolTraceEntry(
                    tool="evaluate_fit",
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
                    error_message=eval_out.error_message or "Fit evaluation failed.",
                    pre_profile=pre_profile,
                    post_profile=post_profile,
                    baseline_model_id=model_id,
                    tool_trace=tuple(trace),
                )

            # 6. Calculate savings
            sav_raw = await client.call_tool(
                "calculate_savings",
                {
                    "baseline_model_id": model_id,
                    "post_meter_series": json.loads(post_series.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "rate_per_kwh": rate_per_kwh,
                    "co2_factor_kg_per_kwh": co2_factor_kg_per_kwh,
                },
            )
            sav_out = CalculateSavingsOutput.model_validate(sav_raw.structured_content)
            trace.append(
                ToolTraceEntry(
                    tool="calculate_savings",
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
                    error_message=sav_out.error_message or "Savings calculation failed.",
                    pre_profile=pre_profile,
                    post_profile=post_profile,
                    baseline_model_id=model_id,
                    goodness_of_fit=eval_out.fit_result,
                    tool_trace=tuple(trace),
                )

            # 7. Optional V2 NRE screening (only when detect_nre is exposed by MCP server)
            nre_result: NreDetectionResult | None = None
            tools_listing = await client.list_tools()
            tool_names = {t.name for t in tools_listing.tools}
            if "detect_nre" in tool_names:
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
                        tool="detect_nre",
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
                        tool="detect_nre",
                        status="skipped",
                        detail="Not exposed by MCP server (V1 5-tool compatibility mode).",
                    )
                )

            return DemoRunResult(
                ok=True,
                label=label,
                weather_source=weather_source,
                audit_ready=True,
                pre_profile=pre_profile,
                post_profile=post_profile,
                baseline_model_id=model_id,
                goodness_of_fit=eval_out.fit_result,
                savings=sav_out.savings,
                nre_result=nre_result,
                tool_trace=tuple(trace),
            )
