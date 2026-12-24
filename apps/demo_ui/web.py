"""Minimal 1-page Starlette web app for meter-audit V1 demo."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from apps.demo_ui.datasets import DEFAULT_CACHE_ROOT, discover_presets, find_preset
from apps.demo_ui.orchestrator import run_mcp_workflow
from contracts import LocationQuery, ModelType

_INDEX_HTML_PATH = Path(__file__).resolve().parent / "index.html"


def _parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def create_demo_app(*, cache_root: Path = DEFAULT_CACHE_ROOT) -> Starlette:
    """Create the minimal 1-page Starlette demo app bound strictly to MCP tools."""
    index_html = _INDEX_HTML_PATH.read_text(encoding="utf-8")

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(index_html)

    async def list_datasets(_: Request) -> JSONResponse:
        items = [json.loads(p.model_dump_json()) for p in discover_presets(cache_root)]
        return JSONResponse({"datasets": items})

    async def run_preset(request: Request) -> JSONResponse:
        body = await request.json()
        dataset_id = str(body.get("dataset_id", ""))
        preset = find_preset(dataset_id, cache_root)
        if preset is None:
            return JSONResponse(
                {"ok": False, "error_message": f"Unknown dataset_id: {dataset_id!r}."},
                status_code=404,
            )
        loc = (
            LocationQuery(latitude=preset.latitude, longitude=preset.longitude)
            if preset.latitude is not None and preset.longitude is not None
            else None
        )
        result = await run_mcp_workflow(
            label=preset.label,
            pre_csv=Path(preset.pre_csv),
            post_csv=Path(preset.post_csv),
            model_type=preset.model_type,
            value_column=preset.value_column,
            location=loc,
            weather_mode=preset.default_weather_mode,
            bundled_weather_col=preset.bundled_weather_col or "outdoor_temp_c",
            rate_per_kwh=_parse_optional_float(body.get("rate_per_kwh")),
            co2_factor_kg_per_kwh=_parse_optional_float(body.get("co2_factor_kg_per_kwh")),
        )
        return JSONResponse(json.loads(result.model_dump_json()))

    async def run_upload(request: Request) -> JSONResponse:
        form = await request.form()
        pre_upload = form.get("pre_file")
        post_upload = form.get("post_file")
        if pre_upload is None or post_upload is None:
            return JSONResponse(
                {"ok": False, "error_message": "Both pre_file and post_file are required."},
                status_code=400,
            )
        try:
            lat = float(str(form.get("latitude", "")))
            lon = float(str(form.get("longitude", "")))
            model_type = ModelType(str(form.get("model_type", "caltrack_daily")))
            rate = _parse_optional_float(form.get("rate_per_kwh"))
            co2 = _parse_optional_float(form.get("co2_factor_kg_per_kwh"))
        except ValueError as exc:
            return JSONResponse({"ok": False, "error_message": str(exc)}, status_code=400)

        with tempfile.TemporaryDirectory(prefix="meter_audit_upload_") as tmp_dir:
            tmp = Path(tmp_dir)
            pre_name = Path(str(getattr(pre_upload, "filename", "pre.csv"))).name
            post_name = Path(str(getattr(post_upload, "filename", "post.csv"))).name
            pre_path = tmp / pre_name
            post_path = tmp / post_name
            pre_path.write_bytes(await pre_upload.read())  # type: ignore[union-attr]
            post_path.write_bytes(await post_upload.read())  # type: ignore[union-attr]

            result = await run_mcp_workflow(
                label=f"Uploaded: {pre_name} → {post_name}",
                pre_csv=pre_path,
                post_csv=post_path,
                model_type=model_type,
                location=LocationQuery(latitude=lat, longitude=lon),
                weather_mode="mcp_weather",
                rate_per_kwh=rate,
                co2_factor_kg_per_kwh=co2,
            )
        return JSONResponse(json.loads(result.model_dump_json()))

    return Starlette(
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/api/datasets", list_datasets, methods=["GET"]),
            Route("/api/run/preset", run_preset, methods=["POST"]),
            Route("/api/run/upload", run_upload, methods=["POST"]),
        ]
    )
