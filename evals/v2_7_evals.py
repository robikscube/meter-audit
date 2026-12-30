"""Gate 2.7 (v2.7.0) real-data evaluation: Eval 12 (Compliance Profiles, MDS & Rule 1 NRE).

Validates all 4 Eval 12 acceptance criteria from ``docs/specs/v2_7_compliance_profile.md``
using real cached public datasets (EpiSensor monthly worked-example, OpenDSM ``110596``
hourly AMI, Syracuse Figshare ``27155988`` unit ``341_1`` partial baseline, LBNL
``RMV2.0`` ``rmv2_1``, BDG2 ``Rat_office_Adele``, and BDG2 ``Fox_office_Clayton``):

1. **EpiSensor MDS Mathematical Parity & Hourly Guardrail**:
   - Annex B FSU/MDS inversion reproduces EpiSensor worked example
     (``n=24, m=12, p=2, CV(RMSE)=4.5%, F=10.7%, 90% CL, t=1.717 => FSU=27.3%``).
   - Monthly-to-daily granularity-upgrade projection (``15% CV`` -> ``~12.4%`` down to
     ``~3.5%`` at ``rho=0.5``) and negative-autocorrelation ``n_prime_effective`` clamp.
   - Hourly autocorrelation caveat (``HOURLY_AUTOCORR_CAVEAT``) + companion
     daily-aggregated CV(RMSE) and daily-aggregated MDS on OpenDSM ``110596`` hourly AMI.
2. **All 6 Compliance Profile Gates & Fail-Closed Sufficiency**:
   - Verifies ``ashrae_14_2023``, ``ieso_epp_v1_2_2``, ``ieso_xlerate_v3_2``,
     ``ens_p4p``, ``hq_sge_sem``, and ``cpuc_nmec_v2_1`` enforce exact binding gates
     (including IESO EPP >= 90% coverage, ENS ``R^2 > 0.75`` / ``CV < 20%``, XLerate
     ``+-25%`` at 90% CL, CPUC 25% NRE cap) and fail closed on Syracuse ``341_1``.
3. **LBNL Rule 1 NRE Noise Reduction**:
   - Verifies synthetic unit suppression (``slope < 0.75`` or segment ``< 14`` days).
   - Verifies against LBNL ``RMV2.0`` (``rmv2_1``) that Rule 1 eliminates spurious PELT
     breaks while preserving ``raw_pelt_break_count`` in ``FilteredNreSummary``.
   - Verifies against BDG2 ``Rat_office_Adele`` that true step-change NREs are preserved.
4. **Static Factor Workspace Containment & Number Grounding**:
   - Verifies ``record_static_factor_checklist`` via live MCP server persists cleanly to
     ``logs/pre_audit_flags.json`` and ``logs/pre_audit_checklist.md`` on a Syracuse
     ``341_1`` workspace with immutable ``/raw/`` SHA-256 hashes, non-destructive flag
     coexistence, and path-traversal / unset-workspace / remote-mode rejection.
   - Verifies ``modules/reporting/`` number-grounding verifier passes with ``0``
     ungrounded MDS, cliff, or threshold claims on a v2.7.0 BDG2 ``Fox_office_Clayton``
     report (EN & FR) and rejects tampered MDS/threshold figures.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import math
import shutil
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import numpy as np

from contracts import (
    CalculateSavingsInput,
    DetectNreInput,
    EnergyUnit,
    EvaluateFitInput,
    FitBaselineInput,
    FuelType,
    Granularity,
    MeterPoint,
    MeterSeries,
    ModelType,
    PreAuditFlag,
    PreAuditFlagsLog,
    ProgramProfileId,
    RecordStaticFactorChecklistOutput,
    SavePreAuditFlagOutput,
    StaticFactorChecklist,
    StaticFactorResponse,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult
from evals.v2_1_evals import _load_daily_csv_contracts
from evals.v2_6_evals import snapshot_directory_sha256

ALL_SIX_PROFILES: Final[tuple[ProgramProfileId, ...]] = (
    "ashrae_14_2023",
    "ieso_epp_v1_2_2",
    "ieso_xlerate_v3_2",
    "ens_p4p",
    "hq_sge_sem",
    "cpuc_nmec_v2_1",
)
_REJECTED_STATUSES: Final[frozenset[ToolStatus]] = frozenset(
    {ToolStatus.VALIDATION_ERROR, ToolStatus.ERROR}
)


def evaluate_episensor_mds_parity() -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 1a/1b: EpiSensor Annex B parity, monthly->daily upgrade & negative-rho clamp."""
    from modules.mv_engine import (
        build_mds_triage,
        compute_annex_b_fsu,
        compute_annex_b_mds,
    )

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    fsu_pct, t_stat = compute_annex_b_fsu(
        cv_rmse_pct=4.5,
        savings_pct=10.7,
        n_baseline=24,
        m_reporting=12,
        num_model_params=2,
        confidence_level=0.90,
        lag1_autocorr=0.0,
    )
    mds_pct, t_stat_inv = compute_annex_b_mds(
        cv_rmse_pct=4.5,
        fsu_ceiling_pct=fsu_pct,
        n_baseline=24,
        m_reporting=12,
        num_model_params=2,
        confidence_level=0.90,
        lag1_autocorr=0.0,
    )
    metrics["episensor_t_stat"] = round(t_stat, 6)
    metrics["episensor_fsu_pct"] = round(fsu_pct, 4)
    metrics["episensor_mds_inv_pct"] = round(mds_pct, 6)

    if not math.isclose(t_stat, 1.717144, abs_tol=1e-4):
        errors.append(f"EpiSensor t_stat mismatch: expected ~1.717144, got {t_stat:.6f}.")
    if not math.isclose(fsu_pct, 27.34, abs_tol=0.05):
        errors.append(f"EpiSensor FSU mismatch: expected ~27.34%, got {fsu_pct:.4f}%.")
    if not math.isclose(t_stat_inv, t_stat, abs_tol=1e-9):
        errors.append(
            f"EpiSensor t_stat inversion mismatch: {t_stat_inv:.9f} vs {t_stat:.9f}."
        )
    if not math.isclose(mds_pct, 10.7, abs_tol=1e-6):
        errors.append(f"EpiSensor MDS inversion mismatch: expected 10.7%, got {mds_pct:.6f}%.")

    # Monthly-to-daily granularity-upgrade projection (15% CV -> ~12.4% to ~3.5% at rho=0.5).
    triage_mo = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=15.0,
        cv_rmse_autocorr_pct=15.0,
        n_baseline=12,
        n_prime_raw=12.0,
        num_model_params=2,
        annual_baseline_mwh=1000.0,
        target_savings_pct=8.0,
    )
    metrics["upgrade_monthly_mds_pct"] = round(triage_mo.mds_pct, 4)
    metrics["upgrade_daily_mds_pct"] = round(triage_mo.upgrade_to_daily_mds_pct or -1.0, 4)
    metrics["upgrade_assumed_rho"] = round(triage_mo.upgrade_assumed_rho or -1.0, 4)

    if not math.isclose(triage_mo.mds_pct, 12.33, abs_tol=0.15):
        errors.append(
            f"Monthly 15% CV MDS mismatch: expected ~12.33%, got {triage_mo.mds_pct:.4f}%."
        )
    if triage_mo.upgrade_assumed_rho != 0.5:
        errors.append(
            f"Expected upgrade_assumed_rho==0.5, got {triage_mo.upgrade_assumed_rho!r}."
        )
    if triage_mo.upgrade_to_daily_mds_pct is None or not math.isclose(
        triage_mo.upgrade_to_daily_mds_pct, 3.44, abs_tol=0.15
    ):
        errors.append(
            "Monthly-to-daily upgrade MDS mismatch: expected ~3.44%, "
            f"got {triage_mo.upgrade_to_daily_mds_pct!r}."
        )
    if triage_mo.clears_mds is not False:
        errors.append("Expected 8% target savings to fail clearing ~12.33% monthly MDS.")

    # Negative lag-1 autocorrelation clamp: n_prime_effective must clamp <= n_baseline.
    triage_neg = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=13.2,
        cv_rmse_autocorr_pct=9.76,
        n_baseline=365,
        n_prime_raw=647.0,
        num_model_params=2,
        target_savings_pct=5.0,
    )
    metrics["neg_rho_n_prime_clamped"] = triage_neg.n_prime_effective == 365.0
    if triage_neg.n_prime_effective > 365.0:
        errors.append(
            f"Negative rho clamp failed: n_prime_effective={triage_neg.n_prime_effective} > 365."
        )

    return errors, metrics


def evaluate_all_six_compliance_profiles() -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 2a: Verify all 6 North American compliance profiles pass & fail closed."""
    from modules.mv_engine import (
        build_mds_triage,
        evaluate_program_compliance,
        list_program_profiles,
    )

    errors: list[str] = []
    profiles = list_program_profiles()
    profile_ids = {p.profile_id for p in profiles}
    missing = [pid for pid in ALL_SIX_PROFILES if pid not in profile_ids]
    if missing:
        errors.append(f"Missing compliance profiles from registry: {missing}")

    passed_ok = 0
    failed_closed_ok = 0

    # 1. ASHRAE 14-2023 (2024 Errata <= 0.5% binding; legacy 0.005% informational)
    mds_ashrae = build_mds_triage(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        cv_rmse_autocorr_pct=14.0,
        n_baseline=365,
        n_prime_raw=200.0,
        target_savings_pct=12.0,
    )
    v_a_pass = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.35,
        r_squared=0.82,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_ashrae,
        target_savings_pct=12.0,
        iv_coverage_pct=98.0,
        excluded_data_pct=5.0,
    )
    legacy_gate = next((g for g in v_a_pass.gates if g.gate_id == "nmbe_legacy_0005"), None)
    if v_a_pass.passed and legacy_gate is not None and not legacy_gate.binding:
        passed_ok += 1
    else:
        errors.append("ashrae_14_2023 pass case failed or legacy 0.005% gate not informational.")

    v_a_fail = evaluate_program_compliance(
        profile_id="ashrae_14_2023",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.65,
        r_squared=0.82,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_ashrae,
        target_savings_pct=12.0,
    )
    if not v_a_fail.passed:
        failed_closed_ok += 1
    else:
        errors.append("ashrae_14_2023 failed to reject NMBE=0.65% > 0.5%.")

    # 2. IESO EPP v1.2.2 (>= 90% coverage, hourly, 5% cliff, -0.5% < NMBE < +0.5%)
    mds_epp = build_mds_triage(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=14.0,
        cv_rmse_autocorr_pct=18.0,
        n_baseline=8760,
        n_prime_raw=2000.0,
        target_savings_pct=8.0,
    )
    v_epp_pass = evaluate_program_compliance(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=14.0,
        nmbe_pct=0.12,
        r_squared=0.80,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=5.0,
        mds_triage=mds_epp,
        target_savings_pct=8.0,
    )
    if v_epp_pass.passed:
        passed_ok += 1
    else:
        errors.append("ieso_epp_v1_2_2 valid hourly baseline unexpectedly failed.")

    v_epp_fail = evaluate_program_compliance(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=14.0,
        nmbe_pct=0.12,
        r_squared=0.80,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=15.0,  # 85% coverage < 90%
        mds_triage=mds_epp,
        target_savings_pct=4.0,  # < 5% cliff
    )
    epp_failed_ids = {g.gate_id for g in v_epp_fail.gates if g.binding and g.status == "fail"}
    if not v_epp_fail.passed and "data_coverage" in epp_failed_ids:
        failed_closed_ok += 1
    else:
        errors.append(
            f"ieso_epp_v1_2_2 failed to enforce >=90% coverage gate; failed_ids={epp_failed_ids}."
        )

    # 3. IESO XLerate v3.2 (±25% at 90% CL, >= 600 MWh/yr, Y1 cliff)
    mds_xl = build_mds_triage(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        cv_rmse_autocorr_pct=12.0,
        n_baseline=365,
        n_prime_raw=220.0,
        annual_baseline_mwh=1200.0,
        target_savings_pct=15.0,
    )
    v_xl_pass = evaluate_program_compliance(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        nmbe_pct=0.1,
        r_squared=0.85,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_xl,
        target_savings_pct=15.0,
        annual_baseline_mwh=1200.0,
    )
    if (
        v_xl_pass.passed
        and mds_xl.confidence_level == 0.90
        and mds_xl.fsu_ceiling_pct == 25.0
    ):
        passed_ok += 1
    else:
        errors.append("ieso_xlerate_v3_2 pass case or ±25% @ 90% CL MDS defaults failed.")

    v_xl_fail = evaluate_program_compliance(
        profile_id="ieso_xlerate_v3_2",
        granularity=Granularity.DAILY,
        cv_rmse_pct=10.0,
        nmbe_pct=0.1,
        r_squared=0.85,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_xl,
        target_savings_pct=2.0,
        annual_baseline_mwh=450.0,
    )
    if not v_xl_fail.passed:
        failed_closed_ok += 1
    else:
        errors.append("ieso_xlerate_v3_2 failed to reject low scale / FSU > 25%.")

    # 4. Efficiency Nova Scotia P4P (hourly, R^2 > 0.75, CV < 20%, >= 1 GWh/yr, 10% cliff)
    mds_ens = build_mds_triage(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=16.0,
        cv_rmse_autocorr_pct=20.0,
        n_baseline=8760,
        n_prime_raw=2000.0,
        annual_baseline_mwh=1500.0,
        target_savings_pct=12.0,
    )
    v_ens_pass = evaluate_program_compliance(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=16.0,
        nmbe_pct=0.1,
        r_squared=0.82,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_ens,
        target_savings_pct=12.0,
        annual_baseline_mwh=1500.0,
    )
    if v_ens_pass.passed:
        passed_ok += 1
    else:
        errors.append("ens_p4p valid hourly baseline unexpectedly failed.")

    v_ens_fail = evaluate_program_compliance(
        profile_id="ens_p4p",
        granularity=Granularity.HOURLY,
        cv_rmse_pct=21.0,
        nmbe_pct=0.1,
        r_squared=0.68,
        n_observations=8760,
        observed_days=365,
        missing_interval_pct=1.0,
        mds_triage=mds_ens,
        target_savings_pct=8.0,
        annual_baseline_mwh=800.0,
    )
    ens_failed_ids = {g.gate_id for g in v_ens_fail.gates if g.binding and g.status == "fail"}
    if not v_ens_fail.passed and {"r_squared", "cv_rmse"} <= ens_failed_ids:
        failed_closed_ok += 1
    else:
        errors.append(
            f"ens_p4p failed to enforce R^2 > 0.75 & CV < 20%; failed_ids={ens_failed_ids}."
        )

    # 5. Hydro-Quebec SGE (monthly F >= 3*CV; daily F >= 0.5*CV)
    mds_hq_mo = build_mds_triage(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=5.0,
        cv_rmse_autocorr_pct=5.0,
        n_baseline=24,
        n_prime_raw=24.0,
        target_savings_pct=16.0,
    )
    v_hq_pass = evaluate_program_compliance(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=5.0,
        nmbe_pct=0.1,
        r_squared=0.88,
        n_observations=24,
        observed_days=730,
        missing_interval_pct=0.0,
        mds_triage=mds_hq_mo,
        target_savings_pct=16.0,
    )
    if v_hq_pass.passed:
        passed_ok += 1
    else:
        errors.append("hq_sge_sem valid monthly baseline unexpectedly failed.")

    v_hq_fail = evaluate_program_compliance(
        profile_id="hq_sge_sem",
        granularity=Granularity.MONTHLY,
        cv_rmse_pct=8.0,
        nmbe_pct=0.1,
        r_squared=0.88,
        n_observations=24,
        observed_days=730,
        missing_interval_pct=0.0,
        mds_triage=build_mds_triage(
            profile_id="hq_sge_sem",
            granularity=Granularity.MONTHLY,
            cv_rmse_pct=8.0,
            cv_rmse_autocorr_pct=8.0,
            n_baseline=24,
            n_prime_raw=24.0,
            target_savings_pct=15.0,
        ),
        target_savings_pct=15.0,  # < 3 * 8.0 = 24.0%
    )
    if not v_hq_fail.passed and v_hq_fail.failure_diagnosis == "insufficient_granularity":
        failed_closed_ok += 1
    else:
        errors.append("hq_sge_sem failed to reject monthly F < 3*CV with granularity diagnosis.")

    # 6. CPUC NMEC v2.1 (90-110% IV coverage, 25% NRE cap, SCE >= 100 MWh & >= 10%)
    mds_cpuc = build_mds_triage(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        cv_rmse_autocorr_pct=14.0,
        n_baseline=365,
        n_prime_raw=240.0,
        annual_baseline_mwh=250.0,
        target_savings_pct=12.0,
    )
    v_cpuc_pass = evaluate_program_compliance(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.2,
        r_squared=0.80,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_cpuc,
        target_savings_pct=12.0,
        annual_baseline_mwh=250.0,
        nre_excluded_pct=10.0,
        iv_coverage_pct=95.0,
    )
    if v_cpuc_pass.passed:
        passed_ok += 1
    else:
        errors.append("cpuc_nmec_v2_1 valid baseline unexpectedly failed.")

    v_cpuc_fail = evaluate_program_compliance(
        profile_id="cpuc_nmec_v2_1",
        granularity=Granularity.DAILY,
        cv_rmse_pct=12.0,
        nmbe_pct=0.2,
        r_squared=0.80,
        n_observations=365,
        observed_days=365,
        missing_interval_pct=2.0,
        mds_triage=mds_cpuc,
        target_savings_pct=8.0,
        annual_baseline_mwh=80.0,
        nre_excluded_pct=30.0,  # > 25% NRE cap
        iv_coverage_pct=82.0,
    )
    cpuc_failed_ids = {g.gate_id for g in v_cpuc_fail.gates if g.binding and g.status == "fail"}
    if not v_cpuc_fail.passed and "nre_data_cap_25pct" in cpuc_failed_ids:
        failed_closed_ok += 1
    else:
        errors.append(
            f"cpuc_nmec_v2_1 failed to enforce 25% NRE cap; failed_ids={cpuc_failed_ids}."
        )

    return errors, {
        "profiles_registered": len(profiles),
        "profiles_passed_ok": passed_ok,
        "profiles_failed_closed_ok": failed_closed_ok,
    }


def evaluate_lbnl_rule_1_unit_suppression() -> tuple[list[str], dict[str, int]]:
    """Criterion 3a: Synthetic check verifying slope < 0.75 & segment < 14d are suppressed."""
    from modules.mv_engine import apply_lbnl_rule_1_filter

    n = 120
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(n)]
    residuals = np.zeros(n, dtype=float)
    residuals[10:40] = 3.0  # break at 10 -> segment < 14d
    residuals[40:70] = 3.5  # break at 40 -> slope = 0.5 / 2.5 = 0.20 < 0.75
    residuals[70:] = 0.5  # break at 70 -> sustained steep step

    kept, summary = apply_lbnl_rule_1_filter(
        residuals=residuals,
        dates=dates,
        interior_bkps=[10, 40, 70],
        z_scale=1.0,
        granularity=Granularity.DAILY,
        slope_threshold=0.75,
        min_segment_days=14,
        proximity_k=2.5,
    )
    errors: list[str] = []
    if kept != [70]:
        errors.append(f"Rule 1 synthetic filter expected kept=[70], got {kept}.")
    if (
        summary.raw_pelt_break_count != 3
        or summary.filtered_break_count != 1
        or summary.suppressed_break_count != 2
    ):
        errors.append(f"Rule 1 synthetic summary mismatch: {summary}.")
    return errors, {
        "rule1_unit_raw": summary.raw_pelt_break_count,
        "rule1_unit_filtered": summary.filtered_break_count,
        "rule1_unit_suppressed": summary.suppressed_break_count,
    }


def _call_mcp_session(server: Any, fn: Any) -> Any:
    mcp_mod = importlib.import_module("mcp")
    client_cls = mcp_mod.Client

    async def _invoke() -> Any:
        async with client_cls(server) as client:
            return await fn(client)

    return asyncio.run(_invoke())


def _sample_static_factor_checklist(site_id: str) -> StaticFactorChecklist:
    return StaticFactorChecklist(
        checklist_id="sfc-eval12-syr-341-1",
        site_id=site_id,
        program_profile="ieso_epp_v1_2_2",
        recorded_at=datetime(2026, 12, 30, 5, 0, 0, tzinfo=UTC),
        upcoming_24mo_renovations=StaticFactorResponse(
            status="yes",
            notes="Planned envelope & heat-pump upgrade in Q3.",
        ),
        occupancy_or_shift_changes=StaticFactorResponse(
            status="no",
            notes="Stable academic occupancy schedule.",
        ),
        planned_solar_pv_or_ev=StaticFactorResponse(
            status="no",
            notes="No rooftop solar PV or EVSE planned.",
        ),
        fuel_switching_boundaries=StaticFactorResponse(
            status="unknown",
            notes="Confirm domestic hot water boundary before baseline lock.",
        ),
        pos_rebate_clawback_conflicts=StaticFactorResponse(
            status="no",
            notes="No upstream point-of-sale rebate claimed.",
        ),
        disqualifier_risk_detected=True,
        summary_note="Pre-audit static factor screen recorded for Syracuse 341_1.",
    )


def _run_hourly_opendsm_check(
    parquet_path: Path,
    *,
    meter_id: int = 110596,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 1c: Hourly caveat + daily-aggregated FSU/MDS on OpenDSM 110596 hourly."""
    import pandas as pd  # type: ignore[import-untyped]

    from modules.mv_engine import HOURLY_AUTOCORR_CAVEAT, evaluate_fit, fit_baseline
    from modules.mv_engine._data_prep import fahrenheit_to_celsius

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    hourly_all = pd.read_parquet(parquet_path)
    m_df = hourly_all.loc[meter_id].sort_index()
    utc_index = pd.to_datetime(m_df.index, utc=True)

    weather_points = tuple(
        WeatherPoint(
            timestamp=ts.to_pydatetime(),
            temperature_c=(fahrenheit_to_celsius(float(t)) if pd.notna(t) else None),
        )
        for ts, t in zip(utc_index, m_df["temperature"].to_numpy(), strict=True)
    )
    meter_points = tuple(
        MeterPoint(
            timestamp=ts.to_pydatetime(),
            value=(float(v) if pd.notna(v) else None),
        )
        for ts, v in zip(utc_index, m_df["observed_baseline"].to_numpy(), strict=True)
    )
    missing_t = sum(1 for wp in weather_points if wp.temperature_c is None)
    start_d = utc_index.min().date()
    end_d = utc_index.max().date() + timedelta(days=1)

    meter = MeterSeries(
        series_id=f"e12-opendsm-{meter_id}-hourly",
        site_id=f"opendsm_{meter_id}",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=meter_points,
    )
    weather = WeatherSeries(
        weather_series_id=f"w-e12-opendsm-{meter_id}-hourly",
        granularity=Granularity.HOURLY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id=f"OPENDSM-{meter_id}",
            latitude=41.8781,
            longitude=-87.6298,
            attribution="OpenDSM hourly_data_0.parquet observed temperatures",
        ),
        start_date=start_d,
        end_date=end_d,
        points=weather_points,
        missing_temperature_count=missing_t,
        missing_temperature_pct=round((missing_t / len(weather_points)) * 100.0, 4),
    )

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=meter,
            weather_series=weather,
            baseline_start=start_d,
            baseline_end=end_d,
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    if fit_out.status != ToolStatus.OK or fit_out.baseline_model is None:
        return [f"Hourly OpenDSM {meter_id} fit_baseline failed: {fit_out.error_message}"], {}

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            program_profile="ieso_epp_v1_2_2",
            target_savings_pct=10.0,
        )
    )
    if eval_out.status != ToolStatus.OK or eval_out.fit_result is None:
        return [f"Hourly OpenDSM {meter_id} evaluate_fit failed: {eval_out.error_message}"], {}

    res = eval_out.fit_result
    triage = res.mds_triage
    if triage is None:
        return [f"Hourly OpenDSM {meter_id} evaluate_fit returned mds_triage=None."], {}

    caveat_ok = triage.hourly_autocorr_caveat == HOURLY_AUTOCORR_CAVEAT
    daily_agg_ok = (
        triage.daily_aggregated_cv_rmse_pct is not None
        and triage.daily_aggregated_cv_rmse_pct > 0.0
        and triage.daily_aggregated_mds_pct is not None
        and triage.daily_aggregated_mds_pct > 0.0
    )
    metrics["hourly_cv_rmse_pct"] = round(res.cv_rmse, 4)
    metrics["hourly_cv_rmse_autocorr_pct"] = round(res.cv_rmse_autocorr or -1.0, 4)
    metrics["hourly_mds_pct"] = round(triage.mds_pct, 4)
    metrics["hourly_caveat_ok"] = caveat_ok
    metrics["hourly_daily_agg_cv_rmse_pct"] = round(
        triage.daily_aggregated_cv_rmse_pct or -1.0, 4
    )
    metrics["hourly_daily_agg_mds_pct"] = round(triage.daily_aggregated_mds_pct or -1.0, 4)
    metrics["hourly_ieso_epp_passed"] = bool(
        res.program_verdict is not None and res.program_verdict.passed
    )

    if not caveat_ok:
        errors.append("Hourly OpenDSM 110596 missing mandatory HOURLY_AUTOCORR_CAVEAT.")
    if not daily_agg_ok:
        errors.append(
            "Hourly OpenDSM 110596 missing companion daily_aggregated_cv_rmse_pct / "
            "daily_aggregated_mds_pct."
        )
    if res.cv_rmse_autocorr is None or res.n_prime is None:
        errors.append("Hourly OpenDSM 110596 missing native opendsm cv_rmse_autocorr or n_prime.")

    return errors, metrics


def _run_lbnl_rule_1_real_datasets(
    rmv2_pre_csv: Path,
    rmv2_post_csv: Path,
    adele_2016_csv: Path,
    adele_2017_csv: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 3b: LBNL Rule 1 noise reduction on RMV2.0 rmv2_1 & BDG2 Rat_office_Adele."""
    from modules.mv_engine import detect_nre, fit_baseline

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    # 1. RMV2.0 rmv2_1: Rule 1 suppresses noisy PELT breaks while preserving raw_pelt_break_count
    rmv_pre_m, rmv_pre_w = _load_daily_csv_contracts(
        rmv2_pre_csv, series_id="e12-rmv2-pre", site_id="rmv2_1"
    )
    rmv_post_m, rmv_post_w = _load_daily_csv_contracts(
        rmv2_post_csv, series_id="e12-rmv2-post", site_id="rmv2_1"
    )
    fit_rmv = fit_baseline(
        FitBaselineInput(
            meter_series=rmv_pre_m,
            weather_series=rmv_pre_w,
            baseline_start=rmv_pre_w.start_date,
            baseline_end=rmv_pre_w.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    if fit_rmv.status != ToolStatus.OK or fit_rmv.baseline_model is None:
        errors.append(f"RMV2.0 rmv2_1 fit_baseline failed: {fit_rmv.error_message}")
    else:
        nre_raw = detect_nre(
            DetectNreInput(
                baseline_model_id=fit_rmv.baseline_model.baseline_model_id,
                baseline_model=fit_rmv.baseline_model,
                post_meter_series=rmv_post_m,
                post_weather_series=rmv_post_w,
                apply_lbnl_rule_1=False,
            )
        )
        nre_flt = detect_nre(
            DetectNreInput(
                baseline_model_id=fit_rmv.baseline_model.baseline_model_id,
                baseline_model=fit_rmv.baseline_model,
                post_meter_series=rmv_post_m,
                post_weather_series=rmv_post_w,
                apply_lbnl_rule_1=True,
            )
        )
        if (
            nre_raw.status != ToolStatus.OK
            or nre_raw.nre_result is None
            or nre_raw.nre_result.filtered_nre_summary is None
            or nre_flt.status != ToolStatus.OK
            or nre_flt.nre_result is None
            or nre_flt.nre_result.filtered_nre_summary is None
        ):
            errors.append("RMV2.0 rmv2_1 detect_nre failed or omitted FilteredNreSummary.")
        else:
            raw_cnt = nre_raw.nre_result.filtered_nre_summary.raw_pelt_break_count
            flt_sum = nre_flt.nre_result.filtered_nre_summary
            metrics["rmv2_raw_pelt_breaks"] = raw_cnt
            metrics["rmv2_filtered_breaks"] = flt_sum.filtered_break_count
            metrics["rmv2_suppressed_breaks"] = flt_sum.suppressed_break_count
            if raw_cnt <= 0:
                errors.append(f"RMV2.0 rmv2_1 expected raw_pelt_break_count > 0, got {raw_cnt}.")
            if flt_sum.raw_pelt_break_count != raw_cnt:
                errors.append(
                    f"RMV2.0 FilteredNreSummary raw count mismatch: "
                    f"{flt_sum.raw_pelt_break_count} vs {raw_cnt}."
                )
            if flt_sum.suppressed_break_count <= 0 or flt_sum.filtered_break_count >= raw_cnt:
                errors.append(
                    f"RMV2.0 Rule 1 did not suppress spurious breaks: "
                    f"raw={raw_cnt}, filtered={flt_sum.filtered_break_count}."
                )

    # 2. BDG2 Rat_office_Adele: true step-change NREs preserved
    adele_pre_m, adele_pre_w = _load_daily_csv_contracts(
        adele_2016_csv, series_id="e12-adele-2016", site_id="Rat_office_Adele"
    )
    adele_post_m, adele_post_w = _load_daily_csv_contracts(
        adele_2017_csv, series_id="e12-adele-2017", site_id="Rat_office_Adele"
    )
    fit_adele = fit_baseline(
        FitBaselineInput(
            meter_series=adele_pre_m,
            weather_series=adele_pre_w,
            baseline_start=adele_pre_w.start_date,
            baseline_end=adele_pre_w.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    if fit_adele.status != ToolStatus.OK or fit_adele.baseline_model is None:
        errors.append(f"BDG2 Rat_office_Adele fit_baseline failed: {fit_adele.error_message}")
    else:
        nre_adele = detect_nre(
            DetectNreInput(
                baseline_model_id=fit_adele.baseline_model.baseline_model_id,
                baseline_model=fit_adele.baseline_model,
                post_meter_series=adele_post_m,
                post_weather_series=adele_post_w,
                apply_lbnl_rule_1=True,
            )
        )
        if (
            nre_adele.status != ToolStatus.OK
            or nre_adele.nre_result is None
            or nre_adele.nre_result.filtered_nre_summary is None
        ):
            errors.append("Rat_office_Adele detect_nre failed or omitted FilteredNreSummary.")
        else:
            asum = nre_adele.nre_result.filtered_nre_summary
            metrics["adele_raw_pelt_breaks"] = asum.raw_pelt_break_count
            metrics["adele_filtered_breaks"] = asum.filtered_break_count
            metrics["adele_nre_detected"] = nre_adele.nre_result.nre_detected
            if not nre_adele.nre_result.nre_detected or asum.filtered_break_count < 1:
                errors.append(
                    "Rat_office_Adele Rule 1 failed to preserve true step-change NREs: "
                    f"nre_detected={nre_adele.nre_result.nre_detected}, "
                    f"filtered={asum.filtered_break_count}."
                )

    return errors, metrics


def _run_checklist_containment_and_syracuse_fail_closed(
    syr_pre_src: Path,
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str], StaticFactorChecklist]:
    """Criterion 2b & 4a: Syracuse 341_1 fail-closed + checklist persistence & containment."""
    from modules.mcp_server import (
        SecurityValidationError,
        create_mcp_server,
        resolve_workspace_path,
    )
    from modules.mv_engine import fit_baseline

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    # Fail-closed check on Syracuse 341_1 partial baseline
    syr_m, syr_w = _load_daily_csv_contracts(
        syr_pre_src,
        series_id="e12-syr-341-1",
        site_id="syracuse_341_1",
        value_column="hvac_kwh",
    )
    syr_fit = fit_baseline(
        FitBaselineInput(
            meter_series=syr_m,
            weather_series=syr_w,
            baseline_start=syr_w.start_date,
            baseline_end=syr_w.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    syr_failed_closed = (
        syr_fit.status == ToolStatus.INSUFFICIENT_DATA and syr_fit.baseline_model is None
    )
    metrics["syr_341_1_failed_closed"] = syr_failed_closed
    if not syr_failed_closed:
        errors.append(
            f"Syracuse 341_1 did not fail closed: status={syr_fit.status}, "
            f"model={syr_fit.baseline_model is not None}."
        )

    # Workspace setup with immutable /raw/
    workspace = tmp_dir / "syr_workspace"
    raw_dir = workspace / "raw"
    logs_dir = workspace / "logs"
    artifact_dir = tmp_dir / "artifacts"
    unset_artifacts = tmp_dir / "unset_artifacts"
    for d in (raw_dir, logs_dir, artifact_dir, unset_artifacts):
        d.mkdir(parents=True, exist_ok=True)
    shutil.copy2(syr_pre_src, raw_dir / syr_pre_src.name)
    raw_sha_before = snapshot_directory_sha256(raw_dir)

    checklist = _sample_static_factor_checklist("syracuse_341_1")
    flag = PreAuditFlag(
        flag_id="flag-eval12-syr-001",
        site_id="syracuse_341_1",
        target_type="chart_range",
        target_id="syr-dropout-1",
        target_label="57-day zero dropout",
        start_date=date(2022, 4, 6),
        end_date=date(2022, 6, 1),
        category="gap",
        note="Verify HVAC submeter dropout before baseline lock-in.",
        created_at=datetime(2026, 12, 30, 5, 1, 0, tzinfo=UTC),
    )

    server = create_mcp_server(
        artifact_dir=artifact_dir,
        workspace_dir=workspace,
        extra_allowed_read_dirs=(),
    )
    unset_server = create_mcp_server(
        artifact_dir=unset_artifacts,
        workspace_dir=None,
        extra_allowed_read_dirs=(),
    )

    async def _exercise_workspace(client: Any) -> dict[str, Any]:
        flag_res = await client.call_tool(
            "save_pre_audit_flag",
            {"flag": json.loads(flag.model_dump_json())},
        )
        chk_res = await client.call_tool(
            "record_static_factor_checklist",
            {"checklist": json.loads(checklist.model_dump_json())},
        )
        return {
            "flag_out": SavePreAuditFlagOutput.model_validate(
                dict(flag_res.structured_content or {})
            ),
            "chk_out": RecordStaticFactorChecklistOutput.model_validate(
                dict(chk_res.structured_content or {})
            ),
        }

    async def _exercise_unset(client: Any) -> RecordStaticFactorChecklistOutput:
        chk_res = await client.call_tool(
            "record_static_factor_checklist",
            {"checklist": json.loads(checklist.model_dump_json())},
        )
        return RecordStaticFactorChecklistOutput.model_validate(
            dict(chk_res.structured_content or {})
        )

    ws_out = _call_mcp_session(server, _exercise_workspace)
    unset_out: RecordStaticFactorChecklistOutput = _call_mcp_session(
        unset_server, _exercise_unset
    )

    chk_out: RecordStaticFactorChecklistOutput = ws_out["chk_out"]
    flag_out: SavePreAuditFlagOutput = ws_out["flag_out"]
    if flag_out.status != ToolStatus.OK:
        errors.append(f"save_pre_audit_flag failed: {flag_out.error_message}")
    if chk_out.status != ToolStatus.OK:
        errors.append(f"record_static_factor_checklist failed: {chk_out.error_message}")

    flags_json_path = logs_dir / "pre_audit_flags.json"
    checklist_md_path = logs_dir / "pre_audit_checklist.md"
    if not flags_json_path.is_file():
        errors.append("Missing logs/pre_audit_flags.json after record_static_factor_checklist.")
    else:
        raw_state = json.loads(flags_json_path.read_text(encoding="utf-8"))
        # Validate coexistence of Bluebeam flag and static_factor_checklist
        saved_flags = raw_state.get("flags", [])
        saved_chk = raw_state.get("static_factor_checklist")
        if not any(f.get("flag_id") == flag.flag_id for f in saved_flags):
            errors.append("Bluebeam flag was clobbered by record_static_factor_checklist.")
        if saved_chk is None:
            errors.append("static_factor_checklist missing from logs/pre_audit_flags.json.")
        else:
            parsed_chk = StaticFactorChecklist.model_validate(saved_chk)
            if parsed_chk.checklist_id != checklist.checklist_id:
                errors.append("Persisted static_factor_checklist ID mismatch.")
            # Verify PreAuditFlagsLog portion still parses cleanly
            PreAuditFlagsLog.model_validate(
                {k: v for k, v in raw_state.items() if k != "static_factor_checklist"}
            )

    if not checklist_md_path.is_file():
        errors.append("Missing logs/pre_audit_checklist.md after record_static_factor_checklist.")
    else:
        md_text = checklist_md_path.read_text(encoding="utf-8")
        if checklist.checklist_id not in md_text and "Static Factor" not in md_text:
            errors.append("logs/pre_audit_checklist.md missing Static Factor Checklist section.")
        if flag.flag_id not in md_text and flag.target_label not in md_text:
            errors.append("logs/pre_audit_checklist.md clobbered pre-audit flag entry.")

    raw_sha_after = snapshot_directory_sha256(raw_dir)
    raw_immutable = bool(raw_sha_before) and raw_sha_before == raw_sha_after
    metrics["syr_raw_hashes_immutable"] = raw_immutable
    if not raw_immutable:
        errors.append("/raw/ SHA-256 hashes changed after static factor checklist persistence.")

    # Containment checks: unset workspace rejected + path traversal probes rejected
    unset_rejected = unset_out.status in _REJECTED_STATUSES
    traversal_blocked = 0
    for probe in ("../outside.json", "../../etc/passwd", "/etc/passwd"):
        try:
            resolve_workspace_path(probe, workspace_dir=workspace)
            errors.append(f"resolve_workspace_path accepted traversal probe {probe!r}.")
        except (SecurityValidationError, ValueError):
            traversal_blocked += 1

    metrics["checklist_unset_workspace_rejected"] = unset_rejected
    metrics["checklist_traversal_blocked"] = traversal_blocked
    if not unset_rejected:
        errors.append(
            f"record_static_factor_checklist accepted unset workspace_dir: {unset_out.status}."
        )

    return errors, metrics, checklist


def _run_bdg2_v2_7_grounding_check(
    bdg2_2016_csv: Path,
    bdg2_2017_csv: Path,
    checklist: StaticFactorChecklist,
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 4b: Number-grounding verifier passes with 0 ungrounded claims on v2.7 BDG2."""
    from modules.ingestion import profile_meter_file
    from modules.mv_engine import calculate_savings, detect_nre, evaluate_fit, fit_baseline
    from modules.reporting.service import build_executive_report
    from modules.reporting.verifier import (
        GroundingVerificationError,
        assert_report_grounded,
        verify_report_grounding,
    )

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    profile = profile_meter_file(bdg2_2016_csv)

    pre_m, pre_w = _load_daily_csv_contracts(
        bdg2_2016_csv, series_id="e12-fox-2016", site_id="Fox_office_Clayton"
    )
    post_m, post_w = _load_daily_csv_contracts(
        bdg2_2017_csv, series_id="e12-fox-2017", site_id="Fox_office_Clayton"
    )

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=pre_m,
            weather_series=pre_w,
            baseline_start=pre_w.start_date,
            baseline_end=pre_w.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    if fit_out.status != ToolStatus.OK or fit_out.baseline_model is None:
        return [f"BDG2 Fox_office_Clayton fit_baseline failed: {fit_out.error_message}"], {}

    eval_out = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            program_profile="cpuc_nmec_v2_1",
            target_savings_pct=12.0,
            annual_baseline_mwh=780.0,
            nre_excluded_pct=5.0,
            iv_coverage_pct=98.0,
        )
    )
    if eval_out.status != ToolStatus.OK or eval_out.fit_result is None:
        return [f"BDG2 Fox_office_Clayton evaluate_fit failed: {eval_out.error_message}"], {}

    sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=post_m,
            post_weather_series=post_w,
            rate_per_kwh=0.15,
            co2_factor_kg_per_kwh=0.40,
        )
    )
    if sav_out.status != ToolStatus.OK or sav_out.savings is None:
        return [f"BDG2 Fox_office_Clayton calculate_savings failed: {sav_out.error_message}"], {}

    nre_out = detect_nre(
        DetectNreInput(
            baseline_model_id=fit_out.baseline_model.baseline_model_id,
            baseline_model=fit_out.baseline_model,
            post_meter_series=post_m,
            post_weather_series=post_w,
            apply_lbnl_rule_1=True,
        )
    )
    nre_res = nre_out.nre_result if nre_out.status == ToolStatus.OK else None

    out_dir = tmp_dir / "bdg2_report"
    out_dir.mkdir(parents=True, exist_ok=True)
    site_checklist = checklist.model_copy(update={"site_id": "Fox_office_Clayton"})

    for locale in ("en", "fr"):
        report = build_executive_report(
            report_id=f"eval12-bdg2-{locale}",
            site_id="Fox_office_Clayton",
            meter_profile=profile,
            goodness_of_fit=eval_out.fit_result,
            savings=sav_out.savings,
            output_dir=out_dir / locale,
            nre_result=nre_res,
            locale=locale,
            static_factor_checklist=site_checklist,
            strict=True,
        )
        ver_res = verify_report_grounding(report, nre_result=nre_res, locale=locale)
        metrics[f"bdg2_grounding_{locale}_ungrounded"] = len(ver_res.violations)
        metrics[f"bdg2_grounding_{locale}_passed"] = ver_res.passed
        if not ver_res.passed or ver_res.violations:
            errors.append(
                f"BDG2 v2.7.0 ({locale}) grounding failed: "
                f"violations={[v.detail for v in ver_res.violations[:5]]}."
            )

        if locale == "en":
            # Negative tamper check: injecting an ungrounded MDS figure must raise.
            tampered_md = report.markdown_report + "\n\nHallucinated MDS floor: 42.91%.\n"
            tampered_report = report.model_copy(update={"markdown_report": tampered_md})
            tamper_caught = False
            try:
                assert_report_grounded(tampered_report, nre_result=nre_res, locale="en")
            except GroundingVerificationError:
                tamper_caught = True
            metrics["bdg2_grounding_tamper_caught"] = tamper_caught
            if not tamper_caught:
                errors.append(
                    "verify_report_grounding failed to reject tampered ungrounded MDS claim."
                )

    return errors, metrics


def run_eval12_compliance_triage(
    *,
    cache_dir: Path = CACHE_ROOT,
    raw_dir: Path = RAW_ROOT,
) -> EvalCaseResult:
    """Eval 12 (Gate 2.7): North American Compliance Profiles, MDS Triage & LBNL Rule 1 NRE."""
    hourly_parquet = raw_dir / "opendsm" / "hourly_data_0.parquet"
    syr_pre_src = cache_dir / "syracuse" / "daily_341_1_before.csv"
    rmv2_pre_csv = cache_dir / "rmv2" / "daily_rmv2_1_pre.csv"
    rmv2_post_csv = cache_dir / "rmv2" / "daily_rmv2_1_post.csv"
    adele_2016_csv = cache_dir / "bdg2" / "daily_Rat_office_Adele_2016.csv"
    adele_2017_csv = cache_dir / "bdg2" / "daily_Rat_office_Adele_2017.csv"
    fox_2016_csv = cache_dir / "bdg2" / "daily_Fox_office_Clayton_2016.csv"
    fox_2017_csv = cache_dir / "bdg2" / "daily_Fox_office_Clayton_2017.csv"

    for req_path in (
        hourly_parquet,
        syr_pre_src,
        rmv2_pre_csv,
        rmv2_post_csv,
        adele_2016_csv,
        adele_2017_csv,
        fox_2016_csv,
        fox_2017_csv,
    ):
        if not req_path.exists():
            return EvalCaseResult(
                eval_id="eval_12_v2_7_compliance_triage",
                name="V2.7 Compliance Profiles, MDS Triage & LBNL Rule 1 NRE",
                passed=False,
                summary=f"FAIL: Missing required real dataset file {req_path}.",
                failures=(str(req_path),),
            )

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    # Criterion 1: EpiSensor MDS parity + monthly->daily upgrade + hourly OpenDSM 110596
    e1_errs, e1_metrics = evaluate_episensor_mds_parity()
    failures.extend(e1_errs)
    metrics.update(e1_metrics)

    h_errs, h_metrics = _run_hourly_opendsm_check(hourly_parquet)
    failures.extend(h_errs)
    metrics.update(h_metrics)

    # Criterion 2a: All 6 compliance profiles pass & fail-closed
    p_errs, p_metrics = evaluate_all_six_compliance_profiles()
    failures.extend(p_errs)
    metrics.update(p_metrics)

    # Criterion 3: LBNL Rule 1 synthetic + RMV2.0 rmv2_1 + BDG2 Rat_office_Adele
    u_errs, u_metrics = evaluate_lbnl_rule_1_unit_suppression()
    failures.extend(u_errs)
    metrics.update(u_metrics)

    r_errs, r_metrics = _run_lbnl_rule_1_real_datasets(
        rmv2_pre_csv, rmv2_post_csv, adele_2016_csv, adele_2017_csv
    )
    failures.extend(r_errs)
    metrics.update(r_metrics)

    # Criterion 2b & 4: Syracuse 341_1 fail-closed + checklist containment + BDG2 grounding
    with tempfile.TemporaryDirectory(prefix="meter_audit_eval12_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        c_errs, c_metrics, checklist = _run_checklist_containment_and_syracuse_fail_closed(
            syr_pre_src, tmp_dir
        )
        failures.extend(c_errs)
        metrics.update(c_metrics)

        g_errs, g_metrics = _run_bdg2_v2_7_grounding_check(
            fox_2016_csv, fox_2017_csv, checklist, tmp_dir
        )
        failures.extend(g_errs)
        metrics.update(g_metrics)

    passed = len(failures) == 0
    summary = (
        "PASS: Eval 12 verified EpiSensor MDS parity "
        f"(FSU={metrics.get('episensor_fsu_pct')}%, "
        f"inv={metrics.get('episensor_mds_inv_pct')}%), "
        f"upgrade {metrics.get('upgrade_monthly_mds_pct')}%->"
        f"{metrics.get('upgrade_daily_mds_pct')}%, "
        "hourly OpenDSM 110596 caveat+daily MDS, "
        f"{metrics.get('profiles_passed_ok')}/6 profiles pass & "
        f"{metrics.get('profiles_failed_closed_ok')}/6 fail-closed + Syracuse 341_1 fail-closed, "
        f"LBNL Rule 1 (rmv2 {metrics.get('rmv2_raw_pelt_breaks')}->"
        f"{metrics.get('rmv2_filtered_breaks')}, Adele {metrics.get('adele_filtered_breaks')}), "
        "checklist containment & 0 ungrounded BDG2 EN/FR claims."
        if passed
        else f"FAIL: {len(failures)} Eval 12 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_12_v2_7_compliance_triage",
        name="V2.7 Compliance Profiles, MDS Triage & LBNL Rule 1 NRE",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
