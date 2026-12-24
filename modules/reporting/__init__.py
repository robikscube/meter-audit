"""Reporting module: deterministic charts, 1-page reports, PDF export, and grounding verifier."""

from modules.reporting.charts import (
    generate_actual_vs_counterfactual_chart,
    generate_exploratory_raw_trend_chart,
    generate_nre_residuals_chart,
)
from modules.reporting.pdf_export import export_executive_pdf
from modules.reporting.service import (
    build_executive_report,
    build_exploratory_trend_payload,
    process_report_payload,
)
from modules.reporting.templates import (
    build_grounded_claims,
    format_currency,
    format_metric_number,
    render_html_report,
    render_markdown_report,
)
from modules.reporting.verifier import (
    GroundingVerificationError,
    GroundingVerificationResult,
    GroundingViolation,
    assert_report_grounded,
    verify_report_grounding,
)

__all__ = [
    "GroundingVerificationError",
    "GroundingVerificationResult",
    "GroundingViolation",
    "assert_report_grounded",
    "build_executive_report",
    "build_exploratory_trend_payload",
    "build_grounded_claims",
    "export_executive_pdf",
    "format_currency",
    "format_metric_number",
    "generate_actual_vs_counterfactual_chart",
    "generate_exploratory_raw_trend_chart",
    "generate_nre_residuals_chart",
    "process_report_payload",
    "render_html_report",
    "render_markdown_report",
    "verify_report_grounding",
]
