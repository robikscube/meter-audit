"""Immutable, byte-for-byte deterministic ZIP + SHA-256 audit evidence bundles.

Produces a BagIt-inspired flat archive with:
- Sorted POSIX entry names and fixed ``ZipInfo`` timestamps/permissions.
- Canonical sorted JSON serialization for all contract artifacts and ``manifest.json``.
- SHA-256 digests for every bundled entry plus ``manifest_sha256`` (digest of the
  canonical manifest payload excluding ``manifest_sha256``).
- Strict path-traversal rejection and fail-closed refusal of non-audit / failed-
  sufficiency inputs.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Final

from contracts import (
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    GoodnessOfFitResult,
    LocaleCode,
    SavingsResult,
)

_FIXED_ZIP_DATE_TIME: Final[tuple[int, int, int, int, int, int]] = (2020, 1, 1, 0, 0, 0)
_FIXED_EXTERNAL_ATTR: Final[int] = 0o644 << 16
_ZIP_CREATE_SYSTEM_UNIX: Final[int] = 3
_ZIP_COMPRESS_LEVEL: Final[int] = 6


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
