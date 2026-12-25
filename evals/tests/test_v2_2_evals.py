"""Unit and real-data tests for Gate 2.2 (v2.2.0) Eval 9."""

from __future__ import annotations

from pathlib import Path

from evals.datasets.manifest import CACHE_ROOT
from evals.v2_2_evals import find_exploratory_leaks, run_eval9_pre_post_comparison


def test_find_exploratory_leaks_allows_weather_deltas_only() -> None:
    clean = {
        "audit_status": "NOT_AUDIT_READY",
        "raw_points": [{"timestamp": "2022-01-01T00:00:00Z", "observed_value": 10.0}],
        "weather_comparison": {
            "mean_temp_delta_c": 1.2,
            "hdd_18c_delta": -50.0,
            "cdd_18c_delta": 10.0,
        },
    }
    assert find_exploratory_leaks(clean) == []


def test_find_exploratory_leaks_catches_nested_savings_and_energy_deltas() -> None:
    dirty = {
        "raw_points": [{"counterfactual_value": 12.3}],
        "meta": {"energy_delta_kwh": -4.5},
        "weather_comparison": {
            "mean_temp_delta_c": 0.5,
            "savings_pct": 12.0,
            "arbitrary_delta": 1.0,
        },
    }
    leaks = find_exploratory_leaks(dirty)
    assert any("counterfactual_value" in leak for leak in leaks)
    assert any("energy_delta_kwh" in leak for leak in leaks)
    assert any("savings_pct" in leak for leak in leaks)
    assert any("arbitrary_delta" in leak for leak in leaks)
    assert not any("mean_temp_delta_c" in leak for leak in leaks)


def test_eval9_missing_files_fails_closed(tmp_path: Path) -> None:
    res = run_eval9_pre_post_comparison(cache_dir=tmp_path)
    assert res.passed is False
    assert res.eval_id == "eval_9_v2_2_comparison"


def test_eval9_real_data_if_cached() -> None:
    if (
        (CACHE_ROOT / "syracuse" / "daily_341_1_before.csv").exists()
        and (CACHE_ROOT / "syracuse" / "daily_341_1_after.csv").exists()
        and (CACHE_ROOT / "opendsm" / "daily_opendsm_110596_baseline.csv").exists()
        and (CACHE_ROOT / "opendsm" / "daily_opendsm_110596_reporting.csv").exists()
    ):
        res = run_eval9_pre_post_comparison(cache_dir=CACHE_ROOT)
        assert res.passed is True, res.failures
        assert res.metrics["syr_audit_ready"] is False
        assert res.metrics["syr_status"] == "insufficient_data"
        assert int(res.metrics["syr_exploratory_leak_count"]) == 0
        assert int(res.metrics["syr_export_403_verified"]) == 3
        assert int(res.metrics["syr_noweather_dropout_nulled_days"]) == 57
        assert int(res.metrics["syr_noweather_warm_preserved_days"]) == 82
        assert res.metrics["full_is_partial"] is False
        assert float(res.metrics["full_cf_parity_max_delta"]) <= 1e-6
        assert res.metrics["partial_is_partial"] is True
        assert float(res.metrics["partial_cf_parity_max_delta"]) <= 1e-6
        assert res.metrics["full_en_grounding_passed"] is True
        assert res.metrics["full_fr_grounding_passed"] is True
        assert res.metrics["partial_en_grounding_passed"] is True
        assert res.metrics["partial_fr_grounding_passed"] is True
