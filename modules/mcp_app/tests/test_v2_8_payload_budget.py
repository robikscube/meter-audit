"""Gate 2.8 tests for <100 KB SEP-1865 view payloads, aggregation conservation, and export UX."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from contracts.base import DataSufficiencyStatus, EnergyUnit, FuelType, Granularity
from contracts.meter import DataSufficiencyReport, MeterPoint, MeterProfile, MeterSeries
from contracts.mv import (
    AshraeG14Thresholds,
    GoodnessOfFitResult,
    MonthlyComparisonRow,
    SavingsResult,
)
from contracts.reporting import (
    AuditComparisonPayload,
    CalendarAlignedPoint,
    EnergyTempPoint,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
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
    assert board_bytes < MAX_INITIAL_PAYLOAD_BYTES
    assert board_bytes < HARD_SEP1865_LIMIT_BYTES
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
    assert board_size < MAX_INITIAL_PAYLOAD_BYTES
    assert board_size < HARD_SEP1865_LIMIT_BYTES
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
