"""Comprehensive security, sandboxing, SSRF, and Streamable HTTP tests for MCP V2.1."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from contracts import (
    AshraeG14Thresholds,
    AuditEvidenceFileHash,
    AuditEvidenceManifest,
    BaselineModelArtifact,
    BuildAuditEvidenceBundleOutput,
    CalculateDualFuelSavingsOutput,
    CalculateSavingsOutput,
    CompareRetrofitPeriodsOutput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    DetectNreOutput,
    DualFuelAccountResult,
    EnergyUnit,
    EvaluateFitOutput,
    ExecutiveReportPayload,
    ExportRetscreenHandoffOutput,
    FetchWeatherOutput,
    FuelType,
    GoodnessOfFitResult,
    Granularity,
    GroundedMetricClaim,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    ModelType,
    MonthlyComparisonRow,
    ProfileMeterFileOutput,
    SavingsResult,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mcp_server import (
    DEFAULT_ALLOWED_EGRESS_HOSTS,
    RemoteSecurityConfig,
    SecurityValidationError,
    SlidingWindowRateLimiter,
    build_egress_httpx_event_hooks,
    build_streamable_http_app,
    create_mcp_server,
    ephemeral_uploaded_file,
    load_security_config_from_env,
    reject_host_path_in_remote_mode,
    sanitize_upload_filename,
    validate_egress_redirect,
    validate_egress_url,
    validate_path_string,
    validate_safe_identifier,
    verify_api_key,
)
from modules.mcp_server.__main__ import _parse_args
from modules.mcp_server.__main__ import main as cli_main
from modules.mcp_server.security import (
    ApiKeyAuthMiddleware,
    RequestBodySizeLimitMiddleware,
    RequestTimeoutMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimitMiddleware,
)

TEST_API_KEY = "sk-test-meter-audit-secret-key-9f8e7d"


def _make_sample_savings(
    *,
    baseline_model_id: str = "mdl-1",
    avoided: float = 200.0,
    rate: float = 0.15,
    co2_factor: float = 0.20,
) -> SavingsResult:
    return SavingsResult(
        baseline_model_id=baseline_model_id,
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        unit=EnergyUnit.KWH,
        counterfactual_kwh=1200.0,
        actual_kwh=1200.0 - avoided,
        avoided_kwh=avoided,
        savings_pct=round(avoided / 1200.0 * 100.0, 4),
        uncertainty_pct=2.0,
        statistically_significant=True,
        rate_per_kwh=rate,
        co2_factor_kg_per_kwh=co2_factor,
        cost_saved=round(avoided * rate, 2),
        currency="CAD",
        co2_saved_kg=round(avoided * co2_factor, 2),
        monthly_comparison=(
            MonthlyComparisonRow(
                period_start=date(2024, 1, 1),
                period_end=date(2024, 2, 1),
                counterfactual_kwh=1200.0,
                actual_kwh=1200.0 - avoided,
                avoided_kwh=avoided,
                avg_temperature_c=-3.0,
            ),
        ),
    )


def _make_sample_meter_weather_pair() -> tuple[MeterSeries, WeatherSeries]:
    start = date(2024, 1, 1)
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    for i in range(12):
        day = start + timedelta(days=i)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        m_pts.append(MeterPoint(timestamp=ts, value=100.0 + i))
        w_pts.append(WeatherPoint(timestamp=ts, temperature_c=5.0 + i * 0.2))
    meter = MeterSeries(
        series_id="s-1",
        site_id="site-1",
        fuel_type=FuelType.ELECTRICITY,
        granularity=Granularity.DAILY,
        unit=EnergyUnit.KWH,
        source_timezone="UTC",
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id="w-1",
        granularity=Granularity.DAILY,
        station=WeatherStationMetadata(
            provider="nasa_power",
            station_id="STN",
            latitude=45.42,
            longitude=-75.69,
            attribution="Test fixture",
        ),
        start_date=start,
        end_date=start + timedelta(days=12),
        points=tuple(w_pts),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def _make_report_payload_fixture(baseline_model_id: str = "mdl-1") -> ExecutiveReportPayload:
    meter, _ = _make_sample_meter_weather_pair()
    sufficiency = DataSufficiencyReport(
        status=DataSufficiencyStatus.PASS,
        passed=True,
        min_required_days=329,
        observed_days=365,
        missing_interval_count=0,
        missing_interval_pct=0.0,
    )
    profile = MeterProfile(
        file_path="meter.csv",
        detected_columns=("timestamp", "value"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="value",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        date_start=date(2024, 1, 1),
        date_end=date(2024, 1, 12),
        total_intervals=12,
        missing_interval_count=0,
        sufficiency=sufficiency,
        normalized_series=meter,
    )
    gof = GoodnessOfFitResult(
        baseline_model_id=baseline_model_id,
        granularity=Granularity.DAILY,
        cv_rmse=8.0,
        nmbe=0.5,
        r_squared=0.92,
        n_observations=365,
        thresholds=AshraeG14Thresholds.for_granularity(Granularity.DAILY),
        passes_ashrae_g14=True,
    )
    savings = _make_sample_savings(baseline_model_id=baseline_model_id)
    claim = GroundedMetricClaim(
        claim_id="c-1",
        source_tool="calculate_savings",
        source_field="avoided_kwh",
        expected_value=200.0,
        rendered_text="200.0 kWh",
        verified=True,
    )
    return ExecutiveReportPayload(
        report_id="rep-1",
        site_id="site-1",
        generated_at=datetime(2025, 1, 1, tzinfo=UTC),
        meter_profile=profile,
        goodness_of_fit=gof,
        savings=savings,
        markdown_report="# Report\nSaved 200.0 kWh",
        html_report="<h1>Report</h1><p>Saved 200.0 kWh</p>",
        grounded_claims=(claim,),
        grounding_passed=True,
    )


def _make_baseline_artifact(baseline_model_id: str = "mdl-1") -> BaselineModelArtifact:
    return BaselineModelArtifact(
        baseline_model_id=baseline_model_id,
        site_id="site-1",
        model_type=ModelType.CALTRACK_DAILY,
        granularity=Granularity.DAILY,
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        baseline_start=date(2023, 1, 1),
        baseline_end=date(2023, 12, 31),
        opendsm_version="1.2.7",
        selected_model_name="hdd_cdd",
        parameters={"intercept": 100.0},
        serialized_model_json="{}",
        training_sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.PASS,
            passed=True,
            min_required_days=329,
            observed_days=365,
            missing_interval_count=0,
            missing_interval_pct=0.0,
        ),
        fitted_at=datetime(2024, 1, 2, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# 1. Remote sandboxing & path traversal rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.csv",
        "..\\secret.csv",
        "foo/../../etc/passwd",
        "/etc/passwd",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "C:/Windows/win.ini",
        "\\\\server\\share\\file.csv",
        "file.csv\x00.txt",
        "bad\npath.csv",
    ],
)
def test_remote_mode_rejects_host_paths_and_traversal(bad_path: str) -> None:
    with pytest.raises(SecurityValidationError):
        reject_host_path_in_remote_mode(bad_path, field_name="file_path", remote_mode=True)


def test_local_mode_allows_normal_paths_but_rejects_null_bytes() -> None:
    reject_host_path_in_remote_mode("/data/meter.csv", field_name="file_path", remote_mode=False)
    with pytest.raises(SecurityValidationError):
        reject_host_path_in_remote_mode("meter.csv\x00", field_name="file_path", remote_mode=False)
    with pytest.raises(SecurityValidationError):
        validate_path_string("../escape", field_name="output_dir")
    with pytest.raises(SecurityValidationError):
        validate_safe_identifier("../mdl-1", field_name="baseline_model_id")
    with pytest.raises(SecurityValidationError):
        validate_safe_identifier("C:mdl", field_name="baseline_model_id")


def test_remote_mode_blocks_host_path_args_across_all_mcp_tools() -> None:
    cfg = RemoteSecurityConfig(remote_mode=True, api_keys=frozenset({TEST_API_KEY}))
    server = create_mcp_server(remote_mode=True, security_config=cfg)
    meter, weather = _make_sample_meter_weather_pair()
    report = _make_report_payload_fixture()
    artifact = _make_baseline_artifact()

    async def _run() -> None:
        async with Client(server) as client:
            for bad in ("../etc/passwd", "/etc/passwd", "C:\\Windows\\win.ini", "a\x00b"):
                r1 = await client.call_tool("profile_meter_file", {"file_path": bad})
                assert (
                    ProfileMeterFileOutput.model_validate(r1.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r2 = await client.call_tool("fetch_tmy_weather", {"tmy_file_path": bad})
                assert (
                    FetchWeatherOutput.model_validate(r2.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r3 = await client.call_tool(
                    "evaluate_fit",
                    {"baseline_model_id": "mdl-1", "baseline_model_path": bad},
                )
                assert (
                    EvaluateFitOutput.model_validate(r3.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r4 = await client.call_tool(
                    "calculate_savings",
                    {
                        "baseline_model_id": "mdl-1",
                        "post_meter_series": json.loads(meter.model_dump_json()),
                        "post_weather_series": json.loads(weather.model_dump_json()),
                        "baseline_model_path": bad,
                    },
                )
                assert (
                    CalculateSavingsOutput.model_validate(r4.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r5 = await client.call_tool(
                    "detect_nre",
                    {
                        "baseline_model_id": "mdl-1",
                        "post_meter_series": json.loads(meter.model_dump_json()),
                        "post_weather_series": json.loads(weather.model_dump_json()),
                        "baseline_model_path": bad,
                    },
                )
                assert (
                    DetectNreOutput.model_validate(r5.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r6 = await client.call_tool(
                    "export_retscreen_handoff",
                    {
                        "report_payload": json.loads(report.model_dump_json()),
                        "output_dir": bad,
                    },
                )
                assert (
                    ExportRetscreenHandoffOutput.model_validate(r6.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

                r7 = await client.call_tool(
                    "build_audit_evidence_bundle",
                    {
                        "bundle_id": "bnd-1",
                        "site_id": "site-1",
                        "output_dir": bad,
                        "baseline_model": json.loads(artifact.model_dump_json()),
                        "goodness_of_fit": json.loads(report.goodness_of_fit.model_dump_json()),
                        "savings": json.loads(report.savings.model_dump_json()),
                    },
                )
                assert (
                    BuildAuditEvidenceBundleOutput.model_validate(r7.structured_content).status
                    == ToolStatus.VALIDATION_ERROR
                )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Ephemeral upload payload handling & temp cleanup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.csv",
        "..\\evil.csv",
        "/etc/evil.csv",
        "C:\\evil.csv",
        "\\\\host\\share\\evil.csv",
        "evil.exe",
        "script.sh",
        "report.csv.exe",
        "CON.csv",
        "meter.csv\x00.txt",
        "",
    ],
)
def test_sanitize_upload_filename_rejects_unsafe_names(bad_name: str) -> None:
    with pytest.raises(SecurityValidationError):
        sanitize_upload_filename(bad_name)


def test_sanitize_upload_filename_strips_benign_dirs_and_normalizes() -> None:
    assert sanitize_upload_filename("uploads/2024/My Bill (1).CSV") == "My_Bill_1.csv"


def test_ephemeral_upload_size_mime_xxe_and_executable_checks() -> None:
    small_csv = base64.b64encode(b"date,kwh\n2024-01-01,100\n").decode("ascii")
    with (
        pytest.raises(SecurityValidationError, match="exceeds"),
        ephemeral_uploaded_file(small_csv, "meter.csv", max_upload_bytes=10),
    ):
        pass

    bad_mime_uri = f"data:application/x-executable;base64,{small_csv}"
    with (
        pytest.raises(SecurityValidationError, match="MIME"),
        ephemeral_uploaded_file(bad_mime_uri, "meter.csv"),
    ):
        pass

    exe_b64 = base64.b64encode(b"MZ\x90\x00binary").decode("ascii")
    with (
        pytest.raises(SecurityValidationError, match="Executable"),
        ephemeral_uploaded_file(exe_b64, "meter.csv"),
    ):
        pass

    xxe_b64 = base64.b64encode(
        b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><a/>'
    ).decode("ascii")
    with (
        pytest.raises(SecurityValidationError, match="XXE"),
        ephemeral_uploaded_file(xxe_b64, "green_button.xml"),
    ):
        pass

    with (
        pytest.raises(SecurityValidationError, match="base64"),
        ephemeral_uploaded_file("!!!not-base64!!!", "meter.csv"),
    ):
        pass


def test_ephemeral_upload_cleans_temp_dir_on_success_and_exception() -> None:
    payload = base64.b64encode(b"date,kwh\n2024-01-01,125.0\n").decode("ascii")

    created_dirs: list[Path] = []
    with ephemeral_uploaded_file(payload, "req1.csv") as path1:
        assert path1.exists()
        assert path1.read_bytes() == b"date,kwh\n2024-01-01,125.0\n"
        created_dirs.append(path1.parent)

    assert not created_dirs[0].exists()

    with (
        pytest.raises(RuntimeError, match="boom"),
        ephemeral_uploaded_file(payload, "req2.csv") as path2,
    ):
        assert path2.exists()
        created_dirs.append(path2.parent)
        assert path2.parent != created_dirs[0]
        raise RuntimeError("boom")

    assert not created_dirs[1].exists()


def test_profile_meter_file_inline_base64_via_remote_mcp() -> None:
    lines = ["date,kwh"]
    start = date(2023, 1, 1)
    for i in range(370):
        lines.append(f"{(start + timedelta(days=i)).isoformat()},{120.0 + (i % 7)}")
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    b64 = base64.b64encode(csv_bytes).decode("ascii")

    cfg = RemoteSecurityConfig(remote_mode=True, api_keys=frozenset({TEST_API_KEY}))
    server = create_mcp_server(remote_mode=True, security_config=cfg)

    async def _run() -> ProfileMeterFileOutput:
        async with Client(server) as client:
            res = await client.call_tool(
                "profile_meter_file",
                {"inline_content_base64": b64, "filename": "remote_meter.csv"},
            )
            return ProfileMeterFileOutput.model_validate(res.structured_content)

    output = asyncio.run(_run())
    assert output.status == ToolStatus.OK
    assert output.profile is not None
    assert output.profile.sufficiency.passed is True
    assert not Path(output.profile.file_path).exists()


# ---------------------------------------------------------------------------
# 3. SSRF egress allowlist
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    sorted(DEFAULT_ALLOWED_EGRESS_HOSTS),
)
def test_ssrf_allowlist_permits_all_five_weather_hosts(host: str) -> None:
    url = f"https://{host}/api/data?start=2024"
    assert validate_egress_url(url) == url
    assert validate_egress_redirect(url) == url


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://power.larc.nasa.gov/api/temporal/daily/point",
        "file:///etc/passwd",
        "ftp://power.larc.nasa.gov/data",
        "https://127.0.0.1/latest",
        "https://localhost/latest",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://192.168.1.10/admin",
        "https://172.16.0.5/secret",
        "https://0.0.0.0/",
        "https://[::1]/",
        "https://[::ffff:127.0.0.1]/",
        "https://evil.example.com/data",
        "https://power.larc.nasa.gov.evil.com/data",
        "https://user:pass@power.larc.nasa.gov/data",
        "https://power.larc.nasa.gov:8443/data",
        "https://power.larc.nasa.gov\\@evil.com/",
    ],
)
def test_ssrf_allowlist_blocks_dangerous_urls(blocked_url: str) -> None:
    with pytest.raises(SecurityValidationError):
        validate_egress_url(blocked_url)


def test_ssrf_dns_resolution_and_httpx_redirect_hooks() -> None:
    with pytest.raises(SecurityValidationError, match="blocked IP"):
        validate_egress_url(
            "https://power.larc.nasa.gov/api",
            resolve_dns=True,
            resolver=lambda _host: ["10.1.2.3"],
        )

    assert (
        validate_egress_url(
            "https://power.larc.nasa.gov/api",
            resolve_dns=True,
            resolver=lambda _host: ["198.118.248.40"],
        )
        == "https://power.larc.nasa.gov/api"
    )

    hooks = build_egress_httpx_event_hooks()
    bad_req = httpx.Request("GET", "https://169.254.169.254/latest/meta-data/")
    with pytest.raises(SecurityValidationError):
        hooks["request"][0](bad_req)

    redirect_resp = httpx.Response(
        302,
        headers={"location": "https://evil.example.com/steal"},
        request=httpx.Request("GET", "https://api.weather.gc.ca/collections"),
    )
    with pytest.raises(SecurityValidationError):
        hooks["response"][0](redirect_resp)


# ---------------------------------------------------------------------------
# 4. Auth, rate limiting, timeout, body-size limit & security headers
# ---------------------------------------------------------------------------


def _build_echo_app(
    *,
    delay_s: float = 0.0,
    rate_limit_requests: int = 60,
    request_timeout_s: float = 5.0,
    max_body_bytes: int = 1024,
) -> Any:
    async def _echo(request: Request) -> JSONResponse:
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        body = await request.body()
        return JSONResponse({"ok": True, "size": len(body)})

    async def _health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    base = Starlette(
        routes=[
            Route("/mcp", endpoint=_echo, methods=["POST", "GET"]),
            Route("/health", endpoint=_health, methods=["GET"]),
        ]
    )
    limiter = SlidingWindowRateLimiter(max_requests=rate_limit_requests, window_s=60.0)
    app: Any = RequestTimeoutMiddleware(base, timeout_s=request_timeout_s)
    app = SlidingWindowRateLimitMiddleware(app, limiter=limiter)
    app = ApiKeyAuthMiddleware(app, valid_keys=frozenset({TEST_API_KEY}))
    app = RequestBodySizeLimitMiddleware(app, max_body_bytes=max_body_bytes)
    app = SecurityHeadersMiddleware(app)
    return app


def test_constant_time_api_key_verification() -> None:
    keys = frozenset({TEST_API_KEY, "secondary-key-1234"})
    assert verify_api_key(TEST_API_KEY, keys) is True
    assert verify_api_key("secondary-key-1234", keys) is True
    assert verify_api_key("wrong", keys) is False
    assert verify_api_key(None, keys) is False
    assert verify_api_key(TEST_API_KEY, frozenset()) is False


def test_auth_headers_health_and_security_headers() -> None:
    app = _build_echo_app()

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}
            assert health.headers["x-content-type-options"] == "nosniff"
            assert health.headers["x-frame-options"] == "DENY"
            assert health.headers["cache-control"] == "no-store"

            unauth = await client.post("/mcp", json={"ping": True})
            assert unauth.status_code == 401
            assert unauth.headers.get("www-authenticate") == "Bearer"

            bad_bearer = await client.post(
                "/mcp",
                headers={"Authorization": "Bearer wrong-token"},
                json={"ping": True},
            )
            assert bad_bearer.status_code == 401

            bad_scheme = await client.post(
                "/mcp",
                headers={"Authorization": f"Basic {TEST_API_KEY}"},
                json={"ping": True},
            )
            assert bad_scheme.status_code == 401

            bad_xkey = await client.post(
                "/mcp",
                headers={"X-API-Key": "nope"},
                json={"ping": True},
            )
            assert bad_xkey.status_code == 401

            ok_bearer = await client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {TEST_API_KEY}"},
                json={"ping": True},
            )
            assert ok_bearer.status_code == 200

            ok_xkey = await client.post(
                "/mcp",
                headers={"X-API-Key": TEST_API_KEY},
                json={"ping": True},
            )
            assert ok_xkey.status_code == 200

    asyncio.run(_run())


def test_rate_limit_429_and_bounded_eviction() -> None:
    now = 100.0

    def clock() -> float:
        return now

    limiter = SlidingWindowRateLimiter(max_requests=2, window_s=10.0, max_clients=2, clock=clock)
    assert limiter.allow("c1")[0] is True
    assert limiter.allow("c1")[0] is True
    allowed, retry = limiter.allow("c1")
    assert allowed is False
    assert retry == pytest.approx(10.0)

    # Bounded memory eviction keeps at most max_clients buckets.
    assert limiter.allow("c2")[0] is True
    assert limiter.allow("c3")[0] is True
    assert limiter.tracked_clients == 2

    # Window recovery after advancing clock.
    now = 111.0
    assert limiter.allow("c3")[0] is True

    app = _build_echo_app(rate_limit_requests=2)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {TEST_API_KEY}"}
            assert (await client.post("/mcp", headers=headers, json={})).status_code == 200
            assert (await client.post("/mcp", headers=headers, json={})).status_code == 200
            limited = await client.post("/mcp", headers=headers, json={})
            assert limited.status_code == 429
            assert "retry-after" in limited.headers

    asyncio.run(_run())


def test_timeout_504_and_body_limit_413() -> None:
    slow_app = _build_echo_app(delay_s=0.3, request_timeout_s=0.05)

    async def _run_timeout() -> None:
        transport = httpx.ASGITransport(app=slow_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {TEST_API_KEY}"},
                json={},
            )
            assert resp.status_code == 504

    asyncio.run(_run_timeout())

    capped_app = _build_echo_app(max_body_bytes=64)

    async def _run_capped() -> None:
        transport = httpx.ASGITransport(app=capped_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {TEST_API_KEY}"}
            big = b"x" * 200
            resp = await client.post("/mcp", headers=headers, content=big)
            assert resp.status_code == 413

            async def _stream() -> Any:
                yield b"a" * 40
                yield b"b" * 40

            stream_resp = await client.post("/mcp", headers=headers, content=_stream())
            assert stream_resp.status_code == 413

    asyncio.run(_run_capped())


# ---------------------------------------------------------------------------
# 5. Streamable HTTP transport smoke test & fail-closed CLI
# ---------------------------------------------------------------------------


def test_streamable_http_fails_closed_without_api_key() -> None:
    cfg = RemoteSecurityConfig(remote_mode=True, api_keys=frozenset())
    server = create_mcp_server(remote_mode=True, security_config=cfg)
    with pytest.raises(ValueError, match="METER_AUDIT_API_KEY"):
        build_streamable_http_app(server, security_config=cfg)


def test_streamable_http_smoke_health_auth_and_mcp_initialize() -> None:
    cfg = RemoteSecurityConfig(remote_mode=True, api_keys=frozenset({TEST_API_KEY}))
    server = create_mcp_server(remote_mode=True, security_config=cfg)
    app = build_streamable_http_app(server, security_config=cfg, host="127.0.0.1")

    async def _run() -> None:
        async def _noop_receive() -> dict[str, Any]:
            return {"type": "lifespan.shutdown"}

        started = asyncio.Event()
        shutdown = asyncio.Event()

        from collections.abc import MutableMapping

        async def _receive() -> MutableMapping[str, Any]:
            if not started.is_set():
                started.set()
                return {"type": "lifespan.startup"}
            await shutdown.wait()
            return {"type": "lifespan.shutdown"}

        ready = asyncio.Event()

        async def _send(msg: MutableMapping[str, Any]) -> None:
            if msg.get("type") == "lifespan.startup.complete":
                ready.set()

        async def _run_lifespan() -> None:
            await app({"type": "lifespan"}, _receive, _send)

        lifespan_task: asyncio.Task[None] = asyncio.create_task(_run_lifespan())
        try:
            await asyncio.wait_for(ready.wait(), timeout=5.0)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8000"
            ) as client:
                health = await client.get("/health")
                assert health.status_code == 200
                assert health.json() == {"status": "ok"}

                unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1})
                assert unauth.status_code == 401

                init_payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-client", "version": "1.0.0"},
                    },
                }
                resp = await client.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {TEST_API_KEY}",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=init_payload,
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["result"]["serverInfo"]["name"] == "meter-audit"
        finally:
            shutdown.set()
            await asyncio.wait_for(lifespan_task, timeout=5.0)

    asyncio.run(_run())


def test_cli_parse_args_and_fail_closed_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("METER_AUDIT_API_KEY", raising=False)
    monkeypatch.delenv("METER_AUDIT_API_KEYS", raising=False)
    args = _parse_args(["--transport", "streamable-http", "--port", "9001", "--remote-mode"])
    assert args.transport == "streamable-http"
    assert args.port == 9001
    assert args.remote_mode is True

    rc = cli_main(["--transport", "streamable-http", "--remote-mode"])
    assert rc == 2

    cfg = load_security_config_from_env(
        env={
            "METER_AUDIT_API_KEY": "k1",
            "METER_AUDIT_API_KEYS": "k2, k3",
            "METER_AUDIT_REMOTE_MODE": "1",
            "METER_AUDIT_RATE_LIMIT_REQUESTS": "12",
        }
    )
    assert cfg.remote_mode is True
    assert cfg.api_keys == frozenset({"k1", "k2", "k3"})
    assert cfg.rate_limit_requests == 12


# ---------------------------------------------------------------------------
# 6. Thin V2.1 MCP tool delegation (mocked sibling exports)
# ---------------------------------------------------------------------------


def test_v2_1_thin_tools_delegate_to_sibling_modules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    elec = _make_sample_savings(baseline_model_id="mdl-e", avoided=300.0)
    gas = _make_sample_savings(baseline_model_id="mdl-g", avoided=100.0)
    dual = DualFuelAccountResult(
        site_id="site-1",
        reporting_start=date(2024, 1, 1),
        reporting_end=date(2024, 12, 31),
        electricity_savings=elec,
        gas_savings=gas,
        net_counterfactual_kwh=2400.0,
        net_actual_kwh=2000.0,
        net_avoided_kwh=400.0,
        net_savings_pct=round(400.0 / 2400.0 * 100.0, 4),
        currency="CAD",
        net_cost_saved=60.0,
        net_co2_saved_kg=80.0,
    )
    report = _make_report_payload_fixture()
    artifact = _make_baseline_artifact()
    manifest = AuditEvidenceManifest(
        bundle_id="bnd-1",
        site_id="site-1",
        generated_at=datetime(2025, 1, 1, tzinfo=UTC),
        opendsm_version="1.2.7",
        baseline_model_id="mdl-1",
        entries=(
            AuditEvidenceFileHash(
                artifact_role="baseline_model",
                relative_path="baseline_model.json",
                sha256=hashlib.sha256(b"{}").hexdigest(),
                size_bytes=2,
            ),
        ),
    )

    def _fake_export(payload: Any, output_path: Path, fmt: str = "csv") -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("col\n1\n", encoding="utf-8")
        return output_path

    def _fake_bundle(**kwargs: Any) -> AuditEvidenceManifest:
        out_zip = Path(kwargs["output_zip_path"])
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        out_zip.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        return manifest

    def _fake_lazy(module_name: str, attr_name: str) -> Any:
        mapping: dict[tuple[str, str], Any] = {
            ("modules.mv_engine", "calculate_dual_fuel_savings"): lambda _req: (
                CalculateDualFuelSavingsOutput(
                    status=ToolStatus.OK,
                    dual_fuel_result=dual,
                )
            ),
            ("modules.mv_engine", "list_canadian_tariff_templates"): lambda: [
                "on_tou",
                "qc_rate_g",
            ],
            ("modules.reporting", "export_retscreen_handoff"): _fake_export,
            ("modules.reporting", "build_audit_evidence_bundle"): _fake_bundle,
        }
        return mapping[(module_name, attr_name)]

    monkeypatch.setattr("modules.mcp_server.server._lazy_import_attr", _fake_lazy)

    server = create_mcp_server(artifact_dir=tmp_path / "models", remote_mode=False)

    async def _run() -> None:
        async with Client(server) as client:
            df_res = await client.call_tool(
                "calculate_dual_fuel_savings",
                {
                    "site_id": "site-1",
                    "electricity_savings": json.loads(elec.model_dump_json()),
                    "gas_savings": json.loads(gas.model_dump_json()),
                    "currency": "CAD",
                },
            )
            df_out = CalculateDualFuelSavingsOutput.model_validate(df_res.structured_content)
            assert df_out.status == ToolStatus.OK
            assert df_out.dual_fuel_result is not None
            assert math.isclose(df_out.dual_fuel_result.net_avoided_kwh, 400.0)

            tpl_res = await client.call_tool("list_tariff_templates", {})
            assert tpl_res.structured_content is not None
            assert tpl_res.structured_content.get("result") == ["on_tou", "qc_rate_g"]

            exp_res = await client.call_tool(
                "export_retscreen_handoff",
                {
                    "report_payload": json.loads(report.model_dump_json()),
                    "output_dir": str(tmp_path / "exports"),
                    "format": "csv",
                },
            )
            exp_out = ExportRetscreenHandoffOutput.model_validate(exp_res.structured_content)
            assert exp_out.status == ToolStatus.OK
            assert exp_out.output_path is not None
            assert exp_out.sha256 is not None
            assert Path(exp_out.output_path).exists()

            bnd_res = await client.call_tool(
                "build_audit_evidence_bundle",
                {
                    "bundle_id": "bnd-1",
                    "site_id": "site-1",
                    "output_dir": str(tmp_path / "bundles"),
                    "baseline_model": json.loads(artifact.model_dump_json()),
                    "goodness_of_fit": json.loads(report.goodness_of_fit.model_dump_json()),
                    "savings": json.loads(report.savings.model_dump_json()),
                },
            )
            bnd_out = BuildAuditEvidenceBundleOutput.model_validate(bnd_res.structured_content)
            assert bnd_out.status == ToolStatus.OK
            assert bnd_out.manifest is not None
            assert bnd_out.bundle_path is not None
            assert Path(bnd_out.bundle_path).exists()

    asyncio.run(_run())


def test_remote_mode_compare_retrofit_periods_blocks_paths_oversize_and_leaks() -> None:
    import tempfile

    small_b64 = base64.b64encode(b"date,kwh\n2024-01-01,100\n2024-01-02,105\n").decode("ascii")
    oversize_b64 = base64.b64encode(b"date,kwh\n" + b"2024-01-01,100\n" * 20).decode("ascii")
    cfg = RemoteSecurityConfig(
        remote_mode=True,
        api_keys=frozenset({TEST_API_KEY}),
        max_upload_bytes=128,
    )
    server = create_mcp_server(remote_mode=True, security_config=cfg)
    temp_root = Path(tempfile.gettempdir())
    before_dirs = {p.name for p in temp_root.glob("meter_audit_upload_*")}

    async def _run() -> None:
        async with Client(server) as client:
            for bad in ("../etc/passwd", "/etc/passwd", "C:\\Windows\\win.ini", "a\x00b"):
                res_pre = await client.call_tool(
                    "compare_retrofit_periods",
                    {
                        "pre_profile_input": {"file_path": bad},
                        "post_profile_input": {
                            "inline_content_base64": small_b64,
                            "filename": "post.csv",
                        },
                    },
                )
                out_pre = CompareRetrofitPeriodsOutput.model_validate(res_pre.structured_content)
                assert out_pre.status == ToolStatus.VALIDATION_ERROR
                assert out_pre.audit_ready is False
                assert out_pre.audit_comparison is None

                res_post = await client.call_tool(
                    "compare_retrofit_periods",
                    {
                        "pre_profile_input": {
                            "inline_content_base64": small_b64,
                            "filename": "pre.csv",
                        },
                        "post_profile_input": {"file_path": bad},
                    },
                )
                out_post = CompareRetrofitPeriodsOutput.model_validate(res_post.structured_content)
                assert out_post.status == ToolStatus.VALIDATION_ERROR
                assert out_post.audit_ready is False
                assert out_post.audit_comparison is None

            res_big_pre = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {
                        "inline_content_base64": oversize_b64,
                        "filename": "pre.csv",
                    },
                    "post_profile_input": {
                        "inline_content_base64": small_b64,
                        "filename": "post.csv",
                    },
                },
            )
            out_big_pre = CompareRetrofitPeriodsOutput.model_validate(
                res_big_pre.structured_content
            )
            assert out_big_pre.status == ToolStatus.VALIDATION_ERROR
            assert out_big_pre.error_message is not None
            assert "exceeds" in out_big_pre.error_message.lower()

            res_big_post = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {
                        "inline_content_base64": small_b64,
                        "filename": "pre.csv",
                    },
                    "post_profile_input": {
                        "inline_content_base64": oversize_b64,
                        "filename": "post.csv",
                    },
                },
            )
            out_big_post = CompareRetrofitPeriodsOutput.model_validate(
                res_big_post.structured_content
            )
            assert out_big_post.status == ToolStatus.VALIDATION_ERROR
            assert out_big_post.error_message is not None
            assert "exceeds" in out_big_post.error_message.lower()

    asyncio.run(_run())
    after_dirs = {p.name for p in temp_root.glob("meter_audit_upload_*")}
    assert after_dirs - before_dirs == set()
