"""V2 tests for demo UI exploratory trend UX, NRE drill-downs, and PDF export refusals."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import date, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from apps.demo_ui import create_demo_app
from apps.demo_ui.orchestrator import run_mcp_workflow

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


def test_index_html_has_not_audit_banner_disabled_exports_and_nre_section(tmp_path: Path) -> None:
    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text
        assert "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA" in html
        assert 'id="exploratory-chart"' in html
        assert 'id="exp-btn-export-pdf"' in html
        assert 'id="exp-btn-certified-report"' in html
        assert 'aria-disabled="true"' in html
        assert 'id="nre-section"' in html
        assert 'id="nre-chart"' in html
        assert 'id="nre-cards"' in html
        assert 'id="export-pdf-btn"' in html


@pytest.mark.skipif(not _SYRACUSE_MANIFEST.exists(), reason="Syracuse cache manifest not present")
def test_syracuse_fails_closed_with_exploratory_trend_and_pdf_refusal() -> None:
    # 1. Direct orchestrator check on real Syracuse 27155988 unit 341_1
    result = asyncio.run(
        run_mcp_workflow(
            label="Syracuse 341_1",
            pre_csv=_SYRACUSE_CACHE / "syracuse" / "daily_341_1_before.csv",
            post_csv=_SYRACUSE_CACHE / "syracuse" / "daily_341_1_after.csv",
            value_column="hvac_kwh",
            weather_mode="bundled",
        )
    )
    assert result.ok is False
    assert result.audit_ready is False
    assert result.savings is None
    assert result.goodness_of_fit is None
    assert result.baseline_model_id is None
    assert result.exploratory_trend is not None
    assert result.exploratory_trend.audit_status == "NOT_AUDIT_READY"
    assert result.exploratory_trend.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    assert result.exploratory_trend.export_certified_report_allowed is False
    assert "2022-07" in result.exploratory_trend.missing_month_bands
    assert len(result.exploratory_trend.date_gaps) >= 1

    # 2. Web API check: preset run returns exploratory_trend and /api/export/pdf returns 403
    app = create_demo_app(cache_root=_SYRACUSE_CACHE)
    with TestClient(app) as client:
        run_resp = client.post(
            "/api/run/preset",
            json={"dataset_id": "syracuse_341_1_hvac_kwh"},
        )
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["ok"] is False
        assert body["audit_ready"] is False
        assert body["savings"] is None
        assert body["exploratory_trend"]["audit_status"] == "NOT_AUDIT_READY"

        pdf_resp = client.post(
            "/api/export/pdf",
            json={"dataset_id": "syracuse_341_1_hvac_kwh"},
        )
        assert pdf_resp.status_code == 403
        assert pdf_resp.json()["error_code"] == "NOT_AUDIT_READY"
        assert pdf_resp.json()["warning_banner"] == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"

        # Passing an exploratory payload directly also returns 403
        direct_refusal = client.post(
            "/api/export/pdf",
            json={
                "audit_status": "NOT_AUDIT_READY",
                "exploratory_trend": body["exploratory_trend"],
            },
        )
        assert direct_refusal.status_code == 403
        assert direct_refusal.json()["error_code"] == "NOT_AUDIT_READY"


def test_pdf_export_valid_run_and_tampered_rejection(tmp_path: Path) -> None:
    cache_root = _write_fake_rmv2_cache(tmp_path)
    app = create_demo_app(cache_root=cache_root)
    with TestClient(app) as client:
        # 1. Valid dataset_id export returns grounded PDF bytes
        pdf_resp = client.post(
            "/api/export/pdf",
            json={"dataset_id": "rmv2_1", "rate_per_kwh": 0.15, "co2_factor_kg_per_kwh": 0.4},
        )
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"].startswith("application/pdf")
        assert pdf_resp.content.startswith(_PDF_SIGNATURE)
        assert len(pdf_resp.content) > 5000

        # 2. Run preset and verify V1 5-tool dynamic discovery handles detect_nre gracefully
        run_resp = client.post(
            "/api/run/preset",
            json={"dataset_id": "rmv2_1", "rate_per_kwh": 0.15, "co2_factor_kg_per_kwh": 0.4},
        )
        assert run_resp.status_code == 200
        run_data = run_resp.json()
        assert run_data["ok"] is True
        assert any(t["tool"] == "detect_nre" for t in run_data["tool_trace"])

        # 3. Export via run_result succeeds
        pdf_from_run = client.post("/api/export/pdf", json={"run_result": run_data})
        assert pdf_from_run.status_code == 200
        assert pdf_from_run.content.startswith(_PDF_SIGNATURE)

        # 4. Tampered run_result (inconsistent savings math) is refused with 400
        tampered = json.loads(json.dumps(run_data))
        tampered["savings"]["avoided_kwh"] = 999999.0
        bad_resp = client.post("/api/export/pdf", json={"run_result": tampered})
        assert bad_resp.status_code in (400, 403)
        assert bad_resp.json()["ok"] is False
