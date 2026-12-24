"""End-to-end evaluation harness runner for V1 Pilot MVP Evals 1–4."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from evals.contracts_adapter import (
    GoodnessOfFitData,
    MV2PipelineAdapter,
    PipelineNotAvailableError,
    SavingsData,
    load_live_pipeline_adapter,
)
from evals.datasets.manifest import CACHE_ROOT, OUTPUTS_ROOT
from evals.grounding import GroundingAuditResult, audit_report_grounding
from evals.metrics import (
    BDG2EvalRun,
    EvalCaseResult,
    UnitEvalRun,
    evaluate_bdg2_eval2,
    evaluate_parity_eval3,
    evaluate_syracuse_eval1,
)


class SuiteReport(BaseModel):
    """Aggregate report emitted by ``run_eval_suite``."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    passed: bool
    results: tuple[EvalCaseResult, ...]
    grounding_audits: tuple[GroundingAuditResult, ...]


_ReportEntry = tuple[str, GoodnessOfFitData, SavingsData, str, tuple[float, ...]]


def _run_syracuse(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
) -> EvalCaseResult:
    manifest_path = cache_dir / "syracuse" / "manifest.json"
    if not manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_1_syracuse",
            name="Syracuse Retrofit vs. Control",
            passed=False,
            summary=f"FAIL: Missing prepared Syracuse manifest at {manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_syracuse` first.",),
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_unit: dict[str, dict[str, dict[str, object]]] = {}
    for rec in manifest.get("records", []):
        by_unit.setdefault(rec["unit_id"], {})[rec["period"]] = rec

    retro_runs: list[UnitEvalRun] = []
    ctrl_runs: list[UnitEvalRun] = []

    syracuse_errors: list[str] = []
    for unit_id, periods in sorted(by_unit.items()):
        if "before" not in periods or "after" not in periods:
            continue
        pre_daily = Path(str(periods["before"]["daily"]["path"]))
        post_daily = Path(str(periods["after"]["daily"]["path"]))
        pre_start = str(periods["before"]["daily"]["start"])
        pre_end = str(periods["before"]["daily"]["end"])
        post_start = str(periods["after"]["daily"]["start"])
        post_end = str(periods["after"]["daily"]["end"])

        for channel, role in (("hvac_kwh", "retrofitted"), ("non_hvac_kwh", "control")):
            try:
                adapter.profile_meter_file(pre_daily, column_hints={"usage": channel})
                pre_weather = adapter.fetch_weather("43.0392,-76.1351", pre_start, pre_end, "daily")
                model = adapter.fit_baseline(pre_daily, pre_weather, pre_start, pre_end, "caltrack_daily")
                fit = adapter.evaluate_fit(model.baseline_model_id)
                post_weather = adapter.fetch_weather("43.0392,-76.1351", post_start, post_end, "daily")
                savings = adapter.calculate_savings(model.baseline_model_id, post_daily, post_weather)
                report = adapter.generate_report(fit, savings, metadata={"unit_id": unit_id, "channel": channel})
                report_queue.append(
                    (
                        f"syracuse_{unit_id}_{channel}",
                        fit,
                        savings,
                        report.content,
                        report.extra_grounded_values,
                    )
                )

                run = UnitEvalRun(unit_id=unit_id, role=role, channel=channel, savings=savings, fit=fit)
                if role == "retrofitted":
                    retro_runs.append(run)
                else:
                    ctrl_runs.append(run)
            except (OSError, ValueError, RuntimeError) as exc:
                syracuse_errors.append(f"{unit_id}/{channel}: {exc}")

    res = evaluate_syracuse_eval1(retro_runs, ctrl_runs)
    if syracuse_errors:
        merged_failures = (*res.failures, *syracuse_errors)
        return res.model_copy(
            update={
                "passed": False,
                "failures": merged_failures,
                "summary": f"FAIL: {len(merged_failures)} Syracuse Eval 1 check(s) failed.",
            }
        )
    return res


def _run_bdg2(
    adapter: MV2PipelineAdapter,
    cache_dir: Path,
    report_queue: list[_ReportEntry],
) -> EvalCaseResult:
    manifest_path = cache_dir / "bdg2" / "manifest.json"
    if not manifest_path.exists():
        return EvalCaseResult(
            eval_id="eval_2_bdg2",
            name="BDG2 Raw Ingestion & False-Positive Check",
            passed=False,
            summary=f"FAIL: Missing prepared BDG2 manifest at {manifest_path}.",
            failures=("Run `python -m evals.datasets.fetch_bdg2` first.",),
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    runs: list[BDG2EvalRun] = []

    for rec in manifest.get("buildings", []):
        meta = rec["metadata"]
        bid = str(meta["building_id"])
        daily_2016 = Path(str(rec["daily_2016"]["path"]))
        daily_2017 = Path(str(rec["daily_2017"]["path"]))
        loc = f"{meta['lat']},{meta['lng']}"
        try:
            # V1 supports monthly/daily meter files; verify raw_hourly does not crash ingestion,
            # then run the full daily baseline vs. reporting workflow on real BDG2 daily CSVs.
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
            model = adapter.fit_baseline(daily_2016, w2016, "2016-01-01", "2016-12-31", "caltrack_daily")
            fit = adapter.evaluate_fit(model.baseline_model_id)
            w2017 = adapter.fetch_weather(loc, "2017-01-01", "2017-12-31", "daily")
            savings = adapter.calculate_savings(model.baseline_model_id, daily_2017, w2017)
            report = adapter.generate_report(fit, savings, metadata={"building_id": bid})
            report_queue.append(
                (f"bdg2_{bid}", fit, savings, report.content, report.extra_grounded_values)
            )
            runs.append(BDG2EvalRun(building_id=bid, profile_ok=True, fit=fit, savings=savings))
        except (OSError, ValueError, RuntimeError) as exc:
            runs.append(BDG2EvalRun(building_id=bid, profile_ok=False, error_message=str(exc)))

    return evaluate_bdg2_eval2(runs)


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
        res = audit_report_grounding(
            content, fit, savings, extra_grounded_values=extra_values
        )
        audits.append(res)
        total_claims += res.total_claims
        matched_claims += res.matched_claims
        if not res.passed:
            failures.append(f"{label}: {res.summary}")

    passed = len(failures) == 0
    summary = (
        f"PASS: {len(audits)} report(s) audited; {matched_claims}/{total_claims} numeric claims grounded verbatim."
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


def run_eval_suite(
    *,
    adapter: MV2PipelineAdapter | None = None,
    cache_dir: Path = CACHE_ROOT,
    selected: str = "all",
    reference_fn: Callable[[Path, Path], tuple[GoodnessOfFitData, SavingsData]] | None = None,
) -> SuiteReport:
    """Execute selected Evals 1–4 against ``adapter`` and return a structured report."""
    active_adapter = adapter if adapter is not None else load_live_pipeline_adapter()
    results: list[EvalCaseResult] = []
    report_queue: list[_ReportEntry] = []

    if selected in ("all", "syracuse"):
        results.append(_run_syracuse(active_adapter, cache_dir, report_queue))
    if selected in ("all", "bdg2"):
        results.append(_run_bdg2(active_adapter, cache_dir, report_queue))
    if selected in ("all", "parity"):
        results.append(_run_parity(active_adapter, cache_dir, report_queue, reference_fn))

    audits: tuple[GroundingAuditResult, ...] = ()
    if selected in ("all", "grounding"):
        grounding_res, audits = _run_grounding(report_queue)
        results.append(grounding_res)

    passed = bool(results) and all(r.passed for r in results)
    return SuiteReport(passed=passed, results=tuple(results), grounding_audits=audits)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run V1 Pilot MVP real-data eval suite (Evals 1–4).")
    parser.add_argument(
        "--eval",
        dest="selected",
        choices=("all", "syracuse", "bdg2", "parity", "grounding"),
        default="all",
    )
    parser.add_argument("--cache-dir", type=Path, default=CACHE_ROOT)
    parser.add_argument("--output", type=Path, default=OUTPUTS_ROOT / "latest_eval.json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = run_eval_suite(cache_dir=args.cache_dir, selected=args.selected)
    except PipelineNotAvailableError as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, indent=2))
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(report.model_dump_json(indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
