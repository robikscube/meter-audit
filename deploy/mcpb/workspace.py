"""Single-project workspace layout scaffolding and containment helpers.

Manages the canonical Gate 2.6 contractor workspace layout inside a single
allowlisted root directory:
- ``/raw/`` — immutable original client utility bills and weather files.
- ``/cleaned/`` — versioned agent-prepared normalized inputs.
- ``/logs/`` — eager ``pre_audit_flags.json``, ``pre_audit_checklist.md``,
  and baseline model artifacts.
- ``/exports/`` — ReportLab PDFs, RETScreen CSV/XLSX, and SHA-256 bundles.

Safely handles locally synced OneDrive, Google Drive, and Dropbox folders by
detecting sync markers non-destructively without touching or deleting metadata.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Final

WORKSPACE_SUBDIRS: Final[tuple[str, ...]] = ("raw", "cleaned", "logs", "exports")
CONTRACTOR_HARNESS_SOURCE: Final[Path] = (
    Path(__file__).resolve().parent / "contractor_harness" / "AGENTS.md"
)
CONTRACTOR_HARNESS_FILENAME: Final[str] = "AGENTS.md"

_CLOUD_SYNC_MARKERS: Final[dict[str, tuple[str, ...]]] = {
    "onedrive": (".onedrive", "desktop.ini", ".849c9593-d756-4e56-8d6e-42412f2a707b"),
    "google_drive": (".tmp.driveupload", ".tmp.drivedownload", ".shortcut-targets-by-id"),
    "dropbox": (".dropbox", ".dropbox.cache"),
}

_CLOUD_SYNC_PATH_TOKENS: Final[dict[str, tuple[str, ...]]] = {
    "onedrive": ("onedrive",),
    "google_drive": ("google drive", "googledrive", "my drive", "shared drives"),
    "dropbox": ("dropbox",),
}


@dataclass(frozen=True)
class CloudSyncInfo:
    """Non-destructive cloud-sync detection metadata for a project workspace."""

    provider: str | None
    detected_markers: tuple[str, ...]
    warning: str | None


@dataclass(frozen=True)
class WorkspaceLayout:
    """Validated single-project workspace layout and scaffolding summary."""

    root: Path
    raw_dir: Path
    cleaned_dir: Path
    logs_dir: Path
    exports_dir: Path
    created_dirs: tuple[str, ...]
    contractor_harness_path: Path | None
    contractor_harness_installed: bool
    cloud_sync: CloudSyncInfo


def _assert_no_raw_traversal(raw_text: str, *, label: str) -> None:
    if not raw_text or not raw_text.strip():
        raise ValueError(f"{label} must be a non-empty path.")
    if "\x00" in raw_text:
        raise ValueError(f"{label} contains a forbidden null byte: {raw_text!r}.")
    normalized = raw_text.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if ".." in parts:
        raise ValueError(f"{label} must not contain parent traversal ('..'): {raw_text!r}.")


def validate_workspace_root(workspace_dir: str | Path, *, must_exist: bool = False) -> Path:
    """Validate and canonicalize a single-project workspace root directory."""
    raw_text = str(workspace_dir)
    _assert_no_raw_traversal(raw_text, label="workspace_dir")

    win_path = PureWindowsPath(raw_text)
    if win_path.drive and not win_path.root:
        raise ValueError(
            f"workspace_dir must not use a drive-relative path: {raw_text!r}."
        )

    candidate = Path(workspace_dir).expanduser()
    resolved = candidate.resolve(strict=False)

    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"Workspace directory does not exist: {resolved}")
    if resolved.exists() and not resolved.is_dir():
        raise NotADirectoryError(f"Workspace root is not a directory: {resolved}")

    return resolved


def resolve_workspace_member_path(
    workspace_root: str | Path,
    relative_path: str | Path,
) -> Path:
    """Resolve a relative member path strictly inside ``workspace_root``.

    Rejects null bytes, ``..`` segments, absolute paths, Windows drive/root
    prefixes, and symlinks pointing outside the canonical workspace root.
    """
    canonical_root = validate_workspace_root(workspace_root, must_exist=False)
    raw_rel = str(relative_path)
    _assert_no_raw_traversal(raw_rel, label="relative_path")

    if raw_rel.startswith(("/", "\\")):
        raise ValueError(f"relative_path must not be absolute: {raw_rel!r}.")

    win_rel = PureWindowsPath(raw_rel)
    if win_rel.drive or win_rel.root:
        raise ValueError(
            f"relative_path must not contain a drive or root prefix: {raw_rel!r}."
        )

    posix_rel = raw_rel.replace("\\", "/")
    candidate = canonical_root.joinpath(*[p for p in posix_rel.split("/") if p and p != "."])

    # Walk every segment up to candidate to reject escaping symlinks even on missing leaf paths.
    current = canonical_root
    for part in candidate.relative_to(canonical_root).parts:
        current = current / part
        if current.is_symlink():
            target = current.resolve(strict=False)
            if not target.is_relative_to(canonical_root):
                raise ValueError(
                    f"Symlink escapes workspace root {canonical_root}: {raw_rel!r}"
                )

    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(canonical_root):
        raise ValueError(
            f"Resolved path escapes workspace root {canonical_root}: {raw_rel!r}"
        )
    return resolved


def detect_cloud_sync_provider(workspace_root: Path) -> CloudSyncInfo:
    """Detect OneDrive, Google Drive, or Dropbox sync metadata non-destructively."""
    markers_found: list[str] = []
    detected_provider: str | None = None

    existing_names: set[str] = set()
    if workspace_root.is_dir():
        try:
            existing_names = {entry.name.lower() for entry in workspace_root.iterdir()}
        except OSError:
            existing_names = set()

    for provider, marker_names in _CLOUD_SYNC_MARKERS.items():
        hits = [name for name in marker_names if name in existing_names]
        if hits:
            if detected_provider is None:
                detected_provider = provider
            markers_found.extend(hits)

    path_lower = workspace_root.as_posix().lower()
    if detected_provider is None:
        for provider, tokens in _CLOUD_SYNC_PATH_TOKENS.items():
            if any(token in path_lower for token in tokens):
                detected_provider = provider
                break

    if detected_provider is None:
        return CloudSyncInfo(provider=None, detected_markers=(), warning=None)

    warning = (
        f"Detected {detected_provider.replace('_', ' ').title()} synced folder. "
        "Enable offline availability ('Always keep on this device') so placeholder "
        "stubs are readable locally and inside Docker. Do not delete sync metadata."
    )
    return CloudSyncInfo(
        provider=detected_provider,
        detected_markers=tuple(sorted(set(markers_found))),
        warning=warning,
    )


def install_contractor_harness(
    workspace_dir: str | Path,
    *,
    overwrite: bool = False,
    harness_source: Path = CONTRACTOR_HARNESS_SOURCE,
) -> tuple[Path, bool]:
    """Copy ``contractor_harness/AGENTS.md`` into ``<workspace_dir>/AGENTS.md`` safely.

    Refuses symlink destinations and never overwrites an existing ``AGENTS.md``
    unless ``overwrite=True``. Returns ``(destination_path, installed_flag)``.
    """
    canonical_root = validate_workspace_root(workspace_dir, must_exist=False)
    if harness_source.is_symlink() or not harness_source.is_file():
        raise FileNotFoundError(
            f"Contractor harness source file is missing or invalid: {harness_source}"
        )

    canonical_root.mkdir(parents=True, exist_ok=True)
    dest = resolve_workspace_member_path(canonical_root, CONTRACTOR_HARNESS_FILENAME)
    if dest.is_symlink():
        raise ValueError(f"Refusing to write contractor harness over symlink: {dest}")
    if dest.exists() and not overwrite:
        return dest, False
    if dest.exists() and dest.is_dir():
        raise IsADirectoryError(f"Cannot install contractor harness over directory: {dest}")

    shutil.copyfile(harness_source, dest)
    return dest, True


def scaffold_workspace(
    workspace_dir: str | Path,
    *,
    install_harness: bool = False,
    overwrite_harness: bool = False,
    harness_source: Path = CONTRACTOR_HARNESS_SOURCE,
) -> WorkspaceLayout:
    """Create and validate ``/raw/``, ``/cleaned/``, ``/logs/``, and ``/exports/`` layout."""
    canonical_root = validate_workspace_root(workspace_dir, must_exist=False)
    canonical_root.mkdir(parents=True, exist_ok=True)

    created: list[str] = []
    subdir_paths: dict[str, Path] = {}
    for subdir in WORKSPACE_SUBDIRS:
        target = resolve_workspace_member_path(canonical_root, subdir)
        if target.is_symlink():
            resolved_target = target.resolve(strict=False)
            if not resolved_target.is_relative_to(canonical_root):
                raise ValueError(
                    f"Workspace subdirectory symlink escapes root {canonical_root}: {subdir!r}"
                )
        if target.exists() and not target.is_dir():
            raise NotADirectoryError(
                f"Workspace path {target} exists and is not a directory."
            )
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            created.append(subdir)
        subdir_paths[subdir] = target

    harness_path: Path | None = None
    harness_installed = False
    if install_harness:
        harness_path, harness_installed = install_contractor_harness(
            canonical_root,
            overwrite=overwrite_harness,
            harness_source=harness_source,
        )

    cloud_sync = detect_cloud_sync_provider(canonical_root)
    return WorkspaceLayout(
        root=canonical_root,
        raw_dir=subdir_paths["raw"],
        cleaned_dir=subdir_paths["cleaned"],
        logs_dir=subdir_paths["logs"],
        exports_dir=subdir_paths["exports"],
        created_dirs=tuple(created),
        contractor_harness_path=harness_path,
        contractor_harness_installed=harness_installed,
        cloud_sync=cloud_sync,
    )
