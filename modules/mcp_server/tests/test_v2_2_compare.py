"""Unit and integration tests for v2.2 dual-period comparison MCP tools."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from contracts import (
    AuditComparisonPayload,
    CompareRetrofitPeriodsOutput,
    EnergyTempPoint,
    EnergyUnit,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    FetchWeatherOutput,
    FitBaselineOutput,
    FuelType,
    Granularity,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    PeriodWeatherSummary,
    ToolStatus,
    WeatherComparisonSummary,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from contracts.reporting import EXPLORATORY_COMPARISON_DISCLAIMER
from modules.mcp_server import RemoteSecurityConfig, create_mcp_server


def _make_daily_pair(
    start: date,
    days: int,
    *,
    site_id: str,
    savings_offset: float = 0.0,
    step_day: int | None = None,
    step_delta: float = 0.0,
) -> tuple[MeterSeries, WeatherSeries]:
    meter_points: list[MeterPoint] = []
    weather_points: list[WeatherPoint] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0)
        hdd = max(0.0, 18.3 - temp_c)
        cdd = max(0.0, temp_c - 18.3)
        usage = max(5.0, 100.0 + 4.0 * hdd + 2.5 * cdd - savings_offset)
        if step_day is not None and offset >= step_day:
            usage = max(5.0, usage + step_delta)
        meter_points.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
        weather_points.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))

    meter = MeterSeries(
        series_id=f"series-{site_id}-{start.isoformat()}",
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(meter_points),
    )
    weather = WeatherSeries(
        weather_series_id=f"weather-{site_id}-{start.isoformat()}",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="FIXTURE-STATION",
            latitude=43.0392,
            longitude=-76.1351,
            attribution="Test fixture derived series (unit test only)",
        ),
        start_date=start,
        end_date=start + timedelta(days=days),
        points=tuple(weather_points),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def _write_daily_csv(path: Path, start: date, days: int, *, base_kwh: float = 120.0) -> Path:
    lines = ["date,kwh"]
    for i in range(days):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{base_kwh + (i % 7)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _fake_summarize_weather(series: WeatherSeries) -> PeriodWeatherSummary:
    temps = [pt.temperature_c for pt in series.points if pt.temperature_c is not None]
    hdd = round(sum(max(0.0, 18.0 - t) for t in temps), 4)
    cdd = round(sum(max(0.0, t - 18.0) for t in temps), 4)
    return PeriodWeatherSummary(
        period_start=series.points[0].timestamp.date(),
        period_end=series.points[-1].timestamp.date(),
        observed_intervals=len(temps),
        expected_intervals=len(series.points),
        coverage_pct=round((len(temps) / len(series.points)) * 100.0, 2),
        mean_temp_c=round(sum(temps) / len(temps), 4) if temps else None,
        min_temp_c=round(min(temps), 4) if temps else None,
        max_temp_c=round(max(temps), 4) if temps else None,
        hdd_18c=hdd,
        cdd_18c=cdd,
    )


def _fake_compare_weather(
    pre_series: WeatherSeries, post_series: WeatherSeries
) -> WeatherComparisonSummary:
    pre = _fake_summarize_weather(pre_series)
    post = _fake_summarize_weather(post_series)
    return WeatherComparisonSummary(
        pre=pre,
        post=post,
        mean_temp_delta_c=(
            round(post.mean_temp_c - pre.mean_temp_c, 4)
            if pre.mean_temp_c is not None and post.mean_temp_c is not None
            else None
        ),
        hdd_18c_delta=(
            round(post.hdd_18c - pre.hdd_18c, 4)
            if pre.hdd_18c is not None and post.hdd_18c is not None
            else None
        ),
        cdd_18c_delta=(
            round(post.cdd_18c - pre.cdd_18c, 4)
            if pre.cdd_18c is not None and post.cdd_18c is not None
            else None
        ),
        summary_note="Stub weather comparison for MCP unit tests.",
    )


def _fake_predict_counterfactual(
    _artifact: Any,
    post_series: MeterSeries,
    post_weather: WeatherSeries,
) -> tuple[EnergyTempPoint, ...]:
    temp_by_date = {wp.timestamp.date(): wp.temperature_c for wp in post_weather.points}
    return tuple(
        EnergyTempPoint(
            period="post",
            timestamp=pt.timestamp,
            observed_value=pt.value,
            temperature_c=temp_by_date.get(pt.timestamp.date()),
            counterfactual_value=(pt.value + 10.0) if pt.value is not None else None,
        )
        for pt in post_series.points
    )


def _fake_build_exploratory(
    *,
    payload_id: str,
    site_id: str,
    meter_profile: MeterProfile,
    weather_series: WeatherSeries | None = None,
    post_meter_profile: MeterProfile | None = None,
    post_weather_series: WeatherSeries | None = None,
    pre_weather_summary: PeriodWeatherSummary | None = None,
    post_weather_summary: PeriodWeatherSummary | None = None,
    weather_comparison: WeatherComparisonSummary | None = None,
    alignment_mode: str = "calendar_month_day",
    include_chart: bool = False,
) -> ExploratoryTrendPayload:
    del include_chart
    assert meter_profile.normalized_series is not None
    pre_temps = (
        {wp.timestamp.date(): wp.temperature_c for wp in weather_series.points}
        if weather_series is not None
        else {}
    )
    post_temps = (
        {wp.timestamp.date(): wp.temperature_c for wp in post_weather_series.points}
        if post_weather_series is not None
        else {}
    )
    raw_points = tuple(
        ExploratoryDataPoint(
            timestamp=pt.timestamp,
            observed_value=pt.value,
            temperature_c=pre_temps.get(pt.timestamp.date()),
        )
        for pt in meter_profile.normalized_series.points
    )
    post_raw_points: tuple[ExploratoryDataPoint, ...] = ()
    if post_meter_profile is not None and post_meter_profile.normalized_series is not None:
        post_raw_points = tuple(
            ExploratoryDataPoint(
                timestamp=pt.timestamp,
                observed_value=pt.value,
                temperature_c=post_temps.get(pt.timestamp.date()),
            )
            for pt in post_meter_profile.normalized_series.points
        )
    has_post = post_meter_profile is not None or len(post_raw_points) > 0
    return ExploratoryTrendPayload(
        payload_id=payload_id,
        site_id=site_id,
        generated_at=datetime(2025, 6, 1, tzinfo=UTC),
        meter_profile=meter_profile,
        raw_points=raw_points,
        post_meter_profile=post_meter_profile,
        post_raw_points=post_raw_points,
        pre_weather_summary=pre_weather_summary,
        post_weather_summary=post_weather_summary,
        weather_comparison=weather_comparison,
        alignment_mode=alignment_mode,
        comparison_disclaimer=EXPLORATORY_COMPARISON_DISCLAIMER if has_post else None,
        remediation_summary="Upload at least 12 complete baseline months.",
    )


def _fake_build_audit_comparison(
    *,
    comparison_id: str,
    site_id: str,
    baseline_profile: MeterProfile,
    reporting_profile: MeterProfile,
    pre_weather_summary: PeriodWeatherSummary,
    post_weather_summary: PeriodWeatherSummary,
    weather_comparison: WeatherComparisonSummary,
    goodness_of_fit: Any,
    savings: Any,
    nre_result: Any = None,
    pre_weather_series: WeatherSeries | None = None,
    post_energy_temp_points: tuple[EnergyTempPoint, ...] = (),
    alignment_mode: str = "calendar_month_day",
) -> AuditComparisonPayload:
    del pre_weather_series
    span_days = (reporting_profile.date_end - reporting_profile.date_start).days + 1
    is_partial = span_days < 365
    return AuditComparisonPayload(
        comparison_id=comparison_id,
        site_id=site_id,
        generated_at=datetime(2025, 6, 1, tzinfo=UTC),
        baseline_profile=baseline_profile,
        reporting_profile=reporting_profile,
        pre_weather_summary=pre_weather_summary,
        post_weather_summary=post_weather_summary,
        weather_comparison=weather_comparison,
        goodness_of_fit=goodness_of_fit,
        savings=savings,
        nre_result=nre_result,
        reporting_span_days=span_days,
        is_partial_reporting_period=is_partial,
        partial_reporting_note=(
            f"Partial reporting span of {span_days} days; no annual extrapolation applied."
            if is_partial
            else None
        ),
        alignment_mode=alignment_mode,
        energy_vs_temp_points=post_energy_temp_points,
    )


def _install_v2_2_stubs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    mapping: dict[tuple[str, str], Any] = {
        ("modules.weather", "summarize_weather_period"): _fake_summarize_weather,
        ("modules.weather", "compare_weather_periods"): _fake_compare_weather,
        ("modules.mv_engine", "predict_counterfactual_points"): _fake_predict_counterfactual,
        ("modules.reporting", "build_exploratory_trend_payload"): _fake_build_exploratory,
        ("modules.reporting", "build_audit_comparison_payload"): _fake_build_audit_comparison,
    }

    def _fake_lazy(module_name: str, attr_name: str) -> Any:
        calls.append((module_name, attr_name))
        return mapping[(module_name, attr_name)]

    monkeypatch.setattr("modules.mcp_server.server._lazy_import_attr", _fake_lazy)
    return calls


def test_compare_retrofit_periods_audit_ready_full_post(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _install_v2_2_stubs(monkeypatch)
    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="audit-full")
    post_meter, post_weather = _make_daily_pair(
        date(2024, 1, 1),
        365,
        site_id="audit-full",
        savings_offset=20.0,
        step_day=180,
        step_delta=50.0,
    )
    artifact_dir = tmp_path / "models"
    server = create_mcp_server(artifact_dir=artifact_dir)

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_meter.model_dump_json()),
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "pre_weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "rate_per_kwh": 0.15,
                    "co2_factor_kg_per_kwh": 0.2,
                    "run_nre_detection": True,
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.OK
    assert out.audit_ready is True
    assert out.exploratory_trend is None
    assert out.audit_comparison is not None
    assert out.baseline_model is not None
    assert out.baseline_model.model_type == ModelType.CALTRACK_DAILY
    assert out.audit_comparison.is_partial_reporting_period is False
    assert out.audit_comparison.nre_result is not None
    assert out.audit_comparison.energy_vs_temp_points
    assert (artifact_dir / f"{out.baseline_model.baseline_model_id}.json").exists()
    assert ("modules.mv_engine", "predict_counterfactual_points") in calls
    assert ("modules.reporting", "build_audit_comparison_payload") in calls


def test_compare_retrofit_periods_partial_post_stays_audit_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="audit-partial")
    post_meter, post_weather = _make_daily_pair(
        date(2024, 1, 1), 182, site_id="audit-partial", savings_offset=18.0
    )
    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_meter.model_dump_json()),
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "pre_weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.OK
    assert out.audit_ready is True
    assert out.exploratory_trend is None
    assert out.audit_comparison is not None
    assert out.audit_comparison.is_partial_reporting_period is True
    assert out.audit_comparison.partial_reporting_note is not None
    assert out.audit_comparison.reporting_span_days == 182


def test_compare_retrofit_periods_insufficient_pre_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_csv = _write_daily_csv(tmp_path / "syracuse_pre.csv", date(2023, 1, 1), 200)
    post_csv = _write_daily_csv(tmp_path / "syracuse_post.csv", date(2024, 1, 1), 365)
    _, pre_weather = _make_daily_pair(date(2023, 1, 1), 200, site_id="syracuse")
    _, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="syracuse")
    artifact_dir = tmp_path / "models"
    server = create_mcp_server(artifact_dir=artifact_dir)

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {"file_path": str(pre_csv)},
                    "post_profile_input": {"file_path": str(post_csv)},
                    "pre_weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "site_id": "syracuse-site",
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.audit_ready is False
    assert out.audit_comparison is None
    assert out.baseline_model is None
    assert out.exploratory_trend is not None
    assert out.exploratory_trend.post_meter_profile is not None
    assert out.exploratory_trend.weather_comparison is not None
    assert out.exploratory_trend.comparison_disclaimer == EXPLORATORY_COMPARISON_DISCLAIMER
    assert not artifact_dir.exists() or not any(artifact_dir.iterdir())

    dumped = out.exploratory_trend.model_dump()
    for forbidden in (
        "avoided_kwh",
        "counterfactual_kwh",
        "savings_pct",
        "cost_saved",
        "co2_saved_kg",
        "kwh_delta",
        "usage_delta",
    ):
        assert forbidden not in dumped


def test_compare_retrofit_periods_opendsm_insufficient_marks_profile_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="opendsm-dq")
    post_meter, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="opendsm-dq")

    monkeypatch.setattr(
        "modules.mcp_server.server.mv_fit_baseline",
        lambda _req: FitBaselineOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            baseline_model=None,
            error_message="OpenDSM disqualified model: insufficient temperature coverage.",
        ),
    )
    artifact_dir = tmp_path / "models"
    server = create_mcp_server(artifact_dir=artifact_dir)

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_meter.model_dump_json()),
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "pre_weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.audit_ready is False
    assert out.audit_comparison is None
    assert out.baseline_model is None
    assert out.exploratory_trend is not None
    assert out.exploratory_trend.meter_profile.sufficiency.passed is False
    assert not artifact_dir.exists()


def test_build_exploratory_trend_dual_period_forwards_weather_summaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _install_v2_2_stubs(monkeypatch)
    pre_csv = _write_daily_csv(tmp_path / "pre_short.csv", date(2023, 1, 1), 200)
    post_csv = _write_daily_csv(tmp_path / "post_full.csv", date(2024, 1, 1), 365)
    _, pre_weather = _make_daily_pair(date(2023, 1, 1), 200, site_id="dual-exp")
    _, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="dual-exp")
    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> ExploratoryTrendPayload:
        async with Client(server) as client:
            pre_res = await client.call_tool("profile_meter_file", {"file_path": str(pre_csv)})
            assert pre_res.structured_content is not None
            pre_prof = pre_res.structured_content["profile"]
            post_res = await client.call_tool("profile_meter_file", {"file_path": str(post_csv)})
            assert post_res.structured_content is not None
            post_prof = post_res.structured_content["profile"]
            res = await client.call_tool(
                "build_exploratory_trend",
                {
                    "payload_id": "exp-dual-1",
                    "site_id": "dual-exp",
                    "meter_profile": pre_prof,
                    "weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_meter_profile": post_prof,
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "alignment_mode": "elapsed_day",
                },
            )
            assert res.structured_content is not None
            return ExploratoryTrendPayload.model_validate(res.structured_content)

    payload = asyncio.run(_run())
    assert payload.alignment_mode == "elapsed_day"
    assert payload.pre_weather_summary is not None
    assert payload.post_weather_summary is not None
    assert payload.weather_comparison is not None
    assert payload.comparison_disclaimer == EXPLORATORY_COMPARISON_DISCLAIMER
    assert calls.count(("modules.weather", "summarize_weather_period")) == 1
    assert calls.count(("modules.weather", "compare_weather_periods")) == 1
    assert calls.count(("modules.reporting", "build_exploratory_trend_payload")) == 1


def test_compare_retrofit_periods_fetches_weather_with_station_matching(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="cascade-site")
    post_meter, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="cascade-site")
    cascade_calls: list[date] = []

    def _fake_cascade(req: Any) -> FetchWeatherOutput:
        cascade_calls.append(req.start_date)
        return FetchWeatherOutput(
            status=ToolStatus.OK,
            weather_series=pre_weather if req.start_date.year == 2023 else post_weather,
        )

    monkeypatch.setattr("modules.mcp_server.server.weather_fetch_with_cascade", _fake_cascade)
    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_meter.model_dump_json()),
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "location": {"latitude": 43.0392, "longitude": -76.1351},
                    "enable_station_matching": True,
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.OK
    assert out.audit_ready is True
    assert len(cascade_calls) == 2


def test_compare_retrofit_periods_remote_inline_base64_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_csv = _write_daily_csv(tmp_path / "pre_inline.csv", date(2023, 1, 1), 200)
    post_csv = _write_daily_csv(tmp_path / "post_inline.csv", date(2024, 1, 1), 365)
    pre_b64 = base64.b64encode(pre_csv.read_bytes()).decode("ascii")
    post_b64 = base64.b64encode(post_csv.read_bytes()).decode("ascii")
    _, pre_weather = _make_daily_pair(date(2023, 1, 1), 200, site_id="remote-inline")
    _, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="remote-inline")

    cfg = RemoteSecurityConfig(remote_mode=True, api_keys=frozenset({"sk-test-v22"}))
    server = create_mcp_server(remote_mode=True, security_config=cfg)

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {
                        "inline_content_base64": pre_b64,
                        "filename": "pre.csv",
                    },
                    "post_profile_input": {
                        "inline_content_base64": post_b64,
                        "filename": "post.csv",
                    },
                    "pre_weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.audit_ready is False
    assert out.exploratory_trend is not None
    assert not Path(out.exploratory_trend.meter_profile.file_path).exists()
    assert out.exploratory_trend.post_meter_profile is not None
    assert not Path(out.exploratory_trend.post_meter_profile.file_path).exists()


def test_compare_retrofit_periods_rejects_mismatched_granularity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_v2_2_stubs(monkeypatch)
    pre_meter, _ = _make_daily_pair(date(2023, 1, 1), 365, site_id="mismatch")
    monthly_csv = tmp_path / "monthly.csv"
    lines = ["date,kwh"] + [f"2024-{m:02d}-01,{1000 + m * 10}" for m in range(1, 13)]
    monthly_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_meter.model_dump_json()),
                    "post_profile_input": {"file_path": str(monthly_csv)},
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.VALIDATION_ERROR
    assert out.audit_ready is False
    assert out.error_message is not None
