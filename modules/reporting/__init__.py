"""Reporting module: deterministic charts, EN/FR reports, PDF/RETScreen/bundle exports."""

from modules.reporting.charts import (
    generate_actual_vs_counterfactual_chart,
    generate_energy_vs_temp_chart,
    generate_exploratory_pre_post_chart,
    generate_exploratory_raw_trend_chart,
    generate_nre_residuals_chart,
)
from modules.reporting.comparison import build_audit_comparison_payload
from modules.reporting.evidence_bundle import (
    AuditBundleInsufficientDataError,
    build_audit_evidence_bundle,
    export_audit_evidence_bundle,
    verify_audit_evidence_bundle,
)
from modules.reporting.i18n import (
    build_compliance_checklist,
    resolve_safe_logo_path,
    validate_accent_color,
)
from modules.reporting.pdf_export import export_executive_pdf
from modules.reporting.retscreen import export_retscreen_handoff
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
    "AuditBundleInsufficientDataError",
    "GroundingVerificationError",
    "GroundingVerificationResult",
    "GroundingViolation",
    "assert_report_grounded",
    "build_audit_comparison_payload",
    "build_audit_evidence_bundle",
    "build_compliance_checklist",
    "build_executive_report",
    "build_exploratory_trend_payload",
    "build_grounded_claims",
    "export_audit_evidence_bundle",
    "export_executive_pdf",
    "export_retscreen_handoff",
    "format_currency",
    "format_metric_number",
    "generate_actual_vs_counterfactual_chart",
    "generate_energy_vs_temp_chart",
    "generate_exploratory_pre_post_chart",
    "generate_exploratory_raw_trend_chart",
    "generate_nre_residuals_chart",
    "process_report_payload",
    "render_html_report",
    "render_markdown_report",
    "resolve_safe_logo_path",
    "validate_accent_color",
    "verify_audit_evidence_bundle",
    "verify_report_grounding",
]
