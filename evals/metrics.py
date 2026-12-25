"""Deterministic statistical pass/fail gates for V1 Evals 1–3."""

from __future__ import annotations

import math
from statistics import mean, variance
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from evals.contracts_adapter import (
    ExploratoryTrendData,
    GoodnessOfFitData,
    NreDetectionData,
    SavingsData,
)

try:
    from scipy import stats as _scipy_stats  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional dependency fallback
    _scipy_stats = None


class EvalCaseResult(BaseModel):
    """Structured result for one V1 evaluation case."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    eval_id: str
    name: str
    passed: bool
    summary: str
    metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    failures: tuple[str, ...] = ()


class UnitEvalRun(BaseModel):
    """Savings result wrapper for one Syracuse unit or control channel."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    unit_id: str
    role: Literal["retrofitted", "control"]
    channel: str
    savings: SavingsData
    fit: GoodnessOfFitData


class SyracuseInsufficiencyCheck(BaseModel):
    """Fail-closed sufficiency gate verification record for partial Syracuse data."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    unit_id: str
    channel: str
    rejected_fail_closed: bool
    emitted_savings: bool = False
    reason: str = ""


class BDG2EvalRun(BaseModel):
    """Result wrapper for one BDG2 Year 1 vs. Year 2 evaluation."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    building_id: str
    profile_ok: bool
    error_message: str | None = None
    fit: GoodnessOfFitData | None = None
    savings: SavingsData | None = None


def check_ashrae_g14(
    cv_rmse: float,
    nmbe: float,
    granularity: Literal["hourly", "daily", "monthly"],
) -> bool:
    """Return True if ``cv_rmse`` and ``nmbe`` (%) meet ASHRAE Guideline 14 thresholds."""
    thresholds = {
        "monthly": (15.0, 5.0),
        "daily": (25.0, 10.0),
        "hourly": (30.0, 10.0),
    }
    max_cv_rmse, max_abs_nmbe = thresholds[granularity]
    return cv_rmse <= max_cv_rmse and abs(nmbe) <= max_abs_nmbe


def _one_sample_greater_zero_pvalue(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    sample_var = variance(values)
    sample_mean = mean(values)
    if sample_var == 0.0:
        if sample_mean > 0.0:
            return 0.0
        return 1.0
    se = math.sqrt(sample_var / len(values))
    t_stat = sample_mean / se
    if _scipy_stats is not None:
        return float(_scipy_stats.t.sf(t_stat, df=len(values) - 1))
    # Normal survival fallback when scipy is absent
    return 0.5 * math.erfc(t_stat / math.sqrt(2.0))


def _welch_greater_pvalue(group_a: list[float], group_b: list[float]) -> float | None:
    if len(group_a) < 2 or len(group_b) < 2:
        return None
    mean_a, mean_b = mean(group_a), mean(group_b)
    var_a, var_b = variance(group_a), variance(group_b)
    denom = var_a / len(group_a) + var_b / len(group_b)
    if denom == 0.0:
        return 0.0 if mean_a > mean_b else 1.0
    t_stat = (mean_a - mean_b) / math.sqrt(denom)
    num_df = denom * denom
    den_df = ((var_a / len(group_a)) ** 2) / (len(group_a) - 1) + ((var_b / len(group_b)) ** 2) / (
        len(group_b) - 1
    )
    df = num_df / den_df if den_df > 0 else float(len(group_a) + len(group_b) - 2)
    if _scipy_stats is not None:
        return float(_scipy_stats.t.sf(t_stat, df=df))
    return 0.5 * math.erfc(t_stat / math.sqrt(2.0))


def evaluate_syracuse_eval1(
    retrofitted_results: list[UnitEvalRun],
    control_results: list[UnitEvalRun],
    *,
    insufficiency_checks: list[SyracuseInsufficiencyCheck] | None = None,
    alpha: float = 0.05,
    control_tolerance_pct: float = 5.0,
) -> EvalCaseResult:
    """Eval 1: Verify positive significant retrofit savings vs. ~0 control change.

    When ``insufficiency_checks`` is supplied, also enforces that partial-year
    Syracuse Figshare 27155988 units fail closed without emitting savings.
    """
    failures: list[str] = []
    if not retrofitted_results:
        failures.append("No retrofitted unit results supplied.")
    if not control_results:
        failures.append("No control unit/channel results supplied.")

    insuff_passed = True
    if insufficiency_checks is not None:
        if not insufficiency_checks:
            insuff_passed = False
            failures.append("No Syracuse fail-closed insufficiency checks recorded.")
        for chk in insufficiency_checks:
            if not chk.rejected_fail_closed or chk.emitted_savings:
                insuff_passed = False
                failures.append(
                    f"Syracuse {chk.unit_id}/{chk.channel} failed to fail closed "
                    f"(rejected={chk.rejected_fail_closed}, emitted_savings={chk.emitted_savings})."
                )

    retro_pcts = [r.savings.savings_pct for r in retrofitted_results]
    ctrl_pcts = [c.savings.savings_pct for c in control_results]
    ctrl_uncs = [c.savings.uncertainty_pct for c in control_results]

    mean_retro = mean(retro_pcts) if retro_pcts else 0.0
    mean_ctrl = mean(ctrl_pcts) if ctrl_pcts else 0.0
    mean_ctrl_unc = mean(ctrl_uncs) if ctrl_uncs else 0.0

    for r in retrofitted_results:
        if r.savings.avoided_kwh <= 0.0:
            failures.append(
                f"Retrofitted {r.unit_id}/{r.channel} avoided_kwh={r.savings.avoided_kwh} <= 0."
            )
        if r.savings.savings_pct <= r.savings.uncertainty_pct:
            failures.append(
                f"Retrofitted {r.unit_id}/{r.channel} savings_pct={r.savings.savings_pct} "
                f"does not exceed uncertainty_pct={r.savings.uncertainty_pct}."
            )

    p_retro = _one_sample_greater_zero_pvalue(retro_pcts)
    if p_retro is not None and p_retro >= alpha:
        failures.append(
            f"Retrofitted cohort mean savings ({mean_retro:.4f}%) not significant "
            f"(p={p_retro:.6f} >= {alpha})."
        )

    ctrl_bound = max(mean_ctrl_unc, control_tolerance_pct)
    if abs(mean_ctrl) > ctrl_bound:
        failures.append(
            f"Control cohort mean savings ({mean_ctrl:.4f}%) exceeds bound +/-{ctrl_bound:.4f}%."
        )

    p_diff = _welch_greater_pvalue(retro_pcts, ctrl_pcts)
    if p_diff is not None and p_diff >= alpha:
        failures.append(
            f"Retrofitted vs. control difference not significant (p={p_diff:.6f} >= {alpha})."
        )

    metrics: dict[str, float | int | bool | str] = {
        "n_retrofitted": len(retrofitted_results),
        "n_control": len(control_results),
        "mean_retro_savings_pct": round(mean_retro, 6),
        "mean_control_savings_pct": round(mean_ctrl, 6),
        "control_bound_pct": round(ctrl_bound, 6),
    }
    if insufficiency_checks is not None:
        metrics["n_insufficiency_checks"] = len(insufficiency_checks)
        metrics["syracuse_fail_closed_passed"] = insuff_passed
    if p_retro is not None:
        metrics["p_retro_gt_zero"] = round(p_retro, 8)
    if p_diff is not None:
        metrics["p_retro_gt_control"] = round(p_diff, 8)

    passed = len(failures) == 0
    summary = (
        f"PASS: Retrofitted mean={mean_retro:.2f}% vs control mean={mean_ctrl:.2f}%."
        if passed
        else f"FAIL: {len(failures)} Eval 1 check(s) failed."
    )
    if passed and insufficiency_checks is not None:
        summary = (
            f"PASS: {len(insufficiency_checks)} Syracuse unit(s) failed closed; "
            f"retrofitted mean={mean_retro:.2f}% vs control mean={mean_ctrl:.2f}%."
        )
    return EvalCaseResult(
        eval_id="eval_1_syracuse",
        name="True Retrofit Savings & Syracuse Fail-Closed Check",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )


def evaluate_bdg2_eval2(
    building_runs: list[BDG2EvalRun],
    *,
    default_tolerance_pct: float = 5.0,
) -> EvalCaseResult:
    """Eval 2: Raw messy ingestion + Year 1 vs. Year 2 zero-savings false-positive check."""
    failures: list[str] = []
    if not building_runs:
        failures.append("No BDG2 building runs supplied.")

    max_abs_pct = 0.0
    for run in building_runs:
        if not run.profile_ok:
            failures.append(
                f"{run.building_id}: ingestion/profiling failed "
                f"({run.error_message or 'unknown error'})."
            )
            continue
        if run.savings is None:
            failures.append(f"{run.building_id}: missing savings output.")
            continue
        abs_pct = abs(run.savings.savings_pct)
        max_abs_pct = max(max_abs_pct, abs_pct)
        bound = max(run.savings.uncertainty_pct, default_tolerance_pct)
        if abs_pct > bound:
            failures.append(
                f"{run.building_id}: false-positive savings_pct={run.savings.savings_pct} "
                f"exceeds +/-{bound:.4f}% bound (uncertainty={run.savings.uncertainty_pct}%)."
            )

    passed = len(failures) == 0
    summary = (
        f"PASS: {len(building_runs)} raw BDG2 building(s) ingested cleanly; "
        f"max |savings_pct|={max_abs_pct:.2f}%."
        if passed
        else f"FAIL: {len(failures)} BDG2 Eval 2 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_2_bdg2",
        name="BDG2 Raw Ingestion & False-Positive Check",
        passed=passed,
        summary=summary,
        metrics={"n_buildings": len(building_runs), "max_abs_savings_pct": round(max_abs_pct, 6)},
        failures=tuple(failures),
    )


def evaluate_parity_eval3(
    mcp_fit: GoodnessOfFitData,
    mcp_savings: SavingsData,
    ref_fit: GoodnessOfFitData,
    ref_savings: SavingsData,
    *,
    tol: float = 1e-6,
) -> EvalCaseResult:
    """Eval 3: Compare MCP tool outputs against direct reference ``opendsm`` values."""
    comparisons: list[tuple[str, float, float]] = [
        ("cv_rmse", mcp_fit.cv_rmse, ref_fit.cv_rmse),
        ("nmbe", mcp_fit.nmbe, ref_fit.nmbe),
        ("r_squared", mcp_fit.r_squared, ref_fit.r_squared),
        ("counterfactual_kwh", mcp_savings.counterfactual_kwh, ref_savings.counterfactual_kwh),
        ("actual_kwh", mcp_savings.actual_kwh, ref_savings.actual_kwh),
        ("avoided_kwh", mcp_savings.avoided_kwh, ref_savings.avoided_kwh),
        ("savings_pct", mcp_savings.savings_pct, ref_savings.savings_pct),
        ("uncertainty_pct", mcp_savings.uncertainty_pct, ref_savings.uncertainty_pct),
    ]
    failures: list[str] = []
    max_delta = 0.0

    for field_name, actual, expected in comparisons:
        delta = abs(actual - expected)
        max_delta = max(max_delta, delta)
        if delta > tol:
            failures.append(
                f"Parity mismatch on {field_name}: mcp={actual}, ref={expected}, "
                f"delta={delta:.3e} > tol={tol:.1e}."
            )

    if mcp_fit.passes_ashrae_g14 != ref_fit.passes_ashrae_g14:
        failures.append(
            f"Parity mismatch on passes_ashrae_g14: "
            f"mcp={mcp_fit.passes_ashrae_g14}, ref={ref_fit.passes_ashrae_g14}."
        )

    passed = len(failures) == 0
    summary = (
        f"PASS: All metrics match reference engine within {tol:.1e} (max delta={max_delta:.3e})."
        if passed
        else f"FAIL: {len(failures)} parity mismatch(es) (max delta={max_delta:.3e})."
    )
    return EvalCaseResult(
        eval_id="eval_3_parity",
        name="Reference Engine Parity",
        passed=passed,
        summary=summary,
        metrics={"max_delta": max_delta, "tolerance": tol, "fields_checked": len(comparisons)},
        failures=tuple(failures),
    )


_FORBIDDEN_EXPLORATORY_KEYS = (
    "avoided_kwh",
    "counterfactual_kwh",
    "savings_pct",
    "cost_saved",
    "co2_saved_kg",
)
_EXPECTED_NOT_AUDIT_BANNER = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"


def evaluate_v2_partial_data_ux_eval5(
    checks: list[dict[str, Any]],
) -> EvalCaseResult:
    """Eval 5 (V2 Section 8): Verify Syracuse fail-closed + ExploratoryTrendPayload UX."""
    failures: list[str] = []
    if not checks:
        failures.append("No Syracuse Section 8 partial-data checks supplied.")

    summer_months_found: set[str] = set()
    for item in checks:
        uid = str(item.get("unit_id", "unknown"))
        rejected = bool(item.get("rejected_fail_closed", False))
        emitted_savings = bool(item.get("emitted_savings", False))
        exp: ExploratoryTrendData | None = item.get("exploratory")
        if not rejected or emitted_savings:
            failures.append(
                f"Syracuse {uid}: failed to fail closed "
                f"(rejected={rejected}, emitted_savings={emitted_savings})."
            )
        if exp is None:
            failures.append(f"Syracuse {uid}: missing ExploratoryTrendPayload.")
            continue
        if exp.audit_status != "NOT_AUDIT_READY":
            failures.append(
                f"Syracuse {uid}: audit_status={exp.audit_status!r} != NOT_AUDIT_READY."
            )
        if exp.warning_banner != _EXPECTED_NOT_AUDIT_BANNER:
            failures.append(f"Syracuse {uid}: unexpected warning_banner={exp.warning_banner!r}.")
        if exp.export_certified_report_allowed:
            failures.append(f"Syracuse {uid}: export_certified_report_allowed must be False.")
        if "2022-07" not in exp.missing_month_bands:
            failures.append(
                f"Syracuse {uid}: missing summer month '2022-07' "
                f"absent from {exp.missing_month_bands}."
            )
        else:
            summer_months_found.update(exp.missing_month_bands)
        if exp.date_gap_count < 1:
            failures.append(
                f"Syracuse {uid}: expected date_gap_count >= 1, got {exp.date_gap_count}."
            )
        leaked = [k for k in _FORBIDDEN_EXPLORATORY_KEYS if k in exp.raw_json_keys]
        if leaked:
            failures.append(f"Syracuse {uid}: forbidden audit field(s) leaked: {leaked}.")

    passed = len(failures) == 0
    summary = (
        f"PASS: {len(checks)} Syracuse unit(s) failed closed with NOT AUDIT-READY banner, "
        f"zero savings keys, and missing bands={sorted(summer_months_found)}."
        if passed
        else f"FAIL: {len(failures)} V2 Section 8 Partial-Data UX check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_5_v2_partial_ux",
        name="V2 Section 8 Partial-Data & Exploratory UX",
        passed=passed,
        summary=summary,
        metrics={
            "n_units": len(checks),
            "missing_months_count": len(summer_months_found),
        },
        failures=tuple(failures),
    )


def evaluate_v2_nre_eval6(
    building_id: str,
    nre: NreDetectionData,
    savings_before_nre: SavingsData,
    savings_after_nre: SavingsData,
) -> EvalCaseResult:
    """Eval 6 (V2 NRE): Verify PELT detects load shift without altering opendsm savings."""
    failures: list[str] = []
    if not nre.nre_detected:
        failures.append(f"{building_id}: expected nre_detected=True, got False.")
    if not nre.change_points:
        failures.append(f"{building_id}: expected >= 1 PELT change point, got 0.")
    high_count = sum(1 for cp in nre.change_points if cp.severity == "high")
    if high_count < 1:
        failures.append(
            f"{building_id}: expected >= 1 high-severity change point, got {high_count}."
        )
    if (
        savings_before_nre.avoided_kwh != savings_after_nre.avoided_kwh
        or savings_before_nre.savings_pct != savings_after_nre.savings_pct
    ):
        failures.append(
            f"{building_id}: detect_nre altered verified opendsm savings "
            f"(before={savings_before_nre.savings_pct}%, after={savings_after_nre.savings_pct}%)."
        )

    passed = len(failures) == 0
    summary = (
        f"PASS: {building_id} detected {len(nre.change_points)} change point(s) "
        f"({high_count} high-severity) via {nre.method}; savings unchanged."
        if passed
        else f"FAIL: {len(failures)} V2 NRE check(s) failed for {building_id}."
    )
    return EvalCaseResult(
        eval_id="eval_6_v2_nre",
        name="V2 PELT NRE Change-Point Detection",
        passed=passed,
        summary=summary,
        metrics={
            "building_id": building_id,
            "method": nre.method,
            "n_change_points": len(nre.change_points),
            "high_severity_count": high_count,
            "savings_pct": round(savings_before_nre.savings_pct, 6),
        },
        failures=tuple(failures),
    )
