"""Non-destructive statistical Non-Routine Event (NRE) screening via ``ruptures`` PELT.

All post-retrofit residuals (``actual - counterfactual_prediction``) originate strictly
from the deserialized ``opendsm`` baseline artifact. Detected change points are returned
as flag-only diagnostics and NEVER alter verified ``opendsm`` savings.
"""

from __future__ import annotations

import math
from typing import Final

import numpy as np
import ruptures as rpt  # type: ignore[import-untyped]

from contracts import (
    DataSufficiencyStatus,
    DetectNreInput,
    DetectNreOutput,
    FuelType,
    Granularity,
    ModelType,
    NreChangePoint,
    NreDetectionResult,
    NreMethod,
    NreSeverity,
    ToolStatus,
)
from modules.mv_engine._data_prep import (
    build_billing_dataframe,
    build_daily_dataframe,
    build_hourly_dataframe,
    format_eemeter_warning,
    resolve_timezone,
)
from modules.mv_engine._opendsm_compat import load_opendsm_runtime
from modules.mv_engine.engine import _deserialize_opendsm_model, _resolve_artifact

_MAD_TO_SIGMA: Final[float] = 1.4826
_METHOD_TO_MODEL: Final[dict[NreMethod, str]] = {
    "pelt_l2": "l2",
    "pelt_l1": "l1",
    "pelt_rbf": "rbf",
}


def _classify_severity(abs_z: float) -> NreSeverity:
    if abs_z >= 3.0:
        return "high"
    if abs_z >= 1.5:
        return "moderate"
    return "low"


def _default_min_segment_size(granularity: Granularity) -> int:
    if granularity == Granularity.HOURLY:
        return 168
    return 14 if granularity == Granularity.DAILY else 2


def _baseline_rmse(model: object, predicted: np.ndarray) -> float:
    metrics = getattr(model, "baseline_metrics", None)
    if metrics is None:
        return 0.0
    rmse_adj = float(getattr(metrics, "rmse_adj", math.nan))
    if math.isfinite(rmse_adj) and rmse_adj > 1e-12:
        return rmse_adj
    cvrmse = float(getattr(metrics, "cvrmse_adj", math.nan))
    obs_mean = float(getattr(metrics, "observed_mean", math.nan))
    if not math.isfinite(obs_mean) and predicted.size > 0:
        obs_mean = float(np.mean(np.abs(predicted)))
    if math.isfinite(cvrmse) and math.isfinite(obs_mean):
        fallback = abs(cvrmse * obs_mean)
        if fallback > 1e-12:
            return fallback
    return 0.0


def _robust_residual_scale(
    residuals: np.ndarray,
    predicted: np.ndarray,
    model: object,
) -> float:
    median = float(np.median(residuals))
    mad = float(np.median(np.abs(residuals - median)))
    sigma = _MAD_TO_SIGMA * mad
    if math.isfinite(sigma) and sigma > 1e-12:
        return sigma
    return _baseline_rmse(model, predicted)


def detect_nre(request: DetectNreInput) -> DetectNreOutput:
    """Detect potential Non-Routine Events in post-retrofit ``opendsm`` residuals via PELT."""
    artifact, err_status, err_msg = _resolve_artifact(
        baseline_model_id=request.baseline_model_id,
        baseline_model=request.baseline_model,
        baseline_model_path=request.baseline_model_path,
    )
    if artifact is None:
        return DetectNreOutput(
            status=err_status or ToolStatus.ERROR,
            nre_result=None,
            error_message=err_msg,
        )

    # Hard fail-closed guardrail: never screen residuals from a disqualified baseline.
    if (
        not artifact.training_sufficiency.passed
        or artifact.training_sufficiency.status == DataSufficiencyStatus.FAIL
    ):
        guidance = artifact.training_sufficiency.remediation_guidance
        suffix = f" {guidance}" if guidance else ""
        return DetectNreOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            nre_result=None,
            error_message=(
                f"Baseline model '{artifact.baseline_model_id}' failed training sufficiency "
                f"and cannot be used for NRE detection.{suffix}"
            ),
        )

    if request.post_meter_series.granularity != artifact.granularity:
        return DetectNreOutput(
            status=ToolStatus.VALIDATION_ERROR,
            nre_result=None,
            error_message=(
                f"post_meter_series granularity '{request.post_meter_series.granularity}' "
                f"does not match baseline model granularity '{artifact.granularity}'."
            ),
        )
    if request.post_meter_series.fuel_type != artifact.fuel_type:
        return DetectNreOutput(
            status=ToolStatus.VALIDATION_ERROR,
            nre_result=None,
            error_message=(
                f"post_meter_series fuel_type '{request.post_meter_series.fuel_type}' "
                f"does not match baseline model fuel_type '{artifact.fuel_type}'."
            ),
        )
    if request.post_meter_series.unit != artifact.unit:
        return DetectNreOutput(
            status=ToolStatus.VALIDATION_ERROR,
            nre_result=None,
            error_message=(
                f"post_meter_series unit '{request.post_meter_series.unit}' "
                f"does not match baseline model unit '{artifact.unit}'."
            ),
        )

    runtime = load_opendsm_runtime()
    try:
        model = _deserialize_opendsm_model(artifact, runtime)
        model_tz_name = str(getattr(model, "baseline_timezone", None) or "UTC")
        tz = resolve_timezone(model_tz_name)
        is_electricity = request.post_meter_series.fuel_type == FuelType.ELECTRICITY

        if artifact.model_type == ModelType.HOURLY_NON_SOLAR:
            df, _, _ = build_hourly_dataframe(
                request.post_meter_series,
                request.post_weather_series,
                None,
                None,
                tz,
            )
            reporting_data = runtime.HourlyReportingData(df, is_electricity_data=is_electricity)
        elif artifact.model_type == ModelType.CALTRACK_DAILY:
            df, _, _ = build_daily_dataframe(
                request.post_meter_series,
                request.post_weather_series,
                None,
                None,
                tz,
            )
            reporting_data = runtime.DailyReportingData(df, is_electricity_data=is_electricity)
        else:
            df, _, _ = build_billing_dataframe(
                request.post_meter_series,
                request.post_weather_series,
                None,
                None,
                tz,
            )
            reporting_data = runtime.BillingReportingData(df, is_electricity_data=is_electricity)

        if getattr(reporting_data, "disqualification", None):
            reasons = [format_eemeter_warning(w) for w in reporting_data.disqualification]
            return DetectNreOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                nre_result=None,
                error_message="; ".join(reasons),
            )

        pred_df = model.predict(reporting_data, ignore_disqualification=False)
        valid = pred_df[np.isfinite(pred_df["observed"]) & np.isfinite(pred_df["predicted"])]
        if valid.empty:
            return DetectNreOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                nre_result=None,
                error_message=(
                    "No finite (observed, predicted) post-retrofit pairs for NRE screening."
                ),
            )

        dates = [ts.date() for ts in valid.index]
        observed = valid["observed"].to_numpy(dtype=float)
        predicted = valid["predicted"].to_numpy(dtype=float)
        residuals = observed - predicted
        n_obs = len(residuals)

        min_size = request.min_segment_size or _default_min_segment_size(artifact.granularity)
        penalty_value = float(request.penalty_multiplier) * math.log(max(n_obs, 2))
        if penalty_value <= 0.0:
            penalty_value = float(request.penalty_multiplier)

        if n_obs < 2 * min_size:
            result = NreDetectionResult(
                baseline_model_id=artifact.baseline_model_id,
                granularity=artifact.granularity,
                method=request.method,
                penalty_value=penalty_value,
                min_segment_size=min_size,
                n_observations=n_obs,
                change_points=(),
                nre_detected=False,
                diagnostic_summary=(
                    f"Insufficient post-retrofit observations ({n_obs}) for PELT segmentation "
                    f"with min_segment_size={min_size} (requires at least {2 * min_size}). "
                    "No Non-Routine Events flagged."
                ),
            )
            return DetectNreOutput(status=ToolStatus.OK, nre_result=result)

        sigma = _robust_residual_scale(residuals, predicted, model)
        if sigma <= 1e-12:
            result = NreDetectionResult(
                baseline_model_id=artifact.baseline_model_id,
                granularity=artifact.granularity,
                method=request.method,
                penalty_value=penalty_value,
                min_segment_size=min_size,
                n_observations=n_obs,
                change_points=(),
                nre_detected=False,
                diagnostic_summary=(
                    f"Post-retrofit residuals across {n_obs} observations have near-zero variance; "
                    "no Non-Routine Events detected."
                ),
            )
            return DetectNreOutput(status=ToolStatus.OK, nre_result=result)

        median = float(np.median(residuals))
        standardized = (residuals - median) / sigma
        cost_model = _METHOD_TO_MODEL[request.method]

        algo = rpt.Pelt(model=cost_model, min_size=min_size, jump=1).fit(standardized)
        raw_bkps = [int(b) for b in algo.predict(pen=penalty_value)]
        interior_bkps = [b for b in raw_bkps if 0 < b < n_obs]

        boundaries = [0, *interior_bkps, n_obs]
        change_points: list[NreChangePoint] = []
        unit_label = artifact.unit.value
        period_label = (
            "hour"
            if artifact.granularity == Granularity.HOURLY
            else "day"
            if artifact.granularity == Granularity.DAILY
            else "billing period"
        )

        # Scale z-scores against uncontaminated pre-retrofit baseline RMSE (rmse_adj)
        # when available, so sustained regime shifts do not inflate MAD and mask severity.
        z_scale = _baseline_rmse(model, predicted)
        if z_scale <= 1e-12:
            z_scale = sigma

        for idx_pos, bp in enumerate(interior_bkps):
            prev_start = boundaries[idx_pos]
            next_end = boundaries[idx_pos + 2]
            pre_seg = residuals[prev_start:bp]
            post_seg = residuals[bp:next_end]
            pre_mean = float(np.mean(pre_seg))
            post_mean = float(np.mean(post_seg))
            mean_shift = post_mean - pre_mean
            z_score = mean_shift / z_scale
            severity = _classify_severity(abs(z_score))
            direction = "increase" if mean_shift > 0 else "decrease"
            change_date = dates[bp]
            seg_start = dates[prev_start]
            seg_end = dates[next_end - 1]
            explanation = (
                f"Detected {severity}-severity residual shift on {change_date.isoformat()} "
                f"({direction} of {abs(mean_shift):.2f} {unit_label}/{period_label}, "
                f"z={z_score:+.2f}; pre-mean {pre_mean:+.2f} vs. post-mean {post_mean:+.2f}). "
                "Flag-only diagnostic: verified opendsm savings are unchanged."
            )
            change_points.append(
                NreChangePoint(
                    index=bp,
                    change_date=change_date,
                    segment_start=seg_start,
                    segment_end=seg_end,
                    pre_mean_residual=pre_mean,
                    post_mean_residual=post_mean,
                    mean_shift=mean_shift,
                    z_score=z_score,
                    severity=severity,
                    explanation=explanation,
                )
            )

        nre_detected = len(change_points) > 0
        if nre_detected:
            cp_dates = ", ".join(cp.change_date.isoformat() for cp in change_points)
            max_sev = max(
                (cp.severity for cp in change_points),
                key=lambda s: {"low": 1, "moderate": 2, "high": 3}[s],
            )
            summary = (
                f"Detected {len(change_points)} potential Non-Routine Event(s) "
                f"(max severity: {max_sev}) using {request.method} on {n_obs} observations "
                f"at date(s): {cp_dates}. Engineering review recommended; "
                "verified opendsm savings are not altered."
            )
        else:
            summary = (
                f"No statistically significant Non-Routine Events detected across {n_obs} "
                f"post-retrofit observations using {request.method} "
                f"(penalty={penalty_value:.2f}, min_segment_size={min_size})."
            )

        result = NreDetectionResult(
            baseline_model_id=artifact.baseline_model_id,
            granularity=artifact.granularity,
            method=request.method,
            penalty_value=penalty_value,
            min_segment_size=min_size,
            n_observations=n_obs,
            change_points=tuple(change_points),
            nre_detected=nre_detected,
            diagnostic_summary=summary,
        )
        return DetectNreOutput(status=ToolStatus.OK, nre_result=result)
    except runtime.DisqualifiedModelError as exc:
        return DetectNreOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            nre_result=None,
            error_message=str(exc),
        )
    except runtime.DataSufficiencyError as exc:
        return DetectNreOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            nre_result=None,
            error_message=str(exc),
        )
    except ValueError as exc:
        return DetectNreOutput(
            status=ToolStatus.VALIDATION_ERROR,
            nre_result=None,
            error_message=str(exc),
        )
    except Exception as exc:
        return DetectNreOutput(
            status=ToolStatus.ERROR,
            nre_result=None,
            error_message=f"Unexpected error detecting Non-Routine Events: {exc}",
        )
