"""Declarative North American M&V 2.0 Program Compliance Profiles (Gate 2.7).

Implements fail-closed policy evaluation across six versioned 2025-2027 North American
program presets without adding any custom regression math outside ``opendsm``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from contracts import (
    ComplianceFailureDiagnosis,
    ComplianceGateResult,
    Granularity,
    MdsTriageResult,
    ProgramComplianceVerdict,
    ProgramProfileId,
)
from modules.mv_engine.mds import compute_annex_b_fsu


@dataclass(frozen=True)
class ProgramProfileSpec:
    """Declarative metadata for a versioned North American M&V compliance preset."""

    profile_id: ProgramProfileId
    profile_name: str
    vintage: str
    allowed_granularities: tuple[Granularity, ...]
    min_baseline_months: int
    max_baseline_months: int | None
    confidence_level: float
    fsu_ceiling_pct: float
    program_cliff_pct: float | None
    min_facility_mwh_per_year: float | None


PROGRAM_PROFILES: Final[dict[ProgramProfileId, ProgramProfileSpec]] = {
    "ashrae_14_2023": ProgramProfileSpec(
        profile_id="ashrae_14_2023",
        profile_name="ASHRAE Guideline 14-2023",
        vintage="2023 (2024 Errata)",
        allowed_granularities=(Granularity.MONTHLY, Granularity.DAILY, Granularity.HOURLY),
        min_baseline_months=12,
        max_baseline_months=60,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        program_cliff_pct=None,
        min_facility_mwh_per_year=None,
    ),
    "ieso_epp_v1_2_2": ProgramProfileSpec(
        profile_id="ieso_epp_v1_2_2",
        profile_name="Ontario IESO Energy Performance Program (EPP)",
        vintage="Technical Guide v1.2.2",
        allowed_granularities=(Granularity.HOURLY,),
        min_baseline_months=12,
        max_baseline_months=None,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        program_cliff_pct=5.0,
        min_facility_mwh_per_year=None,
    ),
    "ieso_xlerate_v3_2": ProgramProfileSpec(
        profile_id="ieso_xlerate_v3_2",
        profile_name="Ontario IESO XLerate",
        vintage="Program Requirements v3.2",
        allowed_granularities=(Granularity.MONTHLY, Granularity.DAILY, Granularity.HOURLY),
        min_baseline_months=12,
        max_baseline_months=None,
        confidence_level=0.90,
        fsu_ceiling_pct=25.0,
        program_cliff_pct=50.0,
        min_facility_mwh_per_year=600.0,
    ),
    "ens_p4p": ProgramProfileSpec(
        profile_id="ens_p4p",
        profile_name="Efficiency Nova Scotia Pay-for-Performance (P4P)",
        vintage="2025-2027 P4P",
        allowed_granularities=(Granularity.HOURLY,),
        min_baseline_months=12,
        max_baseline_months=None,
        confidence_level=0.68,
        fsu_ceiling_pct=50.0,
        program_cliff_pct=10.0,
        min_facility_mwh_per_year=1000.0,
    ),
    "hq_sge_sem": ProgramProfileSpec(
        profile_id="hq_sge_sem",
        profile_name="Hydro-Quebec SGE (SEM)",
        vintage="Guide technique M&V SGE",
        allowed_granularities=(Granularity.MONTHLY, Granularity.DAILY, Granularity.HOURLY),
        min_baseline_months=12,
        max_baseline_months=None,
        confidence_level=0.90,
        fsu_ceiling_pct=25.0,
        program_cliff_pct=None,
        min_facility_mwh_per_year=None,
    ),
    "cpuc_nmec_v2_1": ProgramProfileSpec(
        profile_id="cpuc_nmec_v2_1",
        profile_name="California CPUC Site-Level NMEC",
        vintage="Rulebook v2.1 / SCE",
        allowed_granularities=(Granularity.MONTHLY, Granularity.DAILY, Granularity.HOURLY),
        min_baseline_months=12,
        max_baseline_months=None,
        confidence_level=0.90,
        fsu_ceiling_pct=50.0,
        program_cliff_pct=10.0,
        min_facility_mwh_per_year=100.0,
    ),
}


def get_program_profile(profile_id: ProgramProfileId) -> ProgramProfileSpec:
    """Return the declarative specification for ``profile_id``."""
    return PROGRAM_PROFILES[profile_id]


def list_program_profiles() -> tuple[ProgramProfileSpec, ...]:
    """Return all supported North American compliance profiles in canonical order."""
    return tuple(PROGRAM_PROFILES.values())


def _estimate_baseline_months(
    *,
    granularity: Granularity,
    n_observations: int,
    observed_days: int,
) -> float:
    if granularity == Granularity.MONTHLY:
        return float(n_observations)
    if observed_days > 0:
        return float(observed_days) / (365.25 / 12.0)
    if granularity == Granularity.DAILY:
        return float(n_observations) / (365.25 / 12.0)
    return float(n_observations) / (8760.0 / 12.0)


def _baseline_length_gate(
    *,
    spec: ProgramProfileSpec,
    granularity: Granularity,
    n_observations: int,
    observed_days: int,
    advised_min_months: int | None = None,
) -> ComplianceGateResult:
    est_months = _estimate_baseline_months(
        granularity=granularity,
        n_observations=n_observations,
        observed_days=observed_days,
    )
    if granularity == Granularity.MONTHLY:
        meets_min = n_observations >= spec.min_baseline_months
    else:
        # Standard CalTRACK 12-month floor is 329 valid days (~90% of 365 days).
        min_days = 329 if spec.min_baseline_months == 12 else int(spec.min_baseline_months * 30.4)
        meets_min = observed_days >= min_days

    meets_max = (
        spec.max_baseline_months is None
        or est_months <= float(spec.max_baseline_months) + 0.5
    )
    passed = meets_min and meets_max

    bounds_desc = (
        f"{spec.min_baseline_months}-{spec.max_baseline_months} months"
        if spec.max_baseline_months is not None
        else f">= {spec.min_baseline_months} months"
    )
    advisory_note = ""
    if passed and advised_min_months is not None and est_months < float(advised_min_months):
        advisory_note = f" (advisory: {advised_min_months}+ months recommended)."
    detail = (
        f"Baseline span ~{est_months:.1f} months ({observed_days} observed day(s), "
        f"n={n_observations}) vs. required {bounds_desc}{advisory_note}"
    )
    return ComplianceGateResult(
        gate_id="baseline_length",
        label="Baseline Length",
        binding=True,
        status="pass" if passed else "fail",
        observed_value=round(est_months, 2),
        threshold_value=float(spec.min_baseline_months),
        unit="months",
        detail=detail,
    )


def _granularity_gate(spec: ProgramProfileSpec, granularity: Granularity) -> ComplianceGateResult:
    allowed = granularity in spec.allowed_granularities
    allowed_str = ", ".join(g.value for g in spec.allowed_granularities)
    return ComplianceGateResult(
        gate_id="granularity",
        label="Data Granularity",
        binding=True,
        status="pass" if allowed else "fail",
        observed_value=None,
        threshold_value=None,
        unit=None,
        detail=(
            f"Model granularity '{granularity.value}' is "
            f"{'permitted' if allowed else 'not permitted'} under {spec.profile_name} "
            f"(allowed: {allowed_str})."
        ),
    )


def _fsu_gate(
    *,
    gate_id: str,
    label: str,
    mds_triage: MdsTriageResult,
    target_savings_pct: float | None,
    strict_less: bool = False,
) -> ComplianceGateResult:
    if target_savings_pct is None or target_savings_pct <= 0.0:
        return ComplianceGateResult(
            gate_id=gate_id,
            label=label,
            binding=False,
            status="informational",
            observed_value=round(mds_triage.mds_pct, 4),
            threshold_value=mds_triage.fsu_ceiling_pct,
            unit="percent",
            detail=(
                f"No target_savings_pct supplied; minimum detectable savings floor is "
                f"{mds_triage.mds_pct:.2f}% to keep FSU <= {mds_triage.fsu_ceiling_pct:.1f}% "
                f"at {mds_triage.confidence_level * 100:.0f}% CL."
            ),
        )

    fsu_pct, _ = compute_annex_b_fsu(
        mds_triage.cv_rmse_pct,
        target_savings_pct,
        n_baseline=mds_triage.n_baseline,
        m_reporting=mds_triage.m_reporting,
        num_model_params=mds_triage.num_model_params,
        confidence_level=mds_triage.confidence_level,
        n_prime_effective=mds_triage.n_prime_effective,
    )
    passed = (
        fsu_pct < mds_triage.fsu_ceiling_pct
        if strict_less
        else fsu_pct <= mds_triage.fsu_ceiling_pct
    )
    op = "<" if strict_less else "<="
    return ComplianceGateResult(
        gate_id=gate_id,
        label=label,
        binding=True,
        status="pass" if passed else "fail",
        observed_value=round(fsu_pct, 4),
        threshold_value=mds_triage.fsu_ceiling_pct,
        unit="percent",
        detail=(
            f"Projected FSU at {target_savings_pct:.2f}% target savings is {fsu_pct:.2f}% "
            f"at {mds_triage.confidence_level * 100:.0f}% CL "
            f"(required {op} {mds_triage.fsu_ceiling_pct:.1f}%; "
            f"MDS floor {mds_triage.mds_pct:.2f}%)."
        ),
    )


def _diagnose_failure(
    *,
    passed: bool,
    gates: list[ComplianceGateResult],
    granularity: Granularity,
    cv_rmse_pct: float,
    r_squared: float,
    mds_triage: MdsTriageResult,
    has_net_export_solar: bool,
) -> tuple[ComplianceFailureDiagnosis, tuple[str, ...]]:
    if passed:
        return "none", ()

    failed_ids = {g.gate_id for g in gates if g.binding and g.status != "pass"}
    causes: list[ComplianceFailureDiagnosis] = []
    guidance: list[str] = []

    if has_net_export_solar:
        causes.append("net_export_solar")
        guidance.append(
            "Behind-the-meter solar PV / net-export detected: non-solar weather-only opendsm "
            "models cannot represent PV generation. Submeter solar generation separately or "
            "isolate gross building load before M&V modeling."
        )

    granularity_failed = "granularity" in failed_ids
    monthly_upgrade_helps = (
        granularity == Granularity.MONTHLY
        and mds_triage.upgrade_to_daily_mds_pct is not None
        and any(
            gid in failed_ids
            for gid in ("fsu_ceiling", "fsu_90cl_25pct", "fsu_required", "hq_cv_ratio")
        )
        and mds_triage.upgrade_to_daily_mds_pct < mds_triage.mds_pct
    )
    if granularity_failed or monthly_upgrade_helps:
        causes.append("insufficient_granularity")
        if granularity_failed:
            guidance.append(
                f"Upgrade utility data from '{granularity.value}' to hourly or 15-minute AMI "
                "interval data to meet program granularity requirements."
            )
        if monthly_upgrade_helps and mds_triage.upgrade_to_daily_mds_pct is not None:
            guidance.append(
                f"Monthly billing MDS floor ({mds_triage.mds_pct:.2f}%) is projected to drop to "
                f"~{mds_triage.upgrade_to_daily_mds_pct:.2f}% (at rho=0.5) by upgrading to daily "
                "interval meter data."
            )

    if any(gid in failed_ids for gid in ("cv_rmse", "r_squared", "nmbe", "nmbe_2024_errata")):
        causes.append("non_weather_load")
        if r_squared < 0.50 or cv_rmse_pct > 25.0:
            guidance.append(
                "Weather-only baseline shows weak explanatory power or high scatter "
                f"(CV(RMSE)={cv_rmse_pct:.2f}%, R^2={r_squared:.4f}), indicating non-weather "
                "process/occupancy loads. Route to IPMVP Option B retrofit isolation (submetering "
                "affected equipment) or collect daily operational/production variables."
            )
        else:
            guidance.append(
                "Baseline fit metrics exceed program thresholds. Inspect meter data for unmodeled "
                "schedule shifts, outliers, or consider IPMVP Option B retrofit isolation."
            )

    if any(
        gid in failed_ids
        for gid in (
            "baseline_length",
            "data_coverage",
            "excluded_data_cap",
            "iv_coverage",
            "nre_data_cap_25pct",
        )
    ):
        causes.append("data_coverage")
        guidance.append(
            "Data coverage, baseline duration, independent-variable range (90%-110%), or NRE "
            "exclusion limits failed. Acquire missing pre-retrofit intervals or document NRE "
            "scope before program enrollment."
        )

    if (
        any(
            gid in failed_ids
            for gid in (
                "savings_cliff_5pct",
                "savings_cliff_10pct",
                "sce_savings_cliff_10pct",
                "min_facility_scale_600mwh",
                "min_facility_scale_1gwh",
                "sce_min_scale_100mwh",
                "fsu_ceiling",
                "fsu_90cl_25pct",
                "fsu_required",
                "hq_cv_ratio",
            )
        )
        and not monthly_upgrade_helps
    ):
        causes.append("scale_or_cliff")
        guidance.append(
            "Expected savings or annual facility scale does not clear the program's MDS floor, "
            "minimum MWh/yr eligibility, or payout cliff. Evaluate IPMVP Option B isolation or "
            "bundle additional ECMs to increase project savings."
        )

    unique_causes = list(dict.fromkeys(causes))
    if not unique_causes:
        diagnosis: ComplianceFailureDiagnosis = "multiple"
    elif len(unique_causes) == 1:
        diagnosis = unique_causes[0]
    else:
        diagnosis = "multiple"

    return diagnosis, tuple(dict.fromkeys(guidance))


def evaluate_program_compliance(
    *,
    profile_id: ProgramProfileId,
    granularity: Granularity,
    cv_rmse_pct: float,
    nmbe_pct: float,
    r_squared: float,
    n_observations: int,
    observed_days: int,
    missing_interval_pct: float,
    mds_triage: MdsTriageResult,
    target_savings_pct: float | None = None,
    annual_baseline_mwh: float | None = None,
    nre_excluded_pct: float | None = None,
    iv_coverage_pct: float | None = None,
    excluded_data_pct: float | None = None,
    has_net_export_solar: bool = False,
) -> ProgramComplianceVerdict:
    """Evaluate deterministic baseline fit metrics against a North American ``ProgramProfile``."""
    spec = get_program_profile(profile_id)
    gates: list[ComplianceGateResult] = []
    effective_excluded_pct = (
        excluded_data_pct if excluded_data_pct is not None else missing_interval_pct
    )
    data_coverage_pct = max(0.0, min(100.0, 100.0 - effective_excluded_pct))

    if profile_id == "ashrae_14_2023":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE) <= 25%",
                binding=True,
                status="pass" if cv_rmse_pct <= 25.0 else "fail",
                observed_value=round(cv_rmse_pct, 4),
                threshold_value=25.0,
                unit="percent",
                detail=(
                    f"CV(RMSE) is {cv_rmse_pct:.2f}% "
                    "(ASHRAE 14-2023 whole-building limit <= 25.0%)."
                ),
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="nmbe_2024_errata",
                label="Net Determination Bias <= 0.5% (2024 Errata)",
                binding=True,
                status="pass" if abs(nmbe_pct) <= 0.5 else "fail",
                observed_value=round(abs(nmbe_pct), 6),
                threshold_value=0.5,
                unit="percent",
                detail=(
                    f"|NMBE| is {abs(nmbe_pct):.4f}% vs. ASHRAE 14-2023 2024 Errata "
                    "Net Determination Bias limit <= 0.5%."
                ),
            )
        )
        legacy_pass = abs(nmbe_pct) <= 0.005
        gates.append(
            ComplianceGateResult(
                gate_id="nmbe_legacy_0005",
                label="Legacy 0.005% NDBE Check (Informational)",
                binding=False,
                status="informational",
                observed_value=round(abs(nmbe_pct), 6),
                threshold_value=0.005,
                unit="percent",
                detail=(
                    f"|NMBE| is {abs(nmbe_pct):.4f}% vs. superseded legacy 0.005% NDBE "
                    f"({'within' if legacy_pass else 'exceeds'} legacy typo limit; "
                    "informational only per 2024 Errata)."
                ),
            )
        )
        gates.append(
            _fsu_gate(
                gate_id="fsu_ceiling",
                label="FSU < 50% at 68% CL",
                mds_triage=mds_triage,
                target_savings_pct=target_savings_pct,
                strict_less=True,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="excluded_data_cap",
                label="Excluded / Missing Data <= 25%",
                binding=True,
                status="pass" if effective_excluded_pct <= 25.0 else "fail",
                observed_value=round(effective_excluded_pct, 4),
                threshold_value=25.0,
                unit="percent",
                detail=(
                    f"Excluded/missing baseline data is {effective_excluded_pct:.2f}% "
                    "(limit <= 25.0%)."
                ),
            )
        )
        if iv_coverage_pct is not None:
            iv_ok = 90.0 <= iv_coverage_pct <= 110.0
            gates.append(
                ComplianceGateResult(
                    gate_id="iv_coverage",
                    label="Independent-Variable Coverage (90%-110%)",
                    binding=True,
                    status="pass" if iv_ok else "fail",
                    observed_value=round(iv_coverage_pct, 2),
                    threshold_value=90.0,
                    unit="percent",
                    detail=(
                        f"Independent-variable coverage is {iv_coverage_pct:.2f}% "
                        "(required 90%-110%)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="iv_coverage",
                    label="Independent-Variable Coverage (90%-110%)",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=90.0,
                    unit="percent",
                    detail=(
                        "iv_coverage_pct not supplied; verify 90%-110% reporting "
                        "temperature coverage."
                    ),
                )
            )
        gates.append(
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared (Informational)",
                binding=False,
                status="informational",
                observed_value=round(r_squared, 4),
                threshold_value=0.70,
                unit="ratio",
                detail=f"R^2 is {r_squared:.4f} (informational per ASHRAE 14 / EVO guidance).",
            )
        )

    elif profile_id == "ieso_epp_v1_2_2":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
                advised_min_months=18,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE) <= 25%",
                binding=True,
                status="pass" if cv_rmse_pct <= 25.0 else "fail",
                observed_value=round(cv_rmse_pct, 4),
                threshold_value=25.0,
                unit="percent",
                detail=f"CV(RMSE) is {cv_rmse_pct:.2f}% (IESO EPP v1.2.2 limit <= 25.0%).",
            )
        )
        nmbe_ok = -0.5 < nmbe_pct < 0.5
        gates.append(
            ComplianceGateResult(
                gate_id="nmbe",
                label="-0.5% < NMBE < +0.5%",
                binding=True,
                status="pass" if nmbe_ok else "fail",
                observed_value=round(nmbe_pct, 6),
                threshold_value=0.5,
                unit="percent",
                detail=(
                    f"NMBE is {nmbe_pct:+.4f}% "
                    "(IESO EPP v1.2.2 requires strictly within (-0.5%, +0.5%))."
                ),
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="data_coverage",
                label="Data Coverage >= 90%",
                binding=True,
                status="pass" if data_coverage_pct >= 90.0 else "fail",
                observed_value=round(data_coverage_pct, 4),
                threshold_value=90.0,
                unit="percent",
                detail=(
                    f"Baseline data coverage is {data_coverage_pct:.2f}% "
                    "(IESO EPP requires >= 90.0%)."
                ),
            )
        )
        if target_savings_pct is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="savings_cliff_5pct",
                    label="Target Savings >= 5% Payout Cliff",
                    binding=True,
                    status="pass" if target_savings_pct >= 5.0 else "fail",
                    observed_value=round(target_savings_pct, 4),
                    threshold_value=5.0,
                    unit="percent",
                    detail=(
                        f"Target annual savings {target_savings_pct:.2f}% vs. IESO EPP "
                        "5.0% minimum savings threshold within 2 years."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="savings_cliff_5pct",
                    label="Target Savings >= 5% Payout Cliff",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=5.0,
                    unit="percent",
                    detail=(
                        "No target_savings_pct supplied; IESO EPP targets >= 5.0% "
                        "savings within 2 years."
                    ),
                )
            )
        gates.append(
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared (Informational)",
                binding=False,
                status="informational",
                observed_value=round(r_squared, 4),
                threshold_value=None,
                unit="ratio",
                detail=f"R^2 is {r_squared:.4f} (informational under IESO EPP v1.2.2).",
            )
        )

    elif profile_id == "ieso_xlerate_v3_2":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
            )
        )
        gates.append(
            _fsu_gate(
                gate_id="fsu_90cl_25pct",
                label="Max Uncertainty <= +/-25% at 90% CL",
                mds_triage=mds_triage,
                target_savings_pct=target_savings_pct,
                strict_less=False,
            )
        )
        if annual_baseline_mwh is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="min_facility_scale_600mwh",
                    label="Minimum Facility Scale >= 600 MWh/yr",
                    binding=True,
                    status="pass" if annual_baseline_mwh >= 600.0 else "fail",
                    observed_value=round(annual_baseline_mwh, 2),
                    threshold_value=600.0,
                    unit="MWh/yr",
                    detail=(
                        f"Annual baseline consumption is {annual_baseline_mwh:.2f} MWh/yr "
                        "(IESO XLerate v3.2 requires >= 600 MWh/yr minimum scale)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="min_facility_scale_600mwh",
                    label="Minimum Facility Scale >= 600 MWh/yr",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=600.0,
                    unit="MWh/yr",
                    detail=(
                        "annual_baseline_mwh not supplied; verify >= 600 MWh/yr "
                        "XLerate eligibility."
                    ),
                )
            )
        gates.append(
            ComplianceGateResult(
                gate_id="y1_performance_cliff_50pct",
                label="Year 1 < 50% Realization Cliff ($0 + Clawback Risk)",
                binding=False,
                status="informational",
                observed_value=round(target_savings_pct, 4)
                if target_savings_pct is not None
                else None,
                threshold_value=50.0,
                unit="percent",
                detail=(
                    "IESO XLerate v3.2 enforces a < 50% Year 1 contracted-savings realization "
                    "cliff ($0 payout + clawback risk); verify contracted Year 1 savings margin "
                    f"against MDS floor ({mds_triage.mds_pct:.2f}%)."
                ),
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="cv_rmse_advisory",
                label="CV(RMSE) (Technical Reviewer Case-by-Case)",
                binding=False,
                status="informational",
                observed_value=round(cv_rmse_pct, 4),
                threshold_value=None,
                unit="percent",
                detail=(
                    f"CV(RMSE) is {cv_rmse_pct:.2f}% "
                    "(case-by-case Technical Reviewer screening)."
                ),
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="nmbe_advisory",
                label="NMBE (Technical Reviewer Case-by-Case)",
                binding=False,
                status="informational",
                observed_value=round(nmbe_pct, 6),
                threshold_value=None,
                unit="percent",
                detail=f"NMBE is {nmbe_pct:+.4f}% (case-by-case Technical Reviewer screening).",
            )
        )

    elif profile_id == "ens_p4p":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared > 0.75",
                binding=True,
                status="pass" if r_squared > 0.75 else "fail",
                observed_value=round(r_squared, 4),
                threshold_value=0.75,
                unit="ratio",
                detail=f"R^2 is {r_squared:.4f} (Efficiency Nova Scotia P4P requires R^2 > 0.75).",
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE) < 20%",
                binding=True,
                status="pass" if cv_rmse_pct < 20.0 else "fail",
                observed_value=round(cv_rmse_pct, 4),
                threshold_value=20.0,
                unit="percent",
                detail=(
                    f"CV(RMSE) is {cv_rmse_pct:.2f}% "
                    "(Efficiency Nova Scotia P4P requires < 20.0%)."
                ),
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="variable_p_value",
                label="Model Variable p-value < 0.10 (Review Required)",
                binding=False,
                status="informational",
                observed_value=None,
                threshold_value=0.10,
                unit="p_value",
                detail=(
                    "Efficiency Nova Scotia P4P requires independent variable p < 0.10; "
                    "opendsm BaselineMetrics does not expose per-term OLS p-values, so verify "
                    "during engineering review."
                ),
            )
        )
        if annual_baseline_mwh is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="min_facility_scale_1gwh",
                    label="Minimum Facility Scale >= 1,000 MWh/yr (1 GWh/yr)",
                    binding=True,
                    status="pass" if annual_baseline_mwh >= 1000.0 else "fail",
                    observed_value=round(annual_baseline_mwh, 2),
                    threshold_value=1000.0,
                    unit="MWh/yr",
                    detail=(
                        f"Annual baseline consumption is {annual_baseline_mwh:.2f} MWh/yr "
                        "(Efficiency NS P4P requires >= 1,000 MWh/yr / 1 GWh/yr)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="min_facility_scale_1gwh",
                    label="Minimum Facility Scale >= 1,000 MWh/yr (1 GWh/yr)",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=1000.0,
                    unit="MWh/yr",
                    detail=(
                        "annual_baseline_mwh not supplied; verify >= 1 GWh/yr "
                        "ENS P4P eligibility."
                    ),
                )
            )
        if target_savings_pct is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="savings_cliff_10pct",
                    label="Hard 10% Savings Payout Cliff",
                    binding=True,
                    status="pass" if target_savings_pct >= 10.0 else "fail",
                    observed_value=round(target_savings_pct, 4),
                    threshold_value=10.0,
                    unit="percent",
                    detail=(
                        f"Target annual savings {target_savings_pct:.2f}% vs. Efficiency NS P4P "
                        "hard 10.0% payout cliff."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="savings_cliff_10pct",
                    label="Hard 10% Savings Payout Cliff",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=10.0,
                    unit="percent",
                    detail=(
                        "No target_savings_pct supplied; Efficiency NS P4P enforces "
                        "a hard 10.0% payout cliff."
                    ),
                )
            )

    elif profile_id == "hq_sge_sem":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
                advised_min_months=24 if granularity == Granularity.MONTHLY else None,
            )
        )
        multiplier = 3.0 if granularity == Granularity.MONTHLY else 0.5
        required_savings_pct = multiplier * cv_rmse_pct
        rule_label = (
            "Monthly Savings Ratio: F >= 3 * CV(RMSE)"
            if granularity == Granularity.MONTHLY
            else "Daily/Interval Savings Ratio: F >= 0.5 * CV(RMSE)"
        )
        if target_savings_pct is not None:
            ratio_ok = target_savings_pct >= required_savings_pct
            gates.append(
                ComplianceGateResult(
                    gate_id="hq_cv_ratio",
                    label=rule_label,
                    binding=True,
                    status="pass" if ratio_ok else "fail",
                    observed_value=round(target_savings_pct, 4),
                    threshold_value=round(required_savings_pct, 4),
                    unit="percent",
                    detail=(
                        f"Target savings {target_savings_pct:.2f}% vs. Hydro-Quebec SGE "
                        f"rule-of-thumb floor {required_savings_pct:.2f}% "
                        f"({multiplier:.1f} x CV(RMSE) {cv_rmse_pct:.2f}%)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="hq_cv_ratio",
                    label=rule_label,
                    binding=False,
                    status="informational",
                    observed_value=round(cv_rmse_pct, 4),
                    threshold_value=round(required_savings_pct, 4),
                    unit="percent",
                    detail=(
                        "No target_savings_pct supplied; Hydro-Quebec SGE requires target savings "
                        f">= {required_savings_pct:.2f}% "
                        f"({multiplier:.1f} x CV(RMSE) {cv_rmse_pct:.2f}%)."
                    ),
                )
            )
        gates.append(
            _fsu_gate(
                gate_id="fsu_ceiling",
                label="FSU <= 25% at 90% CL",
                mds_triage=mds_triage,
                target_savings_pct=target_savings_pct,
                strict_less=False,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared (Informational)",
                binding=False,
                status="informational",
                observed_value=round(r_squared, 4),
                threshold_value=None,
                unit="ratio",
                detail=f"R^2 is {r_squared:.4f} (informational under Hydro-Quebec SGE).",
            )
        )

    elif profile_id == "cpuc_nmec_v2_1":
        gates.append(_granularity_gate(spec, granularity))
        gates.append(
            _baseline_length_gate(
                spec=spec,
                granularity=granularity,
                n_observations=n_observations,
                observed_days=observed_days,
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE) <= 25%",
                binding=True,
                status="pass" if cv_rmse_pct <= 25.0 else "fail",
                observed_value=round(cv_rmse_pct, 4),
                threshold_value=25.0,
                unit="percent",
                detail=f"CV(RMSE) is {cv_rmse_pct:.2f}% (CPUC NMEC v2.1 screening limit <= 25.0%).",
            )
        )
        gates.append(
            ComplianceGateResult(
                gate_id="nmbe",
                label="|NMBE| <= 0.5%",
                binding=True,
                status="pass" if abs(nmbe_pct) <= 0.5 else "fail",
                observed_value=round(abs(nmbe_pct), 6),
                threshold_value=0.5,
                unit="percent",
                detail=f"|NMBE| is {abs(nmbe_pct):.4f}% (CPUC NMEC v2.1 screening limit <= 0.5%).",
            )
        )
        if iv_coverage_pct is not None:
            iv_ok = 90.0 <= iv_coverage_pct <= 110.0
            gates.append(
                ComplianceGateResult(
                    gate_id="iv_coverage",
                    label="Independent-Variable Coverage (90%-110%)",
                    binding=True,
                    status="pass" if iv_ok else "fail",
                    observed_value=round(iv_coverage_pct, 2),
                    threshold_value=90.0,
                    unit="percent",
                    detail=(
                        f"Independent-variable coverage is {iv_coverage_pct:.2f}% "
                        "(CPUC NMEC requires 90%-110%)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="iv_coverage",
                    label="Independent-Variable Coverage (90%-110%)",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=90.0,
                    unit="percent",
                    detail=(
                        "iv_coverage_pct not supplied; verify 90%-110% reporting "
                        "temperature coverage."
                    ),
                )
            )
        if nre_excluded_pct is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="nre_data_cap_25pct",
                    label="NRE Excluded Data Cap <= 25%",
                    binding=True,
                    status="pass" if nre_excluded_pct <= 25.0 else "fail",
                    observed_value=round(nre_excluded_pct, 4),
                    threshold_value=25.0,
                    unit="percent",
                    detail=(
                        f"NRE-excluded period is {nre_excluded_pct:.2f}% "
                        "(CPUC NMEC v2.1 disqualifies sites exceeding 25.0%)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="nre_data_cap_25pct",
                    label="NRE Excluded Data Cap <= 25%",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=25.0,
                    unit="percent",
                    detail=(
                        "nre_excluded_pct not supplied; CPUC NMEC disqualifies > 25% "
                        "NRE-excluded periods."
                    ),
                )
            )
        gates.append(
            _fsu_gate(
                gate_id="fsu_required",
                label="FSU <= 50% at 90% CL",
                mds_triage=mds_triage,
                target_savings_pct=target_savings_pct,
                strict_less=False,
            )
        )
        if annual_baseline_mwh is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="sce_min_scale_100mwh",
                    label="SCE Minimum Scale >= 100 MWh/yr",
                    binding=True,
                    status="pass" if annual_baseline_mwh >= 100.0 else "fail",
                    observed_value=round(annual_baseline_mwh, 2),
                    threshold_value=100.0,
                    unit="MWh/yr",
                    detail=(
                        f"Annual baseline consumption is {annual_baseline_mwh:.2f} MWh/yr "
                        "(SCE NMEC requires >= 100 MWh/yr)."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="sce_min_scale_100mwh",
                    label="SCE Minimum Scale >= 100 MWh/yr",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=100.0,
                    unit="MWh/yr",
                    detail="annual_baseline_mwh not supplied; SCE NMEC requires >= 100 MWh/yr.",
                )
            )
        if target_savings_pct is not None:
            gates.append(
                ComplianceGateResult(
                    gate_id="sce_savings_cliff_10pct",
                    label="SCE Minimum Savings >= 10%",
                    binding=True,
                    status="pass" if target_savings_pct >= 10.0 else "fail",
                    observed_value=round(target_savings_pct, 4),
                    threshold_value=10.0,
                    unit="percent",
                    detail=(
                        f"Target annual savings {target_savings_pct:.2f}% vs. SCE NMEC "
                        "minimum 10.0% savings threshold."
                    ),
                )
            )
        else:
            gates.append(
                ComplianceGateResult(
                    gate_id="sce_savings_cliff_10pct",
                    label="SCE Minimum Savings >= 10%",
                    binding=False,
                    status="informational",
                    observed_value=None,
                    threshold_value=10.0,
                    unit="percent",
                    detail="No target_savings_pct supplied; SCE NMEC requires >= 10.0% savings.",
                )
            )
        gates.append(
            ComplianceGateResult(
                gate_id="r_squared",
                label="R-Squared (Advisory > 0.70)",
                binding=False,
                status="informational",
                observed_value=round(r_squared, 4),
                threshold_value=0.70,
                unit="ratio",
                detail=f"R^2 is {r_squared:.4f} (advisory > 0.70 under CPUC NMEC v2.1).",
            )
        )

    passed = all(g.status == "pass" for g in gates if g.binding)
    diagnosis, guidance = _diagnose_failure(
        passed=passed,
        gates=gates,
        granularity=granularity,
        cv_rmse_pct=cv_rmse_pct,
        r_squared=r_squared,
        mds_triage=mds_triage,
        has_net_export_solar=has_net_export_solar,
    )

    return ProgramComplianceVerdict(
        profile_id=spec.profile_id,
        profile_name=spec.profile_name,
        vintage=spec.vintage,
        passed=passed,
        gates=tuple(gates),
        failure_diagnosis=diagnosis,
        routing_guidance=guidance,
    )
