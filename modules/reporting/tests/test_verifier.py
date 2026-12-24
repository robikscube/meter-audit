"""Unit tests for the strict automated Number-Grounding Verifier.

Includes deliberate hallucinated-number, sign-flip, coarse-rounding,
field-swap, missing-claim, and invented-date tests that the verifier MUST catch.
"""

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
from modules.reporting.service import build_executive_report
from modules.reporting.verifier import (
    GroundingVerificationError,
    assert_report_grounded,
    verify_report_grounding,
)


@pytest.fixture
def clean_payload(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> ExecutiveReportPayload:
    return build_executive_report(
        report_id="report-001",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        strict=True,
    )


def test_clean_report_passes_verification(clean_payload: ExecutiveReportPayload) -> None:
    result = verify_report_grounding(clean_payload)
    assert result.passed is True
    assert result.violations == ()
    assert result.checked_claim_count == len(clean_payload.grounded_claims)
    assert result.checked_markdown_number_count > 0
    assert result.checked_html_number_count > 0
    assert all(claim.verified for claim in result.verified_claims)
    # assert_report_grounded returns result without raising.
    assert assert_report_grounded(clean_payload).passed is True


def test_deliberate_hallucinated_number_in_markdown_caught(
    clean_payload: ExecutiveReportPayload,
) -> None:
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report
            + "\n- Executive note: estimated bonus savings of 750.0 kWh.\n",
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    assert any(
        v.code == "ungrounded_number_in_markdown" and v.offending_text == "750.0"
        for v in result.violations
    )
    with pytest.raises(GroundingVerificationError, match="750.0"):
        assert_report_grounded(tampered)


def test_deliberate_altered_savings_in_markdown_caught(
    clean_payload: ExecutiveReportPayload,
) -> None:
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report.replace("569.5 kWh", "599.5 kWh"),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    codes = {v.code for v in result.violations}
    assert "claim_missing_in_markdown" in codes
    assert "ungrounded_number_in_markdown" in codes


def test_deliberate_hallucinated_percentage_in_html_caught(
    clean_payload: ExecutiveReportPayload,
) -> None:
    tampered = clean_payload.model_copy(
        update={
            "html_report": clean_payload.html_report.replace("18.98%", "25.00%"),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    codes = {v.code for v in result.violations}
    assert "claim_missing_in_html" in codes
    assert "ungrounded_number_in_html" in codes


def test_sign_flip_hallucination_caught(clean_payload: ExecutiveReportPayload) -> None:
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report.replace("-0.8%", "+0.8%"),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    codes = {v.code for v in result.violations}
    assert "claim_missing_in_markdown" in codes
    assert "ungrounded_number_in_markdown" in codes


def test_coarse_rounding_hallucination_caught(clean_payload: ExecutiveReportPayload) -> None:
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report.replace("569.5 kWh", "570 kWh"),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    assert any(
        v.code == "ungrounded_number_in_markdown" and v.offending_text == "570"
        for v in result.violations
    )


def test_currency_rounding_precision_boundary(clean_payload: ExecutiveReportPayload) -> None:
    # $85.425 rounded half-up to $85.43 is already in clean_payload and passes.
    assert verify_report_grounding(clean_payload).passed is True

    # $85.44 deviates beyond half-ulp (0.015 > 0.005) and MUST fail.
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report.replace("$85.43", "$85.44"),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    assert any(
        v.code == "ungrounded_number_in_markdown" and v.offending_text == "$85.44"
        for v in result.violations
    )


def test_tampered_claim_expected_value_and_rendered_text_caught(
    clean_payload: ExecutiveReportPayload,
) -> None:
    claims = list(clean_payload.grounded_claims)
    claims[0] = claims[0].model_copy(update={"expected_value": 9999.0})
    claims[1] = claims[1].model_copy(update={"rendered_text": "999.9 kWh"})
    tampered = clean_payload.model_copy(
        update={
            "grounded_claims": tuple(claims),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    codes = {v.code for v in result.violations}
    assert "expected_value_mismatch" in codes
    assert "rendered_value_mismatch" in codes
    assert result.verified_claims[0].verified is False
    assert result.verified_claims[1].verified is False


def test_missing_source_field_caught(clean_payload: ExecutiveReportPayload) -> None:
    claims = list(clean_payload.grounded_claims)
    claims[0] = claims[0].model_copy(update={"source_field": "nonexistent_metric"})
    tampered = clean_payload.model_copy(
        update={
            "grounded_claims": tuple(claims),
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    assert any(v.code == "missing_source_field" for v in result.violations)


def test_hallucinated_date_caught(clean_payload: ExecutiveReportPayload) -> None:
    tampered = clean_payload.model_copy(
        update={
            "markdown_report": clean_payload.markdown_report
            + "\n- Next audit scheduled: 2029-12-31.\n",
            "grounding_passed": False,
        }
    )
    result = verify_report_grounding(tampered)
    assert result.passed is False
    assert any(
        v.code == "ungrounded_date_in_markdown" and v.offending_text == "2029-12-31"
        for v in result.violations
    )


def test_html_style_script_svg_and_base64_do_not_trigger_false_positives(
    clean_payload: ExecutiveReportPayload,
) -> None:
    injected_html = clean_payload.html_report.replace(
        "</head>",
        "<style>.extra { width: 999px; height: 444px; }</style>"
        "<script>const x = 123456;</script></head>",
    ).replace(
        "</main>",
        "<svg width='120' height='80'><text>88888</text></svg></main>",
    )
    payload = clean_payload.model_copy(update={"html_report": injected_html})
    assert "data:image/png;base64," in payload.html_report
    result = verify_report_grounding(payload)
    assert result.passed is True
    assert result.violations == ()
