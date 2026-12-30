"""Deterministic EN/FR single-page Markdown and HTML executive M&V report renderers.

All numeric values are formatted through single-source-of-truth helpers so
``GroundedMetricClaim.rendered_text``, Markdown output, and visible HTML text
stay byte-for-byte consistent in both English and French locales.
"""

from __future__ import annotations

import base64
import html
from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from contracts import (
    AuditComparisonPayload,
    ChartArtifact,
    ComplianceChecklistItem,
    DualFuelAccountResult,
    GoodnessOfFitResult,
    GroundedMetricClaim,
    LocaleCode,
    ManualNraEntry,
    MeterProfile,
    NreDetectionResult,
    ReportBrandingConfig,
    SavingsResult,
    SlopeBreakDiagnostic,
    StaticFactorChecklist,
)
from modules.reporting.i18n import (
    build_logo_data_uri,
    t,
    validate_accent_color,
)


def _group_int(int_str: str, sep: str) -> str:
    """Group an unsigned decimal integer string with ``sep`` every 3 digits."""
    if len(int_str) <= 3:
        return int_str
    parts: list[str] = []
    idx = len(int_str)
    while idx > 0:
        parts.append(int_str[max(0, idx - 3) : idx])
        idx -= 3
    return sep.join(reversed(parts))


def format_metric_number(value: int | float, locale: LocaleCode = "en") -> str:
    """Format a deterministic integer or float without scientific notation.

    - ``en``: comma thousands separator, dot decimal (e.g. ``3,000.0``, ``1,250``).
    - ``fr``: ASCII space thousands separator, comma decimal (e.g. ``3 000,0``, ``1 250``).
    """
    if isinstance(value, bool):
        raise TypeError("Booleans are not valid metric numbers.")
    thousands_sep = " " if locale == "fr" else ","
    decimal_sep = "," if locale == "fr" else "."

    if isinstance(value, int):
        neg = value < 0
        grouped = _group_int(str(abs(value)), thousands_sep)
        return f"{'-' if neg else ''}{grouped}"

    dec = Decimal(str(value)).normalize()
    if dec == 0:
        return f"0{decimal_sep}0"
    plain = format(dec, "f")
    if "." not in plain:
        neg = plain.startswith("-")
        unsigned = plain[1:] if neg else plain
        grouped = _group_int(unsigned, thousands_sep)
        return f"{'-' if neg else ''}{grouped}{decimal_sep}0"
    neg = plain.startswith("-")
    unsigned = plain[1:] if neg else plain
    int_part, frac_part = unsigned.split(".", maxsplit=1)
    grouped = _group_int(int_part, thousands_sep)
    return f"{'-' if neg else ''}{grouped}{decimal_sep}{frac_part}"


def format_currency(value: float, locale: LocaleCode = "en") -> str:
    """Format a currency amount rounded half-up to 2 decimal places."""
    if isinstance(value, bool):
        raise TypeError("Booleans are not valid currency values.")
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if locale == "fr":
        if quantized == 0:
            return "0,00 $"
        neg = quantized < 0
        int_part, frac_part = f"{abs(quantized):.2f}".split(".", maxsplit=1)
        grouped = _group_int(int_part, " ")
        return f"{'-' if neg else ''}{grouped},{frac_part} $"
    if quantized == 0:
        return "$0.00"
    if quantized < 0:
        return f"-${abs(quantized):,.2f}"
    return f"${quantized:,.2f}"


def _format_pct(value: float, locale: LocaleCode = "en") -> str:
    num = format_metric_number(value, locale=locale)
    return f"{num} %" if locale == "fr" else f"{num}%"


def _format_rate(rate: float, unit: str, locale: LocaleCode = "en") -> str:
    num = format_metric_number(rate, locale=locale)
    return f"{num} $/{unit}" if locale == "fr" else f"${num}/{unit}"


def _format_confidence_pct(confidence_level: float, locale: LocaleCode = "en") -> str:
    return _format_pct(round(confidence_level * 100.0, 6), locale=locale)


def _status_label(status: str, locale: LocaleCode) -> str:
    mapping = {
        "pass": t(locale, "pass"),
        "fail": t(locale, "fail"),
        "warning": t(locale, "warning"),
        "informational": t(locale, "informational"),
        "not_applicable": t(locale, "not_applicable"),
    }
    return mapping.get(status, status.upper())


def _format_gate_value(value: float | None, unit: str | None, locale: LocaleCode) -> str:
    if value is None:
        return "—"
    if unit == "%":
        return _format_pct(value, locale)
    formatted = format_metric_number(value, locale)
    return f"{formatted} {unit}" if unit else formatted


def _failure_diagnosis_label(diagnosis: str, locale: LocaleCode) -> str:
    key = f"diag_{diagnosis}"
    try:
        return t(locale, key)
    except KeyError:
        return diagnosis


def _static_factor_status_label(status: str, locale: LocaleCode) -> str:
    mapping = {
        "yes": t(locale, "yes"),
        "no": t(locale, "no"),
        "unknown": t(locale, "unknown"),
    }
    return mapping.get(status, status.upper())


def _static_factor_rows(
    checklist: StaticFactorChecklist,
    locale: LocaleCode,
) -> list[tuple[str, str, str]]:
    dims = (
        ("sf_upcoming_24mo_renovations", checklist.upcoming_24mo_renovations),
        ("sf_occupancy_or_shift_changes", checklist.occupancy_or_shift_changes),
        ("sf_planned_solar_pv_or_ev", checklist.planned_solar_pv_or_ev),
        ("sf_fuel_switching_boundaries", checklist.fuel_switching_boundaries),
        ("sf_pos_rebate_clawback_conflicts", checklist.pos_rebate_clawback_conflicts),
    )
    return [
        (t(locale, key), resp.status, resp.notes or "—")
        for key, resp in dims
    ]


def build_grounded_claims(
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    *,
    locale: LocaleCode = "en",
    dual_fuel_summary: DualFuelAccountResult | None = None,
) -> tuple[GroundedMetricClaim, ...]:
    """Construct deterministic ``GroundedMetricClaim`` records for report auditing."""
    unit = savings.unit.value
    raw_claims: list[tuple[str, str, float, str]] = [
        (
            "calculate_savings",
            "counterfactual_kwh",
            savings.counterfactual_kwh,
            f"{format_metric_number(savings.counterfactual_kwh, locale)} {unit}",
        ),
        (
            "calculate_savings",
            "actual_kwh",
            savings.actual_kwh,
            f"{format_metric_number(savings.actual_kwh, locale)} {unit}",
        ),
        (
            "calculate_savings",
            "avoided_kwh",
            savings.avoided_kwh,
            f"{format_metric_number(savings.avoided_kwh, locale)} {unit}",
        ),
        (
            "calculate_savings",
            "savings_pct",
            savings.savings_pct,
            _format_pct(savings.savings_pct, locale),
        ),
        (
            "calculate_savings",
            "uncertainty_pct",
            savings.uncertainty_pct,
            f"±{_format_pct(savings.uncertainty_pct, locale)}",
        ),
    ]

    if savings.rate_per_kwh is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "rate_per_kwh",
                savings.rate_per_kwh,
                _format_rate(savings.rate_per_kwh, unit, locale),
            )
        )
    if savings.cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "cost_saved",
                savings.cost_saved,
                format_currency(savings.cost_saved, locale),
            )
        )
    if savings.energy_cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "energy_cost_saved",
                savings.energy_cost_saved,
                format_currency(savings.energy_cost_saved, locale),
            )
        )
    if savings.demand_cost_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "demand_cost_saved",
                savings.demand_cost_saved,
                format_currency(savings.demand_cost_saved, locale),
            )
        )
    if savings.carbon_levy_saved is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "carbon_levy_saved",
                savings.carbon_levy_saved,
                format_currency(savings.carbon_levy_saved, locale),
            )
        )
    if savings.co2_factor_kg_per_kwh is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "co2_factor_kg_per_kwh",
                savings.co2_factor_kg_per_kwh,
                f"{format_metric_number(savings.co2_factor_kg_per_kwh, locale)} kg CO2/{unit}",
            )
        )
    if savings.emission_factor_metadata is not None:
        ef_val = savings.emission_factor_metadata.kg_co2e_per_kwh
        raw_claims.append(
            (
                "calculate_savings",
                "emission_factor_metadata.kg_co2e_per_kwh",
                ef_val,
                f"{format_metric_number(ef_val, locale)} kg CO2e/{unit}",
            )
        )
    if savings.co2_saved_kg is not None:
        raw_claims.append(
            (
                "calculate_savings",
                "co2_saved_kg",
                savings.co2_saved_kg,
                f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2",
            )
        )

    raw_claims.extend(
        [
            (
                "evaluate_fit",
                "cv_rmse",
                goodness_of_fit.cv_rmse,
                _format_pct(goodness_of_fit.cv_rmse, locale),
            ),
            (
                "evaluate_fit",
                "nmbe",
                goodness_of_fit.nmbe,
                _format_pct(goodness_of_fit.nmbe, locale),
            ),
            (
                "evaluate_fit",
                "r_squared",
                goodness_of_fit.r_squared,
                format_metric_number(goodness_of_fit.r_squared, locale),
            ),
            (
                "evaluate_fit",
                "n_observations",
                float(goodness_of_fit.n_observations),
                format_metric_number(goodness_of_fit.n_observations, locale),
            ),
            (
                "evaluate_fit",
                "thresholds.max_cv_rmse",
                goodness_of_fit.thresholds.max_cv_rmse,
                _format_pct(goodness_of_fit.thresholds.max_cv_rmse, locale),
            ),
            (
                "evaluate_fit",
                "thresholds.max_abs_nmbe",
                goodness_of_fit.thresholds.max_abs_nmbe,
                _format_pct(goodness_of_fit.thresholds.max_abs_nmbe, locale),
            ),
        ]
    )
    if goodness_of_fit.thresholds.min_r_squared is not None:
        raw_claims.append(
            (
                "evaluate_fit",
                "thresholds.min_r_squared",
                goodness_of_fit.thresholds.min_r_squared,
                format_metric_number(goodness_of_fit.thresholds.min_r_squared, locale),
            )
        )

    if goodness_of_fit.program_verdict is not None:
        for idx, gate in enumerate(goodness_of_fit.program_verdict.gates):
            if gate.observed_value is not None:
                raw_claims.append(
                    (
                        "evaluate_fit",
                        f"program_verdict.gates[{idx}].observed_value",
                        gate.observed_value,
                        _format_gate_value(gate.observed_value, gate.unit, locale),
                    )
                )
            if gate.threshold_value is not None:
                raw_claims.append(
                    (
                        "evaluate_fit",
                        f"program_verdict.gates[{idx}].threshold_value",
                        gate.threshold_value,
                        _format_gate_value(gate.threshold_value, gate.unit, locale),
                    )
                )

    if goodness_of_fit.mds_triage is not None:
        mds = goodness_of_fit.mds_triage
        raw_claims.extend(
            [
                (
                    "evaluate_fit",
                    "mds_triage.mds_pct",
                    mds.mds_pct,
                    _format_pct(mds.mds_pct, locale),
                ),
                (
                    "evaluate_fit",
                    "mds_triage.fsu_ceiling_pct",
                    mds.fsu_ceiling_pct,
                    _format_pct(mds.fsu_ceiling_pct, locale),
                ),
            ]
        )
        if mds.mds_mwh_per_year is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.mds_mwh_per_year",
                    mds.mds_mwh_per_year,
                    f"{format_metric_number(mds.mds_mwh_per_year, locale)} "
                    f"{t(locale, 'mwh_per_year')}",
                )
            )
        if mds.cv_rmse_autocorr_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.cv_rmse_autocorr_pct",
                    mds.cv_rmse_autocorr_pct,
                    _format_pct(mds.cv_rmse_autocorr_pct, locale),
                )
            )
        if mds.target_savings_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.target_savings_pct",
                    mds.target_savings_pct,
                    _format_pct(mds.target_savings_pct, locale),
                )
            )
        if mds.program_cliff_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.program_cliff_pct",
                    mds.program_cliff_pct,
                    _format_pct(mds.program_cliff_pct, locale),
                )
            )
        if mds.upgrade_to_daily_mds_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.upgrade_to_daily_mds_pct",
                    mds.upgrade_to_daily_mds_pct,
                    _format_pct(mds.upgrade_to_daily_mds_pct, locale),
                )
            )
        if mds.daily_aggregated_cv_rmse_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.daily_aggregated_cv_rmse_pct",
                    mds.daily_aggregated_cv_rmse_pct,
                    _format_pct(mds.daily_aggregated_cv_rmse_pct, locale),
                )
            )
        if mds.daily_aggregated_mds_pct is not None:
            raw_claims.append(
                (
                    "evaluate_fit",
                    "mds_triage.daily_aggregated_mds_pct",
                    mds.daily_aggregated_mds_pct,
                    _format_pct(mds.daily_aggregated_mds_pct, locale),
                )
            )

    if dual_fuel_summary is not None:
        raw_claims.extend(
            [
                (
                    "calculate_dual_fuel_savings",
                    "net_counterfactual_kwh",
                    dual_fuel_summary.net_counterfactual_kwh,
                    f"{format_metric_number(dual_fuel_summary.net_counterfactual_kwh, locale)} kWh",
                ),
                (
                    "calculate_dual_fuel_savings",
                    "net_actual_kwh",
                    dual_fuel_summary.net_actual_kwh,
                    f"{format_metric_number(dual_fuel_summary.net_actual_kwh, locale)} kWh",
                ),
                (
                    "calculate_dual_fuel_savings",
                    "net_avoided_kwh",
                    dual_fuel_summary.net_avoided_kwh,
                    f"{format_metric_number(dual_fuel_summary.net_avoided_kwh, locale)} kWh",
                ),
                (
                    "calculate_dual_fuel_savings",
                    "net_savings_pct",
                    dual_fuel_summary.net_savings_pct,
                    _format_pct(dual_fuel_summary.net_savings_pct, locale),
                ),
            ]
        )
        if dual_fuel_summary.net_cost_saved is not None:
            raw_claims.append(
                (
                    "calculate_dual_fuel_savings",
                    "net_cost_saved",
                    dual_fuel_summary.net_cost_saved,
                    format_currency(dual_fuel_summary.net_cost_saved, locale),
                )
            )
        if dual_fuel_summary.net_co2_saved_kg is not None:
            raw_claims.append(
                (
                    "calculate_dual_fuel_savings",
                    "net_co2_saved_kg",
                    dual_fuel_summary.net_co2_saved_kg,
                    f"{format_metric_number(dual_fuel_summary.net_co2_saved_kg, locale)} kg CO2e",
                )
            )

    claims: list[GroundedMetricClaim] = []
    for index, (source_tool, source_field, expected_value, rendered_text) in enumerate(
        raw_claims, start=1
    ):
        if source_tool == "evaluate_fit":
            tool_literal = "evaluate_fit"
        elif source_tool == "calculate_dual_fuel_savings":
            tool_literal = "calculate_dual_fuel_savings"
        else:
            tool_literal = "calculate_savings"
        claims.append(
            GroundedMetricClaim(
                claim_id=f"claim-{index:03d}",
                source_tool=tool_literal,
                source_field=source_field,
                expected_value=expected_value,
                rendered_text=rendered_text,
                verified=True,
            )
        )
    return tuple(claims)


def _executive_bullets(
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    locale: LocaleCode = "en",
) -> list[str]:
    unit = savings.unit.value
    confidence_str = _format_confidence_pct(savings.confidence_level, locale)
    avoided_str = f"{format_metric_number(savings.avoided_kwh, locale)} {unit}"
    savings_pct_str = _format_pct(savings.savings_pct, locale)
    uncertainty_str = f"±{_format_pct(savings.uncertainty_pct, locale)}"

    if locale == "fr":
        if savings.avoided_kwh > 0:
            direction = (
                f"La consommation énergétique normalisée selon la météo a diminué de "
                f"{avoided_str} ({savings_pct_str} par rapport à la référence contrefactuelle)."
            )
        elif savings.avoided_kwh < 0:
            direction = (
                f"La consommation énergétique normalisée selon la météo a augmenté par rapport "
                f"à la référence contrefactuelle (énergie évitée : {avoided_str}, soit "
                f"{savings_pct_str})."
            )
        else:
            direction = (
                f"La consommation énergétique normalisée selon la météo correspond à la "
                f"référence contrefactuelle (énergie évitée : {avoided_str}, {savings_pct_str})."
            )

        if savings.statistically_significant:
            sig_text = (
                f"La variation vérifiée est statistiquement significative avec une marge "
                f"d'incertitude de {uncertainty_str} au niveau de confiance de {confidence_str}."
            )
        else:
            sig_text = (
                f"La variation observée n'est pas statistiquement significative compte tenu "
                f"de l'incertitude de {uncertainty_str} au niveau de confiance de {confidence_str}."
            )

        if goodness_of_fit.passes_ashrae_g14:
            fit_text = (
                "Le modèle de référence respecte les seuils de fiabilité de la ligne directrice "
                f"14 de l'ASHRAE pour les données {goodness_of_fit.granularity.value}."
            )
        else:
            fit_text = (
                "Avertissement : le modèle de référence ne respecte pas les seuils de fiabilité "
                "de la ligne directrice 14 de l'ASHRAE pour les données "
                f"{goodness_of_fit.granularity.value} ; interpréter les économies avec prudence."
            )

        bullets = [direction, sig_text, fit_text]

        if savings.cost_saved is not None and savings.tariff_id is not None:
            parts = [
                f"Impact tarifaire estimé selon la grille {savings.tariff_id} : "
                f"{format_currency(savings.cost_saved, locale)}"
            ]
            breakdown: list[str] = []
            if savings.energy_cost_saved is not None:
                breakdown.append(
                    f"énergie {format_currency(savings.energy_cost_saved, locale)}"
                )
            if savings.demand_cost_saved is not None:
                breakdown.append(
                    f"puissance {format_currency(savings.demand_cost_saved, locale)}"
                )
            if savings.carbon_levy_saved is not None:
                breakdown.append(
                    f"taxe carbone {format_currency(savings.carbon_levy_saved, locale)}"
                )
            if breakdown:
                parts.append(f" ({', '.join(breakdown)})")
            bullets.append("".join(parts) + ".")
        elif savings.cost_saved is not None and savings.rate_per_kwh is not None:
            bullets.append(
                f"Impact tarifaire estimé : {format_currency(savings.cost_saved, locale)} "
                f"au tarif fixe de {_format_rate(savings.rate_per_kwh, unit, locale)}."
            )
        if savings.co2_saved_kg is not None and savings.emission_factor_metadata is not None:
            ef = savings.emission_factor_metadata
            basis = t(locale, f"factor_basis_{ef.factor_basis}")
            bullets.append(
                f"Impact sur les émissions estimé : "
                f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2 "
                f"à {format_metric_number(ef.kg_co2e_per_kwh, locale)} kg CO2e/{unit} "
                f"({ef.source} {ef.edition}, région {ef.region_code}, base {basis}, "
                f"en vigueur {ef.effective_year})."
            )
        elif savings.co2_saved_kg is not None and savings.co2_factor_kg_per_kwh is not None:
            bullets.append(
                f"Impact sur les émissions estimé : "
                f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2 "
                f"à {format_metric_number(savings.co2_factor_kg_per_kwh, locale)} kg CO2/{unit}."
            )
        return bullets

    if savings.avoided_kwh > 0:
        direction = (
            f"Weather-normalized energy use decreased by {avoided_str} ({savings_pct_str} "
            f"compared with the counterfactual baseline)."
        )
    elif savings.avoided_kwh < 0:
        direction = (
            f"Weather-normalized energy use increased relative to the counterfactual baseline "
            f"(avoided energy: {avoided_str}, or {savings_pct_str})."
        )
    else:
        direction = (
            f"Weather-normalized energy use matched the counterfactual baseline "
            f"(avoided energy: {avoided_str}, {savings_pct_str})."
        )

    if savings.statistically_significant:
        sig_text = (
            f"The verified change is statistically significant with an uncertainty band of "
            f"{uncertainty_str} at the {confidence_str} confidence level."
        )
    else:
        sig_text = (
            f"The observed change is not statistically significant given the {uncertainty_str} "
            f"uncertainty band at the {confidence_str} confidence level."
        )

    if goodness_of_fit.passes_ashrae_g14:
        fit_text = (
            f"The baseline model passes ASHRAE Guideline 14 reliability thresholds "
            f"for {goodness_of_fit.granularity.value} data."
        )
    else:
        fit_text = (
            f"Warning: the baseline model does not pass ASHRAE Guideline 14 reliability thresholds "
            f"for {goodness_of_fit.granularity.value} data; interpret savings cautiously."
        )

    bullets = [direction, sig_text, fit_text]

    if savings.cost_saved is not None and savings.tariff_id is not None:
        parts = [
            f"Estimated utility cost impact under tariff {savings.tariff_id}: "
            f"{format_currency(savings.cost_saved, locale)}"
        ]
        breakdown = []
        if savings.energy_cost_saved is not None:
            breakdown.append(f"energy {format_currency(savings.energy_cost_saved, locale)}")
        if savings.demand_cost_saved is not None:
            breakdown.append(f"demand {format_currency(savings.demand_cost_saved, locale)}")
        if savings.carbon_levy_saved is not None:
            breakdown.append(
                f"carbon levy {format_currency(savings.carbon_levy_saved, locale)}"
            )
        if breakdown:
            parts.append(f" ({', '.join(breakdown)})")
        bullets.append("".join(parts) + ".")
    elif savings.cost_saved is not None and savings.rate_per_kwh is not None:
        bullets.append(
            f"Estimated utility cost impact: {format_currency(savings.cost_saved, locale)} "
            f"at a flat rate of {_format_rate(savings.rate_per_kwh, unit, locale)}."
        )
    if savings.co2_saved_kg is not None and savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        bullets.append(
            f"Estimated emissions impact: {format_metric_number(savings.co2_saved_kg, locale)} "
            f"kg CO2 at {format_metric_number(ef.kg_co2e_per_kwh, locale)} kg CO2e/{unit} "
            f"({ef.source} {ef.edition}, region {ef.region_code}, effective {ef.effective_year})."
        )
    elif savings.co2_saved_kg is not None and savings.co2_factor_kg_per_kwh is not None:
        bullets.append(
            f"Estimated emissions impact: {format_metric_number(savings.co2_saved_kg, locale)} "
            f"kg CO2 at {format_metric_number(savings.co2_factor_kg_per_kwh, locale)} "
            f"kg CO2/{unit}."
        )
    return bullets


def render_markdown_report(
    report_id: str,
    site_id: str,
    generated_at: datetime,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    charts: Sequence[ChartArtifact] = (),
    *,
    nre_result: NreDetectionResult | None = None,
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    dual_fuel_summary: DualFuelAccountResult | None = None,
    manual_nra_entries: Sequence[ManualNraEntry] = (),
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None,
    compliance_checklist: Sequence[ComplianceChecklistItem] = (),
    static_factor_checklist: StaticFactorChecklist | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
) -> str:
    """Render a deterministic, plain-language EN/FR executive M&V Markdown report."""
    unit = savings.unit.value
    confidence_str = _format_confidence_pct(savings.confidence_level, locale)
    g14_badge = t(locale, "pass") if goodness_of_fit.passes_ashrae_g14 else t(locale, "fail")
    sig_badge = t(locale, "yes") if savings.statistically_significant else t(locale, "no")
    effective_sb = (
        slope_break_diagnostic
        if slope_break_diagnostic is not None
        else savings.slope_break_diagnostic
    )
    effective_nra = tuple(manual_nra_entries) if manual_nra_entries else savings.manual_nra_entries

    lines: list[str] = [
        f"# {t(locale, 'report_title')} — {site_id}",
        "",
    ]

    if branding is not None:
        validate_accent_color(branding.accent_color_hex)
        lines.append(f"- **{t(locale, 'prepared_by')}:** {branding.firm_name}")
        if branding.auditor_name:
            auditor_line = branding.auditor_name
            if branding.auditor_contact:
                auditor_line += f" ({branding.auditor_contact})"
            lines.append(f"- **{t(locale, 'auditor')}:** {auditor_line}")

    lines.extend(
        [
            f"- **{t(locale, 'report_id')}:** {report_id}",
            f"- **{t(locale, 'site')}:** {site_id}",
            f"- **{t(locale, 'generated_at')}:** {generated_at.isoformat()}",
            f"- **{t(locale, 'baseline_model_id')}:** {savings.baseline_model_id}",
            f"- **{t(locale, 'reporting_period')}:** {savings.reporting_start.isoformat()} "
            f"{t(locale, 'to')} {savings.reporting_end.isoformat()}",
            f"- **{t(locale, 'granularity_unit')}:** {goodness_of_fit.granularity.value} / {unit}",
            "",
            f"## {t(locale, 'executive_summary')}",
            "",
        ]
    )

    for bullet in _executive_bullets(goodness_of_fit, savings, locale=locale):
        lines.append(f"- {bullet}")

    lines.extend(
        [
            "",
            f"## {t(locale, 'headline_savings')}",
            "",
            f"| {t(locale, 'metric')} | {t(locale, 'value')} |",
            "| :--- | :--- |",
            f"| {t(locale, 'counterfactual')} | "
            f"{format_metric_number(savings.counterfactual_kwh, locale)} {unit} |",
            f"| {t(locale, 'actual')} | "
            f"{format_metric_number(savings.actual_kwh, locale)} {unit} |",
            f"| {t(locale, 'avoided_energy')} | "
            f"{format_metric_number(savings.avoided_kwh, locale)} {unit} |",
            f"| {t(locale, 'relative_savings')} | {_format_pct(savings.savings_pct, locale)} |",
            f"| {t(locale, 'uncertainty')} ({confidence_str} {t(locale, 'confidence')}) | "
            f"±{_format_pct(savings.uncertainty_pct, locale)} |",
            f"| {t(locale, 'statistically_significant')} | {sig_badge} |",
        ]
    )

    if savings.tariff_id is not None:
        lines.append(f"| {t(locale, 'tariff_id')} | {savings.tariff_id} |")
    if savings.rate_per_kwh is not None:
        lines.append(
            f"| {t(locale, 'energy_rate')} | {_format_rate(savings.rate_per_kwh, unit, locale)} |"
        )
    if savings.energy_cost_saved is not None:
        lines.append(
            f"| {t(locale, 'energy_cost_saved')} | "
            f"{format_currency(savings.energy_cost_saved, locale)} |"
        )
    if savings.demand_cost_saved is not None:
        lines.append(
            f"| {t(locale, 'demand_cost_saved')} | "
            f"{format_currency(savings.demand_cost_saved, locale)} |"
        )
    if savings.carbon_levy_saved is not None:
        lines.append(
            f"| {t(locale, 'carbon_levy_saved')} | "
            f"{format_currency(savings.carbon_levy_saved, locale)} |"
        )
    if savings.cost_saved is not None:
        cost_lbl = t(locale, "cost_saved")
        if savings.currency is not None:
            cost_lbl = f"{cost_lbl} ({savings.currency})"
        lines.append(f"| {cost_lbl} | {format_currency(savings.cost_saved, locale)} |")
    if savings.co2_factor_kg_per_kwh is not None:
        lines.append(
            f"| {t(locale, 'co2_factor')} | "
            f"{format_metric_number(savings.co2_factor_kg_per_kwh, locale)} kg CO2/{unit} |"
        )
    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        lines.append(
            f"| {t(locale, 'emission_provenance')} | {ef.source} {ef.edition} "
            f"({ef.region_code}, {ef.effective_year}): "
            f"{format_metric_number(ef.kg_co2e_per_kwh, locale)} kg CO2e/{unit} |"
        )
    if savings.co2_saved_kg is not None:
        lines.append(
            f"| {t(locale, 'co2_avoided')} | "
            f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2 |"
        )

    if dual_fuel_summary is not None:
        df = dual_fuel_summary
        curr = df.currency
        elec = df.electricity_savings
        gas = df.gas_savings
        e_cost = format_currency(elec.cost_saved, locale) if elec.cost_saved is not None else "N/A"
        e_co2 = (
            f"{format_metric_number(elec.co2_saved_kg, locale)} kg CO2e"
            if elec.co2_saved_kg is not None
            else "N/A"
        )
        g_cost = format_currency(gas.cost_saved, locale) if gas.cost_saved is not None else "N/A"
        g_co2 = (
            f"{format_metric_number(gas.co2_saved_kg, locale)} kg CO2e"
            if gas.co2_saved_kg is not None
            else "N/A"
        )
        n_cost = (
            format_currency(df.net_cost_saved, locale) if df.net_cost_saved is not None else "N/A"
        )
        n_co2 = (
            f"{format_metric_number(df.net_co2_saved_kg, locale)} kg CO2e"
            if df.net_co2_saved_kg is not None
            else "N/A"
        )
        lines.extend(
            [
                "",
                f"## {t(locale, 'dual_fuel_heading')}",
                "",
                f"| {t(locale, 'fuel_stream')} | {t(locale, 'counterfactual')} (kWh) "
                f"| {t(locale, 'actual')} (kWh) | {t(locale, 'avoided_energy')} (kWh) "
                f"| {t(locale, 'relative_savings')} | {t(locale, 'cost_saved')} ({curr}) "
                f"| {t(locale, 'co2_avoided')} (kg CO2e) |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
                f"| {t(locale, 'electricity')} "
                f"| {format_metric_number(elec.counterfactual_kwh, locale)} kWh "
                f"| {format_metric_number(elec.actual_kwh, locale)} kWh "
                f"| {format_metric_number(elec.avoided_kwh, locale)} kWh "
                f"| {_format_pct(elec.savings_pct, locale)} "
                f"| {e_cost} | {e_co2} |",
                f"| {t(locale, 'natural_gas')} "
                f"| {format_metric_number(gas.counterfactual_kwh, locale)} kWh "
                f"| {format_metric_number(gas.actual_kwh, locale)} kWh "
                f"| {format_metric_number(gas.avoided_kwh, locale)} kWh "
                f"| {_format_pct(gas.savings_pct, locale)} "
                f"| {g_cost} | {g_co2} |",
                f"| **{t(locale, 'net_site_total')}** "
                f"| **{format_metric_number(df.net_counterfactual_kwh, locale)} kWh** "
                f"| **{format_metric_number(df.net_actual_kwh, locale)} kWh** "
                f"| **{format_metric_number(df.net_avoided_kwh, locale)} kWh** "
                f"| **{_format_pct(df.net_savings_pct, locale)}** "
                f"| **{n_cost}** | **{n_co2}** |",
            ]
        )

    lines.extend(
        [
            "",
            f"## {t(locale, 'baseline_reliability')} ({t(locale, 'ashrae_g14')}: {g14_badge})",
            "",
            f"| {t(locale, 'metric')} | {t(locale, 'observed')} | {t(locale, 'threshold')} |",
            "| :--- | :--- | :--- |",
            f"| CV(RMSE) | {_format_pct(goodness_of_fit.cv_rmse, locale)} | "
            f"<= {_format_pct(goodness_of_fit.thresholds.max_cv_rmse, locale)} |",
            f"| NMBE | {_format_pct(goodness_of_fit.nmbe, locale)} | "
            f"abs <= {_format_pct(goodness_of_fit.thresholds.max_abs_nmbe, locale)} |",
            f"| R² | {format_metric_number(goodness_of_fit.r_squared, locale)} | "
            + (
                f">= {format_metric_number(goodness_of_fit.thresholds.min_r_squared, locale)} |"
                if goodness_of_fit.thresholds.min_r_squared is not None
                else f"{t(locale, 'informational')} |"
            ),
            f"| {t(locale, 'observations')} | "
            f"{format_metric_number(goodness_of_fit.n_observations, locale)} | "
            f"{goodness_of_fit.granularity.value} |",
        ]
    )

    if goodness_of_fit.diagnostic_flags:
        lines.extend(["", f"**{t(locale, 'diagnostic_flags')}:**", ""])
        for flag in goodness_of_fit.diagnostic_flags:
            lines.append(f"- {flag}")

    if goodness_of_fit.program_verdict is not None:
        verdict = goodness_of_fit.program_verdict
        verdict_badge = t(locale, "pass") if verdict.passed else t(locale, "fail")
        lines.extend(
            [
                "",
                f"## {t(locale, 'program_compliance_heading')} "
                f"({verdict.profile_name} — {verdict_badge})",
                "",
                f"- **{t(locale, 'program_profile')}:** {verdict.profile_name} "
                f"(`{verdict.profile_id}`)",
                f"- **{t(locale, 'vintage')}:** {verdict.vintage}",
                f"- **{t(locale, 'overall_verdict')}:** {verdict_badge}",
                "",
                f"| {t(locale, 'gate')} | {t(locale, 'gate_type')} "
                f"| {t(locale, 'observed')} | {t(locale, 'threshold')} "
                f"| {t(locale, 'status')} | {t(locale, 'detail')} |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for gate in verdict.gates:
            gate_type = t(locale, "binding") if gate.binding else t(locale, "informational")
            lines.append(
                f"| {gate.label} | {gate_type} "
                f"| {_format_gate_value(gate.observed_value, gate.unit, locale)} "
                f"| {_format_gate_value(gate.threshold_value, gate.unit, locale)} "
                f"| {_status_label(gate.status, locale)} | {gate.detail} |"
            )
        if not verdict.passed or verdict.failure_diagnosis != "none" or verdict.routing_guidance:
            lines.append("")
            lines.append(
                f"- **{t(locale, 'failure_diagnosis')}:** "
                f"{_failure_diagnosis_label(verdict.failure_diagnosis, locale)}"
            )
            if verdict.routing_guidance:
                lines.append(f"- **{t(locale, 'routing_guidance')}:**")
                for guidance in verdict.routing_guidance:
                    lines.append(f"  - {guidance}")

    if goodness_of_fit.mds_triage is not None:
        mds = goodness_of_fit.mds_triage
        mds_conf_str = _format_confidence_pct(mds.confidence_level, locale)
        lines.extend(
            [
                "",
                f"## {t(locale, 'mds_triage_heading')}",
                "",
                f"| {t(locale, 'metric')} | {t(locale, 'value')} |",
                "| :--- | :--- |",
                f"| {t(locale, 'mds_floor_pct')} | {_format_pct(mds.mds_pct, locale)} |",
            ]
        )
        if mds.mds_mwh_per_year is not None:
            lines.append(
                f"| {t(locale, 'mds_floor_mwh')} | "
                f"{format_metric_number(mds.mds_mwh_per_year, locale)} "
                f"{t(locale, 'mwh_per_year')} |"
            )
        lines.append(
            f"| {t(locale, 'fsu_ceiling')} | "
            f"{_format_pct(mds.fsu_ceiling_pct, locale)} "
            f"({mds_conf_str} {t(locale, 'confidence')}) |"
        )
        if mds.cv_rmse_autocorr_pct is not None:
            lines.append(
                f"| {t(locale, 'cv_rmse_autocorr')} | "
                f"{_format_pct(mds.cv_rmse_autocorr_pct, locale)} |"
            )
        lines.append(
            f"| {t(locale, 'n_prime_effective')} | "
            f"{format_metric_number(mds.n_prime_effective, locale)} / "
            f"{format_metric_number(mds.n_baseline, locale)} |"
        )
        if mds.target_savings_pct is not None:
            lines.append(
                f"| {t(locale, 'target_savings')} | "
                f"{_format_pct(mds.target_savings_pct, locale)} |"
            )
        if mds.clears_mds is not None:
            lines.append(
                f"| {t(locale, 'clears_mds')} | "
                f"{t(locale, 'pass') if mds.clears_mds else t(locale, 'fail')} |"
            )
        if mds.program_cliff_pct is not None:
            lines.append(
                f"| {t(locale, 'program_cliff')} | "
                f"{_format_pct(mds.program_cliff_pct, locale)} |"
            )
        if mds.clears_program_cliff is not None:
            lines.append(
                f"| {t(locale, 'clears_program_cliff')} | "
                f"{t(locale, 'pass') if mds.clears_program_cliff else t(locale, 'fail')} |"
            )
        if mds.upgrade_to_daily_mds_pct is not None:
            upg_str = _format_pct(mds.upgrade_to_daily_mds_pct, locale)
            if mds.upgrade_assumed_rho is not None:
                upg_str += (
                    f" ({t(locale, 'assumed_rho')} = "
                    f"{format_metric_number(mds.upgrade_assumed_rho, locale)})"
                )
            lines.append(f"| {t(locale, 'granularity_upgrade')} | {upg_str} |")
        if mds.daily_aggregated_cv_rmse_pct is not None:
            lines.append(
                f"| {t(locale, 'daily_aggregated_cv_rmse')} | "
                f"{_format_pct(mds.daily_aggregated_cv_rmse_pct, locale)} |"
            )
        if mds.daily_aggregated_mds_pct is not None:
            lines.append(
                f"| {t(locale, 'daily_aggregated_mds')} | "
                f"{_format_pct(mds.daily_aggregated_mds_pct, locale)} |"
            )
        if mds.hourly_autocorr_caveat is not None:
            lines.extend(
                [
                    "",
                    f"- **{t(locale, 'hourly_autocorr_caveat_label')}:** "
                    f"{mds.hourly_autocorr_caveat}",
                ]
            )

    if effective_sb is not None:
        sb_status = (
            t(locale, "slope_break_detected")
            if effective_sb.detected
            else t(locale, "slope_break_not_detected")
        )
        lines.extend(
            [
                "",
                f"## {t(locale, 'slope_break_heading')}",
                "",
                f"- **{t(locale, 'status')}:** {sb_status}",
                f"- **{t(locale, 'threshold_temp')}:** "
                f"{format_metric_number(effective_sb.threshold_temp_c, locale)} °C",
                f"- **{t(locale, 'cold_obs_count')}:** "
                f"{format_metric_number(effective_sb.cold_observation_count, locale)}",
            ]
        )
        if effective_sb.warm_slope_kwh_per_c is not None:
            lines.append(
                f"- **{t(locale, 'warm_slope')}:** "
                f"{format_metric_number(effective_sb.warm_slope_kwh_per_c, locale)} kWh/°C"
            )
        if effective_sb.cold_slope_kwh_per_c is not None:
            lines.append(
                f"- **{t(locale, 'cold_slope')}:** "
                f"{format_metric_number(effective_sb.cold_slope_kwh_per_c, locale)} kWh/°C"
            )
        if effective_sb.slope_ratio is not None:
            lines.append(
                f"- **{t(locale, 'slope_ratio')}:** "
                f"{format_metric_number(effective_sb.slope_ratio, locale)}"
            )
        if effective_sb.breakpoint_temp_c is not None:
            lines.append(
                f"- **{t(locale, 'breakpoint_temp')}:** "
                f"{format_metric_number(effective_sb.breakpoint_temp_c, locale)} °C"
            )
        lines.append(f"- **Note:** {effective_sb.diagnostic_note}")

    if charts:
        heading = (
            f"## {t(locale, 'charts_multi')}"
            if len(charts) > 1 or any(c.chart_type != "actual_vs_counterfactual" for c in charts)
            else f"## {t(locale, 'charts_single')}"
        )
        lines.extend(["", heading, ""])
        for chart in charts:
            lines.append(f"![{chart.caption}]({chart.file_path})")
            lines.append("")

    if audit_comparison is not None:
        pre_ws = audit_comparison.pre_weather_summary
        post_ws = audit_comparison.post_weather_summary
        wc = audit_comparison.weather_comparison

        def _fmt_opt(val: float | None, suffix: str = "") -> str:
            if val is None:
                return "N/A"
            return f"{format_metric_number(val, locale)}{suffix}"

        lines.extend(
            [
                f"## {t(locale, 'weather_comparison_heading')}",
                "",
                f"- **{t(locale, 'reporting_span')}:** "
                f"{format_metric_number(audit_comparison.reporting_span_days, locale)} "
                f"{t(locale, 'days')}",
            ]
        )
        if audit_comparison.is_partial_reporting_period and audit_comparison.partial_reporting_note:
            lines.append(
                f"- **{t(locale, 'partial_period_notice')}:** "
                f"{audit_comparison.partial_reporting_note}"
            )
        lines.extend(
            [
                "",
                f"| {t(locale, 'metric')} | {t(locale, 'period_pre')} "
                f"| {t(locale, 'period_post')} | {t(locale, 'delta_post_minus_pre')} |",
                "| :--- | :--- | :--- | :--- |",
                f"| {t(locale, 'mean_temp')} "
                f"| {_fmt_opt(pre_ws.mean_temp_c)} "
                f"| {_fmt_opt(post_ws.mean_temp_c)} "
                f"| {_fmt_opt(wc.mean_temp_delta_c)} |",
                f"| {t(locale, 'hdd_18')} "
                f"| {_fmt_opt(pre_ws.hdd_18c)} "
                f"| {_fmt_opt(post_ws.hdd_18c)} "
                f"| {_fmt_opt(wc.hdd_18c_delta)} |",
                f"| {t(locale, 'cdd_18')} "
                f"| {_fmt_opt(pre_ws.cdd_18c)} "
                f"| {_fmt_opt(post_ws.cdd_18c)} "
                f"| {_fmt_opt(wc.cdd_18c_delta)} |",
                f"| {t(locale, 'coverage_pct')} "
                f"| {_format_pct(pre_ws.coverage_pct, locale)} "
                f"| {_format_pct(post_ws.coverage_pct, locale)} | — |",
                "",
                f"- **Note:** {t(locale, 'weather_delta_note')}",
                "",
            ]
        )
        if locale == "en":
            lines.extend([f"- **Summary:** {wc.summary_note}", ""])

    lines.extend(
        [
            f"## {t(locale, 'period_comparison')}",
            "",
            f"| {t(locale, 'period')} | {t(locale, 'counterfactual')} ({unit}) "
            f"| {t(locale, 'actual')} ({unit}) | {t(locale, 'avoided_energy')} ({unit}) "
            f"| {t(locale, 'avg_temp')} |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for row in savings.monthly_comparison:
        temp_str = (
            format_metric_number(row.avg_temperature_c, locale)
            if row.avg_temperature_c is not None
            else "N/A"
        )
        lines.append(
            f"| {row.period_start.strftime('%Y-%m')} "
            f"| {format_metric_number(row.counterfactual_kwh, locale)} "
            f"| {format_metric_number(row.actual_kwh, locale)} "
            f"| {format_metric_number(row.avoided_kwh, locale)} "
            f"| {temp_str} |"
        )

    if compliance_checklist:
        lines.extend(
            [
                "",
                f"## {t(locale, 'compliance_heading')}",
                "",
                f"| {t(locale, 'standard')} | {t(locale, 'req_id')} "
                f"| {t(locale, 'requirement')} | {t(locale, 'status')} "
                f"| {t(locale, 'evidence')} |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for item in compliance_checklist:
            lines.append(
                f"| {item.standard} | {item.requirement_id} | {item.requirement_label} "
                f"| {_status_label(item.status, locale)} | {item.evidence} |"
            )

    if nre_result is not None:
        lines.extend(
            [
                "",
                f"## {t(locale, 'nre_heading')}",
                "",
                f"- **{t(locale, 'nre_method')}:** {nre_result.method} "
                f"({t(locale, 'nre_penalty').lower()}: "
                f"{format_metric_number(nre_result.penalty_value, locale)}, "
                f"{t(locale, 'nre_min_segment').lower()}: "
                f"{format_metric_number(nre_result.min_segment_size, locale)}, "
                f"{t(locale, 'observations').lower()}: "
                f"{format_metric_number(nre_result.n_observations, locale)})",
                f"- **{t(locale, 'nre_detected_count')}:** "
                f"{format_metric_number(len(nre_result.change_points), locale)}",
                f"- **{t(locale, 'nre_summary')}:** {nre_result.diagnostic_summary}",
                f"- **Note:** {t(locale, 'nre_audit_note')}",
            ]
        )
        if nre_result.filtered_nre_summary is not None:
            fnre = nre_result.filtered_nre_summary
            lines.extend(
                [
                    f"- **{t(locale, 'nre_filter_method')}:** {fnre.filter_method} "
                    f"({t(locale, 'nre_raw_pelt_breaks')}: "
                    f"{format_metric_number(fnre.raw_pelt_break_count, locale)}, "
                    f"{t(locale, 'nre_filtered_breaks')}: "
                    f"{format_metric_number(fnre.filtered_break_count, locale)}, "
                    f"{t(locale, 'nre_suppressed_breaks')}: "
                    f"{format_metric_number(fnre.suppressed_break_count, locale)})",
                    f"- **{t(locale, 'nre_rule1_params')}:** "
                    f"{t(locale, 'nre_slope_threshold')} >= "
                    f"{format_metric_number(fnre.slope_threshold, locale)}, "
                    f"{t(locale, 'nre_min_segment_days')} >= "
                    f"{format_metric_number(fnre.min_segment_days, locale)}, "
                    f"{t(locale, 'nre_proximity_k')} = "
                    f"{format_metric_number(fnre.proximity_k, locale)}",
                ]
            )
        if nre_result.change_points:
            lines.extend(
                [
                    "",
                    f"| {t(locale, 'change_date')} | {t(locale, 'segment')} "
                    f"| {t(locale, 'pre_mean')} | {t(locale, 'post_mean')} "
                    f"| {t(locale, 'shift')} | {t(locale, 'z_score')} "
                    f"| {t(locale, 'severity')} | {t(locale, 'explanation')} |",
                    "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for cp in nre_result.change_points:
                lines.append(
                    f"| {cp.change_date.isoformat()} "
                    f"| {cp.segment_start.isoformat()} {t(locale, 'to')} "
                    f"{cp.segment_end.isoformat()} "
                    f"| {format_metric_number(cp.pre_mean_residual, locale)} "
                    f"| {format_metric_number(cp.post_mean_residual, locale)} "
                    f"| {format_metric_number(cp.mean_shift, locale)} "
                    f"| {format_metric_number(cp.z_score, locale)} "
                    f"| {cp.severity} "
                    f"| {cp.explanation} |"
                )

    if effective_nra:
        lines.extend(
            [
                "",
                f"## {t(locale, 'manual_nra_heading')}",
                "",
                f"- **Note:** {t(locale, 'manual_nra_note')}",
                "",
                f"| {t(locale, 'entry_id')} | {t(locale, 'event_date')} "
                f"| {t(locale, 'end_date')} | {t(locale, 'category')} "
                f"| {t(locale, 'description')} | {t(locale, 'reported_by')} "
                f"| {t(locale, 'impact_note')} |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for entry in effective_nra:
            lines.append(
                f"| {entry.entry_id} | {entry.event_date.isoformat()} "
                f"| {entry.end_date.isoformat() if entry.end_date else '—'} "
                f"| {entry.category} | {entry.description} "
                f"| {entry.reported_by or '—'} "
                f"| {entry.estimated_impact_note or '—'} |"
            )

    if static_factor_checklist is not None:
        sfc = static_factor_checklist
        sfc_badge = (
            t(locale, "static_factor_risk_detected")
            if sfc.disqualifier_risk_detected
            else t(locale, "static_factor_no_risk")
        )
        lines.extend(
            [
                "",
                f"## {t(locale, 'static_factor_heading')} ({sfc_badge})",
                "",
                f"- **{t(locale, 'static_factor_checklist_id')}:** {sfc.checklist_id}",
                f"- **{t(locale, 'program_profile')}:** {sfc.program_profile}",
                f"- **{t(locale, 'static_factor_recorded_at')}:** {sfc.recorded_at.isoformat()}",
                f"- **{t(locale, 'status')}:** {sfc_badge}",
                "",
                f"| {t(locale, 'static_factor_dimension')} | {t(locale, 'status')} "
                f"| {t(locale, 'static_factor_notes')} |",
                "| :--- | :--- | :--- |",
            ]
        )
        for dim_label, raw_status, notes_str in _static_factor_rows(sfc, locale):
            lines.append(
                f"| {dim_label} | {_static_factor_status_label(raw_status, locale)} | {notes_str} |"
            )
        if sfc.summary_note is not None:
            lines.append("")
            lines.append(f"- **{t(locale, 'static_factor_summary')}:** {sfc.summary_note}")

    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        lines.extend(
            [
                "",
                f"- **{t(locale, 'emission_attribution')}:** {ef.attribution}",
            ]
        )

    sufficiency = meter_profile.sufficiency
    lines.extend(
        [
            "",
            f"## {t(locale, 'data_quality_heading')}",
            "",
            f"- **{t(locale, 'source_file')}:** {meter_profile.file_path}",
            f"- **{t(locale, 'meter_span')}:** {meter_profile.date_start.isoformat()} "
            f"{t(locale, 'to')} {meter_profile.date_end.isoformat()}",
            f"- **{t(locale, 'total_intervals')}:** "
            f"{format_metric_number(meter_profile.total_intervals, locale)}",
            f"- **{t(locale, 'missing_intervals')}:** "
            f"{format_metric_number(meter_profile.missing_interval_count, locale)} "
            f"({_format_pct(sufficiency.missing_interval_pct, locale)})",
            f"- **{t(locale, 'flagged_outliers')}:** "
            f"{format_metric_number(len(meter_profile.outlier_timestamps), locale)}",
            f"- **{t(locale, 'data_sufficiency')}:** {sufficiency.status.value.upper()} "
            f"({format_metric_number(sufficiency.observed_days, locale)} "
            f"{t(locale, 'observed_days')} / "
            f"{format_metric_number(sufficiency.min_required_days, locale)} "
            f"{t(locale, 'required_days')})",
        ]
    )

    if sufficiency.reasons:
        lines.append(f"- **{t(locale, 'sufficiency_notes')}:**")
        for reason in sufficiency.reasons:
            lines.append(f"  - {reason}")

    if meter_profile.audit_trail:
        lines.append(f"- **{t(locale, 'ingestion_transforms')}:**")
        for rec in meter_profile.audit_trail:
            lines.append(
                f"  - {rec.step}: {rec.description} "
                f"({t(locale, 'affected_rows')}: "
                f"{format_metric_number(rec.affected_rows, locale)})"
            )
    else:
        lines.append(f"- **{t(locale, 'ingestion_transforms')}:** {t(locale, 'none_recorded')}")

    lines.append("")
    return "\n".join(lines)


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _chart_img_src(chart: ChartArtifact, embed_charts: bool) -> str:
    if embed_charts:
        chart_path = Path(chart.file_path)
        if chart_path.is_file():
            encoded = base64.b64encode(chart_path.read_bytes()).decode("ascii")
            return f"data:{chart.mime_type};base64,{encoded}"
    return chart.file_path


def render_html_report(
    report_id: str,
    site_id: str,
    generated_at: datetime,
    meter_profile: MeterProfile,
    goodness_of_fit: GoodnessOfFitResult,
    savings: SavingsResult,
    charts: Sequence[ChartArtifact] = (),
    *,
    embed_charts: bool = True,
    nre_result: NreDetectionResult | None = None,
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    dual_fuel_summary: DualFuelAccountResult | None = None,
    manual_nra_entries: Sequence[ManualNraEntry] = (),
    slope_break_diagnostic: SlopeBreakDiagnostic | None = None,
    compliance_checklist: Sequence[ComplianceChecklistItem] = (),
    static_factor_checklist: StaticFactorChecklist | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
) -> str:
    """Render a self-contained, XSS-safe, print-ready EN/FR HTML5 executive M&V report."""
    esc = _esc
    unit = savings.unit.value
    accent = validate_accent_color(branding.accent_color_hex if branding is not None else None)
    logo_uri = build_logo_data_uri(branding)
    confidence_str = _format_confidence_pct(savings.confidence_level, locale)
    g14_pass = goodness_of_fit.passes_ashrae_g14
    g14_label = (
        f"{t(locale, 'ashrae_g14_short')} {t(locale, 'pass')}"
        if g14_pass
        else f"{t(locale, 'ashrae_g14_short')} {t(locale, 'fail')}"
    )
    g14_cls = "pill-pass" if g14_pass else "pill-fail"
    sig_label = (
        t(locale, "sig_badge_yes")
        if savings.statistically_significant
        else t(locale, "sig_badge_no")
    )
    sig_cls = "pill-pass" if savings.statistically_significant else "pill-warn"
    effective_sb = (
        slope_break_diagnostic
        if slope_break_diagnostic is not None
        else savings.slope_break_diagnostic
    )
    effective_nra = tuple(manual_nra_entries) if manual_nra_entries else savings.manual_nra_entries

    summary_items = "".join(
        f"<li>{esc(bullet)}</li>"
        for bullet in _executive_bullets(goodness_of_fit, savings, locale=locale)
    )

    branding_html = ""
    if branding is not None:
        logo_tag = (
            f'<img src="{esc(logo_uri)}" alt="{esc(branding.firm_name)}" class="brand-logo" />'
            if logo_uri is not None
            else ""
        )
        auditor_txt = ""
        if branding.auditor_name:
            auditor_txt = f" | {esc(t(locale, 'auditor'))}: {esc(branding.auditor_name)}"
            if branding.auditor_contact:
                auditor_txt += f" ({esc(branding.auditor_contact)})"
        branding_html = (
            '<div class="brand-bar">'
            f"{logo_tag}"
            f'<span class="brand-name">{esc(branding.firm_name)}</span>'
            f'<span class="meta">{auditor_txt}</span>'
            "</div>"
        )

    kpi_cards = [
        (
            t(locale, "kpi_avoided"),
            f"{format_metric_number(savings.avoided_kwh, locale)} {unit}",
            f"{_format_pct(savings.savings_pct, locale)} {t(locale, 'kpi_vs_baseline')}",
        ),
        (
            t(locale, "kpi_uncertainty"),
            f"±{_format_pct(savings.uncertainty_pct, locale)}",
            f"{confidence_str} {t(locale, 'confidence')}",
        ),
        (
            t(locale, "kpi_cv_rmse"),
            _format_pct(goodness_of_fit.cv_rmse, locale),
            f"{t(locale, 'kpi_limit')} <= "
            f"{_format_pct(goodness_of_fit.thresholds.max_cv_rmse, locale)}",
        ),
    ]
    if savings.cost_saved is not None:
        if savings.tariff_id is not None:
            rate_sub = f"{t(locale, 'tariff_id')} {savings.tariff_id}"
        elif savings.rate_per_kwh is not None:
            rate_sub = _format_rate(savings.rate_per_kwh, unit, locale)
        else:
            rate_sub = t(locale, "cost_saved")
        kpi_cards.append(
            (t(locale, "kpi_cost_saved"), format_currency(savings.cost_saved, locale), rate_sub)
        )
    elif savings.co2_saved_kg is not None:
        factor_sub = (
            f"{format_metric_number(savings.co2_factor_kg_per_kwh, locale)} kg CO2/{unit}"
            if savings.co2_factor_kg_per_kwh is not None
            else t(locale, "co2_avoided")
        )
        kpi_cards.append(
            (
                t(locale, "kpi_co2_avoided"),
                f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2",
                factor_sub,
            )
        )
    else:
        kpi_cards.append(
            (
                t(locale, "kpi_counterfactual"),
                f"{format_metric_number(savings.counterfactual_kwh, locale)} {unit}",
                f"{t(locale, 'actual')}: {format_metric_number(savings.actual_kwh, locale)} {unit}",
            )
        )

    kpi_html = "".join(
        f'<div class="kpi-card">'
        f'<div class="kpi-label">{esc(label)}</div>'
        f'<div class="kpi-value">{esc(value)}</div>'
        f'<div class="kpi-sub">{esc(sub)}</div>'
        f"</div>"
        for label, value, sub in kpi_cards
    )

    savings_rows = [
        (
            t(locale, "counterfactual"),
            f"{format_metric_number(savings.counterfactual_kwh, locale)} {unit}",
        ),
        (t(locale, "actual"), f"{format_metric_number(savings.actual_kwh, locale)} {unit}"),
        (
            t(locale, "avoided_energy"),
            f"{format_metric_number(savings.avoided_kwh, locale)} {unit}",
        ),
        (t(locale, "relative_savings"), _format_pct(savings.savings_pct, locale)),
        (
            f"{t(locale, 'uncertainty')} ({confidence_str} {t(locale, 'confidence')})",
            f"±{_format_pct(savings.uncertainty_pct, locale)}",
        ),
        (
            t(locale, "statistically_significant"),
            t(locale, "yes") if savings.statistically_significant else t(locale, "no"),
        ),
    ]
    if savings.tariff_id is not None:
        savings_rows.append((t(locale, "tariff_id"), savings.tariff_id))
    if savings.rate_per_kwh is not None:
        savings_rows.append(
            (t(locale, "energy_rate"), _format_rate(savings.rate_per_kwh, unit, locale))
        )
    if savings.energy_cost_saved is not None:
        savings_rows.append(
            (t(locale, "energy_cost_saved"), format_currency(savings.energy_cost_saved, locale))
        )
    if savings.demand_cost_saved is not None:
        savings_rows.append(
            (t(locale, "demand_cost_saved"), format_currency(savings.demand_cost_saved, locale))
        )
    if savings.carbon_levy_saved is not None:
        savings_rows.append(
            (t(locale, "carbon_levy_saved"), format_currency(savings.carbon_levy_saved, locale))
        )
    if savings.cost_saved is not None:
        cost_lbl = t(locale, "cost_saved")
        if savings.currency is not None:
            cost_lbl = f"{cost_lbl} ({savings.currency})"
        savings_rows.append((cost_lbl, format_currency(savings.cost_saved, locale)))
    if savings.co2_factor_kg_per_kwh is not None:
        savings_rows.append(
            (
                t(locale, "co2_factor"),
                f"{format_metric_number(savings.co2_factor_kg_per_kwh, locale)} kg CO2/{unit}",
            )
        )
    if savings.emission_factor_metadata is not None:
        ef = savings.emission_factor_metadata
        savings_rows.append(
            (
                t(locale, "emission_provenance"),
                f"{ef.source} {ef.edition} ({ef.region_code}, {ef.effective_year}): "
                f"{format_metric_number(ef.kg_co2e_per_kwh, locale)} kg CO2e/{unit}",
            )
        )
    if savings.co2_saved_kg is not None:
        savings_rows.append(
            (
                t(locale, "co2_avoided"),
                f"{format_metric_number(savings.co2_saved_kg, locale)} kg CO2",
            )
        )
    savings_rows_html = "".join(
        f'<tr><td>{esc(label)}</td><td class="num">{esc(val)}</td></tr>'
        for label, val in savings_rows
    )

    dual_fuel_html = ""
    if dual_fuel_summary is not None:
        df = dual_fuel_summary
        curr = df.currency
        elec = df.electricity_savings
        gas = df.gas_savings
        e_cf = format_metric_number(elec.counterfactual_kwh, locale)
        e_act = format_metric_number(elec.actual_kwh, locale)
        e_av = format_metric_number(elec.avoided_kwh, locale)
        e_pct = _format_pct(elec.savings_pct, locale)
        e_cost = format_currency(elec.cost_saved, locale) if elec.cost_saved is not None else "N/A"
        e_co2 = (
            f"{format_metric_number(elec.co2_saved_kg, locale)} kg CO2e"
            if elec.co2_saved_kg is not None
            else "N/A"
        )
        g_cf = format_metric_number(gas.counterfactual_kwh, locale)
        g_act = format_metric_number(gas.actual_kwh, locale)
        g_av = format_metric_number(gas.avoided_kwh, locale)
        g_pct = _format_pct(gas.savings_pct, locale)
        g_cost = format_currency(gas.cost_saved, locale) if gas.cost_saved is not None else "N/A"
        g_co2 = (
            f"{format_metric_number(gas.co2_saved_kg, locale)} kg CO2e"
            if gas.co2_saved_kg is not None
            else "N/A"
        )
        n_cf = format_metric_number(df.net_counterfactual_kwh, locale)
        n_act = format_metric_number(df.net_actual_kwh, locale)
        n_av = format_metric_number(df.net_avoided_kwh, locale)
        n_pct = _format_pct(df.net_savings_pct, locale)
        n_cost = (
            format_currency(df.net_cost_saved, locale) if df.net_cost_saved is not None else "N/A"
        )
        n_co2 = (
            f"{format_metric_number(df.net_co2_saved_kg, locale)} kg CO2e"
            if df.net_co2_saved_kg is not None
            else "N/A"
        )
        dual_fuel_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'dual_fuel_heading'))}</h2>"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'fuel_stream'))}</th>"
            f'<th class="num">{esc(t(locale, "counterfactual"))} (kWh)</th>'
            f'<th class="num">{esc(t(locale, "actual"))} (kWh)</th>'
            f'<th class="num">{esc(t(locale, "avoided_energy"))} (kWh)</th>'
            f'<th class="num">{esc(t(locale, "relative_savings"))}</th>'
            f'<th class="num">{esc(t(locale, "cost_saved"))} ({esc(curr)})</th>'
            f'<th class="num">{esc(t(locale, "co2_avoided"))} (kg CO2e)</th>'
            "</tr></thead><tbody>"
            "<tr>"
            f"<td>{esc(t(locale, 'electricity'))}</td>"
            f'<td class="num">{esc(e_cf)} kWh</td>'
            f'<td class="num">{esc(e_act)} kWh</td>'
            f'<td class="num">{esc(e_av)} kWh</td>'
            f'<td class="num">{esc(e_pct)}</td>'
            f'<td class="num">{esc(e_cost)}</td>'
            f'<td class="num">{esc(e_co2)}</td>'
            "</tr><tr>"
            f"<td>{esc(t(locale, 'natural_gas'))}</td>"
            f'<td class="num">{esc(g_cf)} kWh</td>'
            f'<td class="num">{esc(g_act)} kWh</td>'
            f'<td class="num">{esc(g_av)} kWh</td>'
            f'<td class="num">{esc(g_pct)}</td>'
            f'<td class="num">{esc(g_cost)}</td>'
            f'<td class="num">{esc(g_co2)}</td>'
            '</tr><tr class="total-row">'
            f"<td><strong>{esc(t(locale, 'net_site_total'))}</strong></td>"
            f'<td class="num"><strong>{esc(n_cf)} kWh</strong></td>'
            f'<td class="num"><strong>{esc(n_act)} kWh</strong></td>'
            f'<td class="num"><strong>{esc(n_av)} kWh</strong></td>'
            f'<td class="num"><strong>{esc(n_pct)}</strong></td>'
            f'<td class="num"><strong>{esc(n_cost)}</strong></td>'
            f'<td class="num"><strong>{esc(n_co2)}</strong></td>'
            "</tr></tbody></table></section>"
        )

    min_r2_text = (
        f">= {format_metric_number(goodness_of_fit.thresholds.min_r_squared, locale)}"
        if goodness_of_fit.thresholds.min_r_squared is not None
        else t(locale, "informational")
    )
    fit_rows_html = "".join(
        [
            f"<tr><td>CV(RMSE)</td>"
            f'<td class="num">{esc(_format_pct(goodness_of_fit.cv_rmse, locale))}</td>'
            f'<td class="num">&lt;= '
            f"{esc(_format_pct(goodness_of_fit.thresholds.max_cv_rmse, locale))}</td></tr>",
            f"<tr><td>NMBE</td>"
            f'<td class="num">{esc(_format_pct(goodness_of_fit.nmbe, locale))}</td>'
            f'<td class="num">abs &lt;= '
            f"{esc(_format_pct(goodness_of_fit.thresholds.max_abs_nmbe, locale))}</td></tr>",
            f"<tr><td>R²</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.r_squared, locale))}</td>'
            f'<td class="num">{esc(min_r2_text)}</td></tr>',
            f"<tr><td>{esc(t(locale, 'observations'))}</td>"
            f'<td class="num">{esc(format_metric_number(goodness_of_fit.n_observations, locale))}'
            f"</td>"
            f'<td class="num">{esc(goodness_of_fit.granularity.value)}</td></tr>',
        ]
    )

    flags_html = ""
    if goodness_of_fit.diagnostic_flags:
        flag_items = "".join(f"<li>{esc(flag)}</li>" for flag in goodness_of_fit.diagnostic_flags)
        flags_html = (
            f'<div class="callout"><strong>{esc(t(locale, "diagnostic_flags"))}</strong>'
            f"<ul>{flag_items}</ul></div>"
        )

    program_verdict_html = ""
    if goodness_of_fit.program_verdict is not None:
        verdict = goodness_of_fit.program_verdict
        v_badge = t(locale, "pass") if verdict.passed else t(locale, "fail")
        v_cls = "pill-pass" if verdict.passed else "pill-fail"
        gate_rows = []
        for gate in verdict.gates:
            g_type = t(locale, "binding") if gate.binding else t(locale, "informational")
            g_cls = (
                "pill-pass"
                if gate.status == "pass"
                else ("pill-fail" if gate.status == "fail" else "pill-warn")
            )
            gate_rows.append(
                "<tr>"
                f"<td>{esc(gate.label)}</td>"
                f"<td>{esc(g_type)}</td>"
                f'<td class="num">'
                f"{esc(_format_gate_value(gate.observed_value, gate.unit, locale))}</td>"
                f'<td class="num">'
                f"{esc(_format_gate_value(gate.threshold_value, gate.unit, locale))}</td>"
                f'<td><span class="pill {g_cls}">'
                f"{esc(_status_label(gate.status, locale))}</span></td>"
                f"<td>{esc(gate.detail)}</td>"
                "</tr>"
            )
        diag_html = ""
        if not verdict.passed or verdict.failure_diagnosis != "none" or verdict.routing_guidance:
            guidance_items = "".join(f"<li>{esc(g)}</li>" for g in verdict.routing_guidance)
            guidance_ul = (
                f"<div><strong>{esc(t(locale, 'routing_guidance'))}:</strong>"
                f"<ul>{guidance_items}</ul></div>"
                if guidance_items
                else ""
            )
            diag_html = (
                '<div class="callout">'
                f"<strong>{esc(t(locale, 'failure_diagnosis'))}:</strong> "
                f"{esc(_failure_diagnosis_label(verdict.failure_diagnosis, locale))}"
                f"{guidance_ul}</div>"
            )
        program_verdict_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'program_compliance_heading'))} "
            f'<span class="pill {v_cls}">{esc(v_badge)}</span></h2>'
            f'<p class="meta">{esc(t(locale, "program_profile"))}: '
            f"<strong>{esc(verdict.profile_name)}</strong> ({esc(verdict.profile_id)}) | "
            f"{esc(t(locale, 'vintage'))}: {esc(verdict.vintage)}</p>"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'gate'))}</th>"
            f"<th>{esc(t(locale, 'gate_type'))}</th>"
            f'<th class="num">{esc(t(locale, "observed"))}</th>'
            f'<th class="num">{esc(t(locale, "threshold"))}</th>'
            f"<th>{esc(t(locale, 'status'))}</th>"
            f"<th>{esc(t(locale, 'detail'))}</th>"
            "</tr></thead><tbody>"
            + "".join(gate_rows)
            + "</tbody></table>"
            f"{diag_html}</section>"
        )

    mds_triage_html = ""
    if goodness_of_fit.mds_triage is not None:
        mds = goodness_of_fit.mds_triage
        mds_conf_str = _format_confidence_pct(mds.confidence_level, locale)
        mds_rows: list[tuple[str, str]] = [
            (t(locale, "mds_floor_pct"), _format_pct(mds.mds_pct, locale)),
        ]
        if mds.mds_mwh_per_year is not None:
            mds_rows.append(
                (
                    t(locale, "mds_floor_mwh"),
                    f"{format_metric_number(mds.mds_mwh_per_year, locale)} "
                    f"{t(locale, 'mwh_per_year')}",
                )
            )
        mds_rows.append(
            (
                t(locale, "fsu_ceiling"),
                f"{_format_pct(mds.fsu_ceiling_pct, locale)} "
                f"({mds_conf_str} {t(locale, 'confidence')})",
            )
        )
        if mds.cv_rmse_autocorr_pct is not None:
            mds_rows.append(
                (t(locale, "cv_rmse_autocorr"), _format_pct(mds.cv_rmse_autocorr_pct, locale))
            )
        mds_rows.append(
            (
                t(locale, "n_prime_effective"),
                f"{format_metric_number(mds.n_prime_effective, locale)} / "
                f"{format_metric_number(mds.n_baseline, locale)}",
            )
        )
        if mds.target_savings_pct is not None:
            mds_rows.append(
                (t(locale, "target_savings"), _format_pct(mds.target_savings_pct, locale))
            )
        if mds.clears_mds is not None:
            mds_rows.append(
                (
                    t(locale, "clears_mds"),
                    t(locale, "pass") if mds.clears_mds else t(locale, "fail"),
                )
            )
        if mds.program_cliff_pct is not None:
            mds_rows.append(
                (t(locale, "program_cliff"), _format_pct(mds.program_cliff_pct, locale))
            )
        if mds.clears_program_cliff is not None:
            mds_rows.append(
                (
                    t(locale, "clears_program_cliff"),
                    t(locale, "pass") if mds.clears_program_cliff else t(locale, "fail"),
                )
            )
        if mds.upgrade_to_daily_mds_pct is not None:
            upg_str = _format_pct(mds.upgrade_to_daily_mds_pct, locale)
            if mds.upgrade_assumed_rho is not None:
                upg_str += (
                    f" ({t(locale, 'assumed_rho')} = "
                    f"{format_metric_number(mds.upgrade_assumed_rho, locale)})"
                )
            mds_rows.append((t(locale, "granularity_upgrade"), upg_str))
        if mds.daily_aggregated_cv_rmse_pct is not None:
            mds_rows.append(
                (
                    t(locale, "daily_aggregated_cv_rmse"),
                    _format_pct(mds.daily_aggregated_cv_rmse_pct, locale),
                )
            )
        if mds.daily_aggregated_mds_pct is not None:
            mds_rows.append(
                (
                    t(locale, "daily_aggregated_mds"),
                    _format_pct(mds.daily_aggregated_mds_pct, locale),
                )
            )
        mds_rows_html = "".join(
            f'<tr><td>{esc(lbl)}</td><td class="num">{esc(val)}</td></tr>'
            for lbl, val in mds_rows
        )
        caveat_html = ""
        if mds.hourly_autocorr_caveat is not None:
            caveat_html = (
                '<div class="callout">'
                f"<strong>{esc(t(locale, 'hourly_autocorr_caveat_label'))}:</strong> "
                f"{esc(mds.hourly_autocorr_caveat)}</div>"
            )
        mds_triage_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'mds_triage_heading'))}</h2>"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'metric'))}</th>"
            f'<th class="num">{esc(t(locale, "value"))}</th>'
            "</tr></thead><tbody>"
            f"{mds_rows_html}</tbody></table>"
            f"{caveat_html}</section>"
        )

    slope_break_html = ""
    if effective_sb is not None:
        sb_cls = "callout" if effective_sb.detected else "callout-info"
        sb_status = (
            t(locale, "slope_break_detected")
            if effective_sb.detected
            else t(locale, "slope_break_not_detected")
        )
        sb_parts = [
            f"<strong>{esc(t(locale, 'slope_break_heading'))}:</strong> {esc(sb_status)}",
            f"{esc(t(locale, 'threshold_temp'))}: "
            f"{esc(format_metric_number(effective_sb.threshold_temp_c, locale))} °C",
            f"{esc(t(locale, 'cold_obs_count'))}: "
            f"{esc(format_metric_number(effective_sb.cold_observation_count, locale))}",
        ]
        if effective_sb.warm_slope_kwh_per_c is not None:
            sb_parts.append(
                f"{esc(t(locale, 'warm_slope'))}: "
                f"{esc(format_metric_number(effective_sb.warm_slope_kwh_per_c, locale))} kWh/°C"
            )
        if effective_sb.cold_slope_kwh_per_c is not None:
            sb_parts.append(
                f"{esc(t(locale, 'cold_slope'))}: "
                f"{esc(format_metric_number(effective_sb.cold_slope_kwh_per_c, locale))} kWh/°C"
            )
        if effective_sb.slope_ratio is not None:
            sb_parts.append(
                f"{esc(t(locale, 'slope_ratio'))}: "
                f"{esc(format_metric_number(effective_sb.slope_ratio, locale))}"
            )
        if effective_sb.breakpoint_temp_c is not None:
            sb_parts.append(
                f"{esc(t(locale, 'breakpoint_temp'))}: "
                f"{esc(format_metric_number(effective_sb.breakpoint_temp_c, locale))} °C"
            )
        slope_break_html = (
            f'<div class="{sb_cls}">'
            + " | ".join(sb_parts)
            + f"<br/><span>{esc(effective_sb.diagnostic_note)}</span></div>"
        )

    charts_html = ""
    if charts:
        chart_heading = (
            t(locale, "charts_multi")
            if len(charts) > 1 or any(c.chart_type != "actual_vs_counterfactual" for c in charts)
            else t(locale, "charts_single")
        )
        figures = []
        for chart in charts:
            src = _chart_img_src(chart, embed_charts=embed_charts)
            figures.append(
                f'<figure class="chart-figure">'
                f'<img src="{esc(src)}" alt="{esc(chart.caption)}" />'
                f"<figcaption>{esc(chart.caption)}</figcaption>"
                f"</figure>"
            )
        charts_html = (
            f'<section class="section"><h2>{esc(chart_heading)}</h2>'
            + "".join(figures)
            + "</section>"
        )

    weather_cmp_html = ""
    if audit_comparison is not None:
        pre_ws = audit_comparison.pre_weather_summary
        post_ws = audit_comparison.post_weather_summary
        wc = audit_comparison.weather_comparison

        def _esc_opt(val: float | None) -> str:
            if val is None:
                return "N/A"
            return esc(format_metric_number(val, locale))

        partial_callout = ""
        if audit_comparison.is_partial_reporting_period and audit_comparison.partial_reporting_note:
            partial_callout = (
                f'<div class="callout"><strong>{esc(t(locale, "partial_period_notice"))}:</strong> '
                f"{esc(audit_comparison.partial_reporting_note)}</div>"
            )
        summary_html = (
            f'<p class="meta">{esc(wc.summary_note)}</p>' if locale == "en" else ""
        )
        weather_cmp_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'weather_comparison_heading'))}</h2>"
            f'<p class="meta">{esc(t(locale, "reporting_span"))}: '
            f"{esc(format_metric_number(audit_comparison.reporting_span_days, locale))} "
            f"{esc(t(locale, 'days'))} — {esc(t(locale, 'weather_delta_note'))}</p>"
            f"{partial_callout}"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'metric'))}</th>"
            f'<th class="num">{esc(t(locale, "period_pre"))}</th>'
            f'<th class="num">{esc(t(locale, "period_post"))}</th>'
            f'<th class="num">{esc(t(locale, "delta_post_minus_pre"))}</th>'
            "</tr></thead><tbody>"
            f"<tr><td>{esc(t(locale, 'mean_temp'))}</td>"
            f'<td class="num">{_esc_opt(pre_ws.mean_temp_c)}</td>'
            f'<td class="num">{_esc_opt(post_ws.mean_temp_c)}</td>'
            f'<td class="num">{_esc_opt(wc.mean_temp_delta_c)}</td></tr>'
            f"<tr><td>{esc(t(locale, 'hdd_18'))}</td>"
            f'<td class="num">{_esc_opt(pre_ws.hdd_18c)}</td>'
            f'<td class="num">{_esc_opt(post_ws.hdd_18c)}</td>'
            f'<td class="num">{_esc_opt(wc.hdd_18c_delta)}</td></tr>'
            f"<tr><td>{esc(t(locale, 'cdd_18'))}</td>"
            f'<td class="num">{_esc_opt(pre_ws.cdd_18c)}</td>'
            f'<td class="num">{_esc_opt(post_ws.cdd_18c)}</td>'
            f'<td class="num">{_esc_opt(wc.cdd_18c_delta)}</td></tr>'
            f"<tr><td>{esc(t(locale, 'coverage_pct'))}</td>"
            f'<td class="num">{esc(_format_pct(pre_ws.coverage_pct, locale))}</td>'
            f'<td class="num">{esc(_format_pct(post_ws.coverage_pct, locale))}</td>'
            '<td class="num">—</td></tr>'
            "</tbody></table>"
            f"{summary_html}"
            "</section>"
        )

    monthly_rows_html = "".join(
        "<tr>"
        f"<td>{esc(row.period_start.strftime('%Y-%m'))}</td>"
        f'<td class="num">{esc(format_metric_number(row.counterfactual_kwh, locale))}</td>'
        f'<td class="num">{esc(format_metric_number(row.actual_kwh, locale))}</td>'
        f'<td class="num">{esc(format_metric_number(row.avoided_kwh, locale))}</td>'
        '<td class="num">'
        + (
            esc(format_metric_number(row.avg_temperature_c, locale))
            if row.avg_temperature_c is not None
            else "N/A"
        )
        + "</td></tr>"
        for row in savings.monthly_comparison
    )

    checklist_html = ""
    if compliance_checklist:
        cl_rows = []
        for item in compliance_checklist:
            pill_cls = (
                "pill-pass"
                if item.status == "pass"
                else ("pill-fail" if item.status == "fail" else "pill-warn")
            )
            cl_rows.append(
                "<tr>"
                f"<td>{esc(item.standard)}</td>"
                f"<td>{esc(item.requirement_id)}</td>"
                f"<td>{esc(item.requirement_label)}</td>"
                f'<td><span class="pill {pill_cls}">'
                f"{esc(_status_label(item.status, locale))}</span></td>"
                f"<td>{esc(item.evidence)}</td>"
                "</tr>"
            )
        checklist_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'compliance_heading'))}</h2>"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'standard'))}</th>"
            f"<th>{esc(t(locale, 'req_id'))}</th>"
            f"<th>{esc(t(locale, 'requirement'))}</th>"
            f"<th>{esc(t(locale, 'status'))}</th>"
            f"<th>{esc(t(locale, 'evidence'))}</th>"
            "</tr></thead><tbody>"
            + "".join(cl_rows)
            + "</tbody></table></section>"
        )

    nre_html = ""
    if nre_result is not None:
        cp_rows = ""
        if nre_result.change_points:
            row_parts = []
            for cp in nre_result.change_points:
                sev_cls = "pill-fail" if cp.severity == "high" else "pill-warn"
                row_parts.append(
                    "<tr>"
                    f"<td>{esc(cp.change_date.isoformat())}</td>"
                    f"<td>{esc(cp.segment_start.isoformat())} {esc(t(locale, 'to'))} "
                    f"{esc(cp.segment_end.isoformat())}</td>"
                    f'<td class="num">{esc(format_metric_number(cp.pre_mean_residual, locale))}'
                    f"</td>"
                    f'<td class="num">{esc(format_metric_number(cp.post_mean_residual, locale))}'
                    f"</td>"
                    f'<td class="num">{esc(format_metric_number(cp.mean_shift, locale))}</td>'
                    f'<td class="num">{esc(format_metric_number(cp.z_score, locale))}</td>'
                    f'<td><span class="pill {sev_cls}">{esc(cp.severity)}</span></td>'
                    f"<td>{esc(cp.explanation)}</td>"
                    "</tr>"
                )
            cp_rows = (
                "<table><thead><tr>"
                f"<th>{esc(t(locale, 'change_date'))}</th>"
                f"<th>{esc(t(locale, 'segment'))}</th>"
                f'<th class="num">{esc(t(locale, "pre_mean"))}</th>'
                f'<th class="num">{esc(t(locale, "post_mean"))}</th>'
                f'<th class="num">{esc(t(locale, "shift"))}</th>'
                f'<th class="num">{esc(t(locale, "z_score"))}</th>'
                f"<th>{esc(t(locale, 'severity'))}</th>"
                f"<th>{esc(t(locale, 'explanation'))}</th>"
                "</tr></thead><tbody>"
                + "".join(row_parts)
                + "</tbody></table>"
            )
        filtered_nre_html = ""
        if nre_result.filtered_nre_summary is not None:
            fnre = nre_result.filtered_nre_summary
            filtered_nre_html = (
                f'<p class="meta"><strong>{esc(t(locale, "nre_filter_method"))}:</strong> '
                f"{esc(fnre.filter_method)} | "
                f"{esc(t(locale, 'nre_raw_pelt_breaks'))}: "
                f"{esc(format_metric_number(fnre.raw_pelt_break_count, locale))} | "
                f"{esc(t(locale, 'nre_filtered_breaks'))}: "
                f"{esc(format_metric_number(fnre.filtered_break_count, locale))} | "
                f"{esc(t(locale, 'nre_suppressed_breaks'))}: "
                f"{esc(format_metric_number(fnre.suppressed_break_count, locale))} | "
                f"{esc(t(locale, 'nre_rule1_params'))}: "
                f"{esc(t(locale, 'nre_slope_threshold'))} &gt;= "
                f"{esc(format_metric_number(fnre.slope_threshold, locale))}, "
                f"{esc(t(locale, 'nre_min_segment_days'))} &gt;= "
                f"{esc(format_metric_number(fnre.min_segment_days, locale))}, "
                f"{esc(t(locale, 'nre_proximity_k'))} = "
                f"{esc(format_metric_number(fnre.proximity_k, locale))}</p>"
            )
        nre_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'nre_heading'))}</h2>"
            f'<p class="meta">{esc(t(locale, "nre_method"))}: {esc(nre_result.method)} | '
            f"{esc(t(locale, 'nre_penalty'))}: "
            f"{esc(format_metric_number(nre_result.penalty_value, locale))} | "
            f"{esc(t(locale, 'nre_min_segment'))}: "
            f"{esc(format_metric_number(nre_result.min_segment_size, locale))} | "
            f"{esc(t(locale, 'observations'))}: "
            f"{esc(format_metric_number(nre_result.n_observations, locale))} | "
            f"{esc(t(locale, 'nre_detected_count'))}: "
            f"{esc(format_metric_number(len(nre_result.change_points), locale))}</p>"
            f"{filtered_nre_html}"
            f"<p>{esc(nre_result.diagnostic_summary)} "
            f'<span class="muted">{esc(t(locale, "nre_audit_note"))}</span></p>'
            f"{cp_rows}"
            "</section>"
        )

    nra_html = ""
    if effective_nra:
        nra_rows = "".join(
            "<tr>"
            f"<td>{esc(e.entry_id)}</td>"
            f"<td>{esc(e.event_date.isoformat())}</td>"
            f"<td>{esc(e.end_date.isoformat() if e.end_date else '—')}</td>"
            f"<td>{esc(e.category)}</td>"
            f"<td>{esc(e.description)}</td>"
            f"<td>{esc(e.reported_by or '—')}</td>"
            f"<td>{esc(e.estimated_impact_note or '—')}</td>"
            "</tr>"
            for e in effective_nra
        )
        nra_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'manual_nra_heading'))}</h2>"
            f'<p class="muted">{esc(t(locale, "manual_nra_note"))}</p>'
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'entry_id'))}</th>"
            f"<th>{esc(t(locale, 'event_date'))}</th>"
            f"<th>{esc(t(locale, 'end_date'))}</th>"
            f"<th>{esc(t(locale, 'category'))}</th>"
            f"<th>{esc(t(locale, 'description'))}</th>"
            f"<th>{esc(t(locale, 'reported_by'))}</th>"
            f"<th>{esc(t(locale, 'impact_note'))}</th>"
            "</tr></thead><tbody>"
            f"{nra_rows}</tbody></table></section>"
        )

    static_factor_html = ""
    if static_factor_checklist is not None:
        sfc = static_factor_checklist
        sfc_badge = (
            t(locale, "static_factor_risk_detected")
            if sfc.disqualifier_risk_detected
            else t(locale, "static_factor_no_risk")
        )
        sfc_cls = "pill-fail" if sfc.disqualifier_risk_detected else "pill-pass"
        sfc_rows = []
        for dim_label, raw_status, notes_str in _static_factor_rows(sfc, locale):
            st_cls = (
                "pill-fail"
                if raw_status == "yes"
                else ("pill-pass" if raw_status == "no" else "pill-warn")
            )
            sfc_rows.append(
                "<tr>"
                f"<td>{esc(dim_label)}</td>"
                f'<td><span class="pill {st_cls}">'
                f"{esc(_static_factor_status_label(raw_status, locale))}</span></td>"
                f"<td>{esc(notes_str)}</td>"
                "</tr>"
            )
        sfc_summary_html = (
            f'<p class="meta"><strong>{esc(t(locale, "static_factor_summary"))}:</strong> '
            f"{esc(sfc.summary_note)}</p>"
            if sfc.summary_note is not None
            else ""
        )
        static_factor_html = (
            '<section class="section">'
            f"<h2>{esc(t(locale, 'static_factor_heading'))} "
            f'<span class="pill {sfc_cls}">{esc(sfc_badge)}</span></h2>'
            f'<p class="meta">{esc(t(locale, "static_factor_checklist_id"))}: '
            f"{esc(sfc.checklist_id)} | "
            f"{esc(t(locale, 'program_profile'))}: {esc(sfc.program_profile)} | "
            f"{esc(t(locale, 'static_factor_recorded_at'))}: "
            f"{esc(sfc.recorded_at.isoformat())}</p>"
            "<table><thead><tr>"
            f"<th>{esc(t(locale, 'static_factor_dimension'))}</th>"
            f"<th>{esc(t(locale, 'status'))}</th>"
            f"<th>{esc(t(locale, 'static_factor_notes'))}</th>"
            "</tr></thead><tbody>"
            + "".join(sfc_rows)
            + "</tbody></table>"
            f"{sfc_summary_html}</section>"
        )

    ef_attr_html = ""
    if savings.emission_factor_metadata is not None:
        ef_attr_html = (
            f'<p class="meta"><strong>{esc(t(locale, "emission_attribution"))}:</strong> '
            f"{esc(savings.emission_factor_metadata.attribution)}</p>"
        )

    sufficiency = meter_profile.sufficiency
    reasons_html = ""
    if sufficiency.reasons:
        items = "".join(f"<li>{esc(reason)}</li>" for reason in sufficiency.reasons)
        reasons_html = f"<ul>{items}</ul>"

    if meter_profile.audit_trail:
        trail_items = "".join(
            f"<li><strong>{esc(rec.step)}:</strong> {esc(rec.description)} "
            f"({esc(t(locale, 'affected_rows'))}: "
            f"{esc(format_metric_number(rec.affected_rows, locale))})</li>"
            for rec in meter_profile.audit_trail
        )
        audit_html = f"<ul>{trail_items}</ul>"
    else:
        audit_html = f'<p class="muted">{esc(t(locale, "none_recorded"))}</p>'

    return f"""<!DOCTYPE html>
<html lang="{esc(locale)}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{esc(t(locale, "report_title"))} — {esc(site_id)}</title>
  <style>
    @page {{
      size: letter portrait;
      margin: 0.45in;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
        Helvetica, Arial, sans-serif;
      color: #0f172a;
      background: #f8fafc;
      margin: 0;
      padding: 20px;
      font-size: 12px;
      line-height: 1.45;
    }}
    .page {{
      max-width: 820px;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 10px;
      padding: 24px 28px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }}
    .brand-bar {{
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 10px;
      padding-bottom: 6px;
      border-bottom: 1px solid #e2e8f0;
    }}
    .brand-logo {{
      max-height: 28px;
      width: auto;
    }}
    .brand-name {{
      font-weight: 700;
      color: {accent};
      font-size: 13px;
    }}
    .header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      border-bottom: 2px solid {accent};
      padding-bottom: 12px;
      margin-bottom: 14px;
    }}
    .header h1 {{
      font-size: 18px;
      margin: 0 0 4px 0;
      letter-spacing: -0.01em;
      color: {accent};
    }}
    .meta {{
      color: #475569;
      font-size: 11px;
    }}
    .badges {{
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 6px;
      white-space: nowrap;
    }}
    .pill {{
      display: inline-block;
      font-size: 10px;
      font-weight: 700;
      padding: 3px 9px;
      border-radius: 999px;
      letter-spacing: 0.03em;
      text-transform: uppercase;
    }}
    .pill-pass {{
      background: #dcfce7;
      color: #166534;
    }}
    .pill-fail {{
      background: #fee2e2;
      color: #991b1b;
    }}
    .pill-warn {{
      background: #fef3c7;
      color: #92400e;
    }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      margin: 14px 0;
    }}
    .kpi-card {{
      background: #f8fafc;
      border: 1px solid #e2e8f0;
      border-top: 3px solid {accent};
      border-radius: 8px;
      padding: 10px 12px;
    }}
    .kpi-label {{
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: #64748b;
      margin-bottom: 4px;
    }}
    .kpi-value {{
      font-size: 15px;
      font-weight: 700;
      color: #0f172a;
    }}
    .kpi-sub {{
      font-size: 10px;
      color: #475569;
      margin-top: 2px;
    }}
    .section {{
      margin-top: 14px;
    }}
    h2 {{
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: {accent};
      border-bottom: 1px solid #e2e8f0;
      padding-bottom: 4px;
      margin: 0 0 8px 0;
    }}
    .two-col {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 11px;
    }}
    th, td {{
      text-align: left;
      padding: 5px 6px;
      border-bottom: 1px solid #e2e8f0;
    }}
    th {{
      background: #f1f5f9;
      font-weight: 600;
      color: #334155;
    }}
    tr.total-row td {{
      background: #f8fafc;
      border-top: 1.5px solid {accent};
    }}
    td.num, th.num {{
      text-align: right;
      font-variant-numeric: tabular-nums;
    }}
    ul {{
      margin: 4px 0 0 0;
      padding-left: 18px;
    }}
    li {{
      margin-bottom: 3px;
    }}
    .callout {{
      margin-top: 8px;
      padding: 8px 10px;
      background: #fef3c7;
      border-left: 3px solid #d97706;
      border-radius: 4px;
      font-size: 11px;
    }}
    .callout-info {{
      margin-top: 8px;
      padding: 8px 10px;
      background: #eff6ff;
      border-left: 3px solid #2563eb;
      border-radius: 4px;
      font-size: 11px;
    }}
    .chart-figure {{
      margin: 6px 0 0 0;
      text-align: center;
    }}
    .chart-figure img {{
      max-width: 100%;
      height: auto;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
    }}
    figcaption {{
      font-size: 10px;
      color: #64748b;
      margin-top: 4px;
    }}
    .muted {{
      color: #64748b;
      margin: 4px 0 0 0;
    }}
    .footer {{
      margin-top: 14px;
      padding-top: 8px;
      border-top: 1px solid #e2e8f0;
      font-size: 10px;
      color: #64748b;
    }}
    @media print {{
      body {{
        background: #ffffff;
        padding: 0;
      }}
      .page {{
        border: none;
        box-shadow: none;
        padding: 0;
        max-width: none;
      }}
    }}
  </style>
</head>
<body>
  <main class="page">
    {branding_html}
    <header class="header">
      <div>
        <h1>{esc(t(locale, "report_title"))}</h1>
        <div class="meta">
          {esc(t(locale, "site"))}: <strong>{esc(site_id)}</strong> |
          {esc(t(locale, "report_id"))}: {esc(report_id)} |
          {esc(t(locale, "baseline_model_id"))}: {esc(savings.baseline_model_id)} |
          {esc(t(locale, "generated_at"))}: {esc(generated_at.isoformat())}
        </div>
        <div class="meta">
          {esc(t(locale, "reporting_period"))}: {esc(savings.reporting_start.isoformat())}
          {esc(t(locale, "to"))} {esc(savings.reporting_end.isoformat())} |
          {esc(t(locale, "granularity"))}: {esc(goodness_of_fit.granularity.value)} |
          {esc(t(locale, "unit"))}: {esc(unit)}
        </div>
      </div>
      <div class="badges">
        <span class="pill {g14_cls}">{esc(g14_label)}</span>
        <span class="pill {sig_cls}">{esc(sig_label)}</span>
      </div>
    </header>

    <section class="kpi-grid">
      {kpi_html}
    </section>

    <section class="section">
      <h2>{esc(t(locale, "executive_summary"))}</h2>
      <ul>{summary_items}</ul>
    </section>

    {charts_html}

    <section class="section two-col">
      <div>
        <h2>{esc(t(locale, "headline_savings"))}</h2>
        <table>
          <thead><tr>
            <th>{esc(t(locale, "metric"))}</th>
            <th class="num">{esc(t(locale, "value"))}</th>
          </tr></thead>
          <tbody>{savings_rows_html}</tbody>
        </table>
      </div>
      <div>
        <h2>{esc(t(locale, "baseline_reliability"))} ({esc(t(locale, "ashrae_g14"))})</h2>
        <table>
          <thead>
            <tr>
              <th>{esc(t(locale, "metric"))}</th>
              <th class="num">{esc(t(locale, "observed"))}</th>
              <th class="num">{esc(t(locale, "threshold"))}</th>
            </tr>
          </thead>
          <tbody>{fit_rows_html}</tbody>
        </table>
        {flags_html}
      </div>
    </section>

    {program_verdict_html}
    {mds_triage_html}
    {dual_fuel_html}
    {slope_break_html}
    {weather_cmp_html}

    <section class="section">
      <h2>{esc(t(locale, "period_comparison"))}</h2>
      <table>
        <thead>
          <tr>
            <th>{esc(t(locale, "period"))}</th>
            <th class="num">{esc(t(locale, "counterfactual"))} ({esc(unit)})</th>
            <th class="num">{esc(t(locale, "actual"))} ({esc(unit)})</th>
            <th class="num">{esc(t(locale, "avoided_energy"))} ({esc(unit)})</th>
            <th class="num">{esc(t(locale, "avg_temp"))}</th>
          </tr>
        </thead>
        <tbody>{monthly_rows_html}</tbody>
      </table>
    </section>

    {checklist_html}
    {nre_html}
    {nra_html}
    {static_factor_html}

    <section class="section">
      <h2>{esc(t(locale, "data_quality_heading"))}</h2>
      <p class="meta">
        {esc(t(locale, "source_file"))}: {esc(meter_profile.file_path)} |
        {esc(t(locale, "meter_span"))}: {esc(meter_profile.date_start.isoformat())}
        {esc(t(locale, "to"))} {esc(meter_profile.date_end.isoformat())} |
        {esc(t(locale, "total_intervals"))}:
        {esc(format_metric_number(meter_profile.total_intervals, locale))} |
        {esc(t(locale, "missing_intervals"))}:
        {esc(format_metric_number(meter_profile.missing_interval_count, locale))}
        ({esc(_format_pct(sufficiency.missing_interval_pct, locale))}) |
        {esc(t(locale, "flagged_outliers"))}:
        {esc(format_metric_number(len(meter_profile.outlier_timestamps), locale))} |
        {esc(t(locale, "data_sufficiency"))}: {esc(sufficiency.status.value.upper())}
        ({esc(format_metric_number(sufficiency.observed_days, locale))}
        {esc(t(locale, "observed_days"))} /
        {esc(format_metric_number(sufficiency.min_required_days, locale))}
        {esc(t(locale, "required_days"))})
      </p>
      {ef_attr_html}
      {reasons_html}
      {audit_html}
    </section>

    <footer class="footer">
      {esc(t(locale, "footer_disclaimer"))}
    </footer>
  </main>
</body>
</html>
"""
