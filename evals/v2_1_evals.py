"""Gate 2.1 (v2.1.0) real-data evaluations: Eval 7 & Eval 8.

- Eval 7: Hourly AMI OpenDSM parity (``max_delta <= 1e-6``) + hourly weather alignment
  against real ``evals/datasets/raw/opendsm/hourly_data_0.parquet``, plus PRD Section 9
  stuck-at-zero / meter-dropout detection against real Syracuse Figshare ``27155988``
  unit ``341_1`` (``daily_341_1_before.csv``).
- Eval 8: Dual-fuel net site accounting, EN & FR 100% numeric grounding (including
  dual-fuel net summary, Manual NRA appendix, cold-climate slope-break diagnostic, and
  ISO 50015 / IPMVP Option C compliance checklist), byte-for-byte deterministic ZIP
  evidence bundle + independent per-entry SHA-256 manifest verification, and HTTP 403
  ``NOT_AUDIT_READY`` refusal across ``/api/export/pdf``,
  ``/api/export/evidence-bundle``, and ``/api/export/retscreen``.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import tempfile
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json_bytes(data: Any) -> bytes:
    return json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _load_daily_csv_contracts(
    csv_path: Path,
    *,
    series_id: str,
    site_id: str,
    fuel_type: str = "electricity",
    value_column: str = "kwh",
) -> tuple[Any, Any]:
    """Load a prepared daily CSV containing ``date``, value, and ``outdoor_temp_c``."""
    from contracts import (
        EnergyUnit,
        FuelType,
        Granularity,
        MeterPoint,
        MeterSeries,
        WeatherPoint,
        WeatherSeries,
        WeatherStationMetadata,
    )

    meter_points: list[MeterPoint] = []
    weather_points: list[WeatherPoint] = []
    dates: list[date] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or value_column not in reader.fieldnames:
            raise ValueError(f"CSV missing '{value_column}': {csv_path}")
        for row in reader:
            raw_d = (row.get("date") or "").strip()
            if not raw_d:
                continue
            d = date.fromisoformat(raw_d[:10])
            ts = datetime(d.year, d.month, d.day, tzinfo=UTC)
            raw_v = (row.get(value_column) or "").strip()
            raw_t = (row.get("outdoor_temp_c") or "").strip()
            val = float(raw_v) if raw_v else None
            if val is not None and (not math.isfinite(val) or val < 0.0):
                val = None
            temp_c = float(raw_t) if raw_t else None
            if temp_c is not None and not math.isfinite(temp_c):
                temp_c = None
            meter_points.append(MeterPoint(timestamp=ts, value=val))
            weather_points.append(WeatherPoint(timestamp=ts, temperature_c=temp_c))
            dates.append(d)

    missing_t = sum(1 for wp in weather_points if wp.temperature_c is None)
    meter = MeterSeries(
        series_id=series_id,
        site_id=site_id,
        fuel_type=FuelType(fuel_type),
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(meter_points),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-{series_id}",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id=f"DATASET-{csv_path.stem}",
            latitude=41.8781,
            longitude=-87.6298,
            attribution=f"Observed outdoor_temp_c from {csv_path.name}",
        ),
        start_date=min(dates),
        end_date=max(dates) + timedelta(days=1),
        points=tuple(weather_points),
        missing_temperature_count=missing_t,
        missing_temperature_pct=round((missing_t / len(weather_points)) * 100.0, 4),
    )
    return meter, weather


def verify_evidence_bundle_zip(zip_path: Path) -> tuple[bool, list[str], dict[str, Any]]:
    """Independently verify every ZIP entry SHA-256 and ``manifest_sha256``."""
    errors: list[str] = []
    info: dict[str, Any] = {"entries_verified": 0}
    if not zip_path.is_file():
        return False, [f"ZIP file not found: {zip_path}"], info

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        if "manifest.json" not in names:
            return False, ["manifest.json missing from evidence bundle ZIP."], info

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        recorded_manifest_sha = manifest.get("manifest_sha256")
        if not isinstance(recorded_manifest_sha, str) or len(recorded_manifest_sha) != 64:
            errors.append("manifest.json missing valid 64-char manifest_sha256.")
        else:
            without_digest = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
            recomputed_manifest_sha = _sha256_bytes(_canonical_json_bytes(without_digest))
            if recomputed_manifest_sha != recorded_manifest_sha:
                errors.append(
                    f"manifest_sha256 mismatch: expected {recorded_manifest_sha}, "
                    f"recomputed {recomputed_manifest_sha}."
                )
            info["manifest_sha256"] = recorded_manifest_sha

        entries = manifest.get("entries", [])
        if not entries:
            errors.append("manifest.json contains zero entries.")

        manifest_paths: set[str] = set()
        for entry in entries:
            rel_path = str(entry.get("relative_path", ""))
            expected_sha = str(entry.get("sha256", ""))
            expected_size = int(entry.get("size_bytes", -1))
            manifest_paths.add(rel_path)
            if rel_path not in names:
                errors.append(f"Manifest entry missing from ZIP: {rel_path}")
                continue
            payload = zf.read(rel_path)
            actual_sha = _sha256_bytes(payload)
            if actual_sha != expected_sha:
                errors.append(
                    f"SHA-256 mismatch for {rel_path}: manifest={expected_sha}, "
                    f"actual={actual_sha}."
                )
            if len(payload) != expected_size:
                errors.append(
                    f"Size mismatch for {rel_path}: manifest={expected_size}, "
                    f"actual={len(payload)}."
                )
            info["entries_verified"] = int(info["entries_verified"]) + 1

        extra_in_zip = sorted(set(names) - manifest_paths - {"manifest.json"})
        if extra_in_zip:
            errors.append(f"Unmanifested ZIP entries found: {extra_in_zip}")

    return len(errors) == 0, errors, info


def run_eval7_hourly_and_zero_dropout(
    *,
    cache_dir: Path = CACHE_ROOT,
    raw_dir: Path = RAW_ROOT,
    tol: float = 1e-6,
    meter_id: int = 110596,
) -> EvalCaseResult:
    """Eval 7: Hourly AMI OpenDSM parity + PRD Section 9 Syracuse 341_1 zero-dropout gate."""
    import numpy as np
    import pandas as pd  # type: ignore[import-untyped]

    from contracts import (
        CalculateSavingsInput,
        EnergyUnit,
        EvaluateFitInput,
        FitBaselineInput,
        FuelType,
        Granularity,
        MeterPoint,
        MeterSeries,
        ModelType,
        ToolStatus,
        WeatherPoint,
        WeatherSeries,
        WeatherStationMetadata,
    )
    from modules.ingestion import profile_meter_file
    from modules.mv_engine import calculate_savings, evaluate_fit, fit_baseline
    from modules.mv_engine._data_prep import celsius_to_fahrenheit, fahrenheit_to_celsius
    from modules.mv_engine._opendsm_compat import load_opendsm_runtime

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    parquet_path = raw_dir / "opendsm" / "hourly_data_0.parquet"
    syr_csv = cache_dir / "syracuse" / "daily_341_1_before.csv"
    if not parquet_path.exists():
        return EvalCaseResult(
            eval_id="eval_7_v2_1_hourly_zero",
            name="V2.1 Hourly AMI Parity & Section 9 Zero-Dropout Gate",
            passed=False,
            summary=f"FAIL: Missing OpenDSM hourly parquet at {parquet_path}.",
            failures=(str(parquet_path),),
        )
    if not syr_csv.exists():
        return EvalCaseResult(
            eval_id="eval_7_v2_1_hourly_zero",
            name="V2.1 Hourly AMI Parity & Section 9 Zero-Dropout Gate",
            passed=False,
            summary=f"FAIL: Missing Syracuse 341_1 CSV at {syr_csv}.",
            failures=(str(syr_csv),),
        )

    # ------------------------------------------------------------------
    # Part 7a: Hourly AMI OpenDSM Parity & Weather Alignment
    # ------------------------------------------------------------------
    runtime = load_opendsm_runtime()
    hourly_all = pd.read_parquet(parquet_path)
    m_df = hourly_all.loc[meter_id].sort_index()
    # Ensure strict UTC-aware hourly timestamps (avoids PEP 495 DST fold trap).
    utc_index = pd.to_datetime(m_df.index, utc=True)

    # Note: hourly_data_0.parquet stores temperatures in degrees Fahrenheit.
    weather_points = tuple(
        WeatherPoint(
            timestamp=ts.to_pydatetime(),
            temperature_c=(fahrenheit_to_celsius(float(t)) if pd.notna(t) else None),
        )
        for ts, t in zip(utc_index, m_df["temperature"].to_numpy(), strict=True)
    )
    missing_t = sum(1 for wp in weather_points if wp.temperature_c is None)
    start_d = utc_index.min().date()
    end_d = utc_index.max().date() + timedelta(days=1)

    weather = WeatherSeries(
        weather_series_id=f"w-hourly-{meter_id}",
        granularity=Granularity.HOURLY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id=f"OPENDSM-HOURLY-{meter_id}",
            latitude=41.8781,
            longitude=-87.6298,
            attribution="OpenDSM hourly_data_0.parquet (Apache-2.0)",
        ),
        start_date=start_d,
        end_date=end_d,
        points=weather_points,
        missing_temperature_count=missing_t,
        missing_temperature_pct=round((missing_t / len(weather_points)) * 100.0, 4),
    )
    base_meter = MeterSeries(
        series_id=f"hourly-{meter_id}-base",
        site_id=f"opendsm_{meter_id}",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                value=(float(v) if pd.notna(v) and float(v) >= 0.0 else None),
            )
            for ts, v in zip(utc_index, m_df["observed_baseline"].to_numpy(), strict=True)
        ),
    )
    rep_meter = MeterSeries(
        series_id=f"hourly-{meter_id}-rep",
        site_id=f"opendsm_{meter_id}",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(
            MeterPoint(
                timestamp=ts.to_pydatetime(),
                value=(float(v) if pd.notna(v) and float(v) >= 0.0 else None),
            )
            for ts, v in zip(utc_index, m_df["observed_reporting"].to_numpy(), strict=True)
        ),
    )

    # Verify exact hourly weather alignment.
    meter_ts = {pt.timestamp for pt in base_meter.points}
    weather_ts = {wp.timestamp for wp in weather.points}
    aligned_hours = len(meter_ts & weather_ts)
    metrics["hourly_meter_id"] = meter_id
    metrics["hourly_total_points"] = len(base_meter.points)
    metrics["hourly_aligned_weather_hours"] = aligned_hours
    metrics["hourly_weather_missing_pct"] = weather.missing_temperature_pct
    if aligned_hours != len(base_meter.points):
        failures.append(
            f"Hourly weather alignment mismatch: {aligned_hours}/{len(base_meter.points)}."
        )

    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=base_meter,
            weather_series=weather,
            baseline_start=start_d,
            baseline_end=utc_index.max().date(),
            model_type=ModelType.HOURLY_NON_SOLAR,
        )
    )
    if fit_out.status != ToolStatus.OK or fit_out.baseline_model is None:
        failures.append(
            f"Hourly fit_baseline failed: status={fit_out.status}, msg={fit_out.error_message}"
        )
    else:
        eval_out = evaluate_fit(
            EvaluateFitInput(
                baseline_model_id=fit_out.baseline_model.baseline_model_id,
                baseline_model=fit_out.baseline_model,
            )
        )
        sav_out = calculate_savings(
            CalculateSavingsInput(
                baseline_model_id=fit_out.baseline_model.baseline_model_id,
                baseline_model=fit_out.baseline_model,
                post_meter_series=rep_meter,
                post_weather_series=weather,
            )
        )
        if eval_out.fit_result is None or sav_out.savings is None:
            failures.append(
                f"Hourly evaluate/savings failed: eval={eval_out.error_message}, "
                f"sav={sav_out.error_message}"
            )
        else:
            # Direct opendsm reference using identical full-day UTC grid and C->F decoded temps.
            full_idx = pd.date_range(
                start=pd.Timestamp(start_d.year, start_d.month, start_d.day, 0, tz="UTC"),
                end=pd.Timestamp(
                    utc_index.max().year,
                    utc_index.max().month,
                    utc_index.max().day,
                    23,
                    tz="UTC",
                ),
                freq="h",
                tz="UTC",
            )
            temp_f_map = {
                wp.timestamp: celsius_to_fahrenheit(wp.temperature_c)
                for wp in weather.points
                if wp.temperature_c is not None
            }
            base_obs_map = {
                pt.timestamp: pt.value for pt in base_meter.points if pt.value is not None
            }
            rep_obs_map = {
                pt.timestamp: pt.value for pt in rep_meter.points if pt.value is not None
            }
            ref_base_df = pd.DataFrame(
                {
                    "observed": [base_obs_map.get(ts.to_pydatetime(), np.nan) for ts in full_idx],
                    "temperature": [temp_f_map.get(ts.to_pydatetime(), np.nan) for ts in full_idx],
                },
                index=full_idx,
                dtype="float64",
            )
            ref_rep_df = pd.DataFrame(
                {
                    "observed": [rep_obs_map.get(ts.to_pydatetime(), np.nan) for ts in full_idx],
                    "temperature": [temp_f_map.get(ts.to_pydatetime(), np.nan) for ts in full_idx],
                },
                index=full_idx,
                dtype="float64",
            )
            ref_bd = runtime.HourlyBaselineData(ref_base_df, is_electricity_data=True)
            ref_model = runtime.HourlyModel(settings=runtime.HourlyNonSolarSettings()).fit(
                ref_bd, ignore_disqualification=False
            )
            ref_rd = runtime.HourlyReportingData(ref_rep_df, is_electricity_data=True)
            ref_pred = ref_model.predict(ref_rd, ignore_disqualification=False)
            rm = runtime.ReportingMetrics(
                baseline_metrics=ref_model.baseline_metrics,
                reporting_df=ref_pred,
                data_frequency=runtime.ModelChoice.HOURLY,
                confidence_level=0.90,
                t_tail=2,
            )
            bm = ref_model.baseline_metrics
            ref_cf = float(rm.predicted_sum)
            ref_act = float(rm.observed_sum)
            ref_sav = float(rm.savings)
            ref_unc = abs(float(rm.total_savings_uncertainty))
            ref_cv = float(bm.cvrmse_adj) * 100.0
            ref_nmbe = float(bm.nmbe) * 100.0
            ref_r2_raw = float(bm.r_squared)
            ref_r2 = 0.0 if not math.isfinite(ref_r2_raw) else ref_r2_raw
            ref_pass = ref_cv <= 30.0 and abs(ref_nmbe) <= 10.0

            comparisons = [
                ("cv_rmse", eval_out.fit_result.cv_rmse, ref_cv),
                ("nmbe", eval_out.fit_result.nmbe, ref_nmbe),
                ("r_squared", eval_out.fit_result.r_squared, ref_r2),
                ("counterfactual_kwh", sav_out.savings.counterfactual_kwh, ref_cf),
                ("actual_kwh", sav_out.savings.actual_kwh, ref_act),
                ("avoided_kwh", sav_out.savings.avoided_kwh, ref_sav),
                ("savings_pct", sav_out.savings.savings_pct, (ref_sav / ref_cf) * 100.0),
                (
                    "uncertainty_pct",
                    sav_out.savings.uncertainty_pct,
                    (ref_unc / abs(ref_cf)) * 100.0,
                ),
            ]
            max_delta = 0.0
            for field_name, got, exp in comparisons:
                delta = abs(got - exp)
                max_delta = max(max_delta, delta)
                if delta > tol:
                    failures.append(
                        f"Hourly parity mismatch on {field_name}: got={got}, ref={exp}, "
                        f"delta={delta:.3e} > tol={tol:.1e}."
                    )
            if eval_out.fit_result.passes_ashrae_g14 != ref_pass:
                failures.append(
                    "Hourly passes_ashrae_g14 mismatch: "
                    f"got={eval_out.fit_result.passes_ashrae_g14}, ref={ref_pass}."
                )
            metrics["hourly_max_delta"] = max_delta
            metrics["hourly_cv_rmse_pct"] = round(eval_out.fit_result.cv_rmse, 6)
            metrics["hourly_nmbe_pct"] = round(eval_out.fit_result.nmbe, 6)
            metrics["hourly_r_squared"] = round(eval_out.fit_result.r_squared, 6)
            metrics["hourly_savings_pct"] = round(sav_out.savings.savings_pct, 6)
            metrics["hourly_passes_ashrae_g14"] = eval_out.fit_result.passes_ashrae_g14

    # ------------------------------------------------------------------
    # Part 7b: Syracuse Figshare 27155988 Unit 341_1 Section 9 Gate
    # ------------------------------------------------------------------
    _, syr_weather = _load_daily_csv_contracts(
        syr_csv,
        series_id="syr-341-1-w",
        site_id="syracuse_341_1",
        value_column="hvac_kwh",
    )
    # Check warm-season near-zero heating readings directly in CSV (2021-08-02..2021-11-03).
    syr_df = pd.read_csv(syr_csv)
    warm_df = syr_df[(syr_df["date"] >= "2021-08-02") & (syr_df["date"] <= "2021-11-03")]
    warm_hvac = warm_df["hvac_kwh"].dropna()
    warm_non_hvac = warm_df["non_hvac_kwh"].dropna()
    metrics["syr_warm_valid_days"] = int(len(warm_hvac))
    metrics["syr_warm_exact_zero_days"] = int((warm_hvac == 0.0).sum())
    metrics["syr_warm_median_hvac_kwh"] = round(float(warm_hvac.median()), 6)
    metrics["syr_warm_median_non_hvac_kwh"] = round(float(warm_non_hvac.median()), 6)

    # (a) Submeter hvac_kwh WITH weather + companion channels.
    sub_with_w = profile_meter_file(
        syr_csv,
        column_hints={"timestamp": "date", "value": "hvac_kwh"},
        meter_scope="submeter",
        companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        weather_series=syr_weather,
    )
    assert sub_with_w.normalized_series is not None
    # Verify warm-season points (2021-08-02..2021-11-03) are preserved (not nulled).
    warm_preserved = sum(
        1
        for pt in sub_with_w.normalized_series.points
        if date(2021, 8, 2) <= pt.timestamp.date() <= date(2021, 11, 3) and pt.value is not None
    )
    metrics["syr_submeter_warm_preserved_days"] = warm_preserved
    if warm_preserved != int(len(warm_hvac)):
        failures.append(
            f"Syracuse 341_1 warm-season hvac_kwh points unexpectedly nulled: "
            f"{warm_preserved}/{len(warm_hvac)} preserved."
        )

    dropout_spans = [
        s
        for s in sub_with_w.zero_dropout_spans
        if s.span_start == date(2022, 4, 6) and s.span_end == date(2022, 6, 1)
    ]
    sub_valid_days = sub_with_w.total_intervals - sub_with_w.missing_interval_count
    metrics["syr_submeter_total_span_days"] = sub_with_w.total_intervals
    metrics["syr_submeter_observed_span_days"] = sub_with_w.sufficiency.observed_days
    metrics["syr_submeter_missing_intervals"] = sub_with_w.missing_interval_count
    metrics["syr_submeter_valid_days"] = sub_valid_days
    metrics["syr_submeter_min_required_days"] = sub_with_w.sufficiency.min_required_days
    metrics["syr_submeter_passed"] = sub_with_w.sufficiency.passed
    if not dropout_spans or not dropout_spans[0].converted_to_null:
        failures.append(
            "Syracuse 341_1 hvac_kwh (with weather) failed to flag & null "
            "2022-04-06..2022-06-01 dropout."
        )
    else:
        metrics["syr_submeter_dropout_classification"] = dropout_spans[0].classification
        metrics["syr_submeter_dropout_zero_days"] = dropout_spans[0].zero_days
    if sub_with_w.sufficiency.passed:
        failures.append("Syracuse 341_1 hvac_kwh unexpectedly passed baseline sufficiency.")

    # Diagnostic check WITHOUT weather (cross-channel only) — surfaces exact real-data behavior.
    sub_no_w = profile_meter_file(
        syr_csv,
        column_hints={"timestamp": "date", "value": "hvac_kwh"},
        meter_scope="submeter",
        companion_value_columns=("overall_kwh", "refrigerator_kwh"),
    )
    no_w_spans = [
        s
        for s in sub_no_w.zero_dropout_spans
        if s.span_start == date(2022, 4, 6) and s.span_end == date(2022, 6, 1)
    ]
    no_w_flagged = bool(no_w_spans and no_w_spans[0].converted_to_null)
    metrics["syr_submeter_no_weather_cross_channel_flagged"] = no_w_flagged
    metrics["syr_submeter_no_weather_classification"] = (
        no_w_spans[0].classification if no_w_spans else "none"
    )
    # Count exact-zero vs tiny-flicker companion days in 2022-04-06..2022-06-01.
    drop_df = syr_df[(syr_df["date"] >= "2022-04-06") & (syr_df["date"] <= "2022-06-01")]
    metrics["syr_dropout_overall_exact_zero_days"] = int((drop_df["overall_kwh"] == 0.0).sum())
    metrics["syr_dropout_overall_flicker_days"] = int((drop_df["overall_kwh"] > 0.0).sum())

    # (b) Whole-building overall_kwh CalTRACK §2.2.1.4 zero-to-null conversion.
    wb = profile_meter_file(
        syr_csv,
        column_hints={"timestamp": "date", "value": "overall_kwh"},
        meter_scope="whole_building",
    )
    wb_valid_days = wb.total_intervals - wb.missing_interval_count
    zero_audit = [r for r in wb.audit_trail if r.step == "zero_electricity_to_null"]
    wb_zero_to_null_days = int(zero_audit[0].affected_rows) if zero_audit else 0
    metrics["syr_whole_total_span_days"] = wb.total_intervals
    metrics["syr_whole_observed_span_days"] = wb.sufficiency.observed_days
    metrics["syr_whole_missing_intervals"] = wb.missing_interval_count
    metrics["syr_whole_valid_days"] = wb_valid_days
    metrics["syr_whole_zero_to_null_days"] = wb_zero_to_null_days
    metrics["syr_whole_explicit_missing_days"] = wb.missing_interval_count - wb_zero_to_null_days
    metrics["syr_whole_date_gaps_count"] = len(wb.sufficiency.date_gaps)
    metrics["syr_whole_missing_months"] = ",".join(wb.sufficiency.missing_calendar_months)
    if not zero_audit or wb_zero_to_null_days != 47:
        failures.append(
            f"Syracuse 341_1 overall_kwh expected 47 zero_electricity_to_null rows, "
            f"got {wb_zero_to_null_days}."
        )
    if wb.sufficiency.passed:
        failures.append("Syracuse 341_1 overall_kwh unexpectedly passed baseline sufficiency.")

    passed = len(failures) == 0
    summary = (
        f"PASS: Hourly AMI parity max_delta={metrics.get('hourly_max_delta', -1.0):.3e} "
        f"(aligned={aligned_hours}/{len(base_meter.points)}); Syracuse 341_1 submeter "
        f"flagged 57d dropout (valid={sub_valid_days}/{wb.sufficiency.min_required_days}, "
        f"warm preserved={warm_preserved}/{len(warm_hvac)}); overall_kwh nulled "
        f"{wb_zero_to_null_days} exact zeros (valid={wb_valid_days}/{wb.total_intervals}, "
        f"no-weather cross-channel flagged={no_w_flagged})."
        if passed
        else f"FAIL: {len(failures)} Eval 7 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_7_v2_1_hourly_zero",
        name="V2.1 Hourly AMI Parity & Section 9 Zero-Dropout Gate",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )


def run_eval8_dual_fuel_bilingual_bundle(
    *,
    cache_dir: Path = CACHE_ROOT,
) -> EvalCaseResult:
    """Eval 8: Dual-fuel, EN/FR grounding, deterministic ZIP manifest, and 403 refusal."""
    from starlette.testclient import TestClient

    from apps.demo_ui import create_demo_app
    from contracts import (
        CalculateDualFuelSavingsInput,
        CalculateSavingsInput,
        EvaluateFitInput,
        FitBaselineInput,
        ManualNraEntry,
        ModelType,
        ReportBrandingConfig,
        TariffSchedule,
        ToolStatus,
        TouPeriodRate,
    )
    from modules.ingestion import profile_meter_file
    from modules.mv_engine import (
        calculate_dual_fuel_savings,
        calculate_savings,
        detect_cold_climate_slope_break,
        evaluate_fit,
        fit_baseline,
        get_canadian_tariff_template,
    )
    from modules.mv_engine._data_prep import celsius_to_fahrenheit
    from modules.reporting import (
        build_audit_evidence_bundle,
        build_executive_report,
        verify_report_grounding,
    )

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    rmv2_manifest_path = cache_dir / "rmv2" / "manifest.json"
    opendsm_manifest_path = cache_dir / "opendsm" / "manifest.json"
    syr_manifest_path = cache_dir / "syracuse" / "manifest.json"
    for req_path in (rmv2_manifest_path, opendsm_manifest_path, syr_manifest_path):
        if not req_path.exists():
            return EvalCaseResult(
                eval_id="eval_8_v2_1_bilingual_bundle",
                name="V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle",
                passed=False,
                summary=f"FAIL: Missing required cache manifest {req_path}.",
                failures=(str(req_path),),
            )

    rmv2_rec = json.loads(rmv2_manifest_path.read_text(encoding="utf-8"))["records"][0]
    elec_pre_csv = Path(str(rmv2_rec["pre"]["daily"]["path"]))
    elec_post_csv = Path(str(rmv2_rec["post"]["daily"]["path"]))

    # Companion thermal/gas carrier using real public OpenDSM 110596 daily series.
    odsm_rec = json.loads(opendsm_manifest_path.read_text(encoding="utf-8"))["treatment_meters"][0]
    gas_pre_csv = Path(str(odsm_rec["baseline"]["path"]))
    gas_post_csv = Path(str(odsm_rec["reporting"]["path"]))

    elec_pre_m, elec_pre_w = _load_daily_csv_contracts(
        elec_pre_csv, series_id="e8-elec-pre", site_id="site-qc-e8", fuel_type="electricity"
    )
    elec_post_m, elec_post_w = _load_daily_csv_contracts(
        elec_post_csv, series_id="e8-elec-post", site_id="site-qc-e8", fuel_type="electricity"
    )
    gas_pre_m, gas_pre_w = _load_daily_csv_contracts(
        gas_pre_csv, series_id="e8-gas-pre", site_id="site-qc-e8", fuel_type="natural_gas"
    )
    gas_post_m, gas_post_w = _load_daily_csv_contracts(
        gas_post_csv, series_id="e8-gas-post", site_id="site-qc-e8", fuel_type="natural_gas"
    )

    elec_profile = profile_meter_file(
        elec_pre_csv, column_hints={"timestamp": "date", "value": "kwh"}
    )
    elec_fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=elec_pre_m,
            weather_series=elec_pre_w,
            baseline_start=elec_pre_m.points[0].timestamp.date(),
            baseline_end=elec_pre_m.points[-1].timestamp.date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    gas_fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=gas_pre_m,
            weather_series=gas_pre_w,
            baseline_start=gas_pre_m.points[0].timestamp.date(),
            baseline_end=gas_pre_m.points[-1].timestamp.date(),
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    if elec_fit_out.baseline_model is None or gas_fit_out.baseline_model is None:
        return EvalCaseResult(
            eval_id="eval_8_v2_1_bilingual_bundle",
            name="V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle",
            passed=False,
            summary="FAIL: Dual-fuel baseline fit failed.",
            failures=(
                str(elec_fit_out.error_message or ""),
                str(gas_fit_out.error_message or ""),
            ),
        )

    elec_artifact = elec_fit_out.baseline_model
    gas_artifact = gas_fit_out.baseline_model
    elec_eval = evaluate_fit(
        EvaluateFitInput(
            baseline_model_id=elec_artifact.baseline_model_id,
            baseline_model=elec_artifact,
        )
    )
    assert elec_eval.fit_result is not None

    qc_elec_tariff = get_canadian_tariff_template("qc_rate_g")
    gas_tariff = TariffSchedule(
        tariff_id="qc_gas_eval8",
        name="Natural Gas CAD Equivalent Rate",
        currency="CAD",
        country_code="CA",
        province_or_state="QC",
        demand_unit="kw",
        tou_periods=(
            TouPeriodRate(
                period_name="off_peak",
                rate_per_kwh=0.045,
                months=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12),
            ),
        ),
    )
    elec_sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=elec_artifact.baseline_model_id,
            baseline_model=elec_artifact,
            post_meter_series=elec_post_m,
            post_weather_series=elec_post_w,
            tariff_schedule=qc_elec_tariff,
            emission_region_code="CA-QC",
            emission_factor_basis="average",
        )
    )
    gas_sav_out = calculate_savings(
        CalculateSavingsInput(
            baseline_model_id=gas_artifact.baseline_model_id,
            baseline_model=gas_artifact,
            post_meter_series=gas_post_m,
            post_weather_series=gas_post_w,
            tariff_schedule=gas_tariff,
            emission_region_code="CA-QC",
            emission_factor_basis="average",
        )
    )
    if elec_sav_out.savings is None or gas_sav_out.savings is None:
        return EvalCaseResult(
            eval_id="eval_8_v2_1_bilingual_bundle",
            name="V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle",
            passed=False,
            summary="FAIL: Dual-fuel calculate_savings failed.",
            failures=(
                str(elec_sav_out.error_message or ""),
                str(gas_sav_out.error_message or ""),
            ),
        )

    df_out = calculate_dual_fuel_savings(
        CalculateDualFuelSavingsInput(
            site_id="site-qc-e8",
            electricity_savings=elec_sav_out.savings,
            gas_savings=gas_sav_out.savings,
            currency="CAD",
        )
    )
    if df_out.status != ToolStatus.OK or df_out.dual_fuel_result is None:
        return EvalCaseResult(
            eval_id="eval_8_v2_1_bilingual_bundle",
            name="V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle",
            passed=False,
            summary=f"FAIL: calculate_dual_fuel_savings failed: {df_out.error_message}",
            failures=(str(df_out.error_message),),
        )

    nra_entries = (
        ManualNraEntry(
            entry_id="nra-qc-01",
            event_date=date(2017, 2, 10),
            category="equipment_addition",
            description="Auxiliary cold-snap electric backup inspected on site.",
            reported_by="Lead Auditor",
            estimated_impact_note="Flagged for review; raw opendsm savings unchanged.",
        ),
    )
    branding = ReportBrandingConfig(
        firm_name="Nordik Audit Inc.",
        auditor_name="C. Bouchard, ing.",
        accent_color_hex="#0F766E",
    )
    fixed_ts = datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC)

    import pandas as pd

    elec_temp_map = {
        wp.timestamp: celsius_to_fahrenheit(wp.temperature_c)
        for wp in elec_post_w.points
        if wp.temperature_c is not None
    }
    sb_rows = [
        (pt.value, elec_temp_map.get(pt.timestamp))
        for pt in elec_post_m.points
        if pt.value is not None and pt.timestamp in elec_temp_map
    ]
    sb_df = pd.DataFrame(sb_rows, columns=["observed", "temperature"], dtype="float64")
    sb_diag = (
        elec_sav_out.savings.slope_break_diagnostic
        if elec_sav_out.savings.slope_break_diagnostic is not None
        else detect_cold_climate_slope_break(sb_df)
    )
    metrics["slope_break_detected"] = sb_diag.detected
    metrics["slope_break_cold_obs"] = sb_diag.cold_observation_count

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval8_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        reports: dict[str, Any] = {}
        for locale in ("en", "fr"):
            payload = build_executive_report(
                report_id=f"eval8-{locale}",
                site_id="site-qc-e8",
                meter_profile=elec_profile,
                goodness_of_fit=elec_eval.fit_result,
                savings=elec_sav_out.savings,
                output_dir=tmp_dir / f"report_{locale}",
                generated_at=fixed_ts,
                locale=locale,
                branding=branding,
                dual_fuel_summary=df_out.dual_fuel_result,
                manual_nra_entries=nra_entries,
                slope_break_diagnostic=sb_diag,
                strict=True,
            )
            verification = verify_report_grounding(payload, locale=locale)
            reports[locale] = payload
            metrics[f"{locale}_grounding_passed"] = verification.passed
            metrics[f"{locale}_verified_claims"] = len(verification.verified_claims)
            metrics[f"{locale}_checklist_items"] = len(payload.compliance_checklist)
            if not verification.passed or verification.violations:
                failures.append(
                    f"{locale.upper()} grounding failed: {len(verification.violations)} violations."
                )

            md = payload.markdown_report
            expected_sections = (
                (
                    "## Combined Dual-Fuel Net Site Summary",
                    "## Appendix: Manual Non-Routine Adjustment",
                    "## Cold-Climate Heat-Pump Slope-Break Diagnostic",
                    "## ISO 50015 / IPMVP Option C Compliance Checklist",
                    "nra-qc-01",
                )
                if locale == "en"
                else (
                    "## Synthèse nette bi-énergie du site",
                    "## Annexe : Journal des ajustements non routiniers manuels",
                    "## Diagnostic de rupture de pente (climat froid)",
                    "## Liste de conformité ISO 50015 / IPMVP Option C",
                    "nra-qc-01",
                )
            )
            for snippet in expected_sections:
                if snippet not in md:
                    failures.append(f"{locale.upper()} report missing section/marker: {snippet!r}.")
            if len(payload.compliance_checklist) < 6:
                failures.append(
                    f"{locale.upper()} compliance checklist has "
                    f"{len(payload.compliance_checklist)} < 6 items."
                )

        # Build deterministic ZIP evidence bundle twice and verify byte-for-byte identity.
        zip1 = tmp_dir / "bundle_1.zip"
        zip2 = tmp_dir / "bundle_2.zip"
        bundle_kwargs: dict[str, Any] = {
            "bundle_id": "eval8-bundle-qc",
            "site_id": "site-qc-e8",
            "raw_inputs": {
                "elec_pre.csv": elec_pre_csv,
                "elec_post.csv": elec_post_csv,
            },
            "weather_payloads": {
                "elec_pre_weather.json": elec_pre_w.model_dump_json().encode("utf-8"),
                "elec_post_weather.json": elec_post_w.model_dump_json().encode("utf-8"),
            },
            "baseline_artifact": elec_artifact,
            "goodness_of_fit": elec_eval.fit_result,
            "savings": elec_sav_out.savings,
            "report_payload": reports["fr"],
            "locale": "fr",
            "generated_at": fixed_ts,
        }
        m1 = build_audit_evidence_bundle(output_zip_path=zip1, **bundle_kwargs)
        m2 = build_audit_evidence_bundle(output_zip_path=zip2, **bundle_kwargs)
        b1 = zip1.read_bytes()
        b2 = zip2.read_bytes()
        zip_identical = b1 == b2
        manifest_identical = m1.manifest_sha256 == m2.manifest_sha256
        metrics["bundle_bytes"] = len(b1)
        metrics["bundle_byte_identical"] = zip_identical
        metrics["bundle_manifest_sha256_identical"] = manifest_identical
        metrics["bundle_manifest_sha256"] = m1.manifest_sha256 or ""
        if not zip_identical:
            failures.append("Evidence bundle ZIPs differed across repeated builds.")
        if not manifest_identical:
            failures.append("Evidence bundle manifest_sha256 differed across repeated builds.")

        hash_ok, hash_errors, hash_info = verify_evidence_bundle_zip(zip1)
        metrics["bundle_entries_verified"] = int(hash_info.get("entries_verified", 0))
        if not hash_ok:
            failures.extend(hash_errors)

    # Verify HTTP 403 NOT_AUDIT_READY on Syracuse 341_1 for all 3 certified export endpoints.
    app = create_demo_app(cache_root=cache_dir)
    refused_endpoints: list[str] = []
    with TestClient(app) as client:
        for endpoint in (
            "/api/export/pdf",
            "/api/export/evidence-bundle",
            "/api/export/retscreen",
        ):
            resp = client.post(endpoint, json={"dataset_id": "syracuse_341_1_hvac_kwh"})
            is_json = resp.headers.get("content-type", "").startswith("application/json")
            code = resp.json().get("error_code") if is_json else ""
            if resp.status_code == 403 and code == "NOT_AUDIT_READY":
                refused_endpoints.append(endpoint)
            else:
                failures.append(
                    f"Expected 403 NOT_AUDIT_READY on {endpoint}, "
                    f"got {resp.status_code} ({code!r})."
                )
    metrics["export_403_endpoints_verified"] = len(refused_endpoints)
    metrics["dual_fuel_net_avoided_kwh"] = round(df_out.dual_fuel_result.net_avoided_kwh, 4)
    metrics["dual_fuel_currency"] = df_out.dual_fuel_result.currency

    passed = len(failures) == 0
    summary = (
        f"PASS: EN ({metrics['en_verified_claims']} claims) & FR "
        f"({metrics['fr_verified_claims']} claims) 100% grounded with dual-fuel/NRA/slope-break/"
        f"checklist; ZIP deterministic ({metrics['bundle_entries_verified']} entries verified, "
        f"{metrics['bundle_bytes']} bytes); {len(refused_endpoints)}/3 export endpoints refused "
        "403 NOT_AUDIT_READY."
        if passed
        else f"FAIL: {len(failures)} Eval 8 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_8_v2_1_bilingual_bundle",
        name="V2.1 Dual-Fuel, Bilingual Grounding & Evidence Bundle",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
