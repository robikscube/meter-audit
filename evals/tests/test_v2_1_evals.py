"""Unit and real-data tests for Gate 2.1 (v2.1.0) Evals 7 & 8."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.v2_1_evals import (
    run_eval7_hourly_and_zero_dropout,
    run_eval8_dual_fuel_bilingual_bundle,
    verify_evidence_bundle_zip,
)


def _write_synthetic_bundle(zip_path: Path, *, tamper_entry: bool = False) -> None:
    payload = b'{"hello":"world"}'
    digest = hashlib.sha256(payload).hexdigest()
    manifest_core = {
        "bundle_id": "b1",
        "entries": [
            {
                "artifact_role": "raw_input",
                "relative_path": "raw_inputs/data.json",
                "sha256": digest,
                "size_bytes": len(payload),
            }
        ],
    }
    manifest_bytes = json.dumps(
        manifest_core, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    ).encode("utf-8")
    manifest = dict(manifest_core)
    manifest["manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("raw_inputs/data.json", b'{"hello":"TAMPER"}' if tamper_entry else payload)
        zf.writestr("manifest.json", json.dumps(manifest))


def test_verify_evidence_bundle_zip_passes_and_catches_tampering(tmp_path: Path) -> None:
    ok_zip = tmp_path / "ok.zip"
    bad_zip = tmp_path / "bad.zip"
    _write_synthetic_bundle(ok_zip, tamper_entry=False)
    _write_synthetic_bundle(bad_zip, tamper_entry=True)

    passed, errors, info = verify_evidence_bundle_zip(ok_zip)
    assert passed is True, errors
    assert info["entries_verified"] == 1

    bad_passed, bad_errors, _ = verify_evidence_bundle_zip(bad_zip)
    assert bad_passed is False
    assert any("SHA-256 mismatch" in e for e in bad_errors)


def test_verify_evidence_bundle_zip_catches_unmanifested_extra_file(tmp_path: Path) -> None:
    extra_zip = tmp_path / "extra.zip"
    _write_synthetic_bundle(extra_zip, tamper_entry=False)
    with zipfile.ZipFile(extra_zip, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("sneaky.txt", b"unexpected")

    passed, errors, _ = verify_evidence_bundle_zip(extra_zip)
    assert passed is False
    assert any("Unmanifested" in e for e in errors)


def test_eval7_missing_files_fails_closed(tmp_path: Path) -> None:
    res = run_eval7_hourly_and_zero_dropout(cache_dir=tmp_path, raw_dir=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_7_v2_1_hourly_zero"


def test_eval8_missing_files_fails_closed(tmp_path: Path) -> None:
    res = run_eval8_dual_fuel_bilingual_bundle(cache_dir=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_8_v2_1_bilingual_bundle"


def test_eval7_and_eval8_real_data_if_cached() -> None:
    if (
        (RAW_ROOT / "opendsm" / "hourly_data_0.parquet").exists()
        and (CACHE_ROOT / "syracuse" / "daily_341_1_before.csv").exists()
    ):
        res7 = run_eval7_hourly_and_zero_dropout(cache_dir=CACHE_ROOT, raw_dir=RAW_ROOT)
        assert res7.passed is True, res7.failures
        assert float(res7.metrics["hourly_max_delta"]) <= 1e-6
        assert int(res7.metrics["syr_whole_zero_to_null_days"]) == 47

    if (
        (CACHE_ROOT / "rmv2" / "manifest.json").exists()
        and (CACHE_ROOT / "opendsm" / "manifest.json").exists()
        and (CACHE_ROOT / "syracuse" / "manifest.json").exists()
    ):
        res8 = run_eval8_dual_fuel_bilingual_bundle(cache_dir=CACHE_ROOT)
        assert res8.passed is True, res8.failures
        assert res8.metrics["bundle_byte_identical"] is True
        assert int(res8.metrics["export_403_endpoints_verified"]) == 3
