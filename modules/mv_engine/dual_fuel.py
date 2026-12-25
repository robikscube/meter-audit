"""Dual-fuel / fuel-switching net site M&V savings accounting.

Combines already-verified electricity and natural gas ``SavingsResult`` outputs from
``opendsm`` into a single ``DualFuelAccountResult`` without altering either carrier's
deterministic baseline, counterfactual, or savings numbers.
"""

from __future__ import annotations

from contracts import (
    CalculateDualFuelSavingsInput,
    CalculateDualFuelSavingsOutput,
    DualFuelAccountResult,
    EnergyUnit,
    ToolStatus,
)


def calculate_dual_fuel_savings(
    request: CalculateDualFuelSavingsInput,
) -> CalculateDualFuelSavingsOutput:
    """Combine electricity and natural gas ``SavingsResult`` payloads into net site savings.

    Validation rules (fail-closed):
    - Both ``electricity_savings`` and ``gas_savings`` must be expressed in ``kWh``
      (never sum mismatched units such as ``therms`` or ``m3`` with ``kWh``).
    - If both results carry an explicit ``currency`` that differs, fail with
      ``ToolStatus.VALIDATION_ERROR``.
    - ``net_cost_saved`` is computed only when **both** carriers provide ``cost_saved``.
    - ``net_co2_saved_kg`` is computed only when **both** carriers provide ``co2_saved_kg``.
    """
    elec = request.electricity_savings
    gas = request.gas_savings

    if elec.unit != EnergyUnit.KWH or gas.unit != EnergyUnit.KWH:
        return CalculateDualFuelSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            dual_fuel_result=None,
            error_message=(
                "Both electricity_savings and gas_savings must be normalized to EnergyUnit.KWH "
                f"before dual-fuel aggregation (got electricity='{elec.unit.value}', "
                f"gas='{gas.unit.value}')."
            ),
        )

    if elec.currency is not None and gas.currency is not None and elec.currency != gas.currency:
        return CalculateDualFuelSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            dual_fuel_result=None,
            error_message=(
                "Cannot combine dual-fuel cost savings across mismatched currencies "
                f"(electricity='{elec.currency}', gas='{gas.currency}')."
            ),
        )

    if elec.currency is not None and elec.currency != request.currency:
        return CalculateDualFuelSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            dual_fuel_result=None,
            error_message=(
                f"Requested currency '{request.currency}' does not match "
                f"electricity_savings currency '{elec.currency}'."
            ),
        )
    if gas.currency is not None and gas.currency != request.currency:
        return CalculateDualFuelSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            dual_fuel_result=None,
            error_message=(
                f"Requested currency '{request.currency}' does not match "
                f"gas_savings currency '{gas.currency}'."
            ),
        )

    net_counterfactual = elec.counterfactual_kwh + gas.counterfactual_kwh
    net_actual = elec.actual_kwh + gas.actual_kwh
    net_avoided = net_counterfactual - net_actual

    if net_counterfactual == 0.0:
        return CalculateDualFuelSavingsOutput(
            status=ToolStatus.ERROR,
            dual_fuel_result=None,
            error_message="Combined counterfactual energy sum is zero; cannot compute savings %.",
        )

    net_savings_pct = (net_avoided / net_counterfactual) * 100.0

    net_cost_saved: float | None = None
    if elec.cost_saved is not None and gas.cost_saved is not None:
        net_cost_saved = elec.cost_saved + gas.cost_saved

    net_co2_saved_kg: float | None = None
    if elec.co2_saved_kg is not None and gas.co2_saved_kg is not None:
        net_co2_saved_kg = elec.co2_saved_kg + gas.co2_saved_kg

    reporting_start = min(elec.reporting_start, gas.reporting_start)
    reporting_end = max(elec.reporting_end, gas.reporting_end)

    result = DualFuelAccountResult(
        site_id=request.site_id,
        reporting_start=reporting_start,
        reporting_end=reporting_end,
        electricity_savings=elec,
        gas_savings=gas,
        net_counterfactual_kwh=net_counterfactual,
        net_actual_kwh=net_actual,
        net_avoided_kwh=net_avoided,
        net_savings_pct=net_savings_pct,
        currency=request.currency,
        net_cost_saved=net_cost_saved,
        net_co2_saved_kg=net_co2_saved_kg,
    )
    return CalculateDualFuelSavingsOutput(status=ToolStatus.OK, dual_fuel_result=result)
