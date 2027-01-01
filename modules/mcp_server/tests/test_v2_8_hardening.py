"""Gate 2.8 tests for <100 KB MCP view tools, app-only /exports/, PII scrubbing, and weather."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

import modules.mcp_server.server as mcp_server_mod
from contracts import (
    AshraeG14Thresholds,
    CompareRetrofitPeriodsOutput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    ExportReviewArtifactOutput,
    FetchWeatherOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    MonthlyComparisonRow,
    PaginateMeterRowsOutput,
    ProfileMeterFileOutput,
    SavingsResult,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from contracts.reporting import GroundedMetricClaim
from deploy.mcpb.build_mcpb import MANIFEST_PATH, validate_mcpb_manifest
from modules.mcp_app import HARD_SEP1865_LIMIT_BYTES, MAX_INITIAL_PAYLOAD_BYTES
from modules.mcp_server import create_mcp_server
from modules.mcp_server.app_tools import MAX_PAGINATED_PAYLOAD_BYTES


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_daily_pair(
    start: date,
    days: int,
    *,
    site_id: str,
    savings_offset: float = 0.0,
) -> tuple[MeterSeries, WeatherSeries]:
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    for i in range(days):
        day = start + timedelta(days=i)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0)
        usage = max(5.0, 100.0 + 4.0 * max(0.0, 18.0 - temp_c) - savings_offset)
        m_pts.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
        w_pts.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))
    return (
        MeterSeries(
            series_id=f"s-{site_id}-{start.isoformat()}",
            site_id=site_id,
            fuel_type=FuelType.ELECTRICITY,
            granularity=Granularity.DAILY,
            unit=EnergyUnit.KWH,
            source_timezone="UTC",
            points=tuple(m_pts),
        ),
        WeatherSeries(
            weather_series_id=f"w-{site_id}-{start.isoformat()}",
            granularity=Granularity.DAILY,
            station=WeatherStationMetadata(
                provider="eccc_geomet",
                station_id="6158355",
                station_name="TORONTO CITY",
                latitude=43.6667,
                longitude=-79.4,
                distance_km=2.1,
                source_tier="ground_station",
                attribution="ECCC MSC GeoMet test fixture",
            ),
            start_date=start,
            end_date=start + timedelta(days=days),
            coverage_pct=100.0,
            station_id="6158355",
            station_name="TORONTO CITY",
            latitude=43.6667,
            longitude=-79.4,
            distance_km=2.1,
            source_tier="ground_station",
            points=tuple(w_pts),
            missing_temperature_count=0,
            missing_temperature_pct=0.0,
        ),
    )


def _make_hourly_series_pair(
    start: date,
    days: int,
    *,
    site_id: str,
    savings_offset: float = 0.0,
) -> tuple[MeterSeries, WeatherSeries]:
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    start_dt = datetime(start.year, start.month, start.day, tzinfo=UTC)
    for h in range(days * 24):
        ts = start_dt + timedelta(hours=h)
        temp_c = 12.0 - 15.0 * math.cos(2.0 * math.pi * h / (365.0 * 24.0))
        usage = max(1.0, 10.0 + 0.4 * max(0.0, 18.0 - temp_c) - savings_offset)
        m_pts.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
        w_pts.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))
    return (
        MeterSeries(
            series_id=f"hr-{site_id}-{start.isoformat()}",
            site_id=site_id,
            fuel_type=FuelType.ELECTRICITY,
            granularity=Granularity.HOURLY,
            unit=EnergyUnit.KWH,
            source_timezone="UTC",
            points=tuple(m_pts),
        ),
        WeatherSeries(
            weather_series_id=f"hw-{site_id}-{start.isoformat()}",
            granularity=Granularity.HOURLY,
            station=WeatherStationMetadata(
                provider="eccc_geomet",
                station_id="6158355",
                station_name="TORONTO CITY",
                latitude=43.6667,
                longitude=-79.4,
                distance_km=2.1,
                source_tier="ground_station",
                attribution="ECCC MSC GeoMet test fixture",
            ),
            start_date=start,
            end_date=start + timedelta(days=days),
            coverage_pct=100.0,
            station_id="6158355",
            station_name="TORONTO CITY",
            latitude=43.6667,
            longitude=-79.4,
            distance_km=2.1,
            source_tier="ground_station",
            points=tuple(w_pts),
            missing_temperature_count=0,
            missing_temperature_pct=0.0,
        ),
    )


def _make_verified_report(
    site_id: str = "SITE-V28", *, passed: bool = True
) -> ExecutiveReportPayload:
    profile = MeterProfile(
        file_path="raw/SITE-V28.csv",
        detected_columns=("date", "kwh"),
        mapped_timestamp_column="date",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2023, 1, 1),
        date_end=date(2023, 12, 31),
        total_intervals=365,
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS if passed else DataSufficiencyStatus.FAIL,
            passed=passed,
            min_required_days=329,
            observed_days=365 if passed else 120,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=() if passed else ("Insufficient baseline span.",),
        ),
    )
    gof = GoodnessOfFitResult(
        baseline_model_id="mdl-v28-001",
        granularity=Granularity.DAILY,
        cv_rmse=9.5,
        nmbe=0.1,
        r_squared=0.92,
        n_observations=365,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        passes_ashrae_g14=True,
    )
    savings = SavingsResult(
        baseline_model_id="mdl-v28-001",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 1, 31),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=1000.0,
        actual_kwh=800.0,
        avoided_kwh=200.0,
        savings_pct=20.0,
        uncertainty_pct=3.0,
        statistically_significant=True,
        rate_per_kwh=0.15,
        co2_factor_kg_per_kwh=0.40,
        cost_saved=30.0,
        currency="CAD",
        co2_saved_kg=80.0,
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 1, 31),
                counterfactual_kwh=1000.0,
                actual_kwh=800.0,
                avoided_kwh=200.0,
                avg_temperature_c=-2.0,
            ),
        ),
    )
    return ExecutiveReportPayload(
        report_id="rpt-v28-001",
        site_id=site_id,
        generated_at=datetime(2024, 2, 1, tzinfo=UTC),
        meter_profile=profile,
        goodness_of_fit=gof,
        savings=savings,
        markdown_report="# Summary\n\nAvoided 200.00 kWh (20.00%).",
        html_report="<h1>Summary</h1><p>Avoided 200.00 kWh (20.00%).</p>",
        grounded_claims=(
            GroundedMetricClaim(
                claim_id="c1",
                source_tool="calculate_savings",
                source_field="avoided_kwh",
                expected_value=200.0,
                rendered_text="200.00 kWh",
                verified=True,
            ),
        ),
        grounding_passed=True,
    )


def test_manifest_version_is_2_8_0_and_app_only_export_registered(tmp_path: Path) -> None:
    manifest = validate_mcpb_manifest(MANIFEST_PATH)
    assert manifest["version"] == "2.8.3"
    assert len(manifest["tools"]) == 23

    server = create_mcp_server(workspace_dir=tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            listed = await client.list_tools()
            by_name = {t.name: t for t in listed.tools}
            assert "export_review_artifact" in by_name
            meta = by_name["export_review_artifact"].meta
            assert meta is not None
            assert meta["ui"]["visibility"] == ["app"]

    asyncio.run(_run())


def test_export_review_artifact_writes_only_exports_and_fails_closed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    server = create_mcp_server(workspace_dir=workspace)
    report = _make_verified_report(passed=True)
    bad_report = _make_verified_report(passed=False)

    async def _run() -> None:
        async with Client(server) as client:
            # CSV write to exports/
            csv_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "handoff-csv",
                    "site_id": "SITE-V28",
                    "artifact_format": "CSV",
                    "report_payload": json.loads(report.model_dump_json()),
                },
            )
            csv_out = ExportReviewArtifactOutput.model_validate(csv_res.structured_content)
            assert csv_out.status == ToolStatus.OK, csv_out.error_message
            assert csv_out.output_path == "exports/SITE-V28_handoff-csv.csv"
            assert csv_out.sha256 is not None
            assert csv_out.size_bytes is not None and csv_out.size_bytes > 0
            assert (workspace / csv_out.output_path).is_file()
            assert _sha256_file(workspace / csv_out.output_path) == csv_out.sha256

            # XLSX write to exports/
            xlsx_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "handoff-xlsx",
                    "site_id": "SITE-V28",
                    "artifact_format": "XLSX",
                    "report_payload": json.loads(report.model_dump_json()),
                },
            )
            xlsx_out = ExportReviewArtifactOutput.model_validate(xlsx_res.structured_content)
            assert xlsx_out.status == ToolStatus.OK, xlsx_out.error_message
            assert xlsx_out.output_path == "exports/SITE-V28_handoff-xlsx.xlsx"
            assert (workspace / xlsx_out.output_path).is_file()

            # PDF write to exports/
            pdf_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "exec-pdf",
                    "site_id": "SITE-V28",
                    "artifact_format": "PDF",
                    "report_payload": json.loads(report.model_dump_json()),
                },
            )
            pdf_out = ExportReviewArtifactOutput.model_validate(pdf_res.structured_content)
            assert pdf_out.status == ToolStatus.OK, pdf_out.error_message
            assert pdf_out.output_path == "exports/SITE-V28_exec-pdf.pdf"
            assert (workspace / pdf_out.output_path).is_file()

            # Path traversal rejected.
            trav_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "../escape",
                    "site_id": "SITE-V28",
                    "artifact_format": "CSV",
                    "report_payload": json.loads(report.model_dump_json()),
                },
            )
            trav_out = ExportReviewArtifactOutput.model_validate(trav_res.structured_content)
            assert trav_out.status == ToolStatus.VALIDATION_ERROR
            assert trav_out.output_path is None

            # Exploratory / insufficient report fails closed with INSUFFICIENT_DATA.
            exp_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "blocked-exp",
                    "site_id": "SITE-V28",
                    "artifact_format": "PDF",
                    "report_payload": json.loads(bad_report.model_dump_json()),
                },
            )
            exp_out = ExportReviewArtifactOutput.model_validate(exp_res.structured_content)
            assert exp_out.status == ToolStatus.INSUFFICIENT_DATA
            assert exp_out.output_path is None
            assert not (workspace / "exports" / "SITE-V28_blocked-exp.pdf").exists()

    asyncio.run(_run())


def test_paginate_meter_rows_scrubs_pii_and_stays_under_100kb(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    raw_csv = workspace / "raw" / "bills_pii.csv"
    raw_csv.parent.mkdir(parents=True)
    lines = ["id,date,kwh,note"]
    start = date(2024, 1, 1)
    for i in range(40):
        day = start + timedelta(days=i)
        lines.append(
            f"Account #987654321-{i},{day.isoformat()},{120.0 + i},"
            f"Customer: Acme Building Corp. | Account: 987654321 | Meter S/N: MTR-884421 | "
            f"Address: 123 Main Street Montreal QC H3B 2Y5 | billing@acme-corp.example"
        )
    raw_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    raw_sha = _sha256_file(raw_csv)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> PaginateMeterRowsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/bills_pii.csv", "offset": 0, "limit": 40},
            )
            return PaginateMeterRowsOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.status == ToolStatus.OK
    serialized = out.model_dump_json()
    assert len(serialized.encode("utf-8")) < MAX_PAGINATED_PAYLOAD_BYTES
    assert len(serialized.encode("utf-8")) < HARD_SEP1865_LIMIT_BYTES

    for forbidden in (
        "Acme Building Corp.",
        "987654321",
        "MTR-884421",
        "123 Main Street",
        "CUST_001",
        "ACCT_001",
        "METER_001",
        "ADDR_001",
    ):
        assert forbidden not in serialized
    assert _sha256_file(raw_csv) == raw_sha
    assert not (workspace / "logs" / "pii_token_map.json").exists()


def test_profile_and_compare_scrub_pii_and_write_local_token_map(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)
    pre_csv = raw_dir / "Acme_Corp_123_Main_St_Acct987654321_pre.csv"
    lines = ["date,Acct 987654321 kWh"]
    start = date(2023, 1, 1)
    for i in range(180):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{100.0 + (i % 7)}")
    pre_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    raw_sha = _sha256_file(pre_csv)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> ProfileMeterFileOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "profile_meter_file",
                {"file_path": f"raw/{pre_csv.name}"},
            )
            return ProfileMeterFileOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert out.profile is not None
    serialized = out.model_dump_json()
    for forbidden in ("987654321", "Acme_Corp", "123_Main_St", "CUST_001", "ACCT_001", "ADDR_001"):
        assert forbidden not in serialized
    assert _sha256_file(pre_csv) == raw_sha
    token_map = workspace / "logs" / "pii_token_map.json"
    assert not token_map.exists()
    assert out.profile.pii_redaction is not None
    assert out.profile.pii_redaction.redaction_applied is True
    assert out.profile.pii_redaction.token_map_rel_path is None


def test_24mo_hourly_compare_and_exploratory_tools_stay_under_100kb(tmp_path: Path) -> None:
    pre_m, pre_w = _make_hourly_series_pair(date(2023, 1, 1), 365, site_id="HR-SITE")
    post_m, post_w = _make_hourly_series_pair(
        date(2024, 1, 1), 365, site_id="HR-SITE", savings_offset=1.5
    )
    server = create_mcp_server(workspace_dir=tmp_path)

    async def _run_compare() -> CompareRetrofitPeriodsOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_m.model_dump_json()),
                    "post_meter_series": json.loads(post_m.model_dump_json()),
                    "pre_weather_series": json.loads(pre_w.model_dump_json()),
                    "post_weather_series": json.loads(post_w.model_dump_json()),
                    "site_id": "HR-SITE",
                },
            )
            return CompareRetrofitPeriodsOutput.model_validate(res.structured_content)

    cmp_out = asyncio.run(_run_compare())
    cmp_bytes = len(cmp_out.model_dump_json().encode("utf-8"))
    assert cmp_bytes < MAX_INITIAL_PAYLOAD_BYTES
    assert cmp_bytes < HARD_SEP1865_LIMIT_BYTES
    assert cmp_out.status == ToolStatus.OK
    assert cmp_out.audit_ready is True
    assert cmp_out.audit_comparison is not None
    assert cmp_out.audit_comparison.baseline_profile.normalized_series is None

    # Partial hourly exploratory trend tool response must also stay < 100 KB.
    short_m, short_w = _make_hourly_series_pair(date(2023, 1, 1), 180, site_id="HR-EXP")
    short_prof = MeterProfile(
        file_path="raw/hr_exp.csv",
        detected_columns=("timestamp", "kwh"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.HOURLY,
        date_start=date(2023, 1, 1),
        date_end=date(2023, 6, 30),
        total_intervals=len(short_m.points),
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=365,
            observed_days=180,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=("Insufficient hourly span.",),
        ),
        normalized_series=short_m,
    )

    async def _run_exp() -> ExploratoryTrendPayload:
        async with Client(server) as client:
            res = await client.call_tool(
                "build_exploratory_trend",
                {
                    "payload_id": "exp-hr-001",
                    "site_id": "HR-EXP",
                    "meter_profile": json.loads(short_prof.model_dump_json()),
                    "weather_series": json.loads(short_w.model_dump_json()),
                },
            )
            return ExploratoryTrendPayload.model_validate(res.structured_content)

    exp_out = asyncio.run(_run_exp())
    exp_bytes = len(exp_out.model_dump_json().encode("utf-8"))
    assert exp_bytes < MAX_INITIAL_PAYLOAD_BYTES
    assert exp_bytes < HARD_SEP1865_LIMIT_BYTES
    assert exp_out.meter_profile.normalized_series is None


def test_fetch_weather_forwards_program_profile_and_provenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def _fake_fetch(
        request: Any,
        *,
        program_profile: str | None = None,
        enable_station_matching: bool = True,
    ) -> FetchWeatherOutput:
        captured["request_program_profile"] = request.program_profile
        captured["kw_program_profile"] = program_profile
        captured["enable_station_matching"] = enable_station_matching
        _, w = _make_daily_pair(date(2023, 1, 1), 3, site_id="W-TEST")
        warn = "Satellite fallback used; IESO EPP mandates ground station data."
        w2 = w.model_copy(
            update={
                "source_tier": "satellite_fallback",
                "compliance_warning": warn,
                "station": w.station.model_copy(
                    update={
                        "provider": "nasa_power",
                        "source_tier": "satellite_fallback",
                        "compliance_warning": warn,
                    }
                ),
            }
        )
        return FetchWeatherOutput(status=ToolStatus.OK, weather_series=w2)

    monkeypatch.setattr(mcp_server_mod, "weather_fetch_weather", _fake_fetch)
    server = create_mcp_server(workspace_dir=tmp_path)

    async def _run() -> FetchWeatherOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "fetch_weather",
                {
                    "location": {"latitude": 43.6532, "longitude": -79.3832, "country_code": "CA"},
                    "start_date": "2023-01-01",
                    "end_date": "2023-01-04",
                    "granularity": "daily",
                    "program_profile": "ieso_epp_v1_2_2",
                },
            )
            return FetchWeatherOutput.model_validate(res.structured_content)

    out = asyncio.run(_run())
    assert captured["request_program_profile"] == "ieso_epp_v1_2_2"
    assert captured["kw_program_profile"] == "ieso_epp_v1_2_2"
    assert captured["enable_station_matching"] is True
    assert out.weather_series is not None
    assert out.weather_series.source_tier == "satellite_fallback"
    assert out.weather_series.compliance_warning is not None
    assert "IESO EPP" in out.weather_series.compliance_warning
