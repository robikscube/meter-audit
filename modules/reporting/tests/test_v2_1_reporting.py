"""Comprehensive unit tests for Gate 2.1 (v2.1.0) reporting features."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]
from PIL import Image as PilImage
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]

from contracts import (
    AuditEvidenceManifest,
    BaselineModelArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    DualFuelAccountResult,
    EnergyUnit,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    GridEmissionFactor,
    ManualNraEntry,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    NreChangePoint,
    NreDetectionResult,
    ReportBrandingConfig,
    SavingsResult,
    SlopeBreakDiagnostic,
    ZeroDropoutSpan,
)
from modules.reporting import (
    build_audit_evidence_bundle,
    build_executive_report,
    build_exploratory_trend_payload,
    export_executive_pdf,
    export_retscreen_handoff,
    format_currency,
    format_metric_number,
    generate_exploratory_raw_trend_chart,
    resolve_safe_logo_path,
    validate_accent_color,
    verify_report_grounding,
)


def _valid_png_bytes() -> bytes:
    buf = io.BytesIO()
    PilImage.new("RGB", (8, 4), color=(15, 118, 110)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def sample_dual_fuel(sample_savings: SavingsResult) -> DualFuelAccountResult:
    gas_savings = SavingsResult(
        baseline_model_id="model-gas-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=5000.0,
        actual_kwh=3800.0,
        avoided_kwh=1200.0,
        savings_pct=24.0,
        uncertainty_pct=3.5,
        confidence_level=0.90,
        statistically_significant=True,
        rate_per_kwh=0.05,
        co2_factor_kg_per_kwh=0.18,
        cost_saved=60.0,
        currency="CAD",
        co2_saved_kg=216.0,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=2600.0,
                actual_kwh=1950.0,
                avoided_kwh=650.0,
                avg_temperature_c=-6.0,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=2400.0,
                actual_kwh=1850.0,
                avoided_kwh=550.0,
                avg_temperature_c=-3.5,
            ),
        ),
    )
    elec_cad = sample_savings.model_copy(update={"currency": "CAD"})
    return DualFuelAccountResult(
        site_id="site-qc-01",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        electricity_savings=elec_cad,
        gas_savings=gas_savings,
        net_counterfactual_kwh=8000.0,
        net_actual_kwh=6230.5,
        net_avoided_kwh=1769.5,
        net_savings_pct=22.12,
        currency="CAD",
        net_cost_saved=145.425,
        net_co2_saved_kg=443.8,
    )


@pytest.fixture
def sample_manual_nra() -> tuple[ManualNraEntry, ...]:
    return (
        ManualNraEntry(
            entry_id="NRA-001",
            event_date=date(2024, 1, 15),
            end_date=date(2024, 1, 20),
            category="occupancy_change",
            description="Temporary wing closure for plumbing retrofit.",
            reported_by="Marie Tremblay",
            estimated_impact_note="Short shutdown noted for reviewer audit.",
        ),
    )


@pytest.fixture
def sample_slope_break() -> SlopeBreakDiagnostic:
    return SlopeBreakDiagnostic(
        detected=True,
        threshold_temp_c=-15.0,
        cold_observation_count=14,
        warm_slope_kwh_per_c=-4.2,
        cold_slope_kwh_per_c=-11.8,
        slope_ratio=2.81,
        breakpoint_temp_c=-14.5,
        diagnostic_note="Backup electric resistance switchover detected below threshold.",
    )


@pytest.fixture
def sample_nre_result() -> NreDetectionResult:
    return NreDetectionResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        method="pelt_l2",
        penalty_value=6.25,
        min_segment_size=2,
        n_observations=12,
        change_points=(
            NreChangePoint(
                index=1,
                change_date=date(2024, 2, 1),
                segment_start=date(2024, 2, 1),
                segment_end=date(2024, 3, 1),
                pre_mean_residual=-299.5,
                post_mean_residual=-270.0,
                mean_shift=29.5,
                z_score=2.45,
                severity="moderate",
                explanation="Schedule change observed in post-retrofit period.",
            ),
        ),
        nre_detected=True,
        diagnostic_summary="1 moderate residual change point detected.",
    )


@pytest.fixture
def sample_baseline_artifact() -> BaselineModelArtifact:
    return BaselineModelArtifact(
        baseline_model_id="model-001",
        site_id="site-syr-01",
        model_type=ModelType.CALTRACK_BILLING,
        granularity=Granularity.MONTHLY,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2024, 1, 1),
        opendsm_version="1.2.7",
        selected_model_name="billing_model_hdd_cdd",
        parameters={"intercept": 100.0, "hdd_slope": 2.5},
        serialized_model_json='{"model":"mock"}',
        training_sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=365,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
        ),
        fitted_at=datetime(2024, 1, 5, 12, 0, tzinfo=UTC),
    )


def test_format_helpers_fr_locale() -> None:
    assert format_metric_number(3000.0, "fr") == "3 000,0"
    assert format_metric_number(569.5, "fr") == "569,5"
    assert format_metric_number(18.98, "fr") == "18,98"
    assert format_metric_number(-0.8, "fr") == "-0,8"
    assert format_metric_number(-0.0, "fr") == "0,0"
    assert format_metric_number(1250, "fr") == "1 250"
    assert format_currency(85.425, "fr") == "85,43 $"
    assert format_currency(-37.575, "fr") == "-37,58 $"
    assert format_currency(1234.5, "fr") == "1 234,50 $"
    assert format_currency(-0.001, "fr") == "0,00 $"


def test_french_report_grounding_and_pdf_with_all_v2_1_sections(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_dual_fuel: DualFuelAccountResult,
    sample_manual_nra: tuple[ManualNraEntry, ...],
    sample_slope_break: SlopeBreakDiagnostic,
    sample_nre_result: NreDetectionResult,
) -> None:
    logo_path = tmp_path / "firm_logo.png"
    logo_path.write_bytes(_valid_png_bytes())
    branding = ReportBrandingConfig(
        firm_name="ÉcoAudit Québec Inc.",
        logo_ref=str(logo_path),
        auditor_name="Jean-Luc Gagnon, ing.",
        auditor_contact="jlg@ecoaudit.example",
        accent_color_hex="#0F766E",
    )
    ef = GridEmissionFactor(
        source="eccc_nir",
        edition="NIR2024",
        region_code="CA-QC",
        country_code="CA",
        effective_year=2022,
        kg_co2e_per_kwh=0.0017,
        factor_basis="average",
        attribution="ECCC NIR2024 (OGL Canada)",
    )
    qc_savings = sample_savings.model_copy(
        update={
            "currency": "CAD",
            "co2_factor_kg_per_kwh": 0.0017,
            "co2_saved_kg": 0.96815,
            "emission_factor_metadata": ef,
        }
    )

    payload = build_executive_report(
        report_id="report-fr-01",
        site_id="Édifice Montréal Nord",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=qc_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        nre_result=sample_nre_result,
        locale="fr",
        branding=branding,
        dual_fuel_summary=sample_dual_fuel,
        manual_nra_entries=sample_manual_nra,
        slope_break_diagnostic=sample_slope_break,
        strict=True,
    )

    assert payload.locale == "fr"
    assert payload.grounding_passed is True
    assert 'lang="fr"' in payload.html_report
    assert "Rapport exécutif de vérification des économies M&V 2.0" in payload.markdown_report
    assert "3 000,0 kWh" in payload.markdown_report
    assert "18,98 %" in payload.markdown_report
    assert "85,43 $" in payload.markdown_report
    assert "Synthèse nette bi-énergie du site" in payload.markdown_report
    assert "1 769,5 kWh" in payload.markdown_report
    assert "145,43 $" in payload.markdown_report
    assert "443,8 kg CO2e" in payload.markdown_report
    assert "Diagnostic de rupture de pente (climat froid)" in payload.markdown_report
    assert "Journal des ajustements non routiniers manuels (NRA)" in payload.markdown_report
    assert "Liste de conformité ISO 50015 / IPMVP Option C" in payload.markdown_report
    assert "ÉcoAudit Québec Inc." in payload.html_report
    assert "#0F766E" in payload.html_report
    assert "data:image/png;base64," in payload.html_report

    # Check dual-fuel grounded claims exist and are verified.
    df_claims = [
        c for c in payload.grounded_claims if c.source_tool == "calculate_dual_fuel_savings"
    ]
    assert len(df_claims) == 6
    assert all(c.verified for c in df_claims)

    # Check compliance checklist covers all 3 standards.
    standards = {item.standard for item in payload.compliance_checklist}
    assert standards == {"ISO_50015", "IPMVP_Option_C", "ASHRAE_G14"}

    # Export grounded French PDF.
    pdf_path = tmp_path / "fr_report.pdf"
    written = export_executive_pdf(payload, pdf_path, nre_result=sample_nre_result)
    assert written == pdf_path
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    assert pdf_path.stat().st_size > 5000


def test_french_verifier_rejects_tampering_and_en_format_injections(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_dual_fuel: DualFuelAccountResult,
) -> None:
    fr_payload = build_executive_report(
        report_id="report-fr-tamper",
        site_id="site-qc-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        locale="fr",
        dual_fuel_summary=sample_dual_fuel,
        strict=True,
    )

    # 1. Tampered French space-grouped number.
    t1 = fr_payload.model_copy(
        update={
            "markdown_report": fr_payload.markdown_report.replace("3 000,0 kWh", "3 500,0 kWh"),
            "grounding_passed": False,
        }
    )
    r1 = verify_report_grounding(t1)
    assert r1.passed is False
    assert any(v.offending_text == "3 500,0" for v in r1.violations)

    # 2. Tampered French decimal-comma currency.
    t2 = fr_payload.model_copy(
        update={
            "markdown_report": fr_payload.markdown_report.replace("85,43 $", "85,99 $"),
            "grounding_passed": False,
        }
    )
    r2 = verify_report_grounding(t2)
    assert r2.passed is False
    assert any(v.offending_text == "85,99" for v in r2.violations)

    # 3. French sign flip.
    t3 = fr_payload.model_copy(
        update={
            "markdown_report": fr_payload.markdown_report.replace("-0,8 %", "+0,8 %"),
            "grounding_passed": False,
        }
    )
    r3 = verify_report_grounding(t3)
    assert r3.passed is False
    codes3 = {v.code for v in r3.violations}
    assert "claim_missing_in_markdown" in codes3
    assert "ungrounded_number_in_markdown" in codes3

    # 4. Tampered dual-fuel net total.
    t4 = fr_payload.model_copy(
        update={
            "html_report": fr_payload.html_report.replace("1 769,5 kWh", "9 999,5 kWh"),
            "grounding_passed": False,
        }
    )
    r4 = verify_report_grounding(t4)
    assert r4.passed is False
    assert any(v.offending_text == "9 999,5" for v in r4.violations)

    # 5. Injected English-format hallucination inside French prose.
    t5 = fr_payload.model_copy(
        update={
            "markdown_report": fr_payload.markdown_report + "\n- Bonus: 750.0 kWh\n",
            "grounding_passed": False,
        }
    )
    r5 = verify_report_grounding(t5)
    assert r5.passed is False
    assert any(v.offending_text == "750.0" for v in r5.violations)


def test_french_large_savings_caption_and_diagnostic_flag_grounding(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
) -> None:
    """Regression test for FR chart caption thousands formatting (e.g. 5,476 vs 5 476,0)."""
    large_savings = SavingsResult(
        baseline_model_id="model-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=35476.0,
        actual_kwh=30000.0,
        avoided_kwh=5476.0,
        savings_pct=15.4358,
        uncertainty_pct=2.5,
        confidence_level=0.90,
        statistically_significant=True,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 12, 31),
                counterfactual_kwh=35476.0,
                actual_kwh=30000.0,
                avoided_kwh=5476.0,
            ),
        ),
    )
    fit_with_en_flag = sample_goodness_of_fit.model_copy(
        update={"diagnostic_flags": ("Upstream note: 5,476 kWh checked.",)}
    )
    payload = build_executive_report(
        report_id="report-fr-large",
        site_id="site-rmv2-fr",
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit_with_en_flag,
        savings=large_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        locale="fr",
        strict=True,
    )
    assert payload.grounding_passed is True
    assert "5 476,0 kWh" in payload.charts[0].caption
    assert "5,476" not in payload.charts[0].caption

    pdf_path = tmp_path / "fr_large.pdf"
    export_executive_pdf(payload, pdf_path)
    assert pdf_path.read_bytes().startswith(b"%PDF-")

    # Injecting ungrounded EN-comma '5,476' outside metadata must still fail FR verification.
    tampered = payload.model_copy(
        update={
            "markdown_report": payload.markdown_report + "\n- Extra: 5,476 kWh\n",
            "grounding_passed": False,
        }
    )
    res = verify_report_grounding(tampered)
    assert res.passed is False
    assert any(v.offending_text == "5,476" for v in res.violations)


def test_branding_security_validation_and_missing_logo_graceful(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
) -> None:
    assert validate_accent_color(None) == "#0F172A"
    assert validate_accent_color("#0f766e") == "#0F766E"
    with pytest.raises(ValueError, match="accent_color_hex"):
        validate_accent_color("red; background:url(evil)")

    # Remote URLs and path traversal MUST be rejected safely.
    assert resolve_safe_logo_path("https://evil.example/logo.png") is None
    assert resolve_safe_logo_path("http://evil.example/logo.png") is None
    assert resolve_safe_logo_path("file:///etc/passwd.png") is None
    assert resolve_safe_logo_path("data:image/png;base64,AAAA") is None
    assert resolve_safe_logo_path("javascript:alert(1)") is None
    assert resolve_safe_logo_path("../../secret.png") is None
    assert resolve_safe_logo_path(str(tmp_path / "missing.png")) is None

    # Corrupt logo file must not crash PDF export.
    bad_logo = tmp_path / "corrupt.png"
    bad_logo.write_bytes(b"not a real png image")
    assert ImageReader is not None
    branding = ReportBrandingConfig(
        firm_name="Safe Audit Corp",
        logo_ref=str(bad_logo),
        accent_color_hex="#1D4ED8",
    )
    payload = build_executive_report(
        report_id="report-brand-safe",
        site_id="site-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        branding=branding,
    )
    pdf_path = tmp_path / "brand_safe.pdf"
    export_executive_pdf(payload, pdf_path)
    assert pdf_path.read_bytes().startswith(b"%PDF-")


def test_section_9_exploratory_zero_dropout_surfacing_and_chart(tmp_path: Path) -> None:
    spans = (
        ZeroDropoutSpan(
            span_start=date(2024, 1, 10),
            span_end=date(2024, 1, 15),
            zero_days=6,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence="Companion channels also read 0.0 kWh.",
        ),
        ZeroDropoutSpan(
            span_start=date(2024, 1, 18),
            span_end=date(2024, 1, 20),
            zero_days=3,
            classification="suspected_meter_dropout",
            converted_to_null=True,
            evidence="Outdoor temp < 10 C during persistent 0.0 reading.",
        ),
        ZeroDropoutSpan(
            span_start=date(2024, 1, 23),
            span_end=date(2024, 1, 26),
            zero_days=4,
            classification="valid_seasonal_zero",
            converted_to_null=False,
            evidence="Warm-season off-peak standby zero preserved.",
        ),
    )
    points = []
    for day in range(1, 29):
        dt = datetime(2024, 1, day, tzinfo=UTC)
        if day in (5, 6):
            val: float | None = None
        elif 10 <= day <= 15 or 18 <= day <= 20:
            val = None
        elif 23 <= day <= 26:
            val = 0.0
        else:
            val = 50.0 + day
        points.append(MeterPoint(timestamp=dt, value=val))

    series = MeterSeries(
        series_id="s-drop-01",
        site_id="site-drop-01",
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        points=tuple(points),
    )
    profile = MeterProfile(
        file_path="dropouts.csv",
        detected_columns=("date", "hvac_kwh"),
        mapped_timestamp_column="date",
        mapped_value_column="hvac_kwh",
        meter_scope="submeter",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 1, 28),
        total_intervals=28,
        missing_interval_count=11,
        zero_dropout_spans=spans,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=329,
            observed_days=17,
            missing_interval_count=11,
            missing_interval_pct=39.29,
            reasons=("Insufficient baseline days after zero-dropout nulling.",),
            date_gaps=(
                DateGap(
                    gap_start=date(2024, 1, 5),
                    gap_end=date(2024, 1, 6),
                    missing_days=2,
                    reason="explicit_missing",
                ),
                DateGap(
                    gap_start=date(2024, 1, 10),
                    gap_end=date(2024, 1, 15),
                    missing_days=6,
                    reason="meter_dropout_zero_filled",
                ),
            ),
            zero_dropout_spans=spans,
        ),
        normalized_series=series,
    )

    exp = build_exploratory_trend_payload(
        payload_id="exp-drop-01",
        site_id="site-drop-01",
        meter_profile=profile,
        output_dir=tmp_path,
        chart_format="svg",
    )
    assert exp.audit_status == "NOT_AUDIT_READY"
    assert exp.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    assert exp.zero_dropout_spans == spans
    assert any(p.zero_classification == "meter_dropout_zero_filled" for p in exp.raw_points)
    assert any(p.zero_classification == "suspected_meter_dropout" for p in exp.raw_points)
    assert any(p.zero_classification == "valid_seasonal_zero" for p in exp.raw_points)
    assert "meter_dropout_zero_filled" in exp.remediation_summary
    assert "suspected_meter_dropout" in exp.remediation_summary
    assert "valid_seasonal_zero" in exp.remediation_summary
    assert "Explicit NaN gap(s)" in exp.remediation_summary

    assert exp.chart is not None
    svg_text = Path(exp.chart.file_path).read_text(encoding="utf-8")
    assert "NOT AUDIT-READY" in svg_text
    assert "Zero-dropout spans: 2" in svg_text
    assert "Valid seasonal zero spans: 1" in svg_text

    # Direct chart call with zero_dropout_spans works cleanly in PNG too.
    png_chart = generate_exploratory_raw_trend_chart(
        exp.raw_points,
        tmp_path / "drop.png",
        zero_dropout_spans=spans,
        image_format="png",
    )
    assert Path(png_chart.file_path).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_retscreen_csv_and_xlsx_export_formula_defense_and_refusal(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    negative_savings: SavingsResult,
    sample_dual_fuel: DualFuelAccountResult,
) -> None:
    payload = build_executive_report(
        report_id="=SUM(A1:A2)",
        site_id="+EVIL-SITE",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=negative_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        dual_fuel_summary=sample_dual_fuel,
        strict=True,
    )

    csv_path = export_retscreen_handoff(payload, tmp_path / "retscreen.csv", fmt="csv")
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 6  # 2 monthly + 1 summary + 3 dual-fuel
    # Formula injection neutralized on string cells while numeric negatives stay untouched.
    assert rows[0]["site_id"] == "'+EVIL-SITE"
    assert rows[0]["report_id"] == "'=SUM(A1:A2)"
    assert float(rows[0]["avoided_energy"]) == -150.5
    assert float(rows[0]["cost_saved"]) == -22.575
    assert {r["record_type"] for r in rows} == {
        "monthly",
        "summary",
        "dual_fuel_electricity",
        "dual_fuel_natural_gas",
        "dual_fuel_net_site_total",
    }

    xlsx_path = export_retscreen_handoff(payload, tmp_path / "retscreen.xlsx", fmt="xlsx")
    wb = load_workbook(xlsx_path)
    assert set(wb.sheetnames) == {"RETScreen_Monthly", "Summary", "DualFuel"}
    ws_m = wb["RETScreen_Monthly"]
    assert ws_m["B2"].value == "'+EVIL-SITE"
    assert ws_m["J2"].value == -150.5
    ws_df = wb["DualFuel"]
    assert ws_df.max_row == 4  # header + elec + gas + net

    # Strict refusals.
    ungrounded = payload.model_copy(update={"grounding_passed": False})
    with pytest.raises(TypeError, match="grounding_passed"):
        export_retscreen_handoff(ungrounded, tmp_path / "bad1.csv")

    fail_profile = sample_meter_profile.model_copy(
        update={
            "sufficiency": DataSufficiencyReport(
                status=DataSufficiencyStatus.FAIL,
                passed=False,
                min_required_days=365,
                observed_days=100,
                missing_interval_count=10,
                missing_interval_pct=10.0,
                reasons=("Too short.",),
            )
        }
    )
    failed_exec = payload.model_copy(update={"meter_profile": fail_profile})
    with pytest.raises(TypeError, match="sufficiency.passed"):
        export_retscreen_handoff(failed_exec, tmp_path / "bad2.csv")

    exp = build_exploratory_trend_payload(
        payload_id="exp-refused",
        site_id="site-refused",
        meter_profile=fail_profile,
        include_chart=False,
    )
    with pytest.raises(TypeError, match="ExecutiveReportPayload"):
        export_retscreen_handoff(exp, tmp_path / "bad3.csv")  # type: ignore[arg-type]


def test_evidence_bundle_deterministic_sha256_and_security_gates(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_savings: SavingsResult,
    sample_baseline_artifact: BaselineModelArtifact,
) -> None:
    report = build_executive_report(
        report_id="report-bundle-01",
        site_id="site-syr-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        strict=True,
    )
    raw_file = tmp_path / "raw_meter.csv"
    raw_file.write_bytes(b"date,kwh\n2024-01-01,100\n")

    zip_a = tmp_path / "bundle_a.zip"
    zip_b = tmp_path / "bundle_b.zip"

    manifest_a = build_audit_evidence_bundle(
        output_zip_path=zip_a,
        bundle_id="bundle-001",
        site_id="site-syr-01",
        raw_inputs={"z_notes.txt": b"note", "a_meter.csv": raw_file},
        weather_payloads={"b.json": b'{"b":2}', "a.json": b'{"a":1}'},
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        report_payload=report,
        locale="en",
    )
    manifest_b = build_audit_evidence_bundle(
        output_zip_path=zip_b,
        bundle_id="bundle-001",
        site_id="site-syr-01",
        raw_inputs={"a_meter.csv": raw_file, "z_notes.txt": b"note"},
        weather_payloads={"a.json": b'{"a":1}', "b.json": b'{"b":2}'},
        baseline_artifact=sample_baseline_artifact,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_savings,
        report_payload=report,
        locale="en",
    )

    assert manifest_a == manifest_b
    assert manifest_a.opendsm_version == "1.2.7"
    assert manifest_a.baseline_model_id == "model-001"
    assert manifest_a.manifest_sha256 is not None
    # Byte-for-byte identical ZIP output across repeated invocations.
    assert zip_a.read_bytes() == zip_b.read_bytes()

    with zipfile.ZipFile(zip_a, "r") as zf:
        names = zf.namelist()
        assert names[-1] == "manifest.json"
        payload_names = names[:-1]
        assert payload_names == sorted(payload_names)
        for info in zf.infolist():
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
            assert "\\" not in info.filename

        loaded_manifest = AuditEvidenceManifest.model_validate_json(
            zf.read("manifest.json").decode("utf-8")
        )
        assert loaded_manifest == manifest_a
        # Verify every file's SHA-256 hash matches manifest.
        for entry in loaded_manifest.entries:
            data = zf.read(entry.relative_path)
            assert hashlib.sha256(data).hexdigest() == entry.sha256
            assert len(data) == entry.size_bytes

        # Verify manifest_sha256 over canonical manifest excluding manifest_sha256.
        canonical = json.dumps(
            loaded_manifest.model_dump(mode="json", exclude={"manifest_sha256"}),
            sort_keys=True,
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        assert hashlib.sha256(canonical).hexdigest() == loaded_manifest.manifest_sha256

    # Reject path-traversal keys.
    for bad_key in ("../escape.csv", "/abs.csv", "dir\\file.csv", "C:/drive.csv", "./dot.csv"):
        with pytest.raises(ValueError):
            build_audit_evidence_bundle(
                output_zip_path=tmp_path / "bad_trav.zip",
                bundle_id="bad",
                site_id="site-syr-01",
                raw_inputs={bad_key: b"x"},
                weather_payloads={},
                baseline_artifact=sample_baseline_artifact,
                goodness_of_fit=sample_goodness_of_fit,
                savings=sample_savings,
            )

    # Refuse failed-sufficiency baseline artifact.
    failed_artifact = sample_baseline_artifact.model_copy(
        update={
            "training_sufficiency": DataSufficiencyReport(
                status=DataSufficiencyStatus.FAIL,
                passed=False,
                min_required_days=365,
                observed_days=120,
                missing_interval_count=5,
                missing_interval_pct=4.0,
                reasons=("Insufficient training days.",),
            )
        }
    )
    with pytest.raises(ValueError, match="training_sufficiency.passed"):
        build_audit_evidence_bundle(
            output_zip_path=tmp_path / "bad_suff.zip",
            bundle_id="bad-suff",
            site_id="site-syr-01",
            raw_inputs={},
            weather_payloads={},
            baseline_artifact=failed_artifact,
            goodness_of_fit=sample_goodness_of_fit,
            savings=sample_savings,
        )
