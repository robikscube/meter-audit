"""Unit and negative tests for meter-audit's MCPB v0.4 manifest and archive builder."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from deploy.mcpb import (
    MANIFEST_PATH,
    build_mcpb_archive,
    validate_mcpb_archive,
    validate_mcpb_manifest,
)
from deploy.mcpb.build_mcpb import main as cli_main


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


def test_manifest_is_valid_mcpb_v04_with_15_tools() -> None:
    manifest = validate_mcpb_manifest(MANIFEST_PATH)

    assert manifest["manifest_version"] == "0.4"
    assert manifest["name"] == "meter-audit"
    assert manifest["version"] == "2.5.0"
    assert manifest["server"]["type"] == "uv"
    assert manifest["server"]["entry_point"] == "modules/mcp_server/__main__.py"
    assert manifest["server"]["mcp_config"]["command"] == "uv"
    args = manifest["server"]["mcp_config"]["args"]
    ws_idx = args.index("--workspace-dir")
    assert args[ws_idx + 1] == "${user_config.workspace_dir}"
    assert manifest["user_config"]["workspace_dir"]["type"] == "directory"
    assert manifest["user_config"]["workspace_dir"]["required"] is True
    assert manifest["compatibility"]["platforms"] == ["darwin", "win32", "linux"]
    assert manifest["compatibility"]["runtimes"]["python"] == ">=3.11,<3.14"

    tool_names = [t["name"] for t in manifest["tools"]]
    assert len(tool_names) == 15
    assert "export_audit_bundle" in tool_names
    assert "verify_audit_bundle" in tool_names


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
    assert summary["server_type"] == "uv"
    assert summary["tool_count"] == 15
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
        assert "contracts/__init__.py" in names

        for info in infos:
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            assert info.external_attr == (0o644 << 16)

        for name in names:
            assert not name.startswith("apps/demo_ui/")
            assert not name.startswith("docs/")
            assert not name.startswith("evals/")
            assert not name.startswith(".git/")
            assert not name.startswith(".venv/")
            assert not name.startswith("artifacts/")
            assert "/tests/" not in f"/{name}"
            assert "/__pycache__/" not in f"/{name}"
            assert not name.endswith(".pyc")
            assert not name.endswith(".env")


def test_build_excludes_forbidden_files_from_synthetic_repo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "deploy" / "mcpb").mkdir(parents=True)
    (repo / "contracts" / "tests").mkdir(parents=True)
    (repo / "modules" / "mcp_server" / "tests").mkdir(parents=True)
    (repo / "modules" / "mcp_server" / "__pycache__").mkdir(parents=True)
    (repo / "apps" / "demo_ui").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / "evals").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)

    (repo / "deploy" / "mcpb" / "manifest.json").write_text(
        MANIFEST_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "pyproject.toml").write_text("[project]\nname='meter-audit'\n", encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "contracts" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "contracts" / "tests" / "test_x.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "server.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "__main__.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "tests" / "test_y.py").write_text("", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "__pycache__" / "server.cpython-313.pyc").write_bytes(b"x")
    (repo / "modules" / "mcp_server" / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "modules" / "mcp_server" / "key.pem").write_text("PEM", encoding="utf-8")
    (repo / "apps" / "demo_ui" / "web.py").write_text("", encoding="utf-8")
    (repo / "docs" / "progress.md").write_text("", encoding="utf-8")
    (repo / "evals" / "runner.py").write_text("", encoding="utf-8")
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    built = build_mcpb_archive(tmp_path / "synthetic.mcpb", repo_root=repo)
    with zipfile.ZipFile(built, "r") as zf:
        names = set(zf.namelist())

    assert names == {
        "contracts/__init__.py",
        "manifest.json",
        "modules/mcp_server/__main__.py",
        "modules/mcp_server/server.py",
        "pyproject.toml",
        "uv.lock",
    }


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
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb")
    tampered = _rewrite_zip_without(valid_zip, tmp_path / "no_lock.mcpb", {"uv.lock"})
    with pytest.raises(ValueError, match="uv\\.lock"):
        validate_mcpb_archive(tampered)


def test_negative_injected_demo_ui_in_archive(tmp_path: Path) -> None:
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb")
    tampered = _append_zip_entry(
        valid_zip, tmp_path / "demo_ui.mcpb", "apps/demo_ui/web.py", b"# forbidden"
    )
    with pytest.raises(ValueError, match="Excluded path"):
        validate_mcpb_archive(tampered)


def test_negative_injected_dotenv_in_archive(tmp_path: Path) -> None:
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb")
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
    valid_zip = build_mcpb_archive(tmp_path / "valid.mcpb")
    tampered = _append_zip_entry(valid_zip, tmp_path / "slip.mcpb", bad_entry, b"boom")
    with pytest.raises(ValueError, match="Archive entry"):
        validate_mcpb_archive(tampered)


def test_cli_validate_and_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["--validate-only"]) == 0
    manifest_out = json.loads(capsys.readouterr().out)
    assert manifest_out["manifest_version"] == "0.4"
    assert manifest_out["tool_count"] == 15

    target = tmp_path / "cli.mcpb"
    assert cli_main(["--output", str(target)]) == 0
    build_out = json.loads(capsys.readouterr().out)
    assert target.is_file()
    assert build_out["sha256"] == _sha256(target)

    assert cli_main(["--validate-only", "--output", str(target)]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["sha256"] == build_out["sha256"]
