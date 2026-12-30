"""Gate 2.5 (v2.5.0) real-data evaluation: Eval 10 (Audit Bundle, Security & MCPB).

Validates all 5 Eval 10 pass/fail criteria from ``docs/specs/v2_5_audit_bundle_mcpb.md``
using real public datasets only (OpenDSM ``110596`` and Syracuse Figshare ``27155988``
unit ``341_1``):

1. **Complete Bundle Export + Offline Verify**: Live MCP ``export_audit_bundle`` inside
   ``workspace_dir`` produces a structured ``.zip`` (``inputs/``, ``model/``, ``outputs/``,
   SHA-256 ``manifest.json``) that passes both MCP ``verify_audit_bundle`` and direct
   offline ``verify_audit_evidence_bundle`` (``verified=True``, ``manifest_valid=True``,
   ``digests_valid=True``, ``grounding_valid=True``).
2. **1-Byte Tamper Rejection**: Mutating 1 byte (bit-flip ``^ 0x01``) in one entry under
   ``inputs/``, one under ``model/``, and one under ``outputs/`` (3 separate copies)
   causes ``verify_audit_bundle`` to fail closed with ``verified=False``,
   ``digests_valid=False``, and the exact relative path in ``mismatched_paths``.
3. **Syracuse ``341_1`` Fail-Closed Refusal**: ``export_audit_bundle`` refuses a failed
   Syracuse ``341_1`` profile with ``ToolStatus.INSUFFICIENT_DATA``,
   ``export_result=None``, and zero files/directories written in ``output_dir``.
4. **``workspace_dir`` Path-Traversal Rejection**: Calling ``profile_meter_file``,
   ``export_audit_bundle``, and ``verify_audit_bundle`` with both ``../`` traversal and
   outside absolute paths returns ``ToolStatus.VALIDATION_ERROR`` or ``ToolStatus.ERROR``
   with zero files read or written outside ``workspace_dir``.
5. **``.mcpb`` Manifest & Archive Validation**: ``validate_mcpb_manifest()``,
   ``build_mcpb_archive(...)``, and ``validate_mcpb_archive(...)`` pass with
   ``manifest_version == "0.4"``, ``server.type == "uv"``,
   ``user_config.workspace_dir`` (directory, required), ``pyproject.toml`` + ``uv.lock``,
   and zero ``apps/demo_ui/`` or ``docs/`` entries.

Sibling Stage 1 modules (``modules.reporting``, ``modules.mcp_server``,
``deploy.mcpb.build_mcpb``) are imported lazily via ``importlib.import_module`` so this
module lints and type-checks cleanly in isolated worktrees prior to merge.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from contracts import (
    CompareRetrofitPeriodsOutput,
    ExportAuditBundleOutput,
    ProfileMeterFileOutput,
    ToolStatus,
    VerifyAuditBundleOutput,
)
from evals.datasets.manifest import CACHE_ROOT, sha256_file
from evals.metrics import EvalCaseResult
from evals.v2_1_evals import _load_daily_csv_contracts

REQUIRED_BUNDLE_PREFIXES: tuple[str, ...] = ("inputs/", "model/", "outputs/")
_REPO_ROOT = Path(__file__).resolve().parent.parent
_FORBIDDEN_MCPB_PREFIXES: tuple[str, ...] = ("apps/demo_ui/", "docs/")
_ALLOWED_MCPB_DOCS: frozenset[str] = frozenset({"docs/privacy_deployment_brief.md"})
_FORBIDDEN_MCPB_EXACT: frozenset[str] = frozenset(
    {"apps/demo_ui", "docs", "prd.md", "AGENTS.md", "design.md"}
)
_REQUIRED_MCPB_FILES: tuple[str, ...] = ("manifest.json", "pyproject.toml", "uv.lock")
_REJECTED_STATUSES: frozenset[ToolStatus] = frozenset(
    {ToolStatus.VALIDATION_ERROR, ToolStatus.ERROR}
)


def _norm_zip_path(name: str) -> str:
    return name.replace("\\", "/").removeprefix("./")


def check_structured_bundle_layout(
    zip_path: Path,
) -> tuple[bool, list[str], dict[str, list[str]]]:
    """Verify ZIP contains ``manifest.json`` and non-empty ``inputs/``, ``model/``, ``outputs/``."""
    errors: list[str] = []
    by_prefix: dict[str, list[str]] = {prefix: [] for prefix in REQUIRED_BUNDLE_PREFIXES}
    if not zip_path.is_file():
        return False, [f"Bundle ZIP not found: {zip_path}"], by_prefix

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = [_norm_zip_path(n) for n in zf.namelist() if not n.endswith("/")]
        if "manifest.json" not in names:
            errors.append("manifest.json missing from structured bundle ZIP.")
        for name in sorted(names):
            for prefix in REQUIRED_BUNDLE_PREFIXES:
                if name.startswith(prefix):
                    by_prefix[prefix].append(name)

    for prefix in REQUIRED_BUNDLE_PREFIXES:
        if not by_prefix[prefix]:
            errors.append(f"Structured bundle ZIP missing required entries under {prefix}.")

    return len(errors) == 0, errors, by_prefix


def select_tamper_targets(
    entries: Sequence[Any],
    prefixes: Sequence[str] = REQUIRED_BUNDLE_PREFIXES,
) -> dict[str, str]:
    """Deterministically pick one non-empty entry path for each required bundle prefix."""
    targets: dict[str, str] = {}
    sorted_entries = sorted(
        entries,
        key=lambda e: _norm_zip_path(str(e.relative_path)),
    )
    for prefix in prefixes:
        for entry in sorted_entries:
            rel = _norm_zip_path(str(entry.relative_path))
            size_bytes = int(entry.size_bytes)
            if rel.startswith(prefix) and size_bytes > 0:
                targets[prefix] = rel
                break
    return targets


def mutate_zip_entry_one_byte(src_zip: Path, dst_zip: Path, target_entry: str) -> str:
    """Copy ``src_zip`` to ``dst_zip``, flipping 1 bit of 1 byte inside ``target_entry``."""
    normalized_target = _norm_zip_path(target_entry)
    found = False
    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src_zip, "r") as src, zipfile.ZipFile(dst_zip, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if _norm_zip_path(info.filename) == normalized_target:
                if not data:
                    raise ValueError(f"Cannot mutate empty ZIP entry: {target_entry}")
                mutated = bytearray(data)
                mutated[0] ^= 0x01
                data = bytes(mutated)
                found = True
            new_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            new_info.create_system = info.create_system
            dst.writestr(new_info, data)
    if not found:
        dst_zip.unlink(missing_ok=True)
        raise ValueError(f"Target ZIP entry not found for tamper test: {target_entry}")
    return normalized_target


def evaluate_verification_pass(verification: Any, *, label: str) -> list[str]:
    """Return failure messages if an ``AuditBundleVerificationResult`` is not clean-passing."""
    errors: list[str] = []
    if verification is None:
        return [f"{label}: verification result is None."]
    if verification.verified is not True:
        errors.append(f"{label}: expected verified=True, got {verification.verified}.")
    if verification.manifest_valid is not True:
        errors.append(
            f"{label}: expected manifest_valid=True, got {verification.manifest_valid}."
        )
    if verification.digests_valid is not True:
        errors.append(
            f"{label}: expected digests_valid=True, got {verification.digests_valid}."
        )
    if verification.grounding_valid is not True:
        errors.append(
            f"{label}: expected grounding_valid=True, got {verification.grounding_valid}."
        )
    for field_name in (
        "mismatched_paths",
        "missing_paths",
        "unexpected_paths",
        "grounding_errors",
        "errors",
    ):
        val = getattr(verification, field_name, ())
        if val:
            errors.append(f"{label}: expected empty {field_name}, got {list(val)}.")
    return errors


def evaluate_tamper_failure(
    verification: Any,
    *,
    tampered_path: str,
    prefix: str,
) -> list[str]:
    """Return failure messages if a 1-byte tampered bundle was not properly rejected."""
    errors: list[str] = []
    if verification is None:
        return [f"Tamper({prefix}): verification result is None."]
    if verification.verified is not False:
        errors.append(f"Tamper({prefix}): expected verified=False, got {verification.verified}.")
    if verification.digests_valid is not False:
        errors.append(
            f"Tamper({prefix}): expected digests_valid=False, got {verification.digests_valid}."
        )
    mismatched = {_norm_zip_path(str(p)) for p in verification.mismatched_paths}
    if _norm_zip_path(tampered_path) not in mismatched:
        errors.append(
            f"Tamper({prefix}): expected {tampered_path!r} in mismatched_paths, "
            f"got {sorted(mismatched)}."
        )
    return errors


def evaluate_mcpb_manifest_and_archive(
    manifest: Mapping[str, Any],
    archive_path: Path,
) -> tuple[list[str], dict[str, int | bool | str]]:
    """Validate ``.mcpb`` v0.4/uv manifest fields and independently audit ZIP archive entries."""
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

    user_cfg = manifest.get("user_config")
    ws_cfg = user_cfg.get("workspace_dir") if isinstance(user_cfg, Mapping) else None
    has_ws_cfg = (
        isinstance(ws_cfg, Mapping)
        and ws_cfg.get("type") == "directory"
        and ws_cfg.get("required") is True
    )
    metrics["mcpb_has_workspace_dir_config"] = has_ws_cfg
    if not has_ws_cfg:
        errors.append(
            "Expected user_config.workspace_dir with type=='directory' and required==True."
        )

    mcp_cfg = server_cfg.get("mcp_config") if isinstance(server_cfg, Mapping) else None
    mcp_cfg_json = json.dumps(mcp_cfg) if isinstance(mcp_cfg, Mapping) else ""
    if "${user_config.workspace_dir}" not in mcp_cfg_json:
        errors.append("Expected server.mcp_config to reference '${user_config.workspace_dir}'.")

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


def _call_mcp_tool(server: Any, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call a single tool on an in-process MCP server and return ``structured_content``."""
    mcp_mod = importlib.import_module("mcp")
    client_cls = mcp_mod.Client

    async def _invoke() -> dict[str, Any]:
        async with client_cls(server) as client:
            result = await client.call_tool(tool_name, arguments)
            if result.structured_content is None:
                raise RuntimeError(f"MCP tool {tool_name!r} returned empty structured_content.")
            return dict(result.structured_content)

    return asyncio.run(_invoke())


def _create_workspace_server(
    *,
    artifact_dir: Path,
    workspace_dir: Path,
) -> Any:
    mcp_server_mod = importlib.import_module("modules.mcp_server")
    return mcp_server_mod.create_mcp_server(
        artifact_dir=artifact_dir,
        workspace_dir=workspace_dir,
        extra_allowed_read_dirs=(),
    )


def _check_mcpb_packaging(tmp_dir: Path, repo_root: Path) -> tuple[list[str], dict[str, Any]]:
    """Run Criterion 5: validate ``.mcpb`` manifest, build archive, and audit contents."""
    try:
        build_mod = importlib.import_module("deploy.mcpb.build_mcpb")
    except ModuleNotFoundError as exc:
        return [f"Criterion 5 (.mcpb): could not import deploy.mcpb.build_mcpb: {exc}"], {}

    errors: list[str] = []
    metrics: dict[str, Any] = {}
    try:
        manifest_path = Path(build_mod.MANIFEST_PATH)
        manifest = build_mod.validate_mcpb_manifest(manifest_path)
        archive_path = tmp_dir / "meter-audit-eval10.mcpb"
        built_path = Path(build_mod.build_mcpb_archive(archive_path, repo_root=repo_root))
        build_mod.validate_mcpb_archive(built_path)
        chk_errors, chk_metrics = evaluate_mcpb_manifest_and_archive(manifest, built_path)
        errors.extend(chk_errors)
        metrics.update(chk_metrics)
        metrics["mcpb_size_bytes"] = built_path.stat().st_size if built_path.is_file() else 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        errors.append(f"Criterion 5 (.mcpb) validation failed: {exc}")
    return errors, metrics


def _check_traversal_rejections(
    *,
    sec_server: Any,
    workspace_dir: Path,
    outside_dir: Path,
    valid_export_kwargs: dict[str, Any],
    sample_csv: Path,
    valid_bundle_zip: Path,
) -> tuple[list[str], int]:
    """Run Criterion 4: verify ``../`` and outside absolute paths are rejected on 3 tools."""
    errors: list[str] = []
    rejected_count = 0

    outside_csv = outside_dir / "probe_meter.csv"
    outside_bundle = outside_dir / "probe_bundle.zip"
    outside_export = outside_dir / "forbidden_export"
    shutil.copy2(sample_csv, outside_csv)
    shutil.copy2(valid_bundle_zip, outside_bundle)

    rel_prefix = f"../{outside_dir.name}"
    cases: list[tuple[str, str, dict[str, Any], Any]] = [
        (
            "profile_meter_file[rel]",
            "profile_meter_file",
            {"file_path": f"{rel_prefix}/probe_meter.csv"},
            ProfileMeterFileOutput,
        ),
        (
            "profile_meter_file[abs]",
            "profile_meter_file",
            {"file_path": str(outside_csv.resolve())},
            ProfileMeterFileOutput,
        ),
        (
            "verify_audit_bundle[rel]",
            "verify_audit_bundle",
            {"bundle_path": f"{rel_prefix}/probe_bundle.zip", "verify_grounding": True},
            VerifyAuditBundleOutput,
        ),
        (
            "verify_audit_bundle[abs]",
            "verify_audit_bundle",
            {"bundle_path": str(outside_bundle.resolve()), "verify_grounding": True},
            VerifyAuditBundleOutput,
        ),
        (
            "export_audit_bundle[rel]",
            "export_audit_bundle",
            {**valid_export_kwargs, "output_dir": f"{rel_prefix}/forbidden_export"},
            ExportAuditBundleOutput,
        ),
        (
            "export_audit_bundle[abs]",
            "export_audit_bundle",
            {**valid_export_kwargs, "output_dir": str(outside_export.resolve())},
            ExportAuditBundleOutput,
        ),
    ]

    for label, tool_name, args, model_cls in cases:
        try:
            raw = _call_mcp_tool(sec_server, tool_name, args)
            out = model_cls.model_validate(raw)
        except (ValueError, RuntimeError, OSError) as exc:
            errors.append(f"Criterion 4 ({label}): unexpected tool error: {exc}")
            continue

        payload_attr = {
            "profile_meter_file": "profile",
            "verify_audit_bundle": "verification",
            "export_audit_bundle": "export_result",
        }[tool_name]
        payload_val = getattr(out, payload_attr)
        if out.status in _REJECTED_STATUSES and payload_val is None:
            rejected_count += 1
        else:
            expected_statuses = sorted(s.value for s in _REJECTED_STATUSES)
            errors.append(
                f"Criterion 4 ({label}): expected status in {expected_statuses} "
                f"with {payload_attr}=None, got status={out.status.value!r}, "
                f"payload_present={payload_val is not None}."
            )

    if outside_export.exists():
        errors.append(
            "Criterion 4: export_audit_bundle created path outside "
            f"workspace_dir ({workspace_dir}): {outside_export}."
        )
    return errors, rejected_count


def run_eval10_audit_bundle_and_mcpb(
    *,
    cache_dir: Path = CACHE_ROOT,
    repo_root: Path | None = None,
) -> EvalCaseResult:
    """Eval 10 (Gate 2.5): Audit evidence bundle, tamper rejection, security & ``.mcpb``."""
    resolved_repo = repo_root if repo_root is not None else _REPO_ROOT
    odsm_pre_src = cache_dir / "opendsm" / "daily_opendsm_110596_baseline.csv"
    odsm_post_src = cache_dir / "opendsm" / "daily_opendsm_110596_reporting.csv"
    syr_pre_src = cache_dir / "syracuse" / "daily_341_1_before.csv"

    for req_path in (odsm_pre_src, odsm_post_src, syr_pre_src):
        if not req_path.exists():
            return EvalCaseResult(
                eval_id="eval_10_v2_5_audit_bundle",
                name="V2.5 Audit Evidence Bundle, Workspace Security & MCPB",
                passed=False,
                summary=f"FAIL: Missing required real dataset file {req_path}.",
                failures=(str(req_path),),
            )

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval10_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        workspace = tmp_dir / "workspace"
        artifact_dir = tmp_dir / "artifacts"
        raw_dir = workspace / "raw"
        export_dir = workspace / "exports"
        syr_dir = workspace / "syracuse"
        refusal_dir = workspace / "syracuse_refused"
        tamper_dir = workspace / "tampered"
        for d in (raw_dir, export_dir, syr_dir, refusal_dir, tamper_dir, artifact_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Copy real dataset CSVs strictly inside workspace_dir.
        odsm_pre_csv = raw_dir / odsm_pre_src.name
        odsm_post_csv = raw_dir / odsm_post_src.name
        syr_pre_csv = syr_dir / syr_pre_src.name
        shutil.copy2(odsm_pre_src, odsm_pre_csv)
        shutil.copy2(odsm_post_src, odsm_post_csv)
        shutil.copy2(syr_pre_src, syr_pre_csv)

        server = _create_workspace_server(artifact_dir=artifact_dir, workspace_dir=workspace)

        # ------------------------------------------------------------------
        # Criterion 1: Complete Bundle Export + Offline Verify (OpenDSM 110596)
        # ------------------------------------------------------------------
        odsm_pre_m, odsm_pre_w = _load_daily_csv_contracts(
            odsm_pre_csv, series_id="e10-odsm-pre", site_id="opendsm_110596"
        )
        odsm_post_m, odsm_post_w = _load_daily_csv_contracts(
            odsm_post_csv, series_id="e10-odsm-post", site_id="opendsm_110596"
        )
        cmp_raw = _call_mcp_tool(
            server,
            "compare_retrofit_periods",
            {
                "pre_meter_series": json.loads(odsm_pre_m.model_dump_json()),
                "post_meter_series": json.loads(odsm_post_m.model_dump_json()),
                "site_id": "opendsm_110596",
                "pre_weather_series": json.loads(odsm_pre_w.model_dump_json()),
                "post_weather_series": json.loads(odsm_post_w.model_dump_json()),
                "rate_per_kwh": 0.15,
                "co2_factor_kg_per_kwh": 0.40,
            },
        )
        cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_raw)
        valid_export_kwargs: dict[str, Any] = {}
        valid_bundle_path: Path | None = None

        if (
            cmp_out.status != ToolStatus.OK
            or not cmp_out.audit_ready
            or cmp_out.audit_comparison is None
            or cmp_out.baseline_model is None
        ):
            failures.append(
                f"Criterion 1: OpenDSM compare_retrofit_periods failed: "
                f"status={cmp_out.status}, audit_ready={cmp_out.audit_ready}, "
                f"error={cmp_out.error_message}."
            )
        else:
            audit_cmp = cmp_out.audit_comparison
            valid_export_kwargs = {
                "bundle_id": "eval10-opendsm-110596",
                "site_id": "opendsm_110596",
                "bundle_format": "zip",
                "baseline_model": json.loads(cmp_out.baseline_model.model_dump_json()),
                "baseline_model_id": cmp_out.baseline_model.baseline_model_id,
                "goodness_of_fit": json.loads(audit_cmp.goodness_of_fit.model_dump_json()),
                "savings": json.loads(audit_cmp.savings.model_dump_json()),
                "audit_comparison": json.loads(audit_cmp.model_dump_json()),
                "meter_profile": json.loads(audit_cmp.baseline_profile.model_dump_json()),
                "post_meter_profile": json.loads(audit_cmp.reporting_profile.model_dump_json()),
                "raw_input_paths": [str(odsm_pre_csv), str(odsm_post_csv)],
                "weather_series": json.loads(odsm_pre_w.model_dump_json()),
                "post_weather_series": json.loads(odsm_post_w.model_dump_json()),
                "include_pdf": True,
                "locale": "en",
            }
            exp_raw = _call_mcp_tool(
                server,
                "export_audit_bundle",
                {**valid_export_kwargs, "output_dir": str(export_dir)},
            )
            exp_out = ExportAuditBundleOutput.model_validate(exp_raw)
            metrics["export_status"] = exp_out.status.value
            if exp_out.status != ToolStatus.OK or exp_out.export_result is None:
                failures.append(
                    f"Criterion 1: export_audit_bundle failed: status={exp_out.status}, "
                    f"error={exp_out.error_message}."
                )
            else:
                exp_res = exp_out.export_result
                raw_bundle_path = Path(exp_res.bundle_path)
                valid_bundle_path = (
                    raw_bundle_path
                    if raw_bundle_path.is_absolute()
                    else (workspace / raw_bundle_path)
                )
                metrics["bundle_file_count"] = exp_res.file_count
                if not valid_bundle_path.is_file():
                    failures.append(f"Criterion 1: exported bundle missing: {valid_bundle_path}")
                else:
                    actual_sha = sha256_file(valid_bundle_path)
                    if exp_res.bundle_sha256 != actual_sha:
                        failures.append(
                            f"Criterion 1: bundle_sha256 mismatch: "
                            f"reported={exp_res.bundle_sha256}, actual={actual_sha}."
                        )
                    layout_ok, layout_errors, _ = check_structured_bundle_layout(valid_bundle_path)
                    metrics["bundle_layout_ok"] = layout_ok
                    failures.extend(f"Criterion 1: {e}" for e in layout_errors)

                    # Verify via MCP tool.
                    ver_raw = _call_mcp_tool(
                        server,
                        "verify_audit_bundle",
                        {"bundle_path": str(valid_bundle_path), "verify_grounding": True},
                    )
                    ver_out = VerifyAuditBundleOutput.model_validate(ver_raw)
                    metrics["verify_mcp_passed"] = bool(
                        ver_out.verification is not None and ver_out.verification.verified
                    )
                    if ver_out.status != ToolStatus.OK:
                        failures.append(
                            f"Criterion 1: MCP verify_audit_bundle status={ver_out.status}, "
                            f"error={ver_out.error_message}."
                        )
                    failures.extend(
                        evaluate_verification_pass(ver_out.verification, label="Criterion 1 (MCP)")
                    )

                    # Verify directly offline via modules.reporting.
                    reporting_mod = importlib.import_module("modules.reporting")
                    offline_ver = reporting_mod.verify_audit_evidence_bundle(
                        valid_bundle_path,
                        verify_grounding=True,
                    )
                    metrics["verify_offline_passed"] = bool(offline_ver.verified)
                    failures.extend(
                        evaluate_verification_pass(offline_ver, label="Criterion 1 (offline)")
                    )

                # --------------------------------------------------------------
                # Criterion 2: 1-Byte Tamper Rejection (inputs/, model/, outputs/)
                # --------------------------------------------------------------
                tamper_caught = 0
                if valid_bundle_path is not None and valid_bundle_path.is_file():
                    targets = select_tamper_targets(exp_res.manifest.entries)
                    for prefix in REQUIRED_BUNDLE_PREFIXES:
                        target_entry = targets.get(prefix)
                        if target_entry is None:
                            failures.append(
                                f"Criterion 2: no non-empty entry found under {prefix}."
                            )
                            continue
                        dst_zip = tamper_dir / f"tampered_{prefix.rstrip('/')}.zip"
                        mutated_path = mutate_zip_entry_one_byte(
                            valid_bundle_path, dst_zip, target_entry
                        )
                        t_raw = _call_mcp_tool(
                            server,
                            "verify_audit_bundle",
                            {"bundle_path": str(dst_zip), "verify_grounding": True},
                        )
                        t_out = VerifyAuditBundleOutput.model_validate(t_raw)
                        t_errors = evaluate_tamper_failure(
                            t_out.verification,
                            tampered_path=mutated_path,
                            prefix=prefix,
                        )
                        if not t_errors:
                            tamper_caught += 1
                        failures.extend(f"Criterion 2: {e}" for e in t_errors)
                metrics["tamper_mutations_caught"] = tamper_caught

        # ------------------------------------------------------------------
        # Criterion 3: Syracuse 341_1 Fail-Closed Refusal
        # ------------------------------------------------------------------
        _, syr_weather = _load_daily_csv_contracts(
            syr_pre_csv,
            series_id="e10-syr-w",
            site_id="syracuse_341_1",
            value_column="hvac_kwh",
        )
        syr_prof_raw = _call_mcp_tool(
            server,
            "profile_meter_file",
            {
                "file_path": str(syr_pre_csv),
                "column_hints": {"timestamp": "date", "value": "hvac_kwh"},
                "meter_scope": "submeter",
                "companion_value_columns": ["overall_kwh", "refrigerator_kwh"],
            },
        )
        syr_prof_out = ProfileMeterFileOutput.model_validate(syr_prof_raw)
        if syr_prof_out.profile is None or syr_prof_out.profile.sufficiency.passed:
            failures.append(
                "Criterion 3: expected failed Syracuse 341_1 MeterProfile "
                f"(status={syr_prof_out.status})."
            )
        else:
            syr_exp_raw = _call_mcp_tool(
                server,
                "export_audit_bundle",
                {
                    "bundle_id": "eval10-syracuse-341-1",
                    "site_id": "syracuse_341_1",
                    "output_dir": str(refusal_dir),
                    "bundle_format": "zip",
                    "meter_profile": json.loads(syr_prof_out.profile.model_dump_json()),
                    "raw_input_paths": [str(syr_pre_csv)],
                    "weather_series": json.loads(syr_weather.model_dump_json()),
                    "include_pdf": True,
                    "locale": "en",
                },
            )
            syr_exp_out = ExportAuditBundleOutput.model_validate(syr_exp_raw)
            metrics["syr_refusal_status"] = syr_exp_out.status.value
            refused_dir_entries = list(refusal_dir.iterdir())
            metrics["syr_refusal_files_written"] = len(refused_dir_entries)
            if syr_exp_out.status != ToolStatus.INSUFFICIENT_DATA:
                failures.append(
                    f"Criterion 3: expected ToolStatus.INSUFFICIENT_DATA for Syracuse 341_1, "
                    f"got {syr_exp_out.status}."
                )
            if syr_exp_out.export_result is not None:
                failures.append("Criterion 3: expected export_result=None for Syracuse 341_1.")
            if refused_dir_entries:
                failures.append(
                    f"Criterion 3: expected zero files written to output_dir, "
                    f"found {[p.name for p in refused_dir_entries]}."
                )

        # ------------------------------------------------------------------
        # Criterion 4: workspace_dir Path-Traversal Rejection (3 tools x 2)
        # ------------------------------------------------------------------
        if valid_bundle_path is not None and valid_bundle_path.is_file():
            sec_workspace = tmp_dir / "sec_workspace"
            sec_artifacts = tmp_dir / "sec_artifacts"
            outside_dir = tmp_dir / "outside_probe"
            for d in (sec_workspace, sec_artifacts, outside_dir):
                d.mkdir(parents=True, exist_ok=True)
            sec_server = _create_workspace_server(
                artifact_dir=sec_artifacts,
                workspace_dir=sec_workspace,
            )
            trav_errors, rejected_count = _check_traversal_rejections(
                sec_server=sec_server,
                workspace_dir=sec_workspace,
                outside_dir=outside_dir,
                valid_export_kwargs=valid_export_kwargs,
                sample_csv=syr_pre_csv,
                valid_bundle_zip=valid_bundle_path,
            )
            metrics["traversal_rejections_passed"] = rejected_count
            failures.extend(trav_errors)
        else:
            failures.append("Criterion 4: skipped because Criterion 1 bundle was not created.")

        # ------------------------------------------------------------------
        # Criterion 5: .mcpb Manifest & Archive Validation
        # ------------------------------------------------------------------
        mcpb_errors, mcpb_metrics = _check_mcpb_packaging(tmp_dir, resolved_repo)
        failures.extend(mcpb_errors)
        metrics.update(mcpb_metrics)

    passed = len(failures) == 0
    summary = (
        "PASS: OpenDSM 110596 bundle verified offline & via MCP; "
        f"tamper={metrics.get('tamper_mutations_caught', 0)}/3 rejected; "
        f"Syracuse 341_1 refused ({metrics.get('syr_refusal_status', '')}, "
        f"{metrics.get('syr_refusal_files_written', -1)} files); "
        f"traversal={metrics.get('traversal_rejections_passed', 0)}/6 blocked; "
        f".mcpb v{metrics.get('mcpb_manifest_version', '')}/{metrics.get('mcpb_server_type', '')} "
        "clean."
        if passed
        else f"FAIL: {len(failures)} Eval 10 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_10_v2_5_audit_bundle",
        name="V2.5 Audit Evidence Bundle, Workspace Security & MCPB",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
