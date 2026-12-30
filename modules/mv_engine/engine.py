"""Stateless deterministic M&V 2.0 engine wrapping ``opendsm``.

Implements ``fit_baseline``, ``evaluate_fit``, and ``calculate_savings`` strictly
conforming to frozen schemas in ``contracts/``. Zero custom regression or statistical
algorithms are implemented outside ``opendsm``.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from contracts import (
    AshraeG14Thresholds,
    BaselineModelArtifact,
    CalculateSavingsInput,
    CalculateSavingsOutput,
    DataSufficiencyStatus,
    EnergyTempPoint,
    EnergyUnit,
    EvaluateFitInput,
    EvaluateFitOutput,
    FitBaselineInput,
    FitBaselineOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    SavingsResult,
    ToolStatus,
    WeatherSeries,
)
from modules.mv_engine._data_prep import (
    build_billing_dataframe,
    build_daily_dataframe,
    build_hourly_dataframe,
    build_sufficiency_report,
    calendar_month_bounds,
    extract_hourly_model_parameters,
    extract_model_parameters,
    fahrenheit_to_celsius,
    format_eemeter_warning,
    format_sufficiency_error,
    resolve_timezone,
)
from modules.mv_engine._opendsm_compat import OpenDSMRuntime, load_opendsm_runtime
from modules.mv_engine.compliance import evaluate_program_compliance
from modules.mv_engine.diagnostics import detect_cold_climate_slope_break
from modules.mv_engine.emissions import resolve_emission_factor
from modules.mv_engine.mds import (
    build_mds_triage,
    compute_daily_aggregated_hourly_metrics,
    extract_daily_aggregated_hourly_stats,
    get_profile_mds_defaults,
)
from modules.mv_engine.tariffs import calculate_tariff_breakdown

DEFAULT_CONFIDENCE_LEVEL = 0.90
DEFAULT_T_TAIL = 2


def save_baseline_artifact(artifact: BaselineModelArtifact, path: str | Path) -> Path:
    """Persist a ``BaselineModelArtifact`` deterministically as UTF-8 JSON."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    return target


def load_baseline_artifact(path: str | Path) -> BaselineModelArtifact:
    """Load and contract-validate a ``BaselineModelArtifact`` from JSON."""
    target = Path(path)
    raw = target.read_text(encoding="utf-8")
    return BaselineModelArtifact.model_validate_json(raw)


def _resolve_artifact(
    *,
    baseline_model_id: str,
    baseline_model: BaselineModelArtifact | None,
    baseline_model_path: str | None,
) -> tuple[BaselineModelArtifact | None, ToolStatus | None, str | None]:
    if baseline_model is not None:
        if baseline_model.baseline_model_id != baseline_model_id:
            return (
                None,
                ToolStatus.VALIDATION_ERROR,
                (
                    f"baseline_model.baseline_model_id '{baseline_model.baseline_model_id}' "
                    f"does not match '{baseline_model_id}'."
                ),
            )
        return baseline_model, None, None

    if baseline_model_path is None:
        return (
            None,
            ToolStatus.VALIDATION_ERROR,
            "Either baseline_model or baseline_model_path must be provided.",
        )

    try:
        artifact = load_baseline_artifact(baseline_model_path)
    except FileNotFoundError:
        return (
            None,
            ToolStatus.ERROR,
            f"Baseline model artifact file not found: '{baseline_model_path}'.",
        )
    except Exception as exc:
        return (
            None,
            ToolStatus.ERROR,
            f"Failed to load baseline model artifact from '{baseline_model_path}': {exc}",
        )

    if artifact.baseline_model_id != baseline_model_id:
        return (
            None,
            ToolStatus.VALIDATION_ERROR,
            (
                f"Loaded artifact id '{artifact.baseline_model_id}' does not match "
                f"requested baseline_model_id '{baseline_model_id}'."
            ),
        )
    return artifact, None, None


def _deserialize_opendsm_model(artifact: BaselineModelArtifact, runtime: OpenDSMRuntime) -> Any:
    if artifact.model_type == ModelType.CALTRACK_DAILY:
        return runtime.DailyModel.from_json(artifact.serialized_model_json)
    if artifact.model_type == ModelType.HOURLY_NON_SOLAR:
        return runtime.HourlyModel.from_json(artifact.serialized_model_json)
    return runtime.BillingModel.from_json(artifact.serialized_model_json)


def _deterministic_model_id(
    *,
    model_type: ModelType,
    site_id: str,
    serialized_model_json: str,
) -> str:
    digest = hashlib.sha256(serialized_model_json.encode("utf-8")).hexdigest()[:12]
    safe_site = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in site_id).strip("-")
    if not safe_site:
        safe_site = "site"
    return f"mv-{model_type.value}-{safe_site}-{digest}"


def fit_baseline(request: FitBaselineInput) -> FitBaselineOutput:
    """Train a weather-normalized pre-retrofit baseline model using ``opendsm``."""
    runtime = load_opendsm_runtime()
    try:
        tz = resolve_timezone(request.meter_series.source_timezone)
        is_electricity = request.meter_series.fuel_type == FuelType.ELECTRICITY

        is_hourly = request.model_type == ModelType.HOURLY_NON_SOLAR
        is_billing = request.model_type == ModelType.CALTRACK_BILLING

        if is_hourly:
            df, total_intervals, missing_intervals = build_hourly_dataframe(
                request.meter_series,
                request.weather_series,
                request.baseline_start,
                request.baseline_end,
                tz,
            )
            baseline_data = runtime.HourlyBaselineData(df, is_electricity_data=is_electricity)
        elif request.model_type == ModelType.CALTRACK_DAILY:
            df, total_intervals, missing_intervals = build_daily_dataframe(
                request.meter_series,
                request.weather_series,
                request.baseline_start,
                request.baseline_end,
                tz,
            )
            baseline_data = runtime.DailyBaselineData(df, is_electricity_data=is_electricity)
            model_cls = runtime.DailyModel
        else:
            df, total_intervals, missing_intervals = build_billing_dataframe(
                request.meter_series,
                request.weather_series,
                request.baseline_start,
                request.baseline_end,
                tz,
            )
            baseline_data = runtime.BillingBaselineData(df, is_electricity_data=is_electricity)
            model_cls = runtime.BillingModel

        sufficiency = build_sufficiency_report(
            baseline_data,
            total_intervals=total_intervals,
            missing_intervals=missing_intervals,
            is_billing=is_billing,
            is_hourly=is_hourly,
            window_start=request.baseline_start,
            window_end=request.baseline_end,
        )
        if not sufficiency.passed:
            return FitBaselineOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                baseline_model=None,
                error_message=format_sufficiency_error(sufficiency),
            )

        if is_hourly:
            model = runtime.HourlyModel(settings=runtime.HourlyNonSolarSettings()).fit(
                baseline_data, ignore_disqualification=False
            )
            selected_model_name, parameters = extract_hourly_model_parameters(model)
            raw_p = getattr(getattr(model, "baseline_metrics", None), "num_model_params", None)
            hourly_params = max(1, int(raw_p)) if raw_p is not None else 2
            daily_stats = extract_daily_aggregated_hourly_stats(
                hourly_metrics=getattr(model, "baseline_metrics", None),
                runtime=runtime,
                num_model_params=hourly_params,
            )
            if daily_stats is not None:
                parameters.update(daily_stats)
        else:
            model = model_cls().fit(baseline_data, ignore_disqualification=False)
            selected_model_name, parameters = extract_model_parameters(model)
        serialized_json = str(model.to_json())
        baseline_model_id = _deterministic_model_id(
            model_type=request.model_type,
            site_id=request.meter_series.site_id,
            serialized_model_json=serialized_json,
        )

        # Include any post-fit model disqualifications in training sufficiency.
        post_fit_dqs = list(getattr(model, "disqualification", []) or [])
        if post_fit_dqs:
            return FitBaselineOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                baseline_model=None,
                error_message="; ".join(format_eemeter_warning(w) for w in post_fit_dqs),
            )

        artifact = BaselineModelArtifact(
            baseline_model_id=baseline_model_id,
            site_id=request.meter_series.site_id,
            model_type=request.model_type,
            granularity=request.meter_series.granularity,
            fuel_type=request.meter_series.fuel_type,
            unit=request.meter_series.unit,
            baseline_start=request.baseline_start,
            baseline_end=request.baseline_end,
            opendsm_version=runtime.opendsm_version,
            selected_model_name=selected_model_name,
            parameters=parameters,
            serialized_model_json=serialized_json,
            training_sufficiency=sufficiency,
            fitted_at=datetime.now(UTC),
        )
        return FitBaselineOutput(status=ToolStatus.OK, baseline_model=artifact)
    except runtime.DataSufficiencyError as exc:
        return FitBaselineOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            baseline_model=None,
            error_message=str(exc) or "Baseline data failed OpenDSM sufficiency checks.",
        )
    except ValueError as exc:
        return FitBaselineOutput(
            status=ToolStatus.VALIDATION_ERROR,
            baseline_model=None,
            error_message=str(exc),
        )
    except Exception as exc:
        return FitBaselineOutput(
            status=ToolStatus.ERROR,
            baseline_model=None,
            error_message=f"Unexpected error fitting baseline model: {exc}",
        )


def _estimate_annual_baseline_mwh(
    *,
    artifact: BaselineModelArtifact,
    metrics: Any,
    explicit_annual_mwh: float | None,
) -> float | None:
    if explicit_annual_mwh is not None:
        return float(explicit_annual_mwh)
    if artifact.unit != EnergyUnit.KWH:
        return None
    obs_mean: float | None = None
    obs_stats = getattr(metrics, "observed", None)
    if obs_stats is not None:
        obs_mean = _to_finite_float(getattr(obs_stats, "mean", None))
    if obs_mean is None:
        raw_df = getattr(metrics, "df", None)
        if raw_df is None:
            raw_df = getattr(metrics, "_df", None)
        if isinstance(raw_df, pd.DataFrame) and "observed" in raw_df.columns:
            valid_obs = raw_df["observed"].dropna()
            if not valid_obs.empty:
                obs_mean = _to_finite_float(valid_obs.mean())
    if obs_mean is None or obs_mean < 0.0:
        return None
    periods_per_year = (
        12.0
        if artifact.granularity == Granularity.MONTHLY
        else 8760.0
        if artifact.granularity == Granularity.HOURLY
        else 365.0
    )
    annual_mwh = (obs_mean * periods_per_year) / 1000.0
    return annual_mwh if math.isfinite(annual_mwh) and annual_mwh >= 0.0 else None


def evaluate_fit(request: EvaluateFitInput) -> EvaluateFitOutput:
    """Evaluate a fitted ``opendsm`` baseline model against ASHRAE G14 and ProgramProfiles."""
    artifact, err_status, err_msg = _resolve_artifact(
        baseline_model_id=request.baseline_model_id,
        baseline_model=request.baseline_model,
        baseline_model_path=request.baseline_model_path,
    )
    if artifact is None:
        return EvaluateFitOutput(
            status=err_status or ToolStatus.ERROR,
            fit_result=None,
            error_message=err_msg,
        )

    runtime = load_opendsm_runtime()
    try:
        model = _deserialize_opendsm_model(artifact, runtime)
        metrics = model.baseline_metrics

        cv_rmse_raw = float(metrics.cvrmse_adj)
        nmbe_raw = float(metrics.nmbe)
        r_squared_raw = float(metrics.r_squared)
        n_obs = int(metrics.n)

        if not math.isfinite(cv_rmse_raw) or not math.isfinite(nmbe_raw):
            return EvaluateFitOutput(
                status=ToolStatus.ERROR,
                fit_result=None,
                error_message="OpenDSM baseline metrics produced non-finite CV(RMSE) or NMBE.",
            )
        if n_obs < 1:
            return EvaluateFitOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                fit_result=None,
                error_message="Baseline model has zero valid observations.",
            )

        cv_rmse_pct = cv_rmse_raw * 100.0
        nmbe_pct = nmbe_raw * 100.0
        cv_rmse_autocorr_raw = _to_finite_float(getattr(metrics, "cvrmse_autocorr", None))
        cv_rmse_autocorr_pct = (
            cv_rmse_autocorr_raw * 100.0
            if cv_rmse_autocorr_raw is not None and cv_rmse_autocorr_raw >= 0.0
            else None
        )
        n_prime_raw_val = _to_finite_float(getattr(metrics, "n_prime", None))
        n_prime_val = (
            n_prime_raw_val if n_prime_raw_val is not None and n_prime_raw_val > 0.0 else None
        )
        raw_params = getattr(metrics, "num_model_params", None)
        num_model_params = (
            max(1, int(raw_params))
            if raw_params is not None and math.isfinite(float(raw_params))
            else 2
        )

        flags: list[str] = []

        if not math.isfinite(r_squared_raw):
            r_squared = 0.0
            flags.append(
                "R-squared is undefined (intercept-only / zero prediction variance model); "
                "reported as 0.0 for finite JSON compliance."
            )
        elif 1.0 < r_squared_raw <= 1.0 + 1e-9:
            r_squared = 1.0
        else:
            r_squared = r_squared_raw

        thresholds = AshraeG14Thresholds.for_granularity(artifact.granularity)
        passes = (
            cv_rmse_pct <= thresholds.max_cv_rmse
            and abs(nmbe_pct) <= thresholds.max_abs_nmbe
            and (thresholds.min_r_squared is None or r_squared >= thresholds.min_r_squared)
        )

        if cv_rmse_pct > thresholds.max_cv_rmse:
            flags.append(
                f"CV(RMSE) ({cv_rmse_pct:.2f}%) exceeds ASHRAE Guideline 14 "
                f"{artifact.granularity.value} threshold ({thresholds.max_cv_rmse:.1f}%)."
            )
        if abs(nmbe_pct) > thresholds.max_abs_nmbe:
            flags.append(
                f"|NMBE| ({abs(nmbe_pct):.2f}%) exceeds ASHRAE Guideline 14 "
                f"{artifact.granularity.value} threshold ({thresholds.max_abs_nmbe:.1f}%)."
            )
        if r_squared < 0.70:
            flags.append(
                f"Low explanatory power: R-squared ({r_squared:.4f}) is below "
                "0.70 diagnostic guide."
            )

        for warning in getattr(model, "disqualification", []) or []:
            flags.append(f"OpenDSM disqualification: {format_eemeter_warning(warning)}")
        for warning in getattr(model, "warnings", []) or []:
            flags.append(f"OpenDSM warning: {format_eemeter_warning(warning)}")

        annual_mwh = _estimate_annual_baseline_mwh(
            artifact=artifact,
            metrics=metrics,
            explicit_annual_mwh=request.annual_baseline_mwh,
        )
        conf_level, fsu_ceiling_pct, _ = get_profile_mds_defaults(request.program_profile)
        daily_agg_cv_pct: float | None = None
        daily_agg_mds_pct: float | None = None
        if artifact.granularity == Granularity.HOURLY:
            daily_agg_cv_pct, daily_agg_mds_pct = compute_daily_aggregated_hourly_metrics(
                hourly_metrics=metrics,
                runtime=runtime,
                confidence_level=conf_level,
                fsu_ceiling_pct=fsu_ceiling_pct,
                num_model_params=num_model_params,
                artifact_parameters=artifact.parameters,
            )

        mds_triage = build_mds_triage(
            profile_id=request.program_profile,
            granularity=artifact.granularity,
            cv_rmse_pct=cv_rmse_pct,
            cv_rmse_autocorr_pct=cv_rmse_autocorr_pct,
            n_baseline=n_obs,
            n_prime_raw=n_prime_val if n_prime_val is not None else float(n_obs),
            num_model_params=num_model_params,
            annual_baseline_mwh=annual_mwh,
            target_savings_pct=request.target_savings_pct,
            daily_aggregated_cv_rmse_pct=daily_agg_cv_pct,
            daily_aggregated_mds_pct=daily_agg_mds_pct,
        )

        program_verdict = evaluate_program_compliance(
            profile_id=request.program_profile,
            granularity=artifact.granularity,
            cv_rmse_pct=cv_rmse_pct,
            nmbe_pct=nmbe_pct,
            r_squared=r_squared,
            n_observations=n_obs,
            observed_days=artifact.training_sufficiency.observed_days,
            missing_interval_pct=artifact.training_sufficiency.missing_interval_pct,
            mds_triage=mds_triage,
            target_savings_pct=request.target_savings_pct,
            annual_baseline_mwh=annual_mwh,
            nre_excluded_pct=request.nre_excluded_pct,
            iv_coverage_pct=request.iv_coverage_pct,
            excluded_data_pct=request.excluded_data_pct,
            has_net_export_solar=request.has_net_export_solar,
        )

        fit_result = GoodnessOfFitResult(
            baseline_model_id=artifact.baseline_model_id,
            granularity=artifact.granularity,
            cv_rmse=cv_rmse_pct,
            nmbe=nmbe_pct,
            r_squared=r_squared,
            n_observations=n_obs,
            thresholds=thresholds,
            passes_ashrae_g14=passes,
            diagnostic_flags=tuple(flags),
            cv_rmse_autocorr=cv_rmse_autocorr_pct,
            n_prime=n_prime_val,
            program_verdict=program_verdict,
            mds_triage=mds_triage,
        )
        return EvaluateFitOutput(status=ToolStatus.OK, fit_result=fit_result)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return EvaluateFitOutput(
            status=ToolStatus.ERROR,
            fit_result=None,
            error_message=(
                f"Failed to evaluate baseline model '{artifact.baseline_model_id}': {exc}"
            ),
        )
    except Exception as exc:
        return EvaluateFitOutput(
            status=ToolStatus.ERROR,
            fit_result=None,
            error_message=f"Unexpected error evaluating baseline fit: {exc}",
        )


def _build_monthly_comparison(pred_df: pd.DataFrame) -> tuple[MonthlyComparisonRow, ...]:
    valid = pred_df[np.isfinite(pred_df["observed"]) & np.isfinite(pred_df["predicted"])].copy()
    if valid.empty:
        raise ValueError("Prediction output has no finite (observed, predicted) pairs.")

    valid["__ym__"] = list(zip(valid.index.year, valid.index.month, strict=True))
    rows: list[MonthlyComparisonRow] = []
    for (year, month), group in valid.groupby("__ym__", sort=True):
        period_start, period_end = calendar_month_bounds(int(year), int(month))
        counterfactual = float(group["predicted"].sum())
        actual = float(group["observed"].sum())
        avoided = counterfactual - actual
        temp_series = group["temperature"].dropna()
        avg_temp_c = (
            fahrenheit_to_celsius(float(temp_series.mean())) if not temp_series.empty else None
        )
        rows.append(
            MonthlyComparisonRow(
                period_start=period_start,
                period_end=period_end,
                counterfactual_kwh=counterfactual,
                actual_kwh=actual,
                avoided_kwh=avoided,
                avg_temperature_c=avg_temp_c,
            )
        )
    return tuple(rows)


def _to_finite_float(value: Any) -> float | None:
    if value is None:
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _build_reporting_data(
    artifact: BaselineModelArtifact,
    model: Any,
    post_meter_series: MeterSeries,
    post_weather_series: WeatherSeries,
    runtime: OpenDSMRuntime,
) -> tuple[Any, Any]:
    model_tz_name = str(getattr(model, "baseline_timezone", None) or "UTC")
    tz = resolve_timezone(model_tz_name)
    is_electricity = post_meter_series.fuel_type == FuelType.ELECTRICITY

    if artifact.model_type == ModelType.HOURLY_NON_SOLAR:
        df, _, _ = build_hourly_dataframe(
            post_meter_series,
            post_weather_series,
            None,
            None,
            tz,
        )
        return (
            runtime.HourlyReportingData(df, is_electricity_data=is_electricity),
            runtime.ModelChoice.HOURLY,
        )
    if artifact.model_type == ModelType.CALTRACK_DAILY:
        df, _, _ = build_daily_dataframe(
            post_meter_series,
            post_weather_series,
            None,
            None,
            tz,
        )
        return (
            runtime.DailyReportingData(df, is_electricity_data=is_electricity),
            runtime.ModelChoice.DAILY,
        )
    df, _, _ = build_billing_dataframe(
        post_meter_series,
        post_weather_series,
        None,
        None,
        tz,
    )
    return (
        runtime.BillingReportingData(df, is_electricity_data=is_electricity),
        runtime.ModelChoice.BILLING,
    )


def predict_counterfactual_points(
    baseline_model: BaselineModelArtifact,
    post_meter_series: MeterSeries,
    post_weather_series: WeatherSeries,
) -> tuple[EnergyTempPoint, ...]:
    """Predict post-retrofit counterfactual scatter points directly via ``opendsm``.

    Never refits the baseline model or alters ``opendsm`` predictions. Enforces
    fail-closed checks for baseline training sufficiency, metadata compatibility,
    actual (non-TMY) reporting weather, and OpenDSM reporting disqualifications.
    """
    if (
        not baseline_model.training_sufficiency.passed
        or baseline_model.training_sufficiency.status == DataSufficiencyStatus.FAIL
    ):
        raise ValueError(
            f"Baseline model '{baseline_model.baseline_model_id}' failed training sufficiency "
            "(fail-closed guardrail). "
            + format_sufficiency_error(baseline_model.training_sufficiency)
        )

    if post_meter_series.granularity != baseline_model.granularity:
        raise ValueError(
            f"post_meter_series granularity '{post_meter_series.granularity}' "
            f"does not match baseline model granularity '{baseline_model.granularity}'."
        )
    if post_weather_series.granularity != baseline_model.granularity:
        raise ValueError(
            f"post_weather_series granularity '{post_weather_series.granularity}' "
            f"does not match baseline model granularity '{baseline_model.granularity}'."
        )
    if post_meter_series.fuel_type != baseline_model.fuel_type:
        raise ValueError(
            f"post_meter_series fuel_type '{post_meter_series.fuel_type}' "
            f"does not match baseline model fuel_type '{baseline_model.fuel_type}'."
        )
    if post_meter_series.unit != baseline_model.unit:
        raise ValueError(
            f"post_meter_series unit '{post_meter_series.unit}' "
            f"does not match baseline model unit '{baseline_model.unit}'."
        )
    if post_weather_series.is_tmy:
        raise ValueError(
            "post_weather_series must contain actual historical reporting-period weather, "
            "not TMY data (is_tmy=True)."
        )

    runtime = load_opendsm_runtime()
    model = _deserialize_opendsm_model(baseline_model, runtime)
    reporting_data, _ = _build_reporting_data(
        baseline_model,
        model,
        post_meter_series,
        post_weather_series,
        runtime,
    )

    if getattr(reporting_data, "disqualification", None):
        reasons = [format_eemeter_warning(w) for w in reporting_data.disqualification]
        raise ValueError("; ".join(reasons))

    pred_df = model.predict(reporting_data, ignore_disqualification=False)

    observed_arr = pred_df["observed"].to_numpy()
    temp_arr = pred_df["temperature"].to_numpy()
    pred_arr = pred_df["predicted"].to_numpy()

    points: list[EnergyTempPoint] = []
    for ts, obs_raw, temp_raw, pred_raw in zip(
        pred_df.index,
        observed_arr,
        temp_arr,
        pred_arr,
        strict=True,
    ):
        ts_pd = pd.Timestamp(ts)
        ts_utc = (
            ts_pd.tz_localize(UTC).to_pydatetime()
            if ts_pd.tzinfo is None
            else ts_pd.tz_convert(UTC).to_pydatetime()
        )
        temp_f = _to_finite_float(temp_raw)
        temp_c = fahrenheit_to_celsius(temp_f) if temp_f is not None else None
        if temp_c is not None and not math.isfinite(temp_c):
            temp_c = None
        points.append(
            EnergyTempPoint(
                period="post",
                timestamp=ts_utc,
                observed_value=_to_finite_float(obs_raw),
                temperature_c=temp_c,
                counterfactual_value=_to_finite_float(pred_raw),
            )
        )

    points.sort(key=lambda pt: pt.timestamp)
    for idx in range(1, len(points)):
        if points[idx].timestamp <= points[idx - 1].timestamp:
            raise ValueError(
                "OpenDSM prediction index contains duplicate/non-increasing UTC timestamp "
                f"at {points[idx].timestamp.isoformat()}."
            )
    return tuple(points)


def calculate_savings(request: CalculateSavingsInput) -> CalculateSavingsOutput:
    """Compute weather-normalized counterfactual savings and uncertainty via ``opendsm``."""
    artifact, err_status, err_msg = _resolve_artifact(
        baseline_model_id=request.baseline_model_id,
        baseline_model=request.baseline_model,
        baseline_model_path=request.baseline_model_path,
    )
    if artifact is None:
        return CalculateSavingsOutput(
            status=err_status or ToolStatus.ERROR,
            savings=None,
            error_message=err_msg,
        )

    # Section 8 hard fail-closed guardrail: never emit counterfactual, savings,
    # cost, or CO2 figures from a partial or disqualified baseline artifact.
    if (
        not artifact.training_sufficiency.passed
        or artifact.training_sufficiency.status == DataSufficiencyStatus.FAIL
    ):
        return CalculateSavingsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            savings=None,
            error_message=(
                f"Baseline model '{artifact.baseline_model_id}' failed training sufficiency "
                "(fail-closed guardrail). "
                + format_sufficiency_error(artifact.training_sufficiency)
            ),
        )

    if request.post_meter_series.granularity != artifact.granularity:
        return CalculateSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            savings=None,
            error_message=(
                f"post_meter_series granularity '{request.post_meter_series.granularity}' "
                f"does not match baseline model granularity '{artifact.granularity}'."
            ),
        )
    if request.post_meter_series.fuel_type != artifact.fuel_type:
        return CalculateSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            savings=None,
            error_message=(
                f"post_meter_series fuel_type '{request.post_meter_series.fuel_type}' "
                f"does not match baseline model fuel_type '{artifact.fuel_type}'."
            ),
        )
    if request.post_meter_series.unit != artifact.unit:
        return CalculateSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            savings=None,
            error_message=(
                f"post_meter_series unit '{request.post_meter_series.unit}' "
                f"does not match baseline model unit '{artifact.unit}'."
            ),
        )

    runtime = load_opendsm_runtime()
    try:
        model = _deserialize_opendsm_model(artifact, runtime)
        reporting_data, data_frequency = _build_reporting_data(
            artifact,
            model,
            request.post_meter_series,
            request.post_weather_series,
            runtime,
        )

        if getattr(reporting_data, "disqualification", None):
            reasons = [format_eemeter_warning(w) for w in reporting_data.disqualification]
            return CalculateSavingsOutput(
                status=ToolStatus.INSUFFICIENT_DATA,
                savings=None,
                error_message="; ".join(reasons),
            )

        pred_df = model.predict(reporting_data, ignore_disqualification=False)
        rm = runtime.ReportingMetrics(
            baseline_metrics=model.baseline_metrics,
            reporting_df=pred_df,
            data_frequency=data_frequency,
            confidence_level=DEFAULT_CONFIDENCE_LEVEL,
            t_tail=DEFAULT_T_TAIL,
        )

        counterfactual = float(rm.predicted_sum)
        actual = float(rm.observed_sum)
        avoided = float(rm.savings)
        total_unc_raw = rm.total_savings_uncertainty

        if total_unc_raw is None or not math.isfinite(float(total_unc_raw)):
            return CalculateSavingsOutput(
                status=ToolStatus.ERROR,
                savings=None,
                error_message="OpenDSM ReportingMetrics returned non-finite savings uncertainty.",
            )
        total_unc = abs(float(total_unc_raw))

        if counterfactual == 0.0:
            return CalculateSavingsOutput(
                status=ToolStatus.ERROR,
                savings=None,
                error_message="Counterfactual energy sum is zero; cannot compute percentages.",
            )

        monthly_rows = _build_monthly_comparison(pred_df)
        valid_idx = pred_df[
            np.isfinite(pred_df["observed"]) & np.isfinite(pred_df["predicted"])
        ].index
        reporting_start = valid_idx.min().date()
        reporting_end = valid_idx.max().date()
        if reporting_end <= reporting_start:
            reporting_end = monthly_rows[-1].period_end

        savings_pct = (avoided / counterfactual) * 100.0
        uncertainty_pct = (total_unc / abs(counterfactual)) * 100.0
        statistically_significant = abs(avoided) > total_unc

        energy_cost_saved: float | None = None
        demand_cost_saved: float | None = None
        carbon_levy_saved: float | None = None
        demand_billing_unit = None
        currency = None
        cost_saved: float | None = None
        tariff_id: str | None = None
        if request.tariff_schedule is not None:
            breakdown = calculate_tariff_breakdown(
                tariff=request.tariff_schedule,
                monthly_comparison=monthly_rows,
                baseline_peak_kw=request.baseline_peak_kw,
                reporting_peak_kw=request.reporting_peak_kw,
                baseline_peak_kva=request.baseline_peak_kva,
                reporting_peak_kva=request.reporting_peak_kva,
                meter_unit=artifact.unit,
            )
            energy_cost_saved = breakdown.energy_cost_saved
            demand_cost_saved = breakdown.demand_cost_saved
            carbon_levy_saved = breakdown.carbon_levy_saved
            cost_saved = breakdown.total_cost_saved
            demand_billing_unit = breakdown.demand_billing_unit
            currency = request.tariff_schedule.currency
            tariff_id = request.tariff_schedule.tariff_id
        else:
            cost_saved = (
                avoided * request.rate_per_kwh if request.rate_per_kwh is not None else None
            )

        effective_co2_factor, emission_meta = resolve_emission_factor(
            region_code=request.emission_region_code,
            user_override_kg_per_kwh=request.co2_factor_kg_per_kwh,
            factor_basis=request.emission_factor_basis,
        )
        co2_saved_kg = avoided * effective_co2_factor if effective_co2_factor is not None else None

        # Flag-only extreme-cold heat-pump switchover diagnostic (never alters opendsm math).
        slope_break_diagnostic = (
            detect_cold_climate_slope_break(pred_df)
            if request.check_cold_climate_slope_break
            else None
        )

        result = SavingsResult(
            baseline_model_id=artifact.baseline_model_id,
            reporting_start=reporting_start,
            reporting_end=reporting_end,
            unit=artifact.unit,
            counterfactual_kwh=counterfactual,
            actual_kwh=actual,
            avoided_kwh=avoided,
            savings_pct=savings_pct,
            uncertainty_pct=uncertainty_pct,
            confidence_level=DEFAULT_CONFIDENCE_LEVEL,
            statistically_significant=statistically_significant,
            rate_per_kwh=request.rate_per_kwh,
            co2_factor_kg_per_kwh=effective_co2_factor,
            cost_saved=cost_saved,
            currency=currency,
            co2_saved_kg=co2_saved_kg,
            energy_cost_saved=energy_cost_saved,
            demand_cost_saved=demand_cost_saved,
            carbon_levy_saved=carbon_levy_saved,
            demand_billing_unit=demand_billing_unit,
            tariff_id=tariff_id,
            emission_factor_metadata=emission_meta,
            slope_break_diagnostic=slope_break_diagnostic,
            manual_nra_entries=request.manual_nra_entries,
            monthly_comparison=monthly_rows,
        )
        return CalculateSavingsOutput(status=ToolStatus.OK, savings=result)
    except runtime.DisqualifiedModelError as exc:
        return CalculateSavingsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            savings=None,
            error_message=str(exc),
        )
    except runtime.DataSufficiencyError as exc:
        return CalculateSavingsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            savings=None,
            error_message=str(exc),
        )
    except ValueError as exc:
        return CalculateSavingsOutput(
            status=ToolStatus.VALIDATION_ERROR,
            savings=None,
            error_message=str(exc),
        )
    except Exception as exc:
        return CalculateSavingsOutput(
            status=ToolStatus.ERROR,
            savings=None,
            error_message=f"Unexpected error calculating savings: {exc}",
        )
