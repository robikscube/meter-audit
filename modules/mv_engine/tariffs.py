"""Deterministic URDB-aligned TOU, demand ($/kW & $/kVA), and carbon levy calculator.

Includes pre-built Canadian provincial ``TariffSchedule`` benchmark templates for
Ontario (TOU, ULO, Class A, Class B), Quebec (Rate G, Rate M, Rate DT),
British Columbia (Small & Medium General Service), and Alberta (Commercial, RRO/RoLR).

Contains zero regression or statistical logic. Strictly consumes frozen
``contracts.TariffSchedule`` and ``contracts.MonthlyComparisonRow`` models and enforces
the contract invariant:
``cost_saved == energy_cost_saved + demand_cost_saved + (carbon_levy_saved or 0.0)``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from contracts import (
    DemandBillingUnit,
    EnergyUnit,
    MonthlyComparisonRow,
    TariffSchedule,
    TouPeriodRate,
)

_ALL_MONTHS: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)


@dataclass(frozen=True)
class TariffCostBreakdown:
    """Deterministic itemized cost savings produced from a ``TariffSchedule``."""

    energy_cost_saved: float
    demand_cost_saved: float
    carbon_levy_saved: float | None
    total_cost_saved: float
    demand_billing_unit: DemandBillingUnit | None


def _build_canadian_templates() -> dict[str, TariffSchedule]:
    return {
        # Ontario — OEB RPP TOU (Nov 2024 – Oct 2025 benchmark rates, CAD/kWh)
        "on_tou": TariffSchedule(
            tariff_id="on_tou",
            name="Ontario OEB Time-of-Use (TOU)",
            currency="CAD",
            utility_name="Ontario Regulated Price Plan (OEB)",
            province_or_state="ON",
            country_code="CA",
            rate_class="RPP-TOU",
            source="canadian_provincial_template",
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.076,
                    energy_share_weight=0.64,
                    months=_ALL_MONTHS,
                    weekday_hours=(0, 1, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23),
                    weekend_hours=tuple(range(24)),
                ),
                TouPeriodRate(
                    period_name="mid_peak",
                    rate_per_kwh=0.122,
                    energy_share_weight=0.18,
                    months=_ALL_MONTHS,
                    weekday_hours=(11, 12, 13, 14, 15, 16),
                ),
                TouPeriodRate(
                    period_name="on_peak",
                    rate_per_kwh=0.158,
                    energy_share_weight=0.18,
                    months=_ALL_MONTHS,
                    weekday_hours=(7, 8, 9, 10, 17, 18),
                ),
            ),
        ),
        # Ontario — OEB RPP Ultra-Low Overnight (ULO, Nov 2024 – Oct 2025 benchmark)
        "on_ulo": TariffSchedule(
            tariff_id="on_ulo",
            name="Ontario OEB Ultra-Low Overnight (ULO)",
            currency="CAD",
            utility_name="Ontario Regulated Price Plan (OEB)",
            province_or_state="ON",
            country_code="CA",
            rate_class="RPP-ULO",
            source="canadian_provincial_template",
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="super_off_peak",
                    rate_per_kwh=0.028,
                    energy_share_weight=0.33,
                    months=_ALL_MONTHS,
                    weekday_hours=(0, 1, 2, 3, 4, 5, 6, 23),
                    weekend_hours=(0, 1, 2, 3, 4, 5, 6, 23),
                ),
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.076,
                    energy_share_weight=0.19,
                    months=_ALL_MONTHS,
                    weekend_hours=(7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22),
                ),
                TouPeriodRate(
                    period_name="mid_peak",
                    rate_per_kwh=0.122,
                    energy_share_weight=0.33,
                    months=_ALL_MONTHS,
                    weekday_hours=(7, 8, 9, 10, 11, 12, 13, 14, 15, 21, 22),
                ),
                TouPeriodRate(
                    period_name="on_peak",
                    rate_per_kwh=0.284,
                    energy_share_weight=0.15,
                    months=_ALL_MONTHS,
                    weekday_hours=(16, 17, 18, 19, 20),
                ),
            ),
        ),
        # Ontario — IESO Class A (ICI large industrial/commercial benchmark, $/kVA demand)
        "on_class_a": TariffSchedule(
            tariff_id="on_class_a",
            name="Ontario IESO Class A (ICI Benchmark, $/kVA)",
            currency="CAD",
            utility_name="Ontario IESO / LDC",
            province_or_state="ON",
            country_code="CA",
            rate_class="Class A",
            source="canadian_provincial_template",
            demand_unit="kva",
            flat_demand_rate_per_kva=14.50,
            power_factor_default=0.90,
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.045,
                    energy_share_weight=0.55,
                    months=_ALL_MONTHS,
                ),
                TouPeriodRate(
                    period_name="on_peak",
                    rate_per_kwh=0.085,
                    energy_share_weight=0.45,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Ontario — IESO Class B (General Service > 50 kW benchmark, $/kW demand)
        "on_class_b": TariffSchedule(
            tariff_id="on_class_b",
            name="Ontario IESO Class B (Commercial Demand Benchmark)",
            currency="CAD",
            utility_name="Ontario IESO / LDC",
            province_or_state="ON",
            country_code="CA",
            rate_class="Class B",
            source="canadian_provincial_template",
            demand_unit="kw",
            flat_demand_rate_per_kw=12.80,
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.095,
                    energy_share_weight=0.55,
                    months=_ALL_MONTHS,
                ),
                TouPeriodRate(
                    period_name="on_peak",
                    rate_per_kwh=0.145,
                    energy_share_weight=0.45,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Quebec — Hydro-Quebec Rate G (Small Power < 50 kW, April 2025 benchmark)
        "qc_rate_g": TariffSchedule(
            tariff_id="qc_rate_g",
            name="Hydro-Québec Rate G (Small Power)",
            currency="CAD",
            utility_name="Hydro-Québec",
            province_or_state="QC",
            country_code="CA",
            rate_class="Rate G",
            source="canadian_provincial_template",
            fixed_monthly_charge=14.34,
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.11518,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Quebec — Hydro-Quebec Rate M (Medium Power >= 50 kW, April 2025 benchmark)
        "qc_rate_m": TariffSchedule(
            tariff_id="qc_rate_m",
            name="Hydro-Québec Rate M (Medium Power)",
            currency="CAD",
            utility_name="Hydro-Québec",
            province_or_state="QC",
            country_code="CA",
            rate_class="Rate M",
            source="canadian_provincial_template",
            demand_unit="kw",
            flat_demand_rate_per_kw=18.42,
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.06043,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Quebec — Hydro-Quebec Rate DT (Dual-Energy temperature-switched benchmark)
        "qc_rate_dt": TariffSchedule(
            tariff_id="qc_rate_dt",
            name="Hydro-Québec Rate DT (Dual-Energy)",
            currency="CAD",
            utility_name="Hydro-Québec",
            province_or_state="QC",
            country_code="CA",
            rate_class="Rate DT",
            source="canadian_provincial_template",
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.0496,
                    energy_share_weight=0.88,
                    months=_ALL_MONTHS,
                ),
                TouPeriodRate(
                    period_name="on_peak",
                    rate_per_kwh=0.2902,
                    energy_share_weight=0.12,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # British Columbia — BC Hydro Small General Service (< 35 kW, 2025 benchmark)
        "bc_small_general": TariffSchedule(
            tariff_id="bc_small_general",
            name="BC Hydro Small General Service (SGS)",
            currency="CAD",
            utility_name="BC Hydro",
            province_or_state="BC",
            country_code="CA",
            rate_class="SGS",
            source="canadian_provincial_template",
            fixed_monthly_charge=11.96,
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.1352,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # British Columbia — BC Hydro Medium General Service (35–150 kW, 2025 benchmark)
        "bc_medium_general": TariffSchedule(
            tariff_id="bc_medium_general",
            name="BC Hydro Medium General Service (MGS)",
            currency="CAD",
            utility_name="BC Hydro",
            province_or_state="BC",
            country_code="CA",
            rate_class="MGS",
            source="canadian_provincial_template",
            fixed_monthly_charge=8.77,
            demand_unit="kw",
            flat_demand_rate_per_kw=6.83,
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.1044,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Alberta — Commercial Energy + $/kVA Demand benchmark
        "ab_commercial": TariffSchedule(
            tariff_id="ab_commercial",
            name="Alberta Commercial ($/kVA Demand Benchmark)",
            currency="CAD",
            utility_name="Alberta Commercial Wires / Competitive Retail",
            province_or_state="AB",
            country_code="CA",
            rate_class="Commercial",
            source="canadian_provincial_template",
            demand_unit="kva",
            flat_demand_rate_per_kva=11.50,
            power_factor_default=0.90,
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.115,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
        # Alberta — Default Regulated Rate Option / Rate of Last Resort (RoLR 2025–2026)
        "ab_rro": TariffSchedule(
            tariff_id="ab_rro",
            name="Alberta Default RRO / Rate of Last Resort (RoLR)",
            currency="CAD",
            utility_name="Alberta Regulated Default (RoLR)",
            province_or_state="AB",
            country_code="CA",
            rate_class="RRO/RoLR",
            source="canadian_provincial_template",
            demand_unit="kw",
            tou_periods=(
                TouPeriodRate(
                    period_name="off_peak",
                    rate_per_kwh=0.1202,
                    months=_ALL_MONTHS,
                ),
            ),
        ),
    }


CANADIAN_TARIFF_TEMPLATES: Final[dict[str, TariffSchedule]] = _build_canadian_templates()


def list_canadian_tariff_templates() -> list[str]:
    """Return sorted list of pre-built Canadian provincial tariff template identifiers."""
    return sorted(CANADIAN_TARIFF_TEMPLATES)


def get_canadian_tariff_template(template_id: str) -> TariffSchedule:
    """Look up a pre-built Canadian provincial ``TariffSchedule`` template.

    Raises ``ValueError`` for unknown template IDs (fail-closed).
    """
    normalized = template_id.strip().lower()
    schedule = CANADIAN_TARIFF_TEMPLATES.get(normalized)
    if schedule is None:
        available = ", ".join(list_canadian_tariff_templates())
        raise ValueError(
            f"Unknown Canadian tariff template '{template_id}'. Available templates: {available}."
        )
    return schedule


def _month_covering_periods(tariff: TariffSchedule, month: int) -> tuple[TouPeriodRate, ...]:
    return tuple(period for period in tariff.tou_periods if month in period.months)


def _month_weighted_energy_rate(
    tariff: TariffSchedule,
    month: int,
    covering: Sequence[TouPeriodRate],
) -> float:
    if not covering:
        raise ValueError(
            f"Tariff '{tariff.tariff_id}' defines no TOU period covering calendar month {month}."
        )
    if all(p.energy_share_weight is not None for p in covering):
        total_weight = sum(
            p.energy_share_weight for p in covering if p.energy_share_weight is not None
        )
        if abs(total_weight - 1.0) > 1e-4:
            raise ValueError(
                f"Tariff '{tariff.tariff_id}' TOU energy_share_weight values for month {month} "
                f"sum to {total_weight:.6f}, expected 1.0."
            )
        return sum(
            p.energy_share_weight * p.rate_per_kwh
            for p in covering
            if p.energy_share_weight is not None
        )
    if len(covering) == 1:
        return float(covering[0].rate_per_kwh)
    raise ValueError(
        f"Tariff '{tariff.tariff_id}' has {len(covering)} TOU periods covering month {month} "
        "without explicit energy_share_weight values; cannot compute weighted energy savings "
        "without inventing TOU splits."
    )


def calculate_tariff_breakdown(
    *,
    tariff: TariffSchedule,
    monthly_comparison: Sequence[MonthlyComparisonRow],
    baseline_peak_kw: float | None = None,
    reporting_peak_kw: float | None = None,
    baseline_peak_kva: float | None = None,
    reporting_peak_kva: float | None = None,
    meter_unit: EnergyUnit | None = None,
) -> TariffCostBreakdown:
    """Compute itemized energy, demand (``$/kW`` or ``$/kVA``), and carbon-levy savings."""
    if not monthly_comparison:
        raise ValueError("monthly_comparison must be non-empty when evaluating a tariff schedule.")

    has_kva_charge = (
        tariff.demand_unit == "kva"
        or tariff.flat_demand_rate_per_kva > 0.0
        or any(p.demand_rate_per_kva > 0.0 for p in tariff.tou_periods)
    )
    has_kva_rates = tariff.flat_demand_rate_per_kva > 0.0 or any(
        p.demand_rate_per_kva > 0.0 for p in tariff.tou_periods
    )
    has_kw_rates = tariff.flat_demand_rate_per_kw > 0.0 or any(
        p.demand_rate_per_kw > 0.0 for p in tariff.tou_periods
    )

    billing_unit: DemandBillingUnit | None = None
    peak_saved = 0.0

    if has_kva_rates:
        if baseline_peak_kva is None or reporting_peak_kva is None:
            raise ValueError(
                f"Tariff '{tariff.tariff_id}' includes demand charges ($/kVA); both "
                "baseline_peak_kva and reporting_peak_kva must be provided."
            )
        billing_unit = "kva"
        peak_saved = float(baseline_peak_kva - reporting_peak_kva)
    elif has_kw_rates:
        if baseline_peak_kw is None or reporting_peak_kw is None:
            raise ValueError(
                f"Tariff '{tariff.tariff_id}' includes demand charges ($/kW); both "
                "baseline_peak_kw and reporting_peak_kw must be provided."
            )
        billing_unit = "kw"
        peak_saved = float(baseline_peak_kw - reporting_peak_kw)
    elif has_kva_charge:
        billing_unit = "kva"

    energy_cost_saved = 0.0
    demand_cost_saved = 0.0
    total_avoided_units = 0.0

    for row in monthly_comparison:
        month = row.period_start.month
        covering = _month_covering_periods(tariff, month)
        energy_rate = _month_weighted_energy_rate(tariff, month, covering)
        energy_cost_saved += row.avoided_kwh * energy_rate
        total_avoided_units += row.avoided_kwh

        if billing_unit == "kva" and has_kva_rates:
            tou_demand_rate = max((p.demand_rate_per_kva for p in covering), default=0.0)
            effective_demand_rate = tariff.flat_demand_rate_per_kva + tou_demand_rate
            demand_cost_saved += peak_saved * effective_demand_rate
        elif billing_unit == "kw" and has_kw_rates:
            tou_demand_rate = max((p.demand_rate_per_kw for p in covering), default=0.0)
            effective_demand_rate = tariff.flat_demand_rate_per_kw + tou_demand_rate
            demand_cost_saved += peak_saved * effective_demand_rate

    carbon_levy_saved: float | None = None
    if tariff.carbon_levy_per_unit > 0.0:
        if (
            tariff.carbon_levy_unit is not None
            and meter_unit is not None
            and tariff.carbon_levy_unit != meter_unit
        ):
            raise ValueError(
                f"Tariff '{tariff.tariff_id}' carbon_levy_unit "
                f"('{tariff.carbon_levy_unit.value}') does not match meter unit "
                f"('{meter_unit.value}')."
            )
        carbon_levy_saved = total_avoided_units * tariff.carbon_levy_per_unit

    total_cost_saved = energy_cost_saved + demand_cost_saved + (carbon_levy_saved or 0.0)
    return TariffCostBreakdown(
        energy_cost_saved=energy_cost_saved,
        demand_cost_saved=demand_cost_saved,
        carbon_levy_saved=carbon_levy_saved,
        total_cost_saved=total_cost_saved,
        demand_billing_unit=billing_unit,
    )


def calculate_tariff_savings(
    *,
    tariff: TariffSchedule,
    monthly_comparison: Sequence[MonthlyComparisonRow],
    baseline_peak_kw: float | None = None,
    reporting_peak_kw: float | None = None,
) -> tuple[float, float, float]:
    """Compute ``(energy_cost_saved, demand_cost_saved, total_cost_saved)`` deterministically.

    Preserved 3-tuple interface for V2 compatibility. For ``$/kVA`` demand billing or
    itemized ``carbon_levy_saved``, use ``calculate_tariff_breakdown``.
    """
    breakdown = calculate_tariff_breakdown(
        tariff=tariff,
        monthly_comparison=monthly_comparison,
        baseline_peak_kw=baseline_peak_kw,
        reporting_peak_kw=reporting_peak_kw,
    )
    return (
        breakdown.energy_cost_saved,
        breakdown.demand_cost_saved,
        breakdown.total_cost_saved,
    )
