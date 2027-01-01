"""Gate 2.6 (v2.6.0) real-data evaluation: Eval 11 (MCP App, Markup, Sandbox & Budget).

Validates all 5 Eval 11 acceptance criteria from ``docs/specs/v2_6_mcp_app.md`` using real
cached public datasets (Syracuse Figshare ``27155988`` unit ``341_1`` partial baseline and
BDG2 ``Fox_office_Clayton`` audit-ready run):

1. **Progressive Enhancement & Resource Contract**: Non-Apps MCP clients receive complete
   grounded text/JSON outputs from ``compare_retrofit_periods``, ``build_exploratory_trend``,
   and ``calculate_savings``; ``ui://meter-audit/review-board`` is served with
   ``mime_type == "text/html;profile=mcp-app"``, valid HTML, and empty ``connectDomains`` CSP;
   all 3 app-only tools expose ``meta["ui"]["visibility"] == ["app"]``.
2. **Bluebeam Markup & Eager Flag Persistence**: Validates ``MarkupSelection`` and
   ``PreAuditFlag`` context payloads; persists flags eagerly via app-only
   ``save_pre_audit_flag`` and reads back via ``list_pre_audit_flags``; confirms
   ``logs/pre_audit_flags.json`` and ``logs/pre_audit_checklist.md`` exist and ``/raw/``
   files retain identical SHA-256 hashes (non-destructive).
3. **Single-Mount Sandbox Containment & Empty CSP**: Verifies ``deploy/mcpb/workspace.py``
   scaffolds ``/raw/``, ``/cleaned/``, ``/logs/``, ``/exports/`` and rejects traversal;
   verifies app-only tools enforce workspace containment (rejecting ``../`` and outside
   absolute paths / unset workspace); verifies ``deploy/mcpb/Dockerfile.sandbox`` and
   ``docker-compose.sandbox.yml`` enforce single-mount containment, non-root ``65532:65532``,
   ``read_only: true``, ``cap_drop: ALL``, ``no-new-privileges:true``, and zero exposed ports;
   verifies ``.mcpb`` v0.4/``uv`` bundles ``modules/mcp_app/`` and excludes ``apps/demo_ui/``;
   verifies rendered HTML passes ``verify_html_csp_and_design_invariants(html)``.
4. **``< 1 MiB`` Payload Budget & Fail-Closed Syracuse ``341_1``**: Verifies initial tool
   payloads and ``build_review_board_payload(...)`` stay strictly ``< 1_048_576`` bytes;
   verifies multi-page pagination via ``paginate_meter_rows`` (> 100 rows); verifies
   Syracuse ``341_1`` partial baseline renders permanent
   ``NOT AUDIT-READY — INSUFFICIENT BASELINE DATA`` banner,
   ``export_certified_report_allowed=False``, zero counterfactuals, and zero savings leaks.
5. **Zero-Regression Guardrails**: Real BDG2 audit-ready run succeeds with
   ``audit_ready=True`` and deterministic savings/GOF intact without disturbing Evals 1–10.

Sibling Stage 1 modules (``modules.mcp_app``, ``modules.mcp_server``,
``deploy.mcpb.build_mcpb``, ``deploy.mcpb.workspace``) are imported lazily via
``importlib.import_module`` so this module lints and type-checks cleanly in isolation.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import re
import shutil
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

from contracts import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    BuildExploratoryTrendInput,
    CalculateSavingsOutput,
    CompareRetrofitPeriodsOutput,
    ExploratoryTrendPayload,
    ListPreAuditFlagsOutput,
    MarkupSelection,
    PaginateMeterRowsOutput,
    PreAuditFlag,
    PreAuditFlagsLog,
    ProfileMeterFileOutput,
    ReviewBoardPayload,
    SavePreAuditFlagOutput,
    ToolStatus,
)
from evals.datasets.manifest import CACHE_ROOT, sha256_file
from evals.metrics import EvalCaseResult
from evals.v2_1_evals import _load_daily_csv_contracts
from evals.v2_2_evals import find_exploratory_leaks

MAX_INITIAL_PAYLOAD_BYTES: Final[int] = 1_048_576
REQUIRED_WORKSPACE_SUBDIRS: Final[tuple[str, ...]] = ("raw", "cleaned", "logs", "exports")
APP_ONLY_TOOLS: Final[tuple[str, ...]] = (
    "paginate_meter_rows",
    "save_pre_audit_flag",
    "list_pre_audit_flags",
)
UI_LINKED_TOOLS: Final[tuple[str, ...]] = ("open_review_board",)
NON_UI_DOMAIN_TOOLS: Final[tuple[str, ...]] = (
    "compare_retrofit_periods",
    "build_exploratory_trend",
    "calculate_savings",
)
_REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
_FORBIDDEN_MCPB_PREFIXES: Final[tuple[str, ...]] = (
    "apps/demo_ui/",
    "docs/",
    "packages/",
)
_ALLOWED_MCPB_DOCS: Final[frozenset[str]] = frozenset({"docs/privacy_deployment_brief.md"})
_FORBIDDEN_MCPB_EXACT: Final[frozenset[str]] = frozenset(
    {"apps/demo_ui", "docs", "packages", "prd.md", "AGENTS.md", "design.md", "DESIGN.md"}
)
_REQUIRED_MCPB_FILES: Final[tuple[str, ...]] = (
    "manifest.json",
    "pyproject.toml",
    "uv.lock",
    "modules/mcp_app/__init__.py",
)
_REJECTED_STATUSES: Final[frozenset[ToolStatus]] = frozenset(
    {ToolStatus.VALIDATION_ERROR, ToolStatus.ERROR}
)


def _norm_zip_path(name: str) -> str:
    return name.replace("\\", "/").removeprefix("./")


def measure_utf8_json_bytes(payload: Any) -> int:
    """Return exact UTF-8 byte length of ``payload`` serialized as compact JSON."""
    if hasattr(payload, "model_dump_json"):
        raw = str(payload.model_dump_json())
    else:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return len(raw.encode("utf-8"))


def evaluate_payload_budget(
    payload: Any,
    *,
    label: str,
    max_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
) -> tuple[list[str], int]:
    """Verify ``payload`` serializes strictly under ``max_bytes`` UTF-8 bytes."""
    size = measure_utf8_json_bytes(payload)
    if size >= max_bytes:
        return [f"{label}: payload {size} bytes >= budget {max_bytes} bytes (< 1 MiB)."], size
    return [], size


def snapshot_directory_sha256(directory: Path) -> dict[str, str]:
    """Return deterministic relative-path -> SHA-256 map for every file under ``directory``."""
    if not directory.is_dir():
        return {}
    snap: dict[str, str] = {}
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        rel = path.relative_to(directory).as_posix()
        snap[rel] = sha256_file(path)
    return snap


def evaluate_resource_contract(
    resource: Any,
    *,
    contents_text: str | None = None,
    contents_mime: str | None = None,
    contents_meta: Mapping[str, Any] | None = None,
    expected_uri: str = MCP_APP_RESOURCE_URI,
    expected_mime: str = MCP_APP_MIME_TYPE,
) -> list[str]:
    """Validate SEP-1865 MCP App resource URI, MIME type, CSP metadata, and HTML shell."""
    errors: list[str] = []
    if resource is None:
        return [f"Missing MCP App resource {expected_uri!r}."]

    uri = str(getattr(resource, "uri", ""))
    if uri != expected_uri:
        errors.append(f"Expected resource URI {expected_uri!r}, got {uri!r}.")

    mime = getattr(resource, "mime_type", None) or getattr(resource, "mimeType", None)
    if mime != expected_mime:
        errors.append(f"Expected resource mime_type {expected_mime!r}, got {mime!r}.")

    if contents_mime is not None and contents_mime != expected_mime:
        errors.append(
            f"Expected resource contents mime_type {expected_mime!r}, got {contents_mime!r}."
        )

    meta_sources: list[Mapping[str, Any]] = []
    res_meta = getattr(resource, "meta", None)
    if isinstance(res_meta, Mapping):
        meta_sources.append(res_meta)
    if isinstance(contents_meta, Mapping):
        meta_sources.append(contents_meta)

    if not meta_sources:
        errors.append("Resource is missing SEP-1865 meta.ui.csp metadata.")
    else:
        found_csp = False
        for meta in meta_sources:
            ui = meta.get("ui")
            if not isinstance(ui, Mapping):
                continue
            csp = ui.get("csp")
            if not isinstance(csp, Mapping):
                continue
            found_csp = True
            connect_domains = csp.get("connectDomains")
            if connect_domains != []:
                errors.append(
                    f"Expected empty csp.connectDomains ([]), got {connect_domains!r}."
                )
        if not found_csp:
            errors.append("Resource meta is missing ui.csp mapping.")

    if contents_text is not None:
        lower = contents_text.lower()
        if not contents_text.strip() or "<html" not in lower or "</html>" not in lower:
            errors.append("Resource content is not a valid complete HTML document.")

    return errors


def evaluate_tool_ui_metadata(
    tools: Sequence[Any],
    *,
    expected_uri: str = MCP_APP_RESOURCE_URI,
    ui_linked_tools: Sequence[str] = UI_LINKED_TOOLS,
    app_only_tools: Sequence[str] = APP_ONLY_TOOLS,
) -> tuple[list[str], dict[str, int]]:
    """Verify ``meta.ui.resourceUri`` on model tools and ``meta.ui.visibility == ['app']``."""
    by_name: dict[str, Any] = {str(getattr(t, "name", "")): t for t in tools}
    errors: list[str] = []
    linked_ok = 0
    app_only_ok = 0

    for name in ui_linked_tools:
        tool = by_name.get(name)
        if tool is None:
            errors.append(f"Missing UI-linked tool: {name!r}.")
            continue
        meta = getattr(tool, "meta", None)
        ui = meta.get("ui") if isinstance(meta, Mapping) else None
        uri = ui.get("resourceUri") if isinstance(ui, Mapping) else None
        if uri == expected_uri:
            linked_ok += 1
        else:
            errors.append(
                f"Tool {name!r} expected meta.ui.resourceUri=={expected_uri!r}, got {uri!r}."
            )

    for name in app_only_tools:
        tool = by_name.get(name)
        if tool is None:
            errors.append(f"Missing app-only tool: {name!r}.")
            continue
        meta = getattr(tool, "meta", None)
        ui = meta.get("ui") if isinstance(meta, Mapping) else None
        visibility = ui.get("visibility") if isinstance(ui, Mapping) else None
        if visibility == ["app"]:
            app_only_ok += 1
        else:
            errors.append(
                f"Tool {name!r} expected meta.ui.visibility==['app'], got {visibility!r}."
            )

    for name in NON_UI_DOMAIN_TOOLS:
        tool = by_name.get(name)
        if tool is None:
            continue
        meta = getattr(tool, "meta", None)
        ui = meta.get("ui") if isinstance(meta, Mapping) else None
        if isinstance(ui, Mapping) and "resourceUri" in ui:
            errors.append(
                f"Non-payload domain tool {name!r} must not carry meta.ui.resourceUri."
            )

    return errors, {"ui_linked_tools_ok": linked_ok, "app_only_tools_ok": app_only_ok}


def evaluate_flag_persistence_artifacts(
    *,
    workspace_dir: Path,
    expected_flags: Sequence[PreAuditFlag],
    raw_sha_before: Mapping[str, str],
    raw_sha_after: Mapping[str, str],
) -> list[str]:
    """Verify eager ``logs/pre_audit_flags.json`` + checklist MD and immutable ``/raw/``."""
    errors: list[str] = []
    flags_json = workspace_dir / "logs" / "pre_audit_flags.json"
    checklist_md = workspace_dir / "logs" / "pre_audit_checklist.md"

    if not flags_json.is_file():
        errors.append(f"Missing persisted flags JSON: {flags_json}")
    else:
        try:
            log = PreAuditFlagsLog.model_validate_json(flags_json.read_text(encoding="utf-8"))
            persisted_ids = {f.flag_id for f in log.flags}
            for flag in expected_flags:
                if flag.flag_id not in persisted_ids:
                    errors.append(
                        f"Flag {flag.flag_id!r} missing from logs/pre_audit_flags.json."
                    )
        except (OSError, ValueError) as exc:
            errors.append(f"Invalid logs/pre_audit_flags.json: {exc}")

    if not checklist_md.is_file():
        errors.append(f"Missing persisted checklist Markdown: {checklist_md}")
    else:
        md_text = checklist_md.read_text(encoding="utf-8")
        if not md_text.strip():
            errors.append("logs/pre_audit_checklist.md is empty.")
        for flag in expected_flags:
            if flag.flag_id not in md_text and flag.target_label not in md_text:
                errors.append(
                    f"logs/pre_audit_checklist.md does not mention flag {flag.flag_id!r} "
                    f"or label {flag.target_label!r}."
                )

    if dict(raw_sha_before) != dict(raw_sha_after):
        errors.append(
            "Non-destructive invariant violated: /raw/ SHA-256 hashes changed after flag writes."
        )
    if not raw_sha_before:
        errors.append("Expected at least one file inside /raw/ for immutability check.")

    return errors


def evaluate_fail_closed_review_board(payload: ReviewBoardPayload) -> list[str]:
    """Assert Syracuse partial-baseline ``ReviewBoardPayload`` is strictly fail-closed."""
    errors: list[str] = []
    if payload.mode != "exploratory":
        errors.append(f"Expected mode=='exploratory', got {payload.mode!r}.")
    if payload.audit_ready is not False:
        errors.append(f"Expected audit_ready=False, got {payload.audit_ready!r}.")
    if payload.export_certified_report_allowed is not False:
        errors.append(
            "Expected export_certified_report_allowed=False, "
            f"got {payload.export_certified_report_allowed!r}."
        )
    if payload.warning_banner != NOT_AUDIT_READY_BANNER:
        errors.append(
            f"Expected warning_banner=={NOT_AUDIT_READY_BANNER!r}, "
            f"got {payload.warning_banner!r}."
        )
    if payload.executive_report is not None:
        errors.append("Expected executive_report=None on exploratory review board.")
    if payload.audit_comparison is not None:
        errors.append("Expected audit_comparison=None on exploratory review board.")
    if any(pt.counterfactual_kwh is not None for pt in payload.series):
        errors.append("Found non-None counterfactual_kwh in exploratory review board series.")
    if payload.exploratory_trend is None:
        errors.append("Expected populated exploratory_trend on exploratory review board.")
    else:
        exp_json = json.loads(payload.exploratory_trend.model_dump_json())
        leaks = find_exploratory_leaks(exp_json)
        if leaks:
            errors.append(f"Exploratory review board leaked forbidden keys: {leaks[:5]}")
    return errors


def _parse_simple_yaml_service(text: str) -> dict[str, Any]:
    """Minimal stdlib parser for ``docker-compose.sandbox.yml`` hardening directives."""
    lines = [
        raw.split("#", 1)[0].rstrip()
        for raw in text.splitlines()
        if raw.split("#", 1)[0].strip()
    ]
    service: dict[str, Any] = {
        "read_only": None,
        "user": None,
        "volumes": [],
        "ports": [],
        "cap_drop": [],
        "security_opt": [],
        "has_ports_key": False,
    }
    in_services = False
    service_indent: int | None = None
    prop_indent: int | None = None
    current_list_key: str | None = None

    for line in lines:
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if stripped == "services:":
            in_services = True
            service_indent = None
            prop_indent = None
            current_list_key = None
            continue
        if not in_services:
            continue
        if indent == 0 and not stripped.startswith("-"):
            in_services = False
            continue
        if service_indent is None:
            if stripped.endswith(":"):
                service_indent = indent
            continue
        if indent <= service_indent and not stripped.startswith("-"):
            # Next top-level service entry — stay focused on first sandbox service.
            break
        if stripped.startswith("-") and current_list_key is not None:
            item = stripped[1:].strip().strip('"').strip("'")
            service[current_list_key].append(item)
            continue
        if ":" not in stripped:
            continue
        key, _, raw_val = stripped.partition(":")
        key = key.strip()
        val = raw_val.strip()
        if prop_indent is None:
            prop_indent = indent
        if indent > prop_indent:
            continue
        current_list_key = None
        if key == "read_only":
            service["read_only"] = val.lower() == "true"
        elif key == "user":
            service["user"] = val.strip('"').strip("'")
        elif key in ("volumes", "ports", "cap_drop", "security_opt"):
            if key == "ports":
                service["has_ports_key"] = True
            if val.startswith("[") and val.endswith("]"):
                inner = val[1:-1].strip()
                items = [
                    p.strip().strip('"').strip("'")
                    for p in inner.split(",")
                    if p.strip()
                ]
                service[key].extend(items)
            elif not val:
                current_list_key = key
    return service


def evaluate_sandbox_dockerfile_and_compose(
    dockerfile_path: Path,
    compose_path: Path,
) -> tuple[list[str], dict[str, bool]]:
    """Verify ``Dockerfile.sandbox`` and ``docker-compose.sandbox.yml`` hardening rules."""
    errors: list[str] = []
    checks: dict[str, bool] = {
        "sandbox_dockerfile_non_root": False,
        "sandbox_dockerfile_no_demo_ui": False,
        "sandbox_compose_single_mount": False,
        "sandbox_compose_read_only": False,
        "sandbox_compose_cap_drop_all": False,
        "sandbox_compose_no_new_privs": False,
        "sandbox_compose_zero_ports": False,
    }

    if not dockerfile_path.is_file():
        errors.append(f"Missing Dockerfile.sandbox: {dockerfile_path}")
    else:
        df_text = dockerfile_path.read_text(encoding="utf-8")
        has_non_root = bool(
            re.search(r"^\s*USER\s+65532:65532\b", df_text, flags=re.MULTILINE)
        )
        checks["sandbox_dockerfile_non_root"] = has_non_root
        if not has_non_root:
            errors.append("Dockerfile.sandbox must run as USER 65532:65532.")

        copy_demo_ui = bool(
            re.search(r"^\s*(?:COPY|ADD)\b.*apps/demo_ui", df_text, flags=re.MULTILINE)
        )
        checks["sandbox_dockerfile_no_demo_ui"] = not copy_demo_ui
        if copy_demo_ui:
            errors.append("Dockerfile.sandbox must not COPY/ADD apps/demo_ui/.")

        if not re.search(r"^\s*(?:COPY|ADD)\b.*\bmodules\b", df_text, flags=re.MULTILINE):
            errors.append("Dockerfile.sandbox does not appear to COPY modules/.")

    if not compose_path.is_file():
        errors.append(f"Missing docker-compose.sandbox.yml: {compose_path}")
    else:
        compose_text = compose_path.read_text(encoding="utf-8")
        svc = _parse_simple_yaml_service(compose_text)

        volumes: list[str] = list(svc["volumes"])
        single_workspace_mount = len(volumes) == 1 and ":/workspace" in volumes[0]
        checks["sandbox_compose_single_mount"] = single_workspace_mount
        if not single_workspace_mount:
            errors.append(
                f"docker-compose.sandbox.yml must define exactly 1 /workspace bind mount, "
                f"got {volumes!r}."
            )

        is_ro = svc["read_only"] is True
        checks["sandbox_compose_read_only"] = is_ro
        if not is_ro:
            errors.append("docker-compose.sandbox.yml must set read_only: true.")

        cap_drop = [str(c).upper() for c in svc["cap_drop"]]
        has_cap_drop_all = "ALL" in cap_drop
        checks["sandbox_compose_cap_drop_all"] = has_cap_drop_all
        if not has_cap_drop_all:
            errors.append("docker-compose.sandbox.yml must set cap_drop: [ALL].")

        sec_opts = [str(o).lower() for o in svc["security_opt"]]
        has_nnp = any("no-new-privileges:true" in o for o in sec_opts)
        checks["sandbox_compose_no_new_privs"] = has_nnp
        if not has_nnp:
            errors.append(
                "docker-compose.sandbox.yml must set security_opt: [no-new-privileges:true]."
            )

        ports: list[str] = list(svc["ports"])
        zero_ports = len(ports) == 0
        checks["sandbox_compose_zero_ports"] = zero_ports
        if not zero_ports:
            errors.append(
                f"docker-compose.sandbox.yml must expose zero ports, got {ports!r}."
            )

        if svc["user"] is not None and svc["user"] != "65532:65532":
            errors.append(
                f"docker-compose.sandbox.yml user must be 65532:65532, got {svc['user']!r}."
            )

    return errors, checks


def evaluate_v2_6_mcpb_archive(
    manifest: Mapping[str, Any],
    archive_path: Path,
) -> tuple[list[str], dict[str, int | bool | str]]:
    """Validate ``.mcpb`` v0.4/``uv`` manifest + archive includes ``mcp_app``, no ``demo_ui``."""
    errors: list[str] = []
    metrics: dict[str, int | bool | str] = {}

    manifest_version = manifest.get("manifest_version")
    metrics["mcpb_manifest_version"] = str(manifest_version or "")
    if manifest_version != "0.4":
        errors.append(f"Expected manifest_version=='0.4', got {manifest_version!r}.")

    server_cfg = manifest.get("server")
    server_type = server_cfg.get("type") if isinstance(server_cfg, Mapping) else None
    metrics["mcpb_server_type"] = str(server_type or "")
    if server_type != "uv":
        errors.append(f"Expected server.type=='uv', got {server_type!r}.")

    tools_list = manifest.get("tools")
    tool_names = {
        str(t.get("name"))
        for t in (tools_list if isinstance(tools_list, list) else [])
        if isinstance(t, Mapping)
    }
    metrics["mcpb_tool_count"] = len(tool_names)
    for req_tool in (*UI_LINKED_TOOLS, *APP_ONLY_TOOLS):
        if req_tool not in tool_names:
            errors.append(f".mcpb manifest missing required tool: {req_tool!r}.")

    if not archive_path.is_file():
        errors.append(f".mcpb archive not found: {archive_path}")
        return errors, metrics

    with zipfile.ZipFile(archive_path, "r") as zf:
        entries = sorted(_norm_zip_path(n) for n in zf.namelist() if not n.endswith("/"))

    metrics["mcpb_entry_count"] = len(entries)
    entry_set = set(entries)
    for req_file in _REQUIRED_MCPB_FILES:
        if req_file not in entry_set:
            errors.append(f".mcpb archive missing required file: {req_file}")
    metrics["mcpb_includes_mcp_app"] = any(e.startswith("modules/mcp_app/") for e in entries)

    forbidden_hits = [
        name
        for name in entries
        if name not in _ALLOWED_MCPB_DOCS
        and (
            name in _FORBIDDEN_MCPB_EXACT
            or any(name.startswith(prefix) for prefix in _FORBIDDEN_MCPB_PREFIXES)
        )
    ]
    metrics["mcpb_forbidden_entries"] = len(forbidden_hits)
    if forbidden_hits:
        errors.append(f".mcpb archive leaked forbidden entries: {forbidden_hits[:10]}")

    return errors, metrics


def _inspect_workspace_helper(workspace_dir: Path) -> tuple[list[str], dict[str, bool]]:
    """Verify ``deploy.mcpb.workspace`` scaffolds layout and rejects traversal paths."""
    errors: list[str] = []
    flags: dict[str, bool] = {
        "workspace_layout_scaffolded": False,
        "workspace_traversal_rejected": False,
    }
    try:
        ws_mod = importlib.import_module("deploy.mcpb.workspace")
    except ModuleNotFoundError as exc:
        return [f"Criterion 3: could not import deploy.mcpb.workspace: {exc}"], flags

    scaffold_fn = getattr(ws_mod, "scaffold_workspace", None) or getattr(
        ws_mod, "ensure_workspace_layout", None
    )
    if callable(scaffold_fn):
        try:
            sig = inspect.signature(scaffold_fn)
            if "install_harness" in sig.parameters:
                scaffold_fn(workspace_dir, install_harness=False)
            else:
                scaffold_fn(workspace_dir)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            errors.append(f"Criterion 3: workspace scaffold raised error: {exc}")
    else:
        errors.append(
            "Criterion 3: deploy.mcpb.workspace missing scaffold_workspace/ensure_workspace_layout."
        )

    missing_subdirs = [
        d for d in REQUIRED_WORKSPACE_SUBDIRS if not (workspace_dir / d).is_dir()
    ]
    flags["workspace_layout_scaffolded"] = not missing_subdirs
    if missing_subdirs:
        errors.append(
            f"Criterion 3: workspace scaffold missing subdirectories: {missing_subdirs}."
        )

    resolve_fn = (
        getattr(ws_mod, "resolve_workspace_member_path", None)
        or getattr(ws_mod, "resolve_workspace_path", None)
        or getattr(ws_mod, "resolve_safe_workspace_path", None)
        or getattr(ws_mod, "validate_workspace_path", None)
    )
    if callable(resolve_fn):
        rejected = 0
        for probe in ("../escape.txt", "../../etc/passwd"):
            try:
                resolve_fn(workspace_dir, probe)
                errors.append(
                    f"Criterion 3: deploy.mcpb.workspace accepted traversal probe {probe!r}."
                )
            except (ValueError, PermissionError, OSError):
                rejected += 1
        flags["workspace_traversal_rejected"] = rejected == 2
    else:
        # Check validate_workspace_layout if no separate path resolver is exported.
        errors.append(
            "Criterion 3: deploy.mcpb.workspace missing path-traversal resolver helper."
        )

    return errors, flags


def _call_mcp_session(
    server: Any,
    fn: Any,
) -> Any:
    """Run an async callback receiving an open in-process ``mcp.Client``."""
    mcp_mod = importlib.import_module("mcp")
    client_cls = mcp_mod.Client

    async def _invoke() -> Any:
        async with client_cls(server) as client:
            return await fn(client)

    return asyncio.run(_invoke())


def _create_server(
    *,
    artifact_dir: Path,
    workspace_dir: Path | None,
) -> Any:
    mcp_server_mod = importlib.import_module("modules.mcp_server")
    return mcp_server_mod.create_mcp_server(
        artifact_dir=artifact_dir,
        workspace_dir=workspace_dir,
        extra_allowed_read_dirs=(),
    )


def _check_mcpb_v2_6(tmp_dir: Path, repo_root: Path) -> tuple[list[str], dict[str, Any]]:
    try:
        build_mod = importlib.import_module("deploy.mcpb.build_mcpb")
    except ModuleNotFoundError as exc:
        return [f"Criterion 3 (.mcpb): could not import deploy.mcpb.build_mcpb: {exc}"], {}

    errors: list[str] = []
    metrics: dict[str, Any] = {}
    try:
        manifest_path = Path(build_mod.MANIFEST_PATH)
        manifest = build_mod.validate_mcpb_manifest(manifest_path)
        archive_path = tmp_dir / "meter-audit-eval11.mcpb"
        built_path = Path(build_mod.build_mcpb_archive(archive_path, repo_root=repo_root))
        build_mod.validate_mcpb_archive(built_path)
        chk_errors, chk_metrics = evaluate_v2_6_mcpb_archive(manifest, built_path)
        errors.extend(chk_errors)
        metrics.update(chk_metrics)
        metrics["mcpb_size_bytes"] = built_path.stat().st_size if built_path.is_file() else 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        errors.append(f"Criterion 3 (.mcpb) validation failed: {exc}")
    return errors, metrics


def _build_board_and_check_html(
    mcp_app_mod: Any,
    *,
    label: str,
    kwargs: dict[str, Any],
) -> tuple[ReviewBoardPayload | None, list[str], int]:
    """Call ``build_review_board_payload``, check ``< 1 MiB``, render HTML & check CSP."""
    errors: list[str] = []
    try:
        payload: ReviewBoardPayload = mcp_app_mod.build_review_board_payload(**kwargs)
    except (ValueError, TypeError, RuntimeError) as exc:
        return None, [f"{label}: build_review_board_payload failed: {exc}"], 0

    budget_errs, byte_size = evaluate_payload_budget(payload, label=f"{label} ReviewBoardPayload")
    errors.extend(budget_errs)

    try:
        html = str(mcp_app_mod.render_review_board_html(initial_payload=payload))
        csp_violations = list(mcp_app_mod.verify_html_csp_and_design_invariants(html))
        if csp_violations:
            errors.extend(f"{label} HTML invariant: {v}" for v in csp_violations)
        if payload.mode == "exploratory" and NOT_AUDIT_READY_BANNER not in html:
            errors.append(
                f"{label}: rendered exploratory HTML missing banner {NOT_AUDIT_READY_BANNER!r}."
            )
    except (ValueError, TypeError, RuntimeError) as exc:
        errors.append(f"{label}: render/verify HTML failed: {exc}")

    return payload, errors, byte_size


def run_eval11_mcp_app_and_sandbox(
    *,
    cache_dir: Path = CACHE_ROOT,
    repo_root: Path | None = None,
) -> EvalCaseResult:
    """Eval 11 (Gate 2.6): MCP App review board, markup persistence, sandbox & budget."""
    resolved_repo = repo_root if repo_root is not None else _REPO_ROOT
    bdg2_2016_src = cache_dir / "bdg2" / "daily_Fox_office_Clayton_2016.csv"
    bdg2_2017_src = cache_dir / "bdg2" / "daily_Fox_office_Clayton_2017.csv"
    syr_pre_src = cache_dir / "syracuse" / "daily_341_1_before.csv"

    for req_path in (bdg2_2016_src, bdg2_2017_src, syr_pre_src):
        if not req_path.exists():
            return EvalCaseResult(
                eval_id="eval_11_v2_6_mcp_app",
                name="V2.6 MCP App Review Board, Markup Persistence & Sandbox",
                passed=False,
                summary=f"FAIL: Missing required real dataset file {req_path}.",
                failures=(str(req_path),),
            )

    try:
        mcp_app_mod = importlib.import_module("modules.mcp_app")
    except ModuleNotFoundError as exc:
        return EvalCaseResult(
            eval_id="eval_11_v2_6_mcp_app",
            name="V2.6 MCP App Review Board, Markup Persistence & Sandbox",
            passed=False,
            summary=f"FAIL: Missing modules.mcp_app: {exc}",
            failures=(str(exc),),
        )

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval11_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        workspace = tmp_dir / "workspace"
        artifact_dir = tmp_dir / "artifacts"
        outside_dir = tmp_dir / "outside_probe"
        unset_artifacts = tmp_dir / "unset_artifacts"
        for d in (workspace, artifact_dir, outside_dir, unset_artifacts):
            d.mkdir(parents=True, exist_ok=True)

        # Criterion 3a: scaffold workspace layout & verify traversal guard.
        ws_errs, ws_flags = _inspect_workspace_helper(workspace)
        failures.extend(ws_errs)
        metrics.update(ws_flags)
        raw_dir = workspace / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)

        bdg2_2016_csv = raw_dir / bdg2_2016_src.name
        bdg2_2017_csv = raw_dir / bdg2_2017_src.name
        syr_pre_csv = raw_dir / syr_pre_src.name
        outside_csv = outside_dir / "probe_outside.csv"
        shutil.copy2(bdg2_2016_src, bdg2_2016_csv)
        shutil.copy2(bdg2_2017_src, bdg2_2017_csv)
        shutil.copy2(syr_pre_src, syr_pre_csv)
        shutil.copy2(bdg2_2016_src, outside_csv)

        raw_sha_before = snapshot_directory_sha256(raw_dir)
        server = _create_server(artifact_dir=artifact_dir, workspace_dir=workspace)
        unset_server = _create_server(artifact_dir=unset_artifacts, workspace_dir=None)

        bdg2_pre_m, bdg2_pre_w = _load_daily_csv_contracts(
            bdg2_2016_csv, series_id="e11-bdg2-2016", site_id="Fox_office_Clayton"
        )
        bdg2_post_m, bdg2_post_w = _load_daily_csv_contracts(
            bdg2_2017_csv, series_id="e11-bdg2-2017", site_id="Fox_office_Clayton"
        )
        _, syr_pre_w = _load_daily_csv_contracts(
            syr_pre_csv,
            series_id="e11-syr-pre-w",
            site_id="syracuse_341_1",
            value_column="hvac_kwh",
        )

        # Run core MCP App protocol, progressive-enhancement, flag & pagination checks.
        async def _exercise_mcp(client: Any) -> dict[str, Any]:
            tools_res = await client.list_tools()
            resources_res = await client.list_resources()
            res_read = await client.read_resource(MCP_APP_RESOURCE_URI)

            cmp_res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(bdg2_pre_m.model_dump_json()),
                    "post_meter_series": json.loads(bdg2_post_m.model_dump_json()),
                    "site_id": "Fox_office_Clayton",
                    "pre_weather_series": json.loads(bdg2_pre_w.model_dump_json()),
                    "post_weather_series": json.loads(bdg2_post_w.model_dump_json()),
                    "rate_per_kwh": 0.15,
                    "co2_factor_kg_per_kwh": 0.40,
                },
            )
            cmp_raw = dict(cmp_res.structured_content or {})
            cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_raw)

            sav_out: CalculateSavingsOutput | None = None
            sav_raw: dict[str, Any] = {}
            if cmp_out.baseline_model is not None:
                sav_res = await client.call_tool(
                    "calculate_savings",
                    {
                        "baseline_model_id": cmp_out.baseline_model.baseline_model_id,
                        "baseline_model": json.loads(
                            cmp_out.baseline_model.model_dump_json()
                        ),
                        "post_meter_series": json.loads(bdg2_post_m.model_dump_json()),
                        "post_weather_series": json.loads(bdg2_post_w.model_dump_json()),
                        "rate_per_kwh": 0.15,
                        "co2_factor_kg_per_kwh": 0.40,
                    },
                )
                sav_raw = dict(sav_res.structured_content or {})
                sav_out = CalculateSavingsOutput.model_validate(sav_raw)

            syr_prof_res = await client.call_tool(
                "profile_meter_file",
                {
                    "file_path": str(syr_pre_csv),
                    "column_hints": {"timestamp": "date", "value": "hvac_kwh"},
                    "meter_scope": "submeter",
                    "companion_value_columns": ["overall_kwh", "refrigerator_kwh"],
                },
            )
            syr_prof_out = ProfileMeterFileOutput.model_validate(
                dict(syr_prof_res.structured_content or {})
            )

            exp_raw: dict[str, Any] = {}
            exp_out: ExploratoryTrendPayload | None = None
            if syr_prof_out.profile is not None:
                exp_in = BuildExploratoryTrendInput(
                    payload_id="eval11-syr-341-1",
                    site_id="syracuse_341_1",
                    meter_profile=syr_prof_out.profile,
                    weather_series=syr_pre_w,
                )
                exp_res = await client.call_tool(
                    "build_exploratory_trend",
                    json.loads(exp_in.model_dump_json()),
                )
                exp_raw = dict(exp_res.structured_content or {})
                exp_out = ExploratoryTrendPayload.model_validate(exp_raw)

            # Criterion 2: MarkupSelection -> PreAuditFlag -> save/list eager persistence
            sel_gap = MarkupSelection(
                target_type="chart_range",
                target_id="range-2022-04-06-2022-06-01",
                target_label="HVAC zero-dropout span (2022-04-06 to 2022-06-01)",
                start_date=date(2022, 4, 6),
                end_date=date(2022, 6, 1),
                summary="Suspected 57-day stuck-at-zero meter dropout in Syracuse 341_1.",
                suggested_category="gap",
            )
            flag_1 = PreAuditFlag(
                flag_id="eval11-flag-001",
                site_id="syracuse_341_1",
                target_type=sel_gap.target_type,
                target_id=sel_gap.target_id,
                target_label=sel_gap.target_label,
                start_date=sel_gap.start_date,
                end_date=sel_gap.end_date,
                category="gap",
                note=sel_gap.summary,
                created_at=datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC),
            )
            sel_row = MarkupSelection(
                target_type="table_row",
                target_id="row-0001",
                target_label="BDG2 Fox_office_Clayton 2016-01-01",
                start_date=date(2016, 1, 1),
                end_date=date(2016, 1, 1),
                summary="Holiday baseload check requested by auditor.",
                suggested_category="billing",
            )
            flag_2 = PreAuditFlag(
                flag_id="eval11-flag-002",
                site_id="Fox_office_Clayton",
                target_type=sel_row.target_type,
                target_id=sel_row.target_id,
                target_label=sel_row.target_label,
                start_date=sel_row.start_date,
                end_date=sel_row.end_date,
                category="billing",
                note=sel_row.summary,
                created_at=datetime(2026, 12, 26, 9, 5, 0, tzinfo=UTC),
            )
            save_1_res = await client.call_tool(
                "save_pre_audit_flag",
                {
                    "flag": json.loads(flag_1.model_dump_json()),
                    "site_id": "syracuse_341_1",
                },
            )
            save_2_res = await client.call_tool(
                "save_pre_audit_flag",
                {
                    "flag": json.loads(flag_2.model_dump_json()),
                    "site_id": "Fox_office_Clayton",
                },
            )
            list_res = await client.call_tool("list_pre_audit_flags", {})

            # V2.8.2 live-wire: invoke open_review_board for BDG2 audit-ready & Syracuse exploratory
            board_bdg2_res = await client.call_tool(
                "open_review_board",
                {"comparison_output": cmp_raw},
            )
            board_syr_res = await client.call_tool(
                "open_review_board",
                {"exploratory_trend": exp_raw},
            )

            # Criterion 4: multi-page pagination (> 100 rows) on BDG2 2016 (366 rows).
            page_1_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": str(bdg2_2016_csv), "offset": 0, "limit": 100},
            )
            page_2_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": str(bdg2_2016_csv), "offset": 100, "limit": 100},
            )
            page_last_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": str(bdg2_2016_csv), "offset": 300, "limit": 100},
            )

            # Criterion 3b: traversal rejections on paginate_meter_rows.
            rel_probe = f"../{outside_dir.name}/probe_outside.csv"
            trav_rel_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": rel_probe, "offset": 0, "limit": 10},
            )
            trav_abs_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": str(outside_csv.resolve()), "offset": 0, "limit": 10},
            )

            return {
                "tools": list(tools_res.tools),
                "resources": list(resources_res.resources),
                "res_read": res_read,
                "cmp_raw": cmp_raw,
                "cmp_out": cmp_out,
                "sav_raw": sav_raw,
                "sav_out": sav_out,
                "exp_raw": exp_raw,
                "exp_out": exp_out,
                "board_bdg2_res": board_bdg2_res,
                "board_syr_res": board_syr_res,
                "flags": (flag_1, flag_2),
                "save_1": SavePreAuditFlagOutput.model_validate(
                    dict(save_1_res.structured_content or {})
                ),
                "save_2": SavePreAuditFlagOutput.model_validate(
                    dict(save_2_res.structured_content or {})
                ),
                "list_flags": ListPreAuditFlagsOutput.model_validate(
                    dict(list_res.structured_content or {})
                ),
                "page_1": PaginateMeterRowsOutput.model_validate(
                    dict(page_1_res.structured_content or {})
                ),
                "page_2": PaginateMeterRowsOutput.model_validate(
                    dict(page_2_res.structured_content or {})
                ),
                "page_last": PaginateMeterRowsOutput.model_validate(
                    dict(page_last_res.structured_content or {})
                ),
                "trav_rel": PaginateMeterRowsOutput.model_validate(
                    dict(trav_rel_res.structured_content or {})
                ),
                "trav_abs": PaginateMeterRowsOutput.model_validate(
                    dict(trav_abs_res.structured_content or {})
                ),
            }

        try:
            mcp_data = _call_mcp_session(server, _exercise_mcp)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            return EvalCaseResult(
                eval_id="eval_11_v2_6_mcp_app",
                name="V2.6 MCP App Review Board, Markup Persistence & Sandbox",
                passed=False,
                summary=f"FAIL: In-process MCP session failed: {exc}",
                failures=(*failures, str(exc)),
                metrics=metrics,
            )

        # Criterion 1: Resource & Tool metadata
        resources = mcp_data["resources"]
        target_res = next(
            (r for r in resources if str(getattr(r, "uri", "")) == MCP_APP_RESOURCE_URI),
            None,
        )
        res_read = mcp_data["res_read"]
        first_content = res_read.contents[0] if getattr(res_read, "contents", ()) else None
        contents_text = getattr(first_content, "text", None) if first_content else None
        contents_mime = getattr(first_content, "mime_type", None) if first_content else None
        contents_meta = getattr(first_content, "meta", None) if first_content else None
        res_errs = evaluate_resource_contract(
            target_res,
            contents_text=contents_text,
            contents_mime=contents_mime,
            contents_meta=contents_meta,
        )
        metrics["resource_contract_ok"] = not res_errs
        failures.extend(f"Criterion 1: {e}" for e in res_errs)

        if isinstance(contents_text, str) and contents_text.strip():
            res_csp_errs = list(mcp_app_mod.verify_html_csp_and_design_invariants(contents_text))
            metrics["resource_html_csp_ok"] = not res_csp_errs
            failures.extend(f"Criterion 3 (resource HTML): {e}" for e in res_csp_errs)

        tool_meta_errs, tool_meta_metrics = evaluate_tool_ui_metadata(mcp_data["tools"])
        metrics.update(tool_meta_metrics)
        failures.extend(f"Criterion 1: {e}" for e in tool_meta_errs)

        # Criterion 1 & 5: Progressive enhancement on BDG2 & Syracuse
        cmp_out: CompareRetrofitPeriodsOutput = mcp_data["cmp_out"]
        sav_out: CalculateSavingsOutput | None = mcp_data["sav_out"]
        exp_out: ExploratoryTrendPayload | None = mcp_data["exp_out"]

        metrics["bdg2_audit_ready"] = bool(cmp_out.audit_ready)
        if (
            cmp_out.status != ToolStatus.OK
            or not cmp_out.audit_ready
            or cmp_out.audit_comparison is None
        ):
            failures.append(
                f"Criterion 5: BDG2 compare_retrofit_periods failed: "
                f"status={cmp_out.status}, audit_ready={cmp_out.audit_ready}, "
                f"err={cmp_out.error_message}."
            )
        else:
            bdg2_cmp = cmp_out.audit_comparison
            metrics["bdg2_savings_pct"] = round(bdg2_cmp.savings.savings_pct, 4)
            metrics["bdg2_passes_g14"] = bool(bdg2_cmp.goodness_of_fit.passes_ashrae_g14)
            if abs(bdg2_cmp.savings.savings_pct) > 5.0:
                pct = abs(bdg2_cmp.savings.savings_pct)
                failures.append(
                    f"Criterion 5: BDG2 control |savings_pct|={pct:.2f}% "
                    "exceeded 5.0% threshold."
                )
            if sav_out is None or sav_out.status != ToolStatus.OK or sav_out.savings is None:
                failures.append("Criterion 1: calculate_savings progressive fallback failed.")
            elif abs(sav_out.savings.savings_pct - bdg2_cmp.savings.savings_pct) > 1e-4:
                failures.append(
                    "Criterion 5: calculate_savings diverged from compare_retrofit_periods "
                    f"({sav_out.savings.savings_pct} vs {bdg2_cmp.savings.savings_pct})."
                )

        if exp_out is None or not exp_out.raw_points:
            failures.append("Criterion 1: Syracuse build_exploratory_trend returned no points.")

        # V2.8.2 Live-Wire check: open_review_board returns valid < 98 KB ReviewBoardPayloads
        board_bdg2_res = mcp_data["board_bdg2_res"]
        board_syr_res = mcp_data["board_syr_res"]
        if getattr(board_bdg2_res, "is_error", False) or not getattr(
            board_bdg2_res, "structured_content", None
        ):
            failures.append("Criterion 1 (live-wire): BDG2 open_review_board failed.")
        else:
            bdg2_live_payload = ReviewBoardPayload.model_validate(
                board_bdg2_res.structured_content
            )
            bdg2_live_bytes = measure_utf8_json_bytes(board_bdg2_res.structured_content)
            metrics["open_review_board_bdg2_bytes"] = bdg2_live_bytes
            if bdg2_live_payload.mode != "audit_ready" or not bdg2_live_payload.audit_ready:
                failures.append("Criterion 1 (live-wire): BDG2 board payload not audit_ready.")
            if bdg2_live_bytes >= 98_000:
                failures.append(
                    f"Criterion 4 (live-wire): BDG2 board payload {bdg2_live_bytes} B >= 98,000 B."
                )
            if [f.flag_id for f in bdg2_live_payload.flags] != ["eval11-flag-002"]:
                failures.append(
                    "Criterion 2 (live-wire): BDG2 open_review_board did not preload "
                    "site-filtered saved flag."
                )
        if getattr(board_syr_res, "is_error", False) or not getattr(
            board_syr_res, "structured_content", None
        ):
            failures.append("Criterion 1 (live-wire): Syracuse open_review_board failed.")
        else:
            syr_live_payload = ReviewBoardPayload.model_validate(
                board_syr_res.structured_content
            )
            syr_live_bytes = measure_utf8_json_bytes(board_syr_res.structured_content)
            metrics["open_review_board_syr_bytes"] = syr_live_bytes
            if (
                syr_live_payload.mode != "exploratory"
                or syr_live_payload.audit_ready
                or syr_live_payload.warning_banner != NOT_AUDIT_READY_BANNER
            ):
                failures.append("Criterion 4 (live-wire): Syracuse board payload not fail-closed.")
            if [f.flag_id for f in syr_live_payload.flags] != ["eval11-flag-001"]:
                failures.append(
                    "Criterion 2 (live-wire): Syracuse open_review_board did not preload "
                    "site-filtered saved flag."
                )
            if syr_live_bytes >= 98_000:
                failures.append(
                    "Criterion 4 (live-wire): Syracuse board payload "
                    f"{syr_live_bytes} B >= 98,000 B."
                )

        # Criterion 2: Flag persistence & /raw/ SHA-256 immutability
        flags_tuple: tuple[PreAuditFlag, PreAuditFlag] = mcp_data["flags"]
        save_1: SavePreAuditFlagOutput = mcp_data["save_1"]
        save_2: SavePreAuditFlagOutput = mcp_data["save_2"]
        list_out: ListPreAuditFlagsOutput = mcp_data["list_flags"]
        raw_sha_after = snapshot_directory_sha256(raw_dir)
        if save_1.status != ToolStatus.OK or save_2.status != ToolStatus.OK:
            failures.append(
                f"Criterion 2: save_pre_audit_flag failed "
                f"(s1={save_1.status}, s2={save_2.status})."
            )
        if list_out.status != ToolStatus.OK or len(list_out.flags) < 2:
            failures.append(
                f"Criterion 2: list_pre_audit_flags expected >=2 flags, "
                f"got status={list_out.status}, count={len(list_out.flags)}."
            )
        metrics["persisted_flag_count"] = len(list_out.flags)
        flag_errs = evaluate_flag_persistence_artifacts(
            workspace_dir=workspace,
            expected_flags=flags_tuple,
            raw_sha_before=raw_sha_before,
            raw_sha_after=raw_sha_after,
        )
        metrics["raw_hashes_immutable"] = dict(raw_sha_before) == dict(raw_sha_after)
        failures.extend(f"Criterion 2: {e}" for e in flag_errs)

        # Criterion 3b: Workspace containment on app-only tools (unset workspace + traversal)
        async def _exercise_unset_workspace(client: Any) -> dict[str, Any]:
            flag_json = json.loads(flags_tuple[0].model_dump_json())
            p_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": str(bdg2_2016_csv), "offset": 0, "limit": 10},
            )
            s_res = await client.call_tool("save_pre_audit_flag", {"flag": flag_json})
            l_res = await client.call_tool("list_pre_audit_flags", {})
            return {
                "paginate": PaginateMeterRowsOutput.model_validate(
                    dict(p_res.structured_content or {})
                ),
                "save": SavePreAuditFlagOutput.model_validate(
                    dict(s_res.structured_content or {})
                ),
                "list": ListPreAuditFlagsOutput.model_validate(
                    dict(l_res.structured_content or {})
                ),
            }

        unset_data = _call_mcp_session(unset_server, _exercise_unset_workspace)
        containment_ok = 0
        for label, out_obj in (
            ("paginate_meter_rows[rel]", mcp_data["trav_rel"]),
            ("paginate_meter_rows[abs]", mcp_data["trav_abs"]),
            ("paginate_meter_rows[unset_ws]", unset_data["paginate"]),
            ("save_pre_audit_flag[unset_ws]", unset_data["save"]),
            ("list_pre_audit_flags[unset_ws]", unset_data["list"]),
        ):
            if out_obj.status in _REJECTED_STATUSES:
                containment_ok += 1
            else:
                failures.append(
                    f"Criterion 3 ({label}): expected rejected status, got {out_obj.status}."
                )
        metrics["app_tool_containment_blocked"] = containment_ok

        # Criterion 4: < 1 MiB budget on initial MCP tool outputs
        for label, raw_payload in (
            ("compare_retrofit_periods", mcp_data["cmp_raw"]),
            ("calculate_savings", mcp_data["sav_raw"]),
            ("build_exploratory_trend", mcp_data["exp_raw"]),
            ("paginate_meter_rows[p1]", json.loads(mcp_data["page_1"].model_dump_json())),
        ):
            b_errs, b_bytes = evaluate_payload_budget(raw_payload, label=label)
            metrics[f"bytes_{label.replace('[', '_').replace(']', '')}"] = b_bytes
            failures.extend(f"Criterion 4: {e}" for e in b_errs)

        # Criterion 4: Multi-page pagination check on BDG2 2016 (366 rows)
        p1: PaginateMeterRowsOutput = mcp_data["page_1"]
        p2: PaginateMeterRowsOutput = mcp_data["page_2"]
        plast: PaginateMeterRowsOutput = mcp_data["page_last"]
        metrics["pagination_total_rows"] = p1.total_rows
        if (
            p1.status != ToolStatus.OK
            or p2.status != ToolStatus.OK
            or plast.status != ToolStatus.OK
        ):
            failures.append("Criterion 4: paginate_meter_rows failed on BDG2 2016 CSV.")
        else:
            p1_ids = {r.row_id for r in p1.rows}
            p2_ids = {r.row_id for r in p2.rows}
            if p1.total_rows != 366 or len(p1.rows) != 100 or not p1.has_more:
                failures.append(
                    f"Criterion 4: page 1 unexpected: total={p1.total_rows}, "
                    f"len={len(p1.rows)}, has_more={p1.has_more}."
                )
            if len(p2.rows) != 100 or not p2.has_more or (p1_ids & p2_ids):
                failures.append("Criterion 4: page 2 overlapped page 1 or had wrong count.")
            if len(plast.rows) != 66 or plast.has_more:
                failures.append(
                    f"Criterion 4: last page unexpected: len={len(plast.rows)}, "
                    f"has_more={plast.has_more}."
                )

        # Criterion 4: Build & verify Syracuse 341_1 fail-closed ReviewBoardPayload + HTML
        if exp_out is not None:
            syr_board, syr_errs, syr_bytes = _build_board_and_check_html(
                mcp_app_mod,
                label="Syracuse 341_1",
                kwargs={
                    "site_id": "syracuse_341_1",
                    "exploratory_trend": exp_out,
                    "flags": (flags_tuple[0],),
                },
            )
            metrics["bytes_board_syracuse"] = syr_bytes
            failures.extend(f"Criterion 4: {e}" for e in syr_errs)
            if syr_board is not None:
                fc_errs = evaluate_fail_closed_review_board(syr_board)
                metrics["syr_fail_closed_ok"] = not fc_errs
                failures.extend(f"Criterion 4: {e}" for e in fc_errs)

        # Criterion 5: Build & verify BDG2 audit-ready ReviewBoardPayload + HTML
        if cmp_out.audit_comparison is not None:
            bdg2_board, bdg2_errs, bdg2_bytes = _build_board_and_check_html(
                mcp_app_mod,
                label="BDG2 Fox_office_Clayton",
                kwargs={
                    "site_id": "Fox_office_Clayton",
                    "audit_comparison": cmp_out.audit_comparison,
                    "flags": (flags_tuple[1],),
                },
            )
            metrics["bytes_board_bdg2"] = bdg2_bytes
            failures.extend(f"Criterion 5: {e}" for e in bdg2_errs)
            if bdg2_board is not None and (
                not bdg2_board.audit_ready or not bdg2_board.export_certified_report_allowed
            ):
                failures.append(
                    "Criterion 5: BDG2 audit-ready board unexpectedly blocked certified export."
                )

        # Criterion 3c: Docker sandbox hardening & .mcpb v0.4/uv archive check
        sandbox_errs, sandbox_checks = evaluate_sandbox_dockerfile_and_compose(
            resolved_repo / "deploy" / "mcpb" / "Dockerfile.sandbox",
            resolved_repo / "deploy" / "mcpb" / "docker-compose.sandbox.yml",
        )
        metrics.update(sandbox_checks)
        failures.extend(f"Criterion 3 (Docker sandbox): {e}" for e in sandbox_errs)

        mcpb_errs, mcpb_metrics = _check_mcpb_v2_6(tmp_dir, resolved_repo)
        failures.extend(mcpb_errs)
        metrics.update(mcpb_metrics)

    passed = len(failures) == 0
    summary = (
        "PASS: Eval 11 verified progressive enhancement + ui:// empty connectDomains CSP; "
        f"flags={metrics.get('persisted_flag_count', 0)} persisted (/raw/ immutable="
        f"{metrics.get('raw_hashes_immutable', False)}); "
        f"containment={metrics.get('app_tool_containment_blocked', 0)}/5 blocked; "
        f"pagination={metrics.get('pagination_total_rows', 0)} rows (<1 MiB); "
        f"Syracuse fail-closed={metrics.get('syr_fail_closed_ok', False)}; "
        f"BDG2 audit_ready={metrics.get('bdg2_audit_ready', False)}; "
        f".mcpb tools={metrics.get('mcpb_tool_count', 0)}, "
        f"forbidden={metrics.get('mcpb_forbidden_entries', -1)}."
        if passed
        else f"FAIL: {len(failures)} Eval 11 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_11_v2_6_mcp_app",
        name="V2.6 MCP App Review Board, Markup Persistence & Sandbox",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
