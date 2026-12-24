"""Grounded executive PDF exporter built on ReportLab Platypus.

Enforces two hard safety gates before writing any bytes to disk:
1. Structural refusal of non-audit-ready payloads (e.g., ``ExploratoryTrendPayload``).
2. Automated Number-Grounding Verification (``verify_report_grounding``): raises
   ``GroundingVerificationError`` and writes nothing when any claim or free-text
   number/date fails deterministic contract verification.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.lib.units import inch  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    HRFlowable,
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from contracts import (
    ChartArtifact,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    NreDetectionResult,
)
from modules.reporting.charts import (
    generate_actual_vs_counterfactual_chart,
    generate_nre_residuals_chart,
)
from modules.reporting.templates import (
    _executive_bullets,
    _format_confidence_pct,
    format_currency,
    format_metric_number,
)
from modules.reporting.verifier import GroundingVerificationError, verify_report_grounding

_NAVY = colors.HexColor("#0F172A")
_SLATE = colors.HexColor("#475569")
_MUTED = colors.HexColor("#64748B")
_BORDER = colors.HexColor("#CBD5E1")
_LIGHT_BG = colors.HexColor("#F8FAFC")
_HEADER_BG = colors.HexColor("#F1F5F9")
_PASS_BG = colors.HexColor("#DCFCE7")
_PASS_FG = colors.HexColor("#166534")
_FAIL_BG = colors.HexColor("#FEE2E2")
_FAIL_FG = colors.HexColor("#991B1B")
_WARN_BG = colors.HexColor("#FEF3C7")
_WARN_FG = colors.HexColor("#92400E")


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&#39;"})


def _resolve_png_chart(
    chart: ChartArtifact,
    payload: ExecutiveReportPayload,
    tmp_dir: Path,
    *,
    nre_result: NreDetectionResult | None = None,
) -> Path | None:
    """Return a readable PNG path for embedding, re-rendering SVG/missing assets."""
    src = Path(chart.file_path)
    if chart.mime_type == "image/png" and src.is_file() and src.stat().st_size > 0:
        return src

    if chart.chart_type == "actual_vs_counterfactual":
        fallback = tmp_dir / f"{payload.report_id}_actual_vs_cf.png"
        generate_actual_vs_counterfactual_chart(
            payload.savings,
            fallback,
            site_id=payload.site_id,
            image_format="png",
        )
        return fallback

    if chart.chart_type == "nre_residuals" and nre_result is not None:
        fallback = tmp_dir / f"{payload.report_id}_nre_residuals.png"
        generate_nre_residuals_chart(
            nre_result,
            payload.savings,
            fallback,
            site_id=payload.site_id,
            image_format="png",
        )
        return fallback

    return None


def _draw_footer(canvas: Any, doc: Any, report_id: str, badge_text: str) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(_MUTED)
    y = 0.34 * inch
    canvas.drawString(0.5 * inch, y, f"meter-audit  |  Report {report_id}  |  {badge_text}")
    canvas.drawRightString(letter[0] - 0.5 * inch, y, f"Page {doc.page}")
    canvas.restoreState()


def export_executive_pdf(
    payload: ExecutiveReportPayload,
    output_path: Path | str,
    *,
    nre_result: NreDetectionResult | None = None,
) -> Path:
    """Render a deterministic, number-grounded executive M&V 2.0 PDF report.

    Raises
    ------
    TypeError
        If ``payload`` is an ``ExploratoryTrendPayload`` or otherwise not an
        ``ExecutiveReportPayload``.
    GroundingVerificationError
        If ``verify_report_grounding(payload, nre_result=nre_result)`` fails.
    """
    if isinstance(payload, ExploratoryTrendPayload):
        raise TypeError(
            "Refusing to export certified executive PDF for non-audit-ready "
            "ExploratoryTrendPayload (NOT AUDIT-READY — INSUFFICIENT BASELINE DATA)."
        )
    if not isinstance(payload, ExecutiveReportPayload):
        raise TypeError(
            f"Expected ExecutiveReportPayload for PDF export, got {type(payload).__name__}."
        )

    verification = verify_report_grounding(payload, nre_result=nre_result)
    if not verification.passed:
        raise GroundingVerificationError(verification)

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "MvTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=15.5,
        leading=19,
        textColor=_NAVY,
        spaceAfter=2,
    )
    meta_style = ParagraphStyle(
        "MvMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.8,
        leading=10.5,
        textColor=_SLATE,
    )
    section_style = ParagraphStyle(
        "MvSection",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=9.2,
        leading=12,
        textColor=_NAVY,
        spaceBefore=10,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "MvBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.4,
        leading=11.5,
        textColor=_NAVY,
    )
    bullet_style = ParagraphStyle(
        "MvBullet",
        parent=body_style,
        leftIndent=10,
        bulletIndent=2,
        spaceAfter=2,
    )
    cell_style = ParagraphStyle(
        "MvCell",
        parent=body_style,
        fontSize=7.7,
        leading=9.8,
    )
    cell_bold_style = ParagraphStyle(
        "MvCellBold",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )
    caption_style = ParagraphStyle(
        "MvCaption",
        parent=meta_style,
        fontSize=7.3,
        alignment=1,
        textColor=_MUTED,
        spaceAfter=4,
    )
    kpi_label_style = ParagraphStyle(
        "MvKpiLabel",
        parent=meta_style,
        fontName="Helvetica-Bold",
        fontSize=6.8,
        leading=8.5,
        textColor=_MUTED,
    )
    kpi_value_style = ParagraphStyle(
        "MvKpiValue",
        parent=title_style,
        fontSize=12.0,
        leading=14.5,
        spaceAfter=1,
    )
    kpi_sub_style = ParagraphStyle(
        "MvKpiSub",
        parent=meta_style,
        fontSize=6.9,
        leading=8.5,
        textColor=_SLATE,
    )

    fit = payload.goodness_of_fit
    sav = payload.savings
    profile = payload.meter_profile
    unit = sav.unit.value
    conf_str = _format_confidence_pct(sav.confidence_level)
    content_width = letter[0] - 1.0 * inch  # 7.5 in

    story: list[Any] = []

    # 1. Header + Status Badges
    g14_text = "ASHRAE G14 PASS" if fit.passes_ashrae_g14 else "ASHRAE G14 FAIL"
    g14_bg, g14_fg = (_PASS_BG, _PASS_FG) if fit.passes_ashrae_g14 else (_FAIL_BG, _FAIL_FG)
    sig_text = "STATISTICALLY SIGNIFICANT" if sav.statistically_significant else "NOT SIGNIFICANT"
    sig_bg, sig_fg = (_PASS_BG, _PASS_FG) if sav.statistically_significant else (_WARN_BG, _WARN_FG)

    header_left = [
        Paragraph("Executive M&amp;V 2.0 Retrofit Savings Report", title_style),
        Paragraph(
            f"Site: <b>{_esc(payload.site_id)}</b>  |  "
            f"Report ID: {_esc(payload.report_id)}  |  "
            f"Model: {_esc(sav.baseline_model_id)}  |  "
            f"Generated: {_esc(payload.generated_at.isoformat())}",
            meta_style,
        ),
        Paragraph(
            f"Reporting Period: {_esc(sav.reporting_start.isoformat())} to "
            f"{_esc(sav.reporting_end.isoformat())}  |  "
            f"Granularity: {_esc(fit.granularity.value)}  |  Unit: {_esc(unit)}",
            meta_style,
        ),
    ]
    badge_table = Table(
        [
            [
                Paragraph(
                    f'<font color="{g14_fg.hexval()}"><b>{g14_text}</b></font>',
                    ParagraphStyle("B1", parent=cell_style, fontSize=6.8, alignment=1),
                )
            ],
            [
                Paragraph(
                    f'<font color="{sig_fg.hexval()}"><b>{sig_text}</b></font>',
                    ParagraphStyle("B2", parent=cell_style, fontSize=6.6, alignment=1),
                )
            ],
        ],
        colWidths=[1.65 * inch],
    )
    badge_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), g14_bg),
                ("BACKGROUND", (0, 1), (0, 1), sig_bg),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("ROWBACKGROUNDS", (0, 0), (-1, -1), [g14_bg, sig_bg]),
                ("BOX", (0, 0), (0, 0), 0.5, g14_fg),
                ("BOX", (0, 1), (0, 1), 0.5, sig_fg),
            ]
        )
    )
    header_tbl = Table(
        [[header_left, badge_table]],
        colWidths=[content_width - 1.75 * inch, 1.75 * inch],
    )
    header_tbl.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(header_tbl)
    story.append(HRFlowable(width="100%", thickness=1.4, color=_NAVY, spaceAfter=8))

    # 2. Grounding Audit Badge Bar
    badge_text = (
        f"GROUNDING VERIFIED — PASS ({verification.checked_claim_count}/"
        f"{verification.checked_claim_count} claims verified; "
        f"{verification.checked_markdown_number_count} MD / "
        f"{verification.checked_html_number_count} HTML numbers audited)"
    )
    audit_bar = Table(
        [[Paragraph(f'<font color="#166534"><b>{_esc(badge_text)}</b></font>', cell_style)]],
        colWidths=[content_width],
    )
    audit_bar.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _PASS_BG),
                ("BOX", (0, 0), (-1, -1), 0.6, _PASS_FG),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(audit_bar)
    story.append(Spacer(1, 8))

    # 3. Executive KPI Cards
    kpis: list[tuple[str, str, str]] = [
        (
            "AVOIDED ENERGY",
            f"{format_metric_number(sav.avoided_kwh)} {unit}",
            f"{format_metric_number(sav.savings_pct)}% vs. baseline",
        ),
        (
            "UNCERTAINTY",
            f"±{format_metric_number(sav.uncertainty_pct)}%",
            f"{conf_str} confidence",
        ),
        (
            "BASELINE CV(RMSE)",
            f"{format_metric_number(fit.cv_rmse)}%",
            f"limit <= {format_metric_number(fit.thresholds.max_cv_rmse)}%",
        ),
    ]
    if sav.cost_saved is not None:
        sub = (
            f"tariff {sav.tariff_id}"
            if sav.tariff_id is not None
            else (
                f"at ${format_metric_number(sav.rate_per_kwh)}/{unit}"
                if sav.rate_per_kwh is not None
                else "utility cost impact"
            )
        )
        kpis.append(("COST SAVED", format_currency(sav.cost_saved), sub))
    elif sav.co2_saved_kg is not None:
        sub = (
            f"{sav.emission_factor_metadata.region_code}"
            if sav.emission_factor_metadata is not None
            else "emissions impact"
        )
        kpis.append(("CO2 AVOIDED", f"{format_metric_number(sav.co2_saved_kg)} kg", sub))
    else:
        kpis.append(
            (
                "COUNTERFACTUAL",
                f"{format_metric_number(sav.counterfactual_kwh)} {unit}",
                f"Actual: {format_metric_number(sav.actual_kwh)} {unit}",
            )
        )

    kpi_cells = [
        [
            Paragraph(_esc(lbl), kpi_label_style),
            Paragraph(_esc(val), kpi_value_style),
            Paragraph(_esc(sub), kpi_sub_style),
        ]
        for lbl, val, sub in kpis
    ]
    kpi_tbl = Table([kpi_cells], colWidths=[content_width / 4.0] * 4)
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), _LIGHT_BG),
                ("BOX", (0, 0), (0, 0), 0.6, _BORDER),
                ("BOX", (1, 0), (1, 0), 0.6, _BORDER),
                ("BOX", (2, 0), (2, 0), 0.6, _BORDER),
                ("BOX", (3, 0), (3, 0), 0.6, _BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(kpi_tbl)

    # 4. Executive Summary
    story.append(Paragraph("EXECUTIVE SUMMARY", section_style))
    for bullet in _executive_bullets(fit, sav):
        story.append(Paragraph(_esc(bullet), bullet_style, bulletText="•"))

    # 5. Embedded Chart(s)
    with tempfile.TemporaryDirectory(prefix="meter_audit_pdf_") as tmp_name:
        tmp_dir = Path(tmp_name)
        chart_items: list[tuple[Path, str]] = []
        has_nre_chart = False
        for chart in payload.charts:
            if chart.chart_type == "nre_residuals":
                has_nre_chart = True
            png_path = _resolve_png_chart(chart, payload, tmp_dir, nre_result=nre_result)
            if png_path is not None:
                chart_items.append((png_path, chart.caption))

        if chart_items:
            heading = (
                "VERIFICATION & DIAGNOSTIC CHARTS"
                if len(chart_items) > 1
                else "ACTUAL VS. COUNTERFACTUAL BASELINE"
            )
            story.append(Paragraph(heading, section_style))
            for png_path, caption in chart_items:
                img = Image(str(png_path))
                aspect = img.imageHeight / img.imageWidth if img.imageWidth else 0.5
                draw_w = min(content_width, 7.25 * inch)
                img.drawWidth = draw_w
                img.drawHeight = draw_w * aspect
                img.hAlign = "CENTER"
                story.append(img)
                story.append(Paragraph(_esc(caption), caption_style))

        # 6. Side-by-side Headline Savings & ASHRAE G14 Reliability
        savings_rows: list[list[Any]] = [
            [Paragraph("Metric", cell_bold_style), Paragraph("Value", cell_bold_style)],
            ["Counterfactual Baseline", f"{format_metric_number(sav.counterfactual_kwh)} {unit}"],
            ["Actual Consumption", f"{format_metric_number(sav.actual_kwh)} {unit}"],
            ["Avoided Energy", f"{format_metric_number(sav.avoided_kwh)} {unit}"],
            ["Relative Savings", f"{format_metric_number(sav.savings_pct)}%"],
            [f"Uncertainty ({conf_str})", f"±{format_metric_number(sav.uncertainty_pct)}%"],
            ["Statistically Significant", "Yes" if sav.statistically_significant else "No"],
        ]
        if sav.tariff_id is not None:
            savings_rows.append(["Tariff Schedule ID", sav.tariff_id])
        if sav.rate_per_kwh is not None:
            savings_rows.append(
                ["Energy Rate", f"${format_metric_number(sav.rate_per_kwh)}/{unit}"]
            )
        if sav.energy_cost_saved is not None:
            savings_rows.append(["Energy Cost Saved", format_currency(sav.energy_cost_saved)])
        if sav.demand_cost_saved is not None:
            savings_rows.append(["Demand Cost Saved", format_currency(sav.demand_cost_saved)])
        if sav.cost_saved is not None:
            savings_rows.append(["Cost Saved", format_currency(sav.cost_saved)])
        if sav.co2_factor_kg_per_kwh is not None:
            savings_rows.append(
                ["CO2 Factor", f"{format_metric_number(sav.co2_factor_kg_per_kwh)} kg CO2/{unit}"]
            )
        if sav.co2_saved_kg is not None:
            savings_rows.append(["CO2 Avoided", f"{format_metric_number(sav.co2_saved_kg)} kg CO2"])

        min_r2_txt = (
            f">= {format_metric_number(fit.thresholds.min_r_squared)}"
            if fit.thresholds.min_r_squared is not None
            else "Informational"
        )
        fit_rows: list[list[Any]] = [
            [
                Paragraph("Metric", cell_bold_style),
                Paragraph("Observed", cell_bold_style),
                Paragraph("Threshold", cell_bold_style),
            ],
            [
                "CV(RMSE)",
                f"{format_metric_number(fit.cv_rmse)}%",
                f"<= {format_metric_number(fit.thresholds.max_cv_rmse)}%",
            ],
            [
                "NMBE",
                f"{format_metric_number(fit.nmbe)}%",
                f"abs <= {format_metric_number(fit.thresholds.max_abs_nmbe)}%",
            ],
            ["R²", format_metric_number(fit.r_squared), min_r2_txt],
            ["Observations", format_metric_number(fit.n_observations), fit.granularity.value],
        ]

        sub_tbl_style = TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG),
                ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 7.6),
                ("TEXTCOLOR", (0, 0), (-1, -1), _NAVY),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
        sav_tbl = Table(savings_rows, colWidths=[1.95 * inch, 1.65 * inch])
        sav_tbl.setStyle(sub_tbl_style)
        fit_tbl = Table(fit_rows, colWidths=[1.15 * inch, 1.1 * inch, 1.4 * inch])
        fit_tbl.setStyle(sub_tbl_style)

        story.append(Spacer(1, 4))
        two_col = Table(
            [
                [
                    [Paragraph("HEADLINE SAVINGS SUMMARY", section_style), sav_tbl],
                    [Paragraph("BASELINE RELIABILITY (ASHRAE G14)", section_style), fit_tbl],
                ]
            ],
            colWidths=[3.72 * inch, 3.78 * inch],
        )
        two_col.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (0, 0), 10),
                ]
            )
        )
        story.append(two_col)

        # Optional V2 Provenance Block
        if sav.emission_factor_metadata is not None or sav.tariff_id is not None:
            story.append(Paragraph("TARIFF & EMISSION-FACTOR PROVENANCE", section_style))
            prov_lines: list[str] = []
            if sav.tariff_id is not None:
                parts = [f"<b>Tariff Schedule:</b> {_esc(sav.tariff_id)}"]
                if sav.energy_cost_saved is not None:
                    parts.append(f"Energy Cost Saved: {format_currency(sav.energy_cost_saved)}")
                if sav.demand_cost_saved is not None:
                    parts.append(f"Demand Cost Saved: {format_currency(sav.demand_cost_saved)}")
                prov_lines.append("  |  ".join(parts))
            if sav.emission_factor_metadata is not None:
                ef = sav.emission_factor_metadata
                prov_lines.append(
                    f"<b>Emission Factor:</b> {_esc(ef.source)} {_esc(ef.edition)} "
                    f"(region {_esc(ef.region_code)}, {ef.country_code}, "
                    f"effective {ef.effective_year}): "
                    f"{format_metric_number(ef.kg_co2e_per_kwh)} kg CO2e/{_esc(unit)} — "
                    f"{_esc(ef.attribution)}"
                )
            prov_tbl = Table(
                [[Paragraph("<br/>".join(prov_lines), cell_style)]],
                colWidths=[content_width],
            )
            prov_tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), _LIGHT_BG),
                        ("BOX", (0, 0), (-1, -1), 0.5, _BORDER),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ]
                )
            )
            story.append(prov_tbl)

        if fit.diagnostic_flags:
            story.append(Spacer(1, 5))
            flag_text = "<b>Diagnostic Flags:</b> " + "; ".join(
                _esc(flag) for flag in fit.diagnostic_flags
            )
            flag_tbl = Table([[Paragraph(flag_text, cell_style)]], colWidths=[content_width])
            flag_tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), _WARN_BG),
                        ("LINEBEFORE", (0, 0), (0, -1), 2.5, _WARN_FG),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ]
                )
            )
            story.append(flag_tbl)

        # 7. Period-by-Period Comparison Table
        story.append(Paragraph("PERIOD-BY-PERIOD COMPARISON", section_style))
        monthly_data: list[list[Any]] = [
            [
                Paragraph("Period", cell_bold_style),
                Paragraph(f"Counterfactual ({_esc(unit)})", cell_bold_style),
                Paragraph(f"Actual ({_esc(unit)})", cell_bold_style),
                Paragraph(f"Avoided ({_esc(unit)})", cell_bold_style),
                Paragraph("Avg Temp (°C)", cell_bold_style),
            ]
        ]
        for row in sav.monthly_comparison:
            temp_txt = (
                format_metric_number(row.avg_temperature_c)
                if row.avg_temperature_c is not None
                else "N/A"
            )
            monthly_data.append(
                [
                    row.period_start.strftime("%Y-%m"),
                    format_metric_number(row.counterfactual_kwh),
                    format_metric_number(row.actual_kwh),
                    format_metric_number(row.avoided_kwh),
                    temp_txt,
                ]
            )
        monthly_tbl = Table(
            monthly_data,
            colWidths=[1.3 * inch, 1.65 * inch, 1.55 * inch, 1.55 * inch, 1.45 * inch],
            repeatRows=1,
        )
        monthly_tbl.setStyle(sub_tbl_style)
        story.append(monthly_tbl)

        # 8. Optional NRE Change-Point Screening Appendix
        if nre_result is not None:
            story.append(Paragraph("APPENDIX: NON-ROUTINE EVENT (NRE) SCREENING", section_style))
            story.append(
                Paragraph(
                    f"<b>Method:</b> {_esc(nre_result.method)}  |  "
                    f"<b>Penalty:</b> {format_metric_number(nre_result.penalty_value)}  |  "
                    f"<b>Min Segment:</b> {format_metric_number(nre_result.min_segment_size)}  |  "
                    f"<b>Observations:</b> {format_metric_number(nre_result.n_observations)}  |  "
                    f"<b>Detected:</b> {format_metric_number(len(nre_result.change_points))}",
                    meta_style,
                )
            )
            story.append(
                Paragraph(
                    f"{_esc(nre_result.diagnostic_summary)} "
                    "<i>(Non-destructive screening only; verified savings are not automatically "
                    "adjusted.)</i>",
                    body_style,
                )
            )
            story.append(Spacer(1, 4))

            if not has_nre_chart:
                nre_png = tmp_dir / f"{payload.report_id}_nre_appendix.png"
                generate_nre_residuals_chart(
                    nre_result,
                    sav,
                    nre_png,
                    site_id=payload.site_id,
                    image_format="png",
                )
                nre_img = Image(str(nre_png))
                aspect = nre_img.imageHeight / nre_img.imageWidth if nre_img.imageWidth else 0.46
                draw_w = min(content_width, 7.2 * inch)
                nre_img.drawWidth = draw_w
                nre_img.drawHeight = draw_w * aspect
                nre_img.hAlign = "CENTER"
                story.append(nre_img)
                story.append(Spacer(1, 4))

            if nre_result.change_points:
                cp_data: list[list[Any]] = [
                    [
                        Paragraph("Date", cell_bold_style),
                        Paragraph("Segment", cell_bold_style),
                        Paragraph("Pre Mean", cell_bold_style),
                        Paragraph("Post Mean", cell_bold_style),
                        Paragraph("Shift", cell_bold_style),
                        Paragraph("z", cell_bold_style),
                        Paragraph("Severity", cell_bold_style),
                        Paragraph("Explanation", cell_bold_style),
                    ]
                ]
                for cp in nre_result.change_points:
                    cp_data.append(
                        [
                            cp.change_date.isoformat(),
                            f"{cp.segment_start.isoformat()} to {cp.segment_end.isoformat()}",
                            format_metric_number(cp.pre_mean_residual),
                            format_metric_number(cp.post_mean_residual),
                            format_metric_number(cp.mean_shift),
                            format_metric_number(cp.z_score),
                            cp.severity,
                            Paragraph(_esc(cp.explanation), cell_style),
                        ]
                    )
                cp_tbl = Table(
                    cp_data,
                    colWidths=[
                        0.72 * inch,
                        1.15 * inch,
                        0.62 * inch,
                        0.62 * inch,
                        0.62 * inch,
                        0.45 * inch,
                        0.62 * inch,
                        2.7 * inch,
                    ],
                    repeatRows=1,
                )
                cp_tbl.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG),
                            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
                            ("FONTSIZE", (0, 1), (-1, -1), 7.0),
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("TOPPADDING", (0, 0), (-1, -1), 3),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ("LEFTPADDING", (0, 0), (-1, -1), 4),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ]
                    )
                )
                story.append(cp_tbl)

        # 9. Data Quality & Audit Trail
        suff = profile.sufficiency
        story.append(Paragraph("DATA QUALITY & INGESTION AUDIT TRAIL", section_style))
        story.append(
            Paragraph(
                f"Source: {_esc(profile.file_path)}  |  "
                f"Span: {profile.date_start.isoformat()} to {profile.date_end.isoformat()}  |  "
                f"Intervals: {format_metric_number(profile.total_intervals)}  |  "
                f"Missing: {format_metric_number(profile.missing_interval_count)} "
                f"({format_metric_number(suff.missing_interval_pct)}%)  |  "
                f"Outliers: {format_metric_number(len(profile.outlier_timestamps))}  |  "
                f"Sufficiency: {_esc(suff.status.value.upper())} "
                f"({format_metric_number(suff.observed_days)} / "
                f"{format_metric_number(suff.min_required_days)} days)",
                meta_style,
            )
        )
        for rec in profile.audit_trail:
            story.append(
                Paragraph(
                    f"<b>{_esc(rec.step)}:</b> {_esc(rec.description)} "
                    f"(affected rows: {format_metric_number(rec.affected_rows)})",
                    bullet_style,
                    bulletText="•",
                )
            )
        if not profile.audit_trail:
            story.append(Paragraph("No ingestion transformations recorded.", meta_style))

        # Build inside temp context so fallback PNG files remain readable during doc.build().
        doc = SimpleDocTemplate(
            str(dest),
            pagesize=letter,
            leftMargin=0.5 * inch,
            rightMargin=0.5 * inch,
            topMargin=0.45 * inch,
            bottomMargin=0.52 * inch,
            title=f"Executive M&V 2.0 Report — {payload.site_id}",
            author="meter-audit",
        )
        doc.build(
            story,
            onFirstPage=lambda c, d: _draw_footer(c, d, payload.report_id, "GROUNDING PASS"),
            onLaterPages=lambda c, d: _draw_footer(c, d, payload.report_id, "GROUNDING PASS"),
        )

    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"Failed to write non-empty PDF report to '{dest}'.")
    return dest
