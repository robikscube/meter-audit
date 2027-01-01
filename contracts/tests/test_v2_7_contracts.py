"""Gate 2.7 (v2.7.0) contract tests: compliance profiles, MDS triage, Rule 1 NRE, static factors."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    CompareRetrofitPeriodsInput,
    ComplianceGateResult,
    DeletePreAuditFlagInput,
    DeletePreAuditFlagOutput,
    DetectNreInput,
    EvaluateFitInput,
    ExecutiveReportPayload,
    FilteredNreSummary,
    GoodnessOfFitResult,
    Granularity,
    MdsTriageResult,
    MeterSeries,
    NreDetectionResult,
    PreAuditFlag,
    ProfileMeterFileInput,
    ProgramComplianceVerdict,
    ProgramProfileId,
    RecordStaticFactorChecklistInput,
    RecordStaticFactorChecklistOutput,
    StaticFactorChecklist,
    StaticFactorResponse,
    ToolStatus,
    WeatherSeries,
)
from contracts.tests.factories import (
    make_compliance_gate_result,
    make_executive_report,
    make_filtered_nre_summary,
    make_goodness_of_fit,
    make_mds_triage_result,
    make_meter_series,
    make_nre_detection_result,
    make_program_compliance_verdict,
    make_static_factor_checklist,
    make_weather_series,
)


def test_schema_version_2_7_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.8.1"

    profiles: tuple[ProgramProfileId, ...] = (
        "ashrae_14_2023",
        "ieso_epp_v1_2_2",
        "ieso_xlerate_v3_2",
        "ens_p4p",
        "hq_sge_sem",
        "cpuc_nmec_v2_1",
    )
    assert len(profiles) == 6

    for legacy_version in ("1.0.0", "2.0.0", "2.1.0", "2.2.0", "2.5.0", "2.6.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        assert WeatherSeries.model_validate(raw_weather).schema_version == legacy_version

        raw_fit = json.loads(make_goodness_of_fit().model_dump_json())
        raw_fit["schema_version"] = legacy_version
        for k in ("cv_rmse_autocorr", "n_prime", "program_verdict", "mds_triage"):
            raw_fit.pop(k, None)
        restored_fit = GoodnessOfFitResult.model_validate(raw_fit)
        assert restored_fit.schema_version == legacy_version
        assert restored_fit.program_verdict is None
        assert restored_fit.mds_triage is None

        raw_nre = json.loads(make_nre_detection_result().model_dump_json())
        raw_nre["schema_version"] = legacy_version
        raw_nre.pop("filtered_nre_summary", None)
        restored_nre = NreDetectionResult.model_validate(raw_nre)
        assert restored_nre.schema_version == legacy_version
        assert restored_nre.filtered_nre_summary is None

        raw_report = json.loads(make_executive_report().model_dump_json())
        raw_report["schema_version"] = legacy_version
        raw_report.pop("static_factor_checklist", None)
        restored_report = ExecutiveReportPayload.model_validate(raw_report)
        assert restored_report.schema_version == legacy_version
        assert restored_report.static_factor_checklist is None

    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})


def test_program_compliance_verdict_fail_closed_invariant() -> None:
    verdict_ok = make_program_compliance_verdict(passed=True)
    assert ProgramComplianceVerdict.model_validate_json(verdict_ok.model_dump_json()) == verdict_ok

    verdict_fail = make_program_compliance_verdict(passed=False)
    assert (
        ProgramComplianceVerdict.model_validate_json(verdict_fail.model_dump_json())
        == verdict_fail
    )

    # Inconsistent passed=True when a binding gate failed
    with pytest.raises(ValidationError, match="binding gates"):
        ProgramComplianceVerdict.model_validate({**verdict_fail.model_dump(), "passed": True})

    # Inconsistent passed=False when all binding gates passed
    with pytest.raises(ValidationError, match="binding gates"):
        ProgramComplianceVerdict.model_validate({**verdict_ok.model_dump(), "passed": False})

    # Non-binding informational/fail gates do not cause passed=False
    info_verdict = ProgramComplianceVerdict(
        profile_id="ashrae_14_2023",
        profile_name="ASHRAE Guideline 14-2023",
        vintage="2023 (2024 Errata)",
        passed=True,
        gates=(
            make_compliance_gate_result(passed=True),
            ComplianceGateResult(
                gate_id="r_squared_info",
                label="R-squared informational",
                binding=False,
                status="informational",
                observed_value=0.62,
                threshold_value=0.70,
                detail="Informational only per EVO guidance.",
            ),
        ),
    )
    assert info_verdict.passed is True

    # Extra fields forbidden
    with pytest.raises(ValidationError):
        ProgramComplianceVerdict.model_validate({**verdict_ok.model_dump(), "extra_field": 1})


def test_mds_triage_result_invariants_and_hourly_caveat() -> None:
    monthly_mds = make_mds_triage_result(granularity=Granularity.MONTHLY)
    assert MdsTriageResult.model_validate_json(monthly_mds.model_dump_json()) == monthly_mds

    hourly_mds = make_mds_triage_result(granularity=Granularity.HOURLY)
    assert MdsTriageResult.model_validate_json(hourly_mds.model_dump_json()) == hourly_mds

    # Hourly granularity requires non-empty hourly_autocorr_caveat
    with pytest.raises(ValidationError, match="hourly_autocorr_caveat"):
        MdsTriageResult.model_validate(
            {**hourly_mds.model_dump(), "hourly_autocorr_caveat": None}
        )

    # n_prime_effective cannot exceed n_baseline
    with pytest.raises(ValidationError, match="n_prime_effective"):
        MdsTriageResult.model_validate({**monthly_mds.model_dump(), "n_prime_effective": 15.0})

    # clears_mds must match target_savings_pct >= mds_pct
    with pytest.raises(ValidationError, match="clears_mds"):
        MdsTriageResult.model_validate({**monthly_mds.model_dump(), "clears_mds": False})

    # clears_program_cliff must match target_savings_pct >= program_cliff_pct
    with pytest.raises(ValidationError, match="clears_program_cliff"):
        MdsTriageResult.model_validate(
            {**monthly_mds.model_dump(), "clears_program_cliff": False}
        )


def test_filtered_nre_summary_and_detection_consistency() -> None:
    summary = make_filtered_nre_summary(raw_count=14, filtered_count=1)
    assert FilteredNreSummary.model_validate_json(summary.model_dump_json()) == summary

    # Inconsistent counts
    with pytest.raises(ValidationError, match="raw_pelt_break_count"):
        FilteredNreSummary.model_validate({**summary.model_dump(), "suppressed_break_count": 10})

    # NreDetectionResult enforces filtered_break_count == len(change_points)
    nre = make_nre_detection_result().model_copy(
        update={"filtered_nre_summary": make_filtered_nre_summary(raw_count=5, filtered_count=1)}
    )
    assert NreDetectionResult.model_validate_json(nre.model_dump_json()) == nre

    with pytest.raises(ValidationError, match="filtered_break_count"):
        NreDetectionResult.model_validate(
            {
                **nre.model_dump(),
                "filtered_nre_summary": make_filtered_nre_summary(
                    raw_count=5, filtered_count=2
                ).model_dump(),
            }
        )


def test_delete_pre_audit_flag_contract_envelope() -> None:
    flag = PreAuditFlag(
        flag_id="flag-001",
        target_type="chart_range",
        target_id="span-01",
        target_label="May 2023 Gap",
        category="gap",
        note="Review May 2023 meter gap.",
        created_at=datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
    )
    tool_in = DeletePreAuditFlagInput(flag_id="flag-001", site_id="site-alpha")
    assert DeletePreAuditFlagInput.model_validate_json(tool_in.model_dump_json()) == tool_in

    tool_ok = DeletePreAuditFlagOutput(
        status=ToolStatus.OK,
        deleted_flag=flag,
        total_flags=0,
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    )
    assert (
        DeletePreAuditFlagOutput.model_validate_json(tool_ok.model_dump_json()) == tool_ok
    )

    with pytest.raises(ValidationError, match="deleted_flag must be None"):
        DeletePreAuditFlagOutput(
            status=ToolStatus.VALIDATION_ERROR,
            deleted_flag=flag,
            error_message="nope",
        )
    with pytest.raises(ValidationError, match="flags_json_path"):
        DeletePreAuditFlagOutput(status=ToolStatus.OK, deleted_flag=flag)
    with pytest.raises(ValidationError):
        DeletePreAuditFlagInput(flag_id="")


def test_static_factor_checklist_and_tool_envelopes() -> None:
    clean_chk = make_static_factor_checklist(risk_detected=False)
    assert StaticFactorChecklist.model_validate_json(clean_chk.model_dump_json()) == clean_chk

    risky_chk = make_static_factor_checklist(risk_detected=True)
    assert StaticFactorChecklist.model_validate_json(risky_chk.model_dump_json()) == risky_chk

    # Inconsistent disqualifier_risk_detected
    with pytest.raises(ValidationError, match="disqualifier_risk_detected"):
        StaticFactorChecklist.model_validate(
            {**risky_chk.model_dump(), "disqualifier_risk_detected": False}
        )
    with pytest.raises(ValidationError, match="disqualifier_risk_detected"):
        StaticFactorChecklist.model_validate(
            {**clean_chk.model_dump(), "disqualifier_risk_detected": True}
        )

    # Unknown status does not set disqualifier_risk_detected=True
    unknown_chk = clean_chk.model_copy(
        update={"planned_solar_pv_or_ev": StaticFactorResponse(status="unknown", notes="TBD")}
    )
    validated_unknown = StaticFactorChecklist.model_validate(unknown_chk.model_dump())
    assert validated_unknown.disqualifier_risk_detected is False

    # Tool input/output contracts
    tool_in = RecordStaticFactorChecklistInput(checklist=risky_chk)
    assert (
        RecordStaticFactorChecklistInput.model_validate_json(tool_in.model_dump_json()) == tool_in
    )

    tool_ok = RecordStaticFactorChecklistOutput(
        status=ToolStatus.OK,
        checklist=risky_chk,
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    )
    assert (
        RecordStaticFactorChecklistOutput.model_validate_json(tool_ok.model_dump_json()) == tool_ok
    )

    with pytest.raises(ValidationError, match="flags_json_path"):
        RecordStaticFactorChecklistOutput(status=ToolStatus.OK, checklist=risky_chk)

    tool_err = RecordStaticFactorChecklistOutput(
        status=ToolStatus.VALIDATION_ERROR,
        error_message="Workspace path outside allowlist.",
    )
    assert tool_err.checklist is None


def test_additive_tool_inputs_defaults_and_overrides() -> None:
    eval_default = EvaluateFitInput(baseline_model_id="model-001")
    assert eval_default.program_profile == "ashrae_14_2023"
    assert eval_default.has_net_export_solar is False

    eval_custom = EvaluateFitInput(
        baseline_model_id="model-001",
        program_profile="cpuc_nmec_v2_1",
        target_savings_pct=12.5,
        annual_baseline_mwh=1250.0,
        nre_excluded_pct=8.0,
        iv_coverage_pct=105.0,
        excluded_data_pct=5.0,
        has_net_export_solar=False,
    )
    assert EvaluateFitInput.model_validate_json(eval_custom.model_dump_json()) == eval_custom

    nre_in = DetectNreInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(granularity=Granularity.DAILY),
        post_weather_series=make_weather_series(granularity=Granularity.DAILY),
    )
    assert nre_in.apply_lbnl_rule_1 is True
    assert nre_in.rule1_slope_threshold == 0.75
    assert nre_in.rule1_min_segment_days == 14
    assert nre_in.rule1_proximity_k == 2.5

    cmp_in = CompareRetrofitPeriodsInput(
        pre_profile_input=ProfileMeterFileInput(file_path="data/pre.csv"),
        post_profile_input=ProfileMeterFileInput(file_path="data/post.csv"),
        program_profile="ens_p4p",
        target_savings_pct=14.0,
        apply_lbnl_rule_1=True,
    )
    assert cmp_in.program_profile == "ens_p4p"
    assert cmp_in.target_savings_pct == 14.0
    assert cmp_in.apply_lbnl_rule_1 is True

    # ExecutiveReportPayload accepts optional static_factor_checklist
    rep = make_executive_report().model_copy(
        update={"static_factor_checklist": make_static_factor_checklist()}
    )
    assert ExecutiveReportPayload.model_validate_json(rep.model_dump_json()) == rep
