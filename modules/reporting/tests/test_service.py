"""End-to-end unit tests for the reporting service orchestration layer."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from contracts import (
    ExecutiveReportPayload,
    GoodnessOfFitResult,
    MeterProfile,
    SavingsResult,
)
from modules.reporting import (
    GroundingVerificationError,
    build_executive_report,
    process_report_payload,
)


def test_build_executive_report_roundtrip(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    payload = build_executive_report(
        report_id="report-e2e-01",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        strict=True,
    )

    assert payload.grounding_passed is True
    assert len(payload.charts) == 1
    assert Path(payload.charts[0].file_path).is_file()

    # Full JSON round-trip against the frozen contract schema.
    json_str = payload.model_dump_json()
    reloaded = ExecutiveReportPayload.model_validate_json(json_str)
    assert reloaded == payload


def test_process_report_payload_rerender(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    initial = build_executive_report(
        report_id="report-proc-01",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "initial",
        generated_at=sample_timestamp,
    )
    processed = process_report_payload(
        initial,
        output_dir=tmp_path / "rebuilt",
        regenerate_chart=True,
        rerender_report=True,
        chart_format="svg",
        strict=True,
    )

    assert processed.grounding_passed is True
    assert processed.charts[0].mime_type == "image/svg+xml"
    assert Path(processed.charts[0].file_path).is_file()
    assert "data:image/svg+xml;base64," in processed.html_report


def test_process_report_payload_catches_hallucination_strict_and_non_strict(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    initial = build_executive_report(
        report_id="report-hallucinated",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
    )
    hallucinated = initial.model_copy(
        update={
            "markdown_report": initial.markdown_report.replace("569.5 kWh", "812.3 kWh"),
            "grounding_passed": False,
        }
    )

    with pytest.raises(GroundingVerificationError):
        process_report_payload(
            hallucinated,
            output_dir=tmp_path,
            regenerate_chart=False,
            rerender_report=False,
            strict=True,
        )

    flagged = process_report_payload(
        hallucinated,
        output_dir=tmp_path,
        regenerate_chart=False,
        rerender_report=False,
        strict=False,
    )
    assert flagged.grounding_passed is False
    assert any(not claim.verified for claim in flagged.grounded_claims)


def test_negative_savings_and_failing_g14_end_to_end_grounds_cleanly(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    failing_goodness_of_fit: GoodnessOfFitResult,
    negative_savings: SavingsResult,
) -> None:
    payload = build_executive_report(
        report_id="report-neg-01",
        site_id="site-control-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=failing_goodness_of_fit,
        savings=negative_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        strict=True,
    )
    assert payload.grounding_passed is True
    assert "-250.5 kWh" in payload.markdown_report
    assert "-$37.58" in payload.markdown_report
    assert "-6.4%" in payload.markdown_report
