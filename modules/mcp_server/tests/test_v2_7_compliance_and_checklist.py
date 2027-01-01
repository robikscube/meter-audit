"""Gate 2.7 tests for v2.7.0 screening parameters, static factor checklist, and tool parity."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

import modules.mcp_server.server as mcp_server_mod
from contracts import (
    AshraeG14Thresholds,
    CompareRetrofitPeriodsOutput,
    DetectNreInput,
    DetectNreOutput,
    EnergyUnit,
    EvaluateFitInput,
    EvaluateFitOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    ListPreAuditFlagsOutput,
    MeterPoint,
    MeterSeries,
    NreDetectionResult,
    PreAuditFlagsLog,
    RecordStaticFactorChecklistOutput,
    SavePreAuditFlagOutput,
    StaticFactorChecklist,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from deploy.mcpb.build_mcpb import EXPECTED_TOOL_NAMES, MANIFEST_PATH, validate_mcpb_manifest
from modules.mcp_server import create_mcp_server
from modules.mcp_server.tests.test_mcp_server import EXPECTED_TOOLS
from modules.mv_engine import detect_nre as orig_mv_detect_nre
from modules.mv_engine import evaluate_fit as orig_mv_evaluate_fit


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_checklist(
    *,
    checklist_id: str = "chk-001",
    site_id: str = "site-alpha",
    program_profile: str = "ieso_epp_v1_2_2",
    renovations_status: str = "no",
    renovations_notes: str = "No capital work planned.",
    solar_status: str = "no",
    solar_notes: str = "",
    disqualifier_risk_detected: bool = False,
    summary_note: str | None = "Pre-retrofit intake completed with facilities manager.",
) -> dict[str, Any]:
    return {
        "checklist_id": checklist_id,
        "site_id": site_id,
        "program_profile": program_profile,
        "recorded_at": "2026-05-01T14:30:00+00:00",
        "upcoming_24mo_renovations": {
            "status": renovations_status,
            "notes": renovations_notes,
        },
        "occupancy_or_shift_changes": {"status": "no", "notes": "Stable 1-shift schedule."},
        "planned_solar_pv_or_ev": {"status": solar_status, "notes": solar_notes},
        "fuel_switching_boundaries": {"status": "no", "notes": "Electric-only scope."},
        "pos_rebate_clawback_conflicts": {"status": "unknown", "notes": "Verify LED invoice."},
        "disqualifier_risk_detected": disqualifier_risk_detected,
        "summary_note": summary_note,
    }


def _make_flag(
    flag_id: str = "flag-001",
    *,
    site_id: str | None = "site-alpha",
    note: str = "Review May 2023 meter gap.",
) -> dict[str, Any]:
    return {
        "flag_id": flag_id,
        "site_id": site_id,
        "target_type": "chart_range",
        "target_id": "span-01",
        "target_label": "May 2023 Gap",
        "start_date": "2023-05-01",
        "end_date": "2023-05-10",
        "category": "gap",
        "note": note,
        "created_at": "2026-05-01T12:00:00+00:00",
        "source_file": "logs/pre_audit_flags.json",
    }


def _make_daily_pair(
    start: date,
    days: int,
    *,
    site_id: str,
    savings_offset: float = 0.0,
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
        meter_points.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
        weather_points.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))

    end_date = start + timedelta(days=days)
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
            latitude=43.6532,
            longitude=-79.3832,
            attribution="Test fixture derived series (unit test only)",
        ),
        start_date=start,
        end_date=end_date,
        points=tuple(weather_points),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def test_lockstep_four_way_tool_registry_parity(tmp_path: Path) -> None:
    """Verify server.py, manifest.json, build_mcpb.py, and test_mcp_server.py match identically."""
    server = create_mcp_server(workspace_dir=tmp_path)

    async def _list_names() -> set[str]:
        async with Client(server) as client:
            listed = await client.list_tools()
            return {tool.name for tool in listed.tools}

    server_tools = asyncio.run(_list_names())
    manifest = validate_mcpb_manifest(MANIFEST_PATH)
    manifest_tools = {t["name"] for t in manifest["tools"]}

    assert len(server_tools) == 23
    assert "ingest_raw_document" in server_tools
    assert "open_review_board" in server_tools
    assert "record_static_factor_checklist" in server_tools
    assert "export_review_artifact" in server_tools
    assert server_tools == EXPECTED_TOOLS
    assert server_tools == set(EXPECTED_TOOL_NAMES)
    assert server_tools == manifest_tools


def test_record_static_factor_checklist_persists_and_coexists_with_flags(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    raw_file = workspace / "raw" / "bills.csv"
    raw_file.parent.mkdir(parents=True)
    raw_file.write_text("date,kwh\n2023-01-01,100.0\n", encoding="utf-8")
    raw_sha_before = _sha256_file(raw_file)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            # 1. Save a Bluebeam flag first.
            flag_res = await client.call_tool(
                "save_pre_audit_flag",
                {"flag": _make_flag("flag-001", note="Prior Bluebeam flag.")},
            )
            flag_out = SavePreAuditFlagOutput.model_validate(flag_res.structured_content)
            assert flag_out.status == ToolStatus.OK
            assert flag_out.total_flags == 1

            # 2. Record static factor checklist -> must preserve prior flag non-destructively.
            chk_res = await client.call_tool(
                "record_static_factor_checklist",
                {
                    "checklist": _make_checklist(
                        checklist_id="chk-risk-01",
                        renovations_status="yes",
                        renovations_notes="Chiller | roof replacement\nQ4 2026",
                        disqualifier_risk_detected=True,
                    )
                },
            )
            chk_out = RecordStaticFactorChecklistOutput.model_validate(chk_res.structured_content)
            assert chk_out.status == ToolStatus.OK
            assert chk_out.checklist is not None
            assert chk_out.checklist.disqualifier_risk_detected is True
            assert chk_out.flags_json_path is not None
            assert chk_out.checklist_md_path is not None

            flags_json = workspace / "logs" / "pre_audit_flags.json"
            checklist_md = workspace / "logs" / "pre_audit_checklist.md"
            assert flags_json.is_file()
            assert checklist_md.is_file()

            raw_json = json.loads(flags_json.read_text(encoding="utf-8"))
            assert len(raw_json["flags"]) == 1
            assert raw_json["flags"][0]["flag_id"] == "flag-001"
            parsed_chk = StaticFactorChecklist.model_validate(raw_json["static_factor_checklist"])
            assert parsed_chk.checklist_id == "chk-risk-01"
            assert parsed_chk.disqualifier_risk_detected is True

            md_text = checklist_md.read_text(encoding="utf-8")
            assert "# Pre-Audit Review Checklist" in md_text
            assert "flag-001" in md_text
            assert "Prior Bluebeam flag." in md_text
            assert "## Pre-Retrofit Static Factor & Disqualifier Checklist" in md_text
            assert "chk-risk-01" in md_text
            assert "ieso_epp_v1_2_2" in md_text
            assert "`YES`" in md_text
            assert "Chiller \\| roof replacement Q4 2026" in md_text

            # 3. list_pre_audit_flags still succeeds cleanly with checklist present in JSON.
            list_res = await client.call_tool("list_pre_audit_flags", {})
            list_out = ListPreAuditFlagsOutput.model_validate(list_res.structured_content)
            assert list_out.status == ToolStatus.OK
            assert [f.flag_id for f in list_out.flags] == ["flag-001"]

            # 4. Saving a second Bluebeam flag preserves static_factor_checklist in both files.
            flag2_res = await client.call_tool(
                "save_pre_audit_flag",
                {"flag": _make_flag("flag-002", note="Second Bluebeam flag.")},
            )
            flag2_out = SavePreAuditFlagOutput.model_validate(flag2_res.structured_content)
            assert flag2_out.status == ToolStatus.OK
            assert flag2_out.total_flags == 2

            raw_json_after = json.loads(flags_json.read_text(encoding="utf-8"))
            assert [f["flag_id"] for f in raw_json_after["flags"]] == ["flag-001", "flag-002"]
            assert raw_json_after["static_factor_checklist"]["checklist_id"] == "chk-risk-01"

            md_after = checklist_md.read_text(encoding="utf-8")
            assert "flag-001" in md_after
            assert "flag-002" in md_after
            assert "chk-risk-01" in md_after

    asyncio.run(_run())
    assert _sha256_file(raw_file) == raw_sha_before


def test_record_static_factor_checklist_standalone_without_prior_flags(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            res = await client.call_tool(
                "record_static_factor_checklist",
                {"checklist": _make_checklist(checklist_id="chk-clean-01")},
            )
            out = RecordStaticFactorChecklistOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.OK
            assert out.checklist is not None
            assert out.checklist.disqualifier_risk_detected is False

            flags_json = workspace / "logs" / "pre_audit_flags.json"
            data = json.loads(flags_json.read_text(encoding="utf-8"))
            assert data["flags"] == []
            assert data["static_factor_checklist"]["checklist_id"] == "chk-clean-01"
            PreAuditFlagsLog.model_validate(
                {k: v for k, v in data.items() if k != "static_factor_checklist"}
            )

            md = (workspace / "logs" / "pre_audit_checklist.md").read_text(encoding="utf-8")
            assert "_No pre-audit flags recorded yet._" in md
            assert "`NO`" in md
            assert "chk-clean-01" in md

    asyncio.run(_run())


def test_record_static_factor_checklist_fails_closed_on_security_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # 1. workspace_dir unset -> VALIDATION_ERROR.
    no_ws_server = create_mcp_server()

    async def _run_no_ws() -> None:
        async with Client(no_ws_server) as client:
            res = await client.call_tool(
                "record_static_factor_checklist",
                {"checklist": _make_checklist()},
            )
            out = RecordStaticFactorChecklistOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.checklist is None

    asyncio.run(_run_no_ws())

    # 2. remote_mode=True -> VALIDATION_ERROR.
    remote_server = create_mcp_server(remote_mode=True, workspace_dir=workspace)

    async def _run_remote() -> None:
        async with Client(remote_server) as client:
            res = await client.call_tool(
                "record_static_factor_checklist",
                {"checklist": _make_checklist()},
            )
            out = RecordStaticFactorChecklistOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.error_message is not None
            assert "remote mode" in out.error_message.lower()

    asyncio.run(_run_remote())

    # 3. Corrupt logs/pre_audit_flags.json fails closed without clobbering.
    ws_server = create_mcp_server(workspace_dir=workspace)
    logs_dir = workspace / "logs"
    logs_dir.mkdir(parents=True)
    flags_file = logs_dir / "pre_audit_flags.json"
    flags_file.write_text("{corrupt", encoding="utf-8")

    async def _run_corrupt() -> None:
        async with Client(ws_server) as client:
            res = await client.call_tool(
                "record_static_factor_checklist",
                {"checklist": _make_checklist()},
            )
            out = RecordStaticFactorChecklistOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.checklist is None

    asyncio.run(_run_corrupt())
    assert flags_file.read_text(encoding="utf-8") == "{corrupt"
    flags_file.unlink()

    # 4. Symlink escape on logs/ caught via mocked Path.resolve.
    outside_logs = tmp_path / "outside_logs"
    outside_logs.mkdir()
    orig_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self == logs_dir:
            return outside_logs
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)

    async def _run_symlink() -> None:
        async with Client(ws_server) as client:
            res = await client.call_tool(
                "record_static_factor_checklist",
                {"checklist": _make_checklist()},
            )
            out = RecordStaticFactorChecklistOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.checklist is None

    asyncio.run(_run_symlink())
    monkeypatch.setattr(Path, "resolve", orig_resolve)


def test_v2_7_parameter_plumbing_on_evaluate_fit_and_detect_nre(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify evaluate_fit and detect_nre forward all v2.7.0 contract fields verbatim."""
    captured_eval: list[EvaluateFitInput] = []
    captured_nre: list[DetectNreInput] = []

    def _stub_evaluate_fit(req: EvaluateFitInput) -> EvaluateFitOutput:
        captured_eval.append(req)
        return EvaluateFitOutput(
            status=ToolStatus.OK,
            fit_result=GoodnessOfFitResult(
                baseline_model_id=req.baseline_model_id,
                granularity=Granularity.DAILY,
                cv_rmse=0.12,
                nmbe=0.002,
                r_squared=0.88,
                n_observations=365,
                thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
                passes_ashrae_g14=True,
                diagnostic_flags=(),
            ),
        )

    def _stub_detect_nre(req: DetectNreInput) -> DetectNreOutput:
        captured_nre.append(req)
        return DetectNreOutput(
            status=ToolStatus.OK,
            nre_result=NreDetectionResult(
                baseline_model_id=req.baseline_model_id,
                granularity=Granularity.DAILY,
                method=req.method,
                penalty_value=3.0,
                min_segment_size=14,
                n_observations=365,
                change_points=(),
                nre_detected=False,
                diagnostic_summary="Mocked v2.7.0 detect_nre clean.",
            ),
        )

    monkeypatch.setattr(mcp_server_mod, "mv_evaluate_fit", _stub_evaluate_fit)
    monkeypatch.setattr(mcp_server_mod, "mv_detect_nre", _stub_detect_nre)

    post_meter, post_weather = _make_daily_pair(date(2024, 1, 1), 365, site_id="plumb-site")
    server = create_mcp_server(workspace_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            eval_res = await client.call_tool(
                "evaluate_fit",
                {
                    "baseline_model_id": "model-v27-01",
                    "program_profile": "ens_p4p",
                    "target_savings_pct": 12.5,
                    "annual_baseline_mwh": 1500.0,
                    "nre_excluded_pct": 5.0,
                    "iv_coverage_pct": 98.5,
                    "excluded_data_pct": 3.0,
                    "has_net_export_solar": True,
                },
            )
            eval_out = EvaluateFitOutput.model_validate(eval_res.structured_content)
            assert eval_out.status == ToolStatus.OK

            nre_res = await client.call_tool(
                "detect_nre",
                {
                    "baseline_model_id": "model-v27-01",
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "apply_lbnl_rule_1": False,
                    "rule1_slope_threshold": 0.85,
                    "rule1_min_segment_days": 21,
                    "rule1_proximity_k": 3.0,
                },
            )
            nre_out = DetectNreOutput.model_validate(nre_res.structured_content)
            assert nre_out.status == ToolStatus.OK

    asyncio.run(_run())

    assert len(captured_eval) == 1
    ev = captured_eval[0]
    assert ev.program_profile == "ens_p4p"
    assert ev.target_savings_pct == 12.5
    assert ev.annual_baseline_mwh == 1500.0
    assert ev.nre_excluded_pct == 5.0
    assert ev.iv_coverage_pct == 98.5
    assert ev.excluded_data_pct == 3.0
    assert ev.has_net_export_solar is True

    assert len(captured_nre) == 1
    nr = captured_nre[0]
    assert nr.apply_lbnl_rule_1 is False
    assert nr.rule1_slope_threshold == 0.85
    assert nr.rule1_min_segment_days == 21
    assert nr.rule1_proximity_k == 3.0


def test_compare_retrofit_periods_forwards_v2_7_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify compare_retrofit_periods forwards program_profile, target_savings_pct, and Rule 1."""
    captured_eval: list[EvaluateFitInput] = []
    captured_nre: list[DetectNreInput] = []

    def _spy_eval(req: EvaluateFitInput) -> EvaluateFitOutput:
        captured_eval.append(req)
        return orig_mv_evaluate_fit(req)

    def _spy_nre(req: DetectNreInput) -> DetectNreOutput:
        captured_nre.append(req)
        return orig_mv_detect_nre(req)

    monkeypatch.setattr(mcp_server_mod, "mv_evaluate_fit", _spy_eval)
    monkeypatch.setattr(mcp_server_mod, "mv_detect_nre", _spy_nre)

    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="cmp-v27")
    post_meter, post_weather = _make_daily_pair(
        date(2024, 1, 1), 365, site_id="cmp-v27", savings_offset=20.0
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
                    "program_profile": "hq_sge_sem",
                    "target_savings_pct": 8.0,
                    "run_nre_detection": True,
                    "apply_lbnl_rule_1": False,
                },
            )
            assert res.structured_content is not None
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.OK, out.error_message
    assert out.audit_ready is True
    assert len(captured_eval) == 1
    assert captured_eval[0].program_profile == "hq_sge_sem"
    assert captured_eval[0].target_savings_pct == 8.0
    assert len(captured_nre) == 1
    assert captured_nre[0].apply_lbnl_rule_1 is False
