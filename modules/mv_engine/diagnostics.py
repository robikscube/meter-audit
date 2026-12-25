"""Flag-only cold-climate heat-pump switchover slope-break diagnostics.

Strictly non-destructive: inspects observed consumption vs. outdoor temperature
to flag potential backup-resistance heating switchover below extreme-cold thresholds
(default ``-15.0 degC``). NEVER modifies ``opendsm`` baseline models, counterfactual
predictions, savings, cost, or CO2 outputs.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from contracts import SlopeBreakDiagnostic
from modules.mv_engine._data_prep import fahrenheit_to_celsius

DEFAULT_COLD_THRESHOLD_C = -15.0
DEFAULT_WARM_HEATING_CEILING_C = 15.0
DEFAULT_MIN_COLD_OBSERVATIONS = 5
DEFAULT_MIN_WARM_OBSERVATIONS = 5
DEFAULT_MIN_SLOPE_RATIO = 1.5
_MIN_TEMP_SPAN_C = 0.1


def detect_cold_climate_slope_break(
    pred_df: pd.DataFrame,
    *,
    threshold_temp_c: float = DEFAULT_COLD_THRESHOLD_C,
    warm_ceiling_temp_c: float = DEFAULT_WARM_HEATING_CEILING_C,
    min_cold_observations: int = DEFAULT_MIN_COLD_OBSERVATIONS,
    min_warm_observations: int = DEFAULT_MIN_WARM_OBSERVATIONS,
    min_slope_ratio: float = DEFAULT_MIN_SLOPE_RATIO,
) -> SlopeBreakDiagnostic:
    """Detect extreme-cold heating slope steepening (flag-only diagnostic).

    Expects ``pred_df`` containing ``observed`` (energy per interval) and ``temperature``
    in degrees Fahrenheit (standard ``opendsm`` DataFrame convention). Compares the
    observed heating slope ``d(kWh)/d(degC)`` below ``threshold_temp_c`` against the
    moderate-cold heating band ``[threshold_temp_c, warm_ceiling_temp_c]``.
    """
    if "observed" not in pred_df.columns or "temperature" not in pred_df.columns:
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=0,
            diagnostic_note=(
                "Slope-break check skipped: prediction frame missing 'observed' or "
                "'temperature' columns. Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    observed = pred_df["observed"].to_numpy(dtype=float)
    temp_f = pred_df["temperature"].to_numpy(dtype=float)
    finite_mask = np.isfinite(observed) & np.isfinite(temp_f)
    if not np.any(finite_mask):
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=0,
            diagnostic_note=(
                "No finite (observed, temperature) pairs available for cold-climate "
                "slope-break diagnostic. Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    obs_valid = observed[finite_mask]
    temp_c = np.array([fahrenheit_to_celsius(float(t)) for t in temp_f[finite_mask]], dtype=float)

    cold_mask = temp_c < threshold_temp_c
    n_cold = int(np.sum(cold_mask))
    if n_cold < min_cold_observations:
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=n_cold,
            diagnostic_note=(
                f"Insufficient extreme-cold observations below {threshold_temp_c:.1f} degC "
                f"({n_cold} < {min_cold_observations} required) to evaluate heat-pump "
                "backup switchover. Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    # Prefer the heating-relevant band [threshold_temp_c, warm_ceiling_temp_c] so summer
    # cooling loads do not cancel out or flatten the heating slope above threshold.
    warm_mask = (temp_c >= threshold_temp_c) & (temp_c <= warm_ceiling_temp_c)
    if int(np.sum(warm_mask)) < min_warm_observations:
        warm_mask = temp_c >= threshold_temp_c
    n_warm = int(np.sum(warm_mask))
    if n_warm < min_warm_observations:
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=n_cold,
            diagnostic_note=(
                f"Insufficient warm-regime observations at or above {threshold_temp_c:.1f} degC "
                f"({n_warm} < {min_warm_observations} required) for slope comparison. "
                "Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    cold_t = temp_c[cold_mask]
    cold_y = obs_valid[cold_mask]
    warm_t = temp_c[warm_mask]
    warm_y = obs_valid[warm_mask]

    if float(np.ptp(cold_t)) < _MIN_TEMP_SPAN_C or float(np.ptp(warm_t)) < _MIN_TEMP_SPAN_C:
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=n_cold,
            diagnostic_note=(
                "Insufficient temperature variation within cold or warm regime to estimate "
                "linear slopes. Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    cold_slope_raw, cold_intercept_raw = np.polyfit(cold_t, cold_y, 1)
    warm_slope_raw, warm_intercept_raw = np.polyfit(warm_t, warm_y, 1)
    cold_slope = float(cold_slope_raw)
    warm_slope = float(warm_slope_raw)
    cold_intercept = float(cold_intercept_raw)
    warm_intercept = float(warm_intercept_raw)

    if not (math.isfinite(cold_slope) and math.isfinite(warm_slope)):
        return SlopeBreakDiagnostic(
            detected=False,
            threshold_temp_c=threshold_temp_c,
            cold_observation_count=n_cold,
            diagnostic_note=(
                "Slope estimation yielded non-finite values. "
                "Flag-only diagnostic; opendsm savings unchanged."
            ),
        )

    slope_ratio: float | None = None
    if abs(warm_slope) > 1e-9:
        slope_ratio = abs(cold_slope) / abs(warm_slope)

    detected = (
        cold_slope < 0.0
        and warm_slope < 0.0
        and slope_ratio is not None
        and slope_ratio >= min_slope_ratio
    )

    breakpoint_temp_c: float | None = None
    if detected:
        denom = cold_slope - warm_slope
        if abs(denom) > 1e-9:
            candidate = (warm_intercept - cold_intercept) / denom
            if math.isfinite(candidate) and float(temp_c.min()) <= candidate <= float(temp_c.max()):
                breakpoint_temp_c = round(candidate, 2)
            else:
                breakpoint_temp_c = threshold_temp_c
        else:
            breakpoint_temp_c = threshold_temp_c
        note = (
            f"Detected extreme-cold heating slope break below {threshold_temp_c:.1f} degC "
            f"(n_cold={n_cold}; warm slope {warm_slope:.3f} vs. cold slope {cold_slope:.3f} "
            f"kWh/degC, magnitude ratio {slope_ratio:.2f}x >= {min_slope_ratio:.2f}x). "
            "Consistent with cold-climate heat-pump auxiliary/backup resistance switchover. "
            "Flag-only diagnostic: verified opendsm baseline and savings are unchanged."
        )
    else:
        ratio_text = f"{slope_ratio:.2f}x" if slope_ratio is not None else "n/a"
        note = (
            f"No extreme-cold slope break detected below {threshold_temp_c:.1f} degC "
            f"(n_cold={n_cold}; warm slope {warm_slope:.3f} vs. cold slope {cold_slope:.3f} "
            f"kWh/degC, magnitude ratio {ratio_text}). "
            "Flag-only diagnostic: verified opendsm baseline and savings are unchanged."
        )

    return SlopeBreakDiagnostic(
        detected=detected,
        threshold_temp_c=threshold_temp_c,
        cold_observation_count=n_cold,
        warm_slope_kwh_per_c=round(warm_slope, 6),
        cold_slope_kwh_per_c=round(cold_slope, 6),
        slope_ratio=round(slope_ratio, 6) if slope_ratio is not None else None,
        breakpoint_temp_c=breakpoint_temp_c,
        diagnostic_note=note,
    )
