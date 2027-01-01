"""Deterministic Draft 2020-12 JSON Schema exporter for all frozen contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

from pydantic import BaseModel

from contracts.jurisdiction import JurisdictionProfileHint
from contracts.mcp_app import (
    BillTableRow,
    ExportArtifactStatus,
    MarkupSelection,
    PreAuditFlag,
    PreAuditFlagsLog,
    ReviewBoardPayload,
    TempCounterfactualCurvePoint,
    TempScatterPoint,
    TimeSeriesPlotPoint,
)
from contracts.meter import (
    ForensicWarning,
    IngestionCleanedArtifact,
    IngestionManifestEntry,
    IngestionReconciliationSummary,
    IngestionSourceProvenance,
    InvoiceChecksumSummary,
    MeterProfile,
    MeterSeries,
    PdfPageTriageRecord,
    PdfTriageSummary,
    PiiRedactionSummary,
)
from contracts.mv import (
    BaselineModelArtifact,
    ComplianceGateResult,
    DualFuelAccountResult,
    FilteredNreSummary,
    GoodnessOfFitResult,
    ManualNraEntry,
    MdsTriageResult,
    NreDetectionResult,
    ProgramComplianceVerdict,
    SavingsResult,
    SlopeBreakDiagnostic,
)
from contracts.reporting import (
    AuditBundleExportResult,
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceManifest,
    ComplianceChecklistItem,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    ReportBrandingConfig,
    StaticFactorChecklist,
)
from contracts.tariffs import GridEmissionFactor, TariffSchedule
from contracts.tools import (
    BuildAuditEvidenceBundleInput,
    BuildAuditEvidenceBundleOutput,
    BuildExploratoryTrendInput,
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    CompareRetrofitPeriodsInput,
    CompareRetrofitPeriodsOutput,
    DeletePreAuditFlagInput,
    DeletePreAuditFlagOutput,
    DetectNreInput,
    DetectNreOutput,
    EvaluateFitInput,
    EvaluateFitOutput,
    ExportAuditBundleInput,
    ExportAuditBundleOutput,
    ExportRetscreenHandoffInput,
    ExportRetscreenHandoffOutput,
    ExportReviewArtifactInput,
    ExportReviewArtifactOutput,
    FetchWeatherInput,
    FetchWeatherOutput,
    FitBaselineInput,
    FitBaselineOutput,
    IngestRawDocumentInput,
    IngestRawDocumentOutput,
    ListPreAuditFlagsInput,
    ListPreAuditFlagsOutput,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    RecordStaticFactorChecklistInput,
    RecordStaticFactorChecklistOutput,
    SavePreAuditFlagInput,
    SavePreAuditFlagOutput,
    VerifyAuditBundleInput,
    VerifyAuditBundleOutput,
)
from contracts.weather import PeriodWeatherSummary, WeatherComparisonSummary, WeatherSeries

SCHEMA_DIR: Final[Path] = Path(__file__).resolve().parent / "schemas"

SCHEMA_MODELS: Final[dict[str, type[BaseModel]]] = {
    "meter_series": MeterSeries,
    "meter_profile": MeterProfile,
    "weather_series": WeatherSeries,
    "baseline_model_artifact": BaselineModelArtifact,
    "goodness_of_fit_result": GoodnessOfFitResult,
    "savings_result": SavingsResult,
    "executive_report_payload": ExecutiveReportPayload,
    "profile_meter_file_input": ProfileMeterFileInput,
    "profile_meter_file_output": ProfileMeterFileOutput,
    "fetch_weather_input": FetchWeatherInput,
    "fetch_weather_output": FetchWeatherOutput,
    "fit_baseline_input": FitBaselineInput,
    "fit_baseline_output": FitBaselineOutput,
    "evaluate_fit_input": EvaluateFitInput,
    "evaluate_fit_output": EvaluateFitOutput,
    "calculate_savings_input": CalculateSavingsInput,
    "calculate_savings_output": CalculateSavingsOutput,
    "exploratory_trend_payload": ExploratoryTrendPayload,
    "nre_detection_result": NreDetectionResult,
    "detect_nre_input": DetectNreInput,
    "detect_nre_output": DetectNreOutput,
    "tariff_schedule": TariffSchedule,
    "grid_emission_factor": GridEmissionFactor,
    "slope_break_diagnostic": SlopeBreakDiagnostic,
    "manual_nra_entry": ManualNraEntry,
    "dual_fuel_account_result": DualFuelAccountResult,
    "report_branding_config": ReportBrandingConfig,
    "compliance_checklist_item": ComplianceChecklistItem,
    "audit_evidence_manifest": AuditEvidenceManifest,
    "calculate_dual_fuel_savings_input": CalculateDualFuelSavingsInput,
    "calculate_dual_fuel_savings_output": CalculateDualFuelSavingsOutput,
    "export_retscreen_handoff_input": ExportRetscreenHandoffInput,
    "export_retscreen_handoff_output": ExportRetscreenHandoffOutput,
    "build_audit_evidence_bundle_input": BuildAuditEvidenceBundleInput,
    "build_audit_evidence_bundle_output": BuildAuditEvidenceBundleOutput,
    "period_weather_summary": PeriodWeatherSummary,
    "weather_comparison_summary": WeatherComparisonSummary,
    "audit_comparison_payload": AuditComparisonPayload,
    "build_exploratory_trend_input": BuildExploratoryTrendInput,
    "compare_retrofit_periods_input": CompareRetrofitPeriodsInput,
    "compare_retrofit_periods_output": CompareRetrofitPeriodsOutput,
    "audit_bundle_export_result": AuditBundleExportResult,
    "audit_bundle_verification_result": AuditBundleVerificationResult,
    "export_audit_bundle_input": ExportAuditBundleInput,
    "export_audit_bundle_output": ExportAuditBundleOutput,
    "verify_audit_bundle_input": VerifyAuditBundleInput,
    "verify_audit_bundle_output": VerifyAuditBundleOutput,
    "markup_selection": MarkupSelection,
    "pre_audit_flag": PreAuditFlag,
    "pre_audit_flags_log": PreAuditFlagsLog,
    "time_series_plot_point": TimeSeriesPlotPoint,
    "temp_scatter_point": TempScatterPoint,
    "temp_counterfactual_curve_point": TempCounterfactualCurvePoint,
    "bill_table_row": BillTableRow,
    "export_artifact_status": ExportArtifactStatus,
    "review_board_payload": ReviewBoardPayload,
    "paginate_meter_rows_input": PaginateMeterRowsInput,
    "paginate_meter_rows_output": PaginateMeterRowsOutput,
    "save_pre_audit_flag_input": SavePreAuditFlagInput,
    "save_pre_audit_flag_output": SavePreAuditFlagOutput,
    "list_pre_audit_flags_input": ListPreAuditFlagsInput,
    "list_pre_audit_flags_output": ListPreAuditFlagsOutput,
    "delete_pre_audit_flag_input": DeletePreAuditFlagInput,
    "delete_pre_audit_flag_output": DeletePreAuditFlagOutput,
    "compliance_gate_result": ComplianceGateResult,
    "program_compliance_verdict": ProgramComplianceVerdict,
    "mds_triage_result": MdsTriageResult,
    "filtered_nre_summary": FilteredNreSummary,
    "static_factor_checklist": StaticFactorChecklist,
    "record_static_factor_checklist_input": RecordStaticFactorChecklistInput,
    "record_static_factor_checklist_output": RecordStaticFactorChecklistOutput,
    "jurisdiction_profile_hint": JurisdictionProfileHint,
    "pii_redaction_summary": PiiRedactionSummary,
    "export_review_artifact_input": ExportReviewArtifactInput,
    "export_review_artifact_output": ExportReviewArtifactOutput,
    "pdf_page_triage_record": PdfPageTriageRecord,
    "pdf_triage_summary": PdfTriageSummary,
    "invoice_checksum_summary": InvoiceChecksumSummary,
    "forensic_warning": ForensicWarning,
    "ingestion_source_provenance": IngestionSourceProvenance,
    "ingestion_cleaned_artifact": IngestionCleanedArtifact,
    "ingestion_reconciliation_summary": IngestionReconciliationSummary,
    "ingestion_manifest_entry": IngestionManifestEntry,
    "ingest_raw_document_input": IngestRawDocumentInput,
    "ingest_raw_document_output": IngestRawDocumentOutput,
}


def render_schema_json(model: type[BaseModel]) -> str:
    """Render a deterministic JSON Schema string for the given Pydantic model."""
    schema = model.model_json_schema()
    return json.dumps(schema, sort_keys=True, indent=2) + "\n"


def export_all_schemas(output_dir: Path = SCHEMA_DIR) -> list[Path]:
    """Write all frozen Draft 2020-12 JSON Schema files to `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, model in SCHEMA_MODELS.items():
        path = output_dir / f"{name}.schema.json"
        content = render_schema_json(model)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written.append(path)
    return written


if __name__ == "__main__":
    paths = export_all_schemas()
    print(f"Exported {len(paths)} JSON Schemas to {SCHEMA_DIR}")
