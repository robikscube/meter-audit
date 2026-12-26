"""Immutable, byte-for-byte deterministic audit evidence bundles & offline verifier.

Supports both:
- Legacy ``v2_1_flat`` ZIP bundles via ``build_audit_evidence_bundle(...)`` (100%
  backward-compatible with Gate 2.1 / Eval 8).
- Structured ``v2_5_structured`` bundles (``inputs/``, ``model/``, ``outputs/``,
  ``manifest.json``) in deterministic ``zip`` or ``directory`` format via
  ``export_audit_evidence_bundle(...)``.
- Offline SHA-256 integrity, Zip-Slip/symlink safety, and number-grounding
  verification across both formats and both layouts via
  ``verify_audit_evidence_bundle(...)``.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import importlib.metadata
import io
import json
import os
import platform
import stat
import tempfile
import threading
import zipfile
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Any, Final

import reportlab  # type: ignore[import-untyped]
from pydantic import ValidationError

from contracts import (
    AuditBundleExportResult,
    AuditBundleFormat,
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    GoodnessOfFitResult,
    LocaleCode,
    ManualNraEntry,
    MeterProfile,
    SavingsResult,
)
from modules.reporting.pdf_export import export_executive_pdf
from modules.reporting.service import build_executive_report
from modules.reporting.verifier import verify_report_grounding

_FIXED_ZIP_DATE_TIME: Final[tuple[int, int, int, int, int, int]] = (2020, 1, 1, 0, 0, 0)
_FIXED_EXTERNAL_ATTR: Final[int] = 0o644 << 16
_ZIP_CREATE_SYSTEM_UNIX: Final[int] = 3
_ZIP_COMPRESS_LEVEL: Final[int] = 6
_EMPTY_INPUTS: Final[Mapping[str, Path | bytes]] = MappingProxyType({})
_REPORTLAB_LOCK = threading.Lock()

_REPORT_CANDIDATE_PATHS: Final[tuple[str, ...]] = (
    "outputs/executive_report.json",
    "report/executive_report.json",
)
_GOF_CANDIDATE_PATHS: Final[tuple[str, ...]] = (
    "outputs/goodness_of_fit.json",
    "results/goodness_of_fit.json",
)
_SAVINGS_CANDIDATE_PATHS: Final[tuple[str, ...]] = (
    "outputs/savings.json",
    "results/savings.json",
)
_COMPARISON_CANDIDATE_PATHS: Final[tuple[str, ...]] = (
    "outputs/audit_comparison.json",
    "results/audit_comparison.json",
)


class AuditBundleInsufficientDataError(ValueError):
    """Raised when an audit evidence bundle export is refused (fail-closed)."""


def _canonical_json_bytes(data: Any) -> bytes:
    return json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_relative_bundle_key(raw_key: str, *, namespace: str) -> str:
    """Validate an archive entry key strictly against path traversal and unsafe forms."""
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise ValueError(f"Empty key in '{namespace}' is not allowed.")
    if "\x00" in raw_key:
        raise ValueError(f"Null byte in '{namespace}' key is not allowed.")
    if "\\" in raw_key:
        raise ValueError(
            f"Backslash path separator in '{namespace}' key '{raw_key}' is not allowed."
        )
    if raw_key.startswith("/"):
        raise ValueError(f"Absolute path in '{namespace}' key '{raw_key}' is not allowed.")
    win_path = PureWindowsPath(raw_key)
    if win_path.drive or win_path.root:
        raise ValueError(f"Drive-rooted path in '{namespace}' key '{raw_key}' is not allowed.")

    # Reject path-traversal and dot segments on the raw key before normalization
    # (PurePosixPath strips leading "./" from .parts).
    for raw_part in raw_key.split("/"):
        if raw_part in ("", ".", ".."):
            raise ValueError(
                f"Path-traversal or relative segment '{raw_part}' in '{namespace}' key "
                f"'{raw_key}' is not allowed."
            )
    posix = PurePosixPath(raw_key)
    if posix.is_absolute():
        raise ValueError(f"Absolute path in '{namespace}' key '{raw_key}' is not allowed.")
    if not posix.parts:
        raise ValueError(f"Invalid empty path in '{namespace}' key '{raw_key}'.")
    for part in posix.parts:
        if part in ("", ".", ".."):
            raise ValueError(
                f"Path-traversal or relative segment '{part}' in '{namespace}' key "
                f"'{raw_key}' is not allowed."
            )
    return f"{namespace}/{'/'.join(posix.parts)}"


def _read_artifact_bytes(source: Path | bytes, *, key: str) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, Path):
        if not source.is_file():
            raise FileNotFoundError(f"Bundle input file for '{key}' not found: '{source}'.")
        return source.read_bytes()
    raise TypeError(
        f"Expected Path or bytes for bundle input '{key}', got {type(source).__name__}."
    )


def build_audit_evidence_bundle(
    *,
    output_zip_path: Path,
    bundle_id: str,
    site_id: str,
    raw_inputs: Mapping[str, Path | bytes],
    weather_payloads: Mapping[str, Path | bytes],
    baseline_artifact: BaselineModelArtifact,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    report_payload: ExecutiveReportPayload | None = None,
    locale: LocaleCode = "en",
    generated_at: datetime | None = None,
) -> AuditEvidenceManifest:
    """Create a deterministic ZIP audit evidence bundle and return its signed manifest.

    If ``generated_at`` is omitted, uses ``report_payload.generated_at`` (when present)
    or ``baseline_artifact.fitted_at`` so repeated invocations over identical contract
    artifacts produce byte-for-byte identical ZIP files and SHA-256 digests.
    """
    if not isinstance(baseline_artifact, BaselineModelArtifact):
        raise TypeError(
            f"Expected BaselineModelArtifact, got {type(baseline_artifact).__name__}."
        )
    if not baseline_artifact.training_sufficiency.passed:
        raise ValueError(
            "Refusing to build audit evidence bundle: baseline_artifact.training_sufficiency."
            "passed is False (NOT AUDIT-READY)."
        )
    if goodness_of_fit.baseline_model_id != baseline_artifact.baseline_model_id:
        raise ValueError(
            "goodness_of_fit.baseline_model_id must match baseline_artifact.baseline_model_id."
        )
    if savings.baseline_model_id != baseline_artifact.baseline_model_id:
        raise ValueError(
            "savings.baseline_model_id must match baseline_artifact.baseline_model_id."
        )
    if report_payload is not None:
        if isinstance(report_payload, ExploratoryTrendPayload):
            raise TypeError(
                "Refusing to include non-audit-ready ExploratoryTrendPayload in evidence bundle."
            )
        if not isinstance(report_payload, ExecutiveReportPayload):
            raise TypeError(
                f"Expected ExecutiveReportPayload or None, got {type(report_payload).__name__}."
            )
        if not report_payload.meter_profile.sufficiency.passed:
            raise ValueError(
                "Refusing to build audit evidence bundle: report_payload.meter_profile."
                "sufficiency.passed is False."
            )
        if not report_payload.grounding_passed:
            raise ValueError(
                "Refusing to build audit evidence bundle: report_payload.grounding_passed is False."
            )

    bundle_entries: dict[str, tuple[str, bytes]] = {}

    for key in sorted(raw_inputs):
        rel = _validate_relative_bundle_key(key, namespace="raw_inputs")
        if rel in bundle_entries:
            raise ValueError(f"Duplicate bundle entry path detected: '{rel}'.")
        bundle_entries[rel] = ("raw_input", _read_artifact_bytes(raw_inputs[key], key=key))

    for key in sorted(weather_payloads):
        rel = _validate_relative_bundle_key(key, namespace="weather_payloads")
        if rel in bundle_entries:
            raise ValueError(f"Duplicate bundle entry path detected: '{rel}'.")
        bundle_entries[rel] = (
            "weather_payload",
            _read_artifact_bytes(weather_payloads[key], key=key),
        )

    bundle_entries["models/baseline_model_artifact.json"] = (
        "baseline_model_artifact",
        _canonical_json_bytes(baseline_artifact.model_dump(mode="json")),
    )
    bundle_entries["results/goodness_of_fit.json"] = (
        "goodness_of_fit",
        _canonical_json_bytes(goodness_of_fit.model_dump(mode="json")),
    )
    bundle_entries["results/savings.json"] = (
        "savings",
        _canonical_json_bytes(savings.model_dump(mode="json")),
    )

    if report_payload is not None:
        bundle_entries["report/executive_report.json"] = (
            "executive_report",
            _canonical_json_bytes(report_payload.model_dump(mode="json")),
        )
        bundle_entries["report/executive_report.md"] = (
            "executive_report_markdown",
            report_payload.markdown_report.encode("utf-8"),
        )
        bundle_entries["report/executive_report.html"] = (
            "executive_report_html",
            report_payload.html_report.encode("utf-8"),
        )

    sorted_paths = sorted(bundle_entries)
    hash_records = tuple(
        AuditEvidenceFileHash(
            artifact_role=bundle_entries[rel][0],
            relative_path=rel,
            sha256=_sha256_hex(bundle_entries[rel][1]),
            size_bytes=len(bundle_entries[rel][1]),
        )
        for rel in sorted_paths
    )

    effective_generated_at = (
        generated_at
        if generated_at is not None
        else (
            report_payload.generated_at
            if report_payload is not None
            else baseline_artifact.fitted_at
        )
    )

    base_manifest = AuditEvidenceManifest(
        bundle_id=bundle_id,
        site_id=site_id,
        generated_at=effective_generated_at,
        opendsm_version=baseline_artifact.opendsm_version,
        baseline_model_id=baseline_artifact.baseline_model_id,
        locale=locale,
        entries=hash_records,
        manifest_sha256=None,
    )
    manifest_digest = _sha256_hex(
        _canonical_json_bytes(base_manifest.model_dump(mode="json", exclude={"manifest_sha256"}))
    )
    manifest = base_manifest.model_copy(update={"manifest_sha256": manifest_digest})
    manifest_bytes = _canonical_json_bytes(manifest.model_dump(mode="json"))

    dest = Path(output_zip_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted_paths:
            info = zipfile.ZipInfo(filename=rel, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = _ZIP_CREATE_SYSTEM_UNIX
            info.external_attr = _FIXED_EXTERNAL_ATTR
            zf.writestr(
                info,
                bundle_entries[rel][1],
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=_ZIP_COMPRESS_LEVEL,
            )

        manifest_info = zipfile.ZipInfo(filename="manifest.json", date_time=_FIXED_ZIP_DATE_TIME)
        manifest_info.compress_type = zipfile.ZIP_DEFLATED
        manifest_info.create_system = _ZIP_CREATE_SYSTEM_UNIX
        manifest_info.external_attr = _FIXED_EXTERNAL_ATTR
        zf.writestr(
            manifest_info,
            manifest_bytes,
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=_ZIP_COMPRESS_LEVEL,
        )

    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"Failed to write non-empty audit evidence bundle to '{dest}'.")
    return manifest


def _validate_bundle_id(bundle_id: str) -> str:
    """Validate ``bundle_id`` strictly against path traversal and separator injection."""
    if not isinstance(bundle_id, str):
        raise ValueError("bundle_id must be a string.")
    if "\x00" in bundle_id:
        raise ValueError("Null byte in bundle_id is not allowed.")
    if "/" in bundle_id or "\\" in bundle_id:
        raise ValueError(f"Path separator in bundle_id '{bundle_id}' is not allowed.")
    cleaned = bundle_id.strip()
    if not cleaned:
        raise ValueError("bundle_id must not be empty or whitespace-only.")
    if cleaned in (".", "..") or ".." in cleaned:
        raise ValueError(f"Path-traversal sequence in bundle_id '{bundle_id}' is not allowed.")
    win_path = PureWindowsPath(cleaned)
    if win_path.drive or win_path.root:
        raise ValueError(f"Drive-rooted bundle_id '{bundle_id}' is not allowed.")
    return cleaned


def _validate_safe_entry_path(raw_path: str, *, allow_trailing_slash: bool = False) -> str:
    """Validate a bundle-relative POSIX path strictly against Zip-Slip attacks."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Empty archive entry path is not allowed.")
    if "\x00" in raw_path:
        raise ValueError("Null byte in archive entry path is not allowed.")
    if "\\" in raw_path:
        raise ValueError(f"Backslash path separator in archive entry '{raw_path}' is not allowed.")
    if raw_path.startswith("/"):
        raise ValueError(f"Absolute path in archive entry '{raw_path}' is not allowed.")
    win_path = PureWindowsPath(raw_path)
    if win_path.drive or win_path.root:
        raise ValueError(f"Drive-rooted path in archive entry '{raw_path}' is not allowed.")

    check_target = raw_path[:-1] if (allow_trailing_slash and raw_path.endswith("/")) else raw_path
    if not check_target:
        raise ValueError(f"Invalid archive entry path '{raw_path}'.")
    for part in check_target.split("/"):
        if part in ("", ".", ".."):
            raise ValueError(
                f"Path-traversal or invalid segment '{part}' in archive entry '{raw_path}'."
            )
    posix = PurePosixPath(check_target)
    if posix.is_absolute() or not posix.parts:
        raise ValueError(f"Invalid archive entry path '{raw_path}'.")
    return "/".join(posix.parts)


def _collect_runtime_versions(baseline_artifact: BaselineModelArtifact) -> dict[str, str]:
    def _pkg_version(dist_name: str, fallback: str = "unknown") -> str:
        try:
            return importlib.metadata.version(dist_name)
        except importlib.metadata.PackageNotFoundError:
            return fallback

    return {
        "python": platform.python_version(),
        "opendsm": _pkg_version("opendsm", fallback=baseline_artifact.opendsm_version),
        "ruptures": _pkg_version("ruptures"),
        "pydantic": _pkg_version("pydantic"),
        "meter_audit": _pkg_version("meter-audit"),
    }


def _compute_manifest_sha256(manifest: AuditEvidenceManifest) -> str:
    return _sha256_hex(
        _canonical_json_bytes(manifest.model_dump(mode="json", exclude={"manifest_sha256"}))
    )


def _write_deterministic_zip_bytes(
    bundle_entries: Mapping[str, tuple[str, bytes]],
    sorted_paths: list[str],
    manifest_bytes: bytes,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sorted_paths:
            info = zipfile.ZipInfo(filename=rel, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = _ZIP_CREATE_SYSTEM_UNIX
            info.external_attr = _FIXED_EXTERNAL_ATTR
            zf.writestr(
                info,
                bundle_entries[rel][1],
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=_ZIP_COMPRESS_LEVEL,
            )

        manifest_info = zipfile.ZipInfo(filename="manifest.json", date_time=_FIXED_ZIP_DATE_TIME)
        manifest_info.compress_type = zipfile.ZIP_DEFLATED
        manifest_info.create_system = _ZIP_CREATE_SYSTEM_UNIX
        manifest_info.external_attr = _FIXED_EXTERNAL_ATTR
        zf.writestr(
            manifest_info,
            manifest_bytes,
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=_ZIP_COMPRESS_LEVEL,
        )
    return buf.getvalue()


@contextlib.contextmanager
def _invariant_reportlab() -> Iterator[None]:
    """Scope ``reportlab.rl_config.invariant = True`` for byte-identical PDFs."""
    with _REPORTLAB_LOCK:
        previous = reportlab.rl_config.invariant
        reportlab.rl_config.invariant = True
        try:
            yield
        finally:
            reportlab.rl_config.invariant = previous


def _normalize_auto_report_chart_paths(report: ExecutiveReportPayload) -> ExecutiveReportPayload:
    """Replace ephemeral temp chart paths in an auto-built report with deterministic names."""
    if not report.charts:
        return report
    new_charts = []
    markdown = report.markdown_report
    for chart in report.charts:
        rel_chart = f"charts/{Path(chart.file_path).name}"
        if chart.file_path != rel_chart:
            markdown = markdown.replace(f"]({chart.file_path})", f"]({rel_chart})")
        new_charts.append(chart.model_copy(update={"file_path": rel_chart}))
    return report.model_copy(
        update={
            "charts": tuple(new_charts),
            "markdown_report": markdown,
        }
    )


def _merge_manual_nra_entries(
    savings: SavingsResult,
    report_payload: ExecutiveReportPayload | None,
) -> tuple[ManualNraEntry, ...]:
    merged: list[ManualNraEntry] = []
    seen_ids: set[str] = set()
    for entry in savings.manual_nra_entries:
        if entry.entry_id not in seen_ids:
            seen_ids.add(entry.entry_id)
            merged.append(entry)
    if report_payload is not None:
        for entry in report_payload.manual_nra_entries:
            if entry.entry_id not in seen_ids:
                seen_ids.add(entry.entry_id)
                merged.append(entry)
    return tuple(merged)


def export_audit_evidence_bundle(
    *,
    output_dir: Path,
    bundle_id: str,
    site_id: str,
    baseline_artifact: BaselineModelArtifact | None,
    goodness_of_fit: GoodnessOfFitResult | None,
    savings: SavingsResult | None,
    meter_profile: MeterProfile | None = None,
    post_meter_profile: MeterProfile | None = None,
    raw_inputs: Mapping[str, Path | bytes] = _EMPTY_INPUTS,
    weather_payloads: Mapping[str, Path | bytes] = _EMPTY_INPUTS,
    audit_comparison: AuditComparisonPayload | None = None,
    report_payload: ExecutiveReportPayload | None = None,
    bundle_format: AuditBundleFormat = "zip",
    include_pdf: bool = True,
    locale: LocaleCode = "en",
    generated_at: datetime | None = None,
) -> AuditBundleExportResult:
    """Export an immutable, deterministic ``v2_5_structured`` audit evidence bundle.

    Strictly fail-closed: raises ``AuditBundleInsufficientDataError`` with ZERO
    files or directories created on disk whenever baseline sufficiency, grounding,
    or required M&V contract payloads fail audit-readiness gates.
    """
    safe_bundle_id = _validate_bundle_id(bundle_id)
    if bundle_format not in ("zip", "directory"):
        raise ValueError(
            f"Unsupported bundle_format '{bundle_format}'; expected 'zip' or 'directory'."
        )

    # Hard fail-closed validation BEFORE creating any directory or file.
    if baseline_artifact is None:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: baseline_artifact is missing."
        )
    if not isinstance(baseline_artifact, BaselineModelArtifact):
        raise TypeError(
            f"Expected BaselineModelArtifact or None, got {type(baseline_artifact).__name__}."
        )
    if not baseline_artifact.training_sufficiency.passed:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: "
            "baseline_artifact.training_sufficiency.passed is False (NOT AUDIT-READY)."
        )
    if goodness_of_fit is None:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: goodness_of_fit is missing."
        )
    if savings is None:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: savings is missing."
        )
    if meter_profile is not None and not meter_profile.sufficiency.passed:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: "
            "meter_profile.sufficiency.passed is False (NOT AUDIT-READY)."
        )
    if report_payload is not None:
        if isinstance(report_payload, ExploratoryTrendPayload):
            raise AuditBundleInsufficientDataError(
                "Refusing to export audit evidence bundle: "
                "ExploratoryTrendPayload is NOT AUDIT-READY."
            )
        if not isinstance(report_payload, ExecutiveReportPayload):
            raise TypeError(
                f"Expected ExecutiveReportPayload or None, got {type(report_payload).__name__}."
            )
        if not report_payload.meter_profile.sufficiency.passed:
            raise AuditBundleInsufficientDataError(
                "Refusing to export audit evidence bundle: "
                "report_payload.meter_profile.sufficiency.passed is False (NOT AUDIT-READY)."
            )
        if not report_payload.grounding_passed:
            raise AuditBundleInsufficientDataError(
                "Refusing to export audit evidence bundle: "
                "report_payload.grounding_passed is False."
            )
    if audit_comparison is not None and not audit_comparison.baseline_profile.sufficiency.passed:
        raise AuditBundleInsufficientDataError(
            "Refusing to export audit evidence bundle: "
            "audit_comparison.baseline_profile.sufficiency.passed is False (NOT AUDIT-READY)."
        )

    if goodness_of_fit.baseline_model_id != baseline_artifact.baseline_model_id:
        raise ValueError(
            "goodness_of_fit.baseline_model_id must match baseline_artifact.baseline_model_id."
        )
    if savings.baseline_model_id != baseline_artifact.baseline_model_id:
        raise ValueError(
            "savings.baseline_model_id must match baseline_artifact.baseline_model_id."
        )
    if audit_comparison is not None:
        if (
            audit_comparison.goodness_of_fit.baseline_model_id
            != baseline_artifact.baseline_model_id
        ):
            raise ValueError(
                "audit_comparison.goodness_of_fit.baseline_model_id must match "
                "baseline_artifact.baseline_model_id."
            )
        if audit_comparison.savings.baseline_model_id != baseline_artifact.baseline_model_id:
            raise ValueError(
                "audit_comparison.savings.baseline_model_id must match "
                "baseline_artifact.baseline_model_id."
            )
    if report_payload is not None:
        if report_payload.goodness_of_fit.baseline_model_id != baseline_artifact.baseline_model_id:
            raise ValueError(
                "report_payload.goodness_of_fit.baseline_model_id must match "
                "baseline_artifact.baseline_model_id."
            )
        if report_payload.savings.baseline_model_id != baseline_artifact.baseline_model_id:
            raise ValueError(
                "report_payload.savings.baseline_model_id must match "
                "baseline_artifact.baseline_model_id."
            )

    bundle_entries: dict[str, tuple[str, bytes]] = {}

    # 1. inputs/
    for key in sorted(raw_inputs):
        rel = _validate_relative_bundle_key(key, namespace="inputs/raw_inputs")
        if rel in bundle_entries:
            raise ValueError(f"Duplicate bundle entry path detected: '{rel}'.")
        bundle_entries[rel] = ("raw_input", _read_artifact_bytes(raw_inputs[key], key=key))

    for key in sorted(weather_payloads):
        rel = _validate_relative_bundle_key(key, namespace="inputs/weather_payloads")
        if rel in bundle_entries:
            raise ValueError(f"Duplicate bundle entry path detected: '{rel}'.")
        bundle_entries[rel] = (
            "weather_payload",
            _read_artifact_bytes(weather_payloads[key], key=key),
        )

    if meter_profile is not None:
        bundle_entries["inputs/meter_profile.json"] = (
            "meter_profile",
            _canonical_json_bytes(meter_profile.model_dump(mode="json")),
        )
    if post_meter_profile is not None:
        bundle_entries["inputs/post_meter_profile.json"] = (
            "post_meter_profile",
            _canonical_json_bytes(post_meter_profile.model_dump(mode="json")),
        )

    effective_generated_at = (
        generated_at
        if generated_at is not None
        else (
            report_payload.generated_at
            if report_payload is not None
            else baseline_artifact.fitted_at
        )
    )
    effective_locale: LocaleCode = report_payload.locale if report_payload is not None else locale

    # 2. outputs/ (and auto-built executive report + deterministic PDF)
    bundle_entries["outputs/goodness_of_fit.json"] = (
        "goodness_of_fit",
        _canonical_json_bytes(goodness_of_fit.model_dump(mode="json")),
    )
    bundle_entries["outputs/savings.json"] = (
        "savings",
        _canonical_json_bytes(savings.model_dump(mode="json")),
    )
    if audit_comparison is not None:
        bundle_entries["outputs/audit_comparison.json"] = (
            "audit_comparison",
            _canonical_json_bytes(audit_comparison.model_dump(mode="json")),
        )

    effective_report: ExecutiveReportPayload | None = report_payload
    pdf_bytes: bytes | None = None
    auto_built_report = False

    if effective_report is None and meter_profile is not None:
        auto_built_report = True
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            built = build_executive_report(
                report_id=f"{safe_bundle_id}-report",
                site_id=site_id,
                meter_profile=meter_profile,
                goodness_of_fit=goodness_of_fit,
                savings=savings,
                output_dir=tmp_dir / "charts",
                generated_at=effective_generated_at,
                nre_result=audit_comparison.nre_result if audit_comparison is not None else None,
                audit_comparison=audit_comparison,
                dual_fuel_summary=(
                    audit_comparison.dual_fuel_summary if audit_comparison is not None else None
                ),
                locale=effective_locale,
                strict=True,
            )
            if include_pdf:
                pdf_dest = tmp_dir / "executive_report.pdf"
                with _invariant_reportlab():
                    export_executive_pdf(
                        built,
                        pdf_dest,
                        nre_result=(
                            audit_comparison.nre_result if audit_comparison is not None else None
                        ),
                        audit_comparison=audit_comparison,
                        locale=built.locale,
                        branding=built.branding,
                        dual_fuel_summary=built.dual_fuel_summary,
                        manual_nra_entries=built.manual_nra_entries,
                        slope_break_diagnostic=built.slope_break_diagnostic,
                    )
                pdf_bytes = pdf_dest.read_bytes()
            effective_report = _normalize_auto_report_chart_paths(built)
    elif effective_report is not None and include_pdf:
        with tempfile.TemporaryDirectory() as tmp_str:
            pdf_dest = Path(tmp_str) / "executive_report.pdf"
            with _invariant_reportlab():
                export_executive_pdf(
                    effective_report,
                    pdf_dest,
                    nre_result=(
                        audit_comparison.nre_result if audit_comparison is not None else None
                    ),
                    audit_comparison=audit_comparison,
                    locale=effective_report.locale,
                    branding=effective_report.branding,
                    dual_fuel_summary=effective_report.dual_fuel_summary,
                    manual_nra_entries=effective_report.manual_nra_entries,
                    slope_break_diagnostic=effective_report.slope_break_diagnostic,
                )
            pdf_bytes = pdf_dest.read_bytes()

    if effective_report is not None:
        if not auto_built_report and not effective_report.grounding_passed:
            raise AuditBundleInsufficientDataError(
                "Refusing to export audit evidence bundle: executive report failed grounding."
            )
        bundle_entries["outputs/executive_report.json"] = (
            "executive_report",
            _canonical_json_bytes(effective_report.model_dump(mode="json")),
        )
        bundle_entries["outputs/executive_report.md"] = (
            "executive_report_markdown",
            effective_report.markdown_report.encode("utf-8"),
        )
        bundle_entries["outputs/executive_report.html"] = (
            "executive_report_html",
            effective_report.html_report.encode("utf-8"),
        )
        if pdf_bytes is not None:
            bundle_entries["outputs/executive_report.pdf"] = (
                "executive_report_pdf",
                pdf_bytes,
            )

    # 3. model/
    runtime_versions = _collect_runtime_versions(baseline_artifact)
    bundle_entries["model/baseline_model_artifact.json"] = (
        "baseline_model_artifact",
        _canonical_json_bytes(baseline_artifact.model_dump(mode="json")),
    )
    bundle_entries["model/runtime_versions.json"] = (
        "runtime_versions",
        _canonical_json_bytes(runtime_versions),
    )

    pre_trail = (
        meter_profile.audit_trail
        if meter_profile is not None
        else (effective_report.meter_profile.audit_trail if effective_report is not None else ())
    )
    post_trail = (
        post_meter_profile.audit_trail
        if post_meter_profile is not None
        else (
            audit_comparison.reporting_profile.audit_trail
            if audit_comparison is not None
            else ()
        )
    )
    audit_trail_payload = {
        "baseline_model_id": baseline_artifact.baseline_model_id,
        "meter_profile_audit_trail": [rec.model_dump(mode="json") for rec in pre_trail],
        "post_meter_profile_audit_trail": [rec.model_dump(mode="json") for rec in post_trail],
    }
    bundle_entries["model/audit_trail.json"] = (
        "audit_trail",
        _canonical_json_bytes(audit_trail_payload),
    )

    manual_nra_entries = _merge_manual_nra_entries(savings, effective_report)
    if manual_nra_entries:
        bundle_entries["model/manual_nra_log.json"] = (
            "manual_nra_log",
            _canonical_json_bytes([entry.model_dump(mode="json") for entry in manual_nra_entries]),
        )

    # 4. manifest.json
    sorted_paths = sorted(bundle_entries)
    hash_records = tuple(
        AuditEvidenceFileHash(
            artifact_role=bundle_entries[rel][0],
            relative_path=rel,
            sha256=_sha256_hex(bundle_entries[rel][1]),
            size_bytes=len(bundle_entries[rel][1]),
        )
        for rel in sorted_paths
    )
    base_manifest = AuditEvidenceManifest(
        bundle_id=safe_bundle_id,
        site_id=site_id,
        generated_at=effective_generated_at,
        opendsm_version=baseline_artifact.opendsm_version,
        baseline_model_id=baseline_artifact.baseline_model_id,
        locale=effective_locale,
        entries=hash_records,
        manifest_sha256=None,
        tool_version=runtime_versions["meter_audit"],
        runtime_versions=runtime_versions,
        bundle_layout="v2_5_structured",
    )
    manifest = base_manifest.model_copy(
        update={"manifest_sha256": _compute_manifest_sha256(base_manifest)}
    )
    manifest_bytes = _canonical_json_bytes(manifest.model_dump(mode="json"))

    # 5. Materialize output cleanly ONLY after everything succeeded.
    dest_root = Path(output_dir).resolve()
    bundle_sha256: str | None = None

    if bundle_format == "zip":
        zip_path = (dest_root / f"{safe_bundle_id}.zip").resolve()
        zip_path.relative_to(dest_root)
        zip_bytes = _write_deterministic_zip_bytes(bundle_entries, sorted_paths, manifest_bytes)
        dest_root.mkdir(parents=True, exist_ok=True)
        zip_path.write_bytes(zip_bytes)
        if not zip_path.exists() or zip_path.stat().st_size == 0:
            raise RuntimeError(f"Failed to write non-empty audit evidence bundle to '{zip_path}'.")
        bundle_sha256 = _sha256_hex(zip_bytes)
        final_path = zip_path
    else:
        dir_path = (dest_root / safe_bundle_id).resolve()
        dir_path.relative_to(dest_root)
        if dir_path.exists() and not dir_path.is_dir():
            raise ValueError(
                f"Cannot export directory bundle: target path '{dir_path}' exists and is not a dir."
            )
        dir_path.mkdir(parents=True, exist_ok=True)
        for rel in sorted_paths:
            file_dest = (dir_path / rel).resolve()
            file_dest.relative_to(dir_path)
            file_dest.parent.mkdir(parents=True, exist_ok=True)
            file_dest.write_bytes(bundle_entries[rel][1])
        manifest_dest = (dir_path / "manifest.json").resolve()
        manifest_dest.relative_to(dir_path)
        manifest_dest.write_bytes(manifest_bytes)
        final_path = dir_path

    return AuditBundleExportResult(
        bundle_id=safe_bundle_id,
        site_id=site_id,
        bundle_format=bundle_format,
        bundle_path=str(final_path),
        bundle_sha256=bundle_sha256,
        manifest=manifest,
        file_count=len(manifest.entries),
    )


def _find_first_present(
    available_files: Mapping[str, bytes],
    candidates: tuple[str, ...],
) -> tuple[str | None, bytes | None]:
    for candidate in candidates:
        if candidate in available_files:
            return candidate, available_files[candidate]
    return None, None


def _verify_bundled_grounding(available_files: Mapping[str, bytes]) -> list[str]:
    """Re-run offline number-grounding verification against bundled JSON outputs."""
    errors: list[str] = []
    report_path, report_bytes = _find_first_present(available_files, _REPORT_CANDIDATE_PATHS)
    if report_path is None or report_bytes is None:
        return errors

    try:
        report = ExecutiveReportPayload.model_validate_json(report_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValidationError, ValueError) as exc:
        return [f"Failed to parse bundled '{report_path}': {exc}"]

    if not report.grounding_passed:
        errors.append(f"Bundled '{report_path}' has grounding_passed=False.")

    gof_path, gof_bytes = _find_first_present(available_files, _GOF_CANDIDATE_PATHS)
    if gof_path is None or gof_bytes is None:
        errors.append("Bundled goodness_of_fit.json is missing for offline grounding verification.")
    else:
        try:
            bundled_gof = GoodnessOfFitResult.model_validate_json(gof_bytes.decode("utf-8"))
            if bundled_gof != report.goodness_of_fit:
                errors.append(
                    f"Bundled '{gof_path}' does not match goodness_of_fit embedded in "
                    f"'{report_path}'."
                )
        except (UnicodeDecodeError, ValidationError, ValueError) as exc:
            errors.append(f"Failed to parse bundled '{gof_path}': {exc}")

    savings_path, savings_bytes = _find_first_present(available_files, _SAVINGS_CANDIDATE_PATHS)
    if savings_path is None or savings_bytes is None:
        errors.append("Bundled savings.json is missing for offline grounding verification.")
    else:
        try:
            bundled_savings = SavingsResult.model_validate_json(savings_bytes.decode("utf-8"))
            if bundled_savings != report.savings:
                errors.append(
                    f"Bundled '{savings_path}' does not match savings embedded in '{report_path}'."
                )
        except (UnicodeDecodeError, ValidationError, ValueError) as exc:
            errors.append(f"Failed to parse bundled '{savings_path}': {exc}")

    audit_comparison: AuditComparisonPayload | None = None
    cmp_path, cmp_bytes = _find_first_present(available_files, _COMPARISON_CANDIDATE_PATHS)
    if cmp_path is not None and cmp_bytes is not None:
        try:
            audit_comparison = AuditComparisonPayload.model_validate_json(cmp_bytes.decode("utf-8"))
            if audit_comparison.goodness_of_fit != report.goodness_of_fit:
                errors.append(
                    f"Bundled '{cmp_path}' goodness_of_fit does not match '{report_path}'."
                )
            if audit_comparison.savings != report.savings:
                errors.append(f"Bundled '{cmp_path}' savings does not match '{report_path}'.")
        except (UnicodeDecodeError, ValidationError, ValueError) as exc:
            errors.append(f"Failed to parse bundled '{cmp_path}': {exc}")

    grounding_res = verify_report_grounding(
        report,
        nre_result=audit_comparison.nre_result if audit_comparison is not None else None,
        audit_comparison=audit_comparison,
        locale=report.locale,
    )
    if not grounding_res.passed:
        for violation in grounding_res.violations:
            errors.append(f"[{violation.code}] {violation.location}: {violation.detail}")

    return errors


def _read_zip_bundle(bundle_path: Path) -> tuple[dict[str, bytes], list[str]]:
    files: dict[str, bytes] = {}
    errors: list[str] = []
    try:
        with zipfile.ZipFile(bundle_path, mode="r") as zf:
            for info in zf.infolist():
                raw_name = info.filename
                orig_name = info.orig_filename
                try:
                    # Validate orig_filename as well because zipfile rewrites '\' -> '/'
                    # and truncates at '\x00' when populating info.filename on Windows.
                    _validate_safe_entry_path(orig_name, allow_trailing_slash=info.is_dir())
                    safe_name = _validate_safe_entry_path(
                        raw_name, allow_trailing_slash=info.is_dir()
                    )
                except ValueError as exc:
                    errors.append(f"Unsafe ZIP entry rejected: {exc}")
                    continue

                unix_mode = info.external_attr >> 16
                if stat.S_ISLNK(unix_mode):
                    errors.append(f"Symlink entry rejected in ZIP bundle: '{raw_name}'.")
                    continue

                if info.is_dir():
                    continue

                if safe_name in files:
                    errors.append(f"Duplicate ZIP entry detected: '{safe_name}'.")
                    continue

                files[safe_name] = zf.read(info)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError) as exc:
        errors.append(f"Failed to read ZIP bundle '{bundle_path}': {exc}")
    return files, errors


def _read_directory_bundle(bundle_path: Path) -> tuple[dict[str, bytes], list[str]]:
    files: dict[str, bytes] = {}
    errors: list[str] = []
    try:
        root = bundle_path.resolve(strict=True)
    except OSError as exc:
        return files, [f"Failed to resolve bundle directory '{bundle_path}': {exc}"]

    if bundle_path.is_symlink():
        return files, [f"Bundle root path must not be a symlink: '{bundle_path}'."]

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current_dir = Path(dirpath)
        safe_dirnames: list[str] = []
        for dirname in sorted(dirnames):
            candidate = current_dir / dirname
            rel_posix = candidate.relative_to(root).as_posix()
            if candidate.is_symlink():
                errors.append(f"Symlink directory rejected in bundle: '{rel_posix}'.")
                continue
            try:
                candidate.resolve(strict=True).relative_to(root)
            except (OSError, ValueError) as exc:
                errors.append(f"Directory escape rejected in bundle '{rel_posix}': {exc}")
                continue
            safe_dirnames.append(dirname)
        dirnames[:] = safe_dirnames

        for filename in sorted(filenames):
            candidate = current_dir / filename
            rel_posix = candidate.relative_to(root).as_posix()
            if candidate.is_symlink():
                errors.append(f"Symlink file rejected in bundle: '{rel_posix}'.")
                continue
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(root)
            except (OSError, ValueError) as exc:
                errors.append(f"File escape rejected in bundle '{rel_posix}': {exc}")
                continue
            try:
                safe_name = _validate_safe_entry_path(rel_posix)
            except ValueError as exc:
                errors.append(f"Unsafe directory entry rejected: {exc}")
                continue
            try:
                files[safe_name] = resolved.read_bytes()
            except OSError as exc:
                errors.append(f"Failed to read bundled file '{safe_name}': {exc}")

    return files, errors


def verify_audit_evidence_bundle(
    bundle_path: Path,
    *,
    verify_grounding: bool = True,
) -> AuditBundleVerificationResult:
    """Verify SHA-256 integrity, safety, and offline grounding of an evidence bundle.

    Works offline on both ``.zip`` archives and directory bundles, supporting both
    ``v2_5_structured`` and legacy ``v2_1_flat`` layouts. Never raises on tampered
    or corrupted bundles; always returns a structured
    ``AuditBundleVerificationResult``.
    """
    path = Path(bundle_path)
    if not path.exists():
        return AuditBundleVerificationResult(
            bundle_path=str(path),
            verified=False,
            manifest_valid=False,
            digests_valid=False,
            grounding_valid=not verify_grounding,
            checked_file_count=0,
            errors=(f"Bundle path does not exist: '{path}'.",),
        )

    if path.is_dir():
        available_files, read_errors = _read_directory_bundle(path)
    elif path.is_file():
        available_files, read_errors = _read_zip_bundle(path)
    else:
        return AuditBundleVerificationResult(
            bundle_path=str(path),
            verified=False,
            manifest_valid=False,
            digests_valid=False,
            grounding_valid=not verify_grounding,
            checked_file_count=0,
            errors=(f"Bundle path is neither a file nor a directory: '{path}'.",),
        )

    errors: list[str] = list(read_errors)
    manifest: AuditEvidenceManifest | None = None
    manifest_valid = False

    manifest_bytes = available_files.get("manifest.json")
    if manifest_bytes is None:
        errors.append("manifest.json is missing from the audit evidence bundle.")
        return AuditBundleVerificationResult(
            bundle_path=str(path),
            verified=False,
            manifest_valid=False,
            digests_valid=False,
            grounding_valid=not verify_grounding,
            checked_file_count=0,
            errors=tuple(errors),
        )

    try:
        manifest = AuditEvidenceManifest.model_validate_json(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValidationError, ValueError) as exc:
        errors.append(f"manifest.json failed schema validation: {exc}")
        return AuditBundleVerificationResult(
            bundle_path=str(path),
            verified=False,
            manifest_valid=False,
            digests_valid=False,
            grounding_valid=not verify_grounding,
            checked_file_count=0,
            errors=tuple(errors),
        )

    if manifest.manifest_sha256 is None:
        errors.append("manifest.json is missing required manifest_sha256 digest.")
        manifest_valid = False
    else:
        expected_manifest_sha = _compute_manifest_sha256(manifest)
        if not hmac.compare_digest(expected_manifest_sha, manifest.manifest_sha256):
            errors.append(
                f"manifest_sha256 mismatch: expected '{expected_manifest_sha}', "
                f"found '{manifest.manifest_sha256}'."
            )
            manifest_valid = False
        else:
            manifest_valid = True

    mismatched_paths: list[str] = []
    missing_paths: list[str] = []
    manifest_entry_paths: set[str] = set()
    checked_file_count = 0

    for entry in manifest.entries:
        try:
            safe_rel = _validate_safe_entry_path(entry.relative_path)
        except ValueError as exc:
            errors.append(f"Unsafe path in manifest.json: {exc}")
            manifest_valid = False
            continue
        if safe_rel in manifest_entry_paths:
            errors.append(f"Duplicate path in manifest.json: '{safe_rel}'.")
            manifest_valid = False
            continue
        manifest_entry_paths.add(safe_rel)

        data = available_files.get(safe_rel)
        if data is None:
            missing_paths.append(safe_rel)
            continue

        checked_file_count += 1
        actual_sha = _sha256_hex(data)
        if actual_sha != entry.sha256 or len(data) != entry.size_bytes:
            mismatched_paths.append(safe_rel)

    unexpected_paths = sorted(
        rel
        for rel in available_files
        if rel != "manifest.json" and rel not in manifest_entry_paths
    )
    mismatched_sorted = tuple(sorted(mismatched_paths))
    missing_sorted = tuple(sorted(missing_paths))
    unexpected_sorted = tuple(unexpected_paths)
    digests_valid = not mismatched_sorted and not missing_sorted and not unexpected_sorted

    grounding_errors: list[str] = []
    if verify_grounding:
        grounding_errors = _verify_bundled_grounding(available_files)
    grounding_valid = len(grounding_errors) == 0

    verified = (
        manifest_valid
        and digests_valid
        and grounding_valid
        and not mismatched_sorted
        and not missing_sorted
        and not unexpected_sorted
        and not grounding_errors
        and not errors
    )

    return AuditBundleVerificationResult(
        bundle_path=str(path),
        verified=verified,
        manifest_valid=manifest_valid,
        digests_valid=digests_valid,
        grounding_valid=grounding_valid,
        checked_file_count=checked_file_count,
        mismatched_paths=mismatched_sorted,
        missing_paths=missing_sorted,
        unexpected_paths=unexpected_sorted,
        grounding_errors=tuple(grounding_errors),
        errors=tuple(errors),
        manifest=manifest,
    )
