"""Unit, CSP, payload-budget, XSS-escaping, and fail-closed tests for `modules/mcp_app/`."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta

import pytest

from contracts.base import (
    DataSufficiencyStatus,
    EnergyUnit,
    FuelType,
    Granularity,
)
from contracts.mcp_app import (
    NOT_AUDIT_READY_BANNER,
    BillTableRow,
    PreAuditFlag,
    ReviewBoardPayload,
    TimeSeriesPlotPoint,
)
from contracts.meter import (
    DataSufficiencyReport,
    DateGap,
    MeterProfile,
    ZeroDropoutSpan,
)
from contracts.mv import (
    AshraeG14Thresholds,
    GoodnessOfFitResult,
    MonthlyComparisonRow,
    NreChangePoint,
    NreDetectionResult,
    SavingsResult,
    SlopeBreakDiagnostic,
)
from contracts.reporting import (
    ComplianceChecklistItem,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    GroundedMetricClaim,
)
from modules.mcp_app import (
    ALLOWED_APP_ONLY_TOOLS,
    ALLOWED_BRIDGE_METHODS,
    DEFAULT_IFRAME_CSP,
    MAX_INITIAL_PAYLOAD_BYTES,
    MAX_INITIAL_ROWS,
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    build_review_board_payload,
    escape_json_for_html_script,
    get_review_board_resource_meta,
    render_review_board_html,
    verify_html_csp_and_design_invariants,
)
from modules.mcp_app.html_template import _BOARD_CSS, _BOARD_JS, _compact_css, _compact_js

_PAYLOAD_SCRIPT_RE = re.compile(
    r'<script\s+type="application/json"\s+id="ma-initial-payload">(.*?)</script>',
    re.DOTALL,
)


def _make_passing_profile(site_id: str = "BDG2-TEST") -> MeterProfile:
    return MeterProfile(
        file_path="cleaned/meter_daily.csv",
        detected_columns=("timestamp", "kwh"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 12, 31),
        total_intervals=366,
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=329,
            observed_days=366,
            missing_interval_count=0,
            missing_interval_pct=0.0,
        ),
    )


def _make_executive_report(site_id: str = "BDG2-TEST") -> ExecutiveReportPayload:
    model_id = "mdl-bdg2-001"
    gof = GoodnessOfFitResult(
        baseline_model_id=model_id,
        granularity=Granularity.DAILY,
        cv_rmse=10.2,
        nmbe=0.1,
        r_squared=0.91,
        n_observations=365,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        passes_ashrae_g14=True,
    )
    monthly = (
        MonthlyComparisonRow(
            period_start=date(2025, 1, 1),
            period_end=date(2025, 1, 31),
            counterfactual_kwh=1200.0,
            actual_kwh=950.0,
            avoided_kwh=250.0,
            avg_temperature_c=-17.5,
        ),
        MonthlyComparisonRow(
            period_start=date(2025, 2, 1),
            period_end=date(2025, 2, 28),
            counterfactual_kwh=1100.0,
            actual_kwh=900.0,
            avoided_kwh=200.0,
            avg_temperature_c=-8.0,
        ),
    )
    savings = SavingsResult(
        baseline_model_id=model_id,
        reporting_start=date(2025, 1, 1),
        reporting_end=date(2025, 2, 28),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=2300.0,
        actual_kwh=1850.0,
        avoided_kwh=450.0,
        savings_pct=19.565,
        uncertainty_pct=3.1,
        statistically_significant=True,
        rate_per_kwh=0.15,
        co2_factor_kg_per_kwh=0.40,
        cost_saved=67.50,
        currency="USD",
        co2_saved_kg=180.0,
        monthly_comparison=monthly,
    )
    return ExecutiveReportPayload(
        report_id="rpt-001",
        site_id=site_id,
        generated_at=datetime(2025, 3, 1, tzinfo=UTC),
        meter_profile=_make_passing_profile(site_id),
        goodness_of_fit=gof,
        savings=savings,
        slope_break_diagnostic=SlopeBreakDiagnostic(
            detected=True,
            threshold_temp_c=-15.0,
            cold_observation_count=12,
            warm_slope_kwh_per_c=-4.2,
            cold_slope_kwh_per_c=-10.8,
            slope_ratio=2.57,
            breakpoint_temp_c=-15.5,
            diagnostic_note="Backup resistance heat switchover observed below -15 C.",
        ),
        compliance_checklist=(
            ComplianceChecklistItem(
                standard="ASHRAE_G14",
                requirement_id="G14-CVRMSE",
                requirement_label="CV(RMSE) <= 25%",
                status="pass",
                evidence="CV(RMSE) = 10.2%",
            ),
            ComplianceChecklistItem(
                standard="ISO_50015",
                requirement_id="ISO-01",
                requirement_label="Measurement boundary documented",
                status="pass",
                evidence="Whole-building daily electric meter.",
            ),
        ),
        markdown_report="# Executive Summary\n\nAvoided 450.00 kWh (19.57%).",
        html_report="<h1>Executive Summary</h1>",
        grounded_claims=(
            GroundedMetricClaim(
                claim_id="c1",
                source_tool="calculate_savings",
                source_field="avoided_kwh",
                expected_value=450.0,
                rendered_text="450.00 kWh",
                verified=True,
            ),
        ),
        grounding_passed=True,
    )


def _make_exploratory_trend(site_id: str = "SYR-341-1") -> ExploratoryTrendPayload:
    profile = MeterProfile(
        file_path="raw/daily_341_1_before.csv",
        detected_columns=("timestamp", "kwh"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2022, 1, 1),
        date_end=date(2022, 10, 31),
        total_intervals=304,
        missing_interval_count=57,
        zero_dropout_spans=(
            ZeroDropoutSpan(
                span_start=date(2022, 4, 6),
                span_end=date(2022, 6, 1),
                zero_days=57,
                classification="meter_dropout_zero_filled",
                converted_to_null=True,
                evidence="57 consecutive zero days with companion dropout.",
            ),
        ),
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=365,
            observed_days=247,
            missing_interval_count=57,
            missing_interval_pct=18.75,
            reasons=("Insufficient baseline span (< 365 days).",),
            missing_calendar_months=("2022-05", "2022-07", "2022-08"),
            date_gaps=(
                DateGap(
                    gap_start=date(2022, 4, 6),
                    gap_end=date(2022, 6, 1),
                    missing_days=57,
                    reason="meter_dropout_zero_filled",
                ),
            ),
        ),
    )
    return ExploratoryTrendPayload(
        payload_id="exp-001",
        site_id=site_id,
        generated_at=datetime(2025, 3, 1, tzinfo=UTC),
        meter_profile=profile,
        raw_points=(
            ExploratoryDataPoint(
                timestamp=datetime(2022, 1, 1, tzinfo=UTC),
                observed_value=42.5,
                temperature_c=-18.0,
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2022, 4, 10, tzinfo=UTC),
                observed_value=None,
                temperature_c=9.0,
                zero_classification="meter_dropout_zero_filled",
            ),
            ExploratoryDataPoint(
                timestamp=datetime(2022, 9, 15, tzinfo=UTC),
                observed_value=31.0,
                temperature_c=21.0,
            ),
        ),
        missing_month_bands=("2022-05", "2022-07", "2022-08"),
        date_gaps=(
            DateGap(
                gap_start=date(2022, 4, 6),
                gap_end=date(2022, 6, 1),
                missing_days=57,
                reason="meter_dropout_zero_filled",
            ),
        ),
        zero_dropout_spans=profile.zero_dropout_spans,
        remediation_summary="Provide 12 continuous months including missing summer bills.",
    )


def _make_nre_result(model_id: str = "mdl-bdg2-001") -> NreDetectionResult:
    return NreDetectionResult(
        baseline_model_id=model_id,
        granularity=Granularity.DAILY,
        method="pelt_l2",
        penalty_value=10.0,
        min_segment_size=14,
        n_observations=60,
        change_points=(
            NreChangePoint(
                index=10,
                change_date=date(2025, 1, 1),
                segment_start=date(2025, 1, 1),
                segment_end=date(2025, 2, 28),
                pre_mean_residual=1.0,
                post_mean_residual=15.0,
                mean_shift=14.0,
                z_score=3.8,
                severity="high",
                explanation="Persistent step increase in load residual.",
            ),
        ),
        nre_detected=True,
        diagnostic_summary="1 high-severity change point detected.",
    )


def _make_rows(count: int, *, note_suffix: str = "") -> list[BillTableRow]:
    start = date(2024, 1, 1)
    rows: list[BillTableRow] = []
    for idx in range(count):
        day = start + timedelta(days=idx)
        rows.append(
            BillTableRow(
                row_id=f"row-{idx}",
                period_start=day.isoformat(),
                period_end=day.isoformat(),
                fuel_type=FuelType.ELECTRICITY,
                consumption_value=100.0 + idx,
                unit=EnergyUnit.KWH,
                avg_temperature_c=10.0,
                status="ok",
                source_note=f"note-{idx}{note_suffix}",
            )
        )
    return rows


def test_public_constants_and_resource_meta_deep_copy() -> None:
    assert MCP_APP_RESOURCE_URI == "ui://meter-audit/review-board"
    assert MCP_APP_MIME_TYPE == "text/html;profile=mcp-app"
    assert MAX_INITIAL_PAYLOAD_BYTES == 98_000
    assert DEFAULT_IFRAME_CSP == {
        "connectDomains": [],
        "resourceDomains": [],
        "frameDomains": [],
        "baseUriDomains": [],
    }
    meta = get_review_board_resource_meta()
    assert meta == {"ui": {"csp": DEFAULT_IFRAME_CSP, "prefersBorder": True}}
    # Mutating returned copy must not mutate DEFAULT_IFRAME_CSP.
    meta["ui"]["csp"]["connectDomains"].append("evil.example")
    assert DEFAULT_IFRAME_CSP["connectDomains"] == []


def test_build_audit_ready_payload_and_invariants() -> None:
    report = _make_executive_report()
    nre = _make_nre_result(report.goodness_of_fit.baseline_model_id)
    payload = build_review_board_payload(executive_report=report, nre_result=nre)

    assert payload.mode == "audit_ready"
    assert payload.audit_ready is True
    assert payload.export_certified_report_allowed is True
    assert payload.warning_banner is None
    assert payload.nre_result == nre
    assert len(payload.series) == 2
    assert len(payload.exports) == 3
    assert all(exp.ready for exp in payload.exports)

    html = render_review_board_html(initial_payload=payload)
    assert verify_html_csp_and_design_invariants(html) == []
    assert "BDG2-TEST" in html
    assert len(payload.model_dump_json().encode("utf-8")) < MAX_INITIAL_PAYLOAD_BYTES


def test_build_exploratory_payload_fails_closed() -> None:
    exp = _make_exploratory_trend()
    payload = build_review_board_payload(exploratory_trend=exp)

    assert payload.mode == "exploratory"
    assert payload.audit_ready is False
    assert payload.export_certified_report_allowed is False
    assert payload.warning_banner == NOT_AUDIT_READY_BANNER
    assert payload.executive_report is None
    assert payload.audit_comparison is None
    assert all(pt.counterfactual_kwh is None for pt in payload.series)
    assert all(not e.ready for e in payload.exports)

    html = render_review_board_html(initial_payload=payload)
    assert verify_html_csp_and_design_invariants(html) == []
    assert NOT_AUDIT_READY_BANNER in html


def test_build_payload_rejects_mixed_or_missing_sources_and_exploratory_counterfactual() -> None:
    report = _make_executive_report()
    exp = _make_exploratory_trend()

    with pytest.raises(ValueError, match="Cannot mix"):
        build_review_board_payload(executive_report=report, exploratory_trend=exp)

    with pytest.raises(ValueError, match="Provide either"):
        build_review_board_payload()

    with pytest.raises(ValueError, match="counterfactual_kwh must be None"):
        build_review_board_payload(
            exploratory_trend=exp,
            series=(
                TimeSeriesPlotPoint(
                    date="2022-01-01",
                    label="2022-01-01",
                    actual_kwh=10.0,
                    counterfactual_kwh=12.0,
                ),
            ),
        )


def test_initial_rows_capped_at_100_preserving_total_row_count() -> None:
    report = _make_executive_report()
    rows = _make_rows(1500)
    payload = build_review_board_payload(
        executive_report=report,
        initial_rows=rows,
        total_row_count=1500,
    )
    assert MAX_INITIAL_ROWS == 100
    assert len(payload.initial_rows) == 100
    assert payload.total_row_count == 1500
    assert len(payload.model_dump_json().encode("utf-8")) < MAX_INITIAL_PAYLOAD_BYTES


def test_payload_budget_shrinks_initial_rows_under_limit() -> None:
    report = _make_executive_report()
    # Each row ~15 KB so 100 rows (~1.5 MB) exceeds MAX_INITIAL_PAYLOAD_BYTES (98,000 B).
    heavy_rows = _make_rows(100, note_suffix="x" * 15_000)
    payload = build_review_board_payload(
        executive_report=report,
        initial_rows=heavy_rows,
        total_row_count=250,
    )
    assert len(payload.initial_rows) < 100
    assert payload.total_row_count == 250
    assert len(payload.model_dump_json().encode("utf-8")) < MAX_INITIAL_PAYLOAD_BYTES

    with pytest.raises(ValueError, match="exceeds budget"):
        build_review_board_payload(
            executive_report=report,
            initial_rows=(),
            max_payload_bytes=100,
        )


def test_render_without_initial_payload_passes_all_invariants() -> None:
    html = render_review_board_html()
    assert verify_html_csp_and_design_invariants(html) == []
    for method in ALLOWED_BRIDGE_METHODS:
        assert method in html
    for tool_name in ALLOWED_APP_ONLY_TOOLS:
        assert tool_name in html


def test_xss_and_script_breakout_escaping_round_trips() -> None:
    evil = '</script><script>alert("xss")</script>&\u2028mid\u2029end'
    escaped = escape_json_for_html_script(json.dumps({"s": evil}, ensure_ascii=False))
    assert "<" not in escaped
    assert ">" not in escaped
    assert "&" not in escaped
    assert "\u2028" not in escaped
    assert "\u2029" not in escaped

    report = _make_executive_report()
    flag = PreAuditFlag(
        flag_id="flag-xss-1",
        site_id=report.site_id,
        target_type="chart_range",
        target_id="range-1",
        target_label="Test",
        category="general",
        note=evil,
        created_at=datetime(2025, 3, 2, tzinfo=UTC),
    )
    payload = build_review_board_payload(executive_report=report, flags=(flag,))
    html = render_review_board_html(initial_payload=payload)
    assert verify_html_csp_and_design_invariants(html) == []
    assert "</script><script>alert" not in html

    match = _PAYLOAD_SCRIPT_RE.search(html)
    assert match is not None
    parsed = json.loads(match.group(1))
    assert parsed["flags"][0]["note"] == evil


@pytest.mark.parametrize(
    ("mutation_target", "replacement", "expected_fragment"),
    [
        (
            '<meta name="color-scheme" content="light dark" />',
            "",
            "color-scheme",
        ),
        (
            "--ma-markup-accent",
            "--ma-other-accent",
            "--ma-markup-accent",
        ),
        (
            "ui/update-model-context",
            "ui/noop",
            "ui/update-model-context",
        ),
        (
            'role="tablist"',
            'role="list"',
            'role="tablist"',
        ),
        (
            "</head>",
            '<script src="https://cdn.example.com/app.js"></script></head>',
            "External",
        ),
        (
            "</head>",
            "<script>fetch('/api')</script></head>",
            "Forbidden network API",
        ),
        (
            "</head>",
            "<script>el.innerHTML = x;</script></head>",
            "Unsafe DOM/JS sink",
        ),
        (
            "</body>",
            "<button>Re-run Baseline</button></body>",
            "Forbidden mutation control",
        ),
        (
            '<script type="application/json" id="ma-initial-payload">null</script>',
            '<script type="application/json" id="ma-initial-payload">{"x":"</script>"}</script>',
            "script breakout",
        ),
    ],
)
def test_verify_html_csp_and_design_invariants_detects_violations(
    mutation_target: str,
    replacement: str,
    expected_fragment: str,
) -> None:
    baseline = render_review_board_html()
    assert mutation_target in baseline
    mutated = baseline.replace(mutation_target, replacement)
    violations = verify_html_csp_and_design_invariants(mutated)
    assert any(expected_fragment in msg for msg in violations), violations


def test_hidden_attribute_and_sparkline_scaling_css_regression() -> None:
    html = render_review_board_html()
    assert "[hidden]{display:none !important}" in html
    assert ".ma-skeleton[hidden]{display:none}" in html
    assert ".ma-sparkline-wrap .ma-chart-svg{width:100%;height:100%}" in html
    assert 'preserveAspectRatio:"none"' in html
    assert '"vector-effect":"non-scaling-stroke"' in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_autodetected_four_host_themes_contract() -> None:
    html = render_review_board_html()
    for theme_id in ("codex-light", "codex-dark", "claude-light", "claude-dark"):
        assert f'"{theme_id}"' in html
    assert "function detectHostFamily(" in html
    assert "function detectColorScheme(" in html
    assert "prefers-color-scheme: dark" in html
    assert "applyHostContext(res.hostContext,res.hostInfo)" in html
    assert "vscode-dark" not in html
    assert "chatgpt-light" not in html
    assert "theme-select" not in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_range_selection_preview_and_hover_ux_contract() -> None:
    html = render_review_board_html()
    assert "ma-preview-marquee" in html
    assert "ma-active-marquee" in html
    assert "ma-hover-line" in html
    assert "ma-range-track" in html
    assert "ma-range-track-highlight" in html
    assert "ma-chart-readout" in html
    assert 'addEventListener("pointermove"' in html
    assert "cursor:crosshair" in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_multiple_flags_and_chart_pin_ux_contract() -> None:
    html = render_review_board_html()
    assert "function resolveFlagSeriesIndices(" in html
    assert "function focusSavedFlag(" in html
    assert "ma-chart-flag-pin" in html
    assert "ma-range-track-saved" in html
    assert "ma-popover-existing" in html
    assert "existingFlags" in html
    # Redundant same-interval comment entry points are removed; edit/delete remain.
    assert "function reopenFlagForComment(" not in html
    assert "Save & Add Another" not in html
    assert "Add Comment" not in html
    assert "saveAndAnother" not in html
    assert "addComment" not in html
    assert "Enregistrer et ajouter" not in html
    assert "Ajouter un commentaire" not in html
    assert "function invokeSaveFlag(selection,category,note)" in html
    assert "keepSelection" not in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_v2_7_2_flag_card_inline_edit_and_immediate_delete_ux_contract() -> None:
    html = render_review_board_html()
    # App-only delete tool is allowlisted in JS and Python CSP review constants.
    assert "delete_pre_audit_flag:true" in html
    assert "delete_pre_audit_flag" in ALLOWED_APP_ONLY_TOOLS
    # Inline edit handlers call the existing upsert save tool with the same flag id.
    assert "function invokeUpdateFlag(" in html
    assert "flag.flag_id," in html
    assert "state.editingFlagId=f.flag_id;" in html
    assert '"data-action":"edit-flag"' in html
    assert '"data-action":"save-edit-flag"' in html
    assert 't("saveEdit")' in html
    # Immediate red × delete button with no confirmation prompt.
    assert "function invokeDeleteFlag(" in html
    assert "function removeLocalFlag(" in html
    assert "delete_pre_audit_flag" in html
    assert "ma-flag-delete" in html
    assert "×" in html
    assert '"data-action":"delete-flag"' in html
    assert "window.confirm" not in html
    # Arrow function absent in ES5-compatible inline template; no browser confirm.
    assert "confirm(" not in html
    # EN/FR strings populated for edit/delete actions.
    for label in (
        'editFlag:"Edit"',
        'editFlag:"Modifier"',
        'deleteFlagAria:"Delete pre-audit flag"',
        'deleteFlagAria:"Supprimer le marqueur pré-audit"',
        'flagUpdated:"Pre-audit flag updated."',
        'flagDeleted:"Marqueur pré-audit supprimé."',
    ):
        assert label in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_v2_8_readonly_cost_and_co2_assumption_provenance() -> None:
    html = render_review_board_html()
    assert ".ma-kpi-sub" in html
    assert ".ma-assumption-bar" in html
    assert "sendAssumptionPromptMessage" not in html
    assert '"data-action":"ask-assumptions"' not in html
    for label in (
        'notSetHint:"Not set — specify in chat"',
        'notSetHint:"Non défini — préciser dans le chat"',
        'assumptionsTitle:"Rate & CO2e Assumptions"',
        'assumptionsTitle:"Hypothèses tarifaires et CO2e"',
    ):
        assert label in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_v2_7_2_regional_compliance_verdict_and_mds_triage_rendering_contract() -> None:
    html = render_review_board_html()
    assert ".ma-pill-pass" in html
    assert '"ma-pill ma-pill-pass"' in html
    assert 'id="ma-rail-resizer"' in html
    assert "function bindRailResizer(" in html
    assert "gof.program_verdict" in html
    assert "reportGof.mds_triage" in html
    assert "filtered_nre_summary" in html
    assert '"data-program-profile"' in html
    for label in (
        'programComplianceTitle:"Regional Program Compliance"',
        'programComplianceTitle:"Conformité au programme régional"',
        'mdsTitle:"ASHRAE Annex B MDS Triage"',
        'mdsTitle:"Triage MDS (Annexe B ASHRAE)"',
    ):
        assert label in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_v2_7_3_compacted_base_html_size_and_invariants() -> None:
    html = render_review_board_html()
    size_bytes = len(html.encode("utf-8"))
    # Compacted base ui:// template stays < 102,000 B while SEP-1865 data payloads stay < 98,000 B.
    assert size_bytes < 102_000, f"Expected compacted base HTML < 102,000 B, got {size_bytes} B"
    assert verify_html_csp_and_design_invariants(html) == []

    # Source constants remain formatted and legible while render-time helpers compact them.
    assert "/* Layer 1:" in _BOARD_CSS
    assert "/* Layer 1:" not in html
    assert "  // NRE change points" in _BOARD_JS
    assert "// NRE change points" not in html

    # Pure-stdlib compactors preserve strings and regex literals verbatim.
    sample_css = '/* comment */\n.a {\n  content: "/* keep */";\n}\n\n'
    assert _compact_css(sample_css) == '.a{content:"/* keep */"}'

    sample_js = (
        "  // full-line comment\n"
        '  var urlLike = "keep // and /* inside */ string";\n'
        "  var rx = /^\\d{4}-\\d{2}-\\d{2}$/;\n"
        "  var rx2 = /\\/\\*keep\\*\\//;\n"
        "  try { x(); } catch (e) { /* ignore */ }\n"
    )
    compacted_js = _compact_js(sample_js)
    assert "full-line comment" not in compacted_js
    assert '"keep // and /* inside */ string"' in compacted_js
    assert "/^\\d{4}-\\d{2}-\\d{2}$/" in compacted_js
    assert "/\\/\\*keep\\*\\//" in compacted_js
    assert "/* ignore */" not in compacted_js
    assert 'var urlLike="keep // and /* inside */ string";' in compacted_js
    assert "try{x();}catch(e){}" in compacted_js
    assert "\n" not in compacted_js
    # Preserve separators that would otherwise collapse into ++ / -- tokens.
    assert (
        _compact_js("var sum = a + +b; var gap = c - -d;")
        == "var sum=a+ +b;var gap=c- -d;"
    )


def test_v2_7_3_nearest_bucket_nre_diamond_marker_and_default_fallbacks() -> None:
    html = render_review_board_html()
    assert "function parseIsoDateMs(" in html
    assert "function resolveNearestSeriesIndex(" in html
    assert "resolveNearestSeriesIndex(cp.change_date,series,dateToIdx,14)" in html
    assert 'svgEl("polygon"' in html
    # Contract-default fallbacks in JS when exclude_defaults=True omits default keys.
    assert 'if(!raw.locale)raw.locale="en";' in html
    assert 'if(!raw.aggregation_level)raw.aggregation_level="raw";' in html
    assert 'if(!r.status)r.status="ok";' in html
    assert 'var rowStatus=r.status||"ok";' in html
    assert 'r.source_note||""' in html
    assert 'f.source_file||"logs/pre_audit_flags.json"' in html
    assert verify_html_csp_and_design_invariants(html) == []


def test_v2_7_3_compact_initial_payload_round_trips_and_satisfies_csp() -> None:
    report = _make_executive_report()
    nre = _make_nre_result(report.goodness_of_fit.baseline_model_id)
    rows = [
        BillTableRow(
            row_id="row-default-0",
            period_start="2025-01-01",
            period_end="2025-01-31",
            fuel_type=FuelType.ELECTRICITY,
            consumption_value=950.0,
            unit=EnergyUnit.KWH,
            avg_temperature_c=-17.5,
            status="ok",
            source_note="",
        ),
    ]
    audit_payload = build_review_board_payload(
        executive_report=report,
        nre_result=nre,
        initial_rows=rows,
        total_row_count=1,
    )
    audit_html = render_review_board_html(initial_payload=audit_payload)
    assert verify_html_csp_and_design_invariants(audit_html) == []
    match = _PAYLOAD_SCRIPT_RE.search(audit_html)
    assert match is not None
    embedded_audit_json = match.group(1)
    assert '"is_gap":false' not in embedded_audit_json
    assert '"zero_classification":null' not in embedded_audit_json
    assert '"aggregation_level":"raw"' not in embedded_audit_json
    assert '"locale":"en"' not in embedded_audit_json
    assert '"status":"ok"' not in embedded_audit_json
    assert '"source_note":""' not in embedded_audit_json
    parsed_audit = ReviewBoardPayload.model_validate_json(embedded_audit_json)
    assert parsed_audit == audit_payload

    # Exploratory payload with observed_value=None must also round-trip cleanly.
    exp_payload = build_review_board_payload(exploratory_trend=_make_exploratory_trend())
    exp_html = render_review_board_html(initial_payload=exp_payload)
    assert verify_html_csp_and_design_invariants(exp_html) == []
    exp_match = _PAYLOAD_SCRIPT_RE.search(exp_html)
    assert exp_match is not None
    parsed_exp = ReviewBoardPayload.model_validate_json(exp_match.group(1))
    assert parsed_exp == exp_payload
    assert parsed_exp.mode == "exploratory"
    assert parsed_exp.warning_banner == NOT_AUDIT_READY_BANNER


def test_v2_7_3_unified_dashboard_kpi_strip_island_bar_and_bottom_flags() -> None:
    html = render_review_board_html()
    assert len(html.encode("utf-8")) < 102_000
    assert verify_html_csp_and_design_invariants(html) == []

    # Single unified dashboard: KPI strip + 3 tabs + full-width interactive chart in one view.
    assert "max-height:320px" not in html
    assert 'id="ma-inline-view"' not in html
    assert "renderInlineShell" not in html
    assert 'id="ma-kpi-strip-wrap"' in html
    assert "function renderKpiStrip(" in html
    assert "function buildTimeSeriesChart(" in html
    assert "w:920," in html
    assert "h:300," in html
    assert 'id="tab-chart"' in html
    assert 'id="tab-table"' in html
    assert 'id="tab-report"' in html

    # Outdated view-switching buttons completely removed (EN & FR).
    for removed in (
        "Detailed View",
        "Chart View",
        "Vue détaillée",
        "Vue graphique",
        "Expand Review Board",
        "Exit Fullscreen",
    ):
        assert removed not in html

    # Floating top island bar (Site ID, Regional Standard pill, EN/FR, Pre-Audit Flags).
    assert ".ma-island-bar" in html
    assert "function buildIslandBar(" in html
    assert "topbar.appendChild(buildIslandBar())" in html

    # Audit-ready banner removed; fail-closed exploratory banner strictly preserved.
    assert "● AUDIT-READY" not in html
    assert "PRÊT POUR AUDIT" not in html
    assert "ma-banner-ok" not in html
    assert "ma-banner-fail" in html
    assert NOT_AUDIT_READY_BANNER in html
    assert "FAIL-CLOSED" in html

    # Stacked full-width workspace with bottom Pre-Audit Flags grid & horizontal resizer.
    assert ".ma-workspace{display:flex;flex-direction:column;" in html
    assert ".ma-flags-grid" in html
    assert 'className:"ma-flags-grid"' in html
    assert "cursor:row-resize;" in html
    assert 'aria-orientation="horizontal"' in html
    assert 'aria-valuemin="110"' in html
    assert 'aria-valuemax="480"' in html
    assert 'aria-valuenow="180"' in html
    assert "function applyRailHeight(" in html


def test_v2_7_4_unified_lens_toggle_anomaly_clarity_and_temp_scatter() -> None:
    html = render_review_board_html()
    assert verify_html_csp_and_design_invariants(html) == []

    # Single-card segmented toggle (Time Series | Temp Scatter) inside Tab 1 header.
    assert "function buildLensToggle(" in html
    assert "ma-seg-toggle" in html
    assert 'data-chart-lens' in html
    assert 'lensTimeSeries:"Time Series"' in html
    assert 'lensTempScatter:"Temp Scatter"' in html
    assert 'lensTimeSeries:"Séries temporelles"' in html
    assert 'lensTempScatter:"Nuage temp."' in html
    assert 'chartLens:"time_series"' in html

    # Separated NRE vs < -15°C cold-snap band & unclipped diamond marker.
    assert "--ma-data-cold:" in html
    assert "--ma-data-cold-fill:" in html
    assert ".ma-swatch-cold" in html
    assert '"data-band":"cold-snap"' in html
    assert '"data-marker":"nre-diamond"' in html
    assert "padT:28" in html

    # Terse hover tags & tightened legend (no redundant shape parentheticals).
    assert 'parts.push("NRE")' in html
    assert 'parts.push("< -15°C")' in html
    for removed in ("(solid)", "(dashed)", "(diamond)", "(continu)", "(pointillé)", "(losange)"):
        assert removed not in html
    assert 'coldLegend:"< -15°C regime"' in html
    assert 'nreLegend:"NRE"' in html

    # Temp Scatter diagnostic lens: host-adaptive tokens, 3 series, -15°C zone, click-to-focus.
    assert "function buildTempScatterChart(" in html
    assert 'role:"group"' in html
    assert 'preLegend:"Pre Observed"' in html
    assert 'postLegend:"Post Observed"' in html
    assert 'cfCurveLegend:"OpenDSM Counterfactual"' in html
    assert '"data-zone":"cold-minus-15"' in html
    assert '"data-series":"cf-curve"' in html
    assert '"data-focus":"scatter-jump"' in html
    assert "state.focusedDate=pt.date;" in html
    assert 'state.chartLens="time_series";' in html

    # Audit-ready payload auto-populates compact scatter & CF curve well under 98 KB.
    report = _make_executive_report()
    nre = _make_nre_result(report.goodness_of_fit.baseline_model_id)
    series = (
        TimeSeriesPlotPoint(
            date="2025-01-15",
            label="Jan 15",
            actual_kwh=950.0,
            counterfactual_kwh=1200.0,
            temperature_c=-17.5,
        ),
        TimeSeriesPlotPoint(
            date="2025-02-15",
            label="Feb 15",
            actual_kwh=900.0,
            counterfactual_kwh=1100.0,
            temperature_c=-8.0,
        ),
    )
    audit_payload = build_review_board_payload(
        executive_report=report, nre_result=nre, series=series
    )
    assert len(audit_payload.temp_scatter_points) == 2
    assert len(audit_payload.temp_cf_curve) == 2
    assert len(audit_payload.model_dump_json(exclude_defaults=True).encode("utf-8")) < (
        MAX_INITIAL_PAYLOAD_BYTES
    )

    # Exploratory payload stays fail-closed (no CF curve, no cf_kwh).
    exp_payload = build_review_board_payload(exploratory_trend=_make_exploratory_trend())
    assert exp_payload.temp_cf_curve == ()
    assert all(pt.cf_kwh is None for pt in exp_payload.temp_scatter_points)
