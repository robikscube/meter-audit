"""Deterministic M&V 2.0/2.1 calculation engine wrapping ``opendsm``."""

from modules.mv_engine.diagnostics import detect_cold_climate_slope_break
from modules.mv_engine.dual_fuel import calculate_dual_fuel_savings
from modules.mv_engine.emissions import (
    list_supported_emission_regions,
    lookup_emission_factor,
    resolve_emission_factor,
)
from modules.mv_engine.engine import (
    calculate_savings,
    evaluate_fit,
    fit_baseline,
    load_baseline_artifact,
    predict_counterfactual_points,
    save_baseline_artifact,
)
from modules.mv_engine.nre import detect_nre
from modules.mv_engine.tariffs import (
    TariffCostBreakdown,
    calculate_tariff_breakdown,
    calculate_tariff_savings,
    get_canadian_tariff_template,
    list_canadian_tariff_templates,
)

__all__ = [
    "TariffCostBreakdown",
    "calculate_dual_fuel_savings",
    "calculate_savings",
    "calculate_tariff_breakdown",
    "calculate_tariff_savings",
    "detect_cold_climate_slope_break",
    "detect_nre",
    "evaluate_fit",
    "fit_baseline",
    "get_canadian_tariff_template",
    "list_canadian_tariff_templates",
    "list_supported_emission_regions",
    "load_baseline_artifact",
    "lookup_emission_factor",
    "predict_counterfactual_points",
    "resolve_emission_factor",
    "save_baseline_artifact",
]
