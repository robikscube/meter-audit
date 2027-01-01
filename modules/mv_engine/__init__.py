"""Deterministic M&V 2.0/2.1/2.7 calculation engine wrapping ``opendsm``."""

from modules.mv_engine.compliance import (
    PROGRAM_PROFILES,
    ProgramProfileSpec,
    evaluate_program_compliance,
    get_program_profile,
    list_program_profiles,
)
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
from modules.mv_engine.mds import (
    HOURLY_AUTOCORR_CAVEAT,
    build_mds_triage,
    compute_annex_b_fsu,
    compute_annex_b_mds,
    compute_daily_aggregated_hourly_metrics,
    get_profile_mds_defaults,
)
from modules.mv_engine.nre import apply_lbnl_rule_1_filter, detect_nre
from modules.mv_engine.scatter import (
    DEFAULT_CURVE_BINS,
    DEFAULT_MAX_SCATTER_POINTS,
    build_temp_scatter_from_model,
    build_temp_scatter_from_series,
    build_temp_scatter_series,
)
from modules.mv_engine.tariffs import (
    TariffCostBreakdown,
    calculate_tariff_breakdown,
    calculate_tariff_savings,
    get_canadian_tariff_template,
    list_canadian_tariff_templates,
)

__all__ = [
    "DEFAULT_CURVE_BINS",
    "DEFAULT_MAX_SCATTER_POINTS",
    "HOURLY_AUTOCORR_CAVEAT",
    "PROGRAM_PROFILES",
    "ProgramProfileSpec",
    "TariffCostBreakdown",
    "apply_lbnl_rule_1_filter",
    "build_mds_triage",
    "build_temp_scatter_from_model",
    "build_temp_scatter_from_series",
    "build_temp_scatter_series",
    "calculate_dual_fuel_savings",
    "calculate_savings",
    "calculate_tariff_breakdown",
    "calculate_tariff_savings",
    "compute_annex_b_fsu",
    "compute_annex_b_mds",
    "compute_daily_aggregated_hourly_metrics",
    "detect_cold_climate_slope_break",
    "detect_nre",
    "evaluate_fit",
    "evaluate_program_compliance",
    "fit_baseline",
    "get_canadian_tariff_template",
    "get_program_profile",
    "get_profile_mds_defaults",
    "list_canadian_tariff_templates",
    "list_program_profiles",
    "list_supported_emission_regions",
    "load_baseline_artifact",
    "lookup_emission_factor",
    "predict_counterfactual_points",
    "resolve_emission_factor",
    "save_baseline_artifact",
]
