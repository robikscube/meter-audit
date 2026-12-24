"""Unit tests for V2 reporting: exploratory trend, NRE charts/appendix, tariffs, and PDF export."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from pathlib import Path

import matplotlib.pyplot as plt
import pytest

from contracts import (
    AshraeG14Thresholds,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    EnergyUnit,
    ExecutiveReportPayload,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    GridEmissionFactor,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    MonthlyComparisonRow,
    NreChangePoint,
    NreDetectionResult,
    SavingsResult,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.reporting import (
    GroundingVerificationError,
    build_executive_report,
    build_exploratory_trend_payload,
    export_executive_pdf,
    generate_exploratory_raw_trend_chart,
    generate_nre_residuals_chart,
    render_html_report,
    render_markdown_report,
    verify_report_grounding,
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PDF_SIGNATURE = b"%PDF-"
_SYRACUSE_PRE = Path("evals/datasets/cache/syracuse/daily_341_1_before.csv")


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
                explanation="Detected shift in post-retrofit residuals after schedule change.",
            ),
        ),
        nre_detected=True,
        diagnostic_summary="1 moderate residual change point flagged for engineering review.",
    )


@pytest.fixture
def sample_v2_savings() -> SavingsResult:
    ef = GridEmissionFactor(
        source="eccc_nir",
        edition="NIR2024",
        region_code="CA-ON",
        country_code="CA",
        effective_year=2022,
        kg_co2e_per_kwh=0.03,
        attribution="ECCC National Inventory Report 2024 (Open Government Licence - Canada)",
    )
    return SavingsResult(
        baseline_model_id="model-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 3, 1),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=3000.0,
        actual_kwh=2430.5,
        avoided_kwh=569.5,
        savings_pct=18.98,
        uncertainty_pct=4.2,
        confidence_level=0.90,
        statistically_significant=True,
        rate_per_kwh=None,
        co2_factor_kg_per_kwh=0.03,
        energy_cost_saved=85.43,
        demand_cost_saved=45.0,
        cost_saved=130.43,
        tariff_id="TOU-ON-GEN-2024",
        emission_factor_metadata=ef,
        co2_saved_kg=17.085,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=1550.0,
                actual_kwh=1250.5,
                avoided_kwh=299.5,
                avg_temperature_c=-3.2,
            ),
            MonthlyComparisonRow(
                period_start=date(2024, 2, 1),
                period_end=date(2024, 3, 1),
                counterfactual_kwh=1450.0,
                actual_kwh=1180.0,
                avoided_kwh=270.0,
                avg_temperature_c=-1.5,
            ),
        ),
    )


def _load_syracuse_profile_and_weather() -> tuple[MeterProfile, WeatherSeries]:
    meter_points: list[MeterPoint] = []
    weather_points: list[WeatherPoint] = []
    missing_count = 0
    with _SYRACUSE_PRE.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            d = date.fromisoformat(row["date"])
            ts = datetime(d.year, d.month, d.day, tzinfo=UTC)
            raw_v = row["hvac_kwh"].strip()
            val: float | None = float(raw_v) if raw_v else None
            if val is None:
                missing_count += 1
            meter_points.append(MeterPoint(timestamp=ts, value=val))
            raw_t = row["outdoor_temp_c"].strip()
            temp_c: float | None = float(raw_t) if raw_t else None
            weather_points.append(WeatherPoint(timestamp=ts, temperature_c=temp_c))

    start_d = meter_points[0].timestamp.date()
    end_d = meter_points[-1].timestamp.date()
    total = len(meter_points)
    series = MeterSeries(
        series_id="syr-341-1-pre",
        site_id="syracuse-341-1",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        points=tuple(meter_points),
    )
    profile = MeterProfile(
        file_path=str(_SYRACUSE_PRE),
        detected_columns=("date", "hvac_kwh", "outdoor_temp_c"),
        mapped_timestamp_column="date",
        mapped_value_column="hvac_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=start_d,
        date_end=end_d,
        total_intervals=total,
        missing_interval_count=missing_count,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=365,
            observed_days=total,
            missing_interval_count=missing_count,
            missing_interval_pct=round((missing_count / total) * 100.0, 4),
            reasons=(f"Insufficient baseline span: {total} days < 365 required.",),
        ),
        normalized_series=series,
    )
    missing_temp_count = sum(1 for wp in weather_points if wp.temperature_c is None)
    weather = WeatherSeries(
        weather_series_id="w-syr-341-1",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="SYR-BUNDLED",
            latitude=43.0392,
            longitude=-76.1351,
            attribution="Syracuse Figshare 27155988 bundled temperature",
        ),
        start_date=start_d,
        end_date=end_d,
        points=tuple(weather_points),
        missing_temperature_count=missing_temp_count,
        missing_temperature_pct=round((missing_temp_count / total) * 100.0, 4),
    )
    return profile, weather


@pytest.mark.skipif(not _SYRACUSE_PRE.exists(), reason="Syracuse cache CSV not present")
def test_syracuse_exploratory_trend_payload_and_chart(tmp_path: Path) -> None:
    profile, weather = _load_syracuse_profile_and_weather()
    payload = build_exploratory_trend_payload(
        payload_id="exp-syr-341",
        site_id="syracuse-341-1",
        meter_profile=profile,
        weather_series=weather,
        output_dir=tmp_path,
        chart_format="png",
    )

    assert payload.audit_status == "NOT_AUDIT_READY"
    assert payload.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    assert payload.export_certified_report_allowed is False
    assert "2022-07" in payload.missing_month_bands
    assert len(payload.date_gaps) >= 1
    assert "2022-07" in payload.remediation_summary

    dumped = payload.model_dump()
    for forbidden in (
        "avoided_kwh",
        "savings_pct",
        "counterfactual_kwh",
        "cost_saved",
        "co2_saved_kg",
    ):
        assert forbidden not in dumped

    assert payload.chart is not None
    assert payload.chart.chart_type == "exploratory_raw_trend"
    chart_file = Path(payload.chart.file_path)
    assert chart_file.is_file()
    assert chart_file.read_bytes().startswith(_PNG_SIGNATURE)

    # Round-trip JSON validation
    reloaded = ExploratoryTrendPayload.model_validate_json(payload.model_dump_json())
    assert reloaded == payload


def test_exploratory_payload_rejects_passing_profile_and_preserves_v2_fields(
    tmp_path: Path,
    sample_meter_profile: MeterProfile,
) -> None:
    with pytest.raises(ValueError, match="sufficiency.passed is False"):
        build_exploratory_trend_payload(
            payload_id="bad",
            site_id="site-ok",
            meter_profile=sample_meter_profile,
            output_dir=tmp_path,
        )

    v2_fail_profile = sample_meter_profile.model_copy(
        update={
            "sufficiency": DataSufficiencyReport(
                status=DataSufficiencyStatus.FAIL,
                passed=False,
                min_required_days=365,
                observed_days=200,
                missing_interval_count=2,
                missing_interval_pct=1.0,
                reasons=("Missing summer months.",),
                missing_calendar_months=("2024-06", "2024-07"),
                date_gaps=(
                    DateGap(gap_start=date(2024, 6, 1), gap_end=date(2024, 7, 31), missing_days=61),
                ),
                remediation_guidance="Upload June and July 2024 utility bills.",
            )
        }
    )
    exp = build_exploratory_trend_payload(
        payload_id="exp-v2",
        site_id="site-v2",
        meter_profile=v2_fail_profile,
        output_dir=tmp_path,
        chart_format="svg",
    )
    assert exp.missing_month_bands == ("2024-06", "2024-07")
    assert exp.date_gaps[0].missing_days == 61
    assert exp.remediation_summary == "Upload June and July 2024 utility bills."
    assert exp.chart is not None and exp.chart.mime_type == "image/svg+xml"
    svg_text = Path(exp.chart.file_path).read_text(encoding="utf-8")
    assert "NOT AUDIT-READY" in svg_text


def test_exploratory_and_nre_charts_do_not_leak_pyplot(
    tmp_path: Path,
    sample_savings: SavingsResult,
    sample_nre_result: NreDetectionResult,
) -> None:
    before = set(plt.get_fignums())
    pts = (
        ExploratoryDataPoint(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC), observed_value=120.0, temperature_c=-2.0
        ),
        ExploratoryDataPoint(
            timestamp=datetime(2024, 2, 1, tzinfo=UTC), observed_value=110.0, temperature_c=1.0
        ),
    )
    exp_chart = generate_exploratory_raw_trend_chart(
        pts,
        tmp_path / "exp.png",
        missing_month_bands=("2024-07",),
    )
    nre_chart = generate_nre_residuals_chart(
        sample_nre_result,
        sample_savings,
        tmp_path / "nre.png",
        site_id="site-syr-01",
    )
    no_cp = sample_nre_result.model_copy(update={"change_points": (), "nre_detected": False})
    nre_svg = generate_nre_residuals_chart(
        no_cp,
        sample_savings,
        tmp_path / "nre_empty.svg",
        image_format="svg",
    )
    after = set(plt.get_fignums())
    assert after == before
    assert exp_chart.chart_type == "exploratory_raw_trend"
    assert nre_chart.chart_type == "nre_residuals"
    assert Path(nre_chart.file_path).read_bytes().startswith(_PNG_SIGNATURE)
    assert nre_svg.mime_type == "image/svg+xml"


def test_v2_tariff_emission_and_nre_report_grounding(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_v2_savings: SavingsResult,
    sample_nre_result: NreDetectionResult,
) -> None:
    payload = build_executive_report(
        report_id="report-v2-01",
        site_id="site-on-01",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_v2_savings,
        output_dir=tmp_path,
        generated_at=sample_timestamp,
        nre_result=sample_nre_result,
        strict=True,
    )
    assert payload.grounding_passed is True
    assert len(payload.charts) == 2
    assert "TOU-ON-GEN-2024" in payload.markdown_report
    assert "$85.43" in payload.markdown_report
    assert "$45.00" in payload.markdown_report
    assert "eccc_nir NIR2024" in payload.markdown_report
    assert "Non-Routine Event (NRE) Screening" in payload.markdown_report
    assert "Non-Routine Event (NRE) Screening" in payload.html_report

    # Tampered energy_cost_saved must fail verification.
    tampered_tariff = payload.model_copy(
        update={
            "markdown_report": payload.markdown_report.replace("$85.43", "$99.99"),
            "grounding_passed": False,
        }
    )
    res_tariff = verify_report_grounding(tampered_tariff, nre_result=sample_nre_result)
    assert res_tariff.passed is False
    assert any(v.offending_text == "$99.99" for v in res_tariff.violations)

    # Tampered NRE shift must fail verification.
    tampered_nre = payload.model_copy(
        update={
            "markdown_report": payload.markdown_report.replace("29.5", "88.8"),
            "grounding_passed": False,
        }
    )
    res_nre = verify_report_grounding(tampered_nre, nre_result=sample_nre_result)
    assert res_nre.passed is False
    assert any(v.offending_text == "88.8" for v in res_nre.violations)


def test_export_executive_pdf_success_and_gates(
    tmp_path: Path,
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_goodness_of_fit: GoodnessOfFitResult,
    sample_v2_savings: SavingsResult,
    sample_nre_result: NreDetectionResult,
) -> None:
    # 1. Valid grounded V2 report with SVG chart fallback and NRE appendix exports PDF.
    svg_payload = build_executive_report(
        report_id="report-pdf-01",
        site_id="Site & Co <North>",
        meter_profile=sample_meter_profile,
        goodness_of_fit=sample_goodness_of_fit,
        savings=sample_v2_savings,
        output_dir=tmp_path / "charts",
        generated_at=sample_timestamp,
        chart_format="svg",
        nre_result=sample_nre_result,
        strict=True,
    )
    pdf_path = tmp_path / "out" / "executive.pdf"
    written = export_executive_pdf(svg_payload, pdf_path, nre_result=sample_nre_result)
    assert written == pdf_path
    assert pdf_path.is_file()
    pdf_bytes = pdf_path.read_bytes()
    assert pdf_bytes.startswith(_PDF_SIGNATURE)
    assert len(pdf_bytes) > 5000

    # 2. Tampered report is refused with GroundingVerificationError and writes nothing.
    tampered: ExecutiveReportPayload = svg_payload.model_copy(
        update={
            "markdown_report": svg_payload.markdown_report.replace("569.5 kWh", "999.9 kWh"),
            "grounding_passed": False,
        }
    )
    blocked_pdf = tmp_path / "out" / "blocked.pdf"
    with pytest.raises(GroundingVerificationError):
        export_executive_pdf(tampered, blocked_pdf, nre_result=sample_nre_result)
    assert not blocked_pdf.exists()

    # 3. ExploratoryTrendPayload is structurally refused with TypeError and writes nothing.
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
    exp_payload = build_exploratory_trend_payload(
        payload_id="exp-refused",
        site_id="site-partial",
        meter_profile=fail_profile,
        include_chart=False,
    )
    exp_pdf = tmp_path / "out" / "exp_blocked.pdf"
    with pytest.raises(TypeError, match="NOT AUDIT-READY"):
        export_executive_pdf(exp_payload, exp_pdf)  # type: ignore[arg-type]
    assert not exp_pdf.exists()


def test_render_markdown_and_html_backward_compatible_without_nre(
    sample_timestamp: datetime,
    sample_meter_profile: MeterProfile,
    sample_savings: SavingsResult,
) -> None:
    fit = GoodnessOfFitResult(
        baseline_model_id="model-001",
        granularity=Granularity.MONTHLY,
        cv_rmse=9.4,
        nmbe=-0.8,
        r_squared=0.92,
        n_observations=12,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.MONTHLY),
        passes_ashrae_g14=True,
    )
    md = render_markdown_report(
        report_id="compat-1",
        site_id="site-1",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit,
        savings=sample_savings,
    )
    html_doc = render_html_report(
        report_id="compat-1",
        site_id="site-1",
        generated_at=sample_timestamp,
        meter_profile=sample_meter_profile,
        goodness_of_fit=fit,
        savings=sample_savings,
    )
    assert "Non-Routine Event (NRE) Screening" not in md
    assert "Non-Routine Event (NRE) Screening" not in html_doc
