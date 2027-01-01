"""Gate 2.6 tests for SEP-1865 MCP App resource, metadata, pagination, and flag tools."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pytest
from mcp import Client

from contracts import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    DeletePreAuditFlagOutput,
    ExploratoryTrendPayload,
    FuelType,
    ListPreAuditFlagsOutput,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    PreAuditFlag,
    PreAuditFlagsLog,
    ProfileMeterFileOutput,
    SavePreAuditFlagOutput,
    ToolStatus,
)
from modules.mcp_server import create_mcp_server
from modules.mcp_server.app_tools import (
    MAX_PAGINATED_PAYLOAD_BYTES,
    get_review_board_resource_meta,
    paginate_meter_rows_impl,
    render_review_board_html_safe,
)

LINKED_UI_TOOLS = {
    "open_review_board",
}
NON_UI_DOMAIN_TOOLS = {
    "compare_retrofit_periods",
    "build_exploratory_trend",
    "calculate_savings",
}
APP_ONLY_TOOLS = {
    "paginate_meter_rows",
    "save_pre_audit_flag",
    "list_pre_audit_flags",
    "delete_pre_audit_flag",
    "export_review_artifact",
}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_large_csv(path: Path, row_count: int = 1600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["date,kwh,peak_kw,temp_c,status,note"]
    start = date(2020, 1, 1)
    for i in range(row_count):
        day = start + timedelta(days=i)
        if i % 50 == 0:
            lines.append(f"{day.isoformat()},NaN,,{-5.0 + (i % 25)},dropout,sensor_gap_{i}")
        elif i % 30 == 0:
            lines.append(f"{day.isoformat()},,,{10.0 + (i % 15)},,missing_val_{i}")
        elif i % 40 == 0:
            val = 500.0 + i
            lines.append(
                f"{day.isoformat()},{val:.2f},{45.0 + (i % 10):.1f},{5.0},outlier,spike_{i}"
            )
        else:
            val = 100.0 + (i % 100) * 1.5
            peak = 20.0 + (i % 25)
            temp = -10.0 + (i % 35)
            lines.append(f"{day.isoformat()},{val:.2f},{peak:.1f},{temp:.1f},ok,normal_{i}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_flag(
    flag_id: str = "flag-001",
    *,
    site_id: str | None = "site-alpha",
    note: str = "Investigate 57-day zero dropout span.",
    created_at: str = "2026-04-01T12:00:00+00:00",
    category: str = "gap",
) -> dict[str, Any]:
    return {
        "flag_id": flag_id,
        "site_id": site_id,
        "target_type": "chart_range",
        "target_id": "span-dropout-01",
        "target_label": "Apr–May 2022 HVAC Dropout",
        "start_date": "2022-04-06",
        "end_date": "2022-06-01",
        "category": category,
        "note": note,
        "created_at": created_at,
        "source_file": "logs/pre_audit_flags.json",
    }


def test_resource_registration_mime_and_empty_csp(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            listed = await client.list_resources()
            matching = [r for r in listed.resources if str(r.uri) == MCP_APP_RESOURCE_URI]
            assert len(matching) == 1
            res = matching[0]
            assert res.mime_type == MCP_APP_MIME_TYPE
            assert res.meta is not None
            ui_meta = res.meta["ui"]
            assert ui_meta["prefersBorder"] is True
            csp = ui_meta["csp"]
            assert csp == {
                "connectDomains": [],
                "resourceDomains": [],
                "frameDomains": [],
                "baseUriDomains": [],
            }

            read_result = await client.read_resource(MCP_APP_RESOURCE_URI)
            assert len(read_result.contents) == 1
            content = read_result.contents[0]
            assert content.mime_type == MCP_APP_MIME_TYPE
            assert content.meta is not None
            assert content.meta["ui"]["csp"]["connectDomains"] == []
            assert hasattr(content, "text")
            assert "<html" in content.text.lower()

    asyncio.run(_run())


def test_lazy_import_fallback_when_mcp_app_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_import = importlib.import_module

    def _block_mcp_app(name: str, package: str | None = None) -> Any:
        if name == "modules.mcp_app" or name.startswith("modules.mcp_app."):
            raise ImportError("Simulated missing modules.mcp_app")
        return orig_import(name, package)

    monkeypatch.delitem(sys.modules, "modules.mcp_app", raising=False)
    monkeypatch.setattr(importlib, "import_module", _block_mcp_app)

    meta = get_review_board_resource_meta()
    assert meta == {
        "ui": {
            "csp": {
                "connectDomains": [],
                "resourceDomains": [],
                "frameDomains": [],
                "baseUriDomains": [],
            },
            "prefersBorder": True,
        }
    }
    html = render_review_board_html_safe()
    assert "color-scheme" in html
    assert "background: transparent" in html
    assert "https://" not in html
    assert "http://" not in html


def test_tool_meta_visibility_and_resource_uri(tmp_path: Path) -> None:
    server = create_mcp_server(workspace_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            listed = await client.list_tools()
            assert len(listed.tools) == 23
            by_name = {tool.name: tool for tool in listed.tools}

            for linked_name in LINKED_UI_TOOLS:
                tool = by_name[linked_name]
                assert tool.meta is not None, f"{linked_name} missing meta"
                assert tool.meta["ui"]["resourceUri"] == MCP_APP_RESOURCE_URI
                assert "visibility" not in tool.meta["ui"]

            for domain_name in NON_UI_DOMAIN_TOOLS:
                tool = by_name[domain_name]
                ui_meta = (tool.meta or {}).get("ui") if isinstance(tool.meta, dict) else None
                assert not (isinstance(ui_meta, dict) and "resourceUri" in ui_meta), (
                    f"Non-payload domain tool {domain_name!r} must not carry meta.ui.resourceUri"
                )

            for app_name in APP_ONLY_TOOLS:
                tool = by_name[app_name]
                assert tool.meta is not None, f"{app_name} missing meta"
                assert tool.meta["ui"]["visibility"] == ["app"]
                assert tool.meta["ui"]["resourceUri"] == MCP_APP_RESOURCE_URI

    asyncio.run(_run())


def test_progressive_enhancement_non_apps_client(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    raw_csv = workspace / "raw" / "partial.csv"
    raw_csv.parent.mkdir(parents=True)
    lines = ["date,kwh"]
    start = date(2023, 1, 1)
    for i in range(180):
        lines.append(f"{(start + timedelta(days=i)).isoformat()},{110.0 + (i % 7)}")
    raw_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            prof_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": "raw/partial.csv"},
            )
            prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)
            assert prof_out.profile is not None

            exp_res = await client.call_tool(
                "build_exploratory_trend",
                {
                    "payload_id": "exp-v26-check",
                    "site_id": "site-partial",
                    "meter_profile": json.loads(prof_out.profile.model_dump_json()),
                },
            )
            assert exp_res.content
            assert exp_res.structured_content is not None
            payload = ExploratoryTrendPayload.model_validate(exp_res.structured_content)
            assert payload.audit_status == "NOT_AUDIT_READY"
            assert payload.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
            assert payload.export_certified_report_allowed is False
            assert len(json.dumps(exp_res.structured_content).encode("utf-8")) < (
                MAX_PAGINATED_PAYLOAD_BYTES
            )

    asyncio.run(_run())


def test_paginate_meter_rows_large_csv_filter_sort_and_xlsx(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    csv_path = _write_large_csv(workspace / "raw" / "ami_1600.csv", row_count=1600)
    raw_hash_before = _sha256_file(csv_path)

    xlsx_path = workspace / "raw" / "gas_bills.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Period Start", "Period End", "Therms", "Temp F", "Status", "Note"])
    ws.append(["2023-01-01", "2023-01-31", 420.5, 32.0, "ok", "January bill"])
    ws.append(["2023-02-01", "2023-02-28", None, 41.0, "estimated", "Missing read"])
    wb.save(xlsx_path)
    wb.close()

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            # First page of 1,600 rows (default limit=100).
            p1_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/ami_1600.csv", "offset": 0, "limit": 100},
            )
            p1 = PaginateMeterRowsOutput.model_validate(p1_res.structured_content)
            assert p1.status == ToolStatus.OK
            assert p1.total_rows == 1600
            assert len(p1.rows) == 100
            assert p1.has_more is True
            assert len(p1.model_dump_json().encode("utf-8")) < MAX_PAGINATED_PAYLOAD_BYTES

            # Last page past 1,500.
            plast_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/ami_1600.csv", "offset": 1500, "limit": 200},
            )
            plast = PaginateMeterRowsOutput.model_validate(plast_res.structured_content)
            assert plast.status == ToolStatus.OK
            assert plast.total_rows == 1600
            assert len(plast.rows) == 100
            assert plast.has_more is False

            # Status filter + descending consumption sort (nulls last).
            flt_res = await client.call_tool(
                "paginate_meter_rows",
                {
                    "file_path": "raw/ami_1600.csv",
                    "status_filter": "outlier",
                    "sort_by": "consumption_value",
                    "sort_dir": "desc",
                    "limit": 50,
                },
            )
            flt = PaginateMeterRowsOutput.model_validate(flt_res.structured_content)
            assert flt.status == ToolStatus.OK
            assert flt.total_rows > 0
            assert all(row.status == "outlier" for row in flt.rows)
            vals = [row.consumption_value for row in flt.rows if row.consumption_value is not None]
            assert vals == sorted(vals, reverse=True)

            # Search query on allowlisted status + nulls-last ordering on consumption_value.
            srch_res = await client.call_tool(
                "paginate_meter_rows",
                {
                    "file_path": "raw/ami_1600.csv",
                    "search_query": "dropout",
                    "sort_by": "consumption_value",
                    "sort_dir": "asc",
                    "limit": 20,
                },
            )
            srch = PaginateMeterRowsOutput.model_validate(srch_res.structured_content)
            assert srch.status == ToolStatus.OK
            assert srch.total_rows > 0
            assert all(row.status == "dropout" for row in srch.rows)
            assert all(row.consumption_value is None for row in srch.rows)
            assert all(row.source_note == "" for row in srch.rows)

            # Fuel filter yields zero for electricity-only CSV.
            gas_empty_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/ami_1600.csv", "fuel_type": "natural_gas"},
            )
            gas_empty = PaginateMeterRowsOutput.model_validate(gas_empty_res.structured_content)
            assert gas_empty.status == ToolStatus.OK
            assert gas_empty.total_rows == 0
            assert gas_empty.rows == ()
            assert gas_empty.has_more is False

            # Excel gas bill parsing + Fahrenheit -> Celsius conversion.
            xlsx_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/gas_bills.xlsx", "fuel_type": "natural_gas"},
            )
            xlsx_out = PaginateMeterRowsOutput.model_validate(xlsx_res.structured_content)
            assert xlsx_out.status == ToolStatus.OK
            assert xlsx_out.total_rows == 2
            assert xlsx_out.rows[0].fuel_type == FuelType.NATURAL_GAS
            assert xlsx_out.rows[0].unit.value == "therms"
            assert xlsx_out.rows[0].avg_temperature_c == pytest.approx(0.0)
            assert xlsx_out.rows[1].consumption_value is None
            assert xlsx_out.rows[1].status == "estimated"
            assert xlsx_out.rows[1].avg_temperature_c == pytest.approx(5.0)

            # Limit > 1000 rejected cleanly.
            bad_limit_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/ami_1600.csv", "limit": 1001},
            )
            bad_limit = PaginateMeterRowsOutput.model_validate(bad_limit_res.structured_content)
            assert bad_limit.status == ToolStatus.VALIDATION_ERROR

    asyncio.run(_run())
    assert _sha256_file(csv_path) == raw_hash_before


def test_paginate_meter_rows_enforces_strict_1mib_budget_and_shrinks(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    big_csv = workspace / "raw" / "wide_notes.csv"
    big_csv.parent.mkdir(parents=True)
    note_20k = "x" * 20_000
    lines = ["date,kwh,note"]
    start = date(2024, 1, 1)
    for i in range(80):
        lines.append(f"{(start + timedelta(days=i)).isoformat()},{100.0 + i},{note_20k}")
    big_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Free-text note column is dropped by v2.8.3 allowlist; test binary-search budget shrink.
    out = paginate_meter_rows_impl(
        PaginateMeterRowsInput(file_path="raw/wide_notes.csv", offset=0, limit=80),
        workspace_dir=workspace,
        max_bytes=2_000,
    )
    assert out.status == ToolStatus.OK
    assert out.total_rows == 80
    assert 0 < len(out.rows) < 80
    assert out.has_more is True
    assert all(r.source_note == "" for r in out.rows)
    assert len(out.model_dump_json().encode("utf-8")) < 2_000

    # Even a single row larger than budget must fail closed with VALIDATION_ERROR.
    single_row_csv = workspace / "raw" / "single_row.csv"
    single_row_csv.write_text(
        "date,kwh,note\n2024-01-01,100.0,ignored_free_text\n",
        encoding="utf-8",
    )
    too_big = paginate_meter_rows_impl(
        PaginateMeterRowsInput(file_path="raw/single_row.csv", offset=0, limit=10),
        workspace_dir=workspace,
        max_bytes=50,
    )
    assert too_big.status == ToolStatus.VALIDATION_ERROR
    assert too_big.rows == ()
    assert too_big.error_message is not None
    assert "budget" in too_big.error_message.lower()

    # CSV bomb (>128 KiB single field) also fails closed cleanly via csv.field_size_limit.
    huge_row_csv = workspace / "raw" / "huge_single.csv"
    huge_row_csv.write_text(
        f"date,kwh,note\n2024-01-01,100.0,{'z' * (131_072 + 100)}\n",
        encoding="utf-8",
    )
    csv_bomb = paginate_meter_rows_impl(
        PaginateMeterRowsInput(file_path="raw/huge_single.csv", offset=0, limit=10),
        workspace_dir=workspace,
    )
    assert csv_bomb.status == ToolStatus.VALIDATION_ERROR
    assert csv_bomb.rows == ()


def test_save_and_list_pre_audit_flags_eager_atomic_and_non_destructive(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    raw_file = workspace / "raw" / "meter.csv"
    raw_file.parent.mkdir(parents=True)
    raw_file.write_text("date,kwh\n2022-04-06,0.0\n", encoding="utf-8")
    raw_sha_before = _sha256_file(raw_file)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            # Initially empty -> status=ok, flags=().
            empty_res = await client.call_tool("list_pre_audit_flags", {})
            empty_out = ListPreAuditFlagsOutput.model_validate(empty_res.structured_content)
            assert empty_out.status == ToolStatus.OK
            assert empty_out.flags == ()

            # Save flag 1.
            s1_res = await client.call_tool(
                "save_pre_audit_flag",
                {"flag": _make_flag("flag-001", note="Check utility | meter reading\nline 2")},
            )
            s1 = SavePreAuditFlagOutput.model_validate(s1_res.structured_content)
            assert s1.status == ToolStatus.OK
            assert s1.total_flags == 1
            assert s1.flags_json_path is not None
            assert s1.checklist_md_path is not None

            flags_json = workspace / "logs" / "pre_audit_flags.json"
            checklist_md = workspace / "logs" / "pre_audit_checklist.md"
            assert flags_json.exists()
            assert checklist_md.exists()
            parsed_log = PreAuditFlagsLog.model_validate_json(flags_json.read_text("utf-8"))
            assert len(parsed_log.flags) == 1

            # Upsert flag 1 with updated note & add flag 2 on a second site.
            s1_upd_res = await client.call_tool(
                "save_pre_audit_flag",
                {"flag": _make_flag("flag-001", note="Updated note confirmed.")},
            )
            s1_upd = SavePreAuditFlagOutput.model_validate(s1_upd_res.structured_content)
            assert s1_upd.status == ToolStatus.OK
            assert s1_upd.total_flags == 1

            s2_res = await client.call_tool(
                "save_pre_audit_flag",
                {
                    "flag": _make_flag(
                        "flag-002",
                        site_id="site-beta",
                        category="nre",
                        note="Boiler swap observed.",
                        created_at="2026-04-02T08:00:00+00:00",
                    )
                },
            )
            s2 = SavePreAuditFlagOutput.model_validate(s2_res.structured_content)
            assert s2.status == ToolStatus.OK
            assert s2.total_flags == 2

            # List all flags and filtered by site_id.
            all_res = await client.call_tool("list_pre_audit_flags", {})
            all_out = ListPreAuditFlagsOutput.model_validate(all_res.structured_content)
            assert all_out.status == ToolStatus.OK
            assert [f.flag_id for f in all_out.flags] == ["flag-001", "flag-002"]
            assert all_out.flags[0].note == "Updated note confirmed."

            beta_res = await client.call_tool("list_pre_audit_flags", {"site_id": "site-beta"})
            beta_out = ListPreAuditFlagsOutput.model_validate(beta_res.structured_content)
            assert [f.flag_id for f in beta_out.flags] == ["flag-002"]

            md_text = checklist_md.read_text(encoding="utf-8")
            assert "# Pre-Audit Review Checklist" in md_text
            assert "flag-001" in md_text
            assert "flag-002" in md_text
            assert "Updated note confirmed." in md_text
            assert "Boiler swap observed." in md_text
            assert "never modify `/raw/`" in md_text

    asyncio.run(_run())
    assert _sha256_file(raw_file) == raw_sha_before


def test_delete_pre_audit_flag_removes_flag_regenerates_checklist_and_preserves_raw(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    raw_file = workspace / "raw" / "meter.csv"
    raw_file.parent.mkdir(parents=True)
    raw_file.write_text("date,kwh\n2022-04-06,0.0\n", encoding="utf-8")
    raw_sha_before = _sha256_file(raw_file)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            for flag_id, site_id, note, created_at in (
                (
                    "flag-001",
                    "site-alpha",
                    "Check utility | meter reading\nline 2",
                    "2026-04-01T12:00:00+00:00",
                ),
                (
                    "flag-002",
                    "site-alpha",
                    "Second flag kept on delete.",
                    "2026-04-02T12:00:00+00:00",
                ),
            ):
                res = await client.call_tool(
                    "save_pre_audit_flag",
                    {
                        "flag": _make_flag(
                            flag_id,
                            site_id=site_id,
                            note=note,
                            created_at=created_at,
                        )
                    },
                )
                out = SavePreAuditFlagOutput.model_validate(res.structured_content)
                assert out.status == ToolStatus.OK

            # Unknown flag_id fails closed and leaves log untouched.
            missing = DeletePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool(
                        "delete_pre_audit_flag", {"flag_id": "flag-missing"}
                    )
                ).structured_content
            )
            assert missing.status == ToolStatus.VALIDATION_ERROR
            assert missing.deleted_flag is None
            flags_json = workspace / "logs" / "pre_audit_flags.json"
            checklist_md = workspace / "logs" / "pre_audit_checklist.md"
            assert [
                f.flag_id for f in PreAuditFlagsLog.model_validate_json(
                    flags_json.read_text("utf-8")
                ).flags
            ] == ["flag-001", "flag-002"]

            # Delete first flag; remaining flag stays and checklist is regenerated.
            del_res = await client.call_tool(
                "delete_pre_audit_flag",
                {"flag_id": "flag-001", "site_id": "site-alpha"},
            )
            deleted = DeletePreAuditFlagOutput.model_validate(del_res.structured_content)
            assert deleted.status == ToolStatus.OK
            assert deleted.deleted_flag is not None
            assert deleted.deleted_flag.flag_id == "flag-001"
            assert deleted.total_flags == 1
            assert deleted.flags_json_path is not None
            assert deleted.checklist_md_path is not None

            log_after = PreAuditFlagsLog.model_validate_json(
                flags_json.read_text("utf-8")
            )
            assert [f.flag_id for f in log_after.flags] == ["flag-002"]
            md_after = checklist_md.read_text(encoding="utf-8")
            assert "flag-001" not in md_after
            assert "flag-002" in md_after
            assert "Second flag kept on delete." in md_after

            # Site mismatch rejects deletion.
            mismatch = DeletePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool(
                        "delete_pre_audit_flag",
                        {"flag_id": "flag-002", "site_id": "site-beta"},
                    )
                ).structured_content
            )
            assert mismatch.status == ToolStatus.VALIDATION_ERROR
            assert mismatch.deleted_flag is None

            # Delete last flag -> total_flags == 0, empty checklist marker present.
            last_res = await client.call_tool(
                "delete_pre_audit_flag", {"flag_id": "flag-002"}
            )
            last = DeletePreAuditFlagOutput.model_validate(last_res.structured_content)
            assert last.status == ToolStatus.OK
            assert last.total_flags == 0
            assert last.deleted_flag is not None
            assert last.deleted_flag.flag_id == "flag-002"
            log_empty = PreAuditFlagsLog.model_validate_json(
                flags_json.read_text("utf-8")
            )
            assert log_empty.flags == ()
            md_empty = checklist_md.read_text(encoding="utf-8")
            assert "_No pre-audit flags recorded yet._" in md_empty

    asyncio.run(_run())
    assert _sha256_file(raw_file) == raw_sha_before


def test_app_only_tools_fail_closed_without_workspace_traversal_remote_and_corrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_csv = tmp_path / "outside.csv"
    outside_csv.write_text("date,kwh\n2024-01-01,100\n", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # 1. workspace_dir unset -> fail closed on all 3 app-only tools.
    no_ws_server = create_mcp_server()

    async def _run_no_ws() -> None:
        async with Client(no_ws_server) as client:
            p = PaginateMeterRowsOutput.model_validate(
                (
                    await client.call_tool("paginate_meter_rows", {"file_path": str(outside_csv)})
                ).structured_content
            )
            assert p.status == ToolStatus.VALIDATION_ERROR
            assert p.rows == ()

            s = SavePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool("save_pre_audit_flag", {"flag": _make_flag()})
                ).structured_content
            )
            assert s.status == ToolStatus.VALIDATION_ERROR
            assert s.flag is None

            lst = ListPreAuditFlagsOutput.model_validate(
                (await client.call_tool("list_pre_audit_flags", {})).structured_content
            )
            assert lst.status == ToolStatus.VALIDATION_ERROR
            assert lst.flags == ()

            dele = DeletePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool(
                        "delete_pre_audit_flag", {"flag_id": "flag-001"}
                    )
                ).structured_content
            )
            assert dele.status == ToolStatus.VALIDATION_ERROR
            assert dele.deleted_flag is None

    asyncio.run(_run_no_ws())

    # 2. Traversal & outside absolute path rejected on paginate_meter_rows.
    ws_server = create_mcp_server(workspace_dir=workspace)

    async def _run_traversal() -> None:
        async with Client(ws_server) as client:
            for bad in ("../outside.csv", str(outside_csv)):
                res = await client.call_tool("paginate_meter_rows", {"file_path": bad})
                out = PaginateMeterRowsOutput.model_validate(res.structured_content)
                assert out.status == ToolStatus.VALIDATION_ERROR
                assert out.rows == ()

    asyncio.run(_run_traversal())

    # 3. Corrupt logs/pre_audit_flags.json fails closed on list & save (no silent overwrite).
    logs_dir = workspace / "logs"
    logs_dir.mkdir(parents=True)
    flags_file = logs_dir / "pre_audit_flags.json"
    flags_file.write_text("{not valid json", encoding="utf-8")

    async def _run_corrupt() -> None:
        async with Client(ws_server) as client:
            lst = ListPreAuditFlagsOutput.model_validate(
                (await client.call_tool("list_pre_audit_flags", {})).structured_content
            )
            assert lst.status == ToolStatus.VALIDATION_ERROR
            assert lst.flags == ()

            sav = SavePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool("save_pre_audit_flag", {"flag": _make_flag()})
                ).structured_content
            )
            assert sav.status == ToolStatus.VALIDATION_ERROR
            assert sav.flag is None

            dele = DeletePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool(
                        "delete_pre_audit_flag", {"flag_id": "flag-001"}
                    )
                ).structured_content
            )
            assert dele.status == ToolStatus.VALIDATION_ERROR
            assert dele.deleted_flag is None

    asyncio.run(_run_corrupt())
    assert flags_file.read_text(encoding="utf-8") == "{not valid json"

    # 4. Symlink escape on logs/pre_audit_flags.json caught via mocked Path.resolve.
    outside_logs = tmp_path / "outside_logs"
    outside_logs.mkdir()
    orig_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self == logs_dir:
            return outside_logs
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)

    async def _run_symlink_escape() -> None:
        async with Client(ws_server) as client:
            sav = SavePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool("save_pre_audit_flag", {"flag": _make_flag()})
                ).structured_content
            )
            assert sav.status == ToolStatus.VALIDATION_ERROR
            assert sav.flag is None

    asyncio.run(_run_symlink_escape())
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    # 5. remote_mode=True rejects all 3 app-only tools cleanly.
    remote_server = create_mcp_server(remote_mode=True, workspace_dir=workspace)

    async def _run_remote() -> None:
        async with Client(remote_server) as client:
            p = PaginateMeterRowsOutput.model_validate(
                (
                    await client.call_tool("paginate_meter_rows", {"file_path": "raw/meter.csv"})
                ).structured_content
            )
            assert p.status == ToolStatus.VALIDATION_ERROR
            assert p.error_message is not None
            assert "remote mode" in p.error_message.lower()

            s = SavePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool("save_pre_audit_flag", {"flag": _make_flag()})
                ).structured_content
            )
            assert s.status == ToolStatus.VALIDATION_ERROR
            assert s.error_message is not None
            assert "remote mode" in s.error_message.lower()

            lst = ListPreAuditFlagsOutput.model_validate(
                (await client.call_tool("list_pre_audit_flags", {})).structured_content
            )
            assert lst.status == ToolStatus.VALIDATION_ERROR
            assert lst.error_message is not None
            assert "remote mode" in lst.error_message.lower()

            dele = DeletePreAuditFlagOutput.model_validate(
                (
                    await client.call_tool(
                        "delete_pre_audit_flag", {"flag_id": "flag-001"}
                    )
                ).structured_content
            )
            assert dele.status == ToolStatus.VALIDATION_ERROR
            assert dele.error_message is not None
            assert "remote mode" in dele.error_message.lower()

    asyncio.run(_run_remote())


def test_pre_audit_flag_contract_rejects_bad_dates_and_datetime() -> None:
    with pytest.raises(ValueError, match="end_date"):
        PreAuditFlag(
            flag_id="bad-dates",
            target_type="chart_range",
            target_id="t1",
            target_label="Bad",
            start_date=date(2024, 6, 1),
            end_date=date(2024, 5, 1),
            category="gap",
            note="Invalid range",
            created_at=datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
        )
