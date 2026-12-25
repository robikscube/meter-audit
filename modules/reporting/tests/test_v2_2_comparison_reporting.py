"""Comprehensive unit tests for Gate 2.2 (v2.2.0) comparison reporting."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from contracts import (
    AshraeG14Thresholds,
    AuditComparisonPayload,
    BaselineModelArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    EnergyTempPoint,
    EnergyUnit,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    PeriodWeatherSummary,
    SavingsResult,
    WeatherComparisonSummary,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
    ZeroDropoutSpan,
)
from contracts.reporting import EXPLORATORY_COMPARISON_DISCLAIMER
from modules.reporting import (
    GroundingVerificationError,
    build_audit_comparison_payload,
    build_audit_evidence_bundle,
    build_executive_report,
    build_exploratory_trend_payload,
    export_executive_pdf,
    export_retscreen_handoff,
    generate_energy_vs_temp_chart,
    generate_exploratory_pre_post_chart,
    verify_report_grounding,
)


def _make_station() -> WeatherStationMetadata:
    return WeatherStationMetadata(
        provider="nasa_power",
        station_id="NASA-SYR-01",
        latitude=43.0481,
        longitude=-76.1474,
        attribution="NASA POWER MERRA-2",
    )


def _make_daily_series(
    *,
    series_id: str,
    start: date,
    num_days: int,
    base_kwh: float = 35.0,
    drop_indices: set[int] | None = None,
    zero_indices: set[int] | None = None,
) -> MeterSeries:
    drop = drop_indices or set()
    zeros = zero_indices or set()
    points: list[MeterPoint] = []
    for i in range(num_days):
        d = start + timedelta(days=i)
        if i in drop:
            val: float | None = None
        elif i in zeros:
            val = 0.0
        else:
            val = round(base_kwh + (i % 7) * 1.25 + (10.0 if d.month in (1, 2, 12) else 0.0), 3)
        points.append(
            MeterPoint(
                timestamp=datetime(d.year, d.month, d.day, 0, 0, tzinfo=UTC),
                value=val,
            )
        )
    return MeterSeries(
        series_id=series_id,
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        points=tuple(points),
    )


def _make_daily_weather(
    *,
    weather_id: str,
    start: date,
    num_days: int,
    temp_offset: float = 0.0,
) -> WeatherSeries:
    points: list[WeatherPoint] = []
    for i in range(num_days):
        d = start + timedelta(days=i)
        temp = round(10.0 + temp_offset - 12.0 * (1.0 if d.month in (1, 2, 12) else -0.6), 2)
        points.append(
            WeatherPoint(
                timestamp=datetime(d.year, d.month, d.day, 0, 0, tzinfo=UTC),
                temperature_c=temp,
            )
        )
    return WeatherSeries(
        weather_series_id=weather_id,
        granularity=Granularity.DAILY,
        station=_make_station(),
        start_date=start,
        end_date=start + timedelta(days=num_days),
        expected_interval_count=num_days,
        points=tuple(points),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )


def _make_weather_comparison() -> WeatherComparisonSummary:
    pre = PeriodWeatherSummary(
        period_start=date(2023, 1, 1),
        period_end=date(2023, 12, 31),
        observed_intervals=365,
        expected_intervals=365,
        coverage_pct=100.0,
        mean_temp_c=10.0,
        min_temp_c=-12.0,
        max_temp_c=31.0,
        hdd_18c=3200.0,
        cdd_18c=280.0,
    )
    post = PeriodWeatherSummary(
        period_start=date(2024, 1, 1),
        period_end=date(2024, 6, 30),
        observed_intervals=182,
        expected_intervals=182,
        coverage_pct=100.0,
        mean_temp_c=11.5,
        min_temp_c=-9.0,
        max_temp_c=32.5,
        hdd_18c=2900.0,
        cdd_18c=340.0,
    )
    return WeatherComparisonSummary(
        pre=pre,
        post=post,
        mean_temp_delta_c=1.5,
        hdd_18c_delta=-300.0,
        cdd_18c_delta=60.0,
        summary_note="Post period was 1.5 C warmer on average with 300 fewer HDD18.",
    )


def _make_profile_from_series(
    series: MeterSeries,
    *,
    passed: bool,
    missing_months: tuple[str, ...] = (),
    date_gaps: tuple[DateGap, ...] = (),
    zero_spans: tuple[ZeroDropoutSpan, ...] = (),
) -> MeterProfile:
    dates = [pt.timestamp.date() for pt in series.points]
    missing_n = sum(1 for pt in series.points if pt.value is None)
    obs_days = len(series.points) - missing_n
    missing_pct = round((missing_n / len(series.points)) * 100.0, 2)
    return MeterProfile(
        file_path=f"data/{series.series_id}.csv",
        detected_columns=("date", "kwh"),
        mapped_timestamp_column="date",
        mapped_value_column="kwh",
        detected_unit=series.unit,
        granularity=series.granularity,
        date_start=min(dates),
        date_end=max(dates),
        total_intervals=len(series.points),
        missing_interval_count=missing_n,
        zero_dropout_spans=zero_spans,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS if passed else DataSufficiencyStatus.FAIL,
            passed=passed,
            min_required_days=329,
            observed_days=obs_days,
            missing_interval_count=missing_n,
            missing_interval_pct=missing_pct,
            reasons=() if passed else ("Insufficient baseline coverage.",),
            missing_calendar_months=missing_months,
            date_gaps=date_gaps,
            zero_dropout_spans=zero_spans,
        ),
        normalized_series=series,
    )


def test_dual_period_exploratory_payload_zero_delta_and_chart(
    tmp_path: Path,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    pre_series = _make_daily_series(
        series_id="pre-partial",
        start=date(2023, 1, 1),
        num_days=90,
        base_kwh=40.0,
        drop_indices=set(range(31, 59)),
    )
    pre_dropout = ZeroDropoutSpan(
        span_start=date(2023, 3, 10),
        span_end=date(2023, 3, 15),
        zero_days=6,
        classification="meter_dropout_zero_filled",
        converted_to_null=True,
        evidence="Exact 0.0 on companion channels.",
    )
    pre_profile = _make_profile_from_series(
        pre_series,
        passed=False,
        missing_months=("2023-02", "2023-04", "2023-05"),
        date_gaps=(
            DateGap(gap_start=date(2023, 2, 1), gap_end=date(2023, 2, 28), missing_days=28),
        ),
        zero_spans=(pre_dropout,),
    )
    post_series = _make_daily_series(
        series_id="post-partial",
        start=date(2024, 1, 1),
        num_days=90,
        base_kwh=32.0,
    )
    post_dropout = ZeroDropoutSpan(
        span_start=date(2024, 2, 5),
        span_end=date(2024, 2, 8),
        zero_days=4,
        classification="suspected_meter_dropout",
        converted_to_null=False,
        evidence="Near-zero during heating season.",
    )
    post_profile = _make_profile_from_series(
        post_series,
        passed=False,
        missing_months=("2024-06",),
        date_gaps=(
            DateGap(gap_start=date(2024, 2, 5), gap_end=date(2024, 2, 8), missing_days=4),
        ),
        zero_spans=(post_dropout,),
    )
    pre_weather = _make_daily_weather(weather_id="w-pre", start=date(2023, 1, 1), num_days=90)
    post_weather = _make_daily_weather(
        weather_id="w-post", start=date(2024, 1, 1), num_days=90, temp_offset=2.0
    )
    wc = _make_weather_comparison()

    payload = build_exploratory_trend_payload(
        payload_id="exp-dual-01",
        site_id="site-syr-01",
        meter_profile=pre_profile,
        weather_series=pre_weather,
        post_meter_profile=post_profile,
        post_weather_series=post_weather,
        weather_comparison=wc,
        alignment_mode="calendar_month_day",
        output_dir=tmp_path,
        chart_format="svg",
    )

    assert payload.audit_status == "NOT_AUDIT_READY"
    assert payload.export_certified_report_allowed is False
    assert payload.comparison_disclaimer == EXPLORATORY_COMPARISON_DISCLAIMER
    assert len(payload.post_raw_points) == 90
    assert payload.post_missing_month_bands == ("2024-06",)
    assert len(payload.post_zero_dropout_spans) == 1
    assert payload.pre_weather_summary == wc.pre
    assert payload.post_weather_summary == wc.post
    assert payload.weather_comparison == wc
    assert payload.chart is not None
    assert payload.chart.chart_type == "exploratory_pre_post_comparison"
    svg_path = Path(payload.chart.file_path)
    assert svg_path.exists() and svg_path.stat().st_size > 0
    svg_text = svg_path.read_text(encoding="utf-8")
    assert "UNNORMALIZED RAW COMPARISON" in svg_text
    assert "No delta shading" in svg_text

    # Zero savings/counterfactual/delta keys anywhere in serialized payload
    serialized = json.loads(payload.model_dump_json())
    forbidden_keys = {
        "savings_pct",
        "avoided_kwh",
        "counterfactual_kwh",
        "raw_delta_kwh",
        "delta_pct",
        "cost_saved",
        "co2_saved_kg",
    }
    assert forbidden_keys.isdisjoint(serialized.keys())

    # Single-period exploratory payload still generates exploratory_raw_trend
    single = build_exploratory_trend_payload(
        payload_id="exp-single-01",
        site_id="site-syr-01",
        meter_profile=pre_profile,
        output_dir=tmp_path,
        chart_format="png",
    )
    assert single.chart is not None
    assert single.chart.chart_type == "exploratory_raw_trend"
    assert single.comparison_disclaimer is None

    # Refusal gates still raise TypeError on dual-period exploratory payload
    with pytest.raises(TypeError, match="ExploratoryTrendPayload"):
        export_executive_pdf(payload, tmp_path / "blocked.pdf")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ExploratoryTrendPayload"):
        export_retscreen_handoff(payload, tmp_path / "blocked.xlsx")  # type: ignore[arg-type]
    dummy_artifact = BaselineModelArtifact(
        baseline_model_id=sample_goodness_of_fit.baseline_model_id,
        site_id="site-syr-01",
        model_type=ModelType.CALTRACK_BILLING,
        granularity=Granularity.MONTHLY,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2023, 12, 31),
        opendsm_version="1.2.7",
        selected_model_name="hdd_only",
        parameters={"intercept": 100.0},
        serialized_model_json='{"ok": true}',
        training_sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=329,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
        ),
        fitted_at=datetime(2024, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(TypeError, match="ExploratoryTrendPayload"):
        build_audit_evidence_bundle(
            output_zip_path=tmp_path / "blocked.zip",
            bundle_id="bundle-blocked",
            site_id="site-syr-01",
            raw_inputs={"pre.csv": b"date,kwh\n2023-01-01,10\n"},
            weather_payloads={"weather.json": b"{}"},
            baseline_artifact=dummy_artifact,
            goodness_of_fit=sample_goodness_of_fit,
            savings=sample_savings,
            report_payload=payload,  # type: ignore[arg-type]
        )


def test_exploratory_pre_post_chart_elapsed_day_and_fr_locale(tmp_path: Path) -> None:
    pre_series = _make_daily_series(series_id="pre-el", start=date(2023, 1, 1), num_days=30)
    post_series = _make_daily_series(
        series_id="post-el", start=date(2024, 3, 1), num_days=30, base_kwh=28.0
    )
    pre_profile = _make_profile_from_series(pre_series, passed=False)
    post_profile = _make_profile_from_series(post_series, passed=False)

    payload = build_exploratory_trend_payload(
        payload_id="exp-el-fr",
        site_id="site-qc-01",
        meter_profile=pre_profile,
        post_meter_profile=post_profile,
        alignment_mode="elapsed_day",
        include_chart=False,
    )
    chart = generate_exploratory_pre_post_chart(
        payload,
        tmp_path / "pre_post_fr.svg",
        fmt="svg",
        locale="fr",
    )
    assert chart.chart_type == "exploratory_pre_post_comparison"
    assert "COMPARAISON BRUTE NON NORMALISÉE" in chart.caption
    assert re.search(r"\d{1,3},\d{3}", chart.caption) is None
    svg_text = Path(chart.file_path).read_text(encoding="utf-8")
    assert "D001" in svg_text
    assert re.search(r"\d{1,3},\d{3}", chart.caption) is None


def test_build_audit_comparison_payload_full_and_partial(
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    pre_series = _make_daily_series(series_id="pre-full", start=date(2023, 1, 1), num_days=365)
    pre_profile = _make_profile_from_series(pre_series, passed=True)
    pre_weather = _make_daily_weather(weather_id="w-pre-full", start=date(2023, 1, 1), num_days=365)

    post_full_series = _make_daily_series(
        series_id="post-full", start=date(2024, 1, 1), num_days=365, base_kwh=28.0
    )
    post_full_profile = _make_profile_from_series(post_full_series, passed=True)
    post_pts = tuple(
        EnergyTempPoint(
            period="post",
            timestamp=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i),
            observed_value=28.0 + (i % 5),
            temperature_c=-2.0 + (i % 20),
            counterfactual_value=36.0 + (i % 5),
        )
        for i in range(10)
    )
    wc = _make_weather_comparison()
    daily_fit = sample_goodness_of_fit.model_copy(
        update={
            "granularity": Granularity.DAILY,
            "thresholds": AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        }
    )

    full_cmp = build_audit_comparison_payload(
        comparison_id="cmp-full",
        site_id="site-syr-01",
        baseline_profile=pre_profile,
        reporting_profile=post_full_profile,
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        goodness_of_fit=daily_fit,
        savings=sample_savings,
        pre_weather_series=pre_weather,
        post_energy_temp_points=post_pts,
        alignment_mode="calendar_month_day",
    )
    assert full_cmp.reporting_span_days == 365
    assert full_cmp.is_partial_reporting_period is False
    assert full_cmp.partial_reporting_note is None
    assert any(
        pt.period == "pre" and pt.counterfactual_value is None
        for pt in full_cmp.energy_vs_temp_points
    )
    assert any(
        pt.period == "post" and pt.counterfactual_value is not None
        for pt in full_cmp.energy_vs_temp_points
    )
    assert any(pt.alignment_key == "01-01" for pt in full_cmp.calendar_aligned_series)
    assert AuditComparisonPayload.model_validate_json(full_cmp.model_dump_json()) == full_cmp

    # Partial 182-day daily Post
    post_partial_series = _make_daily_series(
        series_id="post-half", start=date(2024, 1, 1), num_days=182, base_kwh=28.0
    )
    post_partial_profile = _make_profile_from_series(post_partial_series, passed=False)
    partial_cmp = build_audit_comparison_payload(
        comparison_id="cmp-partial",
        site_id="site-syr-01",
        baseline_profile=pre_profile,
        reporting_profile=post_partial_profile,
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        goodness_of_fit=daily_fit,
        savings=sample_savings,
        pre_weather_series=pre_weather,
        post_energy_temp_points=post_pts,
        alignment_mode="elapsed_day",
    )
    assert partial_cmp.reporting_span_days == 182
    assert partial_cmp.is_partial_reporting_period is True
    assert partial_cmp.partial_reporting_note is not None
    assert "182" in partial_cmp.partial_reporting_note
    assert "D001" in {pt.alignment_key for pt in partial_cmp.calendar_aligned_series}

    # Partial monthly Post (< 12 months)
    monthly_pts = tuple(
        MeterPoint(
            timestamp=datetime(2024, m, 1, tzinfo=UTC),
            value=1000.0 + m * 10.0,
        )
        for m in range(1, 7)
    )
    monthly_series = MeterSeries(
        series_id="m-post-6",
        site_id="site-syr-01",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.MONTHLY,
        unit=EnergyUnit.KWH,
        points=monthly_pts,
    )
    monthly_profile = _make_profile_from_series(monthly_series, passed=False)
    monthly_cmp = build_audit_comparison_payload(
        comparison_id="cmp-monthly-partial",
        site_id="site-syr-01",
        baseline_profile=pre_profile.model_copy(
            update={"granularity": Granularity.MONTHLY, "normalized_series": None}
        ),
        reporting_profile=monthly_profile,
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        alignment_mode="calendar_month_day",
    )
    assert monthly_cmp.is_partial_reporting_period is True
    assert monthly_cmp.partial_reporting_note is not None
    assert "6 billing months" in monthly_cmp.partial_reporting_note
    assert "01" in {pt.alignment_key for pt in monthly_cmp.calendar_aligned_series}

    # Rejects non-post points inside post_energy_temp_points
    bad_pt = EnergyTempPoint(
        period="pre",
        timestamp=datetime(2023, 1, 1, tzinfo=UTC),
        observed_value=40.0,
        temperature_c=-1.0,
    )
    with pytest.raises(ValueError, match="period='post'"):
        build_audit_comparison_payload(
            comparison_id="cmp-bad",
            site_id="site-syr-01",
            baseline_profile=pre_profile,
            reporting_profile=post_full_profile,
            pre_weather_summary=wc.pre,
            post_weather_summary=wc.post,
            weather_comparison=wc,
            goodness_of_fit=daily_fit,
            savings=sample_savings,
            post_energy_temp_points=(bad_pt,),
        )

    # Rejects failing baseline sufficiency
    with pytest.raises(ValueError, match="sufficiency.passed"):
        build_audit_comparison_payload(
            comparison_id="cmp-bad-base",
            site_id="site-syr-01",
            baseline_profile=_make_profile_from_series(pre_series, passed=False),
            reporting_profile=post_full_profile,
            pre_weather_summary=wc.pre,
            post_weather_summary=wc.post,
            weather_comparison=wc,
            goodness_of_fit=daily_fit,
            savings=sample_savings,
        )


def test_energy_vs_temp_chart_audit_and_exploratory_en_fr(tmp_path: Path) -> None:
    points = (
        EnergyTempPoint(
            period="pre",
            timestamp=datetime(2023, 1, 15, tzinfo=UTC),
            observed_value=52.0,
            temperature_c=-5.0,
        ),
        EnergyTempPoint(
            period="pre",
            timestamp=datetime(2023, 7, 15, tzinfo=UTC),
            observed_value=30.0,
            temperature_c=24.0,
        ),
        EnergyTempPoint(
            period="post",
            timestamp=datetime(2024, 1, 15, tzinfo=UTC),
            observed_value=40.0,
            temperature_c=-4.0,
            counterfactual_value=50.0,
        ),
        EnergyTempPoint(
            period="post",
            timestamp=datetime(2024, 7, 15, tzinfo=UTC),
            observed_value=24.0,
            temperature_c=25.0,
            counterfactual_value=29.5,
        ),
    )

    audit_svg = generate_energy_vs_temp_chart(
        points=points,
        output_path=tmp_path / "evt_audit_en.svg",
        fmt="svg",
        locale="en",
        audit_ready=True,
    )
    assert audit_svg.chart_type == "energy_vs_temperature_scatter"
    audit_text = Path(audit_svg.file_path).read_text(encoding="utf-8")
    assert "opendsm Counterfactual Curve" in audit_text

    # Exploratory mode MUST suppress counterfactual/regression line even if values exist
    exp_svg = generate_energy_vs_temp_chart(
        points=points,
        output_path=tmp_path / "evt_exp_en.svg",
        fmt="svg",
        locale="en",
        audit_ready=False,
    )
    exp_text = Path(exp_svg.file_path).read_text(encoding="utf-8")
    assert "opendsm Counterfactual Curve" not in exp_text
    assert "NO REGRESSION MODEL" in exp_text

    # FR locale-safe PNG & SVG
    fr_svg = generate_energy_vs_temp_chart(
        points=points,
        output_path=tmp_path / "evt_audit_fr.svg",
        fmt="svg",
        locale="fr",
        audit_ready=True,
    )
    assert "courbe contrefactuelle opendsm" in fr_svg.caption
    assert re.search(r"\d{1,3},\d{3}", fr_svg.caption) is None
    fr_png = generate_energy_vs_temp_chart(
        points=points,
        output_path=tmp_path / "evt_audit_fr.png",
        fmt="png",
        locale="fr",
        audit_ready=False,
    )
    assert Path(fr_png.file_path).stat().st_size > 0


def test_executive_report_grounding_and_tamper_rejection_with_audit_comparison(
    tmp_path: Path,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_timestamp: datetime,
) -> None:
    wc = _make_weather_comparison()
    partial_post_profile = _make_profile_from_series(
        _make_daily_series(series_id="rep-half", start=date(2024, 1, 1), num_days=182),
        passed=False,
    )
    audit_cmp = build_audit_comparison_payload(
        comparison_id="cmp-exec-01",
        site_id="site-syr-01",
        baseline_profile=sample_meter_profile,
        reporting_profile=partial_post_profile,
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        post_energy_temp_points=(
            EnergyTempPoint(
                period="post",
                timestamp=datetime(2024, 1, 15, tzinfo=UTC),
                observed_value=36.5,
                temperature_c=-2.0,
                counterfactual_value=45.0,
            ),
            EnergyTempPoint(
                period="post",
                timestamp=datetime(2024, 6, 15, tzinfo=UTC),
                observed_value=22.0,
                temperature_c=21.0,
                counterfactual_value=25.5,
            ),
        ),
        generated_at=sample_timestamp,
    )

    # EN executive report + grounding + PDF export
    report_en = build_executive_report(
        report_id="rep-v22-en",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "en",
        generated_at=sample_timestamp,
        audit_comparison=audit_cmp,
        locale="en",
    )
    assert report_en.grounding_passed is True
    assert any(c.chart_type == "energy_vs_temperature_scatter" for c in report_en.charts)
    assert "Pre-vs-Post Weather Context (18 °C Base)" in report_en.markdown_report
    assert "3,200.0" in report_en.markdown_report
    assert "Partial Reporting Period Notice" in report_en.markdown_report
    assert "182" in report_en.markdown_report

    pdf_en = export_executive_pdf(
        report_en,
        tmp_path / "en" / "report_en.pdf",
        audit_comparison=audit_cmp,
    )
    assert pdf_en.read_bytes().startswith(b"%PDF-")

    # FR executive report + strict FR grounding + PDF export
    report_fr = build_executive_report(
        report_id="rep-v22-fr",
        site_id="site-qc-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "fr",
        generated_at=sample_timestamp,
        audit_comparison=audit_cmp,
        locale="fr",
        chart_format="svg",
    )
    assert report_fr.grounding_passed is True
    assert "Contexte météorologique avant/après (base 18 °C)" in report_fr.markdown_report
    assert "3 200,0" in report_fr.markdown_report
    assert "2 900,0" in report_fr.markdown_report
    assert "1,5" in report_fr.markdown_report
    assert "-300,0" in report_fr.markdown_report
    assert "3,200.0" not in report_fr.markdown_report

    # PDF export with SVG fallback re-render of energy_vs_temperature_scatter
    pdf_fr = export_executive_pdf(
        report_fr,
        tmp_path / "fr" / "report_fr.pdf",
        audit_comparison=audit_cmp,
    )
    assert pdf_fr.read_bytes().startswith(b"%PDF-")

    # Tampering rejection in EN
    tampered_en = report_en.model_copy(
        update={
            "markdown_report": report_en.markdown_report.replace("3,200.0", "9,999.0", 1),
        }
    )
    check_en = verify_report_grounding(tampered_en, audit_comparison=audit_cmp, locale="en")
    assert check_en.passed is False
    assert any(v.code == "ungrounded_number_in_markdown" for v in check_en.violations)

    # Tampering rejection in FR (FR format AND injected EN dot-decimal)
    tampered_fr_num = report_fr.model_copy(
        update={
            "markdown_report": report_fr.markdown_report.replace("3 200,0", "9 999,0", 1),
        }
    )
    check_fr_num = verify_report_grounding(tampered_fr_num, audit_comparison=audit_cmp, locale="fr")
    assert check_fr_num.passed is False
    assert any(v.code == "ungrounded_number_in_markdown" for v in check_fr_num.violations)

    tampered_fr_en_fmt = report_fr.model_copy(
        update={
            "html_report": report_fr.html_report.replace("1,5", "9.9", 1),
        }
    )
    with pytest.raises(GroundingVerificationError):
        export_executive_pdf(
            tampered_fr_en_fmt,
            tmp_path / "fr" / "blocked.pdf",
            audit_comparison=audit_cmp,
        )

    # Tampering reporting_span_days in FR must fail
    tampered_span_fr = report_fr.model_copy(
        update={
            "markdown_report": report_fr.markdown_report.replace("182 jours", "183 jours", 1),
        }
    )
    check_span = verify_report_grounding(tampered_span_fr, audit_comparison=audit_cmp, locale="fr")
    assert check_span.passed is False

    # Bare "18" injection (NOT "18 °C") must still be rejected
    tampered_bare_18 = report_en.model_copy(
        update={
            "markdown_report": report_en.markdown_report + "\nBonus claim: 18 kWh extra.\n",
        }
    )
    check_18 = verify_report_grounding(tampered_bare_18, audit_comparison=audit_cmp, locale="en")
    assert check_18.passed is False

    # Also verify non-impact on MonthlyComparisonRow-based fixture check
    assert isinstance(sample_savings.monthly_comparison[0], MonthlyComparisonRow)
