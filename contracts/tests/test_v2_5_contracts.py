"""Gate 2.5 (v2.5.0) contract tests, tamper verification invariants, and backward compatibility."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    AuditBundleExportResult,
    AuditBundleFormat,
    AuditBundleLayout,
    AuditBundleVerificationResult,
    AuditEvidenceManifest,
    ExecutiveReportPayload,
    ExportAuditBundleInput,
    ExportAuditBundleOutput,
    MeterSeries,
    ToolStatus,
    VerifyAuditBundleInput,
    VerifyAuditBundleOutput,
    WeatherSeries,
)
from contracts.tests.factories import (
    make_audit_bundle_export_result,
    make_audit_bundle_verification_result,
    make_audit_comparison_payload,
    make_audit_evidence_manifest,
    make_baseline_artifact,
    make_executive_report,
    make_goodness_of_fit,
    make_meter_profile,
    make_meter_series,
    make_savings_result,
    make_weather_series,
)


def test_schema_version_2_5_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.8.1"
    fmt_zip: AuditBundleFormat = "zip"
    fmt_dir: AuditBundleFormat = "directory"
    assert (fmt_zip, fmt_dir) == ("zip", "directory")
    layout_v21: AuditBundleLayout = "v2_1_flat"
    layout_v25: AuditBundleLayout = "v2_5_structured"
    assert (layout_v21, layout_v25) == ("v2_1_flat", "v2_5_structured")

    for legacy_version in ("1.0.0", "2.0.0", "2.1.0", "2.2.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        assert WeatherSeries.model_validate(raw_weather).schema_version == legacy_version

        raw_report = json.loads(make_executive_report().model_dump_json())
        raw_report["schema_version"] = legacy_version
        assert ExecutiveReportPayload.model_validate(raw_report).schema_version == legacy_version

        raw_manifest = json.loads(make_audit_evidence_manifest().model_dump_json())
        raw_manifest["schema_version"] = legacy_version
        for key in ("tool_version", "runtime_versions", "bundle_layout"):
            raw_manifest.pop(key, None)
        restored = AuditEvidenceManifest.model_validate(raw_manifest)
        assert restored.schema_version == legacy_version
        assert restored.tool_version is None
        assert restored.runtime_versions == {}
        assert restored.bundle_layout == "v2_1_flat"

    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})


def test_audit_evidence_manifest_v2_5_extensions() -> None:
    manifest = make_audit_evidence_manifest().model_copy(
        update={
            "tool_version": "2.5.0",
            "runtime_versions": {
                "python": "3.13.17",
                "opendsm": "1.2.7",
                "ruptures": "1.1.9",
                "pydantic": "2.11.0",
            },
            "bundle_layout": "v2_5_structured",
        }
    )
    assert AuditEvidenceManifest.model_validate_json(manifest.model_dump_json()) == manifest

    with pytest.raises(ValidationError):
        AuditEvidenceManifest.model_validate(
            {**manifest.model_dump(), "bundle_layout": "v3_future"}
        )

    with pytest.raises(ValidationError):
        AuditEvidenceManifest.model_validate({**manifest.model_dump(), "tool_version": "   "})

    with pytest.raises(ValidationError):
        AuditEvidenceManifest.model_validate(
            {**manifest.model_dump(), "runtime_versions": {"python": ""}}
        )


def test_audit_bundle_export_result_validators() -> None:
    zip_res = make_audit_bundle_export_result(bundle_format="zip")
    assert AuditBundleExportResult.model_validate_json(zip_res.model_dump_json()) == zip_res
    assert zip_res.bundle_sha256 == "d" * 64

    dir_res = make_audit_bundle_export_result(bundle_format="directory")
    assert AuditBundleExportResult.model_validate_json(dir_res.model_dump_json()) == dir_res
    assert dir_res.bundle_sha256 is None

    with pytest.raises(ValidationError, match="bundle_sha256"):
        AuditBundleExportResult.model_validate({**zip_res.model_dump(), "bundle_sha256": None})

    with pytest.raises(ValidationError, match="file_count"):
        AuditBundleExportResult.model_validate({**zip_res.model_dump(), "file_count": 2})

    with pytest.raises(ValidationError):
        AuditBundleExportResult.model_validate({**zip_res.model_dump(), "bundle_format": "tar"})

    with pytest.raises(ValidationError):
        AuditBundleExportResult.model_validate({**zip_res.model_dump(), "extra_key": 1})


def test_audit_bundle_verification_result_validators() -> None:
    ok_res = make_audit_bundle_verification_result(verified=True)
    assert AuditBundleVerificationResult.model_validate_json(ok_res.model_dump_json()) == ok_res

    bad_res = make_audit_bundle_verification_result(verified=False)
    assert AuditBundleVerificationResult.model_validate_json(bad_res.model_dump_json()) == bad_res

    # verified=True must fail when any boolean gate is False
    for flag in ("manifest_valid", "digests_valid", "grounding_valid"):
        with pytest.raises(ValidationError, match="verified"):
            AuditBundleVerificationResult.model_validate({**ok_res.model_dump(), flag: False})

    # verified=True must fail when any error/path tuple is non-empty
    for tuple_field in (
        "mismatched_paths",
        "missing_paths",
        "unexpected_paths",
        "grounding_errors",
        "errors",
    ):
        with pytest.raises(ValidationError, match="verified"):
            AuditBundleVerificationResult.model_validate(
                {**ok_res.model_dump(), tuple_field: ("outputs/savings.json",)}
            )

    # verified=False must fail when all flags are True and all diagnostic tuples are empty
    with pytest.raises(ValidationError, match="verified"):
        AuditBundleVerificationResult.model_validate({**ok_res.model_dump(), "verified": False})


def test_export_audit_bundle_tool_contracts_and_fail_closed_envelope() -> None:
    minimal_in = ExportAuditBundleInput(
        bundle_id="bundle-001",
        site_id="site-syr-01",
        output_dir="exports/bundle-001",
    )
    assert minimal_in.bundle_format == "zip"
    assert minimal_in.include_pdf is True
    assert minimal_in.locale == "en"
    assert minimal_in.raw_input_paths == ()

    full_in = ExportAuditBundleInput(
        bundle_id="bundle-002",
        site_id="site-syr-01",
        output_dir="exports/bundle-002",
        bundle_format="directory",
        baseline_model=make_baseline_artifact(),
        baseline_model_id="model-001",
        goodness_of_fit=make_goodness_of_fit(),
        savings=make_savings_result(),
        audit_comparison=make_audit_comparison_payload(),
        meter_profile=make_meter_profile(),
        post_meter_profile=make_meter_profile(),
        raw_input_paths=("raw/pre.csv", "raw/post.csv"),
        weather_series=make_weather_series(),
        post_weather_series=make_weather_series(),
        report_payload=make_executive_report(),
        include_pdf=False,
        locale="fr",
    )
    assert ExportAuditBundleInput.model_validate_json(full_in.model_dump_json()) == full_in

    with pytest.raises(ValidationError):
        ExportAuditBundleInput.model_validate({**minimal_in.model_dump(), "unknown_field": True})

    export_res = make_audit_bundle_export_result()
    ok_out = ExportAuditBundleOutput(status=ToolStatus.OK, export_result=export_res)
    assert ExportAuditBundleOutput.model_validate_json(ok_out.model_dump_json()) == ok_out

    insuff_out = ExportAuditBundleOutput(
        status=ToolStatus.INSUFFICIENT_DATA,
        error_message="Baseline insufficient; certified audit bundle refused.",
    )
    assert insuff_out.export_result is None
    assert ExportAuditBundleOutput.model_validate_json(insuff_out.model_dump_json()) == insuff_out

    err_out = ExportAuditBundleOutput(
        status=ToolStatus.ERROR,
        error_message="Failed to write archive.",
    )
    assert err_out.export_result is None

    # Invalid output envelopes
    with pytest.raises(ValidationError, match="export_result must be populated"):
        ExportAuditBundleOutput(status=ToolStatus.OK)
    with pytest.raises(ValidationError, match="error_message must be None"):
        ExportAuditBundleOutput(
            status=ToolStatus.OK,
            export_result=export_res,
            error_message="Should not be set.",
        )
    with pytest.raises(ValidationError, match="export_result must be None"):
        ExportAuditBundleOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            export_result=export_res,
            error_message="Refused.",
        )
    with pytest.raises(ValidationError, match="error_message is required"):
        ExportAuditBundleOutput(status=ToolStatus.INSUFFICIENT_DATA)
    with pytest.raises(ValidationError, match="error_message is required"):
        ExportAuditBundleOutput(status=ToolStatus.VALIDATION_ERROR)


def test_verify_audit_bundle_tool_contracts() -> None:
    verify_in = VerifyAuditBundleInput(bundle_path="exports/bundle-001.zip")
    assert verify_in.verify_grounding is True
    assert VerifyAuditBundleInput.model_validate_json(verify_in.model_dump_json()) == verify_in

    verify_in_no_ground = VerifyAuditBundleInput(
        bundle_path="exports/bundle-001",
        verify_grounding=False,
    )
    assert verify_in_no_ground.verify_grounding is False

    ver_ok = make_audit_bundle_verification_result(verified=True)
    out_ok = VerifyAuditBundleOutput(status=ToolStatus.OK, verification=ver_ok)
    assert VerifyAuditBundleOutput.model_validate_json(out_ok.model_dump_json()) == out_ok

    ver_fail = make_audit_bundle_verification_result(verified=False)
    out_fail_payload = VerifyAuditBundleOutput(status=ToolStatus.OK, verification=ver_fail)
    assert out_fail_payload.verification is not None
    assert out_fail_payload.verification.verified is False

    out_err = VerifyAuditBundleOutput(
        status=ToolStatus.VALIDATION_ERROR,
        error_message="Path outside workspace_dir.",
    )
    assert out_err.verification is None

    with pytest.raises(ValidationError, match="verification must be populated"):
        VerifyAuditBundleOutput(status=ToolStatus.OK)
    with pytest.raises(ValidationError, match="error_message is required"):
        VerifyAuditBundleOutput(status=ToolStatus.ERROR)
