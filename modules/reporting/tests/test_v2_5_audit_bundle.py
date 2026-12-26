"""Comprehensive unit tests for Gate 2.5 (v2.5.0) audit evidence bundles & verifier."""

from __future__ import annotations

import hashlib
import json
import stat
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from contracts import (
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    ManualNraEntry,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    NreChangePoint,
    NreDetectionResult,
    PeriodWeatherSummary,
    SavingsResult,
    WeatherComparisonSummary,
)
from modules.reporting import (
    AuditBundleInsufficientDataError,
    build_audit_evidence_bundle,
    build_executive_report,
    build_exploratory_trend_payload,
    export_audit_evidence_bundle,
    verify_audit_evidence_bundle,
)


def _canonical_json_bytes(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _recompute_manifest_bytes(manifest: AuditEvidenceManifest) -> bytes:
    digest = hashlib.sha256(
        _canonical_json_bytes(manifest.model_dump(mode="json", exclude={"manifest_sha256"}))
    ).hexdigest()
    signed = manifest.model_copy(update={"manifest_sha256": digest})
    return _canonical_json_bytes(signed.model_dump(mode="json"))


def _rewrite_zip_with_edits(
    src_zip: Path,
    dst_zip: Path,
    *,
    replacements: dict[str, bytes] | None = None,
    deletions: set[str] | None = None,
    additions: dict[str, bytes] | None = None,
    recompute_manifest: bool = False,
) -> None:
    replacements = replacements or {}
    deletions = deletions or set()
    additions = additions or {}

    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(src_zip, "r") as zf:
        for name in zf.namelist():
            if name in deletions:
                continue
            entries[name] = replacements.get(name, zf.read(name))
    entries.update(additions)

    if recompute_manifest:
        manifest = AuditEvidenceManifest.model_validate_json(
            entries["manifest.json"].decode("utf-8")
        )
        new_hash_records = tuple(
            AuditEvidenceFileHash(
                artifact_role=entry.artifact_role,
                relative_path=entry.relative_path,
                sha256=hashlib.sha256(entries[entry.relative_path]).hexdigest(),
                size_bytes=len(entries[entry.relative_path]),
            )
            for entry in manifest.entries
            if entry.relative_path in entries
        )
        updated = manifest.model_copy(update={"entries": new_hash_records})
        entries["manifest.json"] = _recompute_manifest_bytes(updated)

    with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            info = zipfile.ZipInfo(filename="placeholder", date_time=(2020, 1, 1, 0, 0, 0))
            # Bypass ZipInfo.__init__ sanitization so malicious '\' and '\x00' are
            # written verbatim into the test ZIP header.
            info.filename = name
            info.orig_filename = name
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, entries[name])


@pytest.fixture
def sample_baseline_artifact() -> BaselineModelArtifact:
    return BaselineModelArtifact(
        baseline_model_id="model-001",
        site_id="site-syr-01",
        model_type=ModelType.CALTRACK_BILLING,
        granularity=Granularity.MONTHLY,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2024, 1, 1),
        opendsm_version="1.2.7",
        selected_model_name="billing_model_hdd_cdd",
        parameters={"intercept": 100.0, "hdd_slope": 2.5},
        serialized_model_json='{"model":"mock"}',
        training_sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=365,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
        ),
        fitted_at=datetime(2024, 1, 5, 12, 0, tzinfo=UTC),
    )


@pytest.fixture
def sample_post_meter_profile() -> MeterProfile:
    series = MeterSeries(
        series_id="meter-syr-01-post",
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.MONTHLY,
        unit=EnergyUnit.KWH,
        source_timezone="America/New_York",
        points=(
            MeterPoint(
                timestamp=datetime(2024, 1, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                value=1250.5,
            ),
            MeterPoint(
                timestamp=datetime(2024, 2, 1, tzinfo=UTC),
                end_timestamp=datetime(2024, 3, 1, tzinfo=UTC),
                value=1180.0,
            ),
        ),
    )
    return MeterProfile(
        file_path="data/syracuse_post.csv",
        detected_columns=("reading_date", "usage_kwh"),
        mapped_timestamp_column="reading_date",
        mapped_value_column="usage_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.MONTHLY,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 3, 1),
        total_intervals=2,
        missing_interval_count=0,
        outlier_timestamps=(),
        # Partial-Post span: must NOT block audit bundle export.
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=365,
            observed_days=60,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=("Partial reporting span.",),
        ),
        audit_trail=(),
        normalized_series=series,
    )


@pytest.fixture
def sample_audit_comparison(
    sample_meter_profile: MeterProfile,
    sample_post_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_timestamp: datetime,
) -> AuditComparisonPayload:
    pre_w = PeriodWeatherSummary(
        period_start=date(2023, 1, 1),
        period_end=date(2023, 3, 1),
        observed_intervals=60,
        expected_intervals=60,
        coverage_pct=100.0,
        mean_temp_c=1.0,
        min_temp_c=-8.0,
        max_temp_c=10.0,
        hdd_18c=1020.0,
        cdd_18c=0.0,
    )
    post_w = PeriodWeatherSummary(
        period_start=date(2024, 1, 1),
        period_end=date(2024, 3, 1),
        observed_intervals=60,
        expected_intervals=60,
        coverage_pct=100.0,
        mean_temp_c=2.5,
        min_temp_c=-6.0,
        max_temp_c=11.0,
        hdd_18c=930.0,
        cdd_18c=0.0,
    )
    nre = NreDetectionResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        method="pelt_l2",
        penalty_value=6.25,
        min_segment_size=2,
        n_observations=12,
        change_points=(
            NreChangePoint(
                index=1,
                change_date=date(2024, 2, 1),
                segment_start=date(2024, 2, 1),
                segment_end=date(2024, 3, 1),
                pre_mean_residual=-299.5,
                post_mean_residual=-270.0,
                mean_shift=29.5,
                z_score=2.45,
                severity="moderate",
                explanation="Minor post-period operational shift.",
            ),
        ),
        nre_detected=True,
        diagnostic_summary="1 moderate residual change point detected.",
    )
    return AuditComparisonPayload(
        comparison_id="cmp-001",
        site_id="site-syr-01",
        generated_at=sample_timestamp,
        baseline_profile=sample_meter_profile,
        reporting_profile=sample_post_meter_profile,
        pre_weather_summary=pre_w,
        post_weather_summary=post_w,
        weather_comparison=WeatherComparisonSummary(
            pre=pre_w,
            post=post_w,
            mean_temp_delta_c=1.5,
            hdd_18c_delta=-90.0,
            cdd_18c_delta=0.0,
            summary_note="Post period was milder than pre period.",
        ),
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        nre_result=nre,
        reporting_span_days=60,
        is_partial_reporting_period=True,
        partial_reporting_note="Partial 60-day reporting span (not annualized).",
    )


def test_deterministic_zip_export_and_offline_verify_pass(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_post_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
    sample_audit_comparison: AuditComparisonPayload,
) -> None:
    nra = ManualNraEntry(
        entry_id="NRA-101",
        event_date=date(2024, 1, 15),
        end_date=date(2024, 1, 20),
        category="occupancy_change",
        description="Partial wing closure during maintenance.",
        reported_by="A. Engineer",
        estimated_impact_note="Documented for auditor review.",
    )
    savings_with_nra = sample_savings.model_copy(update={"manual_nra_entries": (nra,)})
    cmp_with_nra = sample_audit_comparison.model_copy(update={"savings": savings_with_nra})

    raw_csv = tmp_path / "meter.csv"
    raw_csv.write_bytes(b"reading_date,usage_kwh\n2024-01-01,1250.5\n2024-02-01,1180.0\n")

    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"

    res_a = export_audit_evidence_bundle(
        output_dir=out_a,
        bundle_id="bundle-v25-001",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=savings_with_nra,
        meter_profile=sample_meter_profile,
        post_meter_profile=sample_post_meter_profile,
        raw_inputs={"z_notes.txt": b"note", "meter.csv": raw_csv},
        weather_payloads={"b.json": b'{"b":2}', "a.json": b'{"a":1}'},
        audit_comparison=cmp_with_nra,
        bundle_format="zip",
        include_pdf=True,
        locale="en",
        generated_at=sample_timestamp,
    )
    res_b = export_audit_evidence_bundle(
        output_dir=out_b,
        bundle_id="bundle-v25-001",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=savings_with_nra,
        meter_profile=sample_meter_profile,
        post_meter_profile=sample_post_meter_profile,
        raw_inputs={"meter.csv": raw_csv, "z_notes.txt": b"note"},
        weather_payloads={"a.json": b'{"a":1}', "b.json": b'{"b":2}'},
        audit_comparison=cmp_with_nra,
        bundle_format="zip",
        include_pdf=True,
        locale="en",
        generated_at=sample_timestamp,
    )

    zip_a = Path(res_a.bundle_path)
    zip_b = Path(res_b.bundle_path)
    assert zip_a.read_bytes() == zip_b.read_bytes()
    assert res_a.bundle_sha256 == res_b.bundle_sha256
    assert res_a.manifest == res_b.manifest
    assert res_a.manifest.bundle_layout == "v2_5_structured"
    assert res_a.manifest.tool_version is not None
    assert {"python", "opendsm", "ruptures", "pydantic", "meter_audit"} <= set(
        res_a.manifest.runtime_versions
    )
    assert res_a.file_count == len(res_a.manifest.entries)

    with zipfile.ZipFile(zip_a, "r") as zf:
        names = zf.namelist()
        assert names[-1] == "manifest.json"
        payload_names = names[:-1]
        assert payload_names == sorted(payload_names)
        for info in zf.infolist():
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
        assert "inputs/raw_inputs/meter.csv" in names
        assert "inputs/weather_payloads/a.json" in names
        assert "inputs/meter_profile.json" in names
        assert "inputs/post_meter_profile.json" in names
        assert "model/baseline_model_artifact.json" in names
        assert "model/runtime_versions.json" in names
        assert "model/audit_trail.json" in names
        assert "model/manual_nra_log.json" in names
        assert "outputs/goodness_of_fit.json" in names
        assert "outputs/savings.json" in names
        assert "outputs/audit_comparison.json" in names
        assert "outputs/executive_report.json" in names
        assert "outputs/executive_report.md" in names
        assert "outputs/executive_report.html" in names
        assert "outputs/executive_report.pdf" in names
        assert zf.read("outputs/executive_report.pdf").startswith(b"%PDF")
        # Ensure ephemeral temp chart dirs are not leaked into the auto-built report JSON.
        report_json_text = zf.read("outputs/executive_report.json").decode("utf-8")
        assert "charts/bundle-v25-001-report_actual_vs_counterfactual.png" in report_json_text

    verify = verify_audit_evidence_bundle(zip_a, verify_grounding=True)
    assert isinstance(verify, AuditBundleVerificationResult)
    assert verify.verified is True
    assert verify.manifest_valid is True
    assert verify.digests_valid is True
    assert verify.grounding_valid is True
    assert verify.checked_file_count == res_a.file_count
    assert verify.mismatched_paths == ()
    assert verify.missing_paths == ()
    assert verify.unexpected_paths == ()
    assert verify.grounding_errors == ()
    assert verify.errors == ()


def test_directory_export_and_offline_verify_pass_and_tamper(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "dir_out",
        bundle_id="dir-bundle-01",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        raw_inputs={"meter.csv": b"date,kwh\n2024-01-01,100\n"},
        weather_payloads={"weather.json": b'{"points":[]}'},
        bundle_format="directory",
        include_pdf=False,
        locale="en",
        generated_at=sample_timestamp,
    )
    bundle_dir = Path(res.bundle_path)
    assert bundle_dir.is_dir()
    assert res.bundle_sha256 is None
    assert not (bundle_dir / "outputs" / "executive_report.pdf").exists()
    assert not (bundle_dir / "model" / "manual_nra_log.json").exists()

    ok = verify_audit_evidence_bundle(bundle_dir)
    assert ok.verified is True
    assert ok.grounding_valid is True

    # Inject an unexpected file in directory bundle.
    extra = bundle_dir / "outputs" / "injected.txt"
    extra.write_text("rogue", encoding="utf-8")
    v_extra = verify_audit_evidence_bundle(bundle_dir)
    assert v_extra.verified is False
    assert v_extra.digests_valid is False
    assert v_extra.unexpected_paths == ("outputs/injected.txt",)
    extra.unlink()

    # Delete a required file.
    target = bundle_dir / "model" / "runtime_versions.json"
    saved_bytes = target.read_bytes()
    target.unlink()
    v_missing = verify_audit_evidence_bundle(bundle_dir)
    assert v_missing.verified is False
    assert v_missing.missing_paths == ("model/runtime_versions.json",)
    target.write_bytes(saved_bytes)

    # 1-byte tamper in inputs/.
    inp = bundle_dir / "inputs" / "raw_inputs" / "meter.csv"
    inp.write_bytes(inp.read_bytes()[:-1] + b"X")
    v_tamper = verify_audit_evidence_bundle(bundle_dir)
    assert v_tamper.verified is False
    assert v_tamper.mismatched_paths == ("inputs/raw_inputs/meter.csv",)


@pytest.mark.parametrize(
    "target_rel",
    [
        "inputs/raw_inputs/meter.csv",
        "model/baseline_model_artifact.json",
        "outputs/savings.json",
    ],
)
def test_one_byte_tamper_in_zip_payload_sections(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
    target_rel: str,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "out",
        bundle_id="tamper-base",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        raw_inputs={"meter.csv": b"date,kwh\n2024-01-01,100\n"},
        include_pdf=False,
        generated_at=sample_timestamp,
    )
    src = Path(res.bundle_path)
    with zipfile.ZipFile(src, "r") as zf:
        orig = zf.read(target_rel)
    flipped = bytearray(orig)
    flipped[0] ^= 0x01

    tampered = tmp_path / "tampered.zip"
    _rewrite_zip_with_edits(src, tampered, replacements={target_rel: bytes(flipped)})

    ver = verify_audit_evidence_bundle(tampered)
    assert ver.verified is False
    assert ver.manifest_valid is True
    assert ver.digests_valid is False
    assert ver.mismatched_paths == (target_rel,)


def test_tampered_manifest_missing_and_unexpected_entries_in_zip(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "out",
        bundle_id="zip-integrity",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        include_pdf=False,
        generated_at=sample_timestamp,
    )
    src = Path(res.bundle_path)

    # 1. Tamper manifest.json (valid JSON & valid hex sha, wrong site_id).
    with zipfile.ZipFile(src, "r") as zf:
        manifest_obj = json.loads(zf.read("manifest.json").decode("utf-8"))
    manifest_obj["site_id"] = "site-tampered"
    bad_manifest_zip = tmp_path / "bad_manifest.zip"
    _rewrite_zip_with_edits(
        src,
        bad_manifest_zip,
        replacements={"manifest.json": _canonical_json_bytes(manifest_obj)},
    )
    v_man = verify_audit_evidence_bundle(bad_manifest_zip)
    assert v_man.verified is False
    assert v_man.manifest_valid is False
    assert v_man.errors

    # 2. Deleted entry -> missing_paths.
    missing_zip = tmp_path / "missing.zip"
    _rewrite_zip_with_edits(src, missing_zip, deletions={"outputs/goodness_of_fit.json"})
    v_miss = verify_audit_evidence_bundle(missing_zip)
    assert v_miss.verified is False
    assert v_miss.missing_paths == ("outputs/goodness_of_fit.json",)

    # 3. Injected extra entry -> unexpected_paths.
    extra_zip = tmp_path / "extra.zip"
    _rewrite_zip_with_edits(src, extra_zip, additions={"outputs/extra.txt": b"injected"})
    v_extra = verify_audit_evidence_bundle(extra_zip)
    assert v_extra.verified is False
    assert v_extra.unexpected_paths == ("outputs/extra.txt",)


def test_tampered_narrative_number_with_recomputed_manifest_fails_grounding(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "out",
        bundle_id="grounding-tamper",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        include_pdf=False,
        generated_at=sample_timestamp,
    )
    src = Path(res.bundle_path)
    with zipfile.ZipFile(src, "r") as zf:
        rep_obj = json.loads(zf.read("outputs/executive_report.json").decode("utf-8"))

    # Inject a hallucinated savings number in both markdown and html narrative.
    assert "569.5" in rep_obj["markdown_report"]
    rep_obj["markdown_report"] = rep_obj["markdown_report"].replace("569.5", "999.9", 1)
    rep_obj["html_report"] = rep_obj["html_report"].replace("569.5", "999.9", 1)

    tampered = tmp_path / "rehashed_hallucination.zip"
    _rewrite_zip_with_edits(
        src,
        tampered,
        replacements={"outputs/executive_report.json": _canonical_json_bytes(rep_obj)},
        recompute_manifest=True,
    )

    # With verify_grounding=True, semantic check catches the hallucination even though hashes pass.
    ver = verify_audit_evidence_bundle(tampered, verify_grounding=True)
    assert ver.manifest_valid is True
    assert ver.digests_valid is True
    assert ver.grounding_valid is False
    assert ver.verified is False
    assert len(ver.grounding_errors) > 0

    # With verify_grounding=False, only cryptographic checks run.
    ver_skip = verify_audit_evidence_bundle(tampered, verify_grounding=False)
    assert ver_skip.verified is True
    assert ver_skip.grounding_valid is True


def test_backward_compat_verify_v2_1_flat_bundle(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    report = build_executive_report(
        report_id="report-v21",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        strict=True,
    )
    zip_path = tmp_path / "legacy_v21.zip"
    manifest = build_audit_evidence_bundle(
        output_zip_path=zip_path,
        bundle_id="legacy-001",
        site_id="site-syr-01",
        raw_inputs={"meter.csv": b"date,kwh\n2024-01-01,100\n"},
        weather_payloads={"weather.json": b"{}"},
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        report_payload=report,
        locale="en",
    )
    assert manifest.bundle_layout == "v2_1_flat"

    ver = verify_audit_evidence_bundle(zip_path, verify_grounding=True)
    assert ver.verified is True
    assert ver.manifest_valid is True
    assert ver.digests_valid is True
    assert ver.grounding_valid is True
    assert ver.manifest is not None
    assert ver.manifest.bundle_layout == "v2_1_flat"


def test_fail_closed_refusals_create_zero_files_or_dirs(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    failed_suff = DataSufficiencyReport(
        status=DataSufficiencyStatus.FAIL,
        passed=False,
        min_required_days=365,
        observed_days=120,
        missing_interval_count=5,
        missing_interval_pct=4.0,
        reasons=("Insufficient baseline days.",),
    )
    failed_artifact = sample_baseline_artifact.model_copy(
        update={"training_sufficiency": failed_suff}
    )
    failed_profile = sample_meter_profile.model_copy(update={"sufficiency": failed_suff})
    exploratory = build_exploratory_trend_payload(
        payload_id="exp-001",
        site_id="site-syr-01",
        meter_profile=failed_profile,
        include_chart=False,
    )
    valid_report = build_executive_report(
        report_id="rep-ok",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        strict=True,
    )
    ungrounded_report = valid_report.model_copy(update={"grounding_passed": False})
    failed_profile_report = valid_report.model_copy(update={"meter_profile": failed_profile})

    cases = [
        ("missing_baseline", None, sample_goodness_of_fit, sample_savings, None, None),
        ("failed_baseline", failed_artifact, sample_goodness_of_fit, sample_savings, None, None),
        ("missing_gof", sample_baseline_artifact, None, sample_savings, None, None),
        ("missing_savings", sample_baseline_artifact, sample_goodness_of_fit, None, None, None),
        (
            "failed_meter_profile",
            sample_baseline_artifact,
            sample_goodness_of_fit,
            sample_savings,
            failed_profile,
            None,
        ),
        (
            "exploratory_report",
            sample_baseline_artifact,
            sample_goodness_of_fit,
            sample_savings,
            None,
            exploratory,
        ),
        (
            "ungrounded_report",
            sample_baseline_artifact,
            sample_goodness_of_fit,
            sample_savings,
            None,
            ungrounded_report,
        ),
        (
            "failed_profile_report",
            sample_baseline_artifact,
            sample_goodness_of_fit,
            sample_savings,
            None,
            failed_profile_report,
        ),
    ]

    for name, art, gof, sav, prof, rep in cases:
        target_dir = tmp_path / f"refused_{name}"
        with pytest.raises(AuditBundleInsufficientDataError):
            export_audit_evidence_bundle(
                output_dir=target_dir,
                bundle_id=f"bad-{name}",
                site_id="site-syr-01",
                baseline_artifact=art,
                goodness_of_fit=gof,
                savings=sav,
                meter_profile=prof,
                report_payload=rep,  # type: ignore[arg-type]
                bundle_format="zip",
            )
        assert not target_dir.exists(), f"{name} unexpectedly created {target_dir}"


@pytest.mark.parametrize(
    "bad_bundle_id",
    [
        "../escape",
        "a/b",
        "a\\b",
        "foo..bar",
        "..",
        ".",
        "bad\x00id",
        "",
        "   ",
    ],
)
def test_bundle_id_traversal_rejected(
    tmp_path: Path,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
    bad_bundle_id: str,
) -> None:
    target_dir = tmp_path / "never_created"
    with pytest.raises(ValueError):
        export_audit_evidence_bundle(
            output_dir=target_dir,
            bundle_id=bad_bundle_id,
            site_id="site-syr-01",
            baseline_artifact=sample_baseline_artifact,
            goodness_of_fit=sample_goodness_of_fit,
            savings=sample_savings,
        )
    assert not target_dir.exists()


@pytest.mark.parametrize(
    "malicious_entry",
    [
        "../evil.txt",
        "/etc/passwd",
        "inputs\\evil.txt",
        "C:/Windows/evil.txt",
        "inputs/../evil.txt",
        "outputs/./file.txt",
        "bad\x00name.txt",
    ],
)
def test_verify_rejects_zip_slip_entries(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
    malicious_entry: str,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "out",
        bundle_id="slip-base",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        include_pdf=False,
        generated_at=sample_timestamp,
    )
    slip_zip = tmp_path / "slip.zip"
    _rewrite_zip_with_edits(
        Path(res.bundle_path),
        slip_zip,
        additions={malicious_entry: b"pwned"},
    )
    ver = verify_audit_evidence_bundle(slip_zip)
    assert ver.verified is False
    assert any("Unsafe ZIP entry rejected" in err for err in ver.errors)


def test_verify_rejects_zip_symlink_entry(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    res = export_audit_evidence_bundle(
        output_dir=tmp_path / "out",
        bundle_id="sym-base",
        site_id="site-syr-01",
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        meter_profile=sample_meter_profile,
        include_pdf=False,
        generated_at=sample_timestamp,
    )
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(Path(res.bundle_path), "r") as src, zipfile.ZipFile(sym_zip, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info.filename))
        link_info = zipfile.ZipInfo("outputs/link.txt")
        link_info.create_system = 3
        link_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        dst.writestr(link_info, "/etc/passwd")

    ver = verify_audit_evidence_bundle(sym_zip)
    assert ver.verified is False
    assert any("Symlink entry rejected" in err for err in ver.errors)


def test_verify_handles_missing_and_corrupt_bundle_without_raising(tmp_path: Path) -> None:
    missing = verify_audit_evidence_bundle(tmp_path / "does_not_exist.zip")
    assert missing.verified is False
    assert missing.manifest_valid is False
    assert missing.errors

    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"not-a-zip-file")
    bad = verify_audit_evidence_bundle(corrupt)
    assert bad.verified is False
    assert bad.manifest_valid is False
    assert bad.errors
