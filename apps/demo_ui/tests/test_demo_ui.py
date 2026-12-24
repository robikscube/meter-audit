"""Offline unit tests for the demo UI, CLI, and MCP-only orchestrator."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

from starlette.testclient import TestClient

from apps.demo_ui import create_demo_app, discover_presets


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
                    "daily": {
                        "path": str(pre_csv),
                        "start": "2023-01-01",
                        "end": "2023-12-31",
                    }
                },
                "post": {
                    "daily": {
                        "path": str(post_csv),
                        "start": "2024-01-01",
                        "end": "2024-12-30",
                    }
                },
            }
        ],
    }
    (rmv2_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return cache_root


def test_discover_presets_and_web_routes(tmp_path: Path) -> None:
    cache_root = _write_fake_rmv2_cache(tmp_path)
    presets = discover_presets(cache_root)
    assert len(presets) == 1
    assert presets[0].dataset_id == "rmv2_1"
    assert presets[0].ready is True

    app = create_demo_app(cache_root=cache_root)
    with TestClient(app) as client:
        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert "meter-audit" in index_resp.text

        list_resp = client.get("/api/datasets")
        assert list_resp.status_code == 200
        body = list_resp.json()
        assert body["datasets"][0]["dataset_id"] == "rmv2_1"

        run_resp = client.post(
            "/api/run/preset",
            json={"dataset_id": "rmv2_1", "rate_per_kwh": 0.15, "co2_factor_kg_per_kwh": 0.4},
        )
        assert run_resp.status_code == 200
        result = run_resp.json()
        assert result["ok"] is True
        assert result["goodness_of_fit"]["passes_ashrae_g14"] is True
        assert result["savings"]["avoided_kwh"] > 0.0
        assert result["savings"]["cost_saved"] is not None
        assert len(result["tool_trace"]) >= 5


def test_unknown_preset_returns_404(tmp_path: Path) -> None:
    app = create_demo_app(cache_root=tmp_path)
    with TestClient(app) as client:
        resp = client.post("/api/run/preset", json={"dataset_id": "does_not_exist"})
        assert resp.status_code == 404
        assert resp.json()["ok"] is False


def test_discover_opendsm_presets(tmp_path: Path) -> None:
    odsm_dir = tmp_path / "opendsm"
    odsm_dir.mkdir(parents=True)
    pre_csv = odsm_dir / "daily_opendsm_110596_baseline.csv"
    post_csv = odsm_dir / "daily_opendsm_110596_reporting.csv"
    pre_csv.write_text("date,kwh,outdoor_temp_c\n2018-01-01,100,0\n", encoding="utf-8")
    post_csv.write_text("date,kwh,outdoor_temp_c\n2019-01-01,80,0\n", encoding="utf-8")
    manifest = {
        "dataset": "opendsm",
        "treatment_meters": [
            {
                "meter_id": 110596,
                "baseline": {"path": str(pre_csv), "start": "2018-01-01", "end": "2018-12-31"},
                "reporting": {"path": str(post_csv), "start": "2019-01-01", "end": "2019-12-31"},
            }
        ],
    }
    (odsm_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    presets = discover_presets(tmp_path)
    assert len(presets) == 1
    assert presets[0].dataset_id == "opendsm_110596"
    assert presets[0].group == "opendsm"
    assert presets[0].ready is True
