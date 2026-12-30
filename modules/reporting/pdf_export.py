"""Grounded EN/FR executive PDF exporter built on ReportLab Platypus.

Enforces hard safety gates before writing any bytes to disk:
1. Structural refusal of non-audit-ready payloads (e.g., ``ExploratoryTrendPayload``).
2. Automated Number-Grounding Verification (``verify_report_grounding``): raises
   ``GroundingVerificationError`` and writes nothing when any claim or free-text
   number/date fails deterministic contract verification.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.lib.units import inch  # type: ignore[import-untyped]
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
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
    AuditComparisonPayload,
    ChartArtifact,
    DualFuelAccountResult,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    LocaleCode,
    ManualNraEntry,
    NreDetectionResult,
    ReportBrandingConfig,
    SlopeBreakDiagnostic,
    StaticFactorChecklist,
)
from modules.reporting.charts import (
    generate_actual_vs_counterfactual_chart,
    generate_energy_vs_temp_chart,
    generate_nre_residuals_chart,
)
from modules.reporting.i18n import (
    resolve_safe_logo_path,
    t,
    validate_accent_color,
)
from modules.reporting.templates import (
    _executive_bullets,
    _failure_diagnosis_label,
    _format_confidence_pct,
    _format_gate_value,
    _format_pct,
    _format_rate,
    _static_factor_rows,
    _static_factor_status_label,
    _status_label,
    format_currency,
    format_metric_number,
)
from modules.reporting.verifier import GroundingVerificationError, verify_report_grounding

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
_INFO_BG = colors.HexColor("#EFF6FF")
_INFO_FG = colors.HexColor("#1D4ED8")


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&#39;"})


def _resolve_png_chart(
    chart: ChartArtifact,
    payload: ExecutiveReportPayload,
    tmp_dir: Path,
    *,
    locale: LocaleCode = "en",
    nre_result: NreDetectionResult | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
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
            locale=locale,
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
            locale=locale,
            image_format="png",
        )
        return fallback

    if (
        chart.chart_type == "energy_vs_temperature_scatter"
        and audit_comparison is not None
        and audit_comparison.energy_vs_temp_points
    ):
        fallback = tmp_dir / f"{payload.report_id}_energy_vs_temp.png"
        generate_energy_vs_temp_chart(
            points=audit_comparison.energy_vs_temp_points,
            output_path=fallback,
            fmt="png",
            locale=locale,
            audit_ready=True,
            unit_label=payload.savings.unit.value,
        )
        return fallback

    return None


def _load_safe_logo_image(branding: ReportBrandingConfig | None) -> Image | None:
    """Safely load a local raster logo for ReportLab without crashing on bad files."""
    if branding is None or branding.logo_ref is None:
        return None
    logo_path = resolve_safe_logo_path(branding.logo_ref, for_pdf=True)
    if logo_path is None:
        return None
    try:
        # Force eager decode so truncated/corrupt files fail here instead of in doc.build().
        reader = ImageReader(str(logo_path))
        reader.getRGBData()
        img = Image(str(logo_path))
        if img.imageWidth and img.imageHeight:
            max_h = 0.36 * inch
            scale = min(max_h / img.imageHeight, (1.4 * inch) / img.imageWidth)
            img.drawWidth = img.imageWidth * scale
            img.drawHeight = img.imageHeight * scale
        return img
    except Exception:
        return None


def _draw_footer(
    canvas: Any,
    doc: Any,
    report_id: str,
    badge_text: str,
    page_label: str,
) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(_MUTED)
    y = 0.34 * inch
    canvas.drawString(0.5 * inch, y, f"meter-audit  |  {report_id}  |  {badge_text}")
    canvas.drawRightString(letter[0] - 0.5 * inch, y, f"{page_label} {doc.page}")
    canvas.restoreState()


def export_executive_pdf(
    payload: ExecutiveReportPayload,
    output_path: Path | str,
    *,
    nre_result: NreDetectionResult | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
    locale: LocaleCode | None = None,
    branding: ReportBrandingConfig | None = None,
    dual_fuel_summary: DualFuelAccountResult | None = None,
    manual_nra_entries: Sequence[ManualNraEntry] = (),
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None,
    static_factor_checklist: StaticFactorChecklist | None = None,
) -> Path:
    """Render a deterministic, number-grounded EN/FR executive M&V 2.0 PDF report.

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

    effective_locale: LocaleCode = locale if locale is not None else payload.locale
    effective_branding = branding if branding is not None else payload.branding
    effective_dual_fuel = (
        dual_fuel_summary if dual_fuel_summary is not None else payload.dual_fuel_summary
    )
    effective_nra = (
        tuple(manual_nra_entries)
        if manual_nra_entries
        else (payload.manual_nra_entries or payload.savings.manual_nra_entries)
    )
    effective_sb = (
        slope_break_diagnostic
        if slope_break_diagnostic is not None
        else (payload.slope_break_diagnostic or payload.savings.slope_break_diagnostic)
    )
    effective_sfc = (
        static_factor_checklist
        if static_factor_checklist is not None
        else payload.static_factor_checklist
    )
    accent_hex = validate_accent_color(
        effective_branding.accent_color_hex if effective_branding is not None else None
    )
    accent_color = colors.HexColor(accent_hex)

    # Verify strictly against the payload's own locale (preserving Grounding Rule).
    verification = verify_report_grounding(
        payload,
        nre_result=nre_result,
        audit_comparison=audit_comparison,
        locale=payload.locale,
    )
    if not verification.passed:
        raise GroundingVerificationError(verification)

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "MvTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=15.0,
        leading=18.5,
        textColor=accent_color,
        spaceAfter=2,
    )
    meta_style = ParagraphStyle(
        "MvMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.7,
        leading=10.3,
        textColor=_SLATE,
    )
    section_style = ParagraphStyle(
        "MvSection",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=9.0,
        leading=11.5,
        textColor=accent_color,
        spaceBefore=9,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "MvBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.3,
        leading=11.2,
        textColor=colors.HexColor("#0F172A"),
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
        fontSize=7.5,
        leading=9.6,
    )
    cell_bold_style = ParagraphStyle(
        "MvCellBold",
        parent=cell_style,
        fontName="Helvetica-Bold",
    )
    caption_style = ParagraphStyle(
        "MvCaption",
        parent=meta_style,
        fontSize=7.2,
        alignment=1,
        textColor=_MUTED,
        spaceAfter=4,
    )
    kpi_label_style = ParagraphStyle(
        "MvKpiLabel",
        parent=meta_style,
        fontName="Helvetica-Bold",
        fontSize=6.7,
        leading=8.3,
        textColor=_MUTED,
    )
    kpi_value_style = ParagraphStyle(
        "MvKpiValue",
        parent=title_style,
        fontSize=11.8,
        leading=14.2,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=1,
    )
    kpi_sub_style = ParagraphStyle(
        "MvKpiSub",
        parent=meta_style,
        fontSize=6.8,
        leading=8.3,
        textColor=_SLATE,
    )

    fit = payload.goodness_of_fit
    sav = payload.savings
    profile = payload.meter_profile
    unit = sav.unit.value
    conf_str = _format_confidence_pct(sav.confidence_level, effective_locale)
    content_width = letter[0] - 1.0 * inch

    story: list[Any] = []

    # 0. Optional White-Label Branding Bar
    if effective_branding is not None:
        logo_img = _load_safe_logo_image(effective_branding)
        brand_text = (
            f'<font color="{accent_hex}"><b>{_esc(effective_branding.firm_name)}</b></font>'
        )
        if effective_branding.auditor_name:
            auditor_lbl = t(effective_locale, "auditor")
            brand_text += f"  |  {auditor_lbl}: {_esc(effective_branding.auditor_name)}"
            if effective_branding.auditor_contact:
                brand_text += f" ({_esc(effective_branding.auditor_contact)})"
        if logo_img is not None:
            brand_tbl = Table(
                [[logo_img, Paragraph(brand_text, meta_style)]],
                colWidths=[1.5 * inch, content_width - 1.5 * inch],
            )
        else:
            brand_tbl = Table([[Paragraph(brand_text, meta_style)]], colWidths=[content_width])
        brand_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(brand_tbl)

    # 1. Header + Status Badges
    g14_text = (
        f"{t(effective_locale, 'ashrae_g14_short')} {t(effective_locale, 'pass')}"
        if fit.passes_ashrae_g14
        else f"{t(effective_locale, 'ashrae_g14_short')} {t(effective_locale, 'fail')}"
    )
    g14_bg, g14_fg = (_PASS_BG, _PASS_FG) if fit.passes_ashrae_g14 else (_FAIL_BG, _FAIL_FG)
    sig_text = (
        t(effective_locale, "sig_badge_yes").upper()
        if sav.statistically_significant
        else t(effective_locale, "sig_badge_no").upper()
    )
    sig_bg, sig_fg = (_PASS_BG, _PASS_FG) if sav.statistically_significant else (_WARN_BG, _WARN_FG)

    header_left = [
        Paragraph(_esc(t(effective_locale, "report_title")), title_style),
        Paragraph(
            f"{_esc(t(effective_locale, 'site'))}: <b>{_esc(payload.site_id)}</b>  |  "
            f"{_esc(t(effective_locale, 'report_id'))}: {_esc(payload.report_id)}  |  "
            f"{_esc(t(effective_locale, 'baseline_model_id'))}: {_esc(sav.baseline_model_id)}",
            meta_style,
        ),
        Paragraph(
            f"{_esc(t(effective_locale, 'reporting_period'))}: "
            f"{_esc(sav.reporting_start.isoformat())} {_esc(t(effective_locale, 'to'))} "
            f"{_esc(sav.reporting_end.isoformat())}  |  "
            f"{_esc(t(effective_locale, 'granularity'))}: {_esc(fit.granularity.value)}  |  "
            f"{_esc(t(effective_locale, 'unit'))}: {_esc(unit)}",
            meta_style,
        ),
    ]
    badge_table = Table(
        [
            [
                Paragraph(
                    f'<font color="{g14_fg.hexval()}"><b>{_esc(g14_text)}</b></font>',
                    ParagraphStyle("B1", parent=cell_style, fontSize=6.6, alignment=1),
                )
            ],
            [
                Paragraph(
                    f'<font color="{sig_fg.hexval()}"><b>{_esc(sig_text)}</b></font>',
                    ParagraphStyle("B2", parent=cell_style, fontSize=6.4, alignment=1),
                )
            ],
        ],
        colWidths=[1.75 * inch],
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
                ("BOX", (0, 0), (0, 0), 0.5, g14_fg),
                ("BOX", (0, 1), (0, 1), 0.5, sig_fg),
            ]
        )
    )
    header_tbl = Table(
        [[header_left, badge_table]],
        colWidths=[content_width - 1.85 * inch, 1.85 * inch],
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
    story.append(HRFlowable(width="100%", thickness=1.4, color=accent_color, spaceAfter=8))

    # 2. Grounding Audit Badge Bar
    badge_text = (
        f"{t(effective_locale, 'grounding_verified')} — {t(effective_locale, 'pass')} "
        f"({verification.checked_claim_count}/{verification.checked_claim_count} "
        f"{t(effective_locale, 'claims_verified')}; "
        f"{verification.checked_markdown_number_count} {t(effective_locale, 'md_numbers')} / "
        f"{verification.checked_html_number_count} {t(effective_locale, 'html_numbers')})"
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
            t(effective_locale, "kpi_avoided").upper(),
            f"{format_metric_number(sav.avoided_kwh, effective_locale)} {unit}",
            f"{_format_pct(sav.savings_pct, effective_locale)} "
            f"{t(effective_locale, 'kpi_vs_baseline')}",
        ),
        (
            t(effective_locale, "kpi_uncertainty").upper(),
            f"±{_format_pct(sav.uncertainty_pct, effective_locale)}",
            f"{conf_str} {t(effective_locale, 'confidence')}",
        ),
        (
            t(effective_locale, "kpi_cv_rmse").upper(),
            _format_pct(fit.cv_rmse, effective_locale),
            f"{t(effective_locale, 'kpi_limit')} <= "
            f"{_format_pct(fit.thresholds.max_cv_rmse, effective_locale)}",
        ),
    ]
    if sav.cost_saved is not None:
        sub = (
            f"{t(effective_locale, 'tariff_id')} {sav.tariff_id}"
            if sav.tariff_id is not None
            else (
                _format_rate(sav.rate_per_kwh, unit, effective_locale)
                if sav.rate_per_kwh is not None
                else t(effective_locale, "cost_saved")
            )
        )
        kpis.append(
            (
                t(effective_locale, "kpi_cost_saved").upper(),
                format_currency(sav.cost_saved, effective_locale),
                sub,
            )
        )
    elif sav.co2_saved_kg is not None:
        sub = (
            sav.emission_factor_metadata.region_code
            if sav.emission_factor_metadata is not None
            else t(effective_locale, "co2_avoided")
        )
        kpis.append(
            (
                t(effective_locale, "kpi_co2_avoided").upper(),
                f"{format_metric_number(sav.co2_saved_kg, effective_locale)} kg",
                sub,
            )
        )
    else:
        kpis.append(
            (
                t(effective_locale, "kpi_counterfactual").upper(),
                f"{format_metric_number(sav.counterfactual_kwh, effective_locale)} {unit}",
                f"{t(effective_locale, 'actual')}: "
                f"{format_metric_number(sav.actual_kwh, effective_locale)} {unit}",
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
                ("LINEABOVE", (0, 0), (-1, 0), 2.0, accent_color),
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
    story.append(Paragraph(_esc(t(effective_locale, "executive_summary").upper()), section_style))
    for bullet in _executive_bullets(fit, sav, locale=effective_locale):
        story.append(Paragraph(_esc(bullet), bullet_style, bulletText="•"))

    sub_tbl_style = TableStyle(
        [
            ("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG),
            ("GRID", (0, 0), (-1, -1), 0.4, _BORDER),
            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 1), (-1, -1), 7.5),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#0F172A")),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]
    )

    # 5. Embedded Chart(s)
    with tempfile.TemporaryDirectory(prefix="meter_audit_pdf_") as tmp_name:
        tmp_dir = Path(tmp_name)
        chart_items: list[tuple[Path, str]] = []
        has_nre_chart = False
        for chart in payload.charts:
            if chart.chart_type == "nre_residuals":
                has_nre_chart = True
            png_path = _resolve_png_chart(
                chart,
                payload,
                tmp_dir,
                locale=effective_locale,
                nre_result=nre_result,
                audit_comparison=audit_comparison,
            )
            if png_path is not None:
                chart_items.append((png_path, chart.caption))

        if chart_items:
            heading = (
                t(effective_locale, "charts_multi").upper()
                if len(chart_items) > 1
                else t(effective_locale, "charts_single").upper()
            )
            story.append(Paragraph(_esc(heading), section_style))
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
            [
                Paragraph(_esc(t(effective_locale, "metric")), cell_bold_style),
                Paragraph(_esc(t(effective_locale, "value")), cell_bold_style),
            ],
            [
                t(effective_locale, "counterfactual"),
                f"{format_metric_number(sav.counterfactual_kwh, effective_locale)} {unit}",
            ],
            [
                t(effective_locale, "actual"),
                f"{format_metric_number(sav.actual_kwh, effective_locale)} {unit}",
            ],
            [
                t(effective_locale, "avoided_energy"),
                f"{format_metric_number(sav.avoided_kwh, effective_locale)} {unit}",
            ],
            [
                t(effective_locale, "relative_savings"),
                _format_pct(sav.savings_pct, effective_locale),
            ],
            [
                f"{t(effective_locale, 'uncertainty_short')} ({conf_str})",
                f"±{_format_pct(sav.uncertainty_pct, effective_locale)}",
            ],
            [
                t(effective_locale, "statistically_significant"),
                t(effective_locale, "yes")
                if sav.statistically_significant
                else t(effective_locale, "no"),
            ],
        ]
        if sav.tariff_id is not None:
            savings_rows.append([t(effective_locale, "tariff_id"), sav.tariff_id])
        if sav.rate_per_kwh is not None:
            savings_rows.append(
                [
                    t(effective_locale, "energy_rate"),
                    _format_rate(sav.rate_per_kwh, unit, effective_locale),
                ]
            )
        if sav.energy_cost_saved is not None:
            savings_rows.append(
                [
                    t(effective_locale, "energy_cost_saved"),
                    format_currency(sav.energy_cost_saved, effective_locale),
                ]
            )
        if sav.demand_cost_saved is not None:
            savings_rows.append(
                [
                    t(effective_locale, "demand_cost_saved"),
                    format_currency(sav.demand_cost_saved, effective_locale),
                ]
            )
        if sav.carbon_levy_saved is not None:
            savings_rows.append(
                [
                    t(effective_locale, "carbon_levy_saved"),
                    format_currency(sav.carbon_levy_saved, effective_locale),
                ]
            )
        if sav.cost_saved is not None:
            cost_lbl = t(effective_locale, "cost_saved")
            if sav.currency is not None:
                cost_lbl = f"{cost_lbl} ({sav.currency})"
            savings_rows.append([cost_lbl, format_currency(sav.cost_saved, effective_locale)])
        if sav.co2_factor_kg_per_kwh is not None:
            savings_rows.append(
                [
                    t(effective_locale, "co2_factor"),
                    (
                        f"{format_metric_number(sav.co2_factor_kg_per_kwh, effective_locale)} "
                        f"kg CO2/{unit}"
                    ),
                ]
            )
        if sav.co2_saved_kg is not None:
            savings_rows.append(
                [
                    t(effective_locale, "co2_avoided"),
                    f"{format_metric_number(sav.co2_saved_kg, effective_locale)} kg CO2",
                ]
            )

        min_r2_txt = (
            f">= {format_metric_number(fit.thresholds.min_r_squared, effective_locale)}"
            if fit.thresholds.min_r_squared is not None
            else t(effective_locale, "informational")
        )
        fit_rows: list[list[Any]] = [
            [
                Paragraph(_esc(t(effective_locale, "metric")), cell_bold_style),
                Paragraph(_esc(t(effective_locale, "observed")), cell_bold_style),
                Paragraph(_esc(t(effective_locale, "threshold")), cell_bold_style),
            ],
            [
                "CV(RMSE)",
                _format_pct(fit.cv_rmse, effective_locale),
                f"<= {_format_pct(fit.thresholds.max_cv_rmse, effective_locale)}",
            ],
            [
                "NMBE",
                _format_pct(fit.nmbe, effective_locale),
                f"abs <= {_format_pct(fit.thresholds.max_abs_nmbe, effective_locale)}",
            ],
            ["R²", format_metric_number(fit.r_squared, effective_locale), min_r2_txt],
            [
                t(effective_locale, "observations"),
                format_metric_number(fit.n_observations, effective_locale),
                fit.granularity.value,
            ],
        ]

        sav_tbl = Table(savings_rows, colWidths=[1.95 * inch, 1.65 * inch])
        sav_tbl.setStyle(sub_tbl_style)
        fit_tbl = Table(fit_rows, colWidths=[1.15 * inch, 1.1 * inch, 1.4 * inch])
        fit_tbl.setStyle(sub_tbl_style)

        story.append(Spacer(1, 4))
        two_col = Table(
            [
                [
                    [
                        Paragraph(
                            _esc(t(effective_locale, "headline_savings").upper()), section_style
                        ),
                        sav_tbl,
                    ],
                    [
                        Paragraph(
                            _esc(
                                f"{t(effective_locale, 'baseline_reliability')} "
                                f"({t(effective_locale, 'ashrae_g14_short')})"
                            ).upper(),
                            section_style,
                        ),
                        fit_tbl,
                    ],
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

        # Optional v2.7.0 Program Compliance Profile Verdict
        if fit.program_verdict is not None:
            verdict = fit.program_verdict
            v_badge = t(effective_locale, "pass") if verdict.passed else t(effective_locale, "fail")
            story.append(
                Paragraph(
                    _esc(
                        f"{t(effective_locale, 'program_compliance_heading')} "
                        f"({verdict.profile_name} - {v_badge})"
                    ).upper(),
                    section_style,
                )
            )
            story.append(
                Paragraph(
                    f"<b>{_esc(t(effective_locale, 'program_profile'))}:</b> "
                    f"{_esc(verdict.profile_name)} ({_esc(verdict.profile_id)})  |  "
                    f"<b>{_esc(t(effective_locale, 'vintage'))}:</b> {_esc(verdict.vintage)}  |  "
                    f"<b>{_esc(t(effective_locale, 'overall_verdict'))}:</b> {_esc(v_badge)}",
                    meta_style,
                )
            )
            story.append(Spacer(1, 3))
            gate_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "gate")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "gate_type")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "observed")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "threshold")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "status")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "detail")), cell_bold_style),
                ]
            ]
            for gate in verdict.gates:
                g_type = (
                    t(effective_locale, "binding")
                    if gate.binding
                    else t(effective_locale, "informational")
                )
                gate_data.append(
                    [
                        Paragraph(_esc(gate.label), cell_style),
                        g_type,
                        _format_gate_value(gate.observed_value, gate.unit, effective_locale),
                        _format_gate_value(gate.threshold_value, gate.unit, effective_locale),
                        _status_label(gate.status, effective_locale),
                        Paragraph(_esc(gate.detail), cell_style),
                    ]
                )
            gate_tbl = Table(
                gate_data,
                colWidths=[
                    1.4 * inch,
                    0.85 * inch,
                    0.85 * inch,
                    0.9 * inch,
                    0.8 * inch,
                    2.7 * inch,
                ],
                repeatRows=1,
            )
            gate_tbl.setStyle(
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
            story.append(gate_tbl)
            if (
                not verdict.passed
                or verdict.failure_diagnosis != "none"
                or verdict.routing_guidance
            ):
                story.append(Spacer(1, 4))
                diag_lines = [
                    f"<b>{_esc(t(effective_locale, 'failure_diagnosis'))}:</b> "
                    f"{_esc(_failure_diagnosis_label(verdict.failure_diagnosis, effective_locale))}"
                ]
                if verdict.routing_guidance:
                    diag_lines.append(
                        f"<b>{_esc(t(effective_locale, 'routing_guidance'))}:</b> "
                        + "; ".join(_esc(g) for g in verdict.routing_guidance)
                    )
                diag_tbl = Table(
                    [[Paragraph("<br/>".join(diag_lines), cell_style)]],
                    colWidths=[content_width],
                )
                diag_tbl.setStyle(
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
                story.append(diag_tbl)

        # Optional v2.7.0 MDS & Granularity Triage
        if fit.mds_triage is not None:
            mds = fit.mds_triage
            mds_conf_str = _format_confidence_pct(mds.confidence_level, effective_locale)
            story.append(
                Paragraph(_esc(t(effective_locale, "mds_triage_heading").upper()), section_style)
            )
            mds_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "metric")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "value")), cell_bold_style),
                ],
                [
                    t(effective_locale, "mds_floor_pct"),
                    _format_pct(mds.mds_pct, effective_locale),
                ],
            ]
            if mds.mds_mwh_per_year is not None:
                mds_data.append(
                    [
                        t(effective_locale, "mds_floor_mwh"),
                        f"{format_metric_number(mds.mds_mwh_per_year, effective_locale)} "
                        f"{t(effective_locale, 'mwh_per_year')}",
                    ]
                )
            mds_data.append(
                [
                    t(effective_locale, "fsu_ceiling"),
                    f"{_format_pct(mds.fsu_ceiling_pct, effective_locale)} "
                    f"({mds_conf_str} {t(effective_locale, 'confidence')})",
                ]
            )
            if mds.cv_rmse_autocorr_pct is not None:
                mds_data.append(
                    [
                        t(effective_locale, "cv_rmse_autocorr"),
                        _format_pct(mds.cv_rmse_autocorr_pct, effective_locale),
                    ]
                )
            mds_data.append(
                [
                    t(effective_locale, "n_prime_effective"),
                    f"{format_metric_number(mds.n_prime_effective, effective_locale)} / "
                    f"{format_metric_number(mds.n_baseline, effective_locale)}",
                ]
            )
            if mds.target_savings_pct is not None:
                mds_data.append(
                    [
                        t(effective_locale, "target_savings"),
                        _format_pct(mds.target_savings_pct, effective_locale),
                    ]
                )
            if mds.clears_mds is not None:
                mds_data.append(
                    [
                        t(effective_locale, "clears_mds"),
                        t(effective_locale, "pass")
                        if mds.clears_mds
                        else t(effective_locale, "fail"),
                    ]
                )
            if mds.program_cliff_pct is not None:
                mds_data.append(
                    [
                        t(effective_locale, "program_cliff"),
                        _format_pct(mds.program_cliff_pct, effective_locale),
                    ]
                )
            if mds.clears_program_cliff is not None:
                mds_data.append(
                    [
                        t(effective_locale, "clears_program_cliff"),
                        t(effective_locale, "pass")
                        if mds.clears_program_cliff
                        else t(effective_locale, "fail"),
                    ]
                )
            if mds.upgrade_to_daily_mds_pct is not None:
                upg_txt = _format_pct(mds.upgrade_to_daily_mds_pct, effective_locale)
                if mds.upgrade_assumed_rho is not None:
                    upg_txt += (
                        f" ({t(effective_locale, 'assumed_rho')} = "
                        f"{format_metric_number(mds.upgrade_assumed_rho, effective_locale)})"
                    )
                mds_data.append([t(effective_locale, "granularity_upgrade"), upg_txt])
            if mds.daily_aggregated_cv_rmse_pct is not None:
                mds_data.append(
                    [
                        t(effective_locale, "daily_aggregated_cv_rmse"),
                        _format_pct(mds.daily_aggregated_cv_rmse_pct, effective_locale),
                    ]
                )
            if mds.daily_aggregated_mds_pct is not None:
                mds_data.append(
                    [
                        t(effective_locale, "daily_aggregated_mds"),
                        _format_pct(mds.daily_aggregated_mds_pct, effective_locale),
                    ]
                )
            mds_tbl = Table(mds_data, colWidths=[3.8 * inch, content_width - 3.8 * inch])
            mds_tbl.setStyle(sub_tbl_style)
            story.append(mds_tbl)
            if mds.hourly_autocorr_caveat is not None:
                story.append(Spacer(1, 4))
                cav_tbl = Table(
                    [
                        [
                            Paragraph(
                                f"<b>{_esc(t(effective_locale, 'hourly_autocorr_caveat_label'))}:"
                                f"</b> {_esc(mds.hourly_autocorr_caveat)}",
                                cell_style,
                            )
                        ]
                    ],
                    colWidths=[content_width],
                )
                cav_tbl.setStyle(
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
                story.append(cav_tbl)

        # Optional Dual-Fuel Net Site Summary Table
        if effective_dual_fuel is not None:
            df = effective_dual_fuel
            curr = df.currency
            elec = df.electricity_savings
            gas = df.gas_savings
            story.append(
                Paragraph(_esc(t(effective_locale, "dual_fuel_heading").upper()), section_style)
            )
            df_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "fuel_stream")), cell_bold_style),
                    Paragraph("Ref. (kWh)", cell_bold_style),
                    Paragraph(
                        "Actual (kWh)" if effective_locale == "en" else "Réel (kWh)",
                        cell_bold_style,
                    ),
                    Paragraph(
                        "Avoided (kWh)" if effective_locale == "en" else "Évité (kWh)",
                        cell_bold_style,
                    ),
                    Paragraph("%", cell_bold_style),
                    Paragraph(f"{t(effective_locale, 'cost_saved')} ({curr})", cell_bold_style),
                    Paragraph("CO2e (kg)", cell_bold_style),
                ],
                [
                    t(effective_locale, "electricity"),
                    format_metric_number(elec.counterfactual_kwh, effective_locale),
                    format_metric_number(elec.actual_kwh, effective_locale),
                    format_metric_number(elec.avoided_kwh, effective_locale),
                    _format_pct(elec.savings_pct, effective_locale),
                    format_currency(elec.cost_saved, effective_locale)
                    if elec.cost_saved is not None
                    else "N/A",
                    format_metric_number(elec.co2_saved_kg, effective_locale)
                    if elec.co2_saved_kg is not None
                    else "N/A",
                ],
                [
                    t(effective_locale, "natural_gas"),
                    format_metric_number(gas.counterfactual_kwh, effective_locale),
                    format_metric_number(gas.actual_kwh, effective_locale),
                    format_metric_number(gas.avoided_kwh, effective_locale),
                    _format_pct(gas.savings_pct, effective_locale),
                    format_currency(gas.cost_saved, effective_locale)
                    if gas.cost_saved is not None
                    else "N/A",
                    format_metric_number(gas.co2_saved_kg, effective_locale)
                    if gas.co2_saved_kg is not None
                    else "N/A",
                ],
                [
                    Paragraph(_esc(t(effective_locale, "net_site_total")), cell_bold_style),
                    Paragraph(
                        _esc(format_metric_number(df.net_counterfactual_kwh, effective_locale)),
                        cell_bold_style,
                    ),
                    Paragraph(
                        _esc(format_metric_number(df.net_actual_kwh, effective_locale)),
                        cell_bold_style,
                    ),
                    Paragraph(
                        _esc(format_metric_number(df.net_avoided_kwh, effective_locale)),
                        cell_bold_style,
                    ),
                    Paragraph(
                        _esc(_format_pct(df.net_savings_pct, effective_locale)), cell_bold_style
                    ),
                    Paragraph(
                        _esc(
                            format_currency(df.net_cost_saved, effective_locale)
                            if df.net_cost_saved is not None
                            else "N/A"
                        ),
                        cell_bold_style,
                    ),
                    Paragraph(
                        _esc(
                            format_metric_number(df.net_co2_saved_kg, effective_locale)
                            if df.net_co2_saved_kg is not None
                            else "N/A"
                        ),
                        cell_bold_style,
                    ),
                ],
            ]
            df_tbl = Table(
                df_data,
                colWidths=[
                    1.25 * inch,
                    1.05 * inch,
                    1.05 * inch,
                    1.05 * inch,
                    0.75 * inch,
                    1.3 * inch,
                    1.05 * inch,
                ],
            )
            df_tbl.setStyle(sub_tbl_style)
            story.append(df_tbl)

        # Optional Cold-Climate Slope-Break Diagnostic Callout
        if effective_sb is not None:
            story.append(Spacer(1, 6))
            sb_bg, sb_fg = (_WARN_BG, _WARN_FG) if effective_sb.detected else (_INFO_BG, _INFO_FG)
            sb_lbl = (
                t(effective_locale, "slope_break_detected")
                if effective_sb.detected
                else t(effective_locale, "slope_break_not_detected")
            )
            sb_text = (
                f"<b>{_esc(t(effective_locale, 'slope_break_heading'))}:</b> {_esc(sb_lbl)}  |  "
                f"{_esc(t(effective_locale, 'threshold_temp'))}: "
                f"{format_metric_number(effective_sb.threshold_temp_c, effective_locale)} °C  |  "
                f"{_esc(t(effective_locale, 'cold_obs_count'))}: "
                f"{format_metric_number(effective_sb.cold_observation_count, effective_locale)}"
                f"<br/>{_esc(effective_sb.diagnostic_note)}"
            )
            sb_tbl = Table([[Paragraph(sb_text, cell_style)]], colWidths=[content_width])
            sb_tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), sb_bg),
                        ("LINEBEFORE", (0, 0), (0, -1), 2.5, sb_fg),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ]
                )
            )
            story.append(sb_tbl)

        # Optional V2 Provenance Block
        if sav.emission_factor_metadata is not None or sav.tariff_id is not None:
            story.append(
                Paragraph(_esc(t(effective_locale, "provenance_heading").upper()), section_style)
            )
            prov_lines: list[str] = []
            if sav.tariff_id is not None:
                parts = [f"<b>{_esc(t(effective_locale, 'tariff_id'))}:</b> {_esc(sav.tariff_id)}"]
                if sav.energy_cost_saved is not None:
                    parts.append(
                        f"{_esc(t(effective_locale, 'energy_cost_saved'))}: "
                        f"{format_currency(sav.energy_cost_saved, effective_locale)}"
                    )
                if sav.demand_cost_saved is not None:
                    parts.append(
                        f"{_esc(t(effective_locale, 'demand_cost_saved'))}: "
                        f"{format_currency(sav.demand_cost_saved, effective_locale)}"
                    )
                prov_lines.append("  |  ".join(parts))
            if sav.emission_factor_metadata is not None:
                ef = sav.emission_factor_metadata
                prov_lines.append(
                    f"<b>{_esc(t(effective_locale, 'emission_provenance'))}:</b> "
                    f"{_esc(ef.source)} {_esc(ef.edition)} "
                    f"({_esc(ef.region_code)}, {ef.country_code}, {ef.effective_year}): "
                    f"{format_metric_number(ef.kg_co2e_per_kwh, effective_locale)} "
                    f"kg CO2e/{_esc(unit)} — "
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
            flag_text = f"<b>{_esc(t(effective_locale, 'diagnostic_flags'))}:</b> " + "; ".join(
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

        if audit_comparison is not None:
            pre_ws = audit_comparison.pre_weather_summary
            post_ws = audit_comparison.post_weather_summary
            wc = audit_comparison.weather_comparison

            def _pdf_opt(val: float | None) -> str:
                if val is None:
                    return "N/A"
                return format_metric_number(val, effective_locale)

            story.append(
                Paragraph(
                    _esc(t(effective_locale, "weather_comparison_heading").upper()),
                    section_style,
                )
            )
            if (
                audit_comparison.is_partial_reporting_period
                and audit_comparison.partial_reporting_note
            ):
                p_text = (
                    f"<b>{_esc(t(effective_locale, 'partial_period_notice'))}:</b> "
                    f"{_esc(audit_comparison.partial_reporting_note)}"
                )
                p_tbl = Table([[Paragraph(p_text, cell_style)]], colWidths=[content_width])
                p_tbl.setStyle(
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
                story.append(p_tbl)
                story.append(Spacer(1, 4))

            span_str = format_metric_number(audit_comparison.reporting_span_days, effective_locale)
            story.append(
                Paragraph(
                    f"{_esc(t(effective_locale, 'reporting_span'))}: "
                    f"{span_str} "
                    f"{_esc(t(effective_locale, 'days'))}  |  "
                    f"{_esc(t(effective_locale, 'weather_delta_note'))}",
                    meta_style,
                )
            )
            story.append(Spacer(1, 3))
            wc_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "metric")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "period_pre")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "period_post")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "delta_post_minus_pre")), cell_bold_style),
                ],
                [
                    t(effective_locale, "mean_temp"),
                    _pdf_opt(pre_ws.mean_temp_c),
                    _pdf_opt(post_ws.mean_temp_c),
                    _pdf_opt(wc.mean_temp_delta_c),
                ],
                [
                    t(effective_locale, "hdd_18"),
                    _pdf_opt(pre_ws.hdd_18c),
                    _pdf_opt(post_ws.hdd_18c),
                    _pdf_opt(wc.hdd_18c_delta),
                ],
                [
                    t(effective_locale, "cdd_18"),
                    _pdf_opt(pre_ws.cdd_18c),
                    _pdf_opt(post_ws.cdd_18c),
                    _pdf_opt(wc.cdd_18c_delta),
                ],
                [
                    t(effective_locale, "coverage_pct"),
                    _format_pct(pre_ws.coverage_pct, effective_locale),
                    _format_pct(post_ws.coverage_pct, effective_locale),
                    "—",
                ],
            ]
            wc_tbl = Table(
                wc_data,
                colWidths=[2.4 * inch, 1.7 * inch, 1.7 * inch, 1.7 * inch],
            )
            wc_tbl.setStyle(sub_tbl_style)
            story.append(wc_tbl)

        # 7. Period-by-Period Comparison Table
        story.append(
            Paragraph(_esc(t(effective_locale, "period_comparison").upper()), section_style)
        )
        monthly_data: list[list[Any]] = [
            [
                Paragraph(_esc(t(effective_locale, "period")), cell_bold_style),
                Paragraph(
                    _esc(f"{t(effective_locale, 'counterfactual')} ({unit})"), cell_bold_style
                ),
                Paragraph(_esc(f"{t(effective_locale, 'actual')} ({unit})"), cell_bold_style),
                Paragraph(
                    _esc(f"{t(effective_locale, 'avoided_energy')} ({unit})"), cell_bold_style
                ),
                Paragraph(_esc(t(effective_locale, "avg_temp")), cell_bold_style),
            ]
        ]
        for row in sav.monthly_comparison:
            temp_txt = (
                format_metric_number(row.avg_temperature_c, effective_locale)
                if row.avg_temperature_c is not None
                else "N/A"
            )
            monthly_data.append(
                [
                    row.period_start.strftime("%Y-%m"),
                    format_metric_number(row.counterfactual_kwh, effective_locale),
                    format_metric_number(row.actual_kwh, effective_locale),
                    format_metric_number(row.avoided_kwh, effective_locale),
                    temp_txt,
                ]
            )
        monthly_tbl = Table(
            monthly_data,
            colWidths=[1.15 * inch, 1.8 * inch, 1.6 * inch, 1.6 * inch, 1.35 * inch],
            repeatRows=1,
        )
        monthly_tbl.setStyle(sub_tbl_style)
        story.append(monthly_tbl)

        # 7b. Optional Compliance Checklist
        if payload.compliance_checklist:
            story.append(
                Paragraph(_esc(t(effective_locale, "compliance_heading").upper()), section_style)
            )
            cl_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "standard")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "req_id")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "requirement")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "status")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "evidence")), cell_bold_style),
                ]
            ]
            for item in payload.compliance_checklist:
                cl_data.append(
                    [
                        item.standard,
                        item.requirement_id,
                        Paragraph(_esc(item.requirement_label), cell_style),
                        _status_label(item.status, effective_locale),
                        Paragraph(_esc(item.evidence), cell_style),
                    ]
                )
            cl_tbl = Table(
                cl_data,
                colWidths=[1.05 * inch, 1.0 * inch, 2.35 * inch, 0.9 * inch, 2.2 * inch],
                repeatRows=1,
            )
            cl_tbl.setStyle(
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
            story.append(cl_tbl)

        # 8. Optional NRE Change-Point Screening Appendix
        if nre_result is not None:
            story.append(
                Paragraph(_esc(t(effective_locale, "nre_heading").upper()), section_style)
            )
            story.append(
                Paragraph(
                    f"<b>{_esc(t(effective_locale, 'nre_method'))}:</b> "
                    f"{_esc(nre_result.method)}  |  "
                    f"<b>{_esc(t(effective_locale, 'nre_penalty'))}:</b> "
                    f"{format_metric_number(nre_result.penalty_value, effective_locale)}  |  "
                    f"<b>{_esc(t(effective_locale, 'nre_min_segment'))}:</b> "
                    f"{format_metric_number(nre_result.min_segment_size, effective_locale)}  |  "
                    f"<b>{_esc(t(effective_locale, 'observations'))}:</b> "
                    f"{format_metric_number(nre_result.n_observations, effective_locale)}  |  "
                    f"<b>{_esc(t(effective_locale, 'nre_detected_count'))}:</b> "
                    f"{format_metric_number(len(nre_result.change_points), effective_locale)}",
                    meta_style,
                )
            )
            story.append(
                Paragraph(
                    f"{_esc(nre_result.diagnostic_summary)} "
                    f"<i>({_esc(t(effective_locale, 'nre_audit_note'))})</i>",
                    body_style,
                )
            )
            if nre_result.filtered_nre_summary is not None:
                fnre = nre_result.filtered_nre_summary
                story.append(
                    Paragraph(
                        f"<b>{_esc(t(effective_locale, 'nre_filter_method'))}:</b> "
                        f"{_esc(fnre.filter_method)}  |  "
                        f"{_esc(t(effective_locale, 'nre_raw_pelt_breaks'))}: "
                        f"{format_metric_number(fnre.raw_pelt_break_count, effective_locale)}  |  "
                        f"{_esc(t(effective_locale, 'nre_filtered_breaks'))}: "
                        f"{format_metric_number(fnre.filtered_break_count, effective_locale)}  |  "
                        f"{_esc(t(effective_locale, 'nre_suppressed_breaks'))}: "
                        f"{format_metric_number(fnre.suppressed_break_count, effective_locale)}"
                        "  |  "
                        f"{_esc(t(effective_locale, 'nre_rule1_params'))}: "
                        f"{_esc(t(effective_locale, 'nre_slope_threshold'))} &gt;= "
                        f"{format_metric_number(fnre.slope_threshold, effective_locale)}, "
                        f"{_esc(t(effective_locale, 'nre_min_segment_days'))} &gt;= "
                        f"{format_metric_number(fnre.min_segment_days, effective_locale)}, "
                        f"{_esc(t(effective_locale, 'nre_proximity_k'))} = "
                        f"{format_metric_number(fnre.proximity_k, effective_locale)}",
                        meta_style,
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
                    locale=effective_locale,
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
                        Paragraph(_esc(t(effective_locale, "change_date")), cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "segment")), cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "pre_mean")), cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "post_mean")), cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "shift")), cell_bold_style),
                        Paragraph("z", cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "severity")), cell_bold_style),
                        Paragraph(_esc(t(effective_locale, "explanation")), cell_bold_style),
                    ]
                ]
                for cp in nre_result.change_points:
                    cp_data.append(
                        [
                            cp.change_date.isoformat(),
                            f"{cp.segment_start.isoformat()} {t(effective_locale, 'to')} "
                            f"{cp.segment_end.isoformat()}",
                            format_metric_number(cp.pre_mean_residual, effective_locale),
                            format_metric_number(cp.post_mean_residual, effective_locale),
                            format_metric_number(cp.mean_shift, effective_locale),
                            format_metric_number(cp.z_score, effective_locale),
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

        # 8b. Optional Manual NRA Site-Event Appendix
        if effective_nra:
            story.append(
                Paragraph(_esc(t(effective_locale, "manual_nra_heading").upper()), section_style)
            )
            story.append(
                Paragraph(f"<i>{_esc(t(effective_locale, 'manual_nra_note'))}</i>", meta_style)
            )
            story.append(Spacer(1, 3))
            nra_data: list[list[Any]] = [
                [
                    Paragraph(_esc(t(effective_locale, "entry_id")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "event_date")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "category")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "description")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "reported_by")), cell_bold_style),
                ]
            ]
            for entry in effective_nra:
                date_str = entry.event_date.isoformat()
                if entry.end_date is not None:
                    date_str += f" {t(effective_locale, 'to')} {entry.end_date.isoformat()}"
                desc_str = entry.description
                if entry.estimated_impact_note:
                    desc_str += f" [{entry.estimated_impact_note}]"
                nra_data.append(
                    [
                        entry.entry_id,
                        date_str,
                        entry.category,
                        Paragraph(_esc(desc_str), cell_style),
                        entry.reported_by or "—",
                    ]
                )
            nra_tbl = Table(
                nra_data,
                colWidths=[0.85 * inch, 1.3 * inch, 1.15 * inch, 3.15 * inch, 1.05 * inch],
                repeatRows=1,
            )
            nra_tbl.setStyle(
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
            story.append(nra_tbl)

        # 8c. Optional v2.7.0 Pre-Retrofit Static Factor & Disqualifier Checklist
        if effective_sfc is not None:
            sfc = effective_sfc
            sfc_badge = (
                t(effective_locale, "static_factor_risk_detected")
                if sfc.disqualifier_risk_detected
                else t(effective_locale, "static_factor_no_risk")
            )
            story.append(
                Paragraph(
                    _esc(f"{t(effective_locale, 'static_factor_heading')} ({sfc_badge})").upper(),
                    section_style,
                )
            )
            story.append(
                Paragraph(
                    f"<b>{_esc(t(effective_locale, 'static_factor_checklist_id'))}:</b> "
                    f"{_esc(sfc.checklist_id)}  |  "
                    f"<b>{_esc(t(effective_locale, 'program_profile'))}:</b> "
                    f"{_esc(sfc.program_profile)}  |  "
                    f"<b>{_esc(t(effective_locale, 'static_factor_recorded_at'))}:</b> "
                    f"{_esc(sfc.recorded_at.isoformat())}",
                    meta_style,
                )
            )
            story.append(Spacer(1, 3))
            sfc_data: list[list[Any]] = [
                [
                    Paragraph(
                        _esc(t(effective_locale, "static_factor_dimension")), cell_bold_style
                    ),
                    Paragraph(_esc(t(effective_locale, "status")), cell_bold_style),
                    Paragraph(_esc(t(effective_locale, "static_factor_notes")), cell_bold_style),
                ]
            ]
            for dim_label, raw_status, notes_str in _static_factor_rows(sfc, effective_locale):
                sfc_data.append(
                    [
                        Paragraph(_esc(dim_label), cell_style),
                        _static_factor_status_label(raw_status, effective_locale),
                        Paragraph(_esc(notes_str), cell_style),
                    ]
                )
            sfc_tbl = Table(
                sfc_data,
                colWidths=[2.55 * inch, 0.95 * inch, content_width - 3.5 * inch],
                repeatRows=1,
            )
            sfc_tbl.setStyle(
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
            story.append(sfc_tbl)
            if sfc.summary_note is not None:
                story.append(Spacer(1, 3))
                story.append(
                    Paragraph(
                        f"<b>{_esc(t(effective_locale, 'static_factor_summary'))}:</b> "
                        f"{_esc(sfc.summary_note)}",
                        meta_style,
                    )
                )

        # 9. Data Quality & Audit Trail
        suff = profile.sufficiency
        story.append(
            Paragraph(_esc(t(effective_locale, "data_quality_heading").upper()), section_style)
        )
        story.append(
            Paragraph(
                f"{_esc(t(effective_locale, 'source_file'))}: {_esc(profile.file_path)}  |  "
                f"{_esc(t(effective_locale, 'meter_span'))}: {profile.date_start.isoformat()} "
                f"{_esc(t(effective_locale, 'to'))} {profile.date_end.isoformat()}  |  "
                f"{_esc(t(effective_locale, 'total_intervals'))}: "
                f"{format_metric_number(profile.total_intervals, effective_locale)}  |  "
                f"{_esc(t(effective_locale, 'missing_intervals'))}: "
                f"{format_metric_number(profile.missing_interval_count, effective_locale)} "
                f"({_format_pct(suff.missing_interval_pct, effective_locale)})  |  "
                f"{_esc(t(effective_locale, 'data_sufficiency'))}: "
                f"{_esc(suff.status.value.upper())} "
                f"({format_metric_number(suff.observed_days, effective_locale)} / "
                f"{format_metric_number(suff.min_required_days, effective_locale)} "
                f"{_esc(t(effective_locale, 'observed_days'))})",
                meta_style,
            )
        )
        for rec in profile.audit_trail:
            story.append(
                Paragraph(
                    f"<b>{_esc(rec.step)}:</b> {_esc(rec.description)} "
                    f"({_esc(t(effective_locale, 'affected_rows'))}: "
                    f"{format_metric_number(rec.affected_rows, effective_locale)})",
                    bullet_style,
                    bulletText="•",
                )
            )
        if not profile.audit_trail:
            story.append(Paragraph(_esc(t(effective_locale, "none_recorded")), meta_style))

        footer_badge = f"{t(effective_locale, 'grounding_verified')} {t(effective_locale, 'pass')}"
        page_lbl = t(effective_locale, "page")
        doc = SimpleDocTemplate(
            str(dest),
            pagesize=letter,
            leftMargin=0.5 * inch,
            rightMargin=0.5 * inch,
            topMargin=0.45 * inch,
            bottomMargin=0.52 * inch,
            title=f"{t(effective_locale, 'report_title')} — {payload.site_id}",
            author="meter-audit",
        )
        doc.build(
            story,
            onFirstPage=lambda c, d: _draw_footer(c, d, payload.report_id, footer_badge, page_lbl),
            onLaterPages=lambda c, d: _draw_footer(c, d, payload.report_id, footer_badge, page_lbl),
        )

    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"Failed to write non-empty PDF report to '{dest}'.")
    return dest
