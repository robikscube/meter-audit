"""Unit and real-data integration tests for Gate 2.5 (v2.5.0) Eval 10."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from contracts import ToolStatus
from evals.datasets.manifest import CACHE_ROOT
from evals.metrics import EvalCaseResult
from evals.runner import _parse_args, run_eval_suite
from evals.v2_5_evals import (
    check_structured_bundle_layout,
    evaluate_mcpb_manifest_and_archive,
    evaluate_tamper_failure,
    evaluate_verification_pass,
    mutate_zip_entry_one_byte,
    run_eval10_audit_bundle_and_mcpb,
    select_tamper_targets,
)


def _write_structured_zip(zip_path: Path) -> None:
    files = {
        "inputs/raw_meter.csv": b"date,kwh\n2018-01-01,100\n",
        "model/baseline.json": b'{"model":"caltrack_daily"}',
        "outputs/savings.json": b'{"savings_pct":20.8}',
        "manifest.json": b'{"entries":[]}',
    }
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _write_mcpb_zip(zip_path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _valid_mcpb_manifest() -> dict[str, Any]:
    return {
        "manifest_version": "0.4",
        "name": "meter-audit",
        "server": {
            "type": "uv",
            "entry_point": "modules/mcp_server/server.py",
            "mcp_config": {
                "command": "uv",
                "args": ["run", "modules/mcp_server/server.py"],
                "env": {"METER_AUDIT_WORKSPACE_DIR": "${user_config.workspace_dir}"},
            },
        },
        "user_config": {
            "workspace_dir": {
                "type": "directory",
                "title": "Workspace Directory",
                "required": True,
            }
        },
    }


def _fake_verification(**overrides: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "verified": True,
        "manifest_valid": True,
        "digests_valid": True,
        "grounding_valid": True,
        "mismatched_paths": (),
        "missing_paths": (),
        "unexpected_paths": (),
        "grounding_errors": (),
        "errors": (),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _sibling_v2_5_ready() -> bool:
    if importlib.util.find_spec("deploy.mcpb.build_mcpb") is None:
        return False
    try:
        import modules.reporting as reporting_mod
    except ModuleNotFoundError:
        return False
    return hasattr(reporting_mod, "export_audit_evidence_bundle") and hasattr(
        reporting_mod, "verify_audit_evidence_bundle"
    )


def test_structured_bundle_layout_pass_and_missing_folder(tmp_path: Path) -> None:
    good_zip = tmp_path / "good.zip"
    _write_structured_zip(good_zip)
    ok, errs, grouped = check_structured_bundle_layout(good_zip)
    assert ok is True, errs
    assert grouped["inputs/"] == ["inputs/raw_meter.csv"]
    assert grouped["model/"] == ["model/baseline.json"]
    assert grouped["outputs/"] == ["outputs/savings.json"]

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("inputs/raw_meter.csv", b"a,b\n1,2\n")
        zf.writestr("manifest.json", b"{}")
    bad_ok, bad_errs, _ = check_structured_bundle_layout(bad_zip)
    assert bad_ok is False
    assert any("model/" in e for e in bad_errs)
    assert any("outputs/" in e for e in bad_errs)


def test_mutate_zip_entry_one_byte_flips_exact_target_only(tmp_path: Path) -> None:
    src = tmp_path / "src.zip"
    dst = tmp_path / "dst.zip"
    _write_structured_zip(src)

    mutated = mutate_zip_entry_one_byte(src, dst, "model/baseline.json")
    assert mutated == "model/baseline.json"

    with zipfile.ZipFile(src, "r") as z_src, zipfile.ZipFile(dst, "r") as z_dst:
        for name in z_src.namelist():
            b_src = z_src.read(name)
            b_dst = z_dst.read(name)
            if name == "model/baseline.json":
                diffs = [i for i, (a, b) in enumerate(zip(b_src, b_dst, strict=True)) if a != b]
                assert diffs == [0]
                assert b_src[0] ^ b_dst[0] == 0x01
                assert hashlib.sha256(b_src).hexdigest() != hashlib.sha256(b_dst).hexdigest()
            else:
                assert b_src == b_dst

    with pytest.raises(ValueError, match="not found"):
        mutate_zip_entry_one_byte(src, tmp_path / "missing.zip", "outputs/nope.json")


def test_select_tamper_targets_skips_empty_entries() -> None:
    entries = [
        SimpleNamespace(relative_path="inputs/empty.txt", size_bytes=0),
        SimpleNamespace(relative_path="inputs/raw.csv", size_bytes=24),
        SimpleNamespace(relative_path="model/model.json", size_bytes=128),
        SimpleNamespace(relative_path="outputs/report.md", size_bytes=512),
    ]
    targets = select_tamper_targets(entries)
    assert targets == {
        "inputs/": "inputs/raw.csv",
        "model/": "model/model.json",
        "outputs/": "outputs/report.md",
    }


def test_evaluate_verification_and_tamper_logic() -> None:
    assert evaluate_verification_pass(_fake_verification(), label="ok") == []
    assert evaluate_verification_pass(
        _fake_verification(verified=False, grounding_valid=False), label="bad"
    )

    tamper_ok = _fake_verification(
        verified=False,
        digests_valid=False,
        mismatched_paths=("inputs/raw.csv",),
    )
    assert (
        evaluate_tamper_failure(tamper_ok, tampered_path="inputs/raw.csv", prefix="inputs/") == []
    )

    tamper_wrong_path = _fake_verification(
        verified=False,
        digests_valid=False,
        mismatched_paths=("model/other.json",),
    )
    errs = evaluate_tamper_failure(
        tamper_wrong_path, tampered_path="inputs/raw.csv", prefix="inputs/"
    )
    assert any("inputs/raw.csv" in e for e in errs)


def test_evaluate_mcpb_manifest_and_archive_checks(tmp_path: Path) -> None:
    clean_mcpb = tmp_path / "clean.mcpb"
    _write_mcpb_zip(
        clean_mcpb,
        {
            "manifest.json": json.dumps(_valid_mcpb_manifest()).encode("utf-8"),
            "pyproject.toml": b"[project]\nname='meter-audit'\n",
            "uv.lock": b"version = 1\n",
            "modules/mcp_server/server.py": b"# server\n",
        },
    )
    errs, metrics = evaluate_mcpb_manifest_and_archive(_valid_mcpb_manifest(), clean_mcpb)
    assert errs == []
    assert metrics["mcpb_manifest_version"] == "0.4"
    assert metrics["mcpb_server_type"] == "uv"
    assert metrics["mcpb_has_workspace_dir_config"] is True
    assert metrics["mcpb_forbidden_entries"] == 0

    leaky_mcpb = tmp_path / "leaky.mcpb"
    _write_mcpb_zip(
        leaky_mcpb,
        {
            "manifest.json": b"{}",
            "pyproject.toml": b"",
            "apps/demo_ui/web.py": b"",
            "docs/progress.md": b"",
            "prd.md": b"",
        },
    )
    bad_manifest = _valid_mcpb_manifest()
    bad_manifest["manifest_version"] = "0.3"
    bad_manifest["server"]["type"] = "python"
    bad_manifest["user_config"]["workspace_dir"]["required"] = False
    bad_errs, bad_metrics = evaluate_mcpb_manifest_and_archive(bad_manifest, leaky_mcpb)
    assert any("0.4" in e for e in bad_errs)
    assert any("uv" in e for e in bad_errs)
    assert any("workspace_dir" in e for e in bad_errs)
    assert any("uv.lock" in e for e in bad_errs)
    assert bad_metrics["mcpb_forbidden_entries"] == 3


def test_eval10_missing_datasets_fails_closed(tmp_path: Path) -> None:
    res = run_eval10_audit_bundle_and_mcpb(cache_dir=tmp_path, repo_root=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_10_v2_5_audit_bundle"


def test_runner_cli_and_dispatch_wire_eval10(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    args_num = _parse_args(["--eval", "10"])
    assert args_num.selected == "10"
    args_alias = _parse_args(["--eval", "v2_5_audit_bundle"])
    assert args_alias.selected == "v2_5_audit_bundle"
    args_all = _parse_args(["--eval", "all"])
    assert args_all.selected == "all"

    captured: list[Path] = []

    def _fake_eval10(
        *, cache_dir: Path = CACHE_ROOT, repo_root: Path | None = None
    ) -> EvalCaseResult:
        del repo_root
        captured.append(cache_dir)
        return EvalCaseResult(
            eval_id="eval_10_v2_5_audit_bundle",
            name="Mock Eval 10",
            passed=True,
            summary="PASS: mocked",
        )

    monkeypatch.setattr("evals.runner.run_eval10_audit_bundle_and_mcpb", _fake_eval10)
    report = run_eval_suite(
        adapter=SimpleNamespace(),
        cache_dir=tmp_path,
        selected="10",
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == ["eval_10_v2_5_audit_bundle"]
    assert captured == [tmp_path]


def test_eval10_real_data_if_cached_and_merged() -> None:
    datasets_ready = (
        (CACHE_ROOT / "opendsm" / "daily_opendsm_110596_baseline.csv").exists()
        and (CACHE_ROOT / "opendsm" / "daily_opendsm_110596_reporting.csv").exists()
        and (CACHE_ROOT / "syracuse" / "daily_341_1_before.csv").exists()
    )
    if not datasets_ready or not _sibling_v2_5_ready():
        pytest.skip("Real datasets or sibling v2.5.0 modules not yet present in this worktree.")

    res = run_eval10_audit_bundle_and_mcpb(cache_dir=CACHE_ROOT)
    assert res.passed is True, res.failures
    assert res.metrics["bundle_layout_ok"] is True
    assert res.metrics["verify_mcp_passed"] is True
    assert res.metrics["verify_offline_passed"] is True
    assert int(res.metrics["tamper_mutations_caught"]) == 3
    assert res.metrics["syr_refusal_status"] == ToolStatus.INSUFFICIENT_DATA.value
    assert int(res.metrics["syr_refusal_files_written"]) == 0
    assert int(res.metrics["traversal_rejections_passed"]) == 6
    assert res.metrics["mcpb_manifest_version"] == "0.4"
    assert res.metrics["mcpb_server_type"] == "uv"
    assert int(res.metrics["mcpb_forbidden_entries"]) == 0
