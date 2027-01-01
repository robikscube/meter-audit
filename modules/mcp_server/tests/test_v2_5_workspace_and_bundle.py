"""Gate 2.5 security & contract tests: workspace containment and audit bundle MCP tools."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

import modules.reporting as reporting_module
from contracts import (
    ExportAuditBundleOutput,
    Granularity,
    ProfileMeterFileOutput,
    ToolStatus,
    VerifyAuditBundleOutput,
)
from contracts.tests.factories import (
    make_audit_bundle_export_result,
    make_audit_bundle_verification_result,
    make_baseline_artifact,
    make_goodness_of_fit,
    make_savings_result,
    make_weather_series,
)
from modules.mcp_server import (
    RemoteSecurityConfig,
    SecurityValidationError,
    create_mcp_server,
    load_security_config_from_env,
    resolve_workspace_path,
)
from modules.mcp_server.__main__ import _parse_args


def _write_minimal_daily_csv(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["date,kwh"]
    start = date(2023, 1, 1)
    for i in range(370):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{100.0 + (i % 5)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _try_symlink(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
        return True
    except (OSError, NotImplementedError):
        return False


def test_resolve_workspace_path_valid_relative_and_absolute(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    data_file = workspace / "raw" / "meter.csv"
    data_file.parent.mkdir(parents=True)
    data_file.write_text("date,kwh\n", encoding="utf-8")

    rel_resolved = resolve_workspace_path("raw/meter.csv", workspace_dir=workspace)
    abs_resolved = resolve_workspace_path(str(data_file), workspace_dir=workspace)
    assert rel_resolved == data_file.resolve()
    assert abs_resolved == data_file.resolve()

    new_target = resolve_workspace_path(
        "exports/new_bundle",
        workspace_dir=workspace,
        allow_missing=True,
    )
    assert new_target == (workspace / "exports" / "new_bundle").resolve(strict=False)

    with pytest.raises(SecurityValidationError, match="does not exist"):
        resolve_workspace_path("exports/new_bundle", workspace_dir=workspace, allow_missing=False)


def test_resolve_workspace_path_rejects_escapes(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    sibling_evil = tmp_path / "workspace_evil"
    workspace.mkdir()
    sibling_evil.mkdir()
    evil_file = sibling_evil / "secret.csv"
    evil_file.write_text("secret", encoding="utf-8")

    outside_file = tmp_path / "outside.csv"
    outside_file.write_text("outside", encoding="utf-8")

    cases = [
        "",
        "   ",
        "raw/meter.csv\x00.txt",
        "raw/meter\n.csv",
        r"\\server\share\meter.csv",
        "//server/share/meter.csv",
        "../outside.csv",
        "sub/../../outside.csv",
        str(outside_file),
        str(sibling_evil),
        str(evil_file),
    ]
    for bad in cases:
        with pytest.raises(SecurityValidationError):
            resolve_workspace_path(bad, workspace_dir=workspace, allow_missing=True)


def test_resolve_workspace_path_rejects_cross_drive_value_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "meter.csv"
    target.write_text("date,kwh\n", encoding="utf-8")

    orig_is_relative_to = Path.is_relative_to

    def _cross_drive(self: Path, other: Path | str, *args: Any) -> bool:
        if self == target.resolve():
            raise ValueError("paths are on different drives")
        return orig_is_relative_to(self, other, *args)

    monkeypatch.setattr(Path, "is_relative_to", _cross_drive)
    with pytest.raises(SecurityValidationError, match="escapes allowed workspace"):
        resolve_workspace_path("meter.csv", workspace_dir=workspace)


def test_resolve_workspace_path_rejects_symlink_escape_mocked_and_real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    outside_dir = tmp_path / "outside_secrets"
    workspace.mkdir()
    outside_dir.mkdir()
    secret_file = outside_dir / "secret.csv"
    secret_file.write_text("secret", encoding="utf-8")

    # 1. Deterministic mocked symlink escape (always runs, incl. Windows non-admin).
    fake_link = workspace / "link_secret.csv"
    fake_link.write_text("placeholder", encoding="utf-8")
    orig_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_link:
            return secret_file
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)
    with pytest.raises(SecurityValidationError, match="escapes allowed workspace"):
        resolve_workspace_path("link_secret.csv", workspace_dir=workspace)

    # Restore before real OS symlink attempt.
    monkeypatch.setattr(Path, "resolve", orig_resolve)
    real_link = workspace / "real_escape.csv"
    if _try_symlink(real_link, secret_file):
        with pytest.raises(SecurityValidationError, match="escapes allowed workspace"):
            resolve_workspace_path("real_escape.csv", workspace_dir=workspace)


def test_resolve_workspace_path_rejects_dangling_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    outside_dir = tmp_path / "outside_missing"
    workspace.mkdir()
    outside_target_dir = outside_dir / "nested"

    # 1. Deterministic mocked dangling symlink ancestor escape (always runs).
    dangling_parent = workspace / "dangling_dir"
    dangling_parent.mkdir()
    orig_resolve = Path.resolve

    def _mock_resolve(self: Path, strict: bool = False) -> Path:
        if self == dangling_parent:
            return outside_target_dir
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)
    with pytest.raises(SecurityValidationError, match="escapes allowed workspace"):
        resolve_workspace_path(
            "dangling_dir/new_bundle.zip",
            workspace_dir=workspace,
            allow_missing=True,
        )

    # Restore and test real dangling symlink if OS allows.
    monkeypatch.setattr(Path, "resolve", orig_resolve)
    real_dangling = workspace / "real_dangling.csv"
    if _try_symlink(real_dangling, outside_dir / "nonexistent.csv"):
        with pytest.raises(SecurityValidationError, match="escapes allowed workspace"):
            resolve_workspace_path("real_dangling.csv", workspace_dir=workspace, allow_missing=True)


def test_resolve_workspace_path_extra_allowed_roots_for_reads(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    shared_readonly = tmp_path / "shared_eval_data"
    workspace.mkdir()
    shared_readonly.mkdir()
    eval_file = shared_readonly / "eval.csv"
    eval_file.write_text("date,kwh\n", encoding="utf-8")

    with pytest.raises(SecurityValidationError):
        resolve_workspace_path(str(eval_file), workspace_dir=workspace)

    resolved = resolve_workspace_path(
        str(eval_file),
        workspace_dir=workspace,
        extra_allowed_roots=(shared_readonly,),
    )
    assert resolved == eval_file.resolve()


def test_mcp_tools_enforce_workspace_dir_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    outside_dir = tmp_path / "outside"
    workspace.mkdir()
    outside_dir.mkdir()
    inside_csv = _write_minimal_daily_csv(workspace / "raw" / "inside.csv")
    outside_csv = _write_minimal_daily_csv(outside_dir / "outside.csv")
    outside_bundle = outside_dir / "bundle.zip"
    outside_bundle.write_bytes(b"zip")

    class _FakeInsufficientError(ValueError):
        pass

    monkeypatch.setattr(
        reporting_module, "AuditBundleInsufficientDataError", _FakeInsufficientError, raising=False
    )
    monkeypatch.setattr(
        reporting_module,
        "export_audit_evidence_bundle",
        lambda **kwargs: make_audit_bundle_export_result(),
        raising=False,
    )
    monkeypatch.setattr(
        reporting_module,
        "verify_audit_evidence_bundle",
        lambda path, *, verify_grounding=True: make_audit_bundle_verification_result(verified=True),
        raising=False,
    )

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            # Allowed inside workspace.
            ok_prof = await client.call_tool("profile_meter_file", {"file_path": "raw/inside.csv"})
            ok_out = ProfileMeterFileOutput.model_validate(ok_prof.structured_content)
            assert ok_out.status == ToolStatus.OK
            assert inside_csv.exists()

            # Blocked escapes on profile_meter_file.
            for bad_path in ("../outside/outside.csv", str(outside_csv)):
                bad_prof = await client.call_tool("profile_meter_file", {"file_path": bad_path})
                bad_out = ProfileMeterFileOutput.model_validate(bad_prof.structured_content)
                assert bad_out.status == ToolStatus.VALIDATION_ERROR
                assert bad_out.profile is None

            # Blocked escapes on export_audit_bundle (output_dir & raw_input_paths).
            bad_exp_dir = await client.call_tool(
                "export_audit_bundle",
                {
                    "bundle_id": "bundle-esc-1",
                    "site_id": "site-1",
                    "output_dir": "../outside/export",
                },
            )
            bad_exp_dir_out = ExportAuditBundleOutput.model_validate(bad_exp_dir.structured_content)
            assert bad_exp_dir_out.status == ToolStatus.VALIDATION_ERROR
            assert bad_exp_dir_out.export_result is None

            bad_exp_raw = await client.call_tool(
                "export_audit_bundle",
                {
                    "bundle_id": "bundle-esc-2",
                    "site_id": "site-1",
                    "output_dir": "exports/b2",
                    "raw_input_paths": [str(outside_csv)],
                },
            )
            bad_exp_raw_out = ExportAuditBundleOutput.model_validate(bad_exp_raw.structured_content)
            assert bad_exp_raw_out.status == ToolStatus.VALIDATION_ERROR
            assert bad_exp_raw_out.export_result is None

            # Blocked escapes on verify_audit_bundle.
            for bad_bundle in ("../outside/bundle.zip", str(outside_bundle)):
                bad_ver = await client.call_tool(
                    "verify_audit_bundle",
                    {"bundle_path": bad_bundle},
                )
                bad_ver_out = VerifyAuditBundleOutput.model_validate(bad_ver.structured_content)
                assert bad_ver_out.status == ToolStatus.VALIDATION_ERROR
                assert bad_ver_out.verification is None

    asyncio.run(_run())


def test_export_audit_bundle_delegation_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    artifact_dir = tmp_path / "artifacts"
    workspace.mkdir()
    artifact_dir.mkdir()

    raw_a = _write_minimal_daily_csv(workspace / "pre" / "meter.csv")
    raw_b = _write_minimal_daily_csv(workspace / "post" / "meter.csv")
    model = make_baseline_artifact()
    (artifact_dir / f"{model.baseline_model_id}.json").write_text(
        model.model_dump_json(),
        encoding="utf-8",
    )
    gof = make_goodness_of_fit()
    savings = make_savings_result()
    pre_weather = make_weather_series(granularity=Granularity.DAILY)
    post_weather = make_weather_series(granularity=Granularity.DAILY).model_copy(
        update={"weather_series_id": "weather-post-01"}
    )

    captured: dict[str, Any] = {}
    expected_result = make_audit_bundle_export_result(bundle_format="zip")

    class _FakeInsufficientError(ValueError):
        pass

    def _fake_export(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return expected_result

    monkeypatch.setattr(
        reporting_module, "AuditBundleInsufficientDataError", _FakeInsufficientError, raising=False
    )
    monkeypatch.setattr(
        reporting_module, "export_audit_evidence_bundle", _fake_export, raising=False
    )

    server = create_mcp_server(artifact_dir=artifact_dir, workspace_dir=workspace)

    async def _run_ok() -> ExportAuditBundleOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "export_audit_bundle",
                {
                    "bundle_id": "bundle-001",
                    "site_id": "site-001",
                    "output_dir": "exports/bundle-001",
                    "baseline_model_id": model.baseline_model_id,
                    "goodness_of_fit": json.loads(gof.model_dump_json()),
                    "savings": json.loads(savings.model_dump_json()),
                    "raw_input_paths": ["pre/meter.csv", "post/meter.csv"],
                    "weather_series": json.loads(pre_weather.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "locale": "fr",
                },
            )
            return ExportAuditBundleOutput.model_validate(res.structured_content)

    out = asyncio.run(_run_ok())
    assert out.status == ToolStatus.OK
    assert out.export_result == expected_result
    assert captured["output_dir"] == (workspace / "exports" / "bundle-001").resolve(strict=False)
    assert captured["baseline_artifact"] == model
    assert captured["locale"] == "fr"
    raw_keys = list(captured["raw_inputs"].keys())
    assert len(raw_keys) == 2
    assert all(k.startswith("raw_src_") and k.endswith(".csv") for k in raw_keys)
    assert "meter.csv" not in " ".join(raw_keys)
    assert set(captured["raw_inputs"].values()) == {raw_a.resolve(), raw_b.resolve()}
    assert set(captured["weather_payloads"].keys()) == {
        "weather_series.json",
        "post_weather_series.json",
    }
    assert isinstance(captured["weather_payloads"]["weather_series.json"], bytes)
    assert json.loads(captured["weather_payloads"]["weather_series.json"].decode("utf-8"))[
        "weather_series_id"
    ] == pre_weather.weather_series_id

    # Now verify fail-closed mapping to ToolStatus.INSUFFICIENT_DATA.
    def _fail_closed(**kwargs: Any) -> Any:
        raise _FakeInsufficientError("Baseline insufficient; export refused.")

    monkeypatch.setattr(
        reporting_module, "export_audit_evidence_bundle", _fail_closed, raising=False
    )

    async def _run_refused() -> ExportAuditBundleOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "export_audit_bundle",
                {
                    "bundle_id": "bundle-bad",
                    "site_id": "site-syr-341-1",
                    "output_dir": "exports/refused",
                },
            )
            return ExportAuditBundleOutput.model_validate(res.structured_content)

    refused = asyncio.run(_run_refused())
    assert refused.status == ToolStatus.INSUFFICIENT_DATA
    assert refused.export_result is None
    assert refused.error_message is not None
    assert "refused" in refused.error_message.lower()


def test_verify_audit_bundle_pass_and_tamper_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    bundle_zip = workspace / "exports" / "bundle-001.zip"
    bundle_zip.parent.mkdir(parents=True)
    bundle_zip.write_bytes(b"fake-zip")

    ok_result = make_audit_bundle_verification_result(verified=True)
    tampered_result = make_audit_bundle_verification_result(verified=False)

    monkeypatch.setattr(
        reporting_module,
        "verify_audit_evidence_bundle",
        lambda path, *, verify_grounding=True: ok_result,
        raising=False,
    )
    server = create_mcp_server(workspace_dir=workspace)

    async def _call() -> VerifyAuditBundleOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "verify_audit_bundle",
                {"bundle_path": "exports/bundle-001.zip", "verify_grounding": True},
            )
            return VerifyAuditBundleOutput.model_validate(res.structured_content)

    passed = asyncio.run(_call())
    assert passed.status == ToolStatus.OK
    assert passed.verification is not None
    assert passed.verification.verified is True

    monkeypatch.setattr(
        reporting_module,
        "verify_audit_evidence_bundle",
        lambda path, *, verify_grounding=True: tampered_result,
        raising=False,
    )
    failed = asyncio.run(_call())
    assert failed.status == ToolStatus.OK
    assert failed.verification is not None
    assert failed.verification.verified is False
    assert failed.verification.digests_valid is False
    assert len(failed.verification.mismatched_paths) >= 1


def test_remote_mode_blocks_new_bundle_tools_host_paths(tmp_path: Path) -> None:
    cfg = RemoteSecurityConfig(remote_mode=True, allow_insecure_no_auth=True)
    server = create_mcp_server(remote_mode=True, security_config=cfg, workspace_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            exp_res = await client.call_tool(
                "export_audit_bundle",
                {
                    "bundle_id": "bundle-remote",
                    "site_id": "site-1",
                    "output_dir": str(tmp_path / "out"),
                },
            )
            exp_out = ExportAuditBundleOutput.model_validate(exp_res.structured_content)
            assert exp_out.status == ToolStatus.VALIDATION_ERROR
            assert exp_out.export_result is None
            assert exp_out.error_message is not None
            assert "remote mode" in exp_out.error_message.lower()

            ver_res = await client.call_tool(
                "verify_audit_bundle",
                {"bundle_path": str(tmp_path / "bundle.zip")},
            )
            ver_out = VerifyAuditBundleOutput.model_validate(ver_res.structured_content)
            assert ver_out.status == ToolStatus.VALIDATION_ERROR
            assert ver_out.verification is None
            assert ver_out.error_message is not None
            assert "remote mode" in ver_out.error_message.lower()

    asyncio.run(_run())


def test_cli_workspace_dir_and_env_config(tmp_path: Path) -> None:
    workspace = tmp_path / "cli_workspace"
    args = _parse_args(["--workspace-dir", str(workspace)])
    assert args.workspace_dir == workspace

    cfg = load_security_config_from_env(env={"METER_AUDIT_WORKSPACE_DIR": str(workspace)})
    assert cfg.workspace_dir == workspace

    with pytest.raises(ValueError, match="METER_AUDIT_WORKSPACE_DIR"):
        load_security_config_from_env(env={"METER_AUDIT_WORKSPACE_DIR": "bad\x00dir"})
