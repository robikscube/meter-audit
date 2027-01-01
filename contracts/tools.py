"""Exact input/output contracts for meter-audit MCP tools."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AuditBundleFormat,
    ComparisonAlignmentMode,
    ContractModel,
    CountryCode,
    EmissionFactorBasis,
    FuelType,
    Granularity,
    LocaleCode,
    MeterScope,
    NonNegativeFloat,
    NonNegativeInt,
    PercentageFloat,
    PositiveFloat,
    PositiveInt,
    ProgramProfileId,
    SchemaVersion,
    Sha256Hex,
    StrictDate,
    StrictNonEmptyStr,
    ToolStatus,
)
from contracts.jurisdiction import JurisdictionProfileHint
from contracts.mcp_app import (
    BillTableRow,
    BillTableRowStatus,
    ExportArtifactFormat,
    PreAuditFlag,
)
from contracts.meter import IngestionManifestEntry, MeterProfile, MeterSeries
from contracts.mv import (
    MODEL_TYPE_GRANULARITY,
    BaselineModelArtifact,
    DualFuelAccountResult,
    GoodnessOfFitResult,
    ManualNraEntry,
    ModelType,
    NreDetectionResult,
    NreMethod,
    SavingsResult,
)
from contracts.reporting import (
    AuditBundleExportResult,
    AuditBundleVerificationResult,
    AuditComparisonPayload,
    AuditEvidenceManifest,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    StaticFactorChecklist,
)
from contracts.tariffs import TariffSchedule
from contracts.weather import LocationQuery, WeatherSeries


def _validate_tool_output(
    *,
    status: ToolStatus,
    has_payload: bool,
    error_message: str | None,
    payload_field: str,
) -> None:
    if status == ToolStatus.OK:
        if not has_payload:
            raise ValueError(f"{payload_field} must be populated when status is 'ok'.")
        if error_message is not None:
            raise ValueError("error_message must be None when status is 'ok'.")
    elif status in {ToolStatus.ERROR, ToolStatus.VALIDATION_ERROR} and error_message is None:
        raise ValueError(f"error_message is required when status is '{status}'.")


class ProfileMeterFileInput(ContractModel):
    """Input contract for MCP tool `profile_meter_file`."""

    file_path: StrictNonEmptyStr | None = None
    inline_content_base64: StrictNonEmptyStr | None = None
    filename: StrictNonEmptyStr | None = None
    column_hints: dict[str, str] | None = None
    fuel_type: FuelType | None = None
    meter_scope: MeterScope = "whole_building"
    country_code: CountryCode | None = None
    region_code: StrictNonEmptyStr | None = None
    weather_series: WeatherSeries | None = None
    companion_value_columns: tuple[StrictNonEmptyStr, ...] | None = None

    @model_validator(mode="after")
    def _validate_source(self) -> ProfileMeterFileInput:
        has_path = self.file_path is not None
        has_inline_bytes = self.inline_content_base64 is not None
        has_filename = self.filename is not None
        if has_path and (has_inline_bytes or has_filename):
            raise ValueError(
                "Provide either file_path OR (inline_content_base64 and filename), not both."
            )
        if not has_path and not (has_inline_bytes and has_filename):
            raise ValueError("Provide either file_path OR both inline_content_base64 and filename.")
        return self


class ProfileMeterFileOutput(ContractModel):
    """Output contract for MCP tool `profile_meter_file`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    profile: MeterProfile | None = None
    jurisdiction_hint: JurisdictionProfileHint | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> ProfileMeterFileOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.profile is not None,
            error_message=self.error_message,
            payload_field="profile",
        )
        return self


class FetchWeatherInput(ContractModel):
    """Input contract for MCP tool `fetch_weather`."""

    location: LocationQuery
    start_date: StrictDate
    end_date: StrictDate
    granularity: Granularity
    program_profile: ProgramProfileId | None = None

    @model_validator(mode="after")
    def _validate_dates(self) -> FetchWeatherInput:
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be strictly greater than start_date.")
        return self


class FetchWeatherOutput(ContractModel):
    """Output contract for MCP tool `fetch_weather`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    weather_series: WeatherSeries | None = None
    jurisdiction_hint: JurisdictionProfileHint | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> FetchWeatherOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.weather_series is not None,
            error_message=self.error_message,
            payload_field="weather_series",
        )
        return self


class FitBaselineInput(ContractModel):
    """Input contract for MCP tool `fit_baseline`."""

    meter_series: MeterSeries
    weather_series: WeatherSeries
    baseline_start: StrictDate
    baseline_end: StrictDate
    model_type: ModelType

    @model_validator(mode="after")
    def _validate_inputs(self) -> FitBaselineInput:
        if self.baseline_end <= self.baseline_start:
            raise ValueError("baseline_end must be strictly greater than baseline_start.")
        if self.meter_series.granularity != self.weather_series.granularity:
            raise ValueError(
                f"meter_series granularity ({self.meter_series.granularity}) must match "
                f"weather_series granularity ({self.weather_series.granularity})."
            )
        expected_granularity = MODEL_TYPE_GRANULARITY[self.model_type]
        if self.meter_series.granularity != expected_granularity:
            raise ValueError(
                f"model_type '{self.model_type}' requires granularity "
                f"'{expected_granularity}', got '{self.meter_series.granularity}'."
            )
        return self


class FitBaselineOutput(ContractModel):
    """Output contract for MCP tool `fit_baseline`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    baseline_model: BaselineModelArtifact | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> FitBaselineOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.baseline_model is not None,
            error_message=self.error_message,
            payload_field="baseline_model",
        )
        return self


class EvaluateFitInput(ContractModel):
    """Input contract for MCP tool `evaluate_fit`."""

    baseline_model_id: StrictNonEmptyStr
    baseline_model: BaselineModelArtifact | None = None
    baseline_model_path: StrictNonEmptyStr | None = None
    program_profile: ProgramProfileId = "ashrae_14_2023"
    target_savings_pct: NonNegativeFloat | None = None
    annual_baseline_mwh: NonNegativeFloat | None = None
    nre_excluded_pct: PercentageFloat | None = None
    iv_coverage_pct: NonNegativeFloat | None = None
    excluded_data_pct: PercentageFloat | None = None
    has_net_export_solar: StrictBool = False

    @model_validator(mode="after")
    def _validate_model_id(self) -> EvaluateFitInput:
        if (
            self.baseline_model is not None
            and self.baseline_model.baseline_model_id != self.baseline_model_id
        ):
            raise ValueError("baseline_model.baseline_model_id must match baseline_model_id.")
        return self


class EvaluateFitOutput(ContractModel):
    """Output contract for MCP tool `evaluate_fit`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    fit_result: GoodnessOfFitResult | None = None
    jurisdiction_hint: JurisdictionProfileHint | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> EvaluateFitOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.fit_result is not None,
            error_message=self.error_message,
            payload_field="fit_result",
        )
        return self


class CalculateSavingsInput(ContractModel):
    """Input contract for MCP tool `calculate_savings`."""

    baseline_model_id: StrictNonEmptyStr
    post_meter_series: MeterSeries
    post_weather_series: WeatherSeries
    baseline_model: BaselineModelArtifact | None = None
    baseline_model_path: StrictNonEmptyStr | None = None
    rate_per_kwh: NonNegativeFloat | None = None
    co2_factor_kg_per_kwh: NonNegativeFloat | None = None
    tariff_schedule: TariffSchedule | None = None
    emission_region_code: StrictNonEmptyStr | None = None
    baseline_peak_kw: NonNegativeFloat | None = None
    reporting_peak_kw: NonNegativeFloat | None = None
    baseline_peak_kva: NonNegativeFloat | None = None
    reporting_peak_kva: NonNegativeFloat | None = None
    emission_factor_basis: EmissionFactorBasis = "average"
    manual_nra_entries: tuple[ManualNraEntry, ...] = ()
    check_cold_climate_slope_break: StrictBool = False

    @model_validator(mode="after")
    def _validate_inputs(self) -> CalculateSavingsInput:
        if self.post_meter_series.granularity != self.post_weather_series.granularity:
            raise ValueError(
                f"post_meter_series granularity ({self.post_meter_series.granularity}) must match "
                f"post_weather_series granularity ({self.post_weather_series.granularity})."
            )
        if self.post_weather_series.is_tmy:
            raise ValueError(
                "TMY weather series (is_tmy=True) cannot be used as actual reporting weather "
                "in calculate_savings."
            )
        if self.baseline_model is not None:
            if self.baseline_model.baseline_model_id != self.baseline_model_id:
                raise ValueError("baseline_model.baseline_model_id must match baseline_model_id.")
            if self.baseline_model.granularity != self.post_meter_series.granularity:
                raise ValueError(
                    "baseline_model granularity must match post_meter_series granularity."
                )
        return self


class CalculateSavingsOutput(ContractModel):
    """Output contract for MCP tool `calculate_savings`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    savings: SavingsResult | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> CalculateSavingsOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.savings is not None,
            error_message=self.error_message,
            payload_field="savings",
        )
        return self


class DetectNreInput(ContractModel):
    """Input contract for V2 MCP tool `detect_nre`."""

    baseline_model_id: StrictNonEmptyStr
    post_meter_series: MeterSeries
    post_weather_series: WeatherSeries
    baseline_model: BaselineModelArtifact | None = None
    baseline_model_path: StrictNonEmptyStr | None = None
    method: NreMethod = "pelt_l2"
    penalty_multiplier: PositiveFloat = 3.0
    min_segment_size: PositiveInt | None = None
    apply_lbnl_rule_1: StrictBool = True
    rule1_slope_threshold: PositiveFloat = 0.75
    rule1_min_segment_days: PositiveInt = 14
    rule1_proximity_k: PositiveFloat = 2.5

    @model_validator(mode="after")
    def _validate_inputs(self) -> DetectNreInput:
        if self.post_meter_series.granularity != self.post_weather_series.granularity:
            raise ValueError(
                f"post_meter_series granularity ({self.post_meter_series.granularity}) must match "
                f"post_weather_series granularity ({self.post_weather_series.granularity})."
            )
        if self.post_weather_series.is_tmy:
            raise ValueError(
                "TMY weather series (is_tmy=True) cannot be used for NRE detection on actual "
                "reporting data."
            )
        if self.baseline_model is not None:
            if self.baseline_model.baseline_model_id != self.baseline_model_id:
                raise ValueError("baseline_model.baseline_model_id must match baseline_model_id.")
            if self.baseline_model.granularity != self.post_meter_series.granularity:
                raise ValueError(
                    "baseline_model granularity must match post_meter_series granularity."
                )
        return self


class DetectNreOutput(ContractModel):
    """Output contract for V2 MCP tool `detect_nre`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    nre_result: NreDetectionResult | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> DetectNreOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.nre_result is not None,
            error_message=self.error_message,
            payload_field="nre_result",
        )
        return self


class CalculateDualFuelSavingsInput(ContractModel):
    """Input contract for V2.1 MCP tool `calculate_dual_fuel_savings`."""

    site_id: StrictNonEmptyStr
    electricity_savings: SavingsResult
    gas_savings: SavingsResult
    currency: Literal["USD", "CAD"] = "USD"


class CalculateDualFuelSavingsOutput(ContractModel):
    """Output contract for V2.1 MCP tool `calculate_dual_fuel_savings`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    dual_fuel_result: DualFuelAccountResult | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> CalculateDualFuelSavingsOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.dual_fuel_result is not None,
            error_message=self.error_message,
            payload_field="dual_fuel_result",
        )
        return self


class ExportRetscreenHandoffInput(ContractModel):
    """Input contract for V2.1 MCP tool `export_retscreen_handoff`."""

    report_payload: ExecutiveReportPayload
    output_dir: StrictNonEmptyStr
    format: Literal["csv", "xlsx"] = "csv"
    locale: LocaleCode = "en"


class ExportRetscreenHandoffOutput(ContractModel):
    """Output contract for V2.1 MCP tool `export_retscreen_handoff`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    output_path: StrictNonEmptyStr | None = None
    row_count: NonNegativeInt | None = None
    sha256: Sha256Hex | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> ExportRetscreenHandoffOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.output_path is not None,
            error_message=self.error_message,
            payload_field="output_path",
        )
        return self


class BuildAuditEvidenceBundleInput(ContractModel):
    """Input contract for V2.1 MCP tool `build_audit_evidence_bundle`."""

    bundle_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    output_dir: StrictNonEmptyStr
    baseline_model: BaselineModelArtifact
    goodness_of_fit: GoodnessOfFitResult
    savings: SavingsResult
    meter_profile: MeterProfile | None = None
    weather_series: WeatherSeries | None = None
    report_payload: ExecutiveReportPayload | None = None
    locale: LocaleCode = "en"


class BuildAuditEvidenceBundleOutput(ContractModel):
    """Output contract for V2.1 MCP tool `build_audit_evidence_bundle`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    manifest: AuditEvidenceManifest | None = None
    bundle_path: StrictNonEmptyStr | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> BuildAuditEvidenceBundleOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.manifest is not None,
            error_message=self.error_message,
            payload_field="manifest",
        )
        return self


class BuildExploratoryTrendInput(ContractModel):
    """Input contract for MCP tool `build_exploratory_trend` (single- or dual-period)."""

    payload_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    meter_profile: MeterProfile
    weather_series: WeatherSeries | None = None
    post_meter_profile: MeterProfile | None = None
    post_weather_series: WeatherSeries | None = None
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day"


class CompareRetrofitPeriodsInput(ContractModel):
    """Input contract for V2.2 composite MCP tool `compare_retrofit_periods`."""

    pre_profile_input: ProfileMeterFileInput | None = None
    post_profile_input: ProfileMeterFileInput | None = None
    pre_meter_series: MeterSeries | None = None
    post_meter_series: MeterSeries | None = None
    site_id: StrictNonEmptyStr | None = None
    pre_weather_series: WeatherSeries | None = None
    post_weather_series: WeatherSeries | None = None
    location: LocationQuery | None = None
    enable_station_matching: StrictBool = False
    model_type: ModelType | None = None
    alignment_mode: ComparisonAlignmentMode = "calendar_month_day"
    rate_per_kwh: NonNegativeFloat | None = None
    co2_factor_kg_per_kwh: NonNegativeFloat | None = None
    tariff_schedule: TariffSchedule | None = None
    emission_region_code: StrictNonEmptyStr | None = None
    emission_factor_basis: EmissionFactorBasis = "average"
    baseline_peak_kw: NonNegativeFloat | None = None
    reporting_peak_kw: NonNegativeFloat | None = None
    baseline_peak_kva: NonNegativeFloat | None = None
    reporting_peak_kva: NonNegativeFloat | None = None
    manual_nra_entries: tuple[ManualNraEntry, ...] = ()
    check_cold_climate_slope_break: StrictBool = False
    run_nre_detection: StrictBool = False
    nre_method: NreMethod = "pelt_l2"
    nre_penalty_multiplier: PositiveFloat = 3.0
    program_profile: ProgramProfileId = "ashrae_14_2023"
    target_savings_pct: NonNegativeFloat | None = None
    apply_lbnl_rule_1: StrictBool = True

    @model_validator(mode="after")
    def _validate_inputs(self) -> CompareRetrofitPeriodsInput:
        has_pre_profile = self.pre_profile_input is not None
        has_pre_series = self.pre_meter_series is not None
        if has_pre_profile == has_pre_series:
            raise ValueError(
                "Pre period must be provided via exactly one of pre_profile_input or "
                "pre_meter_series."
            )
        has_post_profile = self.post_profile_input is not None
        has_post_series = self.post_meter_series is not None
        if has_post_profile == has_post_series:
            raise ValueError(
                "Post period must be provided via exactly one of post_profile_input or "
                "post_meter_series."
            )
        if (
            self.pre_meter_series is not None
            and self.post_meter_series is not None
            and self.pre_meter_series.granularity != self.post_meter_series.granularity
        ):
            raise ValueError(
                f"pre_meter_series granularity ({self.pre_meter_series.granularity}) must match "
                f"post_meter_series granularity ({self.post_meter_series.granularity})."
            )
        if self.model_type is not None and self.pre_meter_series is not None:
            expected_granularity = MODEL_TYPE_GRANULARITY[self.model_type]
            if self.pre_meter_series.granularity != expected_granularity:
                raise ValueError(
                    f"model_type '{self.model_type}' requires granularity "
                    f"'{expected_granularity}', got '{self.pre_meter_series.granularity}'."
                )
        if self.pre_weather_series is not None and self.pre_weather_series.is_tmy:
            raise ValueError(
                "TMY weather series (is_tmy=True) cannot be used as actual pre-period weather "
                "in compare_retrofit_periods."
            )
        if self.post_weather_series is not None and self.post_weather_series.is_tmy:
            raise ValueError(
                "TMY weather series (is_tmy=True) cannot be used as actual post-period weather "
                "in compare_retrofit_periods."
            )
        return self


class CompareRetrofitPeriodsOutput(ContractModel):
    """Strict XOR output envelope for V2.2 composite MCP tool `compare_retrofit_periods`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    audit_ready: StrictBool
    audit_comparison: AuditComparisonPayload | None = None
    exploratory_trend: ExploratoryTrendPayload | None = None
    baseline_model: BaselineModelArtifact | None = None
    jurisdiction_hint: JurisdictionProfileHint | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_xor_envelope(self) -> CompareRetrofitPeriodsOutput:
        if self.status == ToolStatus.OK and self.audit_ready:
            if self.audit_comparison is None:
                raise ValueError(
                    "audit_comparison must be populated when status is 'ok' "
                    "and audit_ready is True."
                )
            if self.exploratory_trend is not None:
                raise ValueError(
                    "exploratory_trend must be None when status is 'ok' and audit_ready is True."
                )
            if self.error_message is not None:
                raise ValueError("error_message must be None when status is 'ok'.")
        elif not self.audit_ready and self.status in {
            ToolStatus.OK,
            ToolStatus.INSUFFICIENT_DATA,
        }:
            if self.exploratory_trend is None:
                raise ValueError(
                    "exploratory_trend must be populated when audit_ready is False "
                    f"and status is '{self.status}'."
                )
            if self.audit_comparison is not None:
                raise ValueError("audit_comparison must be None when audit_ready is False.")
            if self.baseline_model is not None:
                raise ValueError("baseline_model must be None when audit_ready is False.")
            if self.error_message is not None:
                raise ValueError(
                    f"error_message must be None when status is '{self.status}'."
                )
        elif self.status in {ToolStatus.ERROR, ToolStatus.VALIDATION_ERROR}:
            if self.error_message is None:
                raise ValueError(f"error_message is required when status is '{self.status}'.")
            if self.audit_comparison is not None:
                raise ValueError(
                    f"audit_comparison must be None when status is '{self.status}'."
                )
            if self.audit_ready:
                raise ValueError(
                    f"audit_ready must be False when status is '{self.status}'."
                )
        elif self.status == ToolStatus.INSUFFICIENT_DATA and self.audit_ready:
            raise ValueError("audit_ready must be False when status is 'insufficient_data'.")
        return self


class ExportAuditBundleInput(ContractModel):
    """Input contract for V2.5 MCP tool `export_audit_bundle`."""

    bundle_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    output_dir: StrictNonEmptyStr
    bundle_format: AuditBundleFormat = "zip"
    baseline_model: BaselineModelArtifact | None = None
    baseline_model_id: StrictNonEmptyStr | None = None
    goodness_of_fit: GoodnessOfFitResult | None = None
    savings: SavingsResult | None = None
    audit_comparison: AuditComparisonPayload | None = None
    meter_profile: MeterProfile | None = None
    post_meter_profile: MeterProfile | None = None
    raw_input_paths: tuple[StrictNonEmptyStr, ...] = ()
    weather_series: WeatherSeries | None = None
    post_weather_series: WeatherSeries | None = None
    report_payload: ExecutiveReportPayload | None = None
    include_pdf: StrictBool = True
    locale: LocaleCode = "en"


class ExportAuditBundleOutput(ContractModel):
    """Fail-closed output contract for V2.5 MCP tool `export_audit_bundle`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    export_result: AuditBundleExportResult | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> ExportAuditBundleOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.export_result is not None,
            error_message=self.error_message,
            payload_field="export_result",
        )
        if self.status == ToolStatus.INSUFFICIENT_DATA:
            if self.export_result is not None:
                raise ValueError(
                    "export_result must be None when status is 'insufficient_data'."
                )
            if self.error_message is None:
                raise ValueError(
                    "error_message is required when status is 'insufficient_data'."
                )
        return self


class VerifyAuditBundleInput(ContractModel):
    """Input contract for V2.5 MCP tool `verify_audit_bundle`."""

    bundle_path: StrictNonEmptyStr
    verify_grounding: StrictBool = True


class VerifyAuditBundleOutput(ContractModel):
    """Output contract for V2.5 MCP tool `verify_audit_bundle`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    verification: AuditBundleVerificationResult | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> VerifyAuditBundleOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.verification is not None,
            error_message=self.error_message,
            payload_field="verification",
        )
        return self


class PaginateMeterRowsInput(ContractModel):
    """Input contract for V2.6 app-only MCP tool `paginate_meter_rows` (`visibility: ['app']`)."""

    file_path: StrictNonEmptyStr
    offset: NonNegativeInt = 0
    limit: PositiveInt = Field(default=100, le=1000)
    sort_by: Literal[
        "period_start",
        "consumption_value",
        "peak_kw",
        "avg_temperature_c",
        "status",
    ] = "period_start"
    sort_dir: Literal["asc", "desc"] = "asc"
    search_query: str | None = None
    status_filter: BillTableRowStatus | None = None
    fuel_type: FuelType | None = None


class PaginateMeterRowsOutput(ContractModel):
    """Output contract for V2.6 app-only MCP tool `paginate_meter_rows`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    rows: tuple[BillTableRow, ...] = ()
    total_rows: NonNegativeInt = 0
    offset: NonNegativeInt = 0
    limit: PositiveInt = Field(default=100, le=1000)
    has_more: StrictBool = False
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> PaginateMeterRowsOutput:
        if self.status == ToolStatus.OK:
            if self.error_message is not None:
                raise ValueError("error_message must be None when status is 'ok'.")
            if self.offset + len(self.rows) > self.total_rows:
                raise ValueError("offset + len(rows) cannot exceed total_rows.")
            expected_has_more = (self.offset + len(self.rows)) < self.total_rows
            if self.has_more != expected_has_more:
                raise ValueError(
                    f"has_more ({self.has_more}) must equal (offset + len(rows) < total_rows) "
                    f"({expected_has_more})."
                )
        elif self.status in {ToolStatus.ERROR, ToolStatus.VALIDATION_ERROR}:
            if self.error_message is None:
                raise ValueError(f"error_message is required when status is '{self.status}'.")
            if self.rows:
                raise ValueError(f"rows must be empty when status is '{self.status}'.")
        return self


class SavePreAuditFlagInput(ContractModel):
    """Input contract for V2.6 app-only MCP tool `save_pre_audit_flag` (`visibility: ['app']`)."""

    flag: PreAuditFlag
    site_id: StrictNonEmptyStr | None = None


class SavePreAuditFlagOutput(ContractModel):
    """Output contract for V2.6 app-only MCP tool `save_pre_audit_flag`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    flag: PreAuditFlag | None = None
    total_flags: NonNegativeInt = 0
    flags_json_path: StrictNonEmptyStr | None = None
    checklist_md_path: StrictNonEmptyStr | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> SavePreAuditFlagOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.flag is not None,
            error_message=self.error_message,
            payload_field="flag",
        )
        if self.status == ToolStatus.OK:
            if self.flags_json_path is None or self.checklist_md_path is None:
                raise ValueError(
                    "flags_json_path and checklist_md_path are required when status is 'ok'."
                )
            if self.total_flags < 1:
                raise ValueError("total_flags must be >= 1 when status is 'ok'.")
        return self


class ListPreAuditFlagsInput(ContractModel):
    """Input contract for V2.6 app-only MCP tool `list_pre_audit_flags` (`visibility: ['app']`)."""

    site_id: StrictNonEmptyStr | None = None


class ListPreAuditFlagsOutput(ContractModel):
    """Output contract for V2.6 app-only MCP tool `list_pre_audit_flags`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    flags: tuple[PreAuditFlag, ...] = ()
    flags_json_path: StrictNonEmptyStr | None = None
    checklist_md_path: StrictNonEmptyStr | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> ListPreAuditFlagsOutput:
        if self.status == ToolStatus.OK:
            if self.error_message is not None:
                raise ValueError("error_message must be None when status is 'ok'.")
        elif self.status in {ToolStatus.ERROR, ToolStatus.VALIDATION_ERROR}:
            if self.error_message is None:
                raise ValueError(f"error_message is required when status is '{self.status}'.")
            if self.flags:
                raise ValueError(f"flags must be empty when status is '{self.status}'.")
        return self


class DeletePreAuditFlagInput(ContractModel):
    """Input contract for V2.7.2 app-only MCP tool `delete_pre_audit_flag`."""

    flag_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr | None = None


class DeletePreAuditFlagOutput(ContractModel):
    """Output contract for V2.7.2 app-only MCP tool `delete_pre_audit_flag`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    deleted_flag: PreAuditFlag | None = None
    total_flags: NonNegativeInt = 0
    flags_json_path: StrictNonEmptyStr | None = None
    checklist_md_path: StrictNonEmptyStr | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> DeletePreAuditFlagOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.deleted_flag is not None,
            error_message=self.error_message,
            payload_field="deleted_flag",
        )
        if self.status == ToolStatus.OK:
            if self.flags_json_path is None or self.checklist_md_path is None:
                raise ValueError(
                    "flags_json_path and checklist_md_path are required when status is 'ok'."
                )
        elif self.deleted_flag is not None:
            raise ValueError(
                f"deleted_flag must be None when status is '{self.status}'."
            )
        return self


class RecordStaticFactorChecklistInput(ContractModel):
    """Input contract for V2.7 MCP tool `record_static_factor_checklist`."""

    checklist: StaticFactorChecklist


class RecordStaticFactorChecklistOutput(ContractModel):
    """Output contract for V2.7 MCP tool `record_static_factor_checklist`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    checklist: StaticFactorChecklist | None = None
    flags_json_path: StrictNonEmptyStr | None = None
    checklist_md_path: StrictNonEmptyStr | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> RecordStaticFactorChecklistOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.checklist is not None,
            error_message=self.error_message,
            payload_field="checklist",
        )
        if self.status == ToolStatus.OK and (
            self.flags_json_path is None or self.checklist_md_path is None
        ):
            raise ValueError(
                "flags_json_path and checklist_md_path are required when status is 'ok'."
            )
        return self


class ExportReviewArtifactInput(ContractModel):
    """Input contract for V2.8 app-only MCP tool `export_review_artifact`."""

    artifact_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr
    artifact_format: ExportArtifactFormat
    report_payload: ExecutiveReportPayload | None = None
    audit_comparison: AuditComparisonPayload | None = None
    baseline_model: BaselineModelArtifact | None = None
    goodness_of_fit: GoodnessOfFitResult | None = None
    savings: SavingsResult | None = None
    meter_profile: MeterProfile | None = None
    post_meter_profile: MeterProfile | None = None
    raw_input_paths: tuple[StrictNonEmptyStr, ...] = ()
    weather_series: WeatherSeries | None = None
    post_weather_series: WeatherSeries | None = None
    locale: LocaleCode = "en"


class ExportReviewArtifactOutput(ContractModel):
    """Output contract for V2.8 app-only MCP tool `export_review_artifact`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    output_path: StrictNonEmptyStr | None = None
    artifact_format: ExportArtifactFormat | None = None
    sha256: Sha256Hex | None = None
    size_bytes: NonNegativeInt | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> ExportReviewArtifactOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.output_path is not None,
            error_message=self.error_message,
            payload_field="output_path",
        )
        return self


class IngestRawDocumentInput(ContractModel):
    """Input contract for V2.8.1 MCP tool `ingest_raw_document`."""

    file_path: StrictNonEmptyStr
    column_hints: dict[str, StrictNonEmptyStr] = Field(default_factory=dict)
    fuel_type: FuelType | None = None
    meter_scope: MeterScope = "whole_building"
    source_timezone: StrictNonEmptyStr | None = None
    country_code: StrictNonEmptyStr | None = None
    region_code: StrictNonEmptyStr | None = None
    weather_series: WeatherSeries | None = None
    companion_value_columns: tuple[StrictNonEmptyStr, ...] = ()
    force_reingest: StrictBool = False
    min_required_days: PositiveInt = 365


class IngestRawDocumentOutput(ContractModel):
    """Output contract for V2.8.1 MCP tool `ingest_raw_document`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    status: ToolStatus
    cache_hit: StrictBool = False
    cleaned_file_path: StrictNonEmptyStr | None = None
    opaque_handle: StrictNonEmptyStr | None = None
    source_sha256: StrictNonEmptyStr | None = None
    cleaned_sha256: StrictNonEmptyStr | None = None
    manifest_rel_path: Literal["logs/ingestion_manifest.json"] | None = None
    manifest_entry: IngestionManifestEntry | None = None
    profile: MeterProfile | None = None
    error_message: StrictNonEmptyStr | None = None

    @model_validator(mode="after")
    def _validate_envelope(self) -> IngestRawDocumentOutput:
        _validate_tool_output(
            status=self.status,
            has_payload=self.manifest_entry is not None,
            error_message=self.error_message,
            payload_field="manifest_entry",
        )
        if self.status == ToolStatus.OK:
            if self.cleaned_file_path is None:
                raise ValueError("cleaned_file_path is required when status is 'ok'.")
            if self.opaque_handle is None:
                raise ValueError("opaque_handle is required when status is 'ok'.")
            if self.source_sha256 is None or self.cleaned_sha256 is None:
                raise ValueError(
                    "source_sha256 and cleaned_sha256 are required when status is 'ok'."
                )
        return self
