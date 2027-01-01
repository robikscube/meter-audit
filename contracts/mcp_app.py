"""Gate 2.6 (v2.6.0) frozen contracts for the MCP Apps (SEP-1865) review board and pre-audit flags.

Strictly read-only UI and non-destructive pre-audit flag schemas:
- No widget-triggered math re-runs, click-to-exclude mutations, or override ledgers.
- Fail-closed XOR enforcement for partial/insufficient baselines (`NOT AUDIT-READY`).
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import StrictBool, model_validator

from contracts.base import (
    SCHEMA_VERSION,
    AwareDatetime,
    ContractModel,
    EnergyUnit,
    FiniteFloat,
    FuelType,
    LocaleCode,
    NonNegativeFloat,
    NonNegativeInt,
    SchemaVersion,
    StrictDate,
    StrictNonEmptyStr,
    TemperatureC,
)
from contracts.meter import ZeroDropoutClassification
from contracts.mv import NreDetectionResult
from contracts.reporting import (
    AuditComparisonPayload,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
)

MCP_APP_RESOURCE_URI: Final[str] = "ui://meter-audit/review-board"
MCP_APP_MIME_TYPE: Final[str] = "text/html;profile=mcp-app"
NOT_AUDIT_READY_BANNER: Final[str] = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"

PreAuditFlagCategory = Literal["gap", "nre", "outlier", "billing", "general"]
PreAuditTargetType = Literal["chart_range", "table_row", "nre_marker"]
BillTableRowStatus = Literal["ok", "missing", "dropout", "estimated", "outlier"]
ExportArtifactFormat = Literal["PDF", "XLSX", "CSV", "ZIP"]
ReviewBoardMode = Literal["audit_ready", "exploratory"]
ReviewBoardAggregationLevel = Literal["raw", "daily", "weekly", "biweekly"]


class MarkupSelection(ContractModel):
    """Structured Bluebeam-style selection synced via `ui/update-model-context`."""

    target_type: PreAuditTargetType
    target_id: StrictNonEmptyStr
    target_label: StrictNonEmptyStr
    start_date: StrictDate | None = None
    end_date: StrictDate | None = None
    summary: StrictNonEmptyStr
    suggested_category: PreAuditFlagCategory | None = None

    @model_validator(mode="after")
    def _validate_dates(self) -> MarkupSelection:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.end_date < self.start_date
        ):
            raise ValueError("end_date must be on or after start_date.")
        return self


class PreAuditFlag(ContractModel):
    """Single non-destructive pre-audit flag persisted eagerly to `logs/pre_audit_flags.json`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    flag_id: StrictNonEmptyStr
    site_id: StrictNonEmptyStr | None = None
    target_type: PreAuditTargetType
    target_id: StrictNonEmptyStr
    target_label: StrictNonEmptyStr
    start_date: StrictDate | None = None
    end_date: StrictDate | None = None
    category: PreAuditFlagCategory
    note: StrictNonEmptyStr
    created_at: AwareDatetime
    source_file: Literal["logs/pre_audit_flags.json"] = "logs/pre_audit_flags.json"

    @model_validator(mode="after")
    def _validate_dates(self) -> PreAuditFlag:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.end_date < self.start_date
        ):
            raise ValueError("end_date must be on or after start_date.")
        return self


class PreAuditFlagsLog(ContractModel):
    """Top-level schema for workspace `logs/pre_audit_flags.json`."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    site_id: StrictNonEmptyStr | None = None
    updated_at: AwareDatetime
    flags: tuple[PreAuditFlag, ...] = ()


class TimeSeriesPlotPoint(ContractModel):
    """Single read-only time-series point rendered in Tab 1 of the MCP App review board."""

    date: StrictNonEmptyStr
    label: StrictNonEmptyStr
    actual_kwh: FiniteFloat | None = None
    counterfactual_kwh: FiniteFloat | None = None
    temperature_c: TemperatureC | None = None
    is_gap: StrictBool = False
    zero_classification: ZeroDropoutClassification | None = None


class TempScatterPoint(ContractModel):
    """Pre-computed Energy-vs-Temperature point/bin for the read-only Temp Scatter lens."""

    date: StrictNonEmptyStr
    temp_c: TemperatureC
    pre_kwh: FiniteFloat | None = None
    post_kwh: FiniteFloat | None = None
    cf_kwh: FiniteFloat | None = None


class TempCounterfactualCurvePoint(ContractModel):
    """Deterministic OpenDSM counterfactual curve vertex sorted by outdoor temperature."""

    temp_c: TemperatureC
    cf_kwh: FiniteFloat


class BillTableRow(ContractModel):
    """Single read-only normalized bill or AMI interval row rendered in Tab 2."""

    row_id: StrictNonEmptyStr
    period_start: StrictNonEmptyStr
    period_end: StrictNonEmptyStr
    fuel_type: FuelType
    consumption_value: FiniteFloat | None = None
    unit: EnergyUnit
    peak_kw: NonNegativeFloat | None = None
    avg_temperature_c: TemperatureC | None = None
    status: BillTableRowStatus = "ok"
    source_note: str = ""


class ExportArtifactStatus(ContractModel):
    """Read-only export artifact status shown in Tab 3 (direct `/exports/` writes)."""

    id: StrictNonEmptyStr
    label: StrictNonEmptyStr
    label_fr: StrictNonEmptyStr
    path: StrictNonEmptyStr
    format: ExportArtifactFormat
    ready: StrictBool
    sha256_preview: StrictNonEmptyStr | None = None


class ReviewBoardPayload(ContractModel):
    """Strict fail-closed payload delivered to the `ui://meter-audit/review-board` MCP App."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    mode: ReviewBoardMode
    site_id: StrictNonEmptyStr
    locale: LocaleCode = "en"
    audit_ready: StrictBool
    warning_banner: StrictNonEmptyStr | None = None
    export_certified_report_allowed: StrictBool
    executive_report: ExecutiveReportPayload | None = None
    exploratory_trend: ExploratoryTrendPayload | None = None
    audit_comparison: AuditComparisonPayload | None = None
    nre_result: NreDetectionResult | None = None
    series: tuple[TimeSeriesPlotPoint, ...] = ()
    temp_scatter_points: tuple[TempScatterPoint, ...] = ()
    temp_cf_curve: tuple[TempCounterfactualCurvePoint, ...] = ()
    total_row_count: NonNegativeInt = 0
    initial_rows: tuple[BillTableRow, ...] = ()
    exports: tuple[ExportArtifactStatus, ...] = ()
    flags: tuple[PreAuditFlag, ...] = ()
    resource_uri: StrictNonEmptyStr = MCP_APP_RESOURCE_URI
    aggregation_level: ReviewBoardAggregationLevel = "raw"
    full_resolution_available: StrictBool = False

    @model_validator(mode="after")
    def _validate_fail_closed_invariants(self) -> ReviewBoardPayload:
        if self.mode == "exploratory":
            if self.audit_ready:
                raise ValueError("audit_ready must be False when mode is 'exploratory'.")
            if self.export_certified_report_allowed:
                raise ValueError(
                    "export_certified_report_allowed must be False when mode is 'exploratory'."
                )
            if self.warning_banner != NOT_AUDIT_READY_BANNER:
                raise ValueError(
                    f"warning_banner must equal '{NOT_AUDIT_READY_BANNER}' "
                    "when mode is 'exploratory'."
                )
            if self.exploratory_trend is None:
                raise ValueError(
                    "exploratory_trend must be populated when mode is 'exploratory'."
                )
            if self.executive_report is not None or self.audit_comparison is not None:
                raise ValueError(
                    "executive_report and audit_comparison must be None when mode is 'exploratory'."
                )
            if any(pt.counterfactual_kwh is not None for pt in self.series):
                raise ValueError(
                    "counterfactual_kwh must be None on all series points in 'exploratory' mode."
                )
            if any(pt.cf_kwh is not None for pt in self.temp_scatter_points):
                raise ValueError(
                    "cf_kwh must be None on all temp_scatter_points in 'exploratory' mode."
                )
            if self.temp_cf_curve:
                raise ValueError(
                    "temp_cf_curve must be empty in 'exploratory' mode."
                )
        else:
            if not self.audit_ready:
                raise ValueError("audit_ready must be True when mode is 'audit_ready'.")
            if self.exploratory_trend is not None:
                raise ValueError(
                    "exploratory_trend must be None when mode is 'audit_ready'."
                )
            if self.executive_report is None and self.audit_comparison is None:
                raise ValueError(
                    "At least one of executive_report or audit_comparison must be populated "
                    "when mode is 'audit_ready'."
                )
        return self
