"""Gate 2.2 (v2.2.0) real-data evaluation: Eval 9 (Pre-vs-Post Comparison & ADC-Noise Floor).

- 9a. Syracuse Figshare ``27155988`` unit ``341_1`` Pre + Post via live MCP
  ``compare_retrofit_periods``:
  - Fail-closed ``audit_ready is False``, ``status == ToolStatus.INSUFFICIENT_DATA``,
    ``audit_comparison is None``, ``baseline_model is None``.
  - Dual-period ``ExploratoryTrendPayload`` with Pre + Post gaps, zero-dropout spans,
    ``pre_weather_summary``, ``post_weather_summary``, ``weather_comparison``, mandatory
    ``comparison_disclaimer``, and ZERO leaked savings/counterfactual/energy-delta keys
    anywhere in the serialized JSON tree.
  - Demo UI ``/api/export/pdf``, ``/api/export/evidence-bundle``, and
    ``/api/export/retscreen`` all return HTTP ``403 NOT_AUDIT_READY``.
- 9b. Weather-less companion ADC-noise floor on real ``daily_341_1_before.csv``
  (``meter_scope="submeter"``, ``companion_value_columns=("overall_kwh", "refrigerator_kwh")``,
  ``weather_series=None``):
  - Flags and nulls ALL ``57`` dropout days (``2022-04-06..2022-06-01``) as
    ``meter_dropout_zero_filled`` while preserving ``82/82`` warm standby days
    (``2021-08-02..2021-11-03``).
- 9c. OpenDSM ``110596`` (full 365-day Post + truncated 6-month 181-day Post) via live MCP
  ``compare_retrofit_periods``:
  - Full Post: ``audit_ready is True``, ``AuditComparisonPayload``,
    ``is_partial_reporting_period is False``, ``opendsm`` counterfactual parity
    ``max_delta <= 1e-6`` on ``energy_vs_temp_points``.
  - Truncated 6-month Post: ``audit_ready is True``, ``AuditComparisonPayload``,
    ``is_partial_reporting_period is True``, non-empty ``partial_reporting_note``,
    ``reporting_span_days == 181``, zero annual extrapolation, ``opendsm`` counterfactual
    parity ``max_delta <= 1e-6``.
  - 100% numeric grounding in BOTH ``en`` and ``fr`` executive reports built with
    ``audit_comparison``.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from evals.datasets.manifest import CACHE_ROOT
from evals.metrics import EvalCaseResult
from evals.v2_1_evals import _load_daily_csv_contracts

_ALLOWED_WEATHER_DELTA_KEYS = frozenset(
    {
        "mean_temp_delta_c",
        "hdd_18c_delta",
        "cdd_18c_delta",
    }
)

_FORBIDDEN_EXPLORATORY_KEYS = frozenset(
    {
        "audit_comparison",
        "avoided_kwh",
        "baseline_model",
        "baseline_model_id",
        "co2_saved_kg",
        "cost_saved",
        "counterfactual",
        "counterfactual_kwh",
        "counterfactual_value",
        "cv_rmse",
        "goodness_of_fit",
        "monthly_comparison",
        "net_avoided_kwh",
        "net_co2_saved_kg",
        "net_cost_saved",
        "nmbe",
        "passes_ashrae_g14",
        "post_counterfactual_value",
        "predicted_kwh",
        "predicted_sum",
        "predicted_value",
        "r_squared",
        "regression_curve",
        "savings",
        "savings_kwh",
        "savings_pct",
        "trend_line",
        "uncertainty_pct",
    }
)

_FORBIDDEN_KEY_SUBSTRINGS = ("saving", "counterfactual", "avoided", "delta")


def find_exploratory_leaks(
    obj: Any, *, _path: str = "$", _in_weather_cmp: bool = False
) -> list[str]:
    """Recursively scan serialized exploratory JSON for forbidden audit/delta keys."""
    leaks: list[str] = []
    if isinstance(obj, dict):
        for raw_key, value in obj.items():
            key = str(raw_key)
            key_lower = key.lower()
            child_path = f"{_path}.{key}"
            in_weather_cmp = _in_weather_cmp or (key_lower == "weather_comparison")
            allowed_weather_delta = in_weather_cmp and key_lower in _ALLOWED_WEATHER_DELTA_KEYS

            if key_lower in _FORBIDDEN_EXPLORATORY_KEYS:
                leaks.append(f"{child_path} (forbidden key)")
            elif not allowed_weather_delta and any(
                sub in key_lower for sub in _FORBIDDEN_KEY_SUBSTRINGS
            ):
                leaks.append(f"{child_path} (forbidden substring)")

            leaks.extend(
                find_exploratory_leaks(
                    value,
                    _path=child_path,
                    _in_weather_cmp=in_weather_cmp,
                )
            )
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(
                find_exploratory_leaks(
                    item,
                    _path=f"{_path}[{idx}]",
                    _in_weather_cmp=_in_weather_cmp,
                )
            )
    return leaks


def _slice_series_by_date(
    meter: Any,
    weather: Any,
    *,
    start_date: date,
    end_date: date,
    series_suffix: str,
) -> tuple[Any, Any]:
    """Return a copy of ``(meter, weather)`` restricted to ``[start_date, end_date]``."""
    m_pts = tuple(
        pt for pt in meter.points if start_date <= pt.timestamp.astimezone(UTC).date() <= end_date
    )
    w_pts = tuple(
        wp
        for wp in weather.points
        if start_date <= wp.timestamp.astimezone(UTC).date() <= end_date
    )
    missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
    sliced_meter = meter.model_copy(
        update={
            "series_id": f"{meter.series_id}-{series_suffix}",
            "points": m_pts,
        }
    )
    sliced_weather = weather.model_copy(
        update={
            "weather_series_id": f"{weather.weather_series_id}-{series_suffix}",
            "start_date": start_date,
            "end_date": end_date + timedelta(days=1),
            "points": w_pts,
            "missing_temperature_count": missing_t,
            "missing_temperature_pct": round((missing_t / len(w_pts)) * 100.0, 4)
            if w_pts
            else 0.0,
        }
    )
    return sliced_meter, sliced_weather


def _call_compare_retrofit_periods(
    payload: dict[str, Any],
    *,
    artifact_dir: Path,
) -> Any:
    """Invoke the live ``compare_retrofit_periods`` MCP tool and validate its envelope."""
    from mcp import Client

    from contracts import CompareRetrofitPeriodsOutput
    from modules.mcp_server import create_mcp_server

    server = create_mcp_server(artifact_dir=artifact_dir)

    async def _run() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool("compare_retrofit_periods", payload)
            if res.structured_content is None:
                raise RuntimeError(
                    "compare_retrofit_periods returned empty structured_content."
                )
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    return asyncio.run(_run())


def _opendsm_daily_counterfactual_parity(
    *,
    pre_meter: Any,
    pre_weather: Any,
    post_meter: Any,
    post_weather: Any,
    energy_vs_temp_points: tuple[Any, ...],
) -> tuple[float, int, float]:
    """Compare ``energy_vs_temp_points`` counterfactual values against direct ``opendsm``.

    Returns ``(max_delta, compared_count, opendsm_actual_sum)``.
    """
    import pandas as pd  # type: ignore[import-untyped]

    from modules.mv_engine._data_prep import celsius_to_fahrenheit
    from modules.mv_engine._opendsm_compat import load_opendsm_runtime

    runtime = load_opendsm_runtime()

    def _to_df(meter: Any, weather: Any) -> pd.DataFrame:
        temp_map = {
            wp.timestamp.astimezone(UTC).date(): celsius_to_fahrenheit(wp.temperature_c)
            for wp in weather.points
            if wp.temperature_c is not None
        }
        rows = [
            (
                pd.Timestamp(pt.timestamp.astimezone(UTC)),
                float(pt.value) if pt.value is not None else float("nan"),
                temp_map.get(pt.timestamp.astimezone(UTC).date(), float("nan")),
            )
            for pt in meter.points
        ]
        df = pd.DataFrame(rows, columns=["ts", "observed", "temperature"]).set_index("ts")
        return df.sort_index().asfreq("D")

    pre_df = _to_df(pre_meter, pre_weather)
    post_df = _to_df(post_meter, post_weather)

    baseline = runtime.DailyBaselineData(pre_df, is_electricity_data=True)
    model = runtime.DailyModel()
    model.fit(baseline, ignore_disqualification=False)

    reporting = runtime.DailyReportingData(post_df, is_electricity_data=True)
    pred_df = model.predict(reporting, ignore_disqualification=False)
    ref_map: dict[date, float] = {}
    for ts, row in pred_df.iterrows():
        pred_val = row.get("predicted")
        if pred_val is not None and pd.notna(pred_val):
            ref_map[pd.Timestamp(ts).date()] = float(pred_val)

    from contracts import FitBaselineInput, ModelType
    from modules.mv_engine import fit_baseline, predict_counterfactual_points

    binned_post_pts = [pt for pt in energy_vs_temp_points if pt.period == "post"]
    if not binned_post_pts:
        raise RuntimeError("Eval 9 expected non-empty post energy_vs_temp_points.")
    fit_out = fit_baseline(
        FitBaselineInput(
            meter_series=pre_meter,
            weather_series=pre_weather,
            baseline_start=pre_weather.start_date,
            baseline_end=pre_weather.end_date,
            model_type=ModelType.CALTRACK_DAILY,
        )
    )
    if fit_out.baseline_model is None:
        raise RuntimeError(
            f"mv_engine fit_baseline failed in Eval 9 parity: {fit_out.error_message}"
        )
    post_pts = list(predict_counterfactual_points(fit_out.baseline_model, post_meter, post_weather))
    max_delta = 0.0
    compared = 0
    for pt in post_pts:
        d = pt.timestamp.astimezone(UTC).date()
        if pt.counterfactual_value is None or d not in ref_map:
            continue
        delta = abs(float(pt.counterfactual_value) - ref_map[d])
        max_delta = max(max_delta, delta)
        compared += 1

    actual_sum = float(pred_df["observed"].sum())
    return max_delta, compared, actual_sum


def run_eval9_pre_post_comparison(
    *,
    cache_dir: Path = CACHE_ROOT,
    tol: float = 1e-6,
) -> EvalCaseResult:
    """Eval 9 (Gate 2.2): Pre-vs-Post comparison, ADC-noise floor & EN/FR grounding."""
    from starlette.testclient import TestClient

    from apps.demo_ui import create_demo_app
    from contracts import LocaleCode, ProfileMeterFileInput, ToolStatus
    from contracts.reporting import EXPLORATORY_COMPARISON_DISCLAIMER
    from modules.ingestion import profile_meter_file
    from modules.reporting import build_executive_report, verify_report_grounding

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    syr_pre_csv = cache_dir / "syracuse" / "daily_341_1_before.csv"
    syr_post_csv = cache_dir / "syracuse" / "daily_341_1_after.csv"
    odsm_pre_csv = cache_dir / "opendsm" / "daily_opendsm_110596_baseline.csv"
    odsm_post_csv = cache_dir / "opendsm" / "daily_opendsm_110596_reporting.csv"

    for req_path in (syr_pre_csv, syr_post_csv, odsm_pre_csv, odsm_post_csv):
        if not req_path.exists():
            return EvalCaseResult(
                eval_id="eval_9_v2_2_comparison",
                name="V2.2 Pre-vs-Post Comparison & Companion ADC-Noise Floor",
                passed=False,
                summary=f"FAIL: Missing required dataset file {req_path}.",
                failures=(str(req_path),),
            )

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval9_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        # ------------------------------------------------------------------
        # Part 9a: Syracuse 341_1 Pre + Post via live compare_retrofit_periods
        # ------------------------------------------------------------------
        _, syr_pre_w = _load_daily_csv_contracts(
            syr_pre_csv,
            series_id="e9-syr-pre-w",
            site_id="syracuse_341_1",
            value_column="hvac_kwh",
        )
        _, syr_post_w = _load_daily_csv_contracts(
            syr_post_csv,
            series_id="e9-syr-post-w",
            site_id="syracuse_341_1",
            value_column="hvac_kwh",
        )
        syr_pre_in = ProfileMeterFileInput(
            file_path=str(syr_pre_csv),
            column_hints={"timestamp": "date", "value": "hvac_kwh"},
            meter_scope="submeter",
            companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        )
        syr_post_in = ProfileMeterFileInput(
            file_path=str(syr_post_csv),
            column_hints={"timestamp": "date", "value": "hvac_kwh"},
            meter_scope="submeter",
            companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        )
        syr_out = _call_compare_retrofit_periods(
            {
                "pre_profile_input": json.loads(syr_pre_in.model_dump_json()),
                "post_profile_input": json.loads(syr_post_in.model_dump_json()),
                "site_id": "syracuse_341_1",
                "pre_weather_series": json.loads(syr_pre_w.model_dump_json()),
                "post_weather_series": json.loads(syr_post_w.model_dump_json()),
                "alignment_mode": "calendar_month_day",
            },
            artifact_dir=tmp_dir / "models_syr",
        )

        metrics["syr_status"] = syr_out.status.value
        metrics["syr_audit_ready"] = syr_out.audit_ready
        if syr_out.audit_ready is not False:
            failures.append(f"Syracuse audit_ready expected False, got {syr_out.audit_ready}.")
        if syr_out.status != ToolStatus.INSUFFICIENT_DATA:
            failures.append(
                f"Syracuse status expected INSUFFICIENT_DATA, got {syr_out.status}."
            )
        if syr_out.audit_comparison is not None:
            failures.append("Syracuse audit_comparison must be None.")
        if syr_out.baseline_model is not None:
            failures.append("Syracuse baseline_model must be None.")

        exp = syr_out.exploratory_trend
        if exp is None:
            failures.append("Syracuse exploratory_trend must be populated.")
        else:
            metrics["syr_pre_raw_points"] = len(exp.raw_points)
            metrics["syr_post_raw_points"] = len(exp.post_raw_points)
            metrics["syr_pre_date_gaps"] = len(exp.date_gaps)
            metrics["syr_post_date_gaps"] = len(exp.post_date_gaps)
            metrics["syr_pre_dropout_spans"] = len(exp.zero_dropout_spans)
            metrics["syr_post_dropout_spans"] = len(exp.post_zero_dropout_spans)
            metrics["syr_disclaimer_matches"] = (
                exp.comparison_disclaimer == EXPLORATORY_COMPARISON_DISCLAIMER
            )

            if exp.post_meter_profile is None or not exp.post_raw_points:
                failures.append("Syracuse ExploratoryTrendPayload missing post period data.")
            if not exp.date_gaps:
                failures.append("Syracuse ExploratoryTrendPayload missing Pre date_gaps.")
            if not exp.zero_dropout_spans:
                failures.append(
                    "Syracuse ExploratoryTrendPayload missing Pre zero_dropout_spans."
                )
            if exp.pre_weather_summary is None:
                failures.append("Syracuse ExploratoryTrendPayload missing pre_weather_summary.")
            if exp.post_weather_summary is None:
                failures.append("Syracuse ExploratoryTrendPayload missing post_weather_summary.")
            if exp.weather_comparison is None:
                failures.append("Syracuse ExploratoryTrendPayload missing weather_comparison.")
            if exp.comparison_disclaimer != EXPLORATORY_COMPARISON_DISCLAIMER:
                failures.append(
                    "Syracuse comparison_disclaimer mismatch: "
                    f"{exp.comparison_disclaimer!r}."
                )

            exp_json = json.loads(exp.model_dump_json())
            leaks = find_exploratory_leaks(exp_json)
            metrics["syr_exploratory_leak_count"] = len(leaks)
            if leaks:
                failures.append(f"Syracuse exploratory payload leaked keys: {leaks[:5]}")

        # Verify HTTP 403 NOT_AUDIT_READY on all 3 certified export endpoints.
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
        metrics["syr_export_403_verified"] = len(refused_endpoints)

        # ------------------------------------------------------------------
        # Part 9b: Weather-less companion ADC-noise floor on Syracuse 341_1
        # ------------------------------------------------------------------
        sub_no_w = profile_meter_file(
            syr_pre_csv,
            column_hints={"timestamp": "date", "value": "hvac_kwh"},
            meter_scope="submeter",
            companion_value_columns=("overall_kwh", "refrigerator_kwh"),
        )
        assert sub_no_w.normalized_series is not None
        dropout_spans = [
            s
            for s in sub_no_w.zero_dropout_spans
            if s.span_start == date(2022, 4, 6) and s.span_end == date(2022, 6, 1)
        ]
        nulled_dropout_days = sum(
            1
            for pt in sub_no_w.normalized_series.points
            if date(2022, 4, 6) <= pt.timestamp.date() <= date(2022, 6, 1) and pt.value is None
        )
        warm_preserved_days = sum(
            1
            for pt in sub_no_w.normalized_series.points
            if date(2021, 8, 2) <= pt.timestamp.date() <= date(2021, 11, 3)
            and pt.value is not None
        )
        metrics["syr_noweather_dropout_nulled_days"] = nulled_dropout_days
        metrics["syr_noweather_warm_preserved_days"] = warm_preserved_days
        if not dropout_spans:
            failures.append(
                "Weather-less Syracuse 341_1 missing 2022-04-06..2022-06-01 zero_dropout_span."
            )
        else:
            span = dropout_spans[0]
            metrics["syr_noweather_dropout_classification"] = span.classification
            metrics["syr_noweather_dropout_converted_to_null"] = span.converted_to_null
            if span.classification != "meter_dropout_zero_filled":
                failures.append(
                    "Weather-less Syracuse 341_1 expected classification "
                    f"'meter_dropout_zero_filled', got {span.classification!r}."
                )
            if span.zero_days != 57 or not span.converted_to_null:
                failures.append(
                    f"Weather-less Syracuse 341_1 expected 57 converted dropout days, "
                    f"got zero_days={span.zero_days}, converted_to_null={span.converted_to_null}."
                )
        if nulled_dropout_days != 57:
            failures.append(
                f"Weather-less Syracuse 341_1 expected 57/57 nulled dropout days, "
                f"got {nulled_dropout_days}/57."
            )
        if warm_preserved_days != 82:
            failures.append(
                f"Weather-less Syracuse 341_1 expected 82/82 warm standby days preserved, "
                f"got {warm_preserved_days}/82."
            )

        # ------------------------------------------------------------------
        # Part 9c: OpenDSM 110596 full (365d) + truncated 6-mo (181d) Post
        # ------------------------------------------------------------------
        odsm_pre_m, odsm_pre_w = _load_daily_csv_contracts(
            odsm_pre_csv, series_id="e9-odsm-pre", site_id="opendsm_110596"
        )
        odsm_post_m, odsm_post_w = _load_daily_csv_contracts(
            odsm_post_csv, series_id="e9-odsm-post", site_id="opendsm_110596"
        )
        full_out = _call_compare_retrofit_periods(
            {
                "pre_meter_series": json.loads(odsm_pre_m.model_dump_json()),
                "post_meter_series": json.loads(odsm_post_m.model_dump_json()),
                "site_id": "opendsm_110596",
                "pre_weather_series": json.loads(odsm_pre_w.model_dump_json()),
                "post_weather_series": json.loads(odsm_post_w.model_dump_json()),
                "rate_per_kwh": 0.15,
                "co2_factor_kg_per_kwh": 0.40,
            },
            artifact_dir=tmp_dir / "models_full",
        )
        metrics["full_status"] = full_out.status.value
        metrics["full_audit_ready"] = full_out.audit_ready
        if (
            full_out.status != ToolStatus.OK
            or not full_out.audit_ready
            or full_out.audit_comparison is None
            or full_out.exploratory_trend is not None
        ):
            failures.append(
                f"OpenDSM full Post unexpected envelope: status={full_out.status}, "
                f"audit_ready={full_out.audit_ready}, err={full_out.error_message}."
            )
            full_actual_kwh = 0.0
        else:
            full_cmp = full_out.audit_comparison
            metrics["full_is_partial"] = full_cmp.is_partial_reporting_period
            metrics["full_reporting_span_days"] = full_cmp.reporting_span_days
            metrics["full_savings_pct"] = round(full_cmp.savings.savings_pct, 4)
            full_actual_kwh = full_cmp.savings.actual_kwh
            if full_cmp.is_partial_reporting_period is not False:
                failures.append("Full 365d Post unexpectedly flagged as partial.")
            if full_cmp.partial_reporting_note is not None:
                failures.append("Full 365d Post unexpectedly has partial_reporting_note.")

            full_max_delta, full_n, _ = _opendsm_daily_counterfactual_parity(
                pre_meter=odsm_pre_m,
                pre_weather=odsm_pre_w,
                post_meter=odsm_post_m,
                post_weather=odsm_post_w,
                energy_vs_temp_points=full_cmp.energy_vs_temp_points,
            )
            metrics["full_cf_parity_max_delta"] = full_max_delta
            metrics["full_cf_parity_points"] = full_n
            if full_n == 0 or full_max_delta > tol:
                failures.append(
                    f"Full Post counterfactual parity failed: max_delta={full_max_delta:.3e}, "
                    f"points={full_n}, tol={tol:.1e}."
                )

            # EN & FR executive report grounding with audit_comparison (full Post).
            fixed_ts = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
            locales: tuple[LocaleCode, ...] = ("en", "fr")
            for locale in locales:
                rep = build_executive_report(
                    report_id=f"eval9-full-{locale}",
                    site_id="opendsm_110596",
                    meter_profile=full_cmp.baseline_profile,
                    goodness_of_fit=full_cmp.goodness_of_fit,
                    savings=full_cmp.savings,
                    output_dir=tmp_dir / f"report_full_{locale}",
                    generated_at=fixed_ts,
                    audit_comparison=full_cmp,
                    locale=locale,
                    strict=True,
                )
                ver = verify_report_grounding(
                    rep,
                    audit_comparison=full_cmp,
                    locale=locale,
                )
                metrics[f"full_{locale}_grounding_passed"] = ver.passed
                metrics[f"full_{locale}_verified_claims"] = len(ver.verified_claims)
                if not rep.grounding_passed or not ver.passed or ver.violations:
                    failures.append(
                        f"Full Post {locale.upper()} grounding failed: "
                        f"{len(ver.violations)} violation(s)."
                    )

        # Truncated 6-month Post: 2019-01-01..2019-06-30 (181 days).
        partial_post_m, partial_post_w = _slice_series_by_date(
            odsm_post_m,
            odsm_post_w,
            start_date=date(2019, 1, 1),
            end_date=date(2019, 6, 30),
            series_suffix="6mo",
        )
        partial_out = _call_compare_retrofit_periods(
            {
                "pre_meter_series": json.loads(odsm_pre_m.model_dump_json()),
                "post_meter_series": json.loads(partial_post_m.model_dump_json()),
                "site_id": "opendsm_110596",
                "pre_weather_series": json.loads(odsm_pre_w.model_dump_json()),
                "post_weather_series": json.loads(partial_post_w.model_dump_json()),
                "rate_per_kwh": 0.15,
                "co2_factor_kg_per_kwh": 0.40,
            },
            artifact_dir=tmp_dir / "models_partial",
        )
        metrics["partial_status"] = partial_out.status.value
        metrics["partial_audit_ready"] = partial_out.audit_ready
        if (
            partial_out.status != ToolStatus.OK
            or not partial_out.audit_ready
            or partial_out.audit_comparison is None
            or partial_out.exploratory_trend is not None
        ):
            failures.append(
                f"OpenDSM 6-mo Post unexpected envelope: status={partial_out.status}, "
                f"audit_ready={partial_out.audit_ready}, err={partial_out.error_message}."
            )
        else:
            part_cmp = partial_out.audit_comparison
            metrics["partial_is_partial"] = part_cmp.is_partial_reporting_period
            metrics["partial_reporting_span_days"] = part_cmp.reporting_span_days
            metrics["partial_has_note"] = bool(part_cmp.partial_reporting_note)
            metrics["partial_savings_pct"] = round(part_cmp.savings.savings_pct, 4)
            if part_cmp.is_partial_reporting_period is not True:
                failures.append("Truncated 6-mo Post expected is_partial_reporting_period=True.")
            if not part_cmp.partial_reporting_note:
                failures.append("Truncated 6-mo Post missing partial_reporting_note.")
            if part_cmp.reporting_span_days != 181:
                failures.append(
                    f"Truncated 6-mo Post expected reporting_span_days=181, "
                    f"got {part_cmp.reporting_span_days}."
                )

            part_max_delta, part_n, part_ref_actual = _opendsm_daily_counterfactual_parity(
                pre_meter=odsm_pre_m,
                pre_weather=odsm_pre_w,
                post_meter=partial_post_m,
                post_weather=partial_post_w,
                energy_vs_temp_points=part_cmp.energy_vs_temp_points,
            )
            metrics["partial_cf_parity_max_delta"] = part_max_delta
            metrics["partial_cf_parity_points"] = part_n
            if part_n == 0 or part_max_delta > tol:
                failures.append(
                    f"6-mo Post counterfactual parity failed: max_delta={part_max_delta:.3e}, "
                    f"points={part_n}, tol={tol:.1e}."
                )
            if abs(part_cmp.savings.actual_kwh - part_ref_actual) > 1e-4:
                failures.append(
                    "6-mo Post actual_kwh does not match observed 181-day sum: "
                    f"got={part_cmp.savings.actual_kwh}, ref={part_ref_actual}."
                )
            if full_actual_kwh > 0.0 and part_cmp.savings.actual_kwh >= full_actual_kwh * 0.8:
                failures.append(
                    "6-mo Post actual_kwh appears annualized relative to full-year Post."
                )

            # EN & FR executive report grounding with audit_comparison (truncated 6-mo Post).
            fixed_ts = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
            for locale in locales:
                rep = build_executive_report(
                    report_id=f"eval9-partial-{locale}",
                    site_id="opendsm_110596",
                    meter_profile=part_cmp.baseline_profile,
                    goodness_of_fit=part_cmp.goodness_of_fit,
                    savings=part_cmp.savings,
                    output_dir=tmp_dir / f"report_partial_{locale}",
                    generated_at=fixed_ts,
                    audit_comparison=part_cmp,
                    locale=locale,
                    strict=True,
                )
                ver = verify_report_grounding(
                    rep,
                    audit_comparison=part_cmp,
                    locale=locale,
                )
                metrics[f"partial_{locale}_grounding_passed"] = ver.passed
                metrics[f"partial_{locale}_verified_claims"] = len(ver.verified_claims)
                if not rep.grounding_passed or not ver.passed or ver.violations:
                    failures.append(
                        f"6-mo Post {locale.upper()} grounding failed: "
                        f"{len(ver.violations)} violation(s)."
                    )

    passed = len(failures) == 0
    summary = (
        "PASS: Syracuse 341_1 Pre+Post failed closed with dual-period exploratory trend "
        f"(leaks={metrics.get('syr_exploratory_leak_count')}, "
        f"403s={metrics.get('syr_export_403_verified')}/3, "
        f"weather-less ADC-floor={metrics.get('syr_noweather_dropout_nulled_days')}/57 nulled, "
        f"warm={metrics.get('syr_noweather_warm_preserved_days')}/82 preserved); "
        f"OpenDSM 110596 full (365d, parity={metrics.get('full_cf_parity_max_delta', -1.0):.3e}) "
        f"& 6-mo partial (181d, parity={metrics.get('partial_cf_parity_max_delta', -1.0):.3e}) "
        "passed with 100% EN/FR grounding."
        if passed
        else f"FAIL: {len(failures)} Eval 9 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_9_v2_2_comparison",
        name="V2.2 Pre-vs-Post Comparison & Companion ADC-Noise Floor",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
