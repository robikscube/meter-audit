"""ASHRAE Guideline 14 Annex B FSU / MDS algebraic inversion and granularity triage.

All baseline model metrics (``cvrmse_adj``, ``cvrmse_autocorr``, ``n``, ``n_prime``)
originate strictly from ``opendsm`` via ``load_opendsm_runtime()``. This module
performs only pure algebraic Annex B inversion, negative-autocorrelation clamping,
monthly-to-daily granularity-upgrade projection, and daily-aggregated hourly checks.
"""

from __future__ import annotations

import math
from typing import Any, Final

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
from scipy import stats  # type: ignore[import-untyped]

from contracts import (
    Granularity,
    MdsTriageResult,
    ProgramProfileId,
)
from modules.mv_engine._opendsm_compat import OpenDSMRuntime

ANNEX_B_FACTOR: Final[float] = 1.26
DEFAULT_UPGRADE_ASSUMED_RHO: Final[float] = 0.5
DAILY_AGGREGATED_MAX_PARAMS: Final[int] = 6

HOURLY_AUTOCORR_CAVEAT: Final[str] = (
    "Hourly algebraic Annex B FSU/MDS uses lag-1 autocorrelation adjustment "
    "n' = n(1 - rho_1)/(1 + rho_1), which understates multi-lag diurnal (24h) and "
    "weekly (168h) residual autocorrelation in hourly building models and biases hourly "
    "FSU downward. Rely on the companion daily-aggregated CV(RMSE) and daily-aggregated "
    "MDS alongside hourly diagnostics for pre-retrofit screening."
)

_PROFILE_MDS_DEFAULTS: Final[dict[ProgramProfileId, tuple[float, float, float | None]]] = {
    # profile_id -> (confidence_level, fsu_ceiling_pct, program_cliff_pct)
    "ashrae_14_2023": (0.68, 50.0, None),
    "ieso_epp_v1_2_2": (0.68, 50.0, 5.0),
    "ieso_xlerate_v3_2": (0.90, 25.0, 50.0),
    "ens_p4p": (0.68, 50.0, 10.0),
    "hq_sge_sem": (0.90, 25.0, None),
    "cpuc_nmec_v2_1": (0.90, 50.0, 10.0),
}

_GRANULARITY_ANNUAL_PERIODS: Final[dict[Granularity, int]] = {
    Granularity.MONTHLY: 12,
    Granularity.DAILY: 365,
    Granularity.HOURLY: 8760,
}


def get_profile_mds_defaults(profile_id: ProgramProfileId) -> tuple[float, float, float | None]:
    """Return ``(confidence_level, fsu_ceiling_pct, program_cliff_pct)`` for a profile."""
    return _PROFILE_MDS_DEFAULTS[profile_id]


def _resolve_effective_n_prime(
    *,
    n_baseline: int,
    n_prime_effective: float | None,
    lag1_autocorr: float | None,
) -> float:
    if n_prime_effective is not None:
        return min(float(n_baseline), max(1.0, float(n_prime_effective)))
    if lag1_autocorr is not None:
        rho_eff = max(0.0, min(0.999999, float(lag1_autocorr)))
        return min(
            float(n_baseline), max(1.0, float(n_baseline) * (1.0 - rho_eff) / (1.0 + rho_eff))
        )
    return float(n_baseline)


def _student_t_critical(confidence_level: float, df: int) -> float:
    cl = float(confidence_level)
    if not (0.0 < cl < 1.0):
        raise ValueError(f"confidence_level must lie strictly in (0, 1), got {cl}.")
    eff_df = max(1, int(df))
    t_val = float(stats.t.ppf(0.5 + cl / 2.0, eff_df))
    if not math.isfinite(t_val) or t_val <= 0.0:
        raise ValueError(f"Non-finite Student-t critical value for CL={cl}, df={eff_df}.")
    return t_val


def compute_annex_b_fsu(
    cv_rmse_pct: float,
    savings_pct: float,
    *,
    n_baseline: int,
    m_reporting: int,
    num_model_params: int = 2,
    confidence_level: float = 0.90,
    n_prime_effective: float | None = None,
    lag1_autocorr: float | None = None,
) -> tuple[float, float]:
    """Compute ASHRAE Guideline 14 Annex B Fractional Savings Uncertainty (percent).

    Returns ``(fsu_pct, t_statistic)``.
    """
    if cv_rmse_pct < 0.0 or not math.isfinite(cv_rmse_pct):
        raise ValueError(f"cv_rmse_pct must be finite and non-negative, got {cv_rmse_pct}.")
    if savings_pct <= 0.0 or not math.isfinite(savings_pct):
        raise ValueError(f"savings_pct must be finite and positive, got {savings_pct}.")
    if n_baseline < 1 or m_reporting < 1:
        raise ValueError("n_baseline and m_reporting must be positive integers.")

    n_eff = _resolve_effective_n_prime(
        n_baseline=n_baseline,
        n_prime_effective=n_prime_effective,
        lag1_autocorr=lag1_autocorr,
    )
    t_stat = _student_t_critical(confidence_level, max(1, n_baseline - num_model_params))
    radicand = (float(n_baseline) / n_eff) * (1.0 + 2.0 / n_eff) * (1.0 / float(m_reporting))
    fsu_pct = 100.0 * ANNEX_B_FACTOR * t_stat * (cv_rmse_pct / savings_pct) * math.sqrt(radicand)
    return fsu_pct, t_stat


def compute_annex_b_mds(
    cv_rmse_pct: float,
    *,
    fsu_ceiling_pct: float,
    n_baseline: int,
    m_reporting: int,
    num_model_params: int = 2,
    confidence_level: float = 0.90,
    n_prime_effective: float | None = None,
    lag1_autocorr: float | None = None,
) -> tuple[float, float]:
    """Algebraically invert ASHRAE Guideline 14 Annex B FSU to solve for MDS (``F_min`` %).

    Returns ``(mds_pct, t_statistic)``.
    """
    if cv_rmse_pct < 0.0 or not math.isfinite(cv_rmse_pct):
        raise ValueError(f"cv_rmse_pct must be finite and non-negative, got {cv_rmse_pct}.")
    if fsu_ceiling_pct <= 0.0 or not math.isfinite(fsu_ceiling_pct):
        raise ValueError(f"fsu_ceiling_pct must be finite and positive, got {fsu_ceiling_pct}.")
    if n_baseline < 1 or m_reporting < 1:
        raise ValueError("n_baseline and m_reporting must be positive integers.")

    n_eff = _resolve_effective_n_prime(
        n_baseline=n_baseline,
        n_prime_effective=n_prime_effective,
        lag1_autocorr=lag1_autocorr,
    )
    t_stat = _student_t_critical(confidence_level, max(1, n_baseline - num_model_params))
    radicand = (float(n_baseline) / n_eff) * (1.0 + 2.0 / n_eff) * (1.0 / float(m_reporting))
    mds_pct = (
        100.0 * ANNEX_B_FACTOR * t_stat * (cv_rmse_pct / fsu_ceiling_pct) * math.sqrt(radicand)
    )
    return mds_pct, t_stat


def infer_lag1_autocorr(n_baseline: int, n_prime_raw: float) -> float | None:
    """Invert ``n' = n * (1 - rho_1) / (1 + rho_1)`` to recover lag-1 autocorrelation ``rho_1``."""
    if n_baseline < 1 or not math.isfinite(n_prime_raw) or n_prime_raw <= 0.0:
        return None
    rho = (float(n_baseline) - n_prime_raw) / (float(n_baseline) + n_prime_raw)
    if not math.isfinite(rho):
        return None
    return max(-1.0, min(1.0, rho))


def extract_daily_aggregated_hourly_stats(
    *,
    hourly_metrics: Any,
    runtime: OpenDSMRuntime,
    num_model_params: int,
) -> dict[str, float] | None:
    """Aggregate an hourly ``BaselineMetrics`` DataFrame to daily totals via ``opendsm``.

    Returns deterministic daily-aggregated baseline stats suitable for persistence on
    ``BaselineModelArtifact.parameters`` (since ``HourlyModel.to_json()`` omits the raw
    hourly DataFrame).
    """
    raw_df = getattr(hourly_metrics, "df", None)
    if raw_df is None:
        raw_df = getattr(hourly_metrics, "_df", None)
    if raw_df is None or not isinstance(raw_df, pd.DataFrame) or raw_df.empty:
        return None
    if "observed" not in raw_df.columns or "predicted" not in raw_df.columns:
        return None

    valid = raw_df[
        np.isfinite(raw_df["observed"].to_numpy(dtype=float))
        & np.isfinite(raw_df["predicted"].to_numpy(dtype=float))
    ][["observed", "predicted"]]
    if valid.empty:
        return None

    daily_df = valid.resample("D").sum(min_count=1).dropna()
    n_days = len(daily_df)
    if n_days < 3:
        return None

    eff_params = min(
        max(1, num_model_params),
        DAILY_AGGREGATED_MAX_PARAMS,
        max(1, n_days - 1),
    )
    daily_bm = runtime.BaselineMetrics(df=daily_df, num_model_params=eff_params)

    daily_cv_raw = float(daily_bm.cvrmse_adj)
    daily_n = int(daily_bm.n)
    daily_n_prime_raw = float(daily_bm.n_prime)
    if (
        not math.isfinite(daily_cv_raw)
        or daily_cv_raw < 0.0
        or daily_n < 2
        or not math.isfinite(daily_n_prime_raw)
        or daily_n_prime_raw <= 0.0
    ):
        return None

    return {
        "daily_agg_cv_rmse_pct": daily_cv_raw * 100.0,
        "daily_agg_n": float(daily_n),
        "daily_agg_n_prime_raw": daily_n_prime_raw,
        "daily_agg_num_params": float(eff_params),
    }


def compute_daily_aggregated_hourly_metrics(
    *,
    hourly_metrics: Any,
    runtime: OpenDSMRuntime,
    confidence_level: float,
    fsu_ceiling_pct: float,
    num_model_params: int,
    artifact_parameters: dict[str, Any] | None = None,
) -> tuple[float | None, float | None]:
    """Compute companion daily-aggregated CV(RMSE) and MDS for an hourly baseline model.

    Uses ``runtime.BaselineMetrics`` when the hourly DataFrame is present on
    ``hourly_metrics``, or falls back to deterministic daily-aggregated stats persisted
    in ``artifact_parameters`` at fit time.
    """
    stats_dict = extract_daily_aggregated_hourly_stats(
        hourly_metrics=hourly_metrics,
        runtime=runtime,
        num_model_params=num_model_params,
    )
    if stats_dict is None and artifact_parameters is not None:
        cv_val = artifact_parameters.get("daily_agg_cv_rmse_pct")
        n_val = artifact_parameters.get("daily_agg_n")
        np_val = artifact_parameters.get("daily_agg_n_prime_raw")
        p_val = artifact_parameters.get("daily_agg_num_params", num_model_params)
        if (
            isinstance(cv_val, (int, float))
            and isinstance(n_val, (int, float))
            and isinstance(np_val, (int, float))
            and isinstance(p_val, (int, float))
            and math.isfinite(float(cv_val))
            and math.isfinite(float(n_val))
            and math.isfinite(float(np_val))
            and int(n_val) >= 2
            and float(np_val) > 0.0
        ):
            stats_dict = {
                "daily_agg_cv_rmse_pct": float(cv_val),
                "daily_agg_n": float(n_val),
                "daily_agg_n_prime_raw": float(np_val),
                "daily_agg_num_params": float(p_val),
            }

    if stats_dict is None:
        return None, None

    daily_cv_pct = stats_dict["daily_agg_cv_rmse_pct"]
    daily_n = int(stats_dict["daily_agg_n"])
    daily_n_prime_eff = min(float(daily_n), max(1.0, stats_dict["daily_agg_n_prime_raw"]))
    eff_params = min(
        max(1, int(stats_dict["daily_agg_num_params"])),
        DAILY_AGGREGATED_MAX_PARAMS,
        max(1, daily_n - 1),
    )
    daily_mds_pct, _ = compute_annex_b_mds(
        daily_cv_pct,
        fsu_ceiling_pct=fsu_ceiling_pct,
        n_baseline=daily_n,
        m_reporting=_GRANULARITY_ANNUAL_PERIODS[Granularity.DAILY],
        num_model_params=eff_params,
        confidence_level=confidence_level,
        n_prime_effective=daily_n_prime_eff,
    )
    return daily_cv_pct, daily_mds_pct


def build_mds_triage(
    *,
    profile_id: ProgramProfileId,
    granularity: Granularity,
    cv_rmse_pct: float,
    cv_rmse_autocorr_pct: float | None,
    n_baseline: int,
    n_prime_raw: float,
    num_model_params: int = 2,
    annual_baseline_mwh: float | None = None,
    target_savings_pct: float | None = None,
    daily_aggregated_cv_rmse_pct: float | None = None,
    daily_aggregated_mds_pct: float | None = None,
) -> MdsTriageResult:
    """Build a frozen ``MdsTriageResult`` for the selected compliance profile and baseline."""
    confidence_level, fsu_ceiling_pct, program_cliff_pct = get_profile_mds_defaults(profile_id)
    m_reporting = _GRANULARITY_ANNUAL_PERIODS[granularity]
    safe_params = max(1, int(num_model_params))
    safe_n_prime_raw = (
        max(1.0, float(n_prime_raw)) if math.isfinite(n_prime_raw) else float(n_baseline)
    )
    n_prime_effective = min(float(n_baseline), max(1.0, safe_n_prime_raw))
    lag1_autocorr = infer_lag1_autocorr(n_baseline, safe_n_prime_raw)

    mds_pct, t_stat = compute_annex_b_mds(
        cv_rmse_pct,
        fsu_ceiling_pct=fsu_ceiling_pct,
        n_baseline=n_baseline,
        m_reporting=m_reporting,
        num_model_params=safe_params,
        confidence_level=confidence_level,
        n_prime_effective=n_prime_effective,
    )

    mds_mwh_per_year = (
        (mds_pct / 100.0) * annual_baseline_mwh
        if annual_baseline_mwh is not None and math.isfinite(annual_baseline_mwh)
        else None
    )

    clears_mds: bool | None = None
    clears_program_cliff: bool | None = None
    if target_savings_pct is not None:
        clears_mds = target_savings_pct >= mds_pct
        if program_cliff_pct is not None:
            clears_program_cliff = target_savings_pct >= program_cliff_pct

    upgrade_to_daily_mds_pct: float | None = None
    upgrade_assumed_rho: float | None = None
    if granularity == Granularity.MONTHLY:
        upgrade_assumed_rho = DEFAULT_UPGRADE_ASSUMED_RHO
        upgrade_to_daily_mds_pct, _ = compute_annex_b_mds(
            cv_rmse_pct,
            fsu_ceiling_pct=fsu_ceiling_pct,
            n_baseline=_GRANULARITY_ANNUAL_PERIODS[Granularity.DAILY],
            m_reporting=_GRANULARITY_ANNUAL_PERIODS[Granularity.DAILY],
            num_model_params=safe_params,
            confidence_level=confidence_level,
            lag1_autocorr=upgrade_assumed_rho,
        )

    hourly_caveat = HOURLY_AUTOCORR_CAVEAT if granularity == Granularity.HOURLY else None

    return MdsTriageResult(
        profile_id=profile_id,
        granularity=granularity,
        confidence_level=confidence_level,
        fsu_ceiling_pct=fsu_ceiling_pct,
        t_statistic=t_stat,
        n_baseline=n_baseline,
        n_prime_raw=safe_n_prime_raw,
        n_prime_effective=n_prime_effective,
        m_reporting=m_reporting,
        num_model_params=safe_params,
        lag1_autocorr=lag1_autocorr,
        cv_rmse_pct=cv_rmse_pct,
        cv_rmse_autocorr_pct=cv_rmse_autocorr_pct,
        mds_pct=mds_pct,
        mds_mwh_per_year=mds_mwh_per_year,
        target_savings_pct=target_savings_pct,
        program_cliff_pct=program_cliff_pct,
        clears_mds=clears_mds,
        clears_program_cliff=clears_program_cliff,
        upgrade_to_daily_mds_pct=upgrade_to_daily_mds_pct,
        upgrade_assumed_rho=upgrade_assumed_rho,
        hourly_autocorr_caveat=hourly_caveat,
        daily_aggregated_cv_rmse_pct=daily_aggregated_cv_rmse_pct,
        daily_aggregated_mds_pct=daily_aggregated_mds_pct,
    )
