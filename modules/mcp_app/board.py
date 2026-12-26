"""Fail-closed ReviewBoardPayload builder enforcing the < 1 MiB initial payload budget."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from contracts.base import EnergyUnit, FuelType, LocaleCode
from contracts.mcp_app import (
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    BillTableRow,
    BillTableRowStatus,
    ExportArtifactStatus,
    PreAuditFlag,
    ReviewBoardMode,
    ReviewBoardPayload,
    TimeSeriesPlotPoint,
)
from contracts.mv import NreDetectionResult
from contracts.reporting import (
    AuditComparisonPayload,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
)
from modules.mcp_app.csp import MAX_INITIAL_PAYLOAD_BYTES

MAX_INITIAL_ROWS: Final[int] = 100


def _default_exports(*, site_id: str, audit_ready: bool) -> tuple[ExportArtifactStatus, ...]:
    safe_site = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in site_id)
    return (
        ExportArtifactStatus(
            id="executive-pdf",
            label="Executive Report (PDF)",
            label_fr="Rapport exécutif (PDF)",
            path=f"exports/{safe_site}_executive_report.pdf",
            format="PDF",
            ready=audit_ready,
        ),
        ExportArtifactStatus(
            id="retscreen-handoff",
            label="RETScreen Handoff (XLSX)",
            label_fr="Transfert RETScreen (XLSX)",
            path=f"exports/{safe_site}_retscreen_handoff.xlsx",
            format="XLSX",
            ready=audit_ready,
        ),
        ExportArtifactStatus(
            id="audit-bundle-zip",
            label="SHA-256 Audit Evidence Bundle (ZIP)",
            label_fr="Dossier de preuves SHA-256 (ZIP)",
            path=f"exports/{safe_site}_audit_bundle.zip",
            format="ZIP",
            ready=audit_ready,
        ),
    )


def _series_from_exploratory(
    exploratory_trend: ExploratoryTrendPayload,
) -> tuple[TimeSeriesPlotPoint, ...]:
    return tuple(
        TimeSeriesPlotPoint(
            date=pt.timestamp.date().isoformat(),
            label=pt.timestamp.date().isoformat(),
            actual_kwh=pt.observed_value,
            counterfactual_kwh=None,
            temperature_c=pt.temperature_c,
            is_gap=pt.observed_value is None,
            zero_classification=pt.zero_classification,
        )
        for pt in exploratory_trend.raw_points
    )


def _rows_from_exploratory(
    exploratory_trend: ExploratoryTrendPayload,
) -> tuple[BillTableRow, ...]:
    fuel = (
        exploratory_trend.meter_profile.normalized_series.fuel_type
        if exploratory_trend.meter_profile.normalized_series is not None
        else FuelType.ELECTRICITY
    )
    unit = exploratory_trend.meter_profile.detected_unit
    rows: list[BillTableRow] = []
    for idx, pt in enumerate(exploratory_trend.raw_points):
        day_str = pt.timestamp.date().isoformat()
        status: BillTableRowStatus
        note = ""
        if pt.zero_classification in ("meter_dropout_zero_filled", "suspected_meter_dropout"):
            status = "dropout"
            note = pt.zero_classification
        elif pt.observed_value is None:
            status = "missing"
            note = "missing_interval"
        elif pt.zero_classification == "valid_seasonal_zero":
            status = "ok"
            note = "valid_seasonal_zero"
        else:
            status = "ok"
        rows.append(
            BillTableRow(
                row_id=f"exp-{idx}",
                period_start=day_str,
                period_end=day_str,
                fuel_type=fuel,
                consumption_value=pt.observed_value,
                unit=unit,
                avg_temperature_c=pt.temperature_c,
                status=status,
                source_note=note,
            )
        )
    return tuple(rows)


def _series_from_audit_ready(
    *,
    executive_report: ExecutiveReportPayload | None,
    audit_comparison: AuditComparisonPayload | None,
) -> tuple[TimeSeriesPlotPoint, ...]:
    if audit_comparison is not None and audit_comparison.calendar_aligned_series:
        return tuple(
            TimeSeriesPlotPoint(
                date=pt.alignment_key,
                label=pt.alignment_key,
                actual_kwh=pt.post_observed_value,
                counterfactual_kwh=pt.post_counterfactual_value,
                temperature_c=pt.post_temperature_c,
                is_gap=pt.post_observed_value is None,
            )
            for pt in audit_comparison.calendar_aligned_series
        )

    savings = (
        audit_comparison.savings
        if audit_comparison is not None
        else (executive_report.savings if executive_report is not None else None)
    )
    if savings is None:
        return ()

    return tuple(
        TimeSeriesPlotPoint(
            date=row.period_start.isoformat(),
            label=f"{row.period_start.isoformat()}..{row.period_end.isoformat()}",
            actual_kwh=row.actual_kwh,
            counterfactual_kwh=row.counterfactual_kwh,
            temperature_c=row.avg_temperature_c,
            is_gap=False,
        )
        for row in savings.monthly_comparison
    )


def _rows_from_audit_ready(
    *,
    executive_report: ExecutiveReportPayload | None,
    audit_comparison: AuditComparisonPayload | None,
) -> tuple[BillTableRow, ...]:
    savings = (
        audit_comparison.savings
        if audit_comparison is not None
        else (executive_report.savings if executive_report is not None else None)
    )
    profile = (
        audit_comparison.reporting_profile
        if audit_comparison is not None
        else (executive_report.meter_profile if executive_report is not None else None)
    )
    if savings is None:
        return ()

    fuel = (
        profile.normalized_series.fuel_type
        if profile is not None and profile.normalized_series is not None
        else FuelType.ELECTRICITY
    )
    unit: EnergyUnit = savings.unit
    return tuple(
        BillTableRow(
            row_id=f"rep-{idx}",
            period_start=row.period_start.isoformat(),
            period_end=row.period_end.isoformat(),
            fuel_type=fuel,
            consumption_value=row.actual_kwh,
            unit=unit,
            avg_temperature_c=row.avg_temperature_c,
            status="ok",
            source_note=f"cf={row.counterfactual_kwh:.2f};avoided={row.avoided_kwh:.2f}",
        )
        for idx, row in enumerate(savings.monthly_comparison)
    )


def _payload_byte_size(payload: ReviewBoardPayload) -> int:
    return len(payload.model_dump_json().encode("utf-8"))


def build_review_board_payload(
    *,
    site_id: str | None = None,
    locale: LocaleCode = "en",
    executive_report: ExecutiveReportPayload | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
    exploratory_trend: ExploratoryTrendPayload | None = None,
    nre_result: NreDetectionResult | None = None,
    series: Sequence[TimeSeriesPlotPoint] | None = None,
    initial_rows: Sequence[BillTableRow] | None = None,
    total_row_count: int | None = None,
    exports: Sequence[ExportArtifactStatus] | None = None,
    flags: Sequence[PreAuditFlag] = (),
    max_initial_rows: int = MAX_INITIAL_ROWS,
    max_payload_bytes: int = MAX_INITIAL_PAYLOAD_BYTES,
) -> ReviewBoardPayload:
    """Build a strictly validated, fail-closed ReviewBoardPayload strictly under 1 MiB.

    - Caps ``initial_rows`` to ``min(max_initial_rows, 100)`` while preserving ``total_row_count``.
    - If the serialized JSON still reaches ``max_payload_bytes``, shrinks ``initial_rows`` until
      strictly below budget (down to 0 rows, relying on on-demand ``paginate_meter_rows``).
    - Raises ``ValueError`` if inputs violate fail-closed XOR rules or exceed budget even at 0 rows.
    """
    if max_initial_rows < 0:
        raise ValueError("max_initial_rows must be non-negative.")
    if max_payload_bytes <= 0:
        raise ValueError("max_payload_bytes must be positive.")

    has_exploratory = exploratory_trend is not None
    has_audit_ready = executive_report is not None or audit_comparison is not None
    if has_exploratory and has_audit_ready:
        raise ValueError(
            "Cannot mix exploratory_trend with executive_report or audit_comparison."
        )
    if not has_exploratory and not has_audit_ready:
        raise ValueError(
            "Provide either exploratory_trend or at least one of "
            "executive_report / audit_comparison."
        )

    mode: ReviewBoardMode
    audit_ready: bool
    warning_banner: str | None
    export_certified_allowed: bool

    if exploratory_trend is not None:
        mode = "exploratory"
        audit_ready = False
        warning_banner = NOT_AUDIT_READY_BANNER
        export_certified_allowed = False
        resolved_site_id = site_id or exploratory_trend.site_id
        resolved_series = (
            tuple(series) if series is not None else _series_from_exploratory(exploratory_trend)
        )
        derived_rows = (
            tuple(initial_rows)
            if initial_rows is not None
            else _rows_from_exploratory(exploratory_trend)
        )
        resolved_nre = nre_result
    else:
        mode = "audit_ready"
        audit_ready = True
        warning_banner = None
        export_certified_allowed = True
        resolved_site_id = (
            site_id
            or (audit_comparison.site_id if audit_comparison is not None else None)
            or (executive_report.site_id if executive_report is not None else None)
            or "unknown-site"
        )
        resolved_series = (
            tuple(series)
            if series is not None
            else _series_from_audit_ready(
                executive_report=executive_report,
                audit_comparison=audit_comparison,
            )
        )
        derived_rows = (
            tuple(initial_rows)
            if initial_rows is not None
            else _rows_from_audit_ready(
                executive_report=executive_report,
                audit_comparison=audit_comparison,
            )
        )
        resolved_nre = (
            nre_result
            if nre_result is not None
            else (audit_comparison.nre_result if audit_comparison is not None else None)
        )

    resolved_exports = (
        tuple(exports)
        if exports is not None
        else _default_exports(site_id=resolved_site_id, audit_ready=audit_ready)
    )
    resolved_total = max(total_row_count, len(derived_rows)) if total_row_count is not None else (
        len(derived_rows)
    )
    row_cap = min(max_initial_rows, MAX_INITIAL_ROWS, len(derived_rows))

    while True:
        payload = ReviewBoardPayload(
            mode=mode,
            site_id=resolved_site_id,
            locale=locale,
            audit_ready=audit_ready,
            warning_banner=warning_banner,
            export_certified_report_allowed=export_certified_allowed,
            executive_report=executive_report,
            exploratory_trend=exploratory_trend,
            audit_comparison=audit_comparison,
            nre_result=resolved_nre,
            series=resolved_series,
            total_row_count=resolved_total,
            initial_rows=derived_rows[:row_cap],
            exports=resolved_exports,
            flags=tuple(flags),
            resource_uri=MCP_APP_RESOURCE_URI,
        )
        byte_size = _payload_byte_size(payload)
        if byte_size < max_payload_bytes:
            return payload
        if row_cap == 0:
            raise ValueError(
                f"ReviewBoardPayload serialized size ({byte_size} bytes) exceeds budget "
                f"({max_payload_bytes} bytes) even with 0 initial_rows."
            )
        row_cap = row_cap // 2


__all__ = [
    "MAX_INITIAL_PAYLOAD_BYTES",
    "MAX_INITIAL_ROWS",
    "build_review_board_payload",
]
