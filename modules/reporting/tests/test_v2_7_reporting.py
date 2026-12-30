"""Isolated unit tests for Gate 2.7 (v2.7.0) reporting & number-grounding features."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pdfplumber
import pytest

from contracts import (
    AshraeG14Thresholds,
    ComplianceGateResult,
    FilteredNreSummary,
    GoodnessOfFitResult,
    Granularity,
    MdsTriageResult,
    MeterProfile,
    NreChangePoint,
    NreDetectionResult,
    ProgramComplianceVerdict,
    SavingsResult,
    StaticFactorChecklist,
    StaticFactorResponse,
)
from modules.reporting.pdf_export import export_executive_pdf
from modules.reporting.service import build_executive_report, process_report_payload
from modules.reporting.verifier import (
    GroundingVerificationError,
    verify_report_grounding,
)


def _extract_pdf_text(pdf_path: Path) -> str:
    with pdfplumber.open(pdf_path) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def _monthly_v27_fit() -> GoodnessOfFitResult:
    verdict = ProgramComplianceVerdict(
        profile_id="ashrae_14_2023",
        profile_name="ASHRAE Guideline 14-2023",
        vintage="2024 Errata",
        passed=True,
        gates=(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE)",
                binding=True,
                status="pass",
                observed_value=15.0,
                threshold_value=25.0,
                unit="%",
                detail="CV(RMSE) 15.0% <= 25.0% ASHRAE 14-2023 limit.",
            ),
            ComplianceGateResult(
                gate_id="ndbe_2024",
                label="Net Determination Bias",
                binding=True,
                status="pass",
                observed_value=0.32,
                threshold_value=0.5,
                unit="%",
                detail="Net Determination Bias 0.32% <= 0.5% (2024 Errata).",
            ),
            ComplianceGateResult(
                gate_id="legacy_ndbe",
                label="Legacy 0.005% NDBE",
                binding=False,
                status="informational",
                observed_value=0.32,
                threshold_value=0.005,
                unit="%",
                detail="Informational check against pre-2024 errata 0.005% NDBE.",
            ),
        ),
        failure_diagnosis="none",
        routing_guidance=(),
    )
    mds = MdsTriageResult(
        profile_id="ashrae_14_2023",
        granularity=Granularity.MONTHLY,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        t_statistic=1.0464,
        n_baseline=12,
        n_prime_raw=12.0,
        n_prime_effective=12.0,
        m_reporting=12,
        num_model_params=2,
        lag1_autocorr=0.0,
        cv_rmse_pct=15.0,
        cv_rmse_autocorr_pct=15.0,
        mds_pct=12.33,
        mds_mwh_per_year=185.0,
        target_savings_pct=14.5,
        program_cliff_pct=10.0,
        clears_mds=True,
        clears_program_cliff=True,
        upgrade_to_daily_mds_pct=3.44,
        upgrade_assumed_rho=0.5,
        hourly_autocorr_caveat=None,
        daily_aggregated_cv_rmse_pct=None,
        daily_aggregated_mds_pct=None,
    )
    return GoodnessOfFitResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        cv_rmse=15.0,
        nmbe=0.32,
        r_squared=0.91,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.MONTHLY),
        passes_ashrae_g14=True,
        diagnostic_flags=(),
        cv_rmse_autocorr=15.0,
        n_prime=12.0,
        program_verdict=verdict,
        mds_triage=mds,
    )


def _hourly_v27_fit() -> GoodnessOfFitResult:
    verdict = ProgramComplianceVerdict(
        profile_id="ens_p4p",
        profile_name="Efficiency Nova Scotia P4P",
        vintage="2025",
        passed=False,
        gates=(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE)",
                binding=True,
                status="fail",
                observed_value=24.6,
                threshold_value=20.0,
                unit="%",
                detail="Hourly CV(RMSE) 24.6% exceeds 20.0% ENS P4P ceiling.",
            ),
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared",
                binding=True,
                status="fail",
                observed_value=0.44,
                threshold_value=0.75,
                unit=None,
                detail="R-squared 0.44 is below 0.75 ENS P4P requirement.",
            ),
            ComplianceGateResult(
                gate_id="savings_cliff",
                label="Payout Cliff",
                binding=False,
                status="informational",
                observed_value=8.5,
                threshold_value=10.0,
                unit="%",
                detail="Target savings 8.5% is below 10.0% ENS P4P payout cliff.",
            ),
        ),
        failure_diagnosis="non_weather_load",
        routing_guidance=(
            "Consider IPMVP Option B retrofit isolation for process-dominated loads.",
            "Collect daily occupancy or production throughput variables before baseline lock-in.",
        ),
    )
    mds = MdsTriageResult(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        confidence_level=0.90,
        fsu_ceiling_pct=25.0,
        t_statistic=1.645,
        n_baseline=8760,
        n_prime_raw=1420.5,
        n_prime_effective=1420.5,
        m_reporting=8760,
        num_model_params=6,
        lag1_autocorr=0.72,
        cv_rmse_pct=24.6,
        cv_rmse_autocorr_pct=31.8,
        mds_pct=7.42,
        mds_mwh_per_year=112.5,
        target_savings_pct=8.5,
        program_cliff_pct=10.0,
        clears_mds=True,
        clears_program_cliff=False,
        upgrade_to_daily_mds_pct=None,
        upgrade_assumed_rho=None,
        hourly_autocorr_caveat=(
            "Hourly algebraic FSU understates multi-lag 24h and 168h autocorrelation; "
            "review daily-aggregated CV(RMSE) and MDS alongside hourly metrics."
        ),
        daily_aggregated_cv_rmse_pct=16.2,
        daily_aggregated_mds_pct=9.15,
    )
    return GoodnessOfFitResult(
        baseline_model_id="model-001",
        granularity=Granularity.HOURLY,
        cv_rmse=24.6,
        nmbe=-0.4,
        r_squared=0.44,
        n_observations=8760,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.HOURLY),
        passes_ashrae_g14=True,
        diagnostic_flags=(),
        cv_rmse_autocorr=31.8,
        n_prime=1420.5,
        program_verdict=verdict,
        mds_triage=mds,
    )


def _filtered_nre_result() -> NreDetectionResult:
    return NreDetectionResult(
        baseline_model_id="model-001",
        granularity=Granularity.DAILY,
        method="pelt_l2",
        penalty_value=14.5,
        min_segment_size=14,
        n_observations=365,
        change_points=(
            NreChangePoint(
                index=120,
                change_date=date(2024, 1, 20),
                segment_start=date(2024, 1, 1),
                segment_end=date(2024, 2, 28),
                pre_mean_residual=4.2,
                post_mean_residual=48.7,
                mean_shift=44.5,
                z_score=3.41,
                severity="high",
                explanation="Sustained post-retrofit load step-up.",
            ),
        ),
        nre_detected=True,
        diagnostic_summary="1 high-confidence NRE retained after LBNL Rule 1 filtering.",
        filtered_nre_summary=FilteredNreSummary(
            filter_applied=True,
            filter_method="lbnl_rule_1",
            raw_pelt_break_count=9,
            filtered_break_count=1,
            suppressed_break_count=8,
            slope_threshold=0.75,
            min_segment_days=14,
            proximity_k=2.5,
        ),
    )


def _static_factor_checklist(*, risk_detected: bool = True) -> StaticFactorChecklist:
    return StaticFactorChecklist(
        checklist_id="sfc-site-001",
        site_id="site-syr-01",
        program_profile="ashrae_14_2023",
        recorded_at=datetime(2025, 1, 15, 14, 0, tzinfo=UTC),
        upcoming_24mo_renovations=StaticFactorResponse(
            status="yes" if risk_detected else "no",
            notes="West wing HVAC overhaul planned for Q3." if risk_detected else "None planned.",
        ),
        occupancy_or_shift_changes=StaticFactorResponse(
            status="no",
            notes="Stable 5-day office schedule.",
        ),
        planned_solar_pv_or_ev=StaticFactorResponse(
            status="unknown",
            notes="Pending fleet EV feasibility study.",
        ),
        fuel_switching_boundaries=StaticFactorResponse(
            status="no",
            notes="Electric-only ECM boundary.",
        ),
        pos_rebate_clawback_conflicts=StaticFactorResponse(
            status="no",
            notes="No POS instant rebates claimed.",
        ),
        disqualifier_risk_detected=risk_detected,
        summary_note="Review west wing renovation scope before baseline lock-in.",
    )


@pytest.mark.parametrize("locale", ["en", "fr"])
def test_v27_monthly_upgrade_nre_and_checklist_en_fr_md_html_pdf(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_savings: SavingsResult,
    locale: str,
) -> None:
    fit = _monthly_v27_fit()
    nre = _filtered_nre_result()
    sfc = _static_factor_checklist(risk_detected=True)

    payload = build_executive_report(
        report_id=f"rep-v27-monthly-{locale}",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        nre_result=nre,
        locale=locale,  # type: ignore[arg-type]
        static_factor_checklist=sfc,
        strict=True,
    )

    assert payload.grounding_passed is True
    assert payload.static_factor_checklist == sfc

    verification = verify_report_grounding(payload, nre_result=nre, locale=payload.locale)
    assert verification.passed is True
    assert verification.violations == ()

    md = payload.markdown_report
    html_out = payload.html_report

    # Program compliance verdict content
    assert "ASHRAE Guideline 14-2023" in md
    assert "2024 Errata" in md
    assert "ASHRAE Guideline 14-2023" in html_out
    assert "2024 Errata" in html_out

    # MDS triage + monthly-to-daily upgrade content
    if locale == "en":
        assert "12.33%" in md
        assert "185.0 MWh/yr" in md
        assert "3.44%" in md
        assert "0.5" in md
        assert "DISQUALIFIER RISK DETECTED" in md
        assert "12.33%" in html_out
        assert "3.44%" in html_out
    else:
        assert "12,33 %" in md
        assert "185,0 MWh/an" in md
        assert "3,44 %" in md
        assert "0,5" in md
        assert "RISQUE D'EXCLUSION DÉTECTÉ" in md
        assert "12,33 %" in html_out
        assert "3,44 %" in html_out

    # Filtered NRE summary content
    assert "lbnl_rule_1" in md
    assert "lbnl_rule_1" in html_out
    assert ("0.75" if locale == "en" else "0,75") in md
    assert ("2.5" if locale == "en" else "2,5") in md
    assert "14" in md
    assert "9" in md
    assert "8" in md

    # Static factor checklist dimensions
    assert "sfc-site-001" in md
    assert "West wing HVAC overhaul planned for Q3." in md
    assert "West wing HVAC overhaul planned for Q3." in html_out

    # PDF export & text extraction
    pdf_path = tmp_path / f"report_v27_monthly_{locale}.pdf"
    exported = export_executive_pdf(payload, pdf_path, nre_result=nre)
    assert exported.exists()
    assert exported.stat().st_size > 1000
    pdf_text = _extract_pdf_text(exported)
    assert "ASHRAE Guideline 14-2023" in pdf_text
    assert "lbnl_rule_1" in pdf_text
    assert "sfc-site-001" in pdf_text
    if locale == "en":
        assert "12.33%" in pdf_text
        assert "3.44%" in pdf_text
        assert "DISQUALIFIER RISK DETECTED" in pdf_text
    else:
        assert "12,33 %" in pdf_text
        assert "3,44 %" in pdf_text
        assert "RISQUE D'EXCLUSION" in pdf_text


def test_v27_hourly_caveat_and_failed_profile_routing_md_html_pdf(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_savings: SavingsResult,
) -> None:
    fit = _hourly_v27_fit()
    sfc_clean = _static_factor_checklist(risk_detected=False)

    payload = build_executive_report(
        report_id="rep-v27-hourly-fail",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        locale="en",
        static_factor_checklist=sfc_clean,
        strict=True,
    )

    assert payload.grounding_passed is True
    md = payload.markdown_report
    html_out = payload.html_report

    # Failed profile + deterministic diagnosis & routing guidance
    assert "Efficiency Nova Scotia P4P" in md
    assert "FAIL" in md
    assert "Non-Weather Process / Occupancy Load" in md
    assert "Consider IPMVP Option B retrofit isolation" in md
    assert "Consider IPMVP Option B retrofit isolation" in html_out

    # Hourly mandatory caveat + daily-aggregated CV(RMSE) and MDS
    assert "multi-lag 24h and 168h autocorrelation" in md
    assert "16.2%" in md
    assert "9.15%" in md
    assert "31.8%" in md
    assert "multi-lag 24h and 168h autocorrelation" in html_out
    assert "16.2%" in html_out
    assert "9.15%" in html_out

    # Clean static factor checklist
    assert "NO DISQUALIFIER RISK DETECTED" in md
    assert "NO DISQUALIFIER RISK DETECTED" in html_out

    pdf_path = tmp_path / "report_v27_hourly_fail.pdf"
    exported = export_executive_pdf(payload, pdf_path)
    pdf_text = _extract_pdf_text(exported)
    assert "Efficiency Nova Scotia P4P" in pdf_text
    assert "16.2%" in pdf_text
    assert "9.15%" in pdf_text
    assert "multi-lag 24h and 168h autocorrelation" in pdf_text
    assert "NO DISQUALIFIER RISK DETECTED" in pdf_text


def test_v26_backward_compatibility_when_v27_fields_none(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    payload = build_executive_report(
        report_id="rep-v26-compat",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        strict=True,
    )

    assert payload.grounding_passed is True
    assert payload.static_factor_checklist is None
    assert "Program Compliance Profile Verdict" not in payload.markdown_report
    assert "Minimum Detectable Savings" not in payload.markdown_report
    assert "Pre-Retrofit Static Factor" not in payload.markdown_report
    assert "Program Compliance Profile Verdict" not in payload.html_report
    assert "Minimum Detectable Savings" not in payload.html_report
    assert "Pre-Retrofit Static Factor" not in payload.html_report

    # Re-render via process_report_payload preserves backward compatibility
    reprocessed = process_report_payload(
        payload,
        tmp_path,
        regenerate_chart=False,
        rerender_report=True,
        strict=True,
    )
    assert reprocessed.grounding_passed is True

    pdf_path = tmp_path / "report_v26_compat.pdf"
    exported = export_executive_pdf(payload, pdf_path)
    assert exported.exists()
    pdf_text = _extract_pdf_text(exported)
    assert "MINIMUM DETECTABLE SAVINGS" not in pdf_text


@pytest.mark.parametrize(
    ("original", "tampered"),
    [
        ("12.33%", "11.11%"),  # tampered MDS %
        ("185.0 MWh/yr", "199.9 MWh/yr"),  # tampered MDS MWh/yr
        ("3.44%", "2.22%"),  # tampered daily upgrade MDS %
        ("25.0%", "29.9%"),  # tampered compliance threshold
        ("10.0%", "13.7%"),  # tampered program cliff %
        ("0.75", "0.88"),  # tampered LBNL Rule 1 slope threshold
    ],
)
def test_verifier_rejects_tampered_v27_numbers(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_savings: SavingsResult,
    original: str,
    tampered: str,
) -> None:
    fit = _monthly_v27_fit()
    nre = _filtered_nre_result()
    sfc = _static_factor_checklist(risk_detected=True)

    payload = build_executive_report(
        report_id="rep-v27-tamper",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        nre_result=nre,
        static_factor_checklist=sfc,
        strict=True,
    )

    assert original in payload.markdown_report
    assert original in payload.html_report

    tampered_md = payload.model_copy(
        update={"markdown_report": payload.markdown_report.replace(original, tampered, 1)}
    )
    res_md = verify_report_grounding(tampered_md, nre_result=nre)
    assert res_md.passed is False
    assert any(
        v.code in {"ungrounded_number_in_markdown", "claim_missing_in_markdown"}
        for v in res_md.violations
    )

    tampered_html = payload.model_copy(
        update={"html_report": payload.html_report.replace(original, tampered, 1)}
    )
    res_html = verify_report_grounding(tampered_html, nre_result=nre)
    assert res_html.passed is False
    assert any(
        v.code in {"ungrounded_number_in_html", "claim_missing_in_html"}
        for v in res_html.violations
    )

    with pytest.raises(GroundingVerificationError):
        export_executive_pdf(tampered_md, tmp_path / "should_not_exist.pdf", nre_result=nre)
    assert not (tmp_path / "should_not_exist.pdf").exists()
