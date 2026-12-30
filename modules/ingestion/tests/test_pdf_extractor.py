"""Tests for hybrid two-stage PDF utility bill extraction using reportlab fixtures."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from contracts import EnergyUnit, Granularity, ProfileMeterFileInput, ToolStatus
from modules.ingestion import (
    ExtractedBillRow,
    PdfExtractionError,
    extract_utility_bill_pdf,
    profile_meter_file,
    profile_meter_file_tool,
    redact_account_numbers,
)


def _build_table_bill_pdf(
    path: Path,
    rows: list[list[str]],
    *,
    provider: str = "Empire State Electric Utility",
    account_number: str = "9988-7766-1234",
) -> Path:
    doc = SimpleDocTemplate(str(path), pagesize=letter)
    styles = getSampleStyleSheet()
    story: list[Any] = [
        Paragraph(f"Provider: {provider}", styles["Heading2"]),
        Paragraph(f"Account Number: {account_number}", styles["Normal"]),
        Spacer(1, 12),
    ]
    tbl = Table(rows)
    tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]
        )
    )
    story.append(tbl)
    doc.build(story)
    return path


def _build_scanned_like_pdf(path: Path, *, page_count: int = 1) -> Path:
    """Create a PDF with graphical content only and zero embedded text."""
    c = canvas.Canvas(str(path), pagesize=letter)
    for _ in range(page_count):
        c.setFillColorRGB(0.92, 0.92, 0.92)
        c.rect(50, 50, 500, 700, fill=1, stroke=1)
        c.setFillColorRGB(0.3, 0.3, 0.3)
        c.rect(80, 620, 440, 40, fill=1, stroke=0)
        c.showPage()
    c.save()
    return path


def _build_hybrid_pdf(path: Path) -> Path:
    """Create a 2-page PDF: page 1 born-digital text bill, page 2 scanned-like image page."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 740, "Provider: North Ridge Power")
    c.drawString(72, 720, "Account #: 4455667788")
    c.drawString(
        72,
        690,
        "2024-01-01 to 2024-02-01  1,050 kWh  Peak Demand: 21.5 kW  Cost: $152.00",
    )
    c.drawString(72, 670, "2024-02-01 to 2024-03-01  980 kWh  Peak Demand: 19.2 kW  Cost: $141.10")
    c.showPage()

    # Page 2 has graphics only (sparse/scanned)
    c.setFillColorRGB(0.9, 0.9, 0.9)
    c.rect(60, 60, 480, 680, fill=1, stroke=1)
    c.showPage()
    c.save()
    return path


def test_redact_account_numbers() -> None:
    redacted, count, token = redact_account_numbers("Account Number: 1234-5678-9012 due soon")
    assert count == 1
    assert token == "ACCT_001"
    assert "1234-5678" not in redacted
    assert "9012" not in redacted
    assert "ACCT_001" in redacted


def test_born_digital_table_pdf_full_pipeline_and_redaction(tmp_path: Path) -> None:
    table_rows = [["Service Start", "Service End", "Usage (kWh)", "Peak Demand (kW)", "Total Cost"]]
    for m in range(1, 13):
        next_y = 2024 if m < 12 else 2025
        next_m = m + 1 if m < 12 else 1
        table_rows.append(
            [
                f"2024-{m:02d}-01",
                f"{next_y}-{next_m:02d}-01",
                f"{1000 + m * 25}",
                f"{18.0 + m * 0.5:.1f}",
                f"${140 + m * 3}.50",
            ]
        )
    table_rows.append(["Total", "", "13950", "", "$1914.00"])

    pdf_path = _build_table_bill_pdf(tmp_path / "digital_bills.pdf", table_rows)
    result = extract_utility_bill_pdf(pdf_path)

    assert result.source_method == "pdfplumber"
    assert result.page_count == 1
    assert result.scanned_pages == ()
    assert result.needs_human_review is False
    assert result.account_number_redacted == "ACCT_001"
    assert result.provider_name == "Empire State Electric Utility"
    assert len(result.rows) == 12
    assert result.rows[0].peak_kw == pytest.approx(18.5)
    assert result.rows[0].total_cost == pytest.approx(143.5)
    assert result.rows[0].page_number == 1
    assert "9988-7766" not in (result.rows[0].raw_excerpt or "")
    assert "1234" not in (result.rows[0].raw_excerpt or "")

    profile = profile_meter_file(pdf_path)
    assert profile.granularity == Granularity.MONTHLY
    assert profile.detected_unit == EnergyUnit.KWH
    assert profile.sufficiency.passed is True
    assert profile.sufficiency.observed_billing_periods == 12
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[0].value == pytest.approx(1025.0)

    steps = {r.step for r in profile.audit_trail}
    assert "pdf_text_extraction" in steps
    assert "account_redaction" in steps
    # Raw account number must never leak into audit trail
    assert all("9988-7766" not in r.description for r in profile.audit_trail)


def test_born_digital_mixed_units_pdf(tmp_path: Path) -> None:
    table_rows = [
        ["Service Start", "Service End", "Usage", "Unit"],
        ["2024-01-01", "2024-02-01", "1.2", "MWh"],
        ["2024-02-01", "2024-03-01", "1100", "kWh"],
        ["2024-03-01", "2024-04-01", "950000", "Wh"],
        ["2024-04-01", "2024-05-01", "1050", "kWh"],
        ["2024-05-01", "2024-06-01", "1020", "kWh"],
        ["2024-06-01", "2024-07-01", "1.15", "MWh"],
    ]
    pdf_path = _build_table_bill_pdf(tmp_path / "mixed_units.pdf", table_rows)

    out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(pdf_path)))
    assert out.status == ToolStatus.INSUFFICIENT_DATA
    assert out.profile is not None
    assert out.profile.normalized_series is not None
    vals = [pt.value for pt in out.profile.normalized_series.points]
    assert vals == pytest.approx([1200.0, 1100.0, 950.0, 1050.0, 1020.0, 1150.0])
    assert out.profile.sufficiency.observed_billing_periods == 6
    assert out.profile.sufficiency.missing_calendar_months == (
        "2024-08",
        "2024-09",
        "2024-10",
        "2024-11",
        "2024-12",
    )


def test_born_digital_text_summary_block_pdf(tmp_path: Path) -> None:
    pdf_path = tmp_path / "summary_bill.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 740, "Utility: Metro Gas & Electric")
    c.drawString(72, 720, "Account Number: ACCT-55443322")
    c.drawString(72, 690, "Service Period: 2024-03-01 to 2024-04-01")
    c.drawString(72, 670, "Total Usage: 1,420 kWh")
    c.drawString(72, 650, "Peak Demand: 28.4 kW")
    c.drawString(72, 630, "Total Amount Due: $219.75")
    c.showPage()
    c.save()

    res = extract_utility_bill_pdf(pdf_path)
    assert res.source_method == "pdfplumber"
    assert res.provider_name == "Metro Gas & Electric"
    assert res.account_number_redacted == "ACCT_001"
    assert "55443322" not in (res.rows[0].raw_excerpt or "")
    assert len(res.rows) == 1
    assert res.rows[0].usage_value == pytest.approx(1420.0)
    assert res.rows[0].unit == "kWh"
    assert res.rows[0].peak_kw == pytest.approx(28.4)
    assert res.rows[0].total_cost == pytest.approx(219.75)

    profile = profile_meter_file(pdf_path)
    assert profile.granularity == Granularity.MONTHLY
    assert profile.sufficiency.passed is False
    assert profile.sufficiency.observed_billing_periods == 1


def test_scanned_pdf_fails_closed_without_vlm(tmp_path: Path) -> None:
    pdf_path = _build_scanned_like_pdf(tmp_path / "scanned.pdf", page_count=1)

    with pytest.raises(PdfExtractionError, match="needs_human_review=True") as exc_info:
        extract_utility_bill_pdf(pdf_path)
    assert exc_info.value.needs_human_review is True
    assert exc_info.value.scanned_pages == (1,)

    tool_out = profile_meter_file_tool(ProfileMeterFileInput(file_path=str(pdf_path)))
    assert tool_out.status == ToolStatus.ERROR
    assert tool_out.error_message is not None
    assert "needs_human_review=True" in tool_out.error_message


def test_scanned_pdf_vlm_fallback_renders_and_audits(tmp_path: Path) -> None:
    pdf_path = _build_scanned_like_pdf(tmp_path / "scanned_vlm.pdf", page_count=1)
    captured: list[tuple[int, tuple[int, int]]] = []

    def fake_vlm(
        page_image: Any,
        page_number: int,
        context: str,
    ) -> Sequence[ExtractedBillRow | Mapping[str, Any]]:
        captured.append((page_number, page_image.size))
        return [
            {
                "service_start": "2024-01-01",
                "service_end": "2024-02-01",
                "usage_value": 1150.0,
                "unit": "kWh",
                "account_number_redacted": "77889900",
                "provider_name": "Scanned Utility Co",
                "raw_excerpt": "Account Number: 77889900 Usage 1,150 kWh",
            },
            {
                "service_start": "2024-02-01",
                "service_end": "2024-03-01",
                "usage_value": 1080.0,
                "unit": "kWh",
            },
        ]

    profile = profile_meter_file(pdf_path, vlm_extractor=fake_vlm)
    assert len(captured) == 1
    assert captured[0][0] == 1
    # 200 DPI US Letter (8.5 x 11 in) -> ~1700 x 2200 px
    assert captured[0][1][0] >= 1600
    assert captured[0][1][1] >= 2100

    assert profile.granularity == Granularity.MONTHLY
    assert profile.normalized_series is not None
    assert [p.value for p in profile.normalized_series.points] == pytest.approx([1150.0, 1080.0])

    steps = {r.step for r in profile.audit_trail}
    assert "pdf_page_render" in steps
    assert "pdf_vlm_extraction" in steps
    assert "pdf_human_review_flag" in steps
    assert "account_redaction" in steps
    assert all("77889900" not in r.description for r in profile.audit_trail)


def test_hybrid_pdf_combines_stage1_and_stage2(tmp_path: Path) -> None:
    pdf_path = _build_hybrid_pdf(tmp_path / "hybrid.pdf")

    def fake_vlm(
        page_image: Any,
        page_number: int,
        context: str,
    ) -> Sequence[Mapping[str, Any]]:
        assert page_number == 2
        return [
            {
                "service_start": "2024-03-01",
                "service_end": "2024-04-01",
                "usage_value": 920.0,
                "unit": "kWh",
            }
        ]

    result = extract_utility_bill_pdf(pdf_path, vlm_extractor=fake_vlm)
    assert result.source_method == "hybrid"
    assert result.scanned_pages == (2,)
    assert result.needs_human_review is True
    assert len(result.rows) == 3
    assert [r.page_number for r in result.rows] == [1, 1, 2]
    assert [r.source_method for r in result.rows] == [
        "pdfplumber",
        "pdfplumber",
        "multimodal_vlm",
    ]


def test_vlm_invalid_schema_fails_closed(tmp_path: Path) -> None:
    pdf_path = _build_scanned_like_pdf(tmp_path / "bad_vlm.pdf", page_count=1)

    def bad_vlm(
        page_image: Any,
        page_number: int,
        context: str,
    ) -> Sequence[Mapping[str, Any]]:
        return [{"unexpected_field": 123}]

    with pytest.raises(PdfExtractionError, match="invalid bill row schema"):
        extract_utility_bill_pdf(pdf_path, vlm_extractor=bad_vlm)
