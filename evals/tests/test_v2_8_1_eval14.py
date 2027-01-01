"""Unit and end-to-end tests for Gate 2.8.1 (v2.8.1) Eval 14 (raw_ingestion)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.eval_14_v2_8_1_raw_ingestion import (
    evaluate_born_digital_zero_ocr,
    evaluate_corrupt_model_fail_closed,
    evaluate_forensic_preflight_rules,
    evaluate_mcp_live_cache_and_immutability,
    evaluate_offline_rapidocr_bilingual_and_garbled,
    evaluate_workspace_containment_and_mcpb,
    run_eval14_raw_ingestion,
)
from evals.metrics import EvalCaseResult
from evals.runner import _parse_args, run_eval_suite


def test_eval14_born_digital_zero_ocr(tmp_path: Path) -> None:
    errors, metrics = evaluate_born_digital_zero_ocr(tmp_path)
    assert errors == []
    assert metrics["born_digital_classification"] == "born_digital"
    assert int(metrics["born_digital_ocr_calls"]) == 0
    assert int(metrics["born_digital_rows"]) == 2


def test_eval14_offline_rapidocr_bilingual_and_garbled(tmp_path: Path) -> None:
    errors, metrics = evaluate_offline_rapidocr_bilingual_and_garbled(tmp_path)
    assert errors == []
    assert int(metrics["ocr_outbound_socket_calls"]) == 0
    assert metrics["scanned_hq_classification"] == "scanned_image_only"
    assert metrics["scanned_energir_classification"] == "scanned_image_only"
    assert metrics["garbled_classification"] == "garbled_text_layer"
    assert int(metrics["french_diacritic_tokens_matched"]) == int(
        metrics["french_diacritic_tokens_total"]
    )
    assert int(metrics["garbled_recovered_rows"]) == 3


def test_eval14_corrupt_model_fail_closed(tmp_path: Path) -> None:
    errors, metrics = evaluate_corrupt_model_fail_closed(tmp_path)
    assert errors == []
    assert metrics["corrupt_model_file_rejected"] is True
    assert metrics["corrupt_bundle_sha_rejected"] is True
    assert int(metrics["corrupt_model_socket_calls"]) == 0


def test_eval14_mcp_live_cache_and_immutability(tmp_path: Path) -> None:
    errors, metrics = evaluate_mcp_live_cache_and_immutability(tmp_path)
    assert errors == []
    assert int(metrics["mcp_cache_ocr_calls"]) == 1
    assert metrics["mcp_first_cache_hit"] is False
    assert metrics["mcp_profile_cache_hit"] is True
    assert metrics["mcp_second_cache_hit"] is True
    assert metrics["mcp_raw_immutable"] is True
    assert metrics["mcp_manifest_exists"] is True
    assert int(metrics["mcp_cache_socket_calls"]) == 0


def test_eval14_forensic_preflight_rules(tmp_path: Path) -> None:
    errors, metrics = evaluate_forensic_preflight_rules(tmp_path)
    assert errors == []
    assert int(metrics["forensic_rules_passed"]) == 8
    assert int(metrics["forensic_rules_total"]) == 8


def test_eval14_workspace_containment_and_mcpb(tmp_path: Path) -> None:
    errors, metrics = evaluate_workspace_containment_and_mcpb(tmp_path)
    assert errors == []
    assert metrics["containment_unset_rejected"] is True
    assert int(metrics["containment_traversal_rejected"]) == 3
    assert metrics["containment_remote_rejected"] is True
    assert metrics["mcpb_manifest_version"] == "0.4"
    assert metrics["mcpb_version"] == "2.8.2"
    assert metrics["mcpb_server_type"] == "uv"
    assert int(metrics["mcpb_tool_count"]) == 23
    assert metrics["mcpb_has_ocr_manifest"] is True
    assert int(metrics["mcpb_forbidden_entries"]) == 0


def test_runner_cli_and_dispatch_wire_eval14(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _parse_args(["--eval", "14"]).selected == "14"
    assert _parse_args(["--eval", "v2_8_1_raw_ingestion"]).selected == "v2_8_1_raw_ingestion"
    assert _parse_args(["--eval", "all"]).selected == "all"

    captured: list[tuple[Path, Path]] = []

    def _fake_eval14(
        *, cache_dir: Path = CACHE_ROOT, raw_dir: Path = RAW_ROOT
    ) -> EvalCaseResult:
        captured.append((cache_dir, raw_dir))
        return EvalCaseResult(
            eval_id="eval_14_v2_8_1_raw_ingestion",
            name="Mock Eval 14",
            passed=True,
            summary="PASS: mocked",
        )

    monkeypatch.setattr("evals.runner.run_eval14_raw_ingestion", _fake_eval14)
    report = run_eval_suite(
        adapter=SimpleNamespace(),
        cache_dir=tmp_path,
        raw_dir=tmp_path,
        selected="14",
    )
    assert report.passed is True
    assert [r.eval_id for r in report.results] == ["eval_14_v2_8_1_raw_ingestion"]
    assert captured == [(tmp_path, tmp_path)]


def test_eval14_end_to_end() -> None:
    res = run_eval14_raw_ingestion(cache_dir=CACHE_ROOT, raw_dir=RAW_ROOT)
    assert res.passed is True, res.failures
    assert int(res.metrics["born_digital_ocr_calls"]) == 0
    assert int(res.metrics["ocr_outbound_socket_calls"]) == 0
    assert int(res.metrics["mcp_cache_ocr_calls"]) == 1
    assert int(res.metrics["forensic_rules_passed"]) == 8
    assert int(res.metrics["mcpb_tool_count"]) == 23
    assert int(res.metrics["mcpb_forbidden_entries"]) == 0
