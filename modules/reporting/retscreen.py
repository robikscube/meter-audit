"""RETScreen CSV / Excel handoff exporter for verified audit-ready reports.

Enforces strict audit-readiness refusal (``TypeError``) for non-audit payloads,
failed baseline sufficiency, or failed grounding verification, and mitigates
OWASP CSV formula injection on string cells without altering numeric columns.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Literal

from openpyxl import Workbook  # type: ignore[import-untyped]
from openpyxl.styles import Font, PatternFill  # type: ignore[import-untyped]

from contracts import ExecutiveReportPayload

_FORMULA_PREFIX_CHARS = ("=", "+", "-", "@", "\t", "\r")

_MONTHLY_HEADERS: tuple[str, ...] = (
    "record_type",
    "site_id",
    "report_id",
    "baseline_model_id",
    "period_start",
    "period_end",
    "unit",
    "counterfactual_energy",
    "actual_energy",
    "avoided_energy",
    "avg_temperature_c",
    "currency",
    "rate_per_unit",
    "cost_saved",
    "co2_factor_kg_per_unit",
    "co2_saved_kg",
    "locale",
)

_DUAL_FUEL_HEADERS: tuple[str, ...] = (
    "stream",
    "site_id",
    "reporting_start",
    "reporting_end",
    "unit",
    "counterfactual_kwh",
    "actual_kwh",
    "avoided_kwh",
    "savings_pct",
    "currency",
    "cost_saved",
    "co2_saved_kg",
)


def _sanitize_text_cell(value: str) -> str:
    """Prevent spreadsheet formula injection on untrusted text values."""
    if value and value[0] in _FORMULA_PREFIX_CHARS:
        return "'" + value
    return value


def _assert_audit_ready_payload(payload: object) -> ExecutiveReportPayload:
    if not isinstance(payload, ExecutiveReportPayload):
        raise TypeError(
            "Refusing RETScreen handoff export: expected ExecutiveReportPayload, "
            f"got {type(payload).__name__}."
        )
    if not payload.meter_profile.sufficiency.passed:
        raise TypeError(
            "Refusing RETScreen handoff export: meter_profile.sufficiency.passed is False "
            "(NOT AUDIT-READY)."
        )
    if not payload.grounding_passed:
        raise TypeError(
            "Refusing RETScreen handoff export: payload.grounding_passed is False "
            "(unverified numeric claims)."
        )
    return payload


def _build_monthly_rows(payload: ExecutiveReportPayload) -> list[list[Any]]:
    sav = payload.savings
    unit = sav.unit.value
    currency = sav.currency or ("USD" if sav.cost_saved is not None else "")
    flat_rate = sav.rate_per_kwh if sav.tariff_id is None else None
    co2_factor = sav.co2_factor_kg_per_kwh

    rows: list[list[Any]] = []
    for row in sav.monthly_comparison:
        monthly_cost: float | str = (
            round(row.avoided_kwh * flat_rate, 4) if flat_rate is not None else ""
        )
        monthly_co2: float | str = (
            round(row.avoided_kwh * co2_factor, 4) if co2_factor is not None else ""
        )
        rows.append(
            [
                "monthly",
                _sanitize_text_cell(payload.site_id),
                _sanitize_text_cell(payload.report_id),
                _sanitize_text_cell(sav.baseline_model_id),
                row.period_start.isoformat(),
                row.period_end.isoformat(),
                _sanitize_text_cell(unit),
                row.counterfactual_kwh,
                row.actual_kwh,
                row.avoided_kwh,
                row.avg_temperature_c if row.avg_temperature_c is not None else "",
                _sanitize_text_cell(currency),
                flat_rate if flat_rate is not None else "",
                monthly_cost,
                co2_factor if co2_factor is not None else "",
                monthly_co2,
                payload.locale,
            ]
        )

    # Append explicit verified summary row so TOU/demand totals are never lost or guessed.
    rows.append(
        [
            "summary",
            _sanitize_text_cell(payload.site_id),
            _sanitize_text_cell(payload.report_id),
            _sanitize_text_cell(sav.baseline_model_id),
            sav.reporting_start.isoformat(),
            sav.reporting_end.isoformat(),
            _sanitize_text_cell(unit),
            sav.counterfactual_kwh,
            sav.actual_kwh,
            sav.avoided_kwh,
            "",
            _sanitize_text_cell(currency),
            flat_rate if flat_rate is not None else "",
            sav.cost_saved if sav.cost_saved is not None else "",
            co2_factor if co2_factor is not None else "",
            sav.co2_saved_kg if sav.co2_saved_kg is not None else "",
            payload.locale,
        ]
    )
    return rows


def _build_dual_fuel_rows(payload: ExecutiveReportPayload) -> list[list[Any]]:
    df = payload.dual_fuel_summary
    if df is None:
        return []
    elec = df.electricity_savings
    gas = df.gas_savings
    return [
        [
            "electricity",
            _sanitize_text_cell(df.site_id),
            df.reporting_start.isoformat(),
            df.reporting_end.isoformat(),
            elec.unit.value,
            elec.counterfactual_kwh,
            elec.actual_kwh,
            elec.avoided_kwh,
            elec.savings_pct,
            df.currency,
            elec.cost_saved if elec.cost_saved is not None else "",
            elec.co2_saved_kg if elec.co2_saved_kg is not None else "",
        ],
        [
            "natural_gas",
            _sanitize_text_cell(df.site_id),
            df.reporting_start.isoformat(),
            df.reporting_end.isoformat(),
            gas.unit.value,
            gas.counterfactual_kwh,
            gas.actual_kwh,
            gas.avoided_kwh,
            gas.savings_pct,
            df.currency,
            gas.cost_saved if gas.cost_saved is not None else "",
            gas.co2_saved_kg if gas.co2_saved_kg is not None else "",
        ],
        [
            "net_site_total",
            _sanitize_text_cell(df.site_id),
            df.reporting_start.isoformat(),
            df.reporting_end.isoformat(),
            "kWh",
            df.net_counterfactual_kwh,
            df.net_actual_kwh,
            df.net_avoided_kwh,
            df.net_savings_pct,
            df.currency,
            df.net_cost_saved if df.net_cost_saved is not None else "",
            df.net_co2_saved_kg if df.net_co2_saved_kg is not None else "",
        ],
    ]


def _write_csv(payload: ExecutiveReportPayload, dest: Path) -> None:
    monthly_rows = _build_monthly_rows(payload)
    dual_fuel_rows = _build_dual_fuel_rows(payload)
    with dest.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(_MONTHLY_HEADERS)
        writer.writerows(monthly_rows)
        if dual_fuel_rows:
            for row in dual_fuel_rows:
                stream = row[0]
                writer.writerow(
                    [
                        f"dual_fuel_{stream}",
                        row[1],
                        _sanitize_text_cell(payload.report_id),
                        "",
                        row[2],
                        row[3],
                        row[4],
                        row[5],
                        row[6],
                        row[7],
                        "",
                        row[9],
                        "",
                        row[10],
                        "",
                        row[11],
                        payload.locale,
                    ]
                )


def _write_xlsx(payload: ExecutiveReportPayload, dest: Path) -> None:
    wb = Workbook()
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")

    ws_monthly = wb.active
    ws_monthly.title = "RETScreen_Monthly"
    ws_monthly.append(list(_MONTHLY_HEADERS))
    for cell in ws_monthly[1]:
        cell.font = header_font
        cell.fill = header_fill
    for row in _build_monthly_rows(payload):
        ws_monthly.append(row)

    ws_summary = wb.create_sheet(title="Summary")
    ws_summary.append(["field", "value"])
    for cell in ws_summary[1]:
        cell.font = header_font
        cell.fill = header_fill
    sav = payload.savings
    fit = payload.goodness_of_fit
    summary_items: list[tuple[str, Any]] = [
        ("report_id", _sanitize_text_cell(payload.report_id)),
        ("site_id", _sanitize_text_cell(payload.site_id)),
        ("locale", payload.locale),
        ("baseline_model_id", _sanitize_text_cell(sav.baseline_model_id)),
        ("reporting_start", sav.reporting_start.isoformat()),
        ("reporting_end", sav.reporting_end.isoformat()),
        ("unit", sav.unit.value),
        ("counterfactual_kwh", sav.counterfactual_kwh),
        ("actual_kwh", sav.actual_kwh),
        ("avoided_kwh", sav.avoided_kwh),
        ("savings_pct", sav.savings_pct),
        ("uncertainty_pct", sav.uncertainty_pct),
        ("statistically_significant", sav.statistically_significant),
        ("cv_rmse", fit.cv_rmse),
        ("nmbe", fit.nmbe),
        ("r_squared", fit.r_squared),
        ("passes_ashrae_g14", fit.passes_ashrae_g14),
        ("currency", sav.currency or ("USD" if sav.cost_saved is not None else "")),
        ("cost_saved", sav.cost_saved if sav.cost_saved is not None else ""),
        ("co2_saved_kg", sav.co2_saved_kg if sav.co2_saved_kg is not None else ""),
        ("grounding_passed", payload.grounding_passed),
    ]
    for field, val in summary_items:
        ws_summary.append([field, val])

    dual_fuel_rows = _build_dual_fuel_rows(payload)
    if dual_fuel_rows:
        ws_df = wb.create_sheet(title="DualFuel")
        ws_df.append(list(_DUAL_FUEL_HEADERS))
        for cell in ws_df[1]:
            cell.font = header_font
            cell.fill = header_fill
        for row in dual_fuel_rows:
            ws_df.append(row)

    wb.save(str(dest))


def export_retscreen_handoff(
    payload: ExecutiveReportPayload,
    output_path: Path,
    fmt: Literal["csv", "xlsx"] = "csv",
) -> Path:
    """Export verified monthly baseline/actual/avoided/weather/cost/CO2 handoff data.

    Raises
    ------
    TypeError
        If ``payload`` is not an ``ExecutiveReportPayload``, if baseline sufficiency
        failed, or if ``grounding_passed`` is False.
    ValueError
        If ``fmt`` is not ``"csv"`` or ``"xlsx"``.
    """
    verified_payload = _assert_audit_ready_payload(payload)
    if fmt not in ("csv", "xlsx"):
        raise ValueError(f"Unsupported RETScreen export format '{fmt}'; expected 'csv' or 'xlsx'.")

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        _write_csv(verified_payload, dest)
    else:
        _write_xlsx(verified_payload, dest)

    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"Failed to write non-empty RETScreen export to '{dest}'.")
    return dest
