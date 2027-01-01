"""Unit and negative tests for meter-audit's MCPB v0.4 (2.8.3) manifest and archive builder."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from deploy.mcpb import (
    CONTRACTOR_HARNESS_ARCNAME,
    MANIFEST_PATH,
    build_mcpb_archive,
    validate_mcpb_archive,
    validate_mcpb_manifest,
)
from deploy.mcpb.build_mcpb import EXPECTED_TOOL_NAMES, OCR_MANIFEST_ARCNAME, PRIVACY_BRIEF_ARCNAME
from deploy.mcpb.build_mcpb import main as cli_main

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HAS_REAL_MCP_APP = (_REPO_ROOT / "modules" / "mcp_app" / "__init__.py").is_file()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_manifest(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _load_valid_manifest() -> dict[str, Any]:
    loaded = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _rewrite_zip_without(src: Path, dst: Path, drop_names: set[str]) -> Path:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename in drop_names:
                continue
            zout.writestr(info, zin.read(info.filename))
    return dst


def _append_zip_entry(src: Path, dst: Path, entry_name: str, payload: bytes) -> Path:
    placeholder = "Z" * len(entry_name)
    needs_raw_patch = "\\" in entry_name or "\x00" in entry_name
    zip_name = placeholder if needs_raw_patch else entry_name
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        zout.writestr(zip_name, payload)
    if needs_raw_patch:
        raw = dst.read_bytes().replace(placeholder.encode("ascii"), entry_name.encode("utf-8"))
        dst.write_bytes(raw)
    return dst


def _build_synthetic_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "deploy" / "mcpb" / "contractor_harness").mkdir(parents=True)
    (repo / "contracts" / "tests").mkdir(parents=True)
    (repo / "modules" / "mcp_server" / "tests").mkdir(parents=True)
    (repo / "modules" / "mcp_server" / "__pycache__").mkdir(parents=True)
    (repo / "modules" / "mcp_app" / "tests").mkdir(parents=True)
    (repo / "modules" / "ingestion" / "ocr_models").mkdir(parents=True)
    (repo / "apps" / "demo_ui").mkdir(parents=True)
    (repo / "packages" / "mcp-app-ui" / "src").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "privacy_deployment_brief.md").write_text(
        "# Privacy Deployment Brief\n", encoding="utf-8"
    )
    (repo / "evals").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)

    (repo / "deploy" / "mcpb" / "manifest.json").write_text(
        MANIFEST_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "deploy" / "mcpb" / "contractor_harness" / "AGENTS.md").write_text(
        "# Contractor Harness\n", encoding="utf-8"
    )
    (repo / "pyproject.toml").write_text("[project]\nname='meter-audit'\n", encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Root governance\n", encoding="utf-8")
    (repo / "prd.md").write_text("# PRD\n", encoding="utf-8")
    (repo / "design.md").write_text("# Design\n", encoding="utf-8")
    (repo / "contracts" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "contracts" / "tests" / "test_x.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "server.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "__main__.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "tests" / "test_y.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "__pycache__" / "server.cpython-313.pyc").write_bytes(b"x")
    (repo / "modules" / "mcp_server" / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "key.pem").write_text("PEM", encoding="utf-8")
    (repo / "modules" / "mcp_app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_app" / "tests" / "test_board.py").write_text("", encoding="utf-8")
    (repo / "modules" / "ingestion" / "ocr_models" / "manifest.json").write_text(
        '{"mode": "wheel_builtin"}\n', encoding="utf-8"
    )
    (repo / "apps" / "demo_ui" / "web.py").write_text("", encoding="utf-8")
    (repo / "packages" / "mcp-app-ui" / "src" / "index.ts").write_text("", encoding="utf-8")
    (repo / "docs" / "progress.md").write_text("", encoding="utf-8")
    (repo / "evals" / "runner.py").write_text("", encoding="utf-8")
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return repo


def test_manifest_is_valid_mcpb_v04_with_20_tools() -> None:
    manifest = validate_mcpb_manifest(MANIFEST_PATH)

    assert manifest["manifest_version"] == "0.4"
    assert manifest["name"] == "meter-audit"
    assert manifest["version"] == "2.8.3"
    assert manifest["server"]["type"] == "uv"
    assert manifest["server"]["entry_point"] == "modules/mcp_server/__main__.py"
    assert manifest["server"]["mcp_config"]["command"] == "uv"
    args = manifest["server"]["mcp_config"]["args"]
    ws_idx = args.index("--workspace-dir")
    assert args[ws_idx + 1] == "${user_config.workspace_dir}"
    art_idx = args.index("--artifact-dir")
    assert args[art_idx + 1].startswith("${user_config.workspace_dir}/")
    assert manifest["user_config"]["workspace_dir"]["type"] == "directory"
    assert manifest["user_config"]["workspace_dir"]["required"] is True
    assert manifest["compatibility"]["platforms"] == ["darwin", "win32", "linux"]
    assert manifest["compatibility"]["runtimes"]["python"] == ">=3.11,<3.14"

    tools_by_name = {t["name"]: t["description"] for t in manifest["tools"]}
    assert len(tools_by_name) == 23
    assert set(tools_by_name) == EXPECTED_TOOL_NAMES
    assert "ingest_raw_document" in tools_by_name
    assert "open_review_board" in tools_by_name
    assert "export_audit_bundle" in tools_by_name
    assert "verify_audit_bundle" in tools_by_name
    assert "record_static_factor_checklist" in tools_by_name
    for app_tool in (
        "paginate_meter_rows",
        "save_pre_audit_flag",
        "list_pre_audit_flags",
        "delete_pre_audit_flag",
        "export_review_artifact",
    ):
        assert app_tool in tools_by_name
        assert "app" in tools_by_name[app_tool].lower()
        assert "visibility" in tools_by_name[app_tool].lower()


def test_build_excludes_forbidden_files_from_synthetic_repo(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    built_a = build_mcpb_archive(tmp_path / "synthetic-a.mcpb", repo_root=repo)
    built_b = build_mcpb_archive(tmp_path / "synthetic-b.mcpb", repo_root=repo)

    assert _sha256(built_a) == _sha256(built_b)
    summary = validate_mcpb_archive(built_a)
    assert summary["version"] == "2.8.3"
    assert summary["tool_count"] == 23

    with zipfile.ZipFile(built_a, "r") as zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        assert names == sorted(names)
        for info in infos:
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            assert info.external_attr == (0o644 << 16)

    assert set(names) == {
        CONTRACTOR_HARNESS_ARCNAME,
        OCR_MANIFEST_ARCNAME,
        PRIVACY_BRIEF_ARCNAME,
        "contracts/__init__.py",
        "manifest.json",
        "modules/mcp_app/__init__.py",
        "modules/mcp_server/__main__.py",
        "modules/mcp_server/server.py",
        "pyproject.toml",
        "uv.lock",
    }
    assert "docs/progress.md" not in names
    assert "apps/demo_ui/web.py" not in names
    assert "packages/mcp-app-ui/src/index.ts" not in names
    assert "AGENTS.md" not in names
    assert "prd.md" not in names
    assert "design.md" not in names


@pytest.mark.skipif(not _HAS_REAL_MCP_APP, reason="modules/mcp_app/__init__.py not yet present")
def test_build_mcpb_archive_is_deterministic_and_valid(tmp_path: Path) -> None:
    archive_a = build_mcpb_archive(tmp_path / "meter-audit-a.mcpb")
    archive_b = build_mcpb_archive(tmp_path / "meter-audit-b.mcpb")

    sha_a = _sha256(archive_a)
    sha_b = _sha256(archive_b)
    assert sha_a == sha_b
    assert archive_a.read_bytes() == archive_b.read_bytes()

    summary = validate_mcpb_archive(archive_a)
    assert summary["sha256"] == sha_a
    assert summary["manifest_version"] == "0.4"
    assert summary["version"] == "2.8.3"
    assert summary["server_type"] == "uv"
    assert summary["tool_count"] == 23
    assert summary["workspace_dir_required"] is True

    with zipfile.ZipFile(archive_a, "r") as zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        assert names == sorted(names)
        assert "manifest.json" in names
        assert "pyproject.toml" in names
        assert "uv.lock" in names
        assert "modules/mcp_server/server.py" in names
        assert "modules/mcp_server/__main__.py" in names
        assert "modules/mcp_app/__init__.py" in names
        assert "contracts/__init__.py" in names
        assert OCR_MANIFEST_ARCNAME in names
        assert CONTRACTOR_HARNESS_ARCNAME in names
        assert PRIVACY_BRIEF_ARCNAME in names

        for info in infos:
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            assert info.external_attr == (0o644 << 16)

        for name in names:
            assert not name.startswith("apps/demo_ui/")
            assert not name.startswith("packages/")
            if name.startswith("docs/"):
                assert name == PRIVACY_BRIEF_ARCNAME
            assert not name.startswith("evals/")
            assert not name.startswith(".git/")
            assert not name.startswith(".venv/")
            assert not name.startswith("artifacts/")
            assert name != "AGENTS.md"
            assert "/tests/" not in f"/{name}"
            assert "/__pycache__/" not in f"/{name}"
            assert not name.endswith(".pyc")
            assert not name.endswith(".env")


def test_negative_wrong_manifest_version(tmp_path: Path) -> None:
    data = _load_valid_manifest()
    data["manifest_version"] = "0.3"
    bad = _write_manifest(tmp_path / "manifest.json", data)
    with pytest.raises(ValueError, match="manifest_version"):
        validate_mcpb_manifest(bad)


def test_negative_wrong_server_type(tmp_path: Path) -> None:
    data = _load_valid_manifest()
    data["server"]["type"] = "python"
    bad = _write_manifest(tmp_path / "manifest.json", data)
    with pytest.raises(ValueError, match="server\\.type"):
        validate_mcpb_manifest(bad)


def test_negative_missing_workspace_dir_user_config(tmp_path: Path) -> None:
    data = _load_valid_manifest()
    del data["user_config"]["workspace_dir"]
    bad = _write_manifest(tmp_path / "manifest.json", data)
    with pytest.raises(ValueError, match="workspace_dir"):
        validate_mcpb_manifest(bad)


def test_negative_unwired_workspace_dir_placeholder(tmp_path: Path) -> None:
    data = _load_valid_manifest()
    data["server"]["mcp_config"]["args"] = [
        "run",
        "--directory",
        "${__dirname}",
        "python",
        "-m",
        "modules.mcp_server",
        "--transport",
        "stdio",
    ]
    bad = _write_manifest(tmp_path / "manifest.json", data)
    with pytest.raises(ValueError, match="--workspace-dir"):
        validate_mcpb_manifest(bad)


def test_negative_missing_uv_lock_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _rewrite_zip_without(valid_zip, tmp_path / "no_lock.mcpb", {"uv.lock"})
    with pytest.raises(ValueError, match="uv\\.lock"):
        validate_mcpb_archive(tampered)


def test_negative_missing_mcp_app_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _rewrite_zip_without(
        valid_zip, tmp_path / "no_app.mcpb", {"modules/mcp_app/__init__.py"}
    )
    with pytest.raises(ValueError, match="modules/mcp_app/__init__\\.py"):
        validate_mcpb_archive(tampered)


def test_negative_missing_ocr_manifest_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _rewrite_zip_without(
        valid_zip, tmp_path / "no_ocr_manifest.mcpb", {OCR_MANIFEST_ARCNAME}
    )
    with pytest.raises(ValueError, match="modules/ingestion/ocr_models/manifest\\.json"):
        validate_mcpb_archive(tampered)


def test_negative_injected_demo_ui_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(
        valid_zip, tmp_path / "demo_ui.mcpb", "apps/demo_ui/web.py", b"# forbidden"
    )
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


def test_negative_injected_packages_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(
        valid_zip, tmp_path / "pkgs.mcpb", "packages/mcp-app-ui/src/index.ts", b"// forbidden"
    )
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


def test_negative_injected_root_agents_md_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(valid_zip, tmp_path / "agents.mcpb", "AGENTS.md", b"# root")
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


def test_negative_injected_dotenv_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(
        valid_zip, tmp_path / "dotenv.mcpb", "modules/.env", b"API_KEY=secret"
    )
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


@pytest.mark.parametrize(
    "bad_entry",
    [
        "../escape.py",
        "/etc/passwd",
        "modules\\mcp_server\\evil.py",
        "modules/evil\x00.py",
    ],
)
def test_negative_zip_slip_entries_rejected(tmp_path: Path, bad_entry: str) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(valid_zip, tmp_path / "slip.mcpb", bad_entry, b"boom")
    with pytest.raises(ValueError, match="Archive entry"):
        validate_mcpb_archive(tampered)


def test_negative_injected_other_doc_in_archive(tmp_path: Path) -> None:
    repo = _build_synthetic_repo(tmp_path)
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb", repo_root=repo)
    tampered = _append_zip_entry(
        valid_zip, tmp_path / "docs_leak.mcpb", "docs/progress.md", b"# leak"
    )
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


def test_cli_validate_and_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["--validate-only"]) == 0
    manifest_out = json.loads(capsys.readouterr().out)
    assert manifest_out["manifest_version"] == "0.4"
    assert manifest_out["version"] == "2.8.3"
    assert manifest_out["tool_count"] == 23

    repo = _build_synthetic_repo(tmp_path)
    target = tmp_path / "cli.mcpb"
    assert cli_main(["--output", str(target), "--repo-root", str(repo)]) == 0
    build_out = json.loads(capsys.readouterr().out)
    assert target.is_file()
    assert build_out["sha256"] == _sha256(target)

    assert cli_main(["--validate-only", "--output", str(target)]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["sha256"] == build_out["sha256"]
