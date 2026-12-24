"""Pure deterministic URDB-aligned Time-of-Use (TOU) and demand charge calculator.

Contains zero regression or statistical logic. Strictly consumes frozen
``contracts.TariffSchedule`` and ``contracts.MonthlyComparisonRow`` models and enforces
the contract invariant ``cost_saved == energy_cost_saved + demand_cost_saved``.
"""

from __future__ import annotations

from collections.abc import Sequence

from contracts import MonthlyComparisonRow, TariffSchedule, TouPeriodRate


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


def calculate_tariff_savings(
    *,
    tariff: TariffSchedule,
    monthly_comparison: Sequence[MonthlyComparisonRow],
    baseline_peak_kw: float | None = None,
    reporting_peak_kw: float | None = None,
) -> tuple[float, float, float]:
    """Compute ``(energy_cost_saved, demand_cost_saved, total_cost_saved)`` deterministically.

    For monthly/daily reporting series:
    - Energy savings sum ``row.avoided_kwh * weighted_month_rate`` across all reporting rows.
    - Demand savings apply when ``tariff.flat_demand_rate_per_kw > 0`` or any TOU period
      has ``demand_rate_per_kw > 0``. Both ``baseline_peak_kw`` and ``reporting_peak_kw``
      are strictly required when demand charges are active (never invented or assumed zero).
    - ``total_cost_saved == energy_cost_saved + demand_cost_saved``.
    """
    if not monthly_comparison:
        raise ValueError("monthly_comparison must be non-empty when evaluating a tariff schedule.")

    has_demand_charge = tariff.flat_demand_rate_per_kw > 0.0 or any(
        p.demand_rate_per_kw > 0.0 for p in tariff.tou_periods
    )
    if has_demand_charge and (baseline_peak_kw is None or reporting_peak_kw is None):
        raise ValueError(
            f"Tariff '{tariff.tariff_id}' includes demand charges ($/kW); both "
            "baseline_peak_kw and reporting_peak_kw must be provided."
        )

    energy_cost_saved = 0.0
    demand_cost_saved = 0.0
    peak_kw_saved = (
        float(baseline_peak_kw - reporting_peak_kw)
        if has_demand_charge and baseline_peak_kw is not None and reporting_peak_kw is not None
        else 0.0
    )

    for row in monthly_comparison:
        month = row.period_start.month
        covering = _month_covering_periods(tariff, month)
        energy_rate = _month_weighted_energy_rate(tariff, month, covering)
        energy_cost_saved += row.avoided_kwh * energy_rate

        if has_demand_charge:
            tou_demand_rate = max((p.demand_rate_per_kw for p in covering), default=0.0)
            effective_demand_rate = tariff.flat_demand_rate_per_kw + tou_demand_rate
            demand_cost_saved += peak_kw_saved * effective_demand_rate

    total_cost_saved = energy_cost_saved + demand_cost_saved
    return energy_cost_saved, demand_cost_saved, total_cost_saved
