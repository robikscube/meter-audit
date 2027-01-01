"""Minimal 1-page Starlette web app for meter-audit Gate 2.1 (v2.1.0)."""

from __future__ import annotations

import inspect
import json
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

import modules.mv_engine as mv_engine
import modules.reporting as reporting_mod
from apps.demo_ui.datasets import DEFAULT_CACHE_ROOT, discover_presets, find_preset
from apps.demo_ui.orchestrator import (
    DemoRunResult,
    UiFuelMode,
    get_available_canadian_tariff_templates,
    run_mcp_workflow,
)
from contracts import (
    ComparisonAlignmentMode,
    EmissionFactorBasis,
    ExecutiveReportPayload,
    LocaleCode,
    LocationQuery,
    ManualNraEntry,
    ModelType,
    ReportBrandingConfig,
)
from modules.reporting import (
    GroundingVerificationError,
    build_executive_report,
    export_executive_pdf,
)

_INDEX_HTML_PATH = Path(__file__).resolve().parent / "index_v2.2_outdated.html"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_CANADIAN_POSTAL_RE = re.compile(r"^[A-Za-z]\d[A-Za-z](?:[ -]?\d[A-Za-z]\d)?$")
_NOT_AUDIT_BANNER = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"

ALLOWED_UPLOAD_EXTENSIONS: frozenset[str] = frozenset({".csv", ".xlsx", ".xls", ".pdf", ".xml"})
MAX_UPLOAD_BYTES: int = 25 * 1024 * 1024  # 25 MiB per uploaded file


def _parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _safe_slug(value: str) -> str:
    slug = _SAFE_NAME_RE.sub("-", value).strip("-")
    return slug or "report"


def _parse_locale(raw: Any) -> LocaleCode:
    if raw is None or raw == "":
        return "en"
    val = str(raw).strip().lower()
    if val not in ("en", "fr"):
        raise ValueError(f"Unsupported locale {raw!r}; expected 'en' or 'fr'.")
    return cast(LocaleCode, val)


def _parse_emission_basis(raw: Any) -> EmissionFactorBasis:
    if raw is None or raw == "":
        return "average"
    val = str(raw).strip().lower()
    if val not in ("average", "marginal"):
        raise ValueError(
            f"Unsupported emission_factor_basis {raw!r}; expected 'average' or 'marginal'."
        )
    return cast(EmissionFactorBasis, val)


def _parse_alignment_mode(raw: Any) -> ComparisonAlignmentMode:
    if raw is None or raw == "":
        return "calendar_month_day"
    val = str(raw).strip().lower()
    if val not in ("calendar_month_day", "elapsed_day"):
        raise ValueError(
            f"Unsupported alignment_mode {raw!r}; expected 'calendar_month_day' or 'elapsed_day'."
        )
    return cast(ComparisonAlignmentMode, val)


def _parse_fuel_mode(raw: Any) -> UiFuelMode:
    if raw is None or raw == "":
        return "electricity"
    val = str(raw).strip().lower()
    if val not in ("electricity", "natural_gas", "dual_fuel"):
        raise ValueError(
            f"Unsupported fuel_type {raw!r}; expected 'electricity', 'natural_gas', or 'dual_fuel'."
        )
    return cast(UiFuelMode, val)


def _parse_branding(raw: Any) -> ReportBrandingConfig | None:
    if raw is None or raw == "":
        return None
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, Mapping):
        raise ValueError("branding must be a JSON object.")
    if not data.get("firm_name"):
        return None
    accent = data.get("accent_color_hex")
    if accent is not None and accent != "" and not _HEX_COLOR_RE.match(str(accent)):
        raise ValueError("branding.accent_color_hex must match #RRGGBB.")
    return ReportBrandingConfig.model_validate(dict(data))


def _parse_manual_nra_entries(raw: Any) -> tuple[ManualNraEntry, ...]:
    if raw is None or raw == "":
        return ()
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, list):
        raise ValueError("manual_nra_entries must be a JSON list.")
    entries: list[ManualNraEntry] = []
    for idx, item in enumerate(data, start=1):
        if not isinstance(item, Mapping):
            raise ValueError(f"manual_nra_entries[{idx - 1}] must be an object.")
        payload = dict(item)
        if not payload.get("entry_id"):
            payload["entry_id"] = f"nra-{idx}"
        if not payload.get("end_date"):
            payload["end_date"] = None
        if not payload.get("reported_by"):
            payload["reported_by"] = None
        if not payload.get("estimated_impact_note"):
            payload["estimated_impact_note"] = None
        entries.append(ManualNraEntry.model_validate(payload))
    return tuple(entries)


def _parse_location_from_form(form: Mapping[str, Any]) -> LocationQuery:
    postal_raw = str(form.get("postal_code") or "").strip()
    country_raw = str(form.get("country_code") or "").strip().upper()
    lat_raw = str(form.get("latitude") or "").strip()
    lon_raw = str(form.get("longitude") or "").strip()

    if lat_raw and lon_raw:
        country = country_raw if country_raw in ("US", "CA") else "US"
        return LocationQuery(
            latitude=float(lat_raw),
            longitude=float(lon_raw),
            country_code=country,
        )
    if postal_raw:
        inferred_country = (
            country_raw
            if country_raw in ("US", "CA")
            else ("CA" if _CANADIAN_POSTAL_RE.match(postal_raw) else "US")
        )
        return LocationQuery(postal_code=postal_raw, country_code=inferred_country)
    raise ValueError("Provide either latitude/longitude or a US ZIP / Canadian FSA postal code.")


def _validate_upload_extension(filename: str) -> str:
    safe_name = Path(filename).name
    if not safe_name or safe_name in (".", ".."):
        raise ValueError("Uploaded file must have a valid filename.")
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
        raise ValueError(f"File extension {ext or '(none)'!r} is not allowed. Allowed: {allowed}.")
    return safe_name


async def _save_safe_upload(upload: Any, target_dir: Path, label: str) -> tuple[Path, str]:
    raw_name = str(getattr(upload, "filename", "") or f"{label}.csv")
    safe_name = _validate_upload_extension(raw_name)
    resolved_dir = target_dir.resolve()
    dest = (resolved_dir / f"{label}_{safe_name}").resolve()
    if dest.parent != resolved_dir:
        raise ValueError("Invalid upload filename path.")

    data: bytes = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise OverflowError(
            f"Uploaded file {safe_name!r} exceeds maximum allowed size of "
            f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MiB."
        )
    if not data:
        raise ValueError(f"Uploaded file {safe_name!r} is empty.")
    dest.write_bytes(data)
    return dest, safe_name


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


def _body_is_explicitly_not_audit_ready(body: Mapping[str, Any]) -> bool:
    return (
        body.get("audit_status") == "NOT_AUDIT_READY"
        or body.get("exploratory_trend") is not None
        or body.get("export_certified_report_allowed") is False
    )


def _result_is_audit_ready(result: DemoRunResult) -> bool:
    return (
        result.ok
        and result.audit_ready
        and result.exploratory_trend is None
        and result.pre_profile is not None
        and result.pre_profile.sufficiency.passed
        and result.goodness_of_fit is not None
        and result.savings is not None
    )


def _build_report_payload(
    *,
    result: DemoRunResult,
    report_id: str,
    site_id: str,
    output_dir: Path,
    locale: LocaleCode,
    branding: ReportBrandingConfig | None,
    manual_nra_entries: tuple[ManualNraEntry, ...],
) -> ExecutiveReportPayload:
    assert result.pre_profile is not None
    assert result.goodness_of_fit is not None
    assert result.savings is not None

    kwargs: dict[str, Any] = {
        "report_id": report_id,
        "site_id": site_id,
        "meter_profile": result.pre_profile,
        "goodness_of_fit": result.goodness_of_fit,
        "savings": result.savings,
        "output_dir": output_dir,
        "chart_format": "png",
        "nre_result": result.nre_result,
        "strict": True,
    }
    accepted = set(inspect.signature(build_executive_report).parameters)
    if "locale" in accepted:
        kwargs["locale"] = locale
    if "branding" in accepted:
        kwargs["branding"] = branding
    if "dual_fuel_summary" in accepted and result.dual_fuel_summary is not None:
        kwargs["dual_fuel_summary"] = result.dual_fuel_summary
    if "manual_nra_entries" in accepted and manual_nra_entries:
        kwargs["manual_nra_entries"] = manual_nra_entries
    if "slope_break_diagnostic" in accepted and result.slope_break_diagnostic is not None:
        kwargs["slope_break_diagnostic"] = result.slope_break_diagnostic
    if "audit_comparison" in accepted and result.audit_comparison is not None:
        kwargs["audit_comparison"] = result.audit_comparison
    return build_executive_report(**kwargs)


def _export_pdf_file(
    payload: ExecutiveReportPayload,
    pdf_path: Path,
    *,
    nre_result: Any,
    locale: LocaleCode,
    branding: ReportBrandingConfig | None,
    audit_comparison: Any = None,
) -> None:
    kwargs: dict[str, Any] = {"nre_result": nre_result}
    accepted = set(inspect.signature(export_executive_pdf).parameters)
    if "locale" in accepted:
        kwargs["locale"] = locale
    if "branding" in accepted:
        kwargs["branding"] = branding
    if "audit_comparison" in accepted and audit_comparison is not None:
        kwargs["audit_comparison"] = audit_comparison
    export_executive_pdf(payload, pdf_path, **kwargs)


def _render_pdf_from_result(
    result: DemoRunResult,
    filename_stem: str,
    *,
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    manual_nra_entries: tuple[ManualNraEntry, ...] = (),
) -> Response:
    if not _result_is_audit_ready(result):
        return _refusal_response(
            "Certified executive PDF export is disabled because baseline data is "
            "insufficient or not audit-ready.",
            status_code=403,
        )
    assert result.pre_profile is not None
    site_id = (
        result.pre_profile.normalized_series.site_id
        if result.pre_profile.normalized_series is not None
        else filename_stem
    )
    report_id = f"rpt-{_safe_slug(filename_stem)}"
    eff_branding = branding if branding is not None else result.branding
    eff_nra = manual_nra_entries or result.manual_nra_entries

    try:
        with tempfile.TemporaryDirectory(prefix="meter_audit_pdf_export_") as tmp_dir:
            tmp = Path(tmp_dir)
            payload = _build_report_payload(
                result=result,
                report_id=report_id,
                site_id=site_id,
                output_dir=tmp,
                locale=locale,
                branding=eff_branding,
                manual_nra_entries=eff_nra,
            )
            pdf_path = tmp / f"{report_id}.pdf"
            _export_pdf_file(
                payload,
                pdf_path,
                nre_result=result.nre_result,
                locale=locale,
                branding=eff_branding,
                audit_comparison=result.audit_comparison,
            )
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


def _render_evidence_bundle_from_result(
    result: DemoRunResult,
    filename_stem: str,
    *,
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    manual_nra_entries: tuple[ManualNraEntry, ...] = (),
) -> Response:
    if not _result_is_audit_ready(result):
        return _refusal_response(
            "Immutable audit evidence bundle export is disabled because baseline data is "
            "insufficient or not audit-ready.",
            status_code=403,
        )

    bundle_fn = getattr(reporting_mod, "build_audit_evidence_bundle", None)
    if not callable(bundle_fn):
        return JSONResponse(
            {
                "ok": False,
                "error_code": "EVIDENCE_BUNDLE_UNAVAILABLE",
                "error_message": (
                    "modules.reporting.build_audit_evidence_bundle is not available in this build."
                ),
            },
            status_code=501,
        )

    assert result.pre_profile is not None
    assert result.goodness_of_fit is not None
    assert result.savings is not None
    if result.baseline_model is None:
        return JSONResponse(
            {
                "ok": False,
                "error_code": "MISSING_BASELINE_ARTIFACT",
                "error_message": (
                    "Immutable audit evidence bundle export requires a serialized "
                    "baseline_model artifact. Pass 'dataset_id' or include 'baseline_model' "
                    "in 'run_result'."
                ),
            },
            status_code=400,
        )

    site_id = (
        result.pre_profile.normalized_series.site_id
        if result.pre_profile.normalized_series is not None
        else filename_stem
    )
    bundle_id = f"evb-{_safe_slug(filename_stem)}"
    eff_branding = branding if branding is not None else result.branding
    eff_nra = manual_nra_entries or result.manual_nra_entries

    raw_inputs: dict[str, bytes] = {
        "pre_profile.json": result.pre_profile.model_dump_json(indent=2).encode("utf-8"),
    }
    if result.post_profile is not None:
        raw_inputs["post_profile.json"] = result.post_profile.model_dump_json(indent=2).encode(
            "utf-8"
        )

    weather_payloads: dict[str, bytes] = {}
    if result.weather_series_pre is not None:
        weather_payloads["pre_weather.json"] = result.weather_series_pre.model_dump_json(
            indent=2
        ).encode("utf-8")
    if result.weather_series_post is not None:
        weather_payloads["post_weather.json"] = result.weather_series_post.model_dump_json(
            indent=2
        ).encode("utf-8")

    try:
        with tempfile.TemporaryDirectory(prefix="meter_audit_bundle_export_") as tmp_dir:
            tmp = Path(tmp_dir)
            report_payload = _build_report_payload(
                result=result,
                report_id=f"rpt-{_safe_slug(filename_stem)}",
                site_id=site_id,
                output_dir=tmp,
                locale=locale,
                branding=eff_branding,
                manual_nra_entries=eff_nra,
            )
            zip_path = tmp / f"{bundle_id}.zip"
            bundle_fn(
                output_zip_path=zip_path,
                bundle_id=bundle_id,
                site_id=site_id,
                raw_inputs=raw_inputs,
                weather_payloads=weather_payloads,
                baseline_artifact=result.baseline_model,
                goodness_of_fit=result.goodness_of_fit,
                savings=result.savings,
                report_payload=report_payload,
                locale=locale,
            )
            zip_bytes = zip_path.read_bytes()
    except GroundingVerificationError as exc:
        return JSONResponse(
            {
                "ok": False,
                "error_code": "GROUNDING_VERIFICATION_FAILED",
                "error_message": str(exc),
            },
            status_code=400,
        )
    except ValueError as exc:
        return JSONResponse(
            {
                "ok": False,
                "error_code": "EVIDENCE_BUNDLE_INVALID",
                "error_message": str(exc),
            },
            status_code=400,
        )
    except TypeError as exc:
        return JSONResponse(
            {
                "ok": False,
                "error_code": "EVIDENCE_BUNDLE_TYPE_ERROR",
                "error_message": str(exc),
            },
            status_code=500,
        )

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{bundle_id}.zip"',
        },
    )


def _render_retscreen_from_result(
    result: DemoRunResult,
    filename_stem: str,
    *,
    fmt: Literal["csv", "xlsx"] = "csv",
    locale: LocaleCode = "en",
    branding: ReportBrandingConfig | None = None,
    manual_nra_entries: tuple[ManualNraEntry, ...] = (),
) -> Response:
    if not _result_is_audit_ready(result):
        return _refusal_response(
            "RETScreen handoff export is disabled because baseline data is "
            "insufficient or not audit-ready.",
            status_code=403,
        )

    export_fn = getattr(reporting_mod, "export_retscreen_handoff", None)
    if not callable(export_fn):
        return JSONResponse(
            {
                "ok": False,
                "error_code": "RETSCREEN_EXPORT_UNAVAILABLE",
                "error_message": (
                    "modules.reporting.export_retscreen_handoff is not available in this build."
                ),
            },
            status_code=501,
        )

    assert result.pre_profile is not None
    site_id = (
        result.pre_profile.normalized_series.site_id
        if result.pre_profile.normalized_series is not None
        else filename_stem
    )
    safe_stem = _safe_slug(filename_stem)
    report_id = f"rpt-{safe_stem}"
    eff_branding = branding if branding is not None else result.branding
    eff_nra = manual_nra_entries or result.manual_nra_entries

    try:
        with tempfile.TemporaryDirectory(prefix="meter_audit_retscreen_export_") as tmp_dir:
            tmp = Path(tmp_dir)
            payload = _build_report_payload(
                result=result,
                report_id=report_id,
                site_id=site_id,
                output_dir=tmp,
                locale=locale,
                branding=eff_branding,
                manual_nra_entries=eff_nra,
            )
            out_path = tmp / f"{safe_stem}-retscreen.{fmt}"
            written = Path(export_fn(payload, out_path, fmt=fmt))
            content = written.read_bytes()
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

    media_type = (
        "text/csv; charset=utf-8"
        if fmt == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_stem}-retscreen.{fmt}"',
        },
    )


async def _resolve_export_request(
    request: Request,
    *,
    cache_root: Path,
) -> tuple[
    dict[str, Any] | None,
    DemoRunResult | None,
    str,
    LocaleCode,
    ReportBrandingConfig | None,
    tuple[ManualNraEntry, ...],
    Response | None,
]:
    try:
        body = await request.json()
    except ValueError:
        return (
            None,
            None,
            "",
            "en",
            None,
            (),
            JSONResponse(
                {"ok": False, "error_message": "Request body must be valid JSON."},
                status_code=400,
            ),
        )

    if not isinstance(body, dict):
        return (
            None,
            None,
            "",
            "en",
            None,
            (),
            JSONResponse(
                {"ok": False, "error_message": "Request body must be a JSON object."},
                status_code=400,
            ),
        )

    # Always fail closed first before parsing optional export metadata.
    if _body_is_explicitly_not_audit_ready(body):
        return (
            body,
            None,
            "",
            "en",
            None,
            (),
            _refusal_response(
                "Certified export is refused for non-audit-ready ExploratoryTrendPayload data.",
                status_code=403,
            ),
        )

    try:
        locale = _parse_locale(body.get("locale"))
        branding = _parse_branding(body.get("branding"))
        manual_nra_entries = _parse_manual_nra_entries(body.get("manual_nra_entries"))
        emission_basis = _parse_emission_basis(body.get("emission_factor_basis"))
    except (ValueError, ValidationError) as exc:
        return (
            body,
            None,
            "",
            "en",
            None,
            (),
            JSONResponse({"ok": False, "error_message": str(exc)}, status_code=400),
        )

    if body.get("dataset_id"):
        dataset_id = str(body["dataset_id"])
        preset = find_preset(dataset_id, cache_root)
        if preset is None:
            return (
                body,
                None,
                "",
                locale,
                branding,
                manual_nra_entries,
                JSONResponse(
                    {"ok": False, "error_message": f"Unknown dataset_id: {dataset_id!r}."},
                    status_code=404,
                ),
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
            tariff_template_id=str(body["tariff_template_id"])
            if body.get("tariff_template_id")
            else None,
            emission_region_code=str(body["emission_region_code"])
            if body.get("emission_region_code")
            else None,
            emission_factor_basis=emission_basis,
            manual_nra_entries=manual_nra_entries,
            locale=locale,
            branding=branding,
        )
        return body, result, dataset_id, locale, branding, manual_nra_entries, None

    if "run_result" in body and body["run_result"] is not None:
        try:
            result = DemoRunResult.model_validate(body["run_result"])
        except ValidationError as exc:
            return (
                body,
                None,
                "",
                locale,
                branding,
                manual_nra_entries,
                JSONResponse(
                    {"ok": False, "error_message": f"Invalid run_result payload: {exc}"},
                    status_code=400,
                ),
            )
        return body, result, result.label, locale, branding, manual_nra_entries, None

    return (
        body,
        None,
        "",
        locale,
        branding,
        manual_nra_entries,
        JSONResponse(
            {
                "ok": False,
                "error_message": "Provide either 'dataset_id' or 'run_result' to export.",
            },
            status_code=400,
        ),
    )


def create_demo_app(*, cache_root: Path = DEFAULT_CACHE_ROOT) -> Starlette:
    """Create the 1-page Starlette demo app bound strictly to MCP tools."""
    index_html = _INDEX_HTML_PATH.read_text(encoding="utf-8")

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(index_html)

    async def list_datasets(_: Request) -> JSONResponse:
        items = [json.loads(p.model_dump_json()) for p in discover_presets(cache_root)]
        return JSONResponse({"datasets": items})

    async def list_tariffs(_: Request) -> JSONResponse:
        templates = get_available_canadian_tariff_templates()
        regions = list(mv_engine.list_supported_emission_regions())
        return JSONResponse(
            {
                "canadian_tariff_templates": templates,
                "emission_regions": regions,
                "emission_bases": ["average", "marginal"],
            }
        )

    async def run_preset(request: Request) -> JSONResponse:
        body = await request.json()
        dataset_id = str(body.get("dataset_id", ""))
        preset = find_preset(dataset_id, cache_root)
        if preset is None:
            return JSONResponse(
                {"ok": False, "error_message": f"Unknown dataset_id: {dataset_id!r}."},
                status_code=404,
            )
        try:
            locale = _parse_locale(body.get("locale"))
            branding = _parse_branding(body.get("branding"))
            manual_nra_entries = _parse_manual_nra_entries(body.get("manual_nra_entries"))
            emission_basis = _parse_emission_basis(body.get("emission_factor_basis"))
            alignment_mode = _parse_alignment_mode(body.get("alignment_mode"))
        except (ValueError, ValidationError) as exc:
            return JSONResponse({"ok": False, "error_message": str(exc)}, status_code=400)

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
            tariff_template_id=str(body["tariff_template_id"])
            if body.get("tariff_template_id")
            else None,
            emission_region_code=str(body["emission_region_code"])
            if body.get("emission_region_code")
            else None,
            emission_factor_basis=emission_basis,
            manual_nra_entries=manual_nra_entries,
            locale=locale,
            branding=branding,
            alignment_mode=alignment_mode,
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
            fuel_type = _parse_fuel_mode(form.get("fuel_type"))
            location = _parse_location_from_form(form)
            model_type = ModelType(str(form.get("model_type", "caltrack_daily")))
            rate = _parse_optional_float(form.get("rate_per_kwh"))
            co2 = _parse_optional_float(form.get("co2_factor_kg_per_kwh"))
            tariff_template_id = str(form.get("tariff_template_id") or "").strip() or None
            emission_region_code = str(form.get("emission_region_code") or "").strip() or None
            emission_basis = _parse_emission_basis(form.get("emission_factor_basis"))
            baseline_peak_kw = _parse_optional_float(form.get("baseline_peak_kw"))
            reporting_peak_kw = _parse_optional_float(form.get("reporting_peak_kw"))
            baseline_peak_kva = _parse_optional_float(form.get("baseline_peak_kva"))
            reporting_peak_kva = _parse_optional_float(form.get("reporting_peak_kva"))
            locale = _parse_locale(form.get("locale"))
            branding = _parse_branding(form.get("branding_json") or form.get("branding"))
            manual_nra_entries = _parse_manual_nra_entries(form.get("manual_nra_entries"))
            alignment_mode = _parse_alignment_mode(form.get("alignment_mode"))
        except (ValueError, ValidationError) as exc:
            return JSONResponse({"ok": False, "error_message": str(exc)}, status_code=400)

        gas_pre_upload = form.get("gas_pre_file")
        gas_post_upload = form.get("gas_post_file")
        has_gas_pre = gas_pre_upload is not None and bool(getattr(gas_pre_upload, "filename", ""))
        has_gas_post = gas_post_upload is not None and bool(
            getattr(gas_post_upload, "filename", "")
        )
        if fuel_type == "dual_fuel" and not (has_gas_pre and has_gas_post):
            return JSONResponse(
                {
                    "ok": False,
                    "error_message": (
                        "Dual-fuel upload requires both gas_pre_file and gas_post_file."
                    ),
                },
                status_code=400,
            )

        with tempfile.TemporaryDirectory(prefix="meter_audit_upload_") as tmp_dir:
            tmp = Path(tmp_dir)
            try:
                pre_path, pre_name = await _save_safe_upload(pre_upload, tmp, "pre")
                post_path, post_name = await _save_safe_upload(post_upload, tmp, "post")
                gas_pre_path: Path | None = None
                gas_post_path: Path | None = None
                if has_gas_pre and has_gas_post:
                    gas_pre_path, _ = await _save_safe_upload(gas_pre_upload, tmp, "gas_pre")
                    gas_post_path, _ = await _save_safe_upload(gas_post_upload, tmp, "gas_post")
            except OverflowError as exc:
                return JSONResponse({"ok": False, "error_message": str(exc)}, status_code=413)
            except ValueError as exc:
                return JSONResponse({"ok": False, "error_message": str(exc)}, status_code=400)

            result = await run_mcp_workflow(
                label=f"Uploaded: {pre_name} → {post_name}",
                pre_csv=pre_path,
                post_csv=post_path,
                model_type=model_type,
                location=location,
                weather_mode="mcp_weather",
                rate_per_kwh=rate,
                co2_factor_kg_per_kwh=co2,
                fuel_type=fuel_type,
                companion_gas_pre_csv=gas_pre_path,
                companion_gas_post_csv=gas_post_path,
                tariff_template_id=tariff_template_id,
                emission_region_code=emission_region_code,
                emission_factor_basis=emission_basis,
                baseline_peak_kw=baseline_peak_kw,
                reporting_peak_kw=reporting_peak_kw,
                baseline_peak_kva=baseline_peak_kva,
                reporting_peak_kva=reporting_peak_kva,
                manual_nra_entries=manual_nra_entries,
                locale=locale,
                branding=branding,
                alignment_mode=alignment_mode,
            )
        return JSONResponse(json.loads(result.model_dump_json()))

    async def export_pdf(request: Request) -> Response:
        _, result, stem, locale, branding, nra_entries, err = await _resolve_export_request(
            request, cache_root=cache_root
        )
        if err is not None:
            return err
        assert result is not None
        return _render_pdf_from_result(
            result,
            stem,
            locale=locale,
            branding=branding,
            manual_nra_entries=nra_entries,
        )

    async def export_evidence_bundle(request: Request) -> Response:
        _, result, stem, locale, branding, nra_entries, err = await _resolve_export_request(
            request, cache_root=cache_root
        )
        if err is not None:
            return err
        assert result is not None
        return _render_evidence_bundle_from_result(
            result,
            stem,
            locale=locale,
            branding=branding,
            manual_nra_entries=nra_entries,
        )

    async def export_retscreen(request: Request) -> Response:
        body, result, stem, locale, branding, nra_entries, err = await _resolve_export_request(
            request, cache_root=cache_root
        )
        if err is not None:
            return err
        assert body is not None and result is not None
        raw_fmt = str(body.get("format", "csv")).strip().lower()
        if raw_fmt not in ("csv", "xlsx"):
            return JSONResponse(
                {"ok": False, "error_message": f"Unsupported RETScreen format: {raw_fmt!r}."},
                status_code=400,
            )
        return _render_retscreen_from_result(
            result,
            stem,
            fmt=cast(Literal["csv", "xlsx"], raw_fmt),
            locale=locale,
            branding=branding,
            manual_nra_entries=nra_entries,
        )

    return Starlette(
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/api/datasets", list_datasets, methods=["GET"]),
            Route("/api/tariffs", list_tariffs, methods=["GET"]),
            Route("/api/run/preset", run_preset, methods=["POST"]),
            Route("/api/run/upload", run_upload, methods=["POST"]),
            Route("/api/export/pdf", export_pdf, methods=["POST"]),
            Route("/api/export/evidence-bundle", export_evidence_bundle, methods=["POST"]),
            Route("/api/export/retscreen", export_retscreen, methods=["POST"]),
        ]
    )
