"""Verify exported Draft 2020-12 JSON Schemas stay locked to Pydantic models."""

from __future__ import annotations

import json
from datetime import date

import jsonschema  # type: ignore[import-untyped]
import pytest

from contracts import (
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
    Granularity,
    IngestRawDocumentInput,
    IngestRawDocumentOutput,
    ListPreAuditFlagsInput,
    ListPreAuditFlagsOutput,
    ModelType,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    ProfileMeterFileInput,
    ProfileMeterFileOutput,
    RecordStaticFactorChecklistInput,
    RecordStaticFactorChecklistOutput,
    SavePreAuditFlagInput,
    SavePreAuditFlagOutput,
    ToolStatus,
    VerifyAuditBundleInput,
    VerifyAuditBundleOutput,
)
from contracts.export_schemas import SCHEMA_DIR, SCHEMA_MODELS, render_schema_json
from contracts.tests.factories import (
    make_audit_bundle_export_result,
    make_audit_bundle_verification_result,
    make_audit_comparison_payload,
    make_audit_evidence_manifest,
    make_baseline_artifact,
    make_bill_table_row,
    make_compliance_checklist_item,
    make_compliance_gate_result,
    make_dual_fuel_account_result,
    make_executive_report,
    make_exploratory_trend_payload,
    make_export_artifact_status,
    make_filtered_nre_summary,
    make_forensic_warning,
    make_goodness_of_fit,
    make_grid_emission_factor,
    make_ingestion_cleaned_artifact,
    make_ingestion_manifest_entry,
    make_ingestion_reconciliation_summary,
    make_ingestion_source_provenance,
    make_insufficient_sufficiency,
    make_invoice_checksum_summary,
    make_jurisdiction_profile_hint,
    make_location_query,
    make_manual_nra_entry,
    make_markup_selection,
    make_mds_triage_result,
    make_meter_profile,
    make_meter_series,
    make_nre_detection_result,
    make_pdf_page_triage_record,
    make_pdf_triage_summary,
    make_period_weather_summary,
    make_pii_redaction_summary,
    make_pre_audit_flag,
    make_pre_audit_flags_log,
    make_program_compliance_verdict,
    make_report_branding_config,
    make_review_board_payload,
    make_savings_result,
    make_slope_break_diagnostic,
    make_static_factor_checklist,
    make_tariff_schedule,
    make_temp_counterfactual_curve_point,
    make_temp_scatter_point,
    make_time_series_plot_point,
    make_weather_comparison_summary,
    make_weather_series,
)

EXPECTED_SAMPLE_INSTANCES: dict[str, object] = {
    "meter_series": make_meter_series(),
    "meter_profile": make_meter_profile(),
    "weather_series": make_weather_series(),
    "baseline_model_artifact": make_baseline_artifact(),
    "goodness_of_fit_result": make_goodness_of_fit(),
    "savings_result": make_savings_result(),
    "executive_report_payload": make_executive_report(),
    "profile_meter_file_input": ProfileMeterFileInput(file_path="data/meter.csv"),
    "profile_meter_file_output": ProfileMeterFileOutput(
        status=ToolStatus.OK, profile=make_meter_profile()
    ),
    "fetch_weather_input": FetchWeatherInput(
        location=make_location_query(),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
        granularity=Granularity.MONTHLY,
    ),
    "fetch_weather_output": FetchWeatherOutput(
        status=ToolStatus.OK, weather_series=make_weather_series()
    ),
    "fit_baseline_input": FitBaselineInput(
        meter_series=make_meter_series(),
        weather_series=make_weather_series(),
        baseline_start=date(2024, 1, 1),
        baseline_end=date(2024, 3, 1),
        model_type=ModelType.CALTRACK_BILLING,
    ),
    "fit_baseline_output": FitBaselineOutput(
        status=ToolStatus.OK, baseline_model=make_baseline_artifact()
    ),
    "evaluate_fit_input": EvaluateFitInput(baseline_model_id="model-001"),
    "evaluate_fit_output": EvaluateFitOutput(
        status=ToolStatus.OK, fit_result=make_goodness_of_fit()
    ),
    "calculate_savings_input": CalculateSavingsInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(),
        post_weather_series=make_weather_series(),
    ),
    "calculate_savings_output": CalculateSavingsOutput(
        status=ToolStatus.OK, savings=make_savings_result()
    ),
    "exploratory_trend_payload": make_exploratory_trend_payload(),
    "nre_detection_result": make_nre_detection_result(),
    "detect_nre_input": DetectNreInput(
        baseline_model_id="model-001",
        post_meter_series=make_meter_series(granularity=Granularity.DAILY),
        post_weather_series=make_weather_series(granularity=Granularity.DAILY),
    ),
    "detect_nre_output": DetectNreOutput(
        status=ToolStatus.OK, nre_result=make_nre_detection_result()
    ),
    "tariff_schedule": make_tariff_schedule(),
    "grid_emission_factor": make_grid_emission_factor(),
    "slope_break_diagnostic": make_slope_break_diagnostic(),
    "manual_nra_entry": make_manual_nra_entry(),
    "dual_fuel_account_result": make_dual_fuel_account_result(),
    "report_branding_config": make_report_branding_config(),
    "compliance_checklist_item": make_compliance_checklist_item(),
    "audit_evidence_manifest": make_audit_evidence_manifest(),
    "calculate_dual_fuel_savings_input": CalculateDualFuelSavingsInput(
        site_id="site-on-01",
        electricity_savings=make_dual_fuel_account_result().electricity_savings,
        gas_savings=make_dual_fuel_account_result().gas_savings,
        currency="CAD",
    ),
    "calculate_dual_fuel_savings_output": CalculateDualFuelSavingsOutput(
        status=ToolStatus.OK,
        dual_fuel_result=make_dual_fuel_account_result(),
    ),
    "export_retscreen_handoff_input": ExportRetscreenHandoffInput(
        report_payload=make_executive_report(),
        output_dir="exports/retscreen",
        format="csv",
        locale="en",
    ),
    "export_retscreen_handoff_output": ExportRetscreenHandoffOutput(
        status=ToolStatus.OK,
        output_path="exports/retscreen/summary.csv",
        row_count=12,
        sha256="c" * 64,
    ),
    "build_audit_evidence_bundle_input": BuildAuditEvidenceBundleInput(
        bundle_id="bundle-001",
        site_id="site-syr-01",
        output_dir="exports/bundle-001",
        baseline_model=make_baseline_artifact(),
        goodness_of_fit=make_goodness_of_fit(),
        savings=make_savings_result(),
        meter_profile=make_meter_profile(),
        weather_series=make_weather_series(),
        report_payload=make_executive_report(),
        locale="en",
    ),
    "build_audit_evidence_bundle_output": BuildAuditEvidenceBundleOutput(
        status=ToolStatus.OK,
        manifest=make_audit_evidence_manifest(),
        bundle_path="exports/bundle-001",
    ),
    "period_weather_summary": make_period_weather_summary(),
    "weather_comparison_summary": make_weather_comparison_summary(),
    "audit_comparison_payload": make_audit_comparison_payload(),
    "build_exploratory_trend_input": BuildExploratoryTrendInput(
        payload_id="explore-001",
        site_id="site-syr-01",
        meter_profile=make_meter_profile(granularity=Granularity.DAILY).model_copy(
            update={"sufficiency": make_insufficient_sufficiency()}
        ),
        weather_series=make_weather_series(granularity=Granularity.DAILY),
    ),
    "compare_retrofit_periods_input": CompareRetrofitPeriodsInput(
        pre_profile_input=ProfileMeterFileInput(file_path="data/pre.csv"),
        post_profile_input=ProfileMeterFileInput(file_path="data/post.csv"),
        site_id="site-syr-01",
    ),
    "compare_retrofit_periods_output": CompareRetrofitPeriodsOutput(
        status=ToolStatus.OK,
        audit_ready=True,
        audit_comparison=make_audit_comparison_payload(),
        baseline_model=make_baseline_artifact(),
    ),
    "audit_bundle_export_result": make_audit_bundle_export_result(),
    "audit_bundle_verification_result": make_audit_bundle_verification_result(),
    "export_audit_bundle_input": ExportAuditBundleInput(
        bundle_id="bundle-001",
        site_id="site-syr-01",
        output_dir="exports/bundle-001",
        bundle_format="zip",
        baseline_model=make_baseline_artifact(),
        goodness_of_fit=make_goodness_of_fit(),
        savings=make_savings_result(),
        meter_profile=make_meter_profile(),
        weather_series=make_weather_series(),
        report_payload=make_executive_report(),
        include_pdf=True,
        locale="en",
    ),
    "export_audit_bundle_output": ExportAuditBundleOutput(
        status=ToolStatus.OK,
        export_result=make_audit_bundle_export_result(),
    ),
    "verify_audit_bundle_input": VerifyAuditBundleInput(
        bundle_path="exports/bundle-001.zip",
        verify_grounding=True,
    ),
    "verify_audit_bundle_output": VerifyAuditBundleOutput(
        status=ToolStatus.OK,
        verification=make_audit_bundle_verification_result(),
    ),
    "markup_selection": make_markup_selection(),
    "pre_audit_flag": make_pre_audit_flag(),
    "pre_audit_flags_log": make_pre_audit_flags_log(),
    "time_series_plot_point": make_time_series_plot_point(),
    "temp_scatter_point": make_temp_scatter_point(),
    "temp_counterfactual_curve_point": make_temp_counterfactual_curve_point(),
    "bill_table_row": make_bill_table_row(),
    "export_artifact_status": make_export_artifact_status(),
    "review_board_payload": make_review_board_payload(),
    "paginate_meter_rows_input": PaginateMeterRowsInput(
        file_path="cleaned/bills.csv",
        offset=0,
        limit=50,
    ),
    "paginate_meter_rows_output": PaginateMeterRowsOutput(
        status=ToolStatus.OK,
        rows=(make_bill_table_row(),),
        total_rows=1,
        offset=0,
        limit=50,
        has_more=False,
    ),
    "save_pre_audit_flag_input": SavePreAuditFlagInput(
        flag=make_pre_audit_flag(),
        site_id="site-syr-01",
    ),
    "save_pre_audit_flag_output": SavePreAuditFlagOutput(
        status=ToolStatus.OK,
        flag=make_pre_audit_flag(),
        total_flags=1,
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    ),
    "list_pre_audit_flags_input": ListPreAuditFlagsInput(site_id="site-syr-01"),
    "list_pre_audit_flags_output": ListPreAuditFlagsOutput(
        status=ToolStatus.OK,
        flags=(make_pre_audit_flag(),),
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    ),
    "delete_pre_audit_flag_input": DeletePreAuditFlagInput(
        flag_id="flag-001",
        site_id="site-syr-01",
    ),
    "delete_pre_audit_flag_output": DeletePreAuditFlagOutput(
        status=ToolStatus.OK,
        deleted_flag=make_pre_audit_flag(),
        total_flags=0,
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    ),
    "compliance_gate_result": make_compliance_gate_result(),
    "program_compliance_verdict": make_program_compliance_verdict(),
    "mds_triage_result": make_mds_triage_result(),
    "filtered_nre_summary": make_filtered_nre_summary(),
    "static_factor_checklist": make_static_factor_checklist(),
    "record_static_factor_checklist_input": RecordStaticFactorChecklistInput(
        checklist=make_static_factor_checklist(),
    ),
    "record_static_factor_checklist_output": RecordStaticFactorChecklistOutput(
        status=ToolStatus.OK,
        checklist=make_static_factor_checklist(),
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    ),
    "jurisdiction_profile_hint": make_jurisdiction_profile_hint(),
    "pii_redaction_summary": make_pii_redaction_summary(),
    "export_review_artifact_input": ExportReviewArtifactInput(
        artifact_id="art-pdf-001",
        site_id="site-syr-01",
        artifact_format="PDF",
        report_payload=make_executive_report(),
    ),
    "export_review_artifact_output": ExportReviewArtifactOutput(
        status=ToolStatus.OK,
        output_path="exports/site-syr-01_executive_report.pdf",
        artifact_format="PDF",
        sha256="a" * 64,
        size_bytes=4096,
    ),
    "pdf_page_triage_record": make_pdf_page_triage_record(),
    "pdf_triage_summary": make_pdf_triage_summary(),
    "invoice_checksum_summary": make_invoice_checksum_summary(),
    "forensic_warning": make_forensic_warning(),
    "ingestion_source_provenance": make_ingestion_source_provenance(),
    "ingestion_cleaned_artifact": make_ingestion_cleaned_artifact(),
    "ingestion_reconciliation_summary": make_ingestion_reconciliation_summary(),
    "ingestion_manifest_entry": make_ingestion_manifest_entry(),
    "ingest_raw_document_input": IngestRawDocumentInput(
        file_path="raw/HydroQC_Facture_2025.pdf",
        source_timezone="America/Montreal",
        country_code="CA",
        region_code="CA-QC",
    ),
    "ingest_raw_document_output": IngestRawDocumentOutput(
        status=ToolStatus.OK,
        cache_hit=False,
        cleaned_file_path="cleaned/elec_src_99999999_20261230T183000Z.csv",
        opaque_handle="elec_src_99999999",
        source_sha256="9" * 64,
        cleaned_sha256="4" * 64,
        manifest_rel_path="logs/ingestion_manifest.json",
        manifest_entry=make_ingestion_manifest_entry(),
        profile=make_meter_profile(),
    ),
}


def test_all_expected_schema_files_exist() -> None:
    expected = {f"{name}.schema.json" for name in SCHEMA_MODELS}
    actual = {path.name for path in SCHEMA_DIR.glob("*.schema.json")}
    assert actual == expected
    assert len(SCHEMA_MODELS) == 85


@pytest.mark.parametrize("name", sorted(SCHEMA_MODELS))
def test_exported_schema_matches_live_model_and_validates_sample(name: str) -> None:
    schema_path = SCHEMA_DIR / f"{name}.schema.json"
    exported_text = schema_path.read_text(encoding="utf-8")
    live_text = render_schema_json(SCHEMA_MODELS[name])
    assert exported_text == live_text, f"Schema drift detected for {name}; re-run export_schemas."

    schema = json.loads(exported_text)
    jsonschema.Draft202012Validator.check_schema(schema)

    sample = EXPECTED_SAMPLE_INSTANCES[name]
    payload = json.loads(sample.model_dump_json())  # type: ignore[attr-defined]
    jsonschema.validate(instance=payload, schema=schema)
