"""Deterministic MCPB v0.4 archive builder and strict validator for meter-audit.

Produces byte-for-byte reproducible ``.mcpb`` ZIP bundles using the official
``modelcontextprotocol/mcpb`` v0.4 ``server.type: "uv"`` specification:
- Includes ``manifest.json``, ``pyproject.toml``, ``uv.lock``, ``contracts/``,
  ``modules/`` (runtime code only, including ``modules/mcp_app/``), and
  ``contractor_harness/AGENTS.md``.
- Excludes ``apps/demo_ui/``, ``packages/``, ``docs/``, ``evals/``, ``.venv/``,
  ``.git/``, ``artifacts/``, ``tests/``, ``__pycache__/``, ``*.pyc``, ``.env*``,
  ``*.pem``, ``*.key``, and root local-only governance files (``AGENTS.md``,
  ``prd.md``, ``design.md``).
- Validates archive entries strictly against zip-slip attacks, symlink entries,
  missing required files, and forbidden files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Final

MANIFEST_PATH: Final[Path] = Path(__file__).resolve().parent / "manifest.json"
CONTRACTOR_HARNESS_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "contractor_harness" / "AGENTS.md"
)
CONTRACTOR_HARNESS_ARCNAME: Final[str] = "contractor_harness/AGENTS.md"
PRIVACY_BRIEF_ARCNAME: Final[str] = "docs/privacy_deployment_brief.md"
OCR_MANIFEST_ARCNAME: Final[str] = "modules/ingestion/ocr_models/manifest.json"
_DEFAULT_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

_FIXED_ZIP_DATE_TIME: Final[tuple[int, int, int, int, int, int]] = (2020, 1, 1, 0, 0, 0)
_FIXED_EXTERNAL_ATTR: Final[int] = 0o644 << 16
_ZIP_CREATE_SYSTEM_UNIX: Final[int] = 3
_ZIP_COMPRESS_LEVEL: Final[int] = 6
_SYMLINK_MODE_MASK: Final[int] = 0o170000
_SYMLINK_MODE: Final[int] = 0o120000

EXPECTED_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "ingest_raw_document",
        "profile_meter_file",
        "fetch_weather",
        "fetch_tmy_weather",
        "fit_baseline",
        "evaluate_fit",
        "calculate_savings",
        "detect_nre",
        "build_exploratory_trend",
        "compare_retrofit_periods",
        "calculate_dual_fuel_savings",
        "list_tariff_templates",
        "export_retscreen_handoff",
        "build_audit_evidence_bundle",
        "export_audit_bundle",
        "verify_audit_bundle",
        "open_review_board",
        "paginate_meter_rows",
        "save_pre_audit_flag",
        "list_pre_audit_flags",
        "delete_pre_audit_flag",
        "record_static_factor_checklist",
        "export_review_artifact",
    }
)

_REQUIRED_PLATFORMS: Final[frozenset[str]] = frozenset({"darwin", "win32", "linux"})
_REQUIRED_ARCHIVE_FILES: Final[tuple[str, ...]] = (
    "manifest.json",
    "pyproject.toml",
    "uv.lock",
    "modules/mcp_server/server.py",
    "modules/mcp_app/__init__.py",
    "contracts/__init__.py",
    OCR_MANIFEST_ARCNAME,
    CONTRACTOR_HARNESS_ARCNAME,
    PRIVACY_BRIEF_ARCNAME,
)
_INCLUDED_SOURCE_DIRS: Final[tuple[str, ...]] = ("contracts", "modules")

_EXCLUDED_TOP_LEVEL_DIRS: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".venv",
        "artifacts",
        "docs",
        "evals",
        "logs",
        "node_modules",
        "packages",
        "venv",
    }
)
_EXCLUDED_ROOT_FILES: Final[frozenset[str]] = frozenset(
    {
        "agents.md",
        "design.md",
        "prd.md",
    }
)
_EXCLUDED_ANY_DIRS: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "tests",
    }
)
_EXCLUDED_SUFFIXES: Final[tuple[str, ...]] = (
    ".key",
    ".p12",
    ".pem",
    ".pfx",
    ".pyc",
    ".pyo",
)
_EXCLUDED_FILENAMES: Final[frozenset[str]] = frozenset(
    {
        ".ds_store",
        ".env",
        "desktop.ini",
        "thumbs.db",
    }
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_non_empty_str(mapping: dict[str, Any], key: str, *, context: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context}.{key} must be a non-empty string.")
    return value


def _validate_safe_archive_path(raw_name: str, *, allow_dir_suffix: bool = False) -> str:
    """Validate a ZIP entry path against zip-slip and non-POSIX separators."""
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("Archive entry name must be a non-empty string.")
    if "\x00" in raw_name:
        raise ValueError(f"Archive entry contains null byte: {raw_name!r}.")
    if "\\" in raw_name:
        raise ValueError(f"Archive entry contains backslash separator: {raw_name!r}.")
    if raw_name.startswith("/"):
        raise ValueError(f"Archive entry must not be absolute: {raw_name!r}.")

    win_path = PureWindowsPath(raw_name)
    if win_path.drive or win_path.root:
        raise ValueError(f"Archive entry must not contain a drive/root prefix: {raw_name!r}.")

    normalized = raw_name[:-1] if allow_dir_suffix and raw_name.endswith("/") else raw_name
    if not normalized:
        raise ValueError(f"Archive entry name is empty after normalization: {raw_name!r}.")

    for part in normalized.split("/"):
        if part in ("", ".", ".."):
            raise ValueError(
                f"Archive entry contains forbidden path segment {part!r}: {raw_name!r}."
            )

    posix = PurePosixPath(normalized)
    if posix.is_absolute() or not posix.parts:
        raise ValueError(f"Archive entry is not a valid relative POSIX path: {raw_name!r}.")
    return "/".join(posix.parts)


def _is_excluded_path(rel_posix: str) -> bool:
    """Return True if a normalized POSIX relative path matches any exclusion rule."""
    if rel_posix.lower() == PRIVACY_BRIEF_ARCNAME.lower():
        return False
    parts = rel_posix.split("/")
    lower_parts = [part.lower() for part in parts]

    if lower_parts[0] in _EXCLUDED_TOP_LEVEL_DIRS:
        return True
    if len(lower_parts) == 1 and lower_parts[0] in _EXCLUDED_ROOT_FILES:
        return True
    if len(lower_parts) >= 2 and lower_parts[0] == "apps" and lower_parts[1] == "demo_ui":
        return True
    if any(part in _EXCLUDED_ANY_DIRS for part in lower_parts):
        return True

    filename = lower_parts[-1]
    if filename in _EXCLUDED_FILENAMES or filename.startswith(".env."):
        return True
    return filename.endswith(_EXCLUDED_SUFFIXES)


def _validate_manifest_data(data: Any) -> dict[str, Any]:
    """Validate parsed ``manifest.json`` against meter-audit's MCPB v0.4 rules."""
    if not isinstance(data, dict):
        raise ValueError("manifest.json root must be a JSON object.")

    if data.get("manifest_version") != "0.4":
        raise ValueError(
            f"manifest_version must be '0.4', got {data.get('manifest_version')!r}."
        )

    for key in ("name", "display_name", "version", "description", "license"):
        _require_non_empty_str(data, key, context="manifest")

    author = data.get("author")
    if not isinstance(author, dict):
        raise ValueError("manifest.author must be an object.")
    _require_non_empty_str(author, "name", context="manifest.author")

    repository = data.get("repository")
    if not isinstance(repository, dict):
        raise ValueError("manifest.repository must be an object.")
    _require_non_empty_str(repository, "type", context="manifest.repository")
    _require_non_empty_str(repository, "url", context="manifest.repository")

    server = data.get("server")
    if not isinstance(server, dict):
        raise ValueError("manifest.server must be an object.")
    if server.get("type") != "uv":
        raise ValueError(f"server.type must be 'uv', got {server.get('type')!r}.")

    entry_point = _require_non_empty_str(server, "entry_point", context="manifest.server")
    safe_entry_point = _validate_safe_archive_path(entry_point)
    if not safe_entry_point.endswith(".py"):
        raise ValueError(f"server.entry_point must be a .py file, got {entry_point!r}.")

    mcp_config = server.get("mcp_config")
    if not isinstance(mcp_config, dict):
        raise ValueError("manifest.server.mcp_config must be an object.")
    if mcp_config.get("command") != "uv":
        raise ValueError(
            f"server.mcp_config.command must be 'uv', got {mcp_config.get('command')!r}."
        )

    args = mcp_config.get("args")
    if not isinstance(args, list) or not args or not all(isinstance(a, str) and a for a in args):
        raise ValueError("server.mcp_config.args must be a non-empty list of strings.")

    ws_placeholder = "${user_config.workspace_dir}"
    try:
        flag_idx = args.index("--workspace-dir")
    except ValueError as exc:
        raise ValueError(
            "server.mcp_config.args must wire '--workspace-dir' to "
            "'${user_config.workspace_dir}'."
        ) from exc
    if flag_idx + 1 >= len(args) or args[flag_idx + 1] != ws_placeholder:
        raise ValueError(
            "server.mcp_config.args '--workspace-dir' must be followed immediately by "
            "'${user_config.workspace_dir}'."
        )

    if "env" in mcp_config:
        env = mcp_config["env"]
        if not isinstance(env, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            raise ValueError("server.mcp_config.env must be a string-to-string object.")

    user_config = data.get("user_config")
    if not isinstance(user_config, dict):
        raise ValueError("manifest.user_config must be an object.")
    workspace_cfg = user_config.get("workspace_dir")
    if not isinstance(workspace_cfg, dict):
        raise ValueError("manifest.user_config.workspace_dir must be defined.")
    if workspace_cfg.get("type") != "directory":
        raise ValueError(
            "manifest.user_config.workspace_dir.type must be 'directory', "
            f"got {workspace_cfg.get('type')!r}."
        )
    _require_non_empty_str(workspace_cfg, "title", context="manifest.user_config.workspace_dir")
    _require_non_empty_str(
        workspace_cfg, "description", context="manifest.user_config.workspace_dir"
    )
    if workspace_cfg.get("required") is not True:
        raise ValueError("manifest.user_config.workspace_dir.required must be true.")

    for cfg_key, cfg_val in user_config.items():
        if isinstance(cfg_val, dict) and cfg_val.get("sensitive") is True and cfg_val.get(
            "required"
        ) is True:
            raise ValueError(
                f"Local stdio MCPB manifest must not require secret user_config key {cfg_key!r}."
            )

    tools = data.get("tools")
    if not isinstance(tools, list) or not tools:
        raise ValueError("manifest.tools must be a non-empty list.")
    seen_tools: set[str] = set()
    for idx, tool in enumerate(tools):
        if not isinstance(tool, dict):
            raise ValueError(f"manifest.tools[{idx}] must be an object.")
        tool_name = _require_non_empty_str(tool, "name", context=f"manifest.tools[{idx}]")
        _require_non_empty_str(tool, "description", context=f"manifest.tools[{idx}]")
        if tool_name in seen_tools:
            raise ValueError(f"Duplicate tool declared in manifest.tools: {tool_name!r}.")
        seen_tools.add(tool_name)

    missing_tools = sorted(EXPECTED_TOOL_NAMES - seen_tools)
    extra_tools = sorted(seen_tools - EXPECTED_TOOL_NAMES)
    if missing_tools or extra_tools:
        details: list[str] = []
        if missing_tools:
            details.append(f"missing={missing_tools}")
        if extra_tools:
            details.append(f"unexpected={extra_tools}")
        raise ValueError(
            f"manifest.tools must match the {len(EXPECTED_TOOL_NAMES)} expected MCP tools "
            f"({', '.join(details)})."
        )

    compatibility = data.get("compatibility")
    if not isinstance(compatibility, dict):
        raise ValueError("manifest.compatibility must be an object.")
    platforms = compatibility.get("platforms")
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(p, str) for p in platforms)
    ):
        raise ValueError("manifest.compatibility.platforms must be a non-empty list of strings.")
    platform_set = set(platforms)
    if not _REQUIRED_PLATFORMS.issubset(platform_set):
        raise ValueError(
            f"manifest.compatibility.platforms must include {sorted(_REQUIRED_PLATFORMS)}, "
            f"got {sorted(platform_set)}."
        )
    unknown_platforms = platform_set - _REQUIRED_PLATFORMS
    if unknown_platforms:
        raise ValueError(
            f"manifest.compatibility.platforms contains unsupported values: "
            f"{sorted(unknown_platforms)}."
        )

    runtimes = compatibility.get("runtimes")
    if not isinstance(runtimes, dict):
        raise ValueError("manifest.compatibility.runtimes must be an object.")
    _require_non_empty_str(runtimes, "python", context="manifest.compatibility.runtimes")

    return data


def validate_mcpb_manifest(manifest_path: Path = MANIFEST_PATH) -> dict[str, Any]:
    """Read and validate an MCPB ``manifest.json`` file."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"MCPB manifest not found: {manifest_path}")
    try:
        raw = manifest_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in MCPB manifest {manifest_path}: {exc}") from exc
    return _validate_manifest_data(parsed)


def _collect_archive_sources(
    repo_root: Path,
    manifest_path: Path,
    harness_path: Path,
    privacy_brief_path: Path,
) -> dict[str, Path]:
    """Collect allowed runtime source files keyed by normalized POSIX archive path."""
    if harness_path.is_symlink():
        raise ValueError(
            f"Symlinks are forbidden inside MCPB bundle sources: {CONTRACTOR_HARNESS_ARCNAME}"
        )
    if not harness_path.is_file():
        raise FileNotFoundError(f"Required contractor harness file not found: {harness_path}")
    if privacy_brief_path.is_symlink():
        raise ValueError(
            f"Symlinks are forbidden inside MCPB bundle sources: {PRIVACY_BRIEF_ARCNAME}"
        )
    if not privacy_brief_path.is_file():
        raise FileNotFoundError(f"Required privacy brief file not found: {privacy_brief_path}")

    sources: dict[str, Path] = {
        "manifest.json": manifest_path,
        CONTRACTOR_HARNESS_ARCNAME: harness_path,
        PRIVACY_BRIEF_ARCNAME: privacy_brief_path,
    }

    for root_file in ("pyproject.toml", "uv.lock"):
        candidate = repo_root / root_file
        if not candidate.is_file():
            raise FileNotFoundError(f"Required MCPB root file not found: {candidate}")
        sources[root_file] = candidate

    for top_dir in _INCLUDED_SOURCE_DIRS:
        dir_path = repo_root / top_dir
        if not dir_path.is_dir():
            raise FileNotFoundError(f"Required MCPB source directory not found: {dir_path}")
        for entry in sorted(dir_path.rglob("*"), key=lambda p: p.as_posix()):
            rel_posix = entry.relative_to(repo_root).as_posix()
            if _is_excluded_path(rel_posix):
                continue
            if entry.is_symlink():
                raise ValueError(f"Symlinks are forbidden inside MCPB bundle sources: {rel_posix}")
            if not entry.is_file():
                continue
            safe_rel = _validate_safe_archive_path(rel_posix)
            sources[safe_rel] = entry

    return sources


def build_mcpb_archive(output_path: Path, *, repo_root: Path | None = None) -> Path:
    """Build a deterministic, validated ``.mcpb`` ZIP archive and return ``output_path``."""
    resolved_root = (repo_root if repo_root is not None else _DEFAULT_REPO_ROOT).resolve()
    candidate_manifest = resolved_root / "deploy" / "mcpb" / "manifest.json"
    manifest_src = candidate_manifest if candidate_manifest.is_file() else MANIFEST_PATH

    candidate_harness = resolved_root / "deploy" / "mcpb" / "contractor_harness" / "AGENTS.md"
    harness_src = candidate_harness if candidate_harness.is_file() else CONTRACTOR_HARNESS_PATH

    candidate_privacy = resolved_root / PRIVACY_BRIEF_ARCNAME
    default_privacy = _DEFAULT_REPO_ROOT / PRIVACY_BRIEF_ARCNAME
    privacy_src = candidate_privacy if candidate_privacy.is_file() else default_privacy

    validate_mcpb_manifest(manifest_src)
    sources = _collect_archive_sources(resolved_root, manifest_src, harness_src, privacy_src)

    resolved_output = Path(output_path)
    resolved_output.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(resolved_output, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(sources):
            data = sources[arcname].read_bytes()
            zinfo = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_DATE_TIME)
            zinfo.create_system = _ZIP_CREATE_SYSTEM_UNIX
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = _FIXED_EXTERNAL_ATTR
            zf.writestr(
                zinfo,
                data,
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=_ZIP_COMPRESS_LEVEL,
            )

    try:
        validate_mcpb_archive(resolved_output)
    except Exception:
        resolved_output.unlink(missing_ok=True)
        raise

    return resolved_output


def validate_mcpb_archive(archive_path: Path) -> dict[str, Any]:
    """Validate an ``.mcpb`` archive strictly against security and content rules."""
    if not archive_path.is_file():
        raise FileNotFoundError(f"MCPB archive not found: {archive_path}")

    try:
        zf_ctx = zipfile.ZipFile(archive_path, mode="r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid ZIP archive {archive_path}: {exc}") from exc

    with zf_ctx as zf:
        seen_entries: set[str] = set()
        file_entries: set[str] = set()

        for info in zf.infolist():
            raw_name = info.orig_filename
            mode_type = (info.external_attr >> 16) & _SYMLINK_MODE_MASK
            if mode_type == _SYMLINK_MODE:
                raise ValueError(
                    f"Symlink entries are forbidden in MCPB archive: {raw_name!r}"
                )

            _validate_safe_archive_path(raw_name, allow_dir_suffix=raw_name.endswith("/"))
            is_dir = info.filename.endswith("/")
            safe_name = _validate_safe_archive_path(info.filename, allow_dir_suffix=is_dir)
            if safe_name in seen_entries:
                raise ValueError(f"Duplicate entry in MCPB archive: {safe_name!r}")
            seen_entries.add(safe_name)

            if _is_excluded_path(safe_name):
                raise ValueError(f"Excluded path found in MCPB archive: {safe_name!r}")

            if not is_dir:
                file_entries.add(safe_name)

        missing_required = sorted(set(_REQUIRED_ARCHIVE_FILES) - file_entries)
        if missing_required:
            raise ValueError(
                f"Required file(s) missing from MCPB archive: {missing_required}"
            )

        try:
            manifest_bytes = zf.read("manifest.json")
            manifest_data = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid manifest.json inside MCPB archive: {exc}") from exc

        manifest = _validate_manifest_data(manifest_data)
        entry_point = _validate_safe_archive_path(manifest["server"]["entry_point"])
        if entry_point not in file_entries:
            raise ValueError(
                f"Declared server.entry_point missing from MCPB archive: {entry_point!r}"
            )

    return {
        "archive_path": str(archive_path),
        "sha256": _sha256_file(archive_path),
        "file_count": len(file_entries),
        "manifest_version": manifest["manifest_version"],
        "name": manifest["name"],
        "version": manifest["version"],
        "server_type": manifest["server"]["type"],
        "entry_point": entry_point,
        "tool_count": len(manifest["tools"]),
        "workspace_dir_required": manifest["user_config"]["workspace_dir"]["required"],
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build or validate a deterministic meter-audit MCPB v0.4 bundle."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Destination .mcpb archive path (or existing archive when used with --validate-only).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Optional repository root override (defaults to current repository root).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate manifest.json (or existing --output archive) without building.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.validate_only:
        if args.output is not None:
            summary = validate_mcpb_archive(args.output)
        else:
            manifest = validate_mcpb_manifest(MANIFEST_PATH)
            summary = {
                "manifest_path": str(MANIFEST_PATH),
                "manifest_version": manifest["manifest_version"],
                "name": manifest["name"],
                "version": manifest["version"],
                "server_type": manifest["server"]["type"],
                "tool_count": len(manifest["tools"]),
            }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0

    if args.output is None:
        print("Error: --output is required unless --validate-only is set.", file=sys.stderr)
        return 2

    archive_path = build_mcpb_archive(args.output, repo_root=args.repo_root)
    summary = validate_mcpb_archive(archive_path)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
