"""Tests for Gate 2.6 workspace layout, traversal guards, and Docker sandbox hardening."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from deploy.mcpb import (
    CONTRACTOR_HARNESS_SOURCE,
    WORKSPACE_SUBDIRS,
    detect_cloud_sync_provider,
    install_contractor_harness,
    resolve_workspace_member_path,
    scaffold_workspace,
    validate_workspace_root,
)

_MCPB_DIR = Path(__file__).resolve().parents[1]
_DOCKERFILE_SANDBOX = _MCPB_DIR / "Dockerfile.sandbox"
_COMPOSE_SANDBOX = _MCPB_DIR / "docker-compose.sandbox.yml"


def test_scaffold_workspace_creates_layout_idempotently(tmp_path: Path) -> None:
    ws = tmp_path / "client_site_a"
    layout = scaffold_workspace(ws, install_harness=True)

    assert layout.root == ws.resolve()
    assert layout.created_dirs == WORKSPACE_SUBDIRS
    assert layout.raw_dir.is_dir()
    assert layout.cleaned_dir.is_dir()
    assert layout.logs_dir.is_dir()
    assert layout.exports_dir.is_dir()
    assert layout.contractor_harness_installed is True
    assert layout.contractor_harness_path == ws.resolve() / "AGENTS.md"
    assert layout.contractor_harness_path.is_file()
    harness_text = layout.contractor_harness_path.read_text(encoding="utf-8")
    assert "/raw/" in harness_text
    assert "/cleaned/" in harness_text
    assert "/logs/" in harness_text
    assert "/exports/" in harness_text
    assert "NOT AUDIT-READY" in harness_text
    assert "vc_redist.x64.exe" in harness_text

    # Second scaffold is idempotent and does not overwrite existing AGENTS.md.
    layout.contractor_harness_path.write_text("# Custom user harness\n", encoding="utf-8")
    second = scaffold_workspace(ws, install_harness=True, overwrite_harness=False)
    assert second.created_dirs == ()
    assert second.contractor_harness_installed is False
    assert (
        layout.contractor_harness_path.read_text(encoding="utf-8") == "# Custom user harness\n"
    )

    # Explicit overwrite refreshes harness content.
    dest, installed = install_contractor_harness(ws, overwrite=True)
    assert installed is True
    assert dest.read_bytes() == CONTRACTOR_HARNESS_SOURCE.read_bytes()


def test_scaffold_workspace_refuses_file_colliding_with_subdir(tmp_path: Path) -> None:
    ws = tmp_path / "bad_ws"
    ws.mkdir()
    (ws / "raw").write_text("not a directory\n", encoding="utf-8")

    with pytest.raises(NotADirectoryError, match="raw"):
        scaffold_workspace(ws)


@pytest.mark.parametrize(
    "bad_root",
    [
        "",
        "   ",
        "relative/../escape",
        "bad\x00root",
        "C:relative_drive",
    ],
)
def test_validate_workspace_root_rejects_bad_paths(bad_root: str) -> None:
    with pytest.raises(ValueError):
        validate_workspace_root(bad_root)


@pytest.mark.parametrize(
    "bad_rel",
    [
        "",
        "../outside.csv",
        "raw/../../outside.csv",
        "/etc/passwd",
        "\\Windows\\System32\\config",
        "C:\\Users\\secret.csv",
        "C:relative.csv",
        "logs/evil\x00.json",
    ],
)
def test_resolve_workspace_member_path_rejects_traversal(tmp_path: Path, bad_rel: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    with pytest.raises(ValueError):
        resolve_workspace_member_path(ws, bad_rel)


def test_resolve_workspace_member_path_allows_valid_relative_path(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = resolve_workspace_member_path(ws, "logs/pre_audit_flags.json")
    assert target == ws.resolve() / "logs" / "pre_audit_flags.json"
    assert target.is_relative_to(ws.resolve())


def test_resolve_workspace_member_path_rejects_escaping_symlink(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    outside = tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    secret = outside / "secret.csv"
    secret.write_text("secret\n", encoding="utf-8")
    link = ws / "raw_link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable in this environment: {exc}")

    with pytest.raises(ValueError, match="Symlink escapes workspace root"):
        resolve_workspace_member_path(ws, "raw_link/secret.csv")


@pytest.mark.parametrize(
    ("marker_name", "expected_provider"),
    [
        ("desktop.ini", "onedrive"),
        (".tmp.driveupload", "google_drive"),
        (".dropbox", "dropbox"),
    ],
)
def test_cloud_sync_detection_is_non_destructive(
    tmp_path: Path, marker_name: str, expected_provider: str
) -> None:
    ws = tmp_path / "synced_project"
    ws.mkdir()
    marker = ws / marker_name
    marker_payload = b"sync-metadata"
    marker.write_bytes(marker_payload)

    layout = scaffold_workspace(ws)
    assert layout.cloud_sync.provider == expected_provider
    assert marker_name in layout.cloud_sync.detected_markers
    assert layout.cloud_sync.warning is not None
    assert "offline" in layout.cloud_sync.warning.lower()

    # Sync metadata is preserved untouched.
    assert marker.exists()
    assert marker.read_bytes() == marker_payload


def test_cloud_sync_detection_by_path_token(tmp_path: Path) -> None:
    ws = tmp_path / "OneDrive" / "ProjectA"
    ws.mkdir(parents=True)
    info = detect_cloud_sync_provider(ws)
    assert info.provider == "onedrive"
    assert info.warning is not None


def test_dockerfile_sandbox_hardening_invariants() -> None:
    text = _DOCKERFILE_SANDBOX.read_text(encoding="utf-8")
    assert "FROM ghcr.io/astral-sh/uv:0.13.5 AS uv_bin" in text
    assert "FROM python:3.13-slim-trixie AS builder" in text
    assert "FROM cgr.dev/chainguard/python:latest AS runtime" in text
    assert "uv sync --frozen --no-dev --no-install-project --python 3.13" in text
    assert "USER 65532:65532" in text
    assert "ENTRYPOINT []" in text
    assert "METER_AUDIT_REMOTE_MODE=0" in text
    assert "HOME=/tmp" in text
    assert "TMPDIR=/tmp" in text
    assert "MPLCONFIGDIR=/tmp/matplotlib" in text
    assert "OMP_NUM_THREADS=2" in text
    assert "ORT_NUM_THREADS=2" in text
    assert "COPY contracts /app/contracts" in text
    assert "COPY modules /app/modules" in text
    assert "COPY deploy/mcpb/contractor_harness/AGENTS.md /app/contractor_harness/AGENTS.md" in text
    assert '"--transport", "stdio"' in text
    assert '"--workspace-dir", "/workspace"' in text
    assert '"--artifact-dir", "/workspace/logs/baseline_models"' in text
    assert "EXPOSE " not in text
    assert "COPY apps/" not in text
    assert "COPY packages/" not in text
    assert "COPY docs/" not in text
    assert "COPY evals/" not in text
    assert "COPY tests/" not in text


def test_docker_compose_sandbox_hardening_invariants() -> None:
    text = _COMPOSE_SANDBOX.read_text(encoding="utf-8")
    assert 'user: "65532:65532"' in text
    assert "read_only: true" in text
    assert "stdin_open: true" in text
    assert "network_mode: none" in text
    assert "ports: []" in text
    assert "no-new-privileges:true" in text
    assert "- ALL" in text
    assert "cap_drop:" in text
    assert re.search(
        r"tmpfs:\s*\n\s*-\s+/\w+:size=128m,mode=1777,noexec,nosuid,nodev",
        text,
    )
    assert ":/workspace:rw" in text
    assert "METER_AUDIT_WORKSPACE_DIR" in text
    assert "mem_limit: 1g" in text
    assert 'cpus: "1.0"' in text
    assert "pids_limit: 128" in text
    assert "apps/demo_ui" not in text

    # Exactly one volume bind-mount line under `volumes:`.
    lines = text.splitlines()
    vol_idx = lines.index("    volumes:")
    mount_lines: list[str] = []
    for line in lines[vol_idx + 1 :]:
        if line.startswith("      - "):
            mount_lines.append(line)
        else:
            break
    assert len(mount_lines) == 1
    assert ":/workspace:rw" in mount_lines[0]
