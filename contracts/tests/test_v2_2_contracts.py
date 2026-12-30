"""Gate 2.2 (v2.2.0) contract tests, strict XOR envelopes, and backward compatibility."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    SCHEMA_VERSION,
    AuditComparisonPayload,
    BuildExploratoryTrendInput,
    CalendarAlignedPoint,
    ChartArtifact,
    CompareRetrofitPeriodsInput,
    CompareRetrofitPeriodsOutput,
    DateGap,
    EnergyTempPoint,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    Granularity,
    MeterSeries,
    ModelType,
    PeriodWeatherSummary,
    ProfileMeterFileInput,
    ToolStatus,
    WeatherComparisonSummary,
    WeatherSeries,
)
from contracts.reporting import EXPLORATORY_COMPARISON_DISCLAIMER
from contracts.tests.factories import (
    make_audit_comparison_payload,
    make_baseline_artifact,
    make_executive_report,
    make_exploratory_trend_payload,
    make_goodness_of_fit,
    make_insufficient_sufficiency,
    make_meter_profile,
    make_meter_series,
    make_period_weather_summary,
    make_weather_comparison_summary,
    make_weather_series,
    make_zero_dropout_span,
)


def test_schema_version_2_2_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.7.0"

    for legacy_version in ("1.0.0", "2.0.0", "2.1.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        assert WeatherSeries.model_validate(raw_weather).schema_version == legacy_version

        raw_report = json.loads(make_executive_report().model_dump_json())
        raw_report["schema_version"] = legacy_version
        assert ExecutiveReportPayload.model_validate(raw_report).schema_version == legacy_version

        raw_exp = json.loads(make_exploratory_trend_payload().model_dump_json())
        raw_exp["schema_version"] = legacy_version
        for key in (
            "post_meter_profile",
            "post_raw_points",
            "post_missing_month_bands",
            "post_date_gaps",
            "post_zero_dropout_spans",
            "pre_weather_summary",
            "post_weather_summary",
            "weather_comparison",
            "alignment_mode",
            "comparison_disclaimer",
        ):
            raw_exp.pop(key, None)
        restored_exp = ExploratoryTrendPayload.model_validate(raw_exp)
        assert restored_exp.schema_version == legacy_version
        assert restored_exp.post_meter_profile is None
        assert restored_exp.alignment_mode == "calendar_month_day"
        assert restored_exp.comparison_disclaimer is None

    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})


def test_period_weather_summary_and_comparison_validators() -> None:
    summary = make_period_weather_summary()
    assert PeriodWeatherSummary.model_validate_json(summary.model_dump_json()) == summary

    # Same-day single-interval summary is allowed (period_end >= period_start)
    single_day = make_period_weather_summary(
        period_start=date(2024, 1, 15),
        period_end=date(2024, 1, 15),
    )
    assert single_day.period_end == single_day.period_start

    with pytest.raises(ValidationError, match="period_end"):
        make_period_weather_summary(period_start=date(2024, 6, 1), period_end=date(2024, 5, 1))
    with pytest.raises(ValidationError, match="min_temp_c"):
        make_period_weather_summary(min_temp_c=15.0, mean_temp_c=16.0, max_temp_c=10.0)
    with pytest.raises(ValidationError, match="mean_temp_c"):
        make_period_weather_summary(min_temp_c=5.0, mean_temp_c=2.0, max_temp_c=10.0)
    with pytest.raises(ValidationError, match="mean_temp_c"):
        make_period_weather_summary(min_temp_c=5.0, mean_temp_c=12.0, max_temp_c=10.0)
    with pytest.raises(ValidationError):
        PeriodWeatherSummary.model_validate({**summary.model_dump(), "avoided_kwh": 100.0})

    cmp_summary = make_weather_comparison_summary()
    assert (
        WeatherComparisonSummary.model_validate_json(cmp_summary.model_dump_json()) == cmp_summary
    )

    # Within 1e-3 rounding tolerance is accepted
    tol_ok = WeatherComparisonSummary.model_validate(
        {**cmp_summary.model_dump(), "mean_temp_delta_c": 1.5008}
    )
    assert tol_ok.mean_temp_delta_c == 1.5008

    # Optional None deltas allowed
    no_deltas = cmp_summary.model_copy(
        update={"mean_temp_delta_c": None, "hdd_18c_delta": None, "cdd_18c_delta": None}
    )
    assert no_deltas.mean_temp_delta_c is None

    with pytest.raises(ValidationError, match="mean_temp_delta_c"):
        WeatherComparisonSummary.model_validate(
            {**cmp_summary.model_dump(), "mean_temp_delta_c": 1.51}
        )
    with pytest.raises(ValidationError, match="hdd_18c_delta"):
        WeatherComparisonSummary.model_validate(
            {**cmp_summary.model_dump(), "hdd_18c_delta": -299.0}
        )
    with pytest.raises(ValidationError, match="cdd_18c_delta"):
        WeatherComparisonSummary.model_validate(
            {**cmp_summary.model_dump(), "cdd_18c_delta": 61.0}
        )


def test_chart_types_energy_temp_and_calendar_aligned_points() -> None:
    for chart_type in ("exploratory_pre_post_comparison", "energy_vs_temperature_scatter"):
        chart = ChartArtifact(
            chart_type=chart_type,
            file_path=f"reports/{chart_type}.png",
            mime_type="image/png",
            caption=f"Chart {chart_type}",
        )
        assert chart.chart_type == chart_type

    pre_pt = EnergyTempPoint(
        period="pre",
        timestamp=datetime(2023, 1, 1, tzinfo=UTC),
        observed_value=40.0,
        temperature_c=-2.0,
    )
    post_pt = EnergyTempPoint(
        period="post",
        timestamp=datetime(2024, 1, 1, tzinfo=UTC),
        observed_value=30.0,
        temperature_c=-2.0,
        counterfactual_value=41.5,
    )
    assert EnergyTempPoint.model_validate_json(pre_pt.model_dump_json()) == pre_pt
    assert EnergyTempPoint.model_validate_json(post_pt.model_dump_json()) == post_pt

    with pytest.raises(ValidationError, match="counterfactual_value must be None"):
        EnergyTempPoint(
            period="pre",
            timestamp=datetime(2023, 1, 1, tzinfo=UTC),
            observed_value=40.0,
            temperature_c=-2.0,
            counterfactual_value=40.0,
        )

    aligned = CalendarAlignedPoint(
        alignment_key="01-15",
        pre_observed_value=40.0,
        post_observed_value=30.0,
        post_counterfactual_value=41.5,
        pre_temperature_c=-2.0,
        post_temperature_c=-1.5,
    )
    assert CalendarAlignedPoint.model_validate_json(aligned.model_dump_json()) == aligned


def test_exploratory_dual_period_validators_and_zero_delta_enforcement() -> None:
    base = make_exploratory_trend_payload()
    weather_cmp = make_weather_comparison_summary()
    post_pts = (
        ExploratoryDataPoint(
            timestamp=datetime(2023, 5, 1, tzinfo=UTC),
            observed_value=32.0,
            temperature_c=15.0,
        ),
        ExploratoryDataPoint(
            timestamp=datetime(2023, 8, 1, tzinfo=UTC),
            observed_value=44.0,
            temperature_c=24.0,
        ),
    )
    dual = base.model_copy(
        update={
            "post_meter_profile": make_meter_profile(granularity=Granularity.DAILY),
            "post_raw_points": post_pts,
            "post_missing_month_bands": ("2023-06", "2023-07"),
            "post_date_gaps": (
                DateGap(gap_start=date(2023, 6, 1), gap_end=date(2023, 7, 31), missing_days=61),
            ),
            "post_zero_dropout_spans": (make_zero_dropout_span(),),
            "pre_weather_summary": weather_cmp.pre,
            "post_weather_summary": weather_cmp.post,
            "weather_comparison": weather_cmp,
            "alignment_mode": "elapsed_day",
            "comparison_disclaimer": EXPLORATORY_COMPARISON_DISCLAIMER,
            "chart": ChartArtifact(
                chart_type="exploratory_pre_post_comparison",
                file_path="reports/exploratory_cmp.png",
                mime_type="image/png",
                caption="Unnormalized Pre vs Post raw comparison.",
            ),
        }
    )
    assert ExploratoryTrendPayload.model_validate_json(dual.model_dump_json()) == dual

    # Disclaimer required when post_meter_profile or post_raw_points is populated
    with pytest.raises(ValidationError, match="comparison_disclaimer"):
        ExploratoryTrendPayload.model_validate({**dual.model_dump(), "comparison_disclaimer": None})
    with pytest.raises(ValidationError, match="comparison_disclaimer"):
        ExploratoryTrendPayload.model_validate(
            {
                **base.model_dump(),
                "post_raw_points": [pt.model_dump() for pt in post_pts],
                "comparison_disclaimer": None,
            }
        )

    # Zero savings / counterfactual / delta keys strictly forbidden
    for forbidden in (
        "savings_pct",
        "avoided_kwh",
        "counterfactual_kwh",
        "raw_delta_kwh",
        "delta_pct",
        "cost_saved",
        "co2_saved_kg",
    ):
        with pytest.raises(ValidationError):
            ExploratoryTrendPayload.model_validate({**dual.model_dump(), forbidden: 1.0})

    # Post timestamps, missing months, and date gaps enforced
    with pytest.raises(ValidationError, match="strictly increasing"):
        ExploratoryTrendPayload.model_validate(
            {
                **dual.model_dump(),
                "post_raw_points": [post_pts[1].model_dump(), post_pts[0].model_dump()],
            }
        )
    with pytest.raises(ValidationError, match="post_missing_month_bands"):
        ExploratoryTrendPayload.model_validate(
            {**dual.model_dump(), "post_missing_month_bands": ("2023-07", "2023-06")}
        )
    with pytest.raises(ValidationError, match="post_date_gaps"):
        ExploratoryTrendPayload.model_validate(
            {
                **dual.model_dump(),
                "post_date_gaps": (
                    DateGap(gap_start=date(2023, 6, 1), gap_end=date(2023, 6, 15), missing_days=15),
                    DateGap(gap_start=date(2023, 6, 15), gap_end=date(2023, 6, 20), missing_days=6),
                ),
            }
        )

    # Audit chart types still rejected
    for bad_chart_type in (
        "actual_vs_counterfactual",
        "nre_residuals",
        "energy_vs_temperature_scatter",
    ):
        with pytest.raises(ValidationError, match="exploratory_raw_trend"):
            ExploratoryTrendPayload.model_validate(
                {
                    **dual.model_dump(),
                    "chart": ChartArtifact(
                        chart_type=bad_chart_type,
                        file_path="reports/bad.png",
                        mime_type="image/png",
                        caption="Forbidden chart type.",
                    ).model_dump(),
                }
            )


def test_audit_comparison_payload_and_partial_reporting_rules() -> None:
    full_cmp = make_audit_comparison_payload(is_partial_reporting_period=False)
    assert AuditComparisonPayload.model_validate_json(full_cmp.model_dump_json()) == full_cmp

    partial_cmp = make_audit_comparison_payload(is_partial_reporting_period=True)
    assert partial_cmp.reporting_span_days == 182
    assert partial_cmp.partial_reporting_note is not None
    assert AuditComparisonPayload.model_validate_json(partial_cmp.model_dump_json()) == partial_cmp

    with pytest.raises(ValidationError, match="partial_reporting_note"):
        AuditComparisonPayload.model_validate(
            {**partial_cmp.model_dump(), "partial_reporting_note": None}
        )

    failing_profile = make_meter_profile().model_copy(
        update={"sufficiency": make_insufficient_sufficiency()}
    )
    with pytest.raises(ValidationError, match="sufficiency.passed"):
        AuditComparisonPayload.model_validate(
            {**full_cmp.model_dump(), "baseline_profile": failing_profile.model_dump()}
        )

    with pytest.raises(ValidationError, match="baseline_model_id"):
        AuditComparisonPayload.model_validate(
            {
                **full_cmp.model_dump(),
                "goodness_of_fit": make_goodness_of_fit(baseline_model_id="other").model_dump(),
            }
        )


def test_v2_2_tool_input_and_strict_xor_output_envelopes() -> None:
    exp_in = BuildExploratoryTrendInput(
        payload_id="exp-dual-01",
        site_id="site-syr-01",
        meter_profile=make_meter_profile(granularity=Granularity.DAILY).model_copy(
            update={"sufficiency": make_insufficient_sufficiency()}
        ),
        weather_series=make_weather_series(granularity=Granularity.DAILY),
        post_meter_profile=make_meter_profile(granularity=Granularity.DAILY),
        post_weather_series=make_weather_series(granularity=Granularity.DAILY),
        alignment_mode="elapsed_day",
    )
    assert BuildExploratoryTrendInput.model_validate_json(exp_in.model_dump_json()) == exp_in

    # CompareRetrofitPeriodsInput: mixed mode (profile for Pre, series for Post) allowed
    cmp_in = CompareRetrofitPeriodsInput(
        pre_profile_input=ProfileMeterFileInput(file_path="data/pre.csv"),
        post_meter_series=make_meter_series(granularity=Granularity.DAILY),
        site_id="site-syr-01",
        run_nre_detection=True,
    )
    assert CompareRetrofitPeriodsInput.model_validate_json(cmp_in.model_dump_json()) == cmp_in

    with pytest.raises(ValidationError, match="Pre period"):
        CompareRetrofitPeriodsInput(post_profile_input=ProfileMeterFileInput(file_path="post.csv"))
    with pytest.raises(ValidationError, match="Pre period"):
        CompareRetrofitPeriodsInput(
            pre_profile_input=ProfileMeterFileInput(file_path="pre.csv"),
            pre_meter_series=make_meter_series(),
            post_profile_input=ProfileMeterFileInput(file_path="post.csv"),
        )
    with pytest.raises(ValidationError, match="Post period"):
        CompareRetrofitPeriodsInput(pre_profile_input=ProfileMeterFileInput(file_path="pre.csv"))
    with pytest.raises(ValidationError, match="Post period"):
        CompareRetrofitPeriodsInput(
            pre_profile_input=ProfileMeterFileInput(file_path="pre.csv"),
            post_profile_input=ProfileMeterFileInput(file_path="post.csv"),
            post_meter_series=make_meter_series(),
        )
    with pytest.raises(ValidationError, match="granularity"):
        CompareRetrofitPeriodsInput(
            pre_meter_series=make_meter_series(granularity=Granularity.MONTHLY),
            post_meter_series=make_meter_series(granularity=Granularity.DAILY),
        )
    with pytest.raises(ValidationError, match="requires granularity"):
        CompareRetrofitPeriodsInput(
            pre_meter_series=make_meter_series(granularity=Granularity.MONTHLY),
            post_meter_series=make_meter_series(granularity=Granularity.MONTHLY),
            model_type=ModelType.CALTRACK_DAILY,
        )
    tmy = make_weather_series().model_copy(update={"is_tmy": True})
    with pytest.raises(ValidationError, match="TMY weather"):
        CompareRetrofitPeriodsInput(
            pre_profile_input=ProfileMeterFileInput(file_path="pre.csv"),
            post_profile_input=ProfileMeterFileInput(file_path="post.csv"),
            pre_weather_series=tmy,
        )
    with pytest.raises(ValidationError, match="TMY weather"):
        CompareRetrofitPeriodsInput(
            pre_profile_input=ProfileMeterFileInput(file_path="pre.csv"),
            post_profile_input=ProfileMeterFileInput(file_path="post.csv"),
            post_weather_series=tmy,
        )

    audit_cmp = make_audit_comparison_payload()
    exp_payload = make_exploratory_trend_payload()
    model = make_baseline_artifact()

    # Valid XOR states
    out_audit = CompareRetrofitPeriodsOutput(
        status=ToolStatus.OK,
        audit_ready=True,
        audit_comparison=audit_cmp,
        baseline_model=model,
    )
    assert (
        CompareRetrofitPeriodsOutput.model_validate_json(out_audit.model_dump_json()) == out_audit
    )

    out_exp_ok = CompareRetrofitPeriodsOutput(
        status=ToolStatus.OK,
        audit_ready=False,
        exploratory_trend=exp_payload,
    )
    assert out_exp_ok.audit_comparison is None

    out_exp_insuff = CompareRetrofitPeriodsOutput(
        status=ToolStatus.INSUFFICIENT_DATA,
        audit_ready=False,
        exploratory_trend=exp_payload,
    )
    assert out_exp_insuff.baseline_model is None

    out_err = CompareRetrofitPeriodsOutput(
        status=ToolStatus.ERROR,
        audit_ready=False,
        error_message="Weather provider unavailable.",
    )
    assert out_err.audit_comparison is None

    # Invalid XOR states
    with pytest.raises(ValidationError, match="audit_comparison must be populated"):
        CompareRetrofitPeriodsOutput(status=ToolStatus.OK, audit_ready=True)
    with pytest.raises(ValidationError, match="exploratory_trend must be None"):
        CompareRetrofitPeriodsOutput(
            status=ToolStatus.OK,
            audit_ready=True,
            audit_comparison=audit_cmp,
            exploratory_trend=exp_payload,
        )
    with pytest.raises(ValidationError, match="exploratory_trend must be populated"):
        CompareRetrofitPeriodsOutput(status=ToolStatus.INSUFFICIENT_DATA, audit_ready=False)
    with pytest.raises(ValidationError, match="audit_comparison must be None"):
        CompareRetrofitPeriodsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            audit_ready=False,
            exploratory_trend=exp_payload,
            audit_comparison=audit_cmp,
        )
    with pytest.raises(ValidationError, match="baseline_model must be None"):
        CompareRetrofitPeriodsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            audit_ready=False,
            exploratory_trend=exp_payload,
            baseline_model=model,
        )
    with pytest.raises(ValidationError, match="error_message is required"):
        CompareRetrofitPeriodsOutput(status=ToolStatus.VALIDATION_ERROR, audit_ready=False)
    with pytest.raises(ValidationError, match="audit_comparison must be None"):
        CompareRetrofitPeriodsOutput(
            status=ToolStatus.ERROR,
            audit_ready=False,
            audit_comparison=audit_cmp,
            error_message="Failed.",
        )
    with pytest.raises(ValidationError, match="audit_ready must be False"):
        CompareRetrofitPeriodsOutput(
            status=ToolStatus.INSUFFICIENT_DATA,
            audit_ready=True,
            audit_comparison=audit_cmp,
        )
