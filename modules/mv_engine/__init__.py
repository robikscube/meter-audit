"""Deterministic M&V 2.0 calculation engine wrapping ``opendsm``."""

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
    save_baseline_artifact,
)
from modules.mv_engine.nre import detect_nre
from modules.mv_engine.tariffs import calculate_tariff_savings

__all__ = [
    "calculate_savings",
    "calculate_tariff_savings",
    "detect_nre",
    "evaluate_fit",
    "fit_baseline",
    "list_supported_emission_regions",
    "load_baseline_artifact",
    "lookup_emission_factor",
    "resolve_emission_factor",
    "save_baseline_artifact",
]
