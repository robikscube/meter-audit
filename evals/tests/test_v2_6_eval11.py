"""Unit and real-data integration tests for Gate 2.6 (v2.6.0) Eval 11."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from contracts import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    MarkupSelection,
    PreAuditFlag,
    PreAuditFlagsLog,
    ReviewBoardPayload,
    TimeSeriesPlotPoint,
)
from evals.datasets.manifest import CACHE_ROOT
from evals.metrics import EvalCaseResult
from evals.runner import _parse_args, run_eval_suite
from evals.v2_6_evals import (
    APP_ONLY_TOOLS,
    MAX_INITIAL_PAYLOAD_BYTES,
    UI_LINKED_TOOLS,
    evaluate_fail_closed_review_board,
    evaluate_flag_persistence_artifacts,
    evaluate_payload_budget,
    evaluate_resource_contract,
    evaluate_sandbox_dockerfile_and_compose,
    evaluate_tool_ui_metadata,
    evaluate_v2_6_mcpb_archive,
    measure_utf8_json_bytes,
    run_eval11_mcp_app_and_sandbox,
    snapshot_directory_sha256,
)


def _sample_flag(flag_id: str = "flag-001") -> PreAuditFlag:
    return PreAuditFlag(
        flag_id=flag_id,
        site_id="syracuse_341_1",
        target_type="chart_range",
        target_id="range-1",
        target_label="Zero dropout span",
        start_date=date(2022, 4, 6),
        end_date=date(2022, 6, 1),
        category="gap",
        note="Suspected 57-day stuck-at-zero dropout.",
        created_at=datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC),
    )


def _write_zip(zip_path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _v2_6_manifest(tools: list[str] | None = None) -> dict[str, Any]:
    names = tools if tools is not None else [*UI_LINKED_TOOLS, *APP_ONLY_TOOLS]
    return {
        "manifest_version": "0.4",
        "version": "2.6.0",
        "name": "meter-audit",
        "server": {"type": "uv"},
        "tools": [{"name": n, "description": n} for n in names],
    }


def _siblings_v2_6_ready(repo_root: Path) -> bool:
    if importlib.util.find_spec("modules.mcp_app") is None:
        return False
    if importlib.util.find_spec("deploy.mcpb.workspace") is None:
        return False
    if not (repo_root / "deploy" / "mcpb" / "Dockerfile.sandbox").is_file():
        return False
    if not (repo_root / "deploy" / "mcpb" / "docker-compose.sandbox.yml").is_file():
        return False
    try:
        import modules.mcp_server as srv_mod
    except ModuleNotFoundError:
        return False
    return hasattr(srv_mod, "create_mcp_server") and hasattr(srv_mod, "app_tools")


def test_payload_budget_strict_under_1_mib() -> None:
    small_errs, small_size = evaluate_payload_budget({"ok": True}, label="small")
    assert small_errs == []
    assert small_size == measure_utf8_json_bytes({"ok": True})

    big_payload = {"blob": "x" * MAX_INITIAL_PAYLOAD_BYTES}
    big_errs, big_size = evaluate_payload_budget(big_payload, label="big")
    assert big_size >= MAX_INITIAL_PAYLOAD_BYTES
    assert len(big_errs) == 1
    assert "< 1 MiB" in big_errs[0]


def test_evaluate_resource_contract_pass_and_rejections() -> None:
    good_res = SimpleNamespace(
        uri=MCP_APP_RESOURCE_URI,
        mime_type=MCP_APP_MIME_TYPE,
        meta={"ui": {"csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    html = "<!doctype html><html><head></head><body>ok</body></html>"
    assert (
        evaluate_resource_contract(
            good_res,
            contents_text=html,
            contents_mime=MCP_APP_MIME_TYPE,
        )
        == []
    )

    bad_res = SimpleNamespace(
        uri="ui://wrong/uri",
        mime_type="text/html",
        meta={"ui": {"csp": {"connectDomains": ["https://evil.example"]}}},
    )
    errs = evaluate_resource_contract(bad_res, contents_text="not html")
    assert any("URI" in e for e in errs)
    assert any("mime_type" in e for e in errs)
    assert any("connectDomains" in e for e in errs)
    assert any("HTML" in e for e in errs)


def test_evaluate_tool_ui_metadata_checks_linked_and_app_only() -> None:
    good_tools = [
        SimpleNamespace(
            name=name, meta={"ui": {"resourceUri": MCP_APP_RESOURCE_URI}}
        )
        for name in UI_LINKED_TOOLS
    ] + [
        SimpleNamespace(
            name=name,
            meta={"ui": {"visibility": ["app"], "resourceUri": MCP_APP_RESOURCE_URI}},
        )
        for name in APP_ONLY_TOOLS
    ]
    errs, metrics = evaluate_tool_ui_metadata(good_tools)
    assert errs == []
    assert metrics["ui_linked_tools_ok"] == len(UI_LINKED_TOOLS)
    assert metrics["app_only_tools_ok"] == len(APP_ONLY_TOOLS)

    bad_tools = [
        SimpleNamespace(name="open_review_board", meta={}),
        SimpleNamespace(
            name="compare_retrofit_periods",
            meta={"ui": {"resourceUri": MCP_APP_RESOURCE_URI}},
        ),
        SimpleNamespace(name="paginate_meter_rows", meta={"ui": {"visibility": ["model"]}}),
    ]
    bad_errs, _ = evaluate_tool_ui_metadata(bad_tools)
    assert any("open_review_board" in e for e in bad_errs)
    assert any("compare_retrofit_periods" in e for e in bad_errs)
    assert any("paginate_meter_rows" in e for e in bad_errs)
    assert any("list_pre_audit_flags" in e for e in bad_errs)


def test_markup_selection_and_flag_persistence_immutability(tmp_path: Path) -> None:
    sel = MarkupSelection(
        target_type="chart_range",
        target_id="range-1",
        target_label="Zero dropout span",
        start_date=date(2022, 4, 6),
        end_date=date(2022, 6, 1),
        summary="Check meter dropout",
        suggested_category="gap",
    )
    assert sel.start_date == date(2022, 4, 6)

    raw_dir = tmp_path / "raw"
    logs_dir = tmp_path / "logs"
    raw_dir.mkdir()
    logs_dir.mkdir()
    raw_file = raw_dir / "meter.csv"
    raw_file.write_text("date,kwh\n2022-04-06,0\n", encoding="utf-8")

    snap_before = snapshot_directory_sha256(raw_dir)
    flag = _sample_flag()
    log = PreAuditFlagsLog(
        site_id="syracuse_341_1",
        updated_at=datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC),
        flags=(flag,),
    )
    (logs_dir / "pre_audit_flags.json").write_text(log.model_dump_json(), encoding="utf-8")
    (logs_dir / "pre_audit_checklist.md").write_text(
        f"# Checklist\n- [ ] {flag.flag_id}: {flag.target_label}\n",
        encoding="utf-8",
    )
    snap_after = snapshot_directory_sha256(raw_dir)
    assert snap_before == snap_after
    assert (
        evaluate_flag_persistence_artifacts(
            workspace_dir=tmp_path,
            expected_flags=(flag,),
            raw_sha_before=snap_before,
            raw_sha_after=snap_after,
        )
        == []
    )

    tampered_after = {"meter.csv": hashlib.sha256(b"mutated").hexdigest()}
    errs = evaluate_flag_persistence_artifacts(
        workspace_dir=tmp_path,
        expected_flags=(flag,),
        raw_sha_before=snap_before,
        raw_sha_after=tampered_after,
    )
    assert any("SHA-256" in e for e in errs)


def test_evaluate_sandbox_dockerfile_and_compose_hardening(tmp_path: Path) -> None:
    df_good = tmp_path / "Dockerfile.sandbox"
    df_good.write_text(
        "FROM cgr.dev/chainguard/python:latest\n"
        "COPY contracts /app/contracts\n"
        "COPY modules /app/modules\n"
        "USER 65532:65532\n",
        encoding="utf-8",
    )
    compose_good = tmp_path / "docker-compose.sandbox.yml"
    compose_good.write_text(
        "services:\n"
        "  meter-audit-sandbox:\n"
        "    read_only: true\n"
        "    user: \"65532:65532\"\n"
        "    cap_drop:\n"
        "      - ALL\n"
        "    security_opt:\n"
        "      - no-new-privileges:true\n"
        "    volumes:\n"
        "      - ${METER_AUDIT_WORKSPACE_DIR}:/workspace:rw\n",
        encoding="utf-8",
    )
    errs, checks = evaluate_sandbox_dockerfile_and_compose(df_good, compose_good)
    assert errs == []
    assert all(checks.values())

    df_bad = tmp_path / "Dockerfile.bad"
    df_bad.write_text(
        "FROM python:3.13\nCOPY apps/demo_ui /app/apps/demo_ui\n",
        encoding="utf-8",
    )
    compose_bad = tmp_path / "compose.bad.yml"
    compose_bad.write_text(
        "services:\n"
        "  app:\n"
        "    read_only: false\n"
        "    ports:\n"
        "      - \"8080:8080\"\n"
        "    volumes:\n"
        "      - /a:/workspace\n"
        "      - /b:/other\n",
        encoding="utf-8",
    )
    bad_errs, _ = evaluate_sandbox_dockerfile_and_compose(df_bad, compose_bad)
    assert any("65532:65532" in e for e in bad_errs)
    assert any("apps/demo_ui" in e for e in bad_errs)
    assert any("1 /workspace" in e for e in bad_errs)
    assert any("read_only" in e for e in bad_errs)
    assert any("cap_drop" in e for e in bad_errs)
    assert any("no-new-privileges" in e for e in bad_errs)
    assert any("zero ports" in e for e in bad_errs)


def test_evaluate_v2_6_mcpb_archive_checks(tmp_path: Path) -> None:
    clean = tmp_path / "clean.mcpb"
    _write_zip(
        clean,
        {
            "manifest.json": json.dumps(_v2_6_manifest()).encode("utf-8"),
            "pyproject.toml": b"[project]\nname='meter-audit'\n",
            "uv.lock": b"version = 1\n",
            "modules/mcp_app/__init__.py": b"",
            "modules/mcp_server/server.py": b"",
        },
    )
    errs, metrics = evaluate_v2_6_mcpb_archive(_v2_6_manifest(), clean)
    assert errs == []
    assert metrics["mcpb_includes_mcp_app"] is True
    assert metrics["mcpb_forbidden_entries"] == 0

    leaky = tmp_path / "leaky.mcpb"
    _write_zip(
        leaky,
        {
            "manifest.json": b"{}",
            "pyproject.toml": b"",
            "uv.lock": b"",
            "apps/demo_ui/web.py": b"",
            "packages/mcp-app-ui/src/index.ts": b"",
            "docs/progress.md": b"",
        },
    )
    bad_errs, bad_metrics = evaluate_v2_6_mcpb_archive(_v2_6_manifest([]), leaky)
    assert any("modules/mcp_app/__init__.py" in e for e in bad_errs)
    assert any("paginate_meter_rows" in e for e in bad_errs)
    assert int(bad_metrics["mcpb_forbidden_entries"]) == 3


def test_evaluate_fail_closed_review_board_catches_leaks() -> None:
    # Build minimal valid exploratory payload via model_construct to test helper directly.
    fake_exp = SimpleNamespace(model_dump_json=lambda: '{"savings_pct": 12.3}')
    leaky_board = ReviewBoardPayload.model_construct(
        mode="exploratory",
        site_id="syracuse_341_1",
        audit_ready=False,
        warning_banner=NOT_AUDIT_READY_BANNER,
        export_certified_report_allowed=False,
        executive_report=None,
        exploratory_trend=cast(Any, fake_exp),
        audit_comparison=None,
        series=(
            TimeSeriesPlotPoint(
                date="2022-04-06",
                label="Apr 6",
                actual_kwh=0.0,
                counterfactual_kwh=10.0,
            ),
        ),
    )
    errs = evaluate_fail_closed_review_board(leaky_board)
    assert any("counterfactual_kwh" in e for e in errs)
    assert any("leaked forbidden keys" in e for e in errs)


def test_eval11_missing_datasets_fails_closed(tmp_path: Path) -> None:
    res = run_eval11_mcp_app_and_sandbox(cache_dir=tmp_path, repo_root=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_11_v2_6_mcp_app"


def test_runner_cli_and_dispatch_wire_eval11(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _parse_args(["--eval", "11"]).selected == "11"
    assert _parse_args(["--eval", "v2_6_mcp_app"]).selected == "v2_6_mcp_app"
    assert _parse_args(["--eval", "all"]).selected == "all"

    captured: list[Path] = []

    def _fake_eval11(
        *, cache_dir: Path = CACHE_ROOT, repo_root: Path | None = None
    ) -> EvalCaseResult:
        del repo_root
        captured.append(cache_dir)
        return EvalCaseResult(
            eval_id="eval_11_v2_6_mcp_app",
            name="Mock Eval 11",
            passed=True,
            summary="PASS: mocked",
        )

    monkeypatch.setattr("evals.runner.run_eval11_mcp_app_and_sandbox", _fake_eval11)
    report = run_eval_suite(
        adapter=SimpleNamespace(),
        cache_dir=tmp_path,
        selected="11",
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == ["eval_11_v2_6_mcp_app"]
    assert captured == [tmp_path]


def test_eval11_real_data_if_cached_and_siblings_ready() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    datasets_ready = (
        (CACHE_ROOT / "bdg2" / "daily_Fox_office_Clayton_2016.csv").exists()
        and (CACHE_ROOT / "bdg2" / "daily_Fox_office_Clayton_2017.csv").exists()
        and (CACHE_ROOT / "syracuse" / "daily_341_1_before.csv").exists()
    )
    if not datasets_ready or not _siblings_v2_6_ready(repo_root):
        pytest.skip("Real datasets or sibling v2.6.0 modules not yet ready in this worktree.")

    res = run_eval11_mcp_app_and_sandbox(cache_dir=CACHE_ROOT, repo_root=repo_root)
    assert res.passed is True, res.failures
    assert res.metrics["resource_contract_ok"] is True
    assert res.metrics["resource_html_csp_ok"] is True
    assert int(res.metrics["ui_linked_tools_ok"]) == 1
    assert int(res.metrics["app_only_tools_ok"]) == 3
    assert res.metrics["raw_hashes_immutable"] is True
    assert int(res.metrics["persisted_flag_count"]) >= 2
    assert int(res.metrics["app_tool_containment_blocked"]) == 5
    assert int(res.metrics["pagination_total_rows"]) == 366
    assert res.metrics["syr_fail_closed_ok"] is True
    assert res.metrics["bdg2_audit_ready"] is True
    assert res.metrics["mcpb_includes_mcp_app"] is True
    assert int(res.metrics["mcpb_forbidden_entries"]) == 0
