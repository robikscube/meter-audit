"""Gate 2.1 (v2.1.0) unit & API tests for apps/demo_ui."""

from __future__ import annotations

import io
import json
import math
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

import apps.demo_ui.web as web_mod
import modules.mv_engine as mv_engine
import modules.reporting as reporting_mod
from apps.demo_ui import create_demo_app
from apps.demo_ui.orchestrator import DemoRunResult
from contracts import (
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DateGap,
    DualFuelAccountResult,
    EnergyUnit,
    ExploratoryDataPoint,
    ExploratoryTrendPayload,
    FuelType,
    Granularity,
    ManualNraEntry,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    MonthlyComparisonRow,
    ReportBrandingConfig,
    SavingsResult,
    SlopeBreakDiagnostic,
    ZeroDropoutSpan,
)

_PDF_SIGNATURE = b"%PDF-"
_SYRACUSE_CACHE = Path("evals/datasets/cache")
_SYRACUSE_MANIFEST = _SYRACUSE_CACHE / "syracuse" / "manifest.json"


def _write_fake_rmv2_cache(cache_root: Path) -> Path:
    rmv2_dir = cache_root / "rmv2"
    rmv2_dir.mkdir(parents=True, exist_ok=True)
    pre_csv = rmv2_dir / "daily_rmv2_1_pre.csv"
    post_csv = rmv2_dir / "daily_rmv2_1_post.csv"

    def _fill(path: Path, start: date, savings_offset: float) -> None:
        lines = ["date,kwh,outdoor_temp_c,observed_hours,missing_hours"]
        for i in range(365):
            day = start + timedelta(days=i)
            temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0)
            hdd = max(0.0, 18.3 - temp_c)
            cdd = max(0.0, temp_c - 18.3)
            kwh = max(5.0, 100.0 + 4.0 * hdd + 2.5 * cdd - savings_offset)
            lines.append(f"{day.isoformat()},{kwh:.4f},{temp_c:.4f},24,0")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    _fill(pre_csv, date(2023, 1, 1), 0.0)
    _fill(post_csv, date(2024, 1, 1), 15.0)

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
    (rmv2_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return cache_root


def _make_section9_exploratory_payload() -> ExploratoryTrendPayload:
    ts0 = datetime(2022, 1, 1, tzinfo=UTC)
    series = MeterSeries(
        series_id="s-sec9",
        site_id="site-341-1",
        fuel_type=FuelType.ELECTRICITY,
        meter_scope="submeter",
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        points=(
            MeterPoint(timestamp=ts0, value=0.002),
            MeterPoint(timestamp=ts0 + timedelta(days=95), value=None),
            MeterPoint(timestamp=ts0 + timedelta(days=181), value=None),
        ),
    )
    spans = (
        ZeroDropoutSpan(
            span_start=date(2022, 1, 1),
            span_end=date(2022, 1, 10),
            zero_days=10,
            classification="valid_seasonal_zero",
            converted_to_null=False,
            evidence="Warm outdoor temp >= 15 C",
        ),
        ZeroDropoutSpan(
            span_start=date(2022, 4, 6),
            span_end=date(2022, 6, 1),
            zero_days=57,
            classification="meter_dropout_zero_filled",
            converted_to_null=True,
            evidence="Exact 0.0 across companion always-on channels during 1.4-11.3 C",
        ),
        ZeroDropoutSpan(
            span_start=date(2022, 2, 1),
            span_end=date(2022, 2, 5),
            zero_days=5,
            classification="suspected_meter_dropout",
            converted_to_null=True,
            evidence="Persistent 0.0 during cold heating days (<10 C)",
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
    profile = MeterProfile(
        file_path="daily_341_1_before.csv",
        detected_columns=("date", "hvac_kwh", "overall_kwh"),
        mapped_timestamp_column="date",
        mapped_value_column="hvac_kwh",
        meter_scope="submeter",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2022, 1, 1),
        date_end=date(2022, 12, 31),
        total_intervals=365,
        missing_interval_count=119,
        zero_dropout_spans=spans,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=329,
            observed_days=246,
            missing_interval_count=119,
            missing_interval_pct=32.6,
            reasons=("Insufficient valid baseline coverage after zero-dropout nulling.",),
            missing_calendar_months=("2022-07", "2022-08"),
            date_gaps=gaps,
            zero_dropout_spans=spans,
            remediation_guidance="Provide missing July-August bills and repair meter outage.",
        ),
        normalized_series=series,
    )
    return ExploratoryTrendPayload(
        payload_id="exp-sec9",
        site_id="site-341-1",
        generated_at=datetime(2025, 1, 1, tzinfo=UTC),
        meter_profile=profile,
        raw_points=(
            ExploratoryDataPoint(
                timestamp=ts0,
                observed_value=0.002,
                temperature_c=19.0,
                zero_classification="valid_seasonal_zero",
            ),
            ExploratoryDataPoint(
                timestamp=ts0 + timedelta(days=95),
                observed_value=None,
                temperature_c=5.2,
                zero_classification="meter_dropout_zero_filled",
            ),
            ExploratoryDataPoint(
                timestamp=ts0 + timedelta(days=181),
                observed_value=None,
                temperature_c=23.1,
                zero_classification=None,
            ),
        ),
        missing_month_bands=("2022-07", "2022-08"),
        date_gaps=gaps,
        zero_dropout_spans=spans,
        remediation_summary=(
            "Zero-dropout outage detected (2022-04-06..2022-06-01); NaN summer gap."
        ),
    )


def _make_sample_savings(
    model_id: str,
    cf: float,
    act: float,
    *,
    rate: float,
    co2: float,
) -> SavingsResult:
    avoided = cf - act
    pct = (avoided / cf) * 100.0
    return SavingsResult(
        baseline_model_id=model_id,
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=cf,
        actual_kwh=act,
        avoided_kwh=avoided,
        savings_pct=round(pct, 4),
        uncertainty_pct=2.5,
        statistically_significant=True,
        rate_per_kwh=rate,
        co2_factor_kg_per_kwh=co2,
        cost_saved=round(avoided * rate, 2),
        currency="CAD",
        co2_saved_kg=round(avoided * co2, 2),
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 12, 31),
                counterfactual_kwh=cf,
                actual_kwh=act,
                avoided_kwh=avoided,
            ),
        ),
    )


def test_index_html_v2_1_wizard_bilingual_diagnostics_and_gating(tmp_path: Path) -> None:
    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

        # EN/FR bilingual toggle
        assert 'id="locale-toggle"' in html
        assert 'data-locale="en"' in html
        assert 'data-locale="fr"' in html
        assert "NON PRÊT POUR L'AUDIT" in html

        # Guided wizard & accepted file extensions
        assert 'id="upload-wizard"' in html
        assert 'accept=".csv,.xlsx,.xls,.pdf,.xml"' in html
        assert 'name="fuel_type"' in html
        assert 'value="dual_fuel"' in html
        assert 'name="gas_pre_file"' in html
        assert 'name="gas_post_file"' in html
        assert 'name="postal_code"' in html
        assert 'name="tariff_template_id"' in html
        assert 'name="emission_region_code"' in html
        assert 'name="emission_factor_basis"' in html
        assert 'id="add-nra-btn"' in html
        assert 'id="wiz-firm"' in html
        assert 'id="wiz-accent"' in html

        # Permanent banner & ALL certified export buttons disabled in exploratory view
        assert "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA" in html
        for btn_id in (
            "exp-btn-certified-report",
            "exp-btn-export-pdf",
            "exp-btn-evidence-bundle",
            "exp-btn-retscreen",
        ):
            assert f'id="{btn_id}"' in html
        assert html.count('aria-disabled="true"') >= 4

        # Diagnostics & Section 9 zero-dropout elements
        assert 'id="slope-break-card"' in html
        assert 'id="dual-fuel-section"' in html
        assert 'id="exp-zero-dropout-box"' in html
        assert 'id="hatch-dropout"' in html
        assert "meter_dropout_zero_filled" in html
        assert "suspected_meter_dropout" in html
        assert "valid_seasonal_zero" in html

        # XSS-safety check: dynamic accent color validated against hex regex
        assert "HEX_RE.test(" in html


def test_tariffs_endpoint_and_mocked_canadian_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        resp = client.get("/api/tariffs")
        assert resp.status_code == 200
        body = resp.json()
        assert "CA-ON" in body["emission_regions"]
        assert "CA-QC" in body["emission_regions"]
        assert body["emission_bases"] == ["average", "marginal"]

    monkeypatch.setattr(
        mv_engine,
        "list_canadian_tariff_templates",
        lambda: ["on_tou", "on_ulo", "on_class_a", "qc_rate_g", "qc_rate_m", "qc_rate_dt", "bc_gs"],
        raising=False,
    )
    with TestClient(app) as client:
        resp2 = client.get("/api/tariffs")
        assert resp2.status_code == 200
        templates = resp2.json()["canadian_tariff_templates"]
        assert "on_tou" in templates
        assert "qc_rate_dt" in templates


def test_safe_upload_validation_and_wizard_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_demo_app(cache_root=tmp_path)
    captured: dict[str, Any] = {}

    async def _fake_workflow(**kwargs: Any) -> DemoRunResult:
        captured.update(kwargs)
        return DemoRunResult(
            ok=False,
            label=str(kwargs["label"]),
            weather_source="mcp_weather",
            audit_ready=False,
            locale=kwargs["locale"],
            fuel_type=kwargs["fuel_type"],
            branding=kwargs["branding"],
            manual_nra_entries=kwargs["manual_nra_entries"],
            error_message="Mocked stop after validation",
        )

    monkeypatch.setattr(web_mod, "run_mcp_workflow", _fake_workflow)

    with TestClient(app) as client:
        # 1. Disallowed extension rejected
        bad_ext = client.post(
            "/api/run/upload",
            data={"postal_code": "M5V 2T6"},
            files={
                "pre_file": ("bad.exe", b"mz-data", "application/octet-stream"),
                "post_file": ("ok.csv", b"date,kwh\n2024-01-01,10\n", "text/csv"),
            },
        )
        assert bad_ext.status_code == 400
        assert "not allowed" in bad_ext.json()["error_message"]

        # 2. Empty file rejected
        empty_resp = client.post(
            "/api/run/upload",
            data={"postal_code": "M5V 2T6"},
            files={
                "pre_file": ("pre.csv", b"", "text/csv"),
                "post_file": ("post.csv", b"date,kwh\n2024-01-01,10\n", "text/csv"),
            },
        )
        assert empty_resp.status_code == 400
        assert "empty" in empty_resp.json()["error_message"]

        # 3. Oversized file rejected (413)
        monkeypatch.setattr(web_mod, "MAX_UPLOAD_BYTES", 16)
        big_resp = client.post(
            "/api/run/upload",
            data={"postal_code": "M5V 2T6"},
            files={
                "pre_file": ("pre.csv", b"x" * 32, "text/csv"),
                "post_file": ("post.csv", b"ok", "text/csv"),
            },
        )
        assert big_resp.status_code == 413
        monkeypatch.setattr(web_mod, "MAX_UPLOAD_BYTES", 25 * 1024 * 1024)

        # 4. CSS injection attempt in branding accent_color_hex rejected
        bad_brand = client.post(
            "/api/run/upload",
            data={
                "postal_code": "M5V 2T6",
                "branding_json": json.dumps(
                    {"firm_name": "Evil Co", "accent_color_hex": "#fff;background:red"}
                ),
            },
            files={
                "pre_file": ("pre.csv", b"date,kwh\n2024-01-01,10\n", "text/csv"),
                "post_file": ("post.csv", b"date,kwh\n2025-01-01,8\n", "text/csv"),
            },
        )
        assert bad_brand.status_code == 400
        assert "#RRGGBB" in bad_brand.json()["error_message"]

        # 5. Dual-fuel missing companion gas files rejected
        df_missing = client.post(
            "/api/run/upload",
            data={"postal_code": "M5V 2T6", "fuel_type": "dual_fuel"},
            files={
                "pre_file": ("pre.csv", b"date,kwh\n2024-01-01,10\n", "text/csv"),
                "post_file": ("post.csv", b"date,kwh\n2025-01-01,8\n", "text/csv"),
            },
        )
        assert df_missing.status_code == 400
        assert "gas_pre_file" in df_missing.json()["error_message"]

        # 6. Valid Canadian FSA + Green Button XML + EN/FR + branding + NRA entries + dual_fuel
        nra_payload = [
            {
                "event_date": "2024-05-01",
                "category": "equipment_addition",
                "description": "Added heat-pump water heater",
                "reported_by": "Site Engineer",
            }
        ]
        brand_payload = {
            "firm_name": "Nordik Audit Inc.",
            "auditor_name": "C. Bouchard, ing.",
            "auditor_contact": "cb@nordik.example",
            "accent_color_hex": "#10b981",
        }
        ok_resp = client.post(
            "/api/run/upload",
            data={
                "postal_code": "H3B 1A7",
                "fuel_type": "dual_fuel",
                "model_type": "caltrack_daily",
                "tariff_template_id": "qc_rate_g",
                "emission_region_code": "CA-QC",
                "emission_factor_basis": "marginal",
                "baseline_peak_kva": "120.5",
                "reporting_peak_kva": "98.0",
                "locale": "fr",
                "branding_json": json.dumps(brand_payload),
                "manual_nra_entries": json.dumps(nra_payload),
            },
            files={
                "pre_file": ("greenbutton_pre.xml", b"<feed/>", "application/xml"),
                "post_file": ("bill_post.pdf", b"%PDF-1.4", "application/pdf"),
                "gas_pre_file": ("gas_pre.csv", b"date,m3\n2024-01-01,100\n", "text/csv"),
                "gas_post_file": ("gas_post.csv", b"date,m3\n2025-01-01,60\n", "text/csv"),
            },
        )
        assert ok_resp.status_code == 200
        assert captured["location"].country_code == "CA"
        assert captured["location"].postal_code == "H3B 1A7"
        assert captured["fuel_type"] == "dual_fuel"
        assert captured["tariff_template_id"] == "qc_rate_g"
        assert captured["emission_region_code"] == "CA-QC"
        assert captured["emission_factor_basis"] == "marginal"
        assert captured["baseline_peak_kva"] == 120.5
        assert captured["reporting_peak_kva"] == 98.0
        assert captured["locale"] == "fr"
        assert captured["branding"].firm_name == "Nordik Audit Inc."
        assert len(captured["manual_nra_entries"]) == 1
        assert captured["companion_gas_pre_csv"] is not None
        assert captured["companion_gas_post_csv"] is not None


@pytest.mark.parametrize(
    "endpoint",
    ["/api/export/pdf", "/api/export/evidence-bundle", "/api/export/retscreen"],
)
def test_all_certified_exports_refuse_not_audit_ready_with_403(
    tmp_path: Path, endpoint: str
) -> None:
    app = create_demo_app(cache_root=tmp_path)
    sec9_exp = _make_section9_exploratory_payload()
    sec9_json = json.loads(sec9_exp.model_dump_json())
    not_ready_run = DemoRunResult(
        ok=False,
        label="Syracuse 341_1",
        weather_source="bundled_csv",
        audit_ready=False,
        exploratory_trend=sec9_exp,
        error_message="Insufficient data",
    )

    with TestClient(app) as client:
        # 1. Explicit NOT_AUDIT_READY flag (even with invalid locale -> 403 fail-closed wins)
        r1 = client.post(
            endpoint,
            json={"audit_status": "NOT_AUDIT_READY", "locale": "invalid"},
        )
        assert r1.status_code == 403
        assert r1.json()["error_code"] == "NOT_AUDIT_READY"
        assert r1.json()["warning_banner"] == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"

        # 2. Direct ExploratoryTrendPayload containing Section 9 zero_dropout_spans
        r2 = client.post(endpoint, json={"exploratory_trend": sec9_json})
        assert r2.status_code == 403
        assert r2.json()["error_code"] == "NOT_AUDIT_READY"

        # 3. export_certified_report_allowed=False
        r3 = client.post(endpoint, json={"export_certified_report_allowed": False})
        assert r3.status_code == 403
        assert r3.json()["error_code"] == "NOT_AUDIT_READY"

        # 4. Failed DemoRunResult with Section 9 exploratory_trend
        r4 = client.post(
            endpoint,
            json={"run_result": json.loads(not_ready_run.model_dump_json())},
        )
        assert r4.status_code == 403
        assert r4.json()["error_code"] == "NOT_AUDIT_READY"


@pytest.mark.skipif(not _SYRACUSE_MANIFEST.exists(), reason="Syracuse cache manifest not present")
@pytest.mark.parametrize(
    "endpoint",
    ["/api/export/pdf", "/api/export/evidence-bundle", "/api/export/retscreen"],
)
def test_real_syracuse_preset_refused_403_on_all_certified_exports(endpoint: str) -> None:
    app = create_demo_app(cache_root=_SYRACUSE_CACHE)
    with TestClient(app) as client:
        resp = client.post(endpoint, json={"dataset_id": "syracuse_341_1_hvac_kwh"})
        assert resp.status_code == 403
        assert resp.json()["error_code"] == "NOT_AUDIT_READY"


def test_valid_exports_pdf_bundle_and_retscreen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = _write_fake_rmv2_cache(tmp_path)
    app = create_demo_app(cache_root=cache_root)
    branding = {
        "firm_name": "NorthGrid Advisory",
        "auditor_name": "A. Tremblay, P.Eng.",
        "accent_color_hex": "#0ea5e9",
    }
    nra = [
        {
            "entry_id": "nra-1",
            "event_date": "2024-03-15",
            "category": "schedule_change",
            "description": "Extended Saturday operating hours",
        }
    ]

    with TestClient(app) as client:
        # 1. Valid PDF export with locale/branding/NRA params
        pdf_resp = client.post(
            "/api/export/pdf",
            json={
                "dataset_id": "rmv2_1",
                "rate_per_kwh": 0.15,
                "co2_factor_kg_per_kwh": 0.4,
                "locale": "fr",
                "branding": branding,
                "manual_nra_entries": nra,
            },
        )
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(_PDF_SIGNATURE)

        # 2. Invalid RETScreen format rejected with 400
        bad_fmt = client.post(
            "/api/export/retscreen",
            json={"dataset_id": "rmv2_1", "format": "retx"},
        )
        assert bad_fmt.status_code == 400

        # 3. Evidence bundle returns 501 honestly when sibling function is absent
        if not hasattr(reporting_mod, "build_audit_evidence_bundle"):
            r501 = client.post("/api/export/evidence-bundle", json={"dataset_id": "rmv2_1"})
            assert r501.status_code == 501
            assert r501.json()["error_code"] == "EVIDENCE_BUNDLE_UNAVAILABLE"

        # 4. RETScreen returns 501 honestly when sibling function is absent
        if not hasattr(reporting_mod, "export_retscreen_handoff"):
            rs501 = client.post("/api/export/retscreen", json={"dataset_id": "rmv2_1"})
            assert rs501.status_code == 501
            assert rs501.json()["error_code"] == "RETSCREEN_EXPORT_UNAVAILABLE"

    # 5. Mock sibling build_audit_evidence_bundle & verify zip response headers/bytes
    def _fake_bundle(**kwargs: Any) -> AuditEvidenceManifest:
        assert isinstance(kwargs["baseline_artifact"], BaselineModelArtifact)
        raw_inputs = kwargs["raw_inputs"]
        weather_payloads = kwargs["weather_payloads"]
        assert raw_inputs, "raw_inputs must be non-empty"
        for key, value in raw_inputs.items():
            assert key.endswith(".json"), f"Expected .json key, got {key!r}"
            assert isinstance(value, (Path, bytes)), f"Expected Path|bytes for {key!r}"
        for key, value in weather_payloads.items():
            assert key.endswith(".json"), f"Expected .json key, got {key!r}"
            assert isinstance(value, (Path, bytes)), f"Expected Path|bytes for {key!r}"

        out_zip = Path(kwargs["output_zip_path"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps({"bundle_id": kwargs["bundle_id"]}))
        out_zip.write_bytes(buf.getvalue())
        return AuditEvidenceManifest(
            bundle_id=kwargs["bundle_id"],
            site_id=kwargs["site_id"],
            generated_at=datetime(2025, 1, 1, tzinfo=UTC),
            opendsm_version="1.2.0",
            baseline_model_id="mdl-test",
            locale=kwargs["locale"],
            entries=(
                AuditEvidenceFileHash(
                    artifact_role="manifest",
                    relative_path="manifest.json",
                    sha256="a" * 64,
                    size_bytes=12,
                ),
            ),
        )

    def _fake_retscreen(payload: Any, output_path: Path, fmt: str = "csv") -> Path:
        if fmt == "csv":
            output_path.write_text(
                "period,actual_kwh,counterfactual_kwh\n2024-01,85,100\n",
                encoding="utf-8",
            )
        else:
            output_path.write_bytes(b"PK\x03\x04fake-xlsx")
        return output_path

    monkeypatch.setattr(reporting_mod, "build_audit_evidence_bundle", _fake_bundle, raising=False)
    monkeypatch.setattr(reporting_mod, "export_retscreen_handoff", _fake_retscreen, raising=False)

    with TestClient(app) as client:
        zip_resp = client.post(
            "/api/export/evidence-bundle",
            json={"dataset_id": "rmv2_1", "locale": "fr", "branding": branding},
        )
        assert zip_resp.status_code == 200
        assert zip_resp.headers["content-type"] == "application/zip"
        assert zip_resp.headers["content-disposition"].endswith('.zip"')
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            assert "manifest.json" in zf.namelist()

        # Missing baseline_model on run_result returns 400 MISSING_BASELINE_ARTIFACT (not 403)
        run_resp = client.post("/api/run/preset", json={"dataset_id": "rmv2_1"})
        assert run_resp.status_code == 200
        run_no_model = run_resp.json()
        run_no_model["baseline_model"] = None
        miss_resp = client.post(
            "/api/export/evidence-bundle",
            json={"run_result": run_no_model},
        )
        assert miss_resp.status_code == 400
        assert miss_resp.json()["error_code"] == "MISSING_BASELINE_ARTIFACT"

        csv_resp = client.post(
            "/api/export/retscreen",
            json={"dataset_id": "rmv2_1", "format": "csv", "locale": "fr"},
        )
        assert csv_resp.status_code == 200
        assert csv_resp.headers["content-type"].startswith("text/csv")
        assert ".csv" in csv_resp.headers["content-disposition"]
        assert "actual_kwh" in csv_resp.text

        xlsx_resp = client.post(
            "/api/export/retscreen",
            json={"dataset_id": "rmv2_1", "format": "xlsx"},
        )
        assert xlsx_resp.status_code == 200
        assert "spreadsheetml.sheet" in xlsx_resp.headers["content-type"]
        assert ".xlsx" in xlsx_resp.headers["content-disposition"]


def test_slope_break_and_dual_fuel_demo_run_result_roundtrip() -> None:
    elec = _make_sample_savings("mdl-elec", 10000.0, 11500.0, rate=0.12, co2=0.05)
    gas = _make_sample_savings("mdl-gas", 25000.0, 5000.0, rate=0.06, co2=0.18)
    df = DualFuelAccountResult(
        site_id="site-qc-01",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        electricity_savings=elec,
        gas_savings=gas,
        net_counterfactual_kwh=35000.0,
        net_actual_kwh=16500.0,
        net_avoided_kwh=18500.0,
        net_savings_pct=round((18500.0 / 35000.0) * 100.0, 4),
        currency="CAD",
        net_cost_saved=round(elec.cost_saved + gas.cost_saved, 2)
        if elec.cost_saved is not None and gas.cost_saved is not None
        else None,
        net_co2_saved_kg=round(elec.co2_saved_kg + gas.co2_saved_kg, 2)
        if elec.co2_saved_kg is not None and gas.co2_saved_kg is not None
        else None,
    )
    sb = SlopeBreakDiagnostic(
        detected=True,
        threshold_temp_c=-15.0,
        cold_observation_count=18,
        warm_slope_kwh_per_c=-4.2,
        cold_slope_kwh_per_c=-11.6,
        slope_ratio=2.76,
        breakpoint_temp_c=-16.0,
        diagnostic_note="Possible backup resistance switchover below -15 C.",
    )
    result = DemoRunResult(
        ok=True,
        label="QC Dual-Fuel Heat Pump",
        weather_source="eccc_geomet",
        audit_ready=True,
        locale="fr",
        fuel_type="dual_fuel",
        branding=ReportBrandingConfig(firm_name="Atelier Énergie", accent_color_hex="#10b981"),
        slope_break_diagnostic=sb,
        dual_fuel_summary=df,
        manual_nra_entries=(
            ManualNraEntry(
                entry_id="nra-1",
                event_date=date(2024, 2, 10),
                category="weather_anomaly",
                description="Extreme cold snap backup switchover observed",
            ),
        ),
    )
    parsed = DemoRunResult.model_validate_json(result.model_dump_json())
    assert parsed.locale == "fr"
    assert parsed.slope_break_diagnostic is not None
    assert parsed.slope_break_diagnostic.detected is True
    assert parsed.dual_fuel_summary is not None
    assert parsed.dual_fuel_summary.net_avoided_kwh == 18500.0
    assert parsed.dual_fuel_summary.currency == "CAD"
    assert len(parsed.manual_nra_entries) == 1
