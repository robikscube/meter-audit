"""End-to-end evaluation harness runner for V1 Pilot MVP Evals 1–4."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from evals.contracts_adapter import (
    GoodnessOfFitData,
    MV2PipelineAdapter,
    PipelineNotAvailableError,
    SavingsData,
    load_live_pipeline_adapter,
)
from evals.datasets.manifest import CACHE_ROOT, OUTPUTS_ROOT, RAW_ROOT
from evals.eval_14_v2_8_1_raw_ingestion import run_eval14_raw_ingestion
from evals.grounding import GroundingAuditResult, audit_report_grounding
from evals.metrics import (
    BDG2EvalRun,
    EvalCaseResult,
    SyracuseInsufficiencyCheck,
    UnitEvalRun,
    evaluate_bdg2_eval2,
    evaluate_parity_eval3,
    evaluate_syracuse_eval1,
    evaluate_v2_nre_eval6,
    evaluate_v2_partial_data_ux_eval5,
)
from evals.v2_1_evals import (
    run_eval7_hourly_and_zero_dropout,
    run_eval8_dual_fuel_bilingual_bundle,
)
from evals.v2_2_evals import run_eval9_pre_post_comparison
from evals.v2_5_evals import run_eval10_audit_bundle_and_mcpb
from evals.v2_6_evals import run_eval11_mcp_app_and_sandbox
from evals.v2_7_evals import run_eval12_compliance_triage
from evals.v2_8_evals import run_eval13_weather_privacy_sep1865


class SuiteReport(BaseModel):
    """Aggregate report emitted by ``run_eval_suite``."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    passed: bool
    results: tuple[EvalCaseResult, ...]
    grounding_audits: tuple[GroundingAuditResult, ...]


_ReportEntry = tuple[str, GoodnessOfFitData, SavingsData, str, tuple[float, ...]]


_SUFFICIENCY_KEYWORDS = (
    "329",
    "insufficient",
    "sufficiency",
    "missing",
    "incorrect_number_of_total_days",
)


def _is_sufficiency_rejection(message: str) -> bool:
    lower = message.lower()
    return any(kw in lower for kw in _SUFFICIENCY_KEYWORDS)


def _run_syracuse(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
    *,
    shared_control_runs: list[UnitEvalRun] | None = None,
) -> EvalCaseResult:
    """Eval 1: Syracuse fail-closed insufficiency + full-year (>=365d) treatment vs. control."""
    syr_manifest_path = cache_dir / "syracuse" / "manifest.json"
    if not syr_manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_1_syracuse",
            name="True Retrofit Savings & Syracuse Fail-Closed Check",
            passed=False,
            summary=f"FAIL: Missing prepared Syracuse manifest at {syr_manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_syracuse` first.",),
        )

    opendsm_manifest_path = cache_dir / "opendsm" / "manifest.json"
    if not opendsm_manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_1_syracuse",
            name="True Retrofit Savings & Syracuse Fail-Closed Check",
            passed=False,
            summary=f"FAIL: Missing prepared OpenDSM manifest at {opendsm_manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_opendsm` first.",),
        )

    # Part 1a: Syracuse Figshare 27155988 academic-year fail-closed insufficiency check.
    syr_manifest = json.loads(syr_manifest_path.read_text(encoding="utf-8"))
    by_unit: dict[str, dict[str, dict[str, Any]]] = {}
    for rec in syr_manifest.get("records", []):
        by_unit.setdefault(rec["unit_id"], {})[rec["period"]] = rec

    insuff_checks: list[SyracuseInsufficiencyCheck] = []
    for unit_id, periods in sorted(by_unit.items()):
        if "before" not in periods:
            continue
        pre_daily = Path(str(periods["before"]["daily"]["path"]))
        pre_start = str(periods["before"]["daily"]["start"])
        pre_end = str(periods["before"]["daily"]["end"])
        channel = "hvac_kwh"
        try:
            adapter.profile_meter_file(pre_daily, column_hints={"usage": channel})
            pre_weather = adapter.fetch_weather("43.0392,-76.1351", pre_start, pre_end, "daily")
            model = adapter.fit_baseline(
                pre_daily, pre_weather, pre_start, pre_end, "caltrack_daily"
            )
            if not model.data_sufficiency_passed:
                insuff_checks.append(
                    SyracuseInsufficiencyCheck(
                        unit_id=unit_id,
                        channel=channel,
                        rejected_fail_closed=True,
                        emitted_savings=False,
                        reason="; ".join(model.warnings) or "data_sufficiency_passed=False",
                    )
                )
            else:
                insuff_checks.append(
                    SyracuseInsufficiencyCheck(
                        unit_id=unit_id,
                        channel=channel,
                        rejected_fail_closed=False,
                        emitted_savings=False,
                        reason="Unexpectedly accepted insufficient Syracuse baseline.",
                    )
                )
        except (ValueError, RuntimeError) as exc:
            msg = str(exc)
            insuff_checks.append(
                SyracuseInsufficiencyCheck(
                    unit_id=unit_id,
                    channel=channel,
                    rejected_fail_closed=_is_sufficiency_rejection(msg),
                    emitted_savings=False,
                    reason=msg,
                )
            )

    # Part 1b: Full-year (>=365-day) OpenDSM treatment cohort vs. stationary BDG2 control cohort.
    opendsm_manifest = json.loads(opendsm_manifest_path.read_text(encoding="utf-8"))
    treatment_meters = opendsm_manifest.get("treatment_meters", [])
    retro_runs: list[UnitEvalRun] = []
    eval_errors: list[str] = []

    for rec in treatment_meters:
        meter_id = str(rec["meter_id"])
        pre_info = rec["baseline"]
        post_info = rec["reporting"]
        pre_periods = int(pre_info["periods"])
        post_periods = int(post_info["periods"])
        if pre_periods < 365 or post_periods < 365:
            eval_errors.append(
                f"opendsm_{meter_id}: expected >=365 days, "
                f"got pre={pre_periods}, post={post_periods}."
            )
            continue
        pre_csv = Path(str(pre_info["path"]))
        post_csv = Path(str(post_info["path"]))
        pre_start = str(pre_info["start"])
        pre_end = str(pre_info["end"])
        post_start = str(post_info["start"])
        post_end = str(post_info["end"])
        try:
            adapter.profile_meter_file(pre_csv)
            pre_weather = adapter.fetch_weather(
                f"csv_weather:{pre_csv}", pre_start, pre_end, "daily"
            )
            model = adapter.fit_baseline(pre_csv, pre_weather, pre_start, pre_end, "caltrack_daily")
            fit = adapter.evaluate_fit(model.baseline_model_id)
            post_weather = adapter.fetch_weather(
                f"csv_weather:{post_csv}", post_start, post_end, "daily"
            )
            savings = adapter.calculate_savings(model.baseline_model_id, post_csv, post_weather)
            report = adapter.generate_report(
                fit, savings, metadata={"meter_id": f"opendsm_{meter_id}"}
            )
            report_queue.append(
                (
                    f"opendsm_{meter_id}",
                    fit,
                    savings,
                    report.content,
                    report.extra_grounded_values,
                )
            )
            retro_runs.append(
                UnitEvalRun(
                    unit_id=f"opendsm_{meter_id}",
                    role="retrofitted",
                    channel="kwh",
                    savings=savings,
                    fit=fit,
                )
            )
        except (OSError, ValueError, RuntimeError) as exc:
            eval_errors.append(f"opendsm_{meter_id}: {exc}")

    ctrl_runs: list[UnitEvalRun] = (
        list(shared_control_runs) if shared_control_runs is not None else []
    )
    if shared_control_runs is None:
        _, standalone_ctrl = _run_bdg2_with_controls(adapter, cache_dir, report_queue)
        ctrl_runs = standalone_ctrl

    res = evaluate_syracuse_eval1(
        retro_runs,
        ctrl_runs,
        insufficiency_checks=insuff_checks,
    )
    if eval_errors:
        merged_failures = (*res.failures, *eval_errors)
        return res.model_copy(
            update={
                "passed": False,
                "failures": merged_failures,
                "summary": f"FAIL: {len(merged_failures)} Eval 1 check(s) failed.",
            }
        )
    return res


def _run_bdg2_with_controls(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
) -> tuple[EvalCaseResult, list[UnitEvalRun]]:
    manifest_path = cache_dir / "bdg2" / "manifest.json"
    if not manifest_path.exists():
        return (
            EvalCaseResult(
                eval_id="eval_2_bdg2",
                name="BDG2 Raw Ingestion & False-Positive Check",
                passed=False,
                summary=f"FAIL: Missing prepared BDG2 manifest at {manifest_path}.",
                failures=("Run `python -m evals.datasets.fetch_bdg2` first.",),
            ),
            [],
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    runs: list[BDG2EvalRun] = []
    control_runs: list[UnitEvalRun] = []

    for rec in manifest.get("buildings", []):
        meta = rec["metadata"]
        bid = str(meta["building_id"])
        daily_2016 = Path(str(rec["daily_2016"]["path"]))
        daily_2017 = Path(str(rec["daily_2017"]["path"]))
        loc = f"{meta['lat']},{meta['lng']}"
        try:
            # V1 supports monthly/daily meter files; run full daily baseline vs. reporting
            # workflow on real BDG2 daily CSVs.
            profile = adapter.profile_meter_file(daily_2016)
            if not profile.data_sufficiency_passed:
                runs.append(
                    BDG2EvalRun(
                        building_id=bid,
                        profile_ok=False,
                        error_message="profile_meter_file returned data_sufficiency_passed=False",
                    )
                )
                continue
            w2016 = adapter.fetch_weather(loc, "2016-01-01", "2016-12-31", "daily")
            model = adapter.fit_baseline(
                daily_2016, w2016, "2016-01-01", "2016-12-31", "caltrack_daily"
            )
            fit = adapter.evaluate_fit(model.baseline_model_id)
            w2017 = adapter.fetch_weather(loc, "2017-01-01", "2017-12-31", "daily")
            savings = adapter.calculate_savings(model.baseline_model_id, daily_2017, w2017)
            report = adapter.generate_report(fit, savings, metadata={"building_id": bid})
            report_queue.append(
                (f"bdg2_{bid}", fit, savings, report.content, report.extra_grounded_values)
            )
            runs.append(BDG2EvalRun(building_id=bid, profile_ok=True, fit=fit, savings=savings))
            control_runs.append(
                UnitEvalRun(
                    unit_id=bid,
                    role="control",
                    channel="kwh",
                    savings=savings,
                    fit=fit,
                )
            )
        except (OSError, ValueError, RuntimeError) as exc:
            runs.append(BDG2EvalRun(building_id=bid, profile_ok=False, error_message=str(exc)))

    return evaluate_bdg2_eval2(runs), control_runs


def _run_bdg2(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
) -> EvalCaseResult:
    res, _ = _run_bdg2_with_controls(adapter, cache_dir, report_queue)
    return res


def _default_opendsm_reference(
    pre_daily: Path,
    post_daily: Path,
) -> tuple[GoodnessOfFitData, SavingsData]:
    """Run ``opendsm`` directly on RMV2 daily CSVs for Eval 3 parity verification."""
    import pandas as pd  # type: ignore[import-untyped]

    from modules.mv_engine._opendsm_compat import load_opendsm_runtime

    runtime = load_opendsm_runtime()

    def _load_df(csv_path: Path) -> pd.DataFrame:
        df = pd.read_csv(csv_path)
        idx = pd.to_datetime(df["date"], utc=True)
        temp_f = (df["outdoor_temp_c"].astype(float) * 9.0 / 5.0) + 32.0
        out = pd.DataFrame(
            {"observed": df["kwh"].astype(float).to_numpy(), "temperature": temp_f.to_numpy()},
            index=idx,
        )
        return out.asfreq("D")

    pre_df = _load_df(pre_daily)
    post_df = _load_df(post_daily)
    baseline = runtime.DailyBaselineData(pre_df, is_electricity_data=True)
    model = runtime.DailyModel()
    model.fit(baseline, ignore_disqualification=False)

    bm = model.baseline_metrics
    cv_rmse = float(bm.cvrmse_adj) * 100.0
    nmbe = float(bm.nmbe) * 100.0
    r_squared = float(bm.r_squared)
    passes = cv_rmse <= 25.0 and abs(nmbe) <= 10.0

    reporting = runtime.DailyReportingData(post_df, is_electricity_data=True)
    pred_df = model.predict(reporting, ignore_disqualification=False)
    rm = runtime.ReportingMetrics(
        baseline_metrics=bm,
        reporting_df=pred_df,
        data_frequency=runtime.ModelChoice.DAILY,
        confidence_level=0.90,
        t_tail=2,
    )
    cf = float(rm.predicted_sum)
    actual = float(rm.observed_sum)
    avoided = float(rm.savings)
    total_unc = abs(float(rm.total_savings_uncertainty))

    ref_fit = GoodnessOfFitData(
        baseline_model_id="opendsm_direct_ref",
        cv_rmse=cv_rmse,
        nmbe=nmbe,
        r_squared=r_squared,
        passes_ashrae_g14=passes,
    )
    ref_savings = SavingsData(
        baseline_model_id="opendsm_direct_ref",
        counterfactual_kwh=cf,
        actual_kwh=actual,
        avoided_kwh=avoided,
        savings_pct=(avoided / cf) * 100.0,
        uncertainty_pct=(total_unc / abs(cf)) * 100.0,
    )
    return ref_fit, ref_savings


def _run_parity(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
    reference_fn: Callable[[Path, Path], tuple[GoodnessOfFitData, SavingsData]] | None,
) -> EvalCaseResult:
    manifest_path = cache_dir / "rmv2" / "manifest.json"
    if not manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_3_parity",
            name="Reference Engine Parity",
            passed=False,
            summary=f"FAIL: Missing prepared RMV2.0 manifest at {manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_rmv2` first.",),
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    rec = manifest["records"][0]
    pre_daily = Path(str(rec["pre"]["daily"]["path"]))
    post_daily = Path(str(rec["post"]["daily"]["path"]))
    pre_start = str(rec["pre"]["daily"]["start"])
    pre_end = str(rec["pre"]["daily"]["end"])
    post_start = str(rec["post"]["daily"]["start"])
    post_end = str(rec["post"]["daily"]["end"])

    w_pre = adapter.fetch_weather("rmv2_fixture", pre_start, pre_end, "daily")
    model = adapter.fit_baseline(pre_daily, w_pre, pre_start, pre_end, "caltrack_daily")
    mcp_fit = adapter.evaluate_fit(model.baseline_model_id)
    w_post = adapter.fetch_weather("rmv2_fixture", post_start, post_end, "daily")
    mcp_savings = adapter.calculate_savings(model.baseline_model_id, post_daily, w_post)
    report = adapter.generate_report(mcp_fit, mcp_savings, metadata={"fixture": "rmv2_1"})
    report_queue.append(
        ("rmv2_1", mcp_fit, mcp_savings, report.content, report.extra_grounded_values)
    )

    active_ref = reference_fn if reference_fn is not None else _default_opendsm_reference
    try:
        ref_fit, ref_savings = active_ref(pre_daily, post_daily)
    except (KeyError, ValueError, RuntimeError, OSError) as exc:
        return EvalCaseResult(
            eval_id="eval_3_parity",
            name="Reference Engine Parity",
            passed=False,
            summary=f"FAIL: Reference opendsm parity run failed: {exc}",
            failures=(str(exc),),
        )
    return evaluate_parity_eval3(mcp_fit, mcp_savings, ref_fit, ref_savings)


def _run_grounding(
    report_queue: list[_ReportEntry],
) -> tuple[EvalCaseResult, tuple[GroundingAuditResult, ...]]:
    if not report_queue:
        return (
            EvalCaseResult(
                eval_id="eval_4_grounding",
                name="Zero-Hallucination Report Audit",
                passed=False,
                summary="FAIL: No generated reports available to audit.",
                failures=("Run at least one of Evals 1–3 to produce reports for grounding audit.",),
            ),
            (),
        )

    audits: list[GroundingAuditResult] = []
    failures: list[str] = []
    total_claims = 0
    matched_claims = 0
    for label, fit, savings, content, extra_values in report_queue:
        res = audit_report_grounding(content, fit, savings, extra_grounded_values=extra_values)
        audits.append(res)
        total_claims += res.total_claims
        matched_claims += res.matched_claims
        if not res.passed:
            failures.append(f"{label}: {res.summary}")

    passed = len(failures) == 0
    summary = (
        f"PASS: {len(audits)} report(s) audited; "
        f"{matched_claims}/{total_claims} numeric claims grounded verbatim."
        if passed
        else f"FAIL: {len(failures)}/{len(audits)} report(s) contained ungrounded numeric claims."
    )
    return (
        EvalCaseResult(
            eval_id="eval_4_grounding",
            name="Zero-Hallucination Report Audit",
            passed=passed,
            summary=summary,
            metrics={
                "reports_audited": len(audits),
                "total_claims": total_claims,
                "matched_claims": matched_claims,
            },
            failures=tuple(failures),
        ),
        tuple(audits),
    )


def _run_v2_partial_ux(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
) -> EvalCaseResult:
    """Eval 5 (V2 Section 8): Verify Syracuse fail-closed + ExploratoryTrendPayload UX."""
    syr_manifest_path = cache_dir / "syracuse" / "manifest.json"
    if not syr_manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_5_v2_partial_ux",
            name="V2 Section 8 Partial-Data & Exploratory UX",
            passed=False,
            summary=f"FAIL: Missing prepared Syracuse manifest at {syr_manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_syracuse` first.",),
        )

    syr_manifest = json.loads(syr_manifest_path.read_text(encoding="utf-8"))
    by_unit: dict[str, dict[str, dict[str, Any]]] = {}
    for rec in syr_manifest.get("records", []):
        by_unit.setdefault(rec["unit_id"], {})[rec["period"]] = rec

    checks: list[dict[str, Any]] = []
    for unit_id, periods in sorted(by_unit.items()):
        if "before" not in periods:
            continue
        pre_daily = Path(str(periods["before"]["daily"]["path"]))
        pre_start = str(periods["before"]["daily"]["start"])
        pre_end = str(periods["before"]["daily"]["end"])
        hints = {"usage": "hvac_kwh"}
        adapter.profile_meter_file(pre_daily, column_hints=hints)
        pre_weather = adapter.fetch_weather("43.0392,-76.1351", pre_start, pre_end, "daily")
        rejected = False
        try:
            model = adapter.fit_baseline(
                pre_daily, pre_weather, pre_start, pre_end, "caltrack_daily"
            )
            rejected = not model.data_sufficiency_passed
        except (ValueError, RuntimeError) as exc:
            rejected = _is_sufficiency_rejection(str(exc))

        exploratory = adapter.build_exploratory_trend(
            pre_daily, pre_weather, column_hints=hints
        )
        checks.append(
            {
                "unit_id": unit_id,
                "rejected_fail_closed": rejected,
                "emitted_savings": False,
                "exploratory": exploratory,
            }
        )

    return evaluate_v2_partial_data_ux_eval5(checks)


def _run_v2_nre(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
) -> EvalCaseResult:
    """Eval 6 (V2 NRE): Verify PELT detects load shift on BDG2 Rat_office_Adele."""
    manifest_path = cache_dir / "bdg2" / "manifest.json"
    if not manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_6_v2_nre",
            name="V2 PELT NRE Change-Point Detection",
            passed=False,
            summary=f"FAIL: Missing prepared BDG2 manifest at {manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_bdg2` first.",),
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    staged = manifest.get("v2_nre_staging", [])
    if not staged:
        return EvalCaseResult(
            eval_id="eval_6_v2_nre",
            name="V2 PELT NRE Change-Point Detection",
            passed=False,
            summary="FAIL: No v2_nre_staging entries found in BDG2 manifest.",
            failures=(
                "Run `python -m evals.datasets.fetch_bdg2 --prep-only` to stage Rat_office_Adele.",
            ),
        )

    rec = staged[0]
    meta = rec["metadata"]
    bid = str(meta["building_id"])
    daily_2016 = Path(str(rec["daily_2016"]["path"]))
    daily_2017 = Path(str(rec["daily_2017"]["path"]))
    loc = f"{meta['lat']},{meta['lng']}"

    adapter.profile_meter_file(daily_2016)
    w2016 = adapter.fetch_weather(loc, "2016-01-01", "2016-12-31", "daily")
    model = adapter.fit_baseline(daily_2016, w2016, "2016-01-01", "2016-12-31", "caltrack_daily")
    fit = adapter.evaluate_fit(model.baseline_model_id)
    w2017 = adapter.fetch_weather(loc, "2017-01-01", "2017-12-31", "daily")
    sav_before = adapter.calculate_savings(model.baseline_model_id, daily_2017, w2017)
    nre = adapter.detect_nre(model.baseline_model_id, daily_2017, w2017, method="pelt_l2")
    sav_after = adapter.calculate_savings(model.baseline_model_id, daily_2017, w2017)
    report = adapter.generate_report(fit, sav_after, metadata={"building_id": bid})
    report_queue.append(
        (f"nre_{bid}", fit, sav_after, report.content, report.extra_grounded_values)
    )
    return evaluate_v2_nre_eval6(bid, nre, sav_before, sav_after)


def run_eval_suite(
    *,
    adapter: MV2PipelineAdapter | None = None,
    cache_dir: Path = CACHE_ROOT,
    raw_dir: Path = RAW_ROOT,
    selected: str = "all",
    include_v2_1: bool | None = None,
    include_v2_2: bool | None = None,
    include_v2_5: bool | None = None,
    include_v2_6: bool | None = None,
    include_v2_7: bool | None = None,
    include_v2_8: bool | None = None,
    include_v2_8_1: bool | None = None,
    reference_fn: Callable[[Path, Path], tuple[GoodnessOfFitData, SavingsData]] | None = None,
) -> SuiteReport:
    """Execute selected Evals 1–14 against ``adapter`` and return a structured report."""
    active_adapter = adapter if adapter is not None else load_live_pipeline_adapter()
    run_v2_1 = (adapter is None) if include_v2_1 is None else include_v2_1
    run_v2_2 = (adapter is None) if include_v2_2 is None else include_v2_2
    run_v2_5 = (adapter is None) if include_v2_5 is None else include_v2_5
    run_v2_6 = (adapter is None) if include_v2_6 is None else include_v2_6
    run_v2_7 = (adapter is None) if include_v2_7 is None else include_v2_7
    run_v2_8 = (adapter is None) if include_v2_8 is None else include_v2_8
    run_v2_8_1 = (adapter is None) if include_v2_8_1 is None else include_v2_8_1
    results: list[EvalCaseResult] = []
    report_queue: list[_ReportEntry] = []

    if selected == "all":
        bdg2_res, bdg2_controls = _run_bdg2_with_controls(active_adapter, cache_dir, report_queue)
        syr_res = _run_syracuse(
            active_adapter,
            cache_dir,
            report_queue,
            shared_control_runs=bdg2_controls,
        )
        results.append(syr_res)
        results.append(bdg2_res)
        results.append(_run_parity(active_adapter, cache_dir, report_queue, reference_fn))
        nre_res = _run_v2_nre(active_adapter, cache_dir, report_queue)
        partial_res = _run_v2_partial_ux(active_adapter, cache_dir)
    else:
        nre_res = None
        partial_res = None
        if selected == "syracuse":
            results.append(_run_syracuse(active_adapter, cache_dir, report_queue))
        if selected == "bdg2":
            results.append(_run_bdg2(active_adapter, cache_dir, report_queue))
        if selected == "parity":
            results.append(_run_parity(active_adapter, cache_dir, report_queue, reference_fn))
        if selected == "v2_partial_ux":
            results.append(_run_v2_partial_ux(active_adapter, cache_dir))
        if selected == "v2_nre":
            results.append(_run_v2_nre(active_adapter, cache_dir, report_queue))
        if selected == "v2_1_hourly_zero":
            results.append(
                run_eval7_hourly_and_zero_dropout(cache_dir=cache_dir, raw_dir=raw_dir)
            )
        if selected == "v2_1_bilingual_bundle":
            results.append(run_eval8_dual_fuel_bilingual_bundle(cache_dir=cache_dir))
        if selected == "v2_2_comparison":
            results.append(run_eval9_pre_post_comparison(cache_dir=cache_dir))
        if selected in ("10", "v2_5_audit_bundle"):
            results.append(run_eval10_audit_bundle_and_mcpb(cache_dir=cache_dir))
        if selected in ("11", "v2_6_mcp_app"):
            results.append(run_eval11_mcp_app_and_sandbox(cache_dir=cache_dir))
        if selected in ("12", "v2_7_compliance_triage"):
            results.append(
                run_eval12_compliance_triage(cache_dir=cache_dir, raw_dir=raw_dir)
            )
        if selected in ("13", "v2_8_weather_privacy_sep1865"):
            results.append(
                run_eval13_weather_privacy_sep1865(cache_dir=cache_dir, raw_dir=raw_dir)
            )
        if selected in ("14", "v2_8_1_raw_ingestion"):
            results.append(
                run_eval14_raw_ingestion(cache_dir=cache_dir, raw_dir=raw_dir)
            )

    audits: tuple[GroundingAuditResult, ...] = ()
    if selected in ("all", "grounding"):
        grounding_res, audits = _run_grounding(report_queue)
        results.append(grounding_res)
    if selected == "all":
        assert partial_res is not None and nre_res is not None
        results.append(partial_res)
        results.append(nre_res)
        if run_v2_1:
            results.append(
                run_eval7_hourly_and_zero_dropout(cache_dir=cache_dir, raw_dir=raw_dir)
            )
            results.append(run_eval8_dual_fuel_bilingual_bundle(cache_dir=cache_dir))
        if run_v2_2:
            results.append(run_eval9_pre_post_comparison(cache_dir=cache_dir))
        if run_v2_5:
            results.append(run_eval10_audit_bundle_and_mcpb(cache_dir=cache_dir))
        if run_v2_6:
            results.append(run_eval11_mcp_app_and_sandbox(cache_dir=cache_dir))
        if run_v2_7:
            results.append(
                run_eval12_compliance_triage(cache_dir=cache_dir, raw_dir=raw_dir)
            )
        if run_v2_8:
            results.append(
                run_eval13_weather_privacy_sep1865(cache_dir=cache_dir, raw_dir=raw_dir)
            )
        if run_v2_8_1:
            results.append(
                run_eval14_raw_ingestion(cache_dir=cache_dir, raw_dir=raw_dir)
            )

    passed = bool(results) and all(r.passed for r in results)
    return SuiteReport(passed=passed, results=tuple(results), grounding_audits=audits)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run V1–V2.8.1 real-data eval suite (Evals 1–14)."
    )
    parser.add_argument(
        "--eval",
        dest="selected",
        choices=(
            "all",
            "syracuse",
            "bdg2",
            "parity",
            "grounding",
            "v2_partial_ux",
            "v2_nre",
            "v2_1_hourly_zero",
            "v2_1_bilingual_bundle",
            "v2_2_comparison",
            "10",
            "v2_5_audit_bundle",
            "11",
            "v2_6_mcp_app",
            "12",
            "v2_7_compliance_triage",
            "13",
            "v2_8_weather_privacy_sep1865",
            "14",
            "v2_8_1_raw_ingestion",
        ),
        default="all",
    )
    parser.add_argument("--cache-dir", type=Path, default=CACHE_ROOT)
    parser.add_argument("--raw-dir", type=Path, default=RAW_ROOT)
    parser.add_argument("--output", type=Path, default=OUTPUTS_ROOT / "latest_eval.json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = run_eval_suite(
            cache_dir=args.cache_dir,
            raw_dir=args.raw_dir,
            selected=args.selected,
        )
    except PipelineNotAvailableError as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, indent=2))
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(report.model_dump_json(indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
