"""Gate 2.8 tests for <100 KB SEP-1865 view payloads, aggregation conservation, and export UX."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from contracts.base import DataSufficiencyStatus, EnergyUnit, FuelType, Granularity
from contracts.mcp_app import (
    NOT_AUDIT_READY_BANNER,
    BillTableRow,
    ReviewBoardPayload,
    TimeSeriesPlotPoint,
)
from contracts.meter import (
    DataSufficiencyReport,
    DateGap,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ZeroDropoutSpan,
)
from contracts.mv import (
    AshraeG14Thresholds,
    ComplianceGateResult,
    GoodnessOfFitResult,
    MdsTriageResult,
    MonthlyComparisonRow,
    ProgramComplianceVerdict,
    SavingsResult,
    SlopeBreakDiagnostic,
)
from contracts.reporting import (
    EXPLORATORY_COMPARISON_DISCLAIMER,
    AuditComparisonPayload,
    CalendarAlignedPoint,
    ChartArtifact,
    ComplianceChecklistItem,
    EnergyTempPoint,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    GroundedMetricClaim,
)
from contracts.weather import PeriodWeatherSummary, WeatherComparisonSummary
from modules.mcp_app import (
    ALLOWED_APP_ONLY_TOOLS,
    ALLOWED_BRIDGE_METHODS,
    HARD_SEP1865_LIMIT_BYTES,
    MAX_INITIAL_PAYLOAD_BYTES,
    MAX_TEMP_BINS_PER_PERIOD,
    build_review_board_payload,
    render_review_board_html,
    sanitize_audit_comparison_for_view,
    sanitize_exploratory_trend_for_view,
    verify_html_csp_and_design_invariants,
)
from modules.mcp_app.board import (
    MAX_VIEW_MARKDOWN_CHARS,
    OMITTED_VIEW_HTML_PLACEHOLDER,
    sanitize_executive_report_for_view,
    serialize_review_board_payload,
)


def _make_hourly_meter_profile(
    start: date,
    days: int,
    *,
    site_id: str,
    passed: bool,
    base_kwh: float = 10.0,
) -> MeterProfile:
    points: list[MeterPoint] = []
    start_dt = datetime(start.year, start.month, start.day, tzinfo=UTC)
    for h in range(days * 24):
        ts = start_dt + timedelta(hours=h)
        temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * h / (365.0 * 24.0))
        val = round(base_kwh + max(0.0, 18.0 - temp_c) * 0.25 + (h % 5) * 0.1, 4)
        points.append(MeterPoint(timestamp=ts, value=val))
    series = MeterSeries(
        series_id=f"hr-{site_id}-{start.isoformat()}",
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.HOURLY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(points),
    )
    end_date = start + timedelta(days=days)
    return MeterProfile(
        file_path=f"raw/{site_id}_{start.isoformat()}.csv",
        detected_columns=("timestamp", "kwh"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.HOURLY,
        date_start=start,
        date_end=end_date,
        total_intervals=len(points),
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS if passed else DataSufficiencyStatus.FAIL,
            passed=passed,
            min_required_days=365,
            observed_days=days,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=() if passed else ("Insufficient baseline span for hourly model.",),
        ),
        normalized_series=series,
    )


def _make_24mo_hourly_audit_comparison() -> AuditComparisonPayload:
    pre_prof = _make_hourly_meter_profile(
        date(2023, 1, 1), 365, site_id="BDG2-HOURLY", passed=True, base_kwh=12.0
    )
    post_prof = _make_hourly_meter_profile(
        date(2024, 1, 1), 365, site_id="BDG2-HOURLY", passed=True, base_kwh=10.0
    )
    pre_summary = PeriodWeatherSummary(
        period_start=date(2023, 1, 1),
        period_end=date(2023, 12, 31),
        observed_intervals=8760,
        expected_intervals=8760,
        coverage_pct=100.0,
        mean_temp_c=12.0,
        min_temp_c=-3.0,
        max_temp_c=27.0,
        hdd_18c=2500.0,
        cdd_18c=300.0,
    )
    post_summary = PeriodWeatherSummary(
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 30),
        observed_intervals=8760,
        expected_intervals=8760,
        coverage_pct=100.0,
        mean_temp_c=12.5,
        min_temp_c=-2.5,
        max_temp_c=27.5,
        hdd_18c=2400.0,
        cdd_18c=320.0,
    )
    weather_cmp = WeatherComparisonSummary(
        pre=pre_summary,
        post=post_summary,
        mean_temp_delta_c=0.5,
        hdd_18c_delta=-100.0,
        cdd_18c_delta=20.0,
        summary_note="Slightly milder post-retrofit year.",
    )
    gof = GoodnessOfFitResult(
        baseline_model_id="mdl-bdg2-hourly-001",
        granularity=Granularity.HOURLY,
        cv_rmse=9.4,
        nmbe=0.05,
        r_squared=0.92,
        n_observations=8760,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.HOURLY),
        passes_ashrae_g14=True,
    )
    monthly = tuple(
        MonthlyComparisonRow(
            period_start=date(2024, m, 1),
            period_end=date(2024, m, 28),
            counterfactual_kwh=10_000.0,
            actual_kwh=8_500.0,
            avoided_kwh=1_500.0,
            avg_temperature_c=10.0,
        )
        for m in range(1, 13)
    )
    savings = SavingsResult(
        baseline_model_id="mdl-bdg2-hourly-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 30),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=120_000.0,
        actual_kwh=102_000.0,
        avoided_kwh=18_000.0,
        savings_pct=15.0,
        uncertainty_pct=2.4,
        statistically_significant=True,
        rate_per_kwh=0.14,
        co2_factor_kg_per_kwh=0.25,
        cost_saved=2_520.0,
        currency="CAD",
        co2_saved_kg=4_500.0,
        monthly_comparison=monthly,
    )
    evt_points: list[EnergyTempPoint] = []
    cal_points: list[CalendarAlignedPoint] = []
    pre_start = datetime(2023, 1, 1, tzinfo=UTC)
    post_start = datetime(2024, 1, 1, tzinfo=UTC)
    for h in range(8760):
        t_c = round(12.0 - 15.0 * math.cos(2.0 * math.pi * h / 8760.0), 3)
        pre_v = round(12.0 + (h % 7) * 0.2, 4)
        post_v = round(10.0 + (h % 5) * 0.2, 4)
        cf_v = round(12.5 + (h % 7) * 0.2, 4)
        evt_points.append(
            EnergyTempPoint(
                period="pre",
                timestamp=pre_start + timedelta(hours=h),
                observed_value=pre_v,
                temperature_c=t_c,
            )
        )
        evt_points.append(
            EnergyTempPoint(
                period="post",
                timestamp=post_start + timedelta(hours=h),
                observed_value=post_v,
                temperature_c=t_c,
                counterfactual_value=cf_v,
            )
        )
        day_iso = (post_start + timedelta(hours=h)).date().isoformat()
        cal_points.append(
            CalendarAlignedPoint(
                alignment_key=day_iso,
                pre_observed_value=pre_v,
                post_observed_value=post_v,
                post_counterfactual_value=cf_v,
                pre_temperature_c=t_c,
                post_temperature_c=t_c,
            )
        )

    return AuditComparisonPayload(
        comparison_id="cmp-bdg2-24mo-hourly",
        site_id="BDG2-HOURLY",
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
        baseline_profile=pre_prof,
        reporting_profile=post_prof,
        pre_weather_summary=pre_summary,
        post_weather_summary=post_summary,
        weather_comparison=weather_cmp,
        goodness_of_fit=gof,
        savings=savings,
        reporting_span_days=365,
        is_partial_reporting_period=False,
        alignment_mode="calendar_month_day",
        energy_vs_temp_points=tuple(evt_points),
        calendar_aligned_series=tuple(cal_points),
    )


def _make_24mo_hourly_exploratory() -> ExploratoryTrendPayload:
    prof = _make_hourly_meter_profile(
        date(2023, 1, 1), 730, site_id="BDG2-EXP-24M", passed=False, base_kwh=9.5
    )
    start_dt = datetime(2023, 1, 1, tzinfo=UTC)
    raw_pts = tuple(
        ExploratoryDataPoint(
            timestamp=start_dt + timedelta(hours=h),
            observed_value=round(9.5 + (h % 6) * 0.25, 4),
            temperature_c=round(10.0 - 14.0 * math.cos(2.0 * math.pi * h / 8760.0), 3),
        )
        for h in range(730 * 24)
    )
    return ExploratoryTrendPayload(
        payload_id="exp-24mo-hourly",
        site_id="BDG2-EXP-24M",
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
        meter_profile=prof,
        raw_points=raw_pts,
        remediation_summary="Provide continuous verified baseline intervals.",
    )


def test_24mo_hourly_audit_comparison_and_board_under_100kb_with_conservation() -> None:
    raw_cmp = _make_24mo_hourly_audit_comparison()
    raw_size = len(raw_cmp.model_dump_json().encode("utf-8"))
    assert raw_size > 1_000_000  # Confirm fixture is genuinely huge (>1 MB)

    expected_post_sum = sum(
        p.post_observed_value for p in raw_cmp.calendar_aligned_series if p.post_observed_value
    )
    expected_cf_sum = sum(
        p.post_counterfactual_value
        for p in raw_cmp.calendar_aligned_series
        if p.post_counterfactual_value
    )
    expected_temp_mean = sum(
        p.post_temperature_c for p in raw_cmp.calendar_aligned_series if p.post_temperature_c
    ) / len(raw_cmp.calendar_aligned_series)

    sanitized, level = sanitize_audit_comparison_for_view(raw_cmp)
    san_size = len(sanitized.model_dump_json().encode("utf-8"))
    assert san_size < MAX_INITIAL_PAYLOAD_BYTES
    assert san_size < HARD_SEP1865_LIMIT_BYTES
    assert level in ("daily", "weekly", "biweekly")
    assert sanitized.baseline_profile.normalized_series is None
    assert sanitized.reporting_profile.normalized_series is None
    assert len(sanitized.energy_vs_temp_points) <= MAX_TEMP_BINS_PER_PERIOD * 2
    assert sanitized.savings == raw_cmp.savings
    assert sanitized.goodness_of_fit == raw_cmp.goodness_of_fit

    # Exact energy sum conservation across aggregated calendar_aligned_series.
    agg_post_sum = sum(
        p.post_observed_value for p in sanitized.calendar_aligned_series if p.post_observed_value
    )
    agg_cf_sum = sum(
        p.post_counterfactual_value
        for p in sanitized.calendar_aligned_series
        if p.post_counterfactual_value
    )
    assert agg_post_sum == pytest.approx(expected_post_sum, rel=1e-6, abs=1e-3)
    assert agg_cf_sum == pytest.approx(expected_cf_sum, rel=1e-6, abs=1e-3)

    # ReviewBoardPayload deduplicates calendar_aligned_series and stays < 98 KB.
    board = build_review_board_payload(audit_comparison=raw_cmp)
    board_bytes = len(board.model_dump_json().encode("utf-8"))
    compact_json = serialize_review_board_payload(board)
    compact_bytes = len(compact_json.encode("utf-8"))
    assert compact_bytes < board_bytes < MAX_INITIAL_PAYLOAD_BYTES
    assert board_bytes < HARD_SEP1865_LIMIT_BYTES
    assert ReviewBoardPayload.model_validate_json(compact_json) == board
    assert board.aggregation_level in ("daily", "weekly", "biweekly")
    assert board.full_resolution_available is True
    assert board.audit_comparison is not None
    assert board.audit_comparison.calendar_aligned_series == ()
    assert board.audit_comparison.baseline_profile.normalized_series is None
    assert board.audit_comparison.reporting_profile.normalized_series is None
    assert board.audit_comparison.savings == raw_cmp.savings

    board_post_sum = sum(p.actual_kwh for p in board.series if p.actual_kwh is not None)
    board_cf_sum = sum(
        p.counterfactual_kwh for p in board.series if p.counterfactual_kwh is not None
    )
    assert board_post_sum == pytest.approx(expected_post_sum, rel=1e-6, abs=1e-3)
    assert board_cf_sum == pytest.approx(expected_cf_sum, rel=1e-6, abs=1e-3)
    assert expected_temp_mean == pytest.approx(
        sum(p.post_temperature_c for p in sanitized.calendar_aligned_series if p.post_temperature_c)
        / len(sanitized.calendar_aligned_series),
        abs=0.05,
    )


def test_24mo_hourly_exploratory_under_100kb_with_conservation() -> None:
    raw_exp = _make_24mo_hourly_exploratory()
    assert len(raw_exp.model_dump_json().encode("utf-8")) > 1_000_000

    expected_obs_sum = sum(
        p.observed_value for p in raw_exp.raw_points if p.observed_value is not None
    )

    sanitized, level = sanitize_exploratory_trend_for_view(raw_exp)
    san_size = len(sanitized.model_dump_json().encode("utf-8"))
    assert san_size < MAX_INITIAL_PAYLOAD_BYTES
    assert san_size < HARD_SEP1865_LIMIT_BYTES
    assert level in ("daily", "weekly", "biweekly")
    assert sanitized.meter_profile.normalized_series is None

    agg_sum = sum(p.observed_value for p in sanitized.raw_points if p.observed_value is not None)
    assert agg_sum == pytest.approx(expected_obs_sum, rel=1e-6, abs=1e-3)

    board = build_review_board_payload(exploratory_trend=raw_exp)
    board_size = len(board.model_dump_json().encode("utf-8"))
    compact_json = serialize_review_board_payload(board)
    compact_size = len(compact_json.encode("utf-8"))
    assert compact_size < board_size < MAX_INITIAL_PAYLOAD_BYTES
    assert board_size < HARD_SEP1865_LIMIT_BYTES
    assert ReviewBoardPayload.model_validate_json(compact_json) == board
    assert board.exploratory_trend is not None
    assert len(board.exploratory_trend.raw_points) == 1
    assert board.exploratory_trend.post_raw_points == ()
    assert board.exploratory_trend.chart is None
    assert board.mode == "exploratory"
    assert board.audit_ready is False
    assert board.aggregation_level in ("weekly", "biweekly")
    assert board.full_resolution_available is True
    assert all(pt.counterfactual_kwh is None for pt in board.series)

    board_sum = sum(p.actual_kwh for p in board.series if p.actual_kwh is not None)
    assert board_sum == pytest.approx(expected_obs_sum, rel=1e-6, abs=1e-3)


def test_html_replaces_ui_download_file_with_export_review_artifact_and_agg_badge() -> None:
    assert "ui/download-file" not in ALLOWED_BRIDGE_METHODS
    assert "export_review_artifact" in ALLOWED_APP_ONLY_TOOLS

    html = render_review_board_html()
    assert "ui/download-file" not in html
    assert "export_review_artifact" in html
    assert "data-aggregation-level" in html
    assert "hourly drill-down in Tab 2" in html
    assert "détail horaire dans l'onglet 2" in html
    assert "confirm(" not in html
    assert "alert(" not in html
    assert verify_html_csp_and_design_invariants(html) == []

    # Verifier rejects reintroduced ui/download-file.
    mutated = html.replace("export_review_artifact", "ui/download-file", 1)
    violations = verify_html_csp_and_design_invariants(mutated)
    assert any("ui/download-file" in v for v in violations), violations


def _make_daily_meter_profile(
    start: date,
    days: int,
    *,
    site_id: str,
    passed: bool,
    base_kwh: float = 240.0,
) -> MeterProfile:
    pts: list[MeterPoint] = []
    for i in range(days):
        day = start + timedelta(days=i)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        val = round(base_kwh + (i % 13) * 3.14159, 5)
        pts.append(MeterPoint(timestamp=ts, value=val))
    series = MeterSeries(
        series_id=f"daily-{site_id}-{start.isoformat()}",
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(pts),
    )
    end_date = start + timedelta(days=days)
    return MeterProfile(
        file_path=f"cleaned/{site_id}_{start.isoformat()}.csv",
        detected_columns=("date", "kwh"),
        mapped_timestamp_column="date",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=start,
        date_end=end_date,
        total_intervals=days,
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS if passed else DataSufficiencyStatus.FAIL,
            passed=passed,
            min_required_days=329,
            observed_days=days,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=() if passed else ("Insufficient baseline span (< 329 days).",),
            missing_calendar_months=() if passed else ("2022-05", "2022-07"),
            date_gaps=()
            if passed
            else (
                DateGap(
                    gap_start=date(2022, 4, 6),
                    gap_end=date(2022, 6, 1),
                    missing_days=57,
                    reason="meter_dropout_zero_filled",
                ),
            ),
            zero_dropout_spans=()
            if passed
            else (
                ZeroDropoutSpan(
                    span_start=date(2022, 4, 6),
                    span_end=date(2022, 6, 1),
                    zero_days=57,
                    classification="meter_dropout_zero_filled",
                    converted_to_null=True,
                    evidence="57 consecutive zero days with companion dropout.",
                ),
            ),
        ),
        zero_dropout_spans=()
        if passed
        else (
            ZeroDropoutSpan(
                span_start=date(2022, 4, 6),
                span_end=date(2022, 6, 1),
                zero_days=57,
                classification="meter_dropout_zero_filled",
                converted_to_null=True,
                evidence="57 consecutive zero days with companion dropout.",
            ),
        ),
        normalized_series=series,
    )


def _make_heavy_365d_executive_report(
    *,
    site_id: str = "OPENDSM-110596",
    grounding_passed: bool = True,
) -> tuple[ExecutiveReportPayload, tuple[TimeSeriesPlotPoint, ...], tuple[BillTableRow, ...]]:
    model_id = "mdl-opendsm-110596"
    profile = _make_daily_meter_profile(date(2023, 1, 1), 365, site_id=site_id, passed=True)
    verdict = ProgramComplianceVerdict(
        profile_id="ieso_epp_v1_2_2",
        profile_name="IESO Energy Performance Program",
        vintage="v1.2.2",
        passed=True,
        gates=(
            ComplianceGateResult(
                gate_id="cv_rmse",
                label="CV(RMSE) <= 25%",
                binding=True,
                status="pass",
                observed_value=11.42,
                threshold_value=25.0,
                unit="%",
                detail="CV(RMSE) = 11.42% <= 25.0%",
            ),
            ComplianceGateResult(
                gate_id="nmbe",
                label="|NMBE| <= 0.5%",
                binding=True,
                status="pass",
                observed_value=0.04,
                threshold_value=0.5,
                unit="%",
                detail="NMBE = +0.04% within +/-0.5%",
            ),
        ),
        routing_guidance=("Daily granularity meets IESO EPP v1.2.2 eligibility.",),
    )
    mds = MdsTriageResult(
        profile_id="ieso_epp_v1_2_2",
        granularity=Granularity.DAILY,
        confidence_level=0.90,
        fsu_ceiling_pct=50.0,
        t_statistic=1.649,
        n_baseline=365,
        n_prime_raw=210.5,
        n_prime_effective=210.5,
        m_reporting=365,
        num_model_params=4,
        lag1_autocorr=0.27,
        cv_rmse_pct=11.42,
        cv_rmse_autocorr_pct=12.18,
        mds_pct=4.15,
        mds_mwh_per_year=4.2,
        target_savings_pct=12.5,
        program_cliff_pct=5.0,
        clears_mds=True,
        clears_program_cliff=True,
    )
    gof = GoodnessOfFitResult(
        baseline_model_id=model_id,
        granularity=Granularity.DAILY,
        cv_rmse=11.423456,
        nmbe=0.041234,
        r_squared=0.913456,
        n_observations=365,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        passes_ashrae_g14=True,
        program_verdict=verdict,
        mds_triage=mds,
    )
    monthly = tuple(
        MonthlyComparisonRow(
            period_start=date(2024, m, 1),
            period_end=date(2024, m, 28),
            counterfactual_kwh=8_500.1234,
            actual_kwh=7_437.608,
            avoided_kwh=1_062.5154,
            avg_temperature_c=round(10.0 - 14.0 * math.cos(2.0 * math.pi * m / 12.0), 3),
        )
        for m in range(1, 13)
    )
    savings = SavingsResult(
        baseline_model_id=model_id,
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=102_001.4808,
        actual_kwh=89_251.296,
        avoided_kwh=12_750.1848,
        savings_pct=12.500001,
        uncertainty_pct=2.1456,
        statistically_significant=True,
        rate_per_kwh=0.145,
        co2_factor_kg_per_kwh=0.03,
        cost_saved=1_848.78,
        currency="CAD",
        co2_saved_kg=382.51,
        monthly_comparison=monthly,
    )
    slope_diag = SlopeBreakDiagnostic(
        detected=True,
        threshold_temp_c=-15.0,
        cold_observation_count=18,
        warm_slope_kwh_per_c=-4.1,
        cold_slope_kwh_per_c=-9.7,
        slope_ratio=2.3659,
        breakpoint_temp_c=-15.2,
        diagnostic_note="Cold-climate backup resistance switchover below -15 C.",
    )
    checklist = (
        ComplianceChecklistItem(
            standard="ASHRAE_G14",
            requirement_id="G14-CVRMSE",
            requirement_label="CV(RMSE) <= 25%",
            status="pass",
            evidence="CV(RMSE) = 11.42%",
        ),
        ComplianceChecklistItem(
            standard="ISO_50015",
            requirement_id="ISO-01",
            requirement_label="Measurement boundary verified",
            status="pass",
            evidence="Whole-building daily electric meter.",
        ),
    )
    claims: list[GroundedMetricClaim] = []
    for i in range(20):
        is_verified = True if grounding_passed else (i != 3)
        val = 100.0 + i * 12.3456
        claims.append(
            GroundedMetricClaim(
                claim_id=f"claim-{i:02d}",
                source_tool="calculate_savings" if i % 2 == 0 else "evaluate_fit",
                source_field=f"metric_field_{i}",
                expected_value=round(val, 4),
                rendered_text=f"Deterministic grounded metric claim #{i}: {val:.2f}",
                verified=is_verified,
            )
        )
    html_report = (
        "<html><body>" + ("<p>Audit detail block for review.</p>" * 580) + "</body></html>"
    )
    markdown_report = "# Executive M&V Summary\n\n" + (
        "Avoided energy savings verified deterministically against CalTRACK daily model.\n" * 105
    )
    assert len(html_report.encode("utf-8")) >= 20_000
    assert len(markdown_report.encode("utf-8")) >= 8_000

    report = ExecutiveReportPayload(
        report_id="rpt-365d-heavy",
        site_id=site_id,
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
        meter_profile=profile,
        goodness_of_fit=gof,
        savings=savings,
        slope_break_diagnostic=slope_diag,
        compliance_checklist=checklist,
        charts=(
            ChartArtifact(
                chart_type="actual_vs_counterfactual",
                file_path="exports/actual_vs_cf.png",
                mime_type="image/png",
                caption="Actual vs counterfactual daily consumption.",
            ),
            ChartArtifact(
                chart_type="energy_vs_temperature_scatter",
                file_path="exports/energy_vs_temp.png",
                mime_type="image/png",
                caption="Daily consumption vs outdoor air temperature.",
            ),
        ),
        markdown_report=markdown_report,
        html_report=html_report,
        grounded_claims=tuple(claims),
        grounding_passed=grounding_passed,
    )

    series_pts: list[TimeSeriesPlotPoint] = []
    bill_rows: list[BillTableRow] = []
    rep_start = date(2024, 1, 1)
    for d in range(365):
        day = rep_start + timedelta(days=d)
        iso = day.isoformat()
        temp_c = 11.23456 - 14.87654 * math.cos(2.0 * math.pi * d / 365.0)
        cf_kwh = 279.456789 + max(0.0, 18.0 - temp_c) * 3.123456
        act_kwh = cf_kwh * 0.8754321
        series_pts.append(
            TimeSeriesPlotPoint(
                date=iso,
                label=iso,
                actual_kwh=act_kwh,
                counterfactual_kwh=cf_kwh,
                temperature_c=temp_c,
                is_gap=False,
            )
        )
        bill_rows.append(
            BillTableRow(
                row_id=f"day-{d:03d}",
                period_start=iso,
                period_end=iso,
                fuel_type=FuelType.ELECTRICITY,
                consumption_value=round(act_kwh, 2),
                unit=EnergyUnit.KWH,
                avg_temperature_c=round(temp_c, 1),
                status="ok",
                source_note="",
            )
        )
    return report, tuple(series_pts), tuple(bill_rows)


def test_365d_daily_executive_report_stays_daily_under_98kb_and_round_trips() -> None:
    report, daily_series, daily_rows = _make_heavy_365d_executive_report()
    raw_report_bytes = len(report.model_dump_json().encode("utf-8"))
    assert raw_report_bytes > 35_000

    board = build_review_board_payload(
        executive_report=report,
        series=daily_series,
        initial_rows=daily_rows,
        total_row_count=len(daily_rows),
    )
    compact_json = serialize_review_board_payload(board)
    compact_bytes = len(compact_json.encode("utf-8"))

    assert compact_bytes < MAX_INITIAL_PAYLOAD_BYTES
    assert board.aggregation_level in ("raw", "daily")
    assert len(board.series) == 365
    assert len(board.initial_rows) >= 25
    assert board.total_row_count == 365

    # ExecutiveReportPayload view sanitization & verbatim M&V KPI retention.
    assert board.executive_report is not None
    exec_view = board.executive_report
    assert exec_view.html_report == OMITTED_VIEW_HTML_PLACEHOLDER
    assert len(exec_view.markdown_report) <= MAX_VIEW_MARKDOWN_CHARS
    assert exec_view.markdown_report.endswith("...")
    assert len(exec_view.grounded_claims) == 1
    assert exec_view.grounded_claims[0].verified is True
    assert exec_view.charts == ()
    assert exec_view.meter_profile.normalized_series is None
    assert exec_view.goodness_of_fit == report.goodness_of_fit
    assert exec_view.goodness_of_fit.program_verdict == report.goodness_of_fit.program_verdict
    assert exec_view.goodness_of_fit.mds_triage == report.goodness_of_fit.mds_triage
    assert exec_view.savings == report.savings
    assert exec_view.compliance_checklist == report.compliance_checklist
    assert exec_view.slope_break_diagnostic == report.slope_break_diagnostic

    # View series floats rounded (energy -> 2 decimals, temperature -> 1 decimal).
    for orig, view_pt in zip(daily_series, board.series, strict=True):
        assert orig.actual_kwh is not None and view_pt.actual_kwh == round(orig.actual_kwh, 2)
        assert orig.counterfactual_kwh is not None
        assert view_pt.counterfactual_kwh == round(orig.counterfactual_kwh, 2)
        assert orig.temperature_c is not None
        assert view_pt.temperature_c == round(orig.temperature_c, 1)

    # Lossless round-trip validation of compact JSON.
    restored = ReviewBoardPayload.model_validate_json(compact_json)
    assert restored == board

    # Verify grounding_passed=False preserves first unverified claim and round-trips cleanly.
    unverified_report, _, _ = _make_heavy_365d_executive_report(grounding_passed=False)
    sanitized_unverified = sanitize_executive_report_for_view(unverified_report)
    assert sanitized_unverified.grounding_passed is False
    assert len(sanitized_unverified.grounded_claims) == 1
    assert sanitized_unverified.grounded_claims[0].verified is False
    assert sanitized_unverified.grounded_claims[0].claim_id == "claim-03"
    unverified_board = build_review_board_payload(
        executive_report=unverified_report,
        series=daily_series,
        initial_rows=daily_rows,
    )
    unverified_json = serialize_review_board_payload(unverified_board)
    assert len(unverified_json.encode("utf-8")) < MAX_INITIAL_PAYLOAD_BYTES
    assert ReviewBoardPayload.model_validate_json(unverified_json) == unverified_board


def test_317d_exploratory_deduplicated_under_55kb_with_fail_closed_and_post_invariants() -> None:
    pre_prof = _make_daily_meter_profile(
        date(2022, 1, 1), 317, site_id="SYR-341-1", passed=False, base_kwh=48.0
    )
    post_prof = _make_daily_meter_profile(
        date(2023, 1, 1), 120, site_id="SYR-341-1", passed=False, base_kwh=39.0
    )
    pre_start = datetime(2022, 1, 1, tzinfo=UTC)
    raw_pts: list[ExploratoryDataPoint] = []
    for i in range(317):
        ts = pre_start + timedelta(days=i)
        temp_c = round(10.0 - 16.0 * math.cos(2.0 * math.pi * i / 365.0), 4)
        # Include an explicit None at index 0 to verify exclude_defaults=True round-trip safety
        # on required-nullable `observed_value: float | None`.
        if i == 0 or 95 <= i < 152:
            raw_pts.append(
                ExploratoryDataPoint(
                    timestamp=ts,
                    observed_value=None,
                    temperature_c=temp_c,
                    zero_classification="meter_dropout_zero_filled",
                )
            )
        else:
            raw_pts.append(
                ExploratoryDataPoint(
                    timestamp=ts,
                    observed_value=round(48.123456 + (i % 11) * 1.2345, 5),
                    temperature_c=temp_c,
                )
            )
    post_start = datetime(2023, 1, 1, tzinfo=UTC)
    post_pts = tuple(
        ExploratoryDataPoint(
            timestamp=post_start + timedelta(days=i),
            observed_value=round(39.4567 + (i % 9) * 0.9876, 5),
            temperature_c=round(11.0 - 15.0 * math.cos(2.0 * math.pi * i / 365.0), 4),
        )
        for i in range(120)
    )
    raw_exp = ExploratoryTrendPayload(
        payload_id="exp-syr-341-1",
        site_id="SYR-341-1",
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
        meter_profile=pre_prof,
        raw_points=tuple(raw_pts),
        missing_month_bands=("2022-05", "2022-07"),
        date_gaps=pre_prof.sufficiency.date_gaps,
        zero_dropout_spans=pre_prof.zero_dropout_spans,
        post_meter_profile=post_prof,
        post_raw_points=post_pts,
        comparison_disclaimer=EXPLORATORY_COMPARISON_DISCLAIMER,
        remediation_summary="Provide 12 continuous baseline months including missing summer bills.",
        chart=ChartArtifact(
            chart_type="exploratory_pre_post_comparison",
            file_path="exports/syr_341_1_exp.png",
            mime_type="image/png",
            caption="Unnormalized pre vs post raw daily consumption.",
        ),
    )

    # Direct callers of sanitize_exploratory_trend_for_view still receive multi-point raw_points.
    direct_sanitized, _ = sanitize_exploratory_trend_for_view(raw_exp)
    assert len(direct_sanitized.raw_points) > 1

    # ReviewBoardPayload deduplicates exploratory_trend.raw_points and stays < 55 KB.
    board = build_review_board_payload(exploratory_trend=raw_exp)
    compact_json = serialize_review_board_payload(board)
    compact_bytes = len(compact_json.encode("utf-8"))

    assert compact_bytes < 55_000
    assert board.mode == "exploratory"
    assert board.audit_ready is False
    assert board.export_certified_report_allowed is False
    assert board.warning_banner == NOT_AUDIT_READY_BANNER
    assert board.aggregation_level in ("raw", "daily")
    assert len(board.series) == 317
    assert len(board.initial_rows) == 100
    assert all(pt.counterfactual_kwh is None for pt in board.series)

    assert board.exploratory_trend is not None
    assert len(board.exploratory_trend.raw_points) == 1
    assert board.exploratory_trend.raw_points[0].observed_value is None
    assert board.exploratory_trend.post_raw_points == ()
    assert board.exploratory_trend.chart is None
    assert board.exploratory_trend.meter_profile.normalized_series is None
    assert board.exploratory_trend.post_meter_profile is not None
    assert board.exploratory_trend.post_meter_profile.normalized_series is None
    assert board.exploratory_trend.comparison_disclaimer == EXPLORATORY_COMPARISON_DISCLAIMER

    # Lossless round-trip preserves null observed_value, disclaimer, and fail-closed invariants.
    restored = ReviewBoardPayload.model_validate_json(compact_json)
    assert restored == board
