"""Minimal 1-page Starlette web app for meter-audit V2 demo."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from apps.demo_ui.datasets import DEFAULT_CACHE_ROOT, discover_presets, find_preset
from apps.demo_ui.orchestrator import DemoRunResult, run_mcp_workflow
from contracts import LocationQuery, ModelType
from modules.reporting import (
    GroundingVerificationError,
    build_executive_report,
    export_executive_pdf,
)

_INDEX_HTML_PATH = Path(__file__).resolve().parent / "index.html"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_NOT_AUDIT_BANNER = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"


def _parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _safe_slug(value: str) -> str:
    slug = _SAFE_NAME_RE.sub("-", value).strip("-")
    return slug or "report"


def _refusal_response(message: str, *, status_code: int = 403) -> JSONResponse:
    return JSONResponse(
        {
            "ok": False,
            "error_code": "NOT_AUDIT_READY",
            "warning_banner": _NOT_AUDIT_BANNER,
            "error_message": message,
        },
        status_code=status_code,
    )


def _render_pdf_from_result(result: DemoRunResult, filename_stem: str) -> Response:
    if (
        not result.ok
        or not result.audit_ready
        or result.exploratory_trend is not None
        or result.pre_profile is None
        or not result.pre_profile.sufficiency.passed
        or result.goodness_of_fit is None
        or result.savings is None
    ):
        return _refusal_response(
            "Certified executive PDF export is disabled because baseline data is "
            "insufficient or not audit-ready.",
            status_code=403,
        )

    site_id = (
        result.pre_profile.normalized_series.site_id
        if result.pre_profile.normalized_series is not None
        else filename_stem
    )
    report_id = f"rpt-{_safe_slug(filename_stem)}"

    try:
        with tempfile.TemporaryDirectory(prefix="meter_audit_pdf_export_") as tmp_dir:
            tmp = Path(tmp_dir)
            payload = build_executive_report(
                report_id=report_id,
                site_id=site_id,
                meter_profile=result.pre_profile,
                goodness_of_fit=result.goodness_of_fit,
                savings=result.savings,
                output_dir=tmp,
                chart_format="png",
                nre_result=result.nre_result,
                strict=True,
            )
            pdf_path = tmp / f"{report_id}.pdf"
            export_executive_pdf(payload, pdf_path, nre_result=result.nre_result)
            pdf_bytes = pdf_path.read_bytes()
    except GroundingVerificationError as exc:
        return JSONResponse(
            {
                "ok": False,
                "error_code": "GROUNDING_VERIFICATION_FAILED",
                "error_message": str(exc),
            },
            status_code=400,
        )
    except TypeError as exc:
        return _refusal_response(str(exc), status_code=403)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{report_id}.pdf"',
        },
    )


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

    async def export_pdf(request: Request) -> Response:
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse(
                {"ok": False, "error_message": "Request body must be valid JSON."},
                status_code=400,
            )

        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "error_message": "Request body must be a JSON object."},
                status_code=400,
            )

        # Explicitly refuse non-audit-ready exploratory payloads up front.
        if (
            body.get("audit_status") == "NOT_AUDIT_READY"
            or body.get("exploratory_trend") is not None
            or body.get("export_certified_report_allowed") is False
        ):
            return _refusal_response(
                "Certified executive PDF export is refused for non-audit-ready "
                "ExploratoryTrendPayload data.",
                status_code=403,
            )

        if "dataset_id" in body and body["dataset_id"]:
            dataset_id = str(body["dataset_id"])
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
            return _render_pdf_from_result(result, dataset_id)

        if "run_result" in body and body["run_result"] is not None:
            try:
                result = DemoRunResult.model_validate(body["run_result"])
            except ValidationError as exc:
                return JSONResponse(
                    {"ok": False, "error_message": f"Invalid run_result payload: {exc}"},
                    status_code=400,
                )
            return _render_pdf_from_result(result, result.label)

        return JSONResponse(
            {
                "ok": False,
                "error_message": "Provide either 'dataset_id' or 'run_result' to export PDF.",
            },
            status_code=400,
        )

    return Starlette(
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/api/datasets", list_datasets, methods=["GET"]),
            Route("/api/run/preset", run_preset, methods=["POST"]),
            Route("/api/run/upload", run_upload, methods=["POST"]),
            Route("/api/export/pdf", export_pdf, methods=["POST"]),
        ]
    )
