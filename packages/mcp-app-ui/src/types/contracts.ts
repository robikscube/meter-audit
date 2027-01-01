/**
 * TypeScript contract types mirroring `contracts/` (v2.1.0-compatible frozen schemas).
 *
 * Strictly read-only: UI components never compute M&V regressions, savings, or
 * goodness-of-fit metrics. Every numeric claim originates from deterministic JSON.
 */

export type SchemaVersion = "1.0.0" | "2.0.0" | "2.1.0" | "2.2.0" | "2.5.0";
export type LocaleCode = "en" | "fr";
export type Granularity = "monthly" | "daily" | "hourly";
export type FuelType = "electricity" | "natural_gas";
export type EnergyUnit = "kWh" | "Wh" | "MWh" | "therms" | "ccf" | "m3" | "GJ";
export type MeterScope = "whole_building" | "submeter";
export type DataSufficiencyStatus = "pass" | "fail" | "warning";
export type ModelType = "caltrack_billing" | "caltrack_daily" | "hourly_non_solar";
export type NreMethod = "pelt_l2" | "pelt_l1" | "pelt_rbf";
export type NreSeverity = "low" | "moderate" | "high";
export type ZeroDropoutClassification =
  | "meter_dropout_zero_filled"
  | "suspected_meter_dropout"
  | "valid_seasonal_zero";
export type DateGapReason =
  | "explicit_missing"
  | "zero_electricity_to_null"
  | "meter_dropout_zero_filled"
  | "suspected_meter_dropout";
export type ManualNraCategory =
  | "occupancy_change"
  | "schedule_change"
  | "equipment_addition"
  | "equipment_removal"
  | "floor_area_change"
  | "weather_anomaly"
  | "other";

export interface ZeroDropoutSpan {
  span_start: string;
  span_end: string;
  zero_days: number;
  classification: ZeroDropoutClassification;
  converted_to_null: boolean;
  evidence: string;
}

export interface DateGap {
  gap_start: string;
  gap_end: string;
  missing_days: number;
  reason: DateGapReason;
}

export interface DataSufficiencyReport {
  status: DataSufficiencyStatus;
  passed: boolean;
  min_required_days: number;
  observed_days: number;
  missing_interval_count: number;
  missing_interval_pct: number;
  reasons: readonly string[];
  missing_calendar_months: readonly string[];
  date_gaps: readonly DateGap[];
  zero_dropout_spans: readonly ZeroDropoutSpan[];
  observed_billing_periods?: number | null;
  min_required_billing_periods?: number | null;
  observed_hours?: number | null;
  min_required_hours?: number | null;
  remediation_guidance?: string | null;
}

export interface MeterProfile {
  schema_version: SchemaVersion;
  file_path: string;
  detected_columns: readonly string[];
  mapped_timestamp_column: string;
  mapped_value_column: string;
  peak_kw_column?: string | null;
  peak_kva_column?: string | null;
  detected_peak_kw?: number | null;
  detected_peak_kva?: number | null;
  meter_scope: MeterScope;
  detected_unit: EnergyUnit;
  granularity: Granularity;
  date_start: string;
  date_end: string;
  total_intervals: number;
  missing_interval_count: number;
  outlier_timestamps: readonly string[];
  zero_dropout_spans: readonly ZeroDropoutSpan[];
  sufficiency: DataSufficiencyReport;
}

export interface AshraeG14Thresholds {
  granularity: Granularity;
  metric_unit: "percent";
  max_cv_rmse: number;
  max_abs_nmbe: number;
  min_r_squared?: number | null;
}

export interface GoodnessOfFitResult {
  schema_version: SchemaVersion;
  baseline_model_id: string;
  granularity: Granularity;
  cv_rmse: number;
  nmbe: number;
  r_squared: number;
  n_observations: number;
  thresholds: AshraeG14Thresholds;
  passes_ashrae_g14: boolean;
  diagnostic_flags: readonly string[];
}

export interface SlopeBreakDiagnostic {
  detected: boolean;
  threshold_temp_c: number;
  cold_observation_count: number;
  warm_slope_kwh_per_c?: number | null;
  cold_slope_kwh_per_c?: number | null;
  slope_ratio?: number | null;
  breakpoint_temp_c?: number | null;
  diagnostic_note: string;
}

export interface ManualNraEntry {
  entry_id: string;
  event_date: string;
  end_date?: string | null;
  category: ManualNraCategory;
  description: string;
  reported_by?: string | null;
  estimated_impact_note?: string | null;
}

export interface GridEmissionFactor {
  schema_version: SchemaVersion;
  source: "epa_egrid" | "eccc_nir" | "user_override";
  edition: string;
  region_code: string;
  country_code: string;
  effective_year: number;
  kg_co2e_per_kwh: number;
  factor_basis: "average" | "marginal";
  attribution: string;
}

export interface MonthlyComparisonRow {
  period_start: string;
  period_end: string;
  counterfactual_kwh: number;
  actual_kwh: number;
  avoided_kwh: number;
  avg_temperature_c?: number | null;
}

export interface SavingsResult {
  schema_version: SchemaVersion;
  baseline_model_id: string;
  reporting_start: string;
  reporting_end: string;
  unit: EnergyUnit;
  counterfactual_kwh: number;
  actual_kwh: number;
  avoided_kwh: number;
  savings_pct: number;
  uncertainty_pct: number;
  confidence_level: number;
  statistically_significant: boolean;
  rate_per_kwh?: number | null;
  co2_factor_kg_per_kwh?: number | null;
  cost_saved?: number | null;
  currency?: "USD" | "CAD" | null;
  co2_saved_kg?: number | null;
  energy_cost_saved?: number | null;
  demand_cost_saved?: number | null;
  carbon_levy_saved?: number | null;
  demand_billing_unit?: "kw" | "kva" | null;
  tariff_id?: string | null;
  emission_factor_metadata?: GridEmissionFactor | null;
  slope_break_diagnostic?: SlopeBreakDiagnostic | null;
  manual_nra_entries: readonly ManualNraEntry[];
  monthly_comparison: readonly MonthlyComparisonRow[];
}

export interface DualFuelAccountResult {
  schema_version: SchemaVersion;
  site_id: string;
  reporting_start: string;
  reporting_end: string;
  electricity_savings: SavingsResult;
  gas_savings: SavingsResult;
  net_counterfactual_kwh: number;
  net_actual_kwh: number;
  net_avoided_kwh: number;
  net_savings_pct: number;
  currency: "USD" | "CAD";
  net_cost_saved?: number | null;
  net_co2_saved_kg?: number | null;
}

export interface NreChangePoint {
  index: number;
  change_date: string;
  segment_start: string;
  segment_end: string;
  pre_mean_residual: number;
  post_mean_residual: number;
  mean_shift: number;
  z_score: number;
  severity: NreSeverity;
  explanation: string;
}

export interface NreDetectionResult {
  schema_version: SchemaVersion;
  baseline_model_id: string;
  granularity: Granularity;
  method: NreMethod;
  penalty_value: number;
  min_segment_size: number;
  n_observations: number;
  change_points: readonly NreChangePoint[];
  nre_detected: boolean;
  diagnostic_summary: string;
}

export interface ComplianceChecklistItem {
  standard: "ISO_50015" | "IPMVP_Option_C" | "ASHRAE_G14";
  requirement_id: string;
  requirement_label: string;
  status: "pass" | "fail" | "warning" | "not_applicable";
  evidence: string;
}

export interface GroundedMetricClaim {
  claim_id: string;
  source_tool: "evaluate_fit" | "calculate_savings" | "calculate_dual_fuel_savings";
  source_field: string;
  expected_value: number;
  rendered_text: string;
  verified: boolean;
}

export interface ExecutiveReportPayload {
  schema_version: SchemaVersion;
  report_id: string;
  site_id: string;
  generated_at: string;
  locale: LocaleCode;
  meter_profile: MeterProfile;
  goodness_of_fit: GoodnessOfFitResult;
  savings: SavingsResult;
  dual_fuel_summary?: DualFuelAccountResult | null;
  manual_nra_entries: readonly ManualNraEntry[];
  slope_break_diagnostic?: SlopeBreakDiagnostic | null;
  compliance_checklist: readonly ComplianceChecklistItem[];
  markdown_report: string;
  html_report: string;
  grounded_claims: readonly GroundedMetricClaim[];
  grounding_passed: boolean;
}

export interface ExploratoryDataPoint {
  timestamp: string;
  observed_value: number | null;
  temperature_c?: number | null;
  zero_classification?: ZeroDropoutClassification | null;
}

/**
 * Structurally separate fail-closed payload for insufficient baseline data.
 * Contains ZERO savings, counterfactual, cost, carbon, or regression fields.
 */
export interface ExploratoryTrendPayload {
  schema_version: SchemaVersion;
  payload_id: string;
  site_id: string;
  generated_at: string;
  audit_status: "NOT_AUDIT_READY";
  warning_banner: "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA";
  export_certified_report_allowed: false;
  meter_profile: MeterProfile;
  raw_points: readonly ExploratoryDataPoint[];
  missing_month_bands: readonly string[];
  date_gaps: readonly DateGap[];
  zero_dropout_spans: readonly ZeroDropoutSpan[];
  remediation_summary: string;
}

export interface TimeSeriesPlotPoint {
  date: string;
  label: string;
  actual_kwh: number | null;
  counterfactual_kwh?: number | null;
  temperature_c?: number | null;
  is_gap?: boolean;
  zero_classification?: ZeroDropoutClassification | null;
}

export interface TempScatterPoint {
  date: string;
  temp_c: number;
  pre_kwh?: number | null;
  post_kwh?: number | null;
  cf_kwh?: number | null;
}

export interface TempCounterfactualCurvePoint {
  temp_c: number;
  cf_kwh: number;
}

export interface BillTableRow {
  row_id: string;
  period_start: string;
  period_end: string;
  fuel_type: FuelType;
  consumption_value: number | null;
  unit: EnergyUnit;
  peak_kw: number | null;
  avg_temperature_c: number | null;
  status: "ok" | "missing" | "dropout" | "estimated" | "outlier";
  source_note: string;
}

export interface ExportArtifactStatus {
  id: string;
  label: string;
  label_fr: string;
  path: string;
  format: "PDF" | "XLSX" | "ZIP";
  ready: boolean;
  sha256_preview?: string;
}

export interface AuditReadyFixture {
  kind: "audit_ready";
  report: ExecutiveReportPayload;
  nre_result: NreDetectionResult;
  series: readonly TimeSeriesPlotPoint[];
  temp_scatter_points?: readonly TempScatterPoint[];
  temp_cf_curve?: readonly TempCounterfactualCurvePoint[];
  bill_rows: readonly BillTableRow[];
  exports: readonly ExportArtifactStatus[];
}

export interface ExploratoryFixture {
  kind: "exploratory";
  exploratory: ExploratoryTrendPayload;
  bill_rows: readonly BillTableRow[];
  exports: readonly ExportArtifactStatus[];
}

export interface ToolErrorPayload {
  kind: "tool_error";
  schema_version: SchemaVersion;
  status: "error";
  tool_name: string;
  error_code: string;
  error_message: string;
  remediation_steps: readonly string[];
  timestamp: string;
}

export type ReviewBoardFixture =
  | AuditReadyFixture
  | ExploratoryFixture
  | ToolErrorPayload;

export type PreAuditFlagCategory = "gap" | "nre" | "outlier" | "billing" | "general";

export interface PreAuditFlag {
  flag_id: string;
  target_type: "chart_range" | "table_row" | "nre_marker";
  target_id: string;
  target_label: string;
  start_date?: string;
  end_date?: string;
  category: PreAuditFlagCategory;
  note: string;
  created_at: string;
  source_file: "logs/pre_audit_flags.json";
}

export interface MarkupSelection {
  target_type: "chart_range" | "table_row" | "nre_marker";
  target_id: string;
  target_label: string;
  start_date?: string;
  end_date?: string;
  summary: string;
  suggested_category?: PreAuditFlagCategory;
}

export interface AskAiPayload {
  selection: MarkupSelection;
  note: string;
  category: PreAuditFlagCategory;
  prompt_text: string;
  context_json: {
    site_id: string;
    audit_status: "AUDIT_READY" | "NOT_AUDIT_READY" | "ERROR";
    target: MarkupSelection;
    category: PreAuditFlagCategory;
    note: string;
  };
}
