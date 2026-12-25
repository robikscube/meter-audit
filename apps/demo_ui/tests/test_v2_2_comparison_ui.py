"""Gate 2.2 (v2.2.0) unit, API, and HTML/XSS tests for apps/demo_ui."""

from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

import apps.demo_ui.orchestrator as orch_mod
import apps.demo_ui.web as web_mod
from apps.demo_ui import create_demo_app
from apps.demo_ui.orchestrator import DemoRunResult, run_mcp_workflow
from contracts import (
    AshraeG14Thresholds,
    AuditComparisonPayload,
    CalendarAlignedPoint,
    CompareRetrofitPeriodsOutput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    EnergyTempPoint,
    EnergyUnit,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    MonthlyComparisonRow,
    PeriodWeatherSummary,
    SavingsResult,
    ToolStatus,
    WeatherComparisonSummary,
    ZeroDropoutSpan,
)
from contracts.reporting import EXPLORATORY_COMPARISON_DISCLAIMER

_SYRACUSE_CACHE = Path("evals/datasets/cache")
_SYRACUSE_MANIFEST = _SYRACUSE_CACHE / "syracuse" / "manifest.json"

_FORBIDDEN_EXPLORATORY_KEYS = frozenset(
    {
        "avoided_kwh",
        "counterfactual_kwh",
        "counterfactual_value",
        "savings_pct",
        "cost_saved",
        "co2_saved_kg",
        "delta_kwh",
        "kwh_delta",
        "raw_delta",
        "energy_delta",
        "baseline_model",
        "baseline_model_id",
        "goodness_of_fit",
        "regression",
        "regression_line",
    }
)


def _write_csv_pair(base_dir: Path, *, pre_days: int, post_days: int) -> tuple[Path, Path]:
    base_dir.mkdir(parents=True, exist_ok=True)
    pre_csv = base_dir / "pre.csv"
    post_csv = base_dir / "post.csv"

    def _fill(path: Path, start: date, days: int, offset: float) -> None:
        lines = ["date,kwh,outdoor_temp_c"]
        for i in range(days):
            day = start + timedelta(days=i)
            temp_c = 11.0 - 14.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0)
            hdd = max(0.0, 18.0 - temp_c)
            cdd = max(0.0, temp_c - 18.0)
            kwh = max(5.0, 95.0 + 3.8 * hdd + 2.2 * cdd - offset)
            lines.append(f"{day.isoformat()},{kwh:.4f},{temp_c:.4f}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    _fill(pre_csv, date(2023, 1, 1), pre_days, 0.0)
    _fill(post_csv, date(2024, 1, 1), post_days, 12.0)
    return pre_csv, post_csv


def _make_profile(
    *,
    file_path: str,
    site_id: str,
    start: date,
    end: date,
    observed_days: int,
    passed: bool,
    missing_months: tuple[str, ...] = (),
    date_gaps: tuple[DateGap, ...] = (),
    zero_spans: tuple[ZeroDropoutSpan, ...] = (),
) -> MeterProfile:
    ts0 = datetime(start.year, start.month, start.day, tzinfo=UTC)
    series = MeterSeries(
        series_id=f"s-{site_id}-{start.isoformat()}",
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="whole_building",
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        points=(
            MeterPoint(timestamp=ts0, value=42.5),
            MeterPoint(timestamp=ts0 + timedelta(days=1), value=40.1),
        ),
    )
    total = (end - start).days + 1
    missing_cnt = max(0, total - observed_days)
    missing_pct = round((missing_cnt / max(total, 1)) * 100.0, 4)
    return MeterProfile(
        file_path=file_path,
        detected_columns=("date", "kwh", "outdoor_temp_c"),
        mapped_timestamp_column="date",
        mapped_value_column="kwh",
        meter_scope="whole_building",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=start,
        date_end=end,
        total_intervals=total,
        missing_interval_count=missing_cnt,
        zero_dropout_spans=zero_spans,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS if passed else DataSufficiencyStatus.FAIL,
            passed=passed,
            min_required_days=329,
            observed_days=observed_days,
            missing_interval_count=missing_cnt,
            missing_interval_pct=missing_pct,
            reasons=() if passed else ("Insufficient baseline coverage (< 329 days).",),
            missing_calendar_months=missing_months,
            date_gaps=date_gaps,
            zero_dropout_spans=zero_spans,
            remediation_guidance=None if passed else "Supply missing summer months.",
        ),
        normalized_series=series,
    )


def _make_weather_comparison(
    *,
    post_end: date = date(2024, 12, 31),
    summary_note: str = "Post period was 1.5 °C warmer (lower HDD).",
) -> WeatherComparisonSummary:
    pre = PeriodWeatherSummary(
        period_start=date(2023, 1, 1),
        period_end=date(2023, 12, 31),
        observed_intervals=365,
        expected_intervals=365,
        coverage_pct=100.0,
        mean_temp_c=9.0,
        min_temp_c=-12.0,
        max_temp_c=29.0,
        hdd_18c=3400.0,
        cdd_18c=250.0,
    )
    post = PeriodWeatherSummary(
        period_start=date(2024, 1, 1),
        period_end=post_end,
        observed_intervals=(post_end - date(2024, 1, 1)).days + 1,
        expected_intervals=(post_end - date(2024, 1, 1)).days + 1,
        coverage_pct=100.0,
        mean_temp_c=10.5,
        min_temp_c=-8.5,
        max_temp_c=31.0,
        hdd_18c=2950.0,
        cdd_18c=320.0,
    )
    return WeatherComparisonSummary(
        pre=pre,
        post=post,
        mean_temp_delta_c=1.5,
        hdd_18c_delta=-450.0,
        cdd_18c_delta=70.0,
        summary_note=summary_note,
    )


def _make_dual_period_exploratory(
    *,
    note: str = "Post period was 1.5 °C warmer.",
    evidence: str = "Exact 0.0 on companion channels",
) -> ExploratoryTrendPayload:
    wc = _make_weather_comparison(summary_note=note)
    zero_spans = (
        ZeroDropoutSpan(
            span_start=date(2022, 4, 6),
            span_end=date(2022, 6, 1),
            zero_days=57,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence=evidence,
        ),
    )
    gaps = (
        DateGap(
            gap_start=date(2022, 4, 6),
            gap_end=date(2022, 6, 1),
            missing_days=57,
            reason="meter_dropout_zero_filled",
        ),
        DateGap(
            gap_start=date(2022, 7, 1),
            gap_end=date(2022, 8, 31),
            missing_days=62,
            reason="explicit_missing",
        ),
    )
    pre_profile = _make_profile(
        file_path="daily_341_1_before.csv",
        site_id="syr-341-1",
        start=date(2022, 1, 1),
        end=date(2022, 12, 31),
        observed_days=246,
        passed=False,
        missing_months=("2022-07", "2022-08"),
        date_gaps=gaps,
        zero_spans=zero_spans,
    )
    post_profile = _make_profile(
        file_path="daily_341_1_after.csv",
        site_id="syr-341-1",
        start=date(2023, 1, 1),
        end=date(2023, 12, 31),
        observed_days=365,
        passed=True,
    )
    return ExploratoryTrendPayload(
        payload_id="exp-syr-341-1",
        site_id="syr-341-1",
        generated_at=datetime(2025, 1, 1, tzinfo=UTC),
        meter_profile=pre_profile,
        raw_points=(
            ExploratoryDataPoint(
                timestamp=datetime(2022, 1, 1, tzinfo=UTC),
                observed_value=24.0,
                temperature_c=-3.0,
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2022, 4, 10, tzinfo=UTC),
                observed_value=None,
                temperature_c=6.5,
                zero_classification="meter_dropout_zero_filled",
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2022, 12, 1, tzinfo=UTC),
                observed_value=21.0,
                temperature_c=1.0,
            ),
        ),
        missing_month_bands=("2022-07", "2022-08"),
        date_gaps=gaps,
        zero_dropout_spans=zero_spans,
        post_meter_profile=post_profile,
        post_raw_points=(
            ExploratoryDataPoint(
                timestamp=datetime(2023, 1, 1, tzinfo=UTC),
                observed_value=14.0,
                temperature_c=-1.0,
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2023, 7, 1, tzinfo=UTC),
                observed_value=8.0,
                temperature_c=24.5,
            ),
        ),
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        alignment_mode="calendar_month_day",
        comparison_disclaimer=EXPLORATORY_COMPARISON_DISCLAIMER,
        remediation_summary="Provide missing July–August 2022 baseline readings.",
    )


def _make_audit_comparison(
    *,
    is_partial: bool,
    span_days: int,
    partial_note: str | None = None,
    weather_note: str = "Post period was 1.5 °C warmer (lower HDD).",
) -> AuditComparisonPayload:
    post_end = date(2024, 1, 1) + timedelta(days=span_days - 1)
    wc = _make_weather_comparison(post_end=post_end, summary_note=weather_note)
    pre_profile = _make_profile(
        file_path="pre.csv",
        site_id="site-cmp",
        start=date(2023, 1, 1),
        end=date(2023, 12, 31),
        observed_days=365,
        passed=True,
    )
    post_profile = _make_profile(
        file_path="post.csv",
        site_id="site-cmp",
        start=date(2024, 1, 1),
        end=post_end,
        observed_days=span_days,
        passed=not is_partial,
    )
    fit = GoodnessOfFitResult(
        baseline_model_id="mdl-cmp-1",
        granularity=Granularity.DAILY,
        cv_rmse=12.4,
        nmbe=0.3,
        r_squared=0.91,
        n_observations=365,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        passes_ashrae_g14=True,
    )
    savings = SavingsResult(
        baseline_model_id="mdl-cmp-1",
        reporting_start=date(2024, 1, 1),
        reporting_end=post_end,
        unit=EnergyUnit.KWH,
        counterfactual_kwh=18000.0 if is_partial else 36000.0,
        actual_kwh=15000.0 if is_partial else 30000.0,
        avoided_kwh=3000.0 if is_partial else 6000.0,
        savings_pct=16.6667,
        uncertainty_pct=3.2,
        statistically_significant=True,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=post_end,
                counterfactual_kwh=18000.0 if is_partial else 36000.0,
                actual_kwh=15000.0 if is_partial else 30000.0,
                avoided_kwh=3000.0 if is_partial else 6000.0,
            ),
        ),
    )
    points = (
        EnergyTempPoint(
            period="pre",
            timestamp=datetime(2023, 1, 15, tzinfo=UTC),
            observed_value=145.0,
            temperature_c=-2.0,
            counterfactual_value=None,
        ),
        EnergyTempPoint(
            period="pre",
            timestamp=datetime(2023, 7, 15, tzinfo=UTC),
            observed_value=110.0,
            temperature_c=23.0,
            counterfactual_value=None,
        ),
        EnergyTempPoint(
            period="post",
            timestamp=datetime(2024, 1, 15, tzinfo=UTC),
            observed_value=122.0,
            temperature_c=-1.0,
            counterfactual_value=141.0,
        ),
        EnergyTempPoint(
            period="post",
            timestamp=datetime(2024, 6, 15, tzinfo=UTC),
            observed_value=95.0,
            temperature_c=21.0,
            counterfactual_value=108.0,
        ),
    )
    return AuditComparisonPayload(
        comparison_id="cmp-site-1",
        site_id="site-cmp",
        generated_at=datetime(2025, 1, 1, tzinfo=UTC),
        baseline_profile=pre_profile,
        reporting_profile=post_profile,
        pre_weather_summary=wc.pre,
        post_weather_summary=wc.post,
        weather_comparison=wc,
        goodness_of_fit=fit,
        savings=savings,
        reporting_span_days=span_days,
        is_partial_reporting_period=is_partial,
        partial_reporting_note=partial_note,
        alignment_mode="calendar_month_day",
        energy_vs_temp_points=points,
        calendar_aligned_series=(
            CalendarAlignedPoint(
                alignment_key="01-15",
                pre_observed_value=145.0,
                post_observed_value=122.0,
                post_counterfactual_value=141.0,
                pre_temperature_c=-2.0,
                post_temperature_c=-1.0,
            ),
        ),
    )


def _assert_no_forbidden_keys(obj: Any, path: str = "$") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in _FORBIDDEN_EXPLORATORY_KEYS, f"Leaked key {k!r} at {path}.{k}"
            _assert_no_forbidden_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_forbidden_keys(item, f"{path}[{idx}]")


def test_dual_period_exploratory_json_zero_delta_and_403_exports(tmp_path: Path) -> None:
    exp = _make_dual_period_exploratory()
    raw_exp = json.loads(exp.model_dump_json())
    assert raw_exp["audit_status"] == "NOT_AUDIT_READY"
    assert raw_exp["comparison_disclaimer"] == EXPLORATORY_COMPARISON_DISCLAIMER
    assert len(raw_exp["post_raw_points"]) == 2
    assert raw_exp["pre_weather_summary"]["hdd_18c"] == 3400.0
    assert raw_exp["post_weather_summary"]["hdd_18c"] == 2950.0
    assert raw_exp["weather_comparison"]["mean_temp_delta_c"] == 1.5
    _assert_no_forbidden_keys(raw_exp)

    run_res = DemoRunResult(
        ok=False,
        label="Syracuse 341_1 Dual-Period",
        weather_source="bundled_csv",
        audit_ready=False,
        pre_profile=exp.meter_profile,
        post_profile=exp.post_meter_profile,
        exploratory_trend=exp,
        audit_comparison=None,
        error_message="Insufficient baseline data.",
    )
    parsed = DemoRunResult.model_validate_json(run_res.model_dump_json())
    assert parsed.audit_comparison is None
    assert parsed.exploratory_trend is not None
    assert len(parsed.exploratory_trend.post_raw_points) == 2

    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        for endpoint in ("/api/export/pdf", "/api/export/evidence-bundle", "/api/export/retscreen"):
            r_exp = client.post(endpoint, json={"exploratory_trend": raw_exp})
            assert r_exp.status_code == 403
            assert r_exp.json()["error_code"] == "NOT_AUDIT_READY"

            r_run = client.post(
                endpoint, json={"run_result": json.loads(run_res.model_dump_json())}
            )
            assert r_run.status_code == 403
            assert r_run.json()["error_code"] == "NOT_AUDIT_READY"


@pytest.mark.parametrize(
    ("is_partial", "span_days", "partial_note"),
    [
        (False, 365, None),
        (
            True,
            182,
            "Reporting period spans 182 days (< 329 days); no annual extrapolation applied.",
        ),
    ],
)
def test_audit_comparison_full_and_partial_post_roundtrip(
    is_partial: bool, span_days: int, partial_note: str | None
) -> None:
    ac = _make_audit_comparison(
        is_partial=is_partial, span_days=span_days, partial_note=partial_note
    )
    res = DemoRunResult(
        ok=True,
        label="ComStock Audit Comparison",
        weather_source="bundled_csv",
        audit_ready=True,
        pre_profile=ac.baseline_profile,
        post_profile=ac.reporting_profile,
        goodness_of_fit=ac.goodness_of_fit,
        savings=ac.savings,
        audit_comparison=ac,
        exploratory_trend=None,
    )
    body = json.loads(res.model_dump_json())
    assert body["audit_ready"] is True
    assert body["exploratory_trend"] is None
    assert body["audit_comparison"]["is_partial_reporting_period"] is is_partial
    assert body["audit_comparison"]["reporting_span_days"] == span_days
    assert body["audit_comparison"]["partial_reporting_note"] == partial_note
    assert body["audit_comparison"]["weather_comparison"]["mean_temp_delta_c"] == 1.5
    pts = body["audit_comparison"]["energy_vs_temp_points"]
    assert any(p["period"] == "pre" and p["counterfactual_value"] is None for p in pts)
    assert any(p["period"] == "post" and p["counterfactual_value"] is not None for p in pts)


def test_orchestrator_delegates_to_compare_retrofit_periods_when_exposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pre_csv, post_csv = _write_csv_pair(tmp_path / "data", pre_days=365, post_days=182)
    ac = _make_audit_comparison(
        is_partial=True,
        span_days=182,
        partial_note="6-month partial post period; no annual extrapolation.",
    )
    exp = _make_dual_period_exploratory()

    mode: dict[str, str] = {"value": "audit"}
    captured_args: dict[str, Any] = {}

    class _FakeTool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.input_schema: dict[str, Any] = {"properties": {}}

    class _FakeCallResult:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.structured_content = payload

    class _FakeToolsListing:
        tools = [_FakeTool("compare_retrofit_periods")]

    class _FakeClient:
        def __init__(self, _server: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def list_tools(self) -> _FakeToolsListing:
            return _FakeToolsListing()

        async def call_tool(self, name: str, args: dict[str, Any]) -> _FakeCallResult:
            assert name == "compare_retrofit_periods"
            captured_args.clear()
            captured_args.update(args)
            if mode["value"] == "audit":
                out = CompareRetrofitPeriodsOutput(
                    status=ToolStatus.OK,
                    audit_ready=True,
                    audit_comparison=ac,
                    exploratory_trend=None,
                )
            else:
                out = CompareRetrofitPeriodsOutput(
                    status=ToolStatus.INSUFFICIENT_DATA,
                    audit_ready=False,
                    audit_comparison=None,
                    exploratory_trend=exp,
                    baseline_model=None,
                )
            return _FakeCallResult(json.loads(out.model_dump_json()))

    monkeypatch.setattr(orch_mod, "Client", _FakeClient)

    # 1. Audit-ready partial Post via compare_retrofit_periods
    res_ok = asyncio.run(
        run_mcp_workflow(
            label="Partial Post Test",
            pre_csv=pre_csv,
            post_csv=post_csv,
            weather_mode="bundled",
            alignment_mode="elapsed_day",
        )
    )
    assert captured_args["alignment_mode"] == "elapsed_day"
    assert res_ok.ok is True
    assert res_ok.audit_ready is True
    assert res_ok.audit_comparison is not None
    assert res_ok.audit_comparison.is_partial_reporting_period is True
    assert res_ok.exploratory_trend is None
    assert len(res_ok.tool_trace) >= 5
    assert any(t.tool == "compare_retrofit_periods" for t in res_ok.tool_trace)
    assert any(t.tool == "detect_nre" for t in res_ok.tool_trace)

    # 2. Insufficient Pre dual-period exploratory via compare_retrofit_periods
    mode["value"] = "insufficient"
    res_fail = asyncio.run(
        run_mcp_workflow(
            label="Syracuse Fail-Closed Test",
            pre_csv=pre_csv,
            post_csv=post_csv,
            weather_mode="bundled",
        )
    )
    assert res_fail.ok is False
    assert res_fail.audit_ready is False
    assert res_fail.audit_comparison is None
    assert res_fail.baseline_model is None
    assert res_fail.savings is None
    assert res_fail.exploratory_trend is not None
    assert len(res_fail.exploratory_trend.post_raw_points) == 2


def test_preset_route_validates_alignment_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pre_csv, post_csv = _write_csv_pair(tmp_path / "rmv2", pre_days=365, post_days=365)
    manifest = {
        "dataset": "rmv2",
        "records": [
            {
                "building_num": 1,
                "pre": {
                    "daily": {"path": str(pre_csv), "start": "2023-01-01", "end": "2023-12-31"}
                },
                "post": {
                    "daily": {"path": str(post_csv), "start": "2024-01-01", "end": "2024-12-30"}
                },
            }
        ],
    }
    (tmp_path / "rmv2" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    captured: dict[str, Any] = {}

    async def _fake_workflow(**kwargs: Any) -> DemoRunResult:
        captured.update(kwargs)
        ac = _make_audit_comparison(is_partial=False, span_days=365)
        return DemoRunResult(
            ok=True,
            label=str(kwargs["label"]),
            weather_source="bundled_csv",
            audit_ready=True,
            audit_comparison=ac,
            alignment_mode=kwargs["alignment_mode"],
        )

    monkeypatch.setattr(web_mod, "run_mcp_workflow", _fake_workflow)

    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        bad = client.post(
            "/api/run/preset",
            json={"dataset_id": "rmv2_1", "alignment_mode": "bogus_mode"},
        )
        assert bad.status_code == 400
        assert "alignment_mode" in bad.json()["error_message"]

        good = client.post(
            "/api/run/preset",
            json={"dataset_id": "rmv2_1", "alignment_mode": "elapsed_day"},
        )
        assert good.status_code == 200
        assert captured["alignment_mode"] == "elapsed_day"
        assert good.json()["audit_comparison"]["reporting_span_days"] == 365


def test_index_html_v2_2_toggles_disclaimers_bilingual_and_xss_escaping(tmp_path: Path) -> None:
    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

        # Permanent banner & disabled export buttons preserved
        assert "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA" in html
        assert "NON PRÊT POUR L'AUDIT" in html
        for btn_id in (
            "exp-btn-certified-report",
            "exp-btn-export-pdf",
            "exp-btn-evidence-bundle",
            "exp-btn-retscreen",
        ):
            assert f'id="{btn_id}"' in html

        # Overlap (default) / Side-by-Side accessible toggle
        assert 'id="exp-view-toggle"' in html
        assert 'role="group"' in html
        assert 'id="btn-mode-overlap"' in html
        assert 'data-mode="overlap" aria-pressed="true"' in html
        assert 'id="btn-mode-side"' in html
        assert 'data-mode="side_by_side" aria-pressed="false"' in html

        # Un-normalized disclaimer in EN & FR
        assert "Un-normalized raw comparison — weather not adjusted; not verified savings." in html
        assert (
            "Comparaison brute non normalisée — météo non ajustée ; "
            "ne constitue pas des économies vérifiées."
        ) in html

        # Exploratory comparison elements (zero regression line, temp strip, Pre|Post cards)
        assert 'id="exp-pre-post-cards"' in html
        assert 'id="exploratory-temp-strip"' in html
        assert 'id="exploratory-scatter"' in html
        assert "NO regression line" in html
        assert "NO delta shading" in html

        # Audit-ready comparison elements
        assert 'id="partial-reporting-badge"' in html
        assert 'id="audit-weather-bar"' in html
        assert 'id="audit-scatter-section"' in html
        assert 'id="audit-scatter"' in html
        assert "OpenDSM Counterfactual Curve" in html
        assert "No annual extrapolation applied." in html
        assert "Aucune extrapolation annuelle appliquée." in html

        # XSS escaping checks on every v2.2 dynamic note/label interpolation
        assert "esc(wc.summary_note)" in html
        assert "esc(ac.partial_reporting_note" in html
        assert "esc(ac.reporting_span_days)" in html
        assert "esc(s.evidence)" in html
        assert "esc(p.timestamp)" in html
        assert "esc(exp.meter_profile.date_start)" in html
        assert "esc(unit)" in html
        assert "esc(t.weatherShiftTitle)" in html

        # Ensure no raw `${...}` injection of untrusted notes inside v2.2 renderers
        for dangerous in (
            "${wc.summary_note}",
            "${ac.partial_reporting_note}",
            "${s.evidence}",
            "${p.timestamp}",
            "${exp.remediation_summary}",
        ):
            assert dangerous not in html, f"Unescaped interpolation found: {dangerous}"

        # Confirm esc() function encodes <, >, &, ", '
        esc_fn = re.search(r"const esc = \(s\) => [^\n]+", html)
        assert esc_fn is not None
        for token in ("&amp;", "&lt;", "&gt;", "&quot;", "&#39;"):
            assert token in esc_fn.group(0)


@pytest.mark.skipif(not _SYRACUSE_MANIFEST.exists(), reason="Syracuse cache manifest not present")
def test_real_syracuse_dual_period_if_cached() -> None:
    res = asyncio.run(
        run_mcp_workflow(
            label="Syracuse 341_1",
            pre_csv=_SYRACUSE_CACHE / "syracuse" / "daily_341_1_before.csv",
            post_csv=_SYRACUSE_CACHE / "syracuse" / "daily_341_1_after.csv",
            value_column="hvac_kwh",
            weather_mode="bundled",
        )
    )
    assert res.ok is False
    assert res.audit_ready is False
    assert res.savings is None
    assert res.audit_comparison is None
    assert res.exploratory_trend is not None
    _assert_no_forbidden_keys(json.loads(res.exploratory_trend.model_dump_json()))
