"""Unit and real-data integration tests for Gate 2.7 (v2.7.0) Eval 12."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult
from evals.runner import _parse_args, run_eval_suite
from evals.v2_7_evals import (
    evaluate_all_six_compliance_profiles,
    evaluate_episensor_mds_parity,
    evaluate_lbnl_rule_1_unit_suppression,
    run_eval12_compliance_triage,
)


def test_episensor_mds_parity_and_upgrade_helper() -> None:
    errors, metrics = evaluate_episensor_mds_parity()
    assert errors == []
    assert metrics["episensor_fsu_pct"] == pytest.approx(27.34, abs=0.05)
    assert metrics["episensor_mds_inv_pct"] == pytest.approx(10.7, abs=1e-4)
    assert metrics["upgrade_monthly_mds_pct"] == pytest.approx(12.33, abs=0.15)
    assert metrics["upgrade_daily_mds_pct"] == pytest.approx(3.44, abs=0.15)
    assert metrics["upgrade_assumed_rho"] == pytest.approx(0.5)
    assert metrics["neg_rho_n_prime_clamped"] is True


def test_all_six_compliance_profiles_helper() -> None:
    errors, metrics = evaluate_all_six_compliance_profiles()
    assert errors == []
    assert int(metrics["profiles_registered"]) == 6
    assert int(metrics["profiles_passed_ok"]) == 6
    assert int(metrics["profiles_failed_closed_ok"]) == 6


def test_lbnl_rule_1_unit_suppression_helper() -> None:
    errors, metrics = evaluate_lbnl_rule_1_unit_suppression()
    assert errors == []
    assert metrics["rule1_unit_raw"] == 3
    assert metrics["rule1_unit_filtered"] == 1
    assert metrics["rule1_unit_suppressed"] == 2


def test_eval12_missing_datasets_fails_closed(tmp_path: Path) -> None:
    res = run_eval12_compliance_triage(cache_dir=tmp_path, raw_dir=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_12_v2_7_compliance_triage"


def test_runner_cli_and_dispatch_wire_eval12(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _parse_args(["--eval", "12"]).selected == "12"
    assert (
        _parse_args(["--eval", "v2_7_compliance_triage"]).selected
        == "v2_7_compliance_triage"
    )
    assert _parse_args(["--eval", "all"]).selected == "all"

    captured: list[tuple[Path, Path]] = []

    def _fake_eval12(
        *, cache_dir: Path = CACHE_ROOT, raw_dir: Path = RAW_ROOT
    ) -> EvalCaseResult:
        captured.append((cache_dir, raw_dir))
        return EvalCaseResult(
            eval_id="eval_12_v2_7_compliance_triage",
            name="Mock Eval 12",
            passed=True,
            summary="PASS: mocked",
        )

    monkeypatch.setattr("evals.runner.run_eval12_compliance_triage", _fake_eval12)
    report = run_eval_suite(
        adapter=SimpleNamespace(),
        cache_dir=tmp_path,
        raw_dir=tmp_path,
        selected="12",
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == ["eval_12_v2_7_compliance_triage"]
    assert captured == [(tmp_path, tmp_path)]


def test_eval12_real_data_if_cached() -> None:
    required = (
        RAW_ROOT / "opendsm" / "hourly_data_0.parquet",
        CACHE_ROOT / "syracuse" / "daily_341_1_before.csv",
        CACHE_ROOT / "rmv2" / "daily_rmv2_1_pre.csv",
        CACHE_ROOT / "rmv2" / "daily_rmv2_1_post.csv",
        CACHE_ROOT / "bdg2" / "daily_Rat_office_Adele_2016.csv",
        CACHE_ROOT / "bdg2" / "daily_Rat_office_Adele_2017.csv",
        CACHE_ROOT / "bdg2" / "daily_Fox_office_Clayton_2016.csv",
        CACHE_ROOT / "bdg2" / "daily_Fox_office_Clayton_2017.csv",
    )
    if not all(p.exists() for p in required):
        pytest.skip("Real cached datasets not present in this environment.")

    res = run_eval12_compliance_triage(cache_dir=CACHE_ROOT, raw_dir=RAW_ROOT)
    assert res.passed is True, res.failures
    assert res.metrics["hourly_caveat_ok"] is True
    assert int(res.metrics["profiles_passed_ok"]) == 6
    assert int(res.metrics["profiles_failed_closed_ok"]) == 6
    assert res.metrics["syr_341_1_failed_closed"] is True
    assert int(res.metrics["rmv2_suppressed_breaks"]) > 0
    assert res.metrics["adele_nre_detected"] is True
    assert res.metrics["syr_raw_hashes_immutable"] is True
    assert res.metrics["checklist_unset_workspace_rejected"] is True
    assert int(res.metrics["checklist_traversal_blocked"]) == 3
    assert int(res.metrics["bdg2_grounding_en_ungrounded"]) == 0
    assert int(res.metrics["bdg2_grounding_fr_ungrounded"]) == 0
    assert res.metrics["bdg2_grounding_tamper_caught"] is True
