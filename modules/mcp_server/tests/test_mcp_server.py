"""Offline in-memory tests for the thin meter-audit V2 MCP server adapter."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas as pdf_canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    SimpleDocTemplate,
    Table,
    TableStyle,
)

import modules.ingestion.pdf_extractor as pdf_extractor_mod
from contracts import (
    CalculateSavingsOutput,
    DetectNreOutput,
    EnergyUnit,
    EvaluateFitOutput,
    ExploratoryTrendPayload,
    FetchWeatherOutput,
    FitBaselineOutput,
    FuelType,
    Granularity,
    IngestRawDocumentOutput,
    MeterPoint,
    MeterSeries,
    ProfileMeterFileOutput,
    TariffSchedule,
    ToolStatus,
    TouPeriodRate,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.ingestion.ocr_engine import get_default_offline_ocr_engine
from modules.mcp_server import create_mcp_server

EXPECTED_TOOLS = {
    "ingest_raw_document",
    "profile_meter_file",
    "fetch_weather",
    "fetch_tmy_weather",
    "fit_baseline",
    "evaluate_fit",
    "calculate_savings",
    "detect_nre",
    "build_exploratory_trend",
    "compare_retrofit_periods",
    "calculate_dual_fuel_savings",
    "list_tariff_templates",
    "export_retscreen_handoff",
    "build_audit_evidence_bundle",
    "export_audit_bundle",
    "verify_audit_bundle",
    "open_review_board",
    "paginate_meter_rows",
    "save_pre_audit_flag",
    "list_pre_audit_flags",
    "delete_pre_audit_flag",
    "record_static_factor_checklist",
    "export_review_artifact",
}


def _make_daily_pair(
    start: date,
    days: int,
    *,
    site_id: str,
    savings_offset: float = 0.0,
    step_day: int | None = None,
    step_delta: float = 0.0,
) -> tuple[MeterSeries, WeatherSeries]:
    meter_points: list[MeterPoint] = []
    weather_points: list[WeatherPoint] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0)
        hdd = max(0.0, 18.3 - temp_c)
        cdd = max(0.0, temp_c - 18.3)
        usage = max(5.0, 100.0 + 4.0 * hdd + 2.5 * cdd - savings_offset)
        if step_day is not None and offset >= step_day:
            usage = max(5.0, usage + step_delta)
        meter_points.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
        weather_points.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))

    end_date = start + timedelta(days=days)
    meter = MeterSeries(
        series_id=f"series-{site_id}-{start.isoformat()}",
        site_id=site_id,
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(meter_points),
    )
    weather = WeatherSeries(
        weather_series_id=f"weather-{site_id}-{start.isoformat()}",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="FIXTURE-STATION",
            latitude=43.0392,
            longitude=-76.1351,
            attribution="Test fixture derived series (unit test only)",
        ),
        start_date=start,
        end_date=end_date,
        points=tuple(weather_points),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def test_registers_exact_eight_v2_tools_with_schemas(tmp_path: Path) -> None:
    server = create_mcp_server(artifact_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            assert names == EXPECTED_TOOLS
            for tool in listed.tools:
                assert tool.input_schema is not None
                assert tool.output_schema is not None

    asyncio.run(_run())


def test_profile_meter_file_tool_round_trip(tmp_path: Path) -> None:
    csv_path = tmp_path / "daily_meter.csv"
    lines = ["date,kwh"]
    start = date(2023, 1, 1)
    for i in range(370):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{120.0 + (i % 7)}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> ProfileMeterFileOutput:
        async with Client(server) as client:
            res = await client.call_tool("profile_meter_file", {"file_path": str(csv_path)})
            assert res.structured_content is not None
            return ProfileMeterFileOutput.model_validate(res.structured_content)

    output = asyncio.run(_run())
    assert output.status == ToolStatus.OK
    assert output.profile is not None
    assert output.profile.granularity == Granularity.DAILY
    assert output.profile.sufficiency.passed is True


def test_profile_meter_file_pdf_bill_via_mcp(tmp_path: Path) -> None:
    pdf_path = tmp_path / "utility_bill.pdf"
    rows = [["Period Start", "Period End", "Usage (kWh)"]]
    for month in range(1, 13):
        next_y = 2024 if month == 12 else 2023
        next_m = 1 if month == 12 else month + 1
        rows.append([f"2023-{month:02d}-01", f"{next_y}-{next_m:02d}-01", str(1200 + month * 25)])

    doc = SimpleDocTemplate(str(pdf_path), pagesize=letter)
    tbl = Table(rows)
    tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    doc.build([tbl])

    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> ProfileMeterFileOutput:
        async with Client(server) as client:
            res = await client.call_tool("profile_meter_file", {"file_path": str(pdf_path)})
            assert res.structured_content is not None
            return ProfileMeterFileOutput.model_validate(res.structured_content)

    output = asyncio.run(_run())
    assert output.status == ToolStatus.OK, output.error_message
    assert output.profile is not None
    assert output.profile.granularity == Granularity.MONTHLY
    assert output.profile.total_intervals == 12


def test_validation_errors_return_structured_envelopes(tmp_path: Path) -> None:
    server = create_mcp_server(artifact_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            weather_res = await client.call_tool(
                "fetch_weather",
                {
                    "location": {"latitude": 43.0, "longitude": -76.0},
                    "start_date": "2024-06-01",
                    "end_date": "2024-05-01",
                    "granularity": "daily",
                },
            )
            weather_out = FetchWeatherOutput.model_validate(weather_res.structured_content)
            assert weather_out.status == ToolStatus.VALIDATION_ERROR
            assert weather_out.error_message is not None

            tmy_res = await client.call_tool("fetch_tmy_weather", {})
            tmy_out = FetchWeatherOutput.model_validate(tmy_res.structured_content)
            assert tmy_out.status == ToolStatus.VALIDATION_ERROR
            assert tmy_out.error_message is not None

            eval_res = await client.call_tool(
                "evaluate_fit",
                {"baseline_model_id": "../escape"},
            )
            eval_out = EvaluateFitOutput.model_validate(eval_res.structured_content)
            assert eval_out.status in {ToolStatus.VALIDATION_ERROR, ToolStatus.ERROR}
            assert eval_out.error_message is not None

    asyncio.run(_run())


def test_fit_evaluate_savings_v2_tariff_co2_and_detect_nre(tmp_path: Path) -> None:
    pre_meter, pre_weather = _make_daily_pair(date(2023, 1, 1), 365, site_id="unit-test-site")
    post_meter, post_weather = _make_daily_pair(
        date(2024, 1, 1),
        365,
        site_id="unit-test-site",
        savings_offset=20.0,
        step_day=180,
        step_delta=60.0,
    )
    tariff = TariffSchedule(
        tariff_id="tou-test-1",
        name="Test TOU + Demand",
        currency="USD",
        fixed_monthly_charge=25.0,
        flat_demand_rate_per_kw=12.0,
        tou_periods=(
            TouPeriodRate(
                period_name="on_peak",
                rate_per_kwh=0.25,
                energy_share_weight=0.4,
            ),
            TouPeriodRate(
                period_name="off_peak",
                rate_per_kwh=0.10,
                energy_share_weight=0.6,
            ),
        ),
    )
    artifact_dir = tmp_path / "artifacts"
    server = create_mcp_server(artifact_dir=artifact_dir)

    async def _run() -> tuple[
        FitBaselineOutput,
        EvaluateFitOutput,
        CalculateSavingsOutput,
        DetectNreOutput,
    ]:
        async with Client(server) as client:
            fit_res = await client.call_tool(
                "fit_baseline",
                {
                    "meter_series": json.loads(pre_meter.model_dump_json()),
                    "weather_series": json.loads(pre_weather.model_dump_json()),
                    "baseline_start": "2023-01-01",
                    "baseline_end": "2023-12-31",
                    "model_type": "caltrack_daily",
                },
            )
            fit_out = FitBaselineOutput.model_validate(fit_res.structured_content)
            assert fit_out.status == ToolStatus.OK
            assert fit_out.baseline_model is not None

            model_id = fit_out.baseline_model.baseline_model_id
            assert (artifact_dir / f"{model_id}.json").exists()

            eval_res = await client.call_tool(
                "evaluate_fit",
                {"baseline_model_id": model_id},
            )
            eval_out = EvaluateFitOutput.model_validate(eval_res.structured_content)

            sav_res = await client.call_tool(
                "calculate_savings",
                {
                    "baseline_model_id": model_id,
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                    "tariff_schedule": json.loads(tariff.model_dump_json()),
                    "emission_region_code": "NYUP",
                    "baseline_peak_kw": 50.0,
                    "reporting_peak_kw": 42.0,
                },
            )
            sav_out = CalculateSavingsOutput.model_validate(sav_res.structured_content)

            nre_res = await client.call_tool(
                "detect_nre",
                {
                    "baseline_model_id": model_id,
                    "post_meter_series": json.loads(post_meter.model_dump_json()),
                    "post_weather_series": json.loads(post_weather.model_dump_json()),
                },
            )
            nre_out = DetectNreOutput.model_validate(nre_res.structured_content)
            return fit_out, eval_out, sav_out, nre_out

    fit_out, eval_out, sav_out, nre_out = asyncio.run(_run())
    assert eval_out.status == ToolStatus.OK
    assert eval_out.fit_result is not None
    assert eval_out.fit_result.passes_ashrae_g14 is True

    assert sav_out.status == ToolStatus.OK
    assert sav_out.savings is not None
    assert sav_out.savings.cost_saved is not None
    assert sav_out.savings.demand_cost_saved is not None
    assert sav_out.savings.emission_factor_metadata is not None
    assert sav_out.savings.emission_factor_metadata.region_code == "NYUP"

    assert nre_out.status == ToolStatus.OK
    assert nre_out.nre_result is not None
    assert nre_out.nre_result.nre_detected is True
    assert len(nre_out.nre_result.change_points) >= 1


def test_build_exploratory_trend_via_mcp_fails_closed(tmp_path: Path) -> None:
    # Write a partial (~200 day) daily CSV so sufficiency fails.
    csv_path = tmp_path / "partial_meter.csv"
    lines = ["date,kwh"]
    start = date(2023, 1, 1)
    for i in range(200):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{100.0 + (i % 5)}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    server = create_mcp_server(artifact_dir=tmp_path / "models")

    async def _run() -> ExploratoryTrendPayload:
        async with Client(server) as client:
            prof_res = await client.call_tool("profile_meter_file", {"file_path": str(csv_path)})
            prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)
            assert prof_out.profile is not None
            assert prof_out.profile.sufficiency.passed is False

            exp_res = await client.call_tool(
                "build_exploratory_trend",
                {
                    "payload_id": "exp-partial-test",
                    "site_id": "partial-site",
                    "meter_profile": json.loads(prof_out.profile.model_dump_json()),
                },
            )
            assert exp_res.structured_content is not None
            return ExploratoryTrendPayload.model_validate(exp_res.structured_content)

    payload = asyncio.run(_run())
    assert payload.audit_status == "NOT_AUDIT_READY"
    assert payload.warning_banner == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"
    assert payload.export_certified_report_allowed is False
    for forbidden in ("avoided_kwh", "counterfactual_kwh", "savings_pct", "cost_saved"):
        assert forbidden not in payload.model_dump()


def _write_scanned_bill_pdf(pdf_path: Path) -> Path:
    """Create a real image-only scanned PDF with 12 monthly utility bill rows (0 embedded chars)."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(img)
    font_candidates = [
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    font_file = next((p for p in font_candidates if Path(p).is_file()), None)
    font_hdr = ImageFont.truetype(font_file, 34) if font_file else ImageFont.load_default()
    font_body = ImageFont.truetype(font_file, 26) if font_file else ImageFont.load_default()

    draw.text((80, 60), "Hydro-Quebec  |  Facture commerciale", fill="black", font=font_hdr)
    draw.text(
        (80, 120),
        "Periode de facturation   |   Consommation (kWh)",
        fill="black",
        font=font_body,
    )
    y = 190
    for month in range(1, 13):
        next_y = 2025 if month == 12 else 2024
        next_m = 1 if month == 12 else month + 1
        line = f"2024-{month:02d}-01 to {next_y}-{next_m:02d}-01    {1200 + month * 25} kWh"
        draw.text((80, y), line, fill="black", font=font_body)
        y += 65

    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_buf.seek(0)

    c = pdf_canvas.Canvas(str(pdf_path), pagesize=letter)
    w, h = letter
    c.drawImage(ImageReader(img_buf), 0, 0, width=w, height=h)
    c.showPage()
    c.save()
    return pdf_path


def test_ingest_raw_document_happy_path_immutable_raw_and_cache_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    raw_pdf = _write_scanned_bill_pdf(
        workspace / "raw" / "Acme_Corp_Acct987654321_scan.pdf"
    )
    raw_sha_before = hashlib.sha256(raw_pdf.read_bytes()).hexdigest()

    real_engine = get_default_offline_ocr_engine()
    ocr_calls = 0

    class _CountingOcrSpy:
        @property
        def engine_name(self) -> str:
            return real_engine.engine_name

        @property
        def model_bundle_sha256(self) -> str:
            return real_engine.model_bundle_sha256

        def ocr_image(self, image: Any) -> Any:
            nonlocal ocr_calls
            ocr_calls += 1
            return real_engine.ocr_image(image)

    spy = _CountingOcrSpy()
    monkeypatch.setattr(pdf_extractor_mod, "get_default_offline_ocr_engine", lambda: spy)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> tuple[
        IngestRawDocumentOutput,
        ProfileMeterFileOutput,
        IngestRawDocumentOutput,
    ]:
        async with Client(server) as client:
            first_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            first_out = IngestRawDocumentOutput.model_validate(first_res.structured_content)

            prof_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)

            second_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            second_out = IngestRawDocumentOutput.model_validate(second_res.structured_content)
            return first_out, prof_out, second_out

    first_out, prof_out, second_out = asyncio.run(_run())

    assert first_out.status == ToolStatus.OK, first_out.error_message
    assert first_out.cache_hit is False
    assert first_out.cleaned_file_path is not None
    assert first_out.cleaned_file_path.startswith("cleaned/")
    assert "Acme_Corp" not in first_out.cleaned_file_path
    assert "987654321" not in first_out.cleaned_file_path
    assert first_out.manifest_rel_path == "logs/ingestion_manifest.json"
    assert first_out.source_sha256 == raw_sha_before
    assert (workspace / first_out.cleaned_file_path).is_file()
    assert (workspace / "logs" / "ingestion_manifest.json").is_file()

    # /raw/ file remains strictly immutable (byte-identical SHA-256).
    assert hashlib.sha256(raw_pdf.read_bytes()).hexdigest() == raw_sha_before

    # Returned tool output uses scrubbed/workspace-relative paths (no raw PII leakage).
    first_json = first_out.model_dump_json()
    assert "Acme_Corp" not in first_json
    assert "987654321" not in first_json

    # Shared SHA-256 manifest cache: profile_meter_file + second ingest_raw_document
    # reuse /cleaned/ without invoking CPU OCR a second time.
    assert prof_out.status == ToolStatus.OK, prof_out.error_message
    assert prof_out.profile is not None
    assert prof_out.profile.ingestion_provenance is not None
    assert prof_out.profile.ingestion_provenance.cache_hit is True
    assert second_out.status == ToolStatus.OK, second_out.error_message
    assert second_out.cache_hit is True
    assert second_out.cleaned_file_path == first_out.cleaned_file_path
    assert ocr_calls == 1


def test_ingest_raw_document_security_containment_and_unset_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "raw").mkdir(parents=True)
    outside = tmp_path / "outside.csv"
    outside.write_text("date,kwh\n2024-01-01,100.0\n", encoding="utf-8")

    # 1. Unset workspace_dir fails closed.
    server_no_ws = create_mcp_server(artifact_dir=tmp_path / "models")

    # 2. Configured workspace_dir blocks traversal & outside absolute paths.
    server_ws = create_mcp_server(workspace_dir=workspace)

    # 3. Remote mode blocks host file_path.
    server_remote = create_mcp_server(workspace_dir=workspace, remote_mode=True)

    async def _run() -> None:
        async with Client(server_no_ws) as client:
            res = await client.call_tool("ingest_raw_document", {"file_path": str(outside)})
            out = IngestRawDocumentOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.error_message is not None
            assert "workspace_dir" in out.error_message

        async with Client(server_ws) as client:
            for bad_path in ("../outside.csv", str(outside), "raw/../../outside.csv"):
                res = await client.call_tool("ingest_raw_document", {"file_path": bad_path})
                out = IngestRawDocumentOutput.model_validate(res.structured_content)
                assert out.status == ToolStatus.VALIDATION_ERROR
                assert out.error_message is not None
                assert out.cleaned_file_path is None

        async with Client(server_remote) as client:
            res = await client.call_tool("ingest_raw_document", {"file_path": "raw/any.csv"})
            out = IngestRawDocumentOutput.model_validate(res.structured_content)
            assert out.status == ToolStatus.VALIDATION_ERROR
            assert out.error_message is not None

    asyncio.run(_run())
