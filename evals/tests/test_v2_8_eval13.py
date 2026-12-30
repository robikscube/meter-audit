"""Unit and real-data integration tests for Gate 2.8 (v2.8.0) Eval 13."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult
from evals.runner import _parse_args, run_eval_suite
from evals.v2_8_evals import (
    HARD_SEP1865_BUDGET_BYTES,
    evaluate_eccc_pagination_and_gap_fill,
    evaluate_noaa_ghcnh_and_fallback_warning,
    evaluate_zero_pii_leakage,
    run_eval13_weather_privacy_sep1865,
)


def test_eval13_eccc_pagination_and_gap_fill_helper(tmp_path: Path) -> None:
    errors, metrics = evaluate_eccc_pagination_and_gap_fill(tmp_path)
    assert errors == []
    assert int(metrics["eccc_rows"]) >= 17_520
    assert int(metrics["eccc_primary_pages"]) >= 4
    assert metrics["eccc_source_tier"] == "ground_station_gap_filled"
    assert metrics["eccc_nasa_called"] is False
    assert float(metrics["eccc_coverage_pct"]) == 100.0


def test_eval13_noaa_ghcnh_and_fallback_warning_helper(tmp_path: Path) -> None:
    errors, metrics = evaluate_noaa_ghcnh_and_fallback_warning(tmp_path)
    assert errors == []
    assert int(metrics["isd_static_hits"]) == 0
    assert int(metrics["ghcnh_rows"]) >= 13_000
    assert int(metrics["ghcnh_http_calls"]) == 1
    assert metrics["ghcnh_sqlite_exists"] is True
    assert metrics["ghcnh_provider"] == "noaa_ghcnh"
    assert int(metrics["nasa_fallback_warnings_ok"]) == 2


def test_eval13_zero_pii_leakage_helper(tmp_path: Path) -> None:
    errors, metrics = evaluate_zero_pii_leakage(tmp_path)
    assert errors == []
    assert int(metrics["pii_leak_count"]) == 0
    assert metrics["pii_token_map_persisted"] is True
    assert metrics["pii_raw_immutable"] is True
    assert metrics["pii_token_map_rel_path"] == "logs/pii_token_map.json"


def test_runner_cli_and_dispatch_wire_eval13(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _parse_args(["--eval", "13"]).selected == "13"
    assert (
        _parse_args(["--eval", "v2_8_weather_privacy_sep1865"]).selected
        == "v2_8_weather_privacy_sep1865"
    )
    assert _parse_args(["--eval", "all"]).selected == "all"

    captured: list[tuple[Path, Path]] = []

    def _fake_eval13(
        *, cache_dir: Path = CACHE_ROOT, raw_dir: Path = RAW_ROOT
    ) -> EvalCaseResult:
        captured.append((cache_dir, raw_dir))
        return EvalCaseResult(
            eval_id="eval_13_v2_8_weather_privacy_sep1865",
            name="Mock Eval 13",
            passed=True,
            summary="PASS: mocked",
        )

    monkeypatch.setattr("evals.runner.run_eval13_weather_privacy_sep1865", _fake_eval13)
    report = run_eval_suite(
        adapter=SimpleNamespace(),
        cache_dir=tmp_path,
        raw_dir=tmp_path,
        selected="13",
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == ["eval_13_v2_8_weather_privacy_sep1865"]
    assert captured == [(tmp_path, tmp_path)]


def test_eval13_real_bdg2_hourly_or_fixture() -> None:
    res = run_eval13_weather_privacy_sep1865(cache_dir=CACHE_ROOT, raw_dir=RAW_ROOT)
    assert res.passed is True, res.failures
    assert int(res.metrics["compare_payload_bytes"]) < HARD_SEP1865_BUDGET_BYTES
    assert int(res.metrics["exploratory_payload_bytes"]) < HARD_SEP1865_BUDGET_BYTES
    assert int(res.metrics["review_board_payload_bytes"]) < HARD_SEP1865_BUDGET_BYTES
    assert int(res.metrics["paginate_p1_bytes"]) < HARD_SEP1865_BUDGET_BYTES
    assert int(res.metrics["paginate_p2_bytes"]) < HARD_SEP1865_BUDGET_BYTES
    assert res.metrics["review_board_full_res_available"] is True
    assert res.metrics["review_board_aggregation_level"] != "raw"
    assert int(res.metrics["csp_invariant_issues"]) == 0
    assert int(res.metrics["exports_written_ok"]) == 2
    assert res.metrics["exploratory_export_blocked"] is True
