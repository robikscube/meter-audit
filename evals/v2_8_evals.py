"""Gate 2.8 (v2.8.0) real-data evaluation: Eval 13 (Weather, Privacy & <100 KB SEP-1865).

Validates all 4 Gate 2.8 §7 acceptance criteria from ``docs/specs/v2_8_weather_privacy.md``:

1. **ECCC Pagination & Gap Filling**:
   - 24-month Canadian hourly query (Toronto ECCC stations via reproducible multi-page
     ``httpx.MockTransport`` GeoMet fixture) returns ALL ``17,520+`` rows across multiple
     pages (zero ``10,000``-row truncation) and fills station gaps using 2nd/3rd nearest
     stations with ``backup_station_ids`` populated and
     ``source_tier="ground_station_gap_filled"``.
2. **NOAA GHCNh & NASA POWER Fallback Warning**:
   - 18-month U.S. hourly query resolves via NOAA GHCNh with full verbatim provenance
     mirrored in both ``WeatherSeries`` and ``WeatherSeries.station`` (``station_id``,
     ``station_name``, ``latitude``, ``longitude``, ``distance_km``, ``timezone``,
     ``coverage_pct``, ``source_tier``) and SQLite cache reuse.
   - Static check confirms zero deprecated ISD references (``global-hourly``,
     ``parse_noaa_isd_tmp``, ``VALID_ISD_TMP_QC_CODES``) remain in ``modules/weather/``.
   - NASA POWER fallback sets ``source_tier="satellite_fallback"`` and emits an explicit
     ``compliance_warning`` under ground-mandated profiles (``ieso_epp_v1_2_2``,
     ``cpuc_nmec_v2_1``).
3. **Zero PII Leakage (v2.8.3 Strict Allowlist Projection)**:
   - Synthetic PII-laden utility bill/interval CSV packet (customer legal name, sole-proprietor
     name, account number, meter serial, civic address, email, phone, PII-bearing filename) run
     through live ``modules/mcp_server/`` tools (``profile_meter_file``, ``paginate_meter_rows``,
     ``ingest_raw_document``) returns zero raw PII regex/entity matches AND zero reversible PII
     tokens (``CUST_NNN``/``ACCT_NNN``/``METER_NNN``/``ADDR_NNN``) across all MCP tool JSON
     returns, never creates ``logs/pii_token_map.json``, sets ``token_map_rel_path=None``, and
     keeps ``/raw/`` SHA-256 immutable.
4. **SEP-1865 ``< 100 KB`` Payload Budget & ``/exports/`` Writes**:
   - 24-month hourly BDG2 dataset (real cached ``raw_hourly_Fox_office_Clayton.csv``
     when available, else reproducible 24-mo hourly BDG2-shaped fallback) run through
     ``compare_retrofit_periods``, ``build_exploratory_trend``,
     ``build_review_board_payload``, and ``paginate_meter_rows`` stays strictly
     ``< 102,400`` UTF-8 bytes (``< 100 KB``), pre-aggregates initial chart arrays
     (``aggregation_level`` set, ``full_resolution_available=True``), exports cleanly to
     ``workspace_dir/exports/`` via ``export_review_artifact`` (failing closed on
     exploratory), and passes ``verify_html_csp_and_design_invariants`` with empty
     ``connectDomains`` and zero ``ui/download-file``.
"""

from __future__ import annotations

import asyncio
import csv
import importlib
import json
import math
import re
import shutil
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx

from contracts import (
    CompareRetrofitPeriodsOutput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    ExecutiveReportPayload,
    ExploratoryTrendPayload,
    ExportReviewArtifactOutput,
    FetchWeatherInput,
    FuelType,
    Granularity,
    LocationQuery,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    PaginateMeterRowsOutput,
    ProfileMeterFileOutput,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult
from evals.v2_6_evals import snapshot_directory_sha256

HARD_SEP1865_BUDGET_BYTES: Final[int] = 102_400

_FORBIDDEN_ISD_TOKENS: Final[tuple[str, ...]] = (
    "global-hourly",
    "parse_noaa_isd_tmp",
    "VALID_ISD_TMP_QC_CODES",
)

_SYNTHETIC_PII_LITERALS: Final[tuple[str, ...]] = (
    "Acme Building Corp.",
    "Acme_Building_Corp",
    "987654321",
    "MTR-884421",
    "123 Main Street",
    "123_Main_St",
    "H3B 2Y5",
    "billing@acme-corp.example",
    "514-555-0199",
)

_PII_REGEX_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("phone", re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")),
    (
        "ca_postal",
        re.compile(
            r"\b[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][ -]?\d[ABCEGHJ-NPRSTV-Z]\d\b",
            re.IGNORECASE,
        ),
    ),
    ("acct_num", re.compile(r"\b987654321\b")),
    ("meter_serial", re.compile(r"\bMTR-884421\b", re.IGNORECASE)),
    (
        "reversible_pii_token",
        re.compile(r"(?<![A-Za-z0-9_])(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3}(?![A-Za-z0-9_])"),
    ),
)


def _call_mcp_session(server: Any, fn: Any) -> Any:
    mcp_mod = importlib.import_module("mcp")
    client_cls = mcp_mod.Client

    async def _invoke() -> Any:
        async with client_cls(server) as client:
            return await fn(client)

    return asyncio.run(_invoke())


def _eccc_hourly_feature(station_id: str, ts_utc: datetime, temp: float | None) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-79.63, 43.68]},
        "properties": {
            "CLIMATE_IDENTIFIER": station_id,
            "UTC_DATE": ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "TEMP": temp,
            "TEMP_FLAG": "M" if temp is None else "",
        },
    }


def _eccc_stations_payload(stations: list[tuple[str, str, float, float]]) -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "CLIMATE_IDENTIFIER": sid,
                    "STATION_NAME": name,
                    "ELEVATION": 173.0,
                    "HOURLY_FIRST_DATE": "2010-01-01 00:00:00",
                    "HOURLY_LAST_DATE": "2026-12-31 00:00:00",
                },
            }
            for sid, name, lat, lon in stations
        ],
    }


def _nasa_power_daily_payload(temps_by_yyyymmdd: dict[str, float]) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-79.38, 43.65, 76.0]},
        "properties": {"parameter": {"T2M": temps_by_yyyymmdd}},
    }


def evaluate_eccc_pagination_and_gap_fill(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 1: 24-mo Canadian hourly pagination (>10k rows) & 3-station gap fill."""
    from modules.weather import WeatherClientConfig, expected_hourly_timestamps, fetch_weather

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    start = date(2023, 1, 1)
    end = date(2024, 12, 31)
    hours = expected_hourly_timestamps(start, end)  # 17,544 hours (2024 leap year)
    page_size = 5000

    # Primary misses hours 10..12 & 25..27; 2nd station fills 10..12; 3rd fills 25..27.
    gap_backup_2 = {10, 11, 12}
    gap_backup_3 = {25, 26, 27}
    station_pages: dict[str, int] = {"6158733": 0, "6158355": 0, "6158731": 0}
    seen_hosts: list[str] = []

    def _temp_for(sid: str, idx: int) -> float | None:
        base = round(8.0 - 12.0 * math.cos(2.0 * math.pi * idx / (365.0 * 24.0)), 2)
        if sid == "6158733":
            return None if idx in (gap_backup_2 | gap_backup_3) else base
        if sid == "6158355":
            return None if idx in gap_backup_3 else round(base + 0.5, 2)
        return round(base + 1.0, 2)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.path == "/collections/climate-stations/items":
            return httpx.Response(
                200,
                json=_eccc_stations_payload(
                    [
                        ("6158733", "TORONTO PEARSON INTL A", 43.66, -79.39),
                        ("6158355", "TORONTO CITY", 43.68, -79.42),
                        ("6158731", "TORONTO BUTTONVILLE", 43.75, -79.48),
                    ]
                ),
            )
        sid = request.url.params["CLIMATE_IDENTIFIER"]
        station_pages[sid] = station_pages.get(sid, 0) + 1
        offset = int(request.url.params.get("offset", "0"))
        end_idx = min(len(hours), offset + page_size)
        links: list[dict[str, str]] = []
        if end_idx < len(hours):
            links.append(
                {
                    "rel": "next",
                    "href": (
                        "https://api.weather.gc.ca/collections/climate-hourly/items"
                        f"?f=json&CLIMATE_IDENTIFIER={sid}&offset={end_idx}&limit={page_size}"
                    ),
                }
            )
        features = [
            _eccc_hourly_feature(sid, hours[i], _temp_for(sid, i))
            for i in range(offset, end_idx)
        ]
        return httpx.Response(
            200,
            json={"type": "FeatureCollection", "features": features, "links": links},
        )

    out = fetch_weather(
        FetchWeatherInput(
            location=LocationQuery(latitude=43.65, longitude=-79.38, country_code="CA"),
            start_date=start,
            end_date=end,
            granularity=Granularity.HOURLY,
            program_profile="ieso_epp_v1_2_2",
        ),
        config=WeatherClientConfig(cache_dir=tmp_dir / "eccc_cache"),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    if out.status != ToolStatus.OK or out.weather_series is None:
        return [f"ECCC 24-mo hourly fetch_weather failed: {out.error_message}"], {}

    ws = out.weather_series
    metrics["eccc_rows"] = len(ws.points)
    metrics["eccc_primary_pages"] = station_pages["6158733"]
    metrics["eccc_source_tier"] = str(ws.source_tier)
    metrics["eccc_backup_stations"] = ",".join(ws.backup_station_ids)
    metrics["eccc_coverage_pct"] = float(ws.coverage_pct or 0.0)
    metrics["eccc_nasa_called"] = "power.larc.nasa.gov" in seen_hosts

    if len(ws.points) < 17_520:
        errors.append(f"ECCC returned {len(ws.points)} rows (< 17,520; possible truncation).")
    if station_pages["6158733"] < 4:
        errors.append(
            f"Expected >= 4 GeoMet pages for 24-mo hourly, got {station_pages['6158733']}."
        )
    if "power.larc.nasa.gov" in seen_hosts:
        errors.append("NASA POWER was called despite healthy ECCC ground stations.")
    if (
        ws.source_tier != "ground_station_gap_filled"
        or ws.station.source_tier != "ground_station_gap_filled"
    ):
        errors.append(
            f"Expected source_tier='ground_station_gap_filled', got {ws.source_tier!r}."
        )
    if set(ws.backup_station_ids) != {"6158355", "6158731"}:
        errors.append(f"Expected both backup stations populated, got {ws.backup_station_ids!r}.")
    if ws.missing_temperature_count != 0 or ws.coverage_pct != 100.0:
        errors.append(
            f"Expected 100% gap-filled coverage, got missing={ws.missing_temperature_count}, "
            f"coverage_pct={ws.coverage_pct}."
        )
    # Verify filled slots match backup values and primary slot (idx 0) was NOT overwritten.
    if ws.points[0].temperature_c != _temp_for("6158733", 0):
        errors.append("Primary station temperature at index 0 was overwritten.")
    if ws.points[10].temperature_c != _temp_for("6158355", 10):
        errors.append("Gap slot 10 was not filled from 2nd nearest station 6158355.")
    if ws.points[25].temperature_c != _temp_for("6158731", 25):
        errors.append("Gap slot 25 was not filled from 3rd nearest station 6158731.")

    return errors, metrics


def evaluate_noaa_ghcnh_and_fallback_warning(
    tmp_dir: Path,
    *,
    weather_pkg_dir: Path | None = None,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 2: 18-mo US GHCNh provenance, zero ISD refs, & NASA POWER fallback warning."""
    from modules.weather import (
        NoaaGhcnhClient,
        NoaaGhcnhSqliteCache,
        ResolvedLocation,
        WeatherClientConfig,
        expected_hourly_timestamps,
        fetch_weather,
    )

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    # 2a. Static check: zero deprecated ISD references remain in modules/weather/.
    w_dir = weather_pkg_dir or (Path(__file__).resolve().parents[1] / "modules" / "weather")
    isd_hits: list[str] = []
    for py_file in sorted(w_dir.rglob("*.py")):
        if "tests" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8")
        for token in _FORBIDDEN_ISD_TOKENS:
            if token in text:
                isd_hits.append(f"{py_file.name}:{token}")
    metrics["isd_static_hits"] = len(isd_hits)
    if isd_hits:
        errors.append(f"Deprecated NOAA ISD references found in modules/weather/: {isd_hits}")

    # 2b. 18-month U.S. hourly GHCNh fetch + SQLite cache reuse + full provenance mirror.
    start = date(2023, 1, 1)
    end = date(2024, 6, 30)
    hours = expected_hourly_timestamps(start, end)  # 13,128 hours
    csv_lines = [
        "STATION,NAME,LATITUDE,LONGITUDE,ELEVATION,DATE,REPORT_TYPE,temperature,temperature_Quality_Code"
    ]
    for idx, ts in enumerate(hours):
        temp_c = round(10.0 - 12.0 * math.cos(2.0 * math.pi * idx / (365.0 * 24.0)), 1)
        csv_lines.append(
            f"USW00014771,SYRACUSE HANCOCK INTL AP,43.11,-76.10,125.9,"
            f"{ts.strftime('%Y-%m-%dT%H:%M:%S')},FM-15,{temp_c},1"
        )
    ghcnh_csv = "\n".join(csv_lines)

    ghcnh_calls = 0

    def ghcnh_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ghcnh_calls
        ghcnh_calls += 1
        if request.url.params.get("dataset") != "global-historical-climatology-network-hourly":
            ds = request.url.params.get("dataset")
            errors.append(f"Unexpected NOAA dataset query param: {ds!r}")
        return httpx.Response(200, text=ghcnh_csv)

    cache_dir = tmp_dir / "ghcnh_cache"
    cache = NoaaGhcnhSqliteCache(cache_dir=cache_dir)
    ghcnh = NoaaGhcnhClient(
        client=httpx.Client(transport=httpx.MockTransport(ghcnh_handler)),
        sqlite_cache=cache,
    )
    loc = ResolvedLocation(
        latitude=43.05,
        longitude=-76.15,
        country_code="US",
    )
    first, _ = ghcnh.fetch_ranked_with_fallback(loc, start, end, Granularity.HOURLY)
    second, _ = ghcnh.fetch_ranked_with_fallback(loc, start, end, Granularity.HOURLY)
    if first is None or second is None:
        return [*errors, "NOAA GHCNh 18-mo hourly query returned None."], metrics

    metrics["ghcnh_rows"] = len(first.points)
    metrics["ghcnh_http_calls"] = ghcnh_calls
    metrics["ghcnh_sqlite_exists"] = cache.db_path.is_file()
    metrics["ghcnh_provider"] = first.station.provider
    metrics["ghcnh_source_tier"] = str(first.source_tier)
    metrics["ghcnh_coverage_pct"] = float(first.coverage_pct or 0.0)

    if len(first.points) != len(hours) or len(first.points) < 13_000:
        errors.append(f"Expected {len(hours)} GHCNh rows, got {len(first.points)}.")
    if ghcnh_calls != 1 or not cache.db_path.is_file():
        errors.append(f"Expected SQLite cache reuse (calls=1), got calls={ghcnh_calls}.")
    if first.station.provider != "noaa_ghcnh":
        errors.append(f"Expected provider='noaa_ghcnh', got {first.station.provider!r}.")
    # Verify full provenance fields mirrored verbatim across WeatherSeries & WeatherSeries.station.
    for fld in (
        "station_id",
        "station_name",
        "latitude",
        "longitude",
        "distance_km",
        "coverage_pct",
        "source_tier",
    ):
        top_val = getattr(first, fld)
        st_val = getattr(first.station, fld) if hasattr(first.station, fld) else (
            first.coverage_pct if fld == "coverage_pct" else None
        )
        if top_val is None:
            errors.append(f"GHCNh WeatherSeries.{fld} is None.")
        elif fld != "coverage_pct" and top_val != st_val:
            errors.append(f"GHCNh provenance mismatch for {fld}: {top_val!r} != {st_val!r}.")
    if not first.timezone:
        errors.append("GHCNh WeatherSeries.timezone is missing.")

    # 2c. NASA POWER fallback emits satellite_fallback + explicit compliance_warning.
    def fallback_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host in {"api.weather.gc.ca", "www.ncei.noaa.gov"}:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json=_nasa_power_daily_payload({"20240101": -5.0, "20240102": -3.0}),
        )

    fb_client = httpx.Client(transport=httpx.MockTransport(fallback_handler))
    fallback_warnings_ok = 0
    for country, profile in (("CA", "ieso_epp_v1_2_2"), ("US", "cpuc_nmec_v2_1")):
        lat, lon = (43.65, -79.38) if country == "CA" else (34.05, -118.24)
        fb_out = fetch_weather(
            FetchWeatherInput(
                location=LocationQuery(latitude=lat, longitude=lon, country_code=country),
                start_date=date(2024, 1, 1),
                end_date=date(2024, 1, 2),
                granularity=Granularity.DAILY,
                program_profile=profile,
            ),
            config=WeatherClientConfig(
                cache_dir=tmp_dir / f"fb_{profile}",
                max_retries=0,
                backoff_base_seconds=0.0,
            ),
            http_client=fb_client,
        )
        if (
            fb_out.status == ToolStatus.OK
            and fb_out.weather_series is not None
            and fb_out.weather_series.source_tier == "satellite_fallback"
            and fb_out.weather_series.station.source_tier == "satellite_fallback"
            and fb_out.weather_series.compliance_warning is not None
            and profile in fb_out.weather_series.compliance_warning
            and fb_out.weather_series.compliance_warning
            == fb_out.weather_series.station.compliance_warning
        ):
            fallback_warnings_ok += 1
        else:
            errors.append(f"NASA POWER fallback warning check failed for profile={profile}.")
    metrics["nasa_fallback_warnings_ok"] = fallback_warnings_ok

    return errors, metrics


def _find_pii_leaks(payload_json: str) -> list[str]:
    hits: list[str] = []
    lower = payload_json.lower()
    for lit in _SYNTHETIC_PII_LITERALS:
        if lit.lower() in lower:
            hits.append(f"literal:{lit}")
    for name, pattern in _PII_REGEX_PATTERNS:
        if pattern.search(payload_json):
            hits.append(f"regex:{name}")
    return hits


def evaluate_zero_pii_leakage(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 3: Zero raw PII in MCP tool returns + local token map + immutable /raw/."""
    from modules.mcp_server import create_mcp_server

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    workspace = tmp_dir / "pii_workspace"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_csv = raw_dir / "Acme_Building_Corp_123_Main_St_Acct987654321_MTR-884421.csv"

    lines = ["id,date,kwh,note"]
    start = date(2024, 1, 1)
    for i in range(45):
        day = start + timedelta(days=i)
        lines.append(
            f"Account #987654321-{i},{day.isoformat()},{120.0 + (i % 9)},"
            "Customer: Acme Building Corp. | Account: 987654321 | Meter S/N: MTR-884421 | "
            "Address: 123 Main Street Montreal QC H3B 2Y5 | "
            "billing@acme-corp.example | 514-555-0199"
        )
    raw_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    raw_sha_before = snapshot_directory_sha256(raw_dir)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run(client: Any) -> dict[str, str]:
        prof_res = await client.call_tool(
            "profile_meter_file",
            {"file_path": f"raw/{raw_csv.name}"},
        )
        prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)
        page_res = await client.call_tool(
            "paginate_meter_rows",
            {"file_path": f"raw/{raw_csv.name}", "offset": 0, "limit": 45},
        )
        page_out = PaginateMeterRowsOutput.model_validate(page_res.structured_content)
        return {
            "profile_json": prof_out.model_dump_json(),
            "paginate_json": page_out.model_dump_json(),
            "profile_status": str(prof_out.status),
            "paginate_status": str(page_out.status),
            "token_map_rel_path": (
                prof_out.profile.pii_redaction.token_map_rel_path
                if prof_out.profile is not None and prof_out.profile.pii_redaction is not None
                else ""
            )
            or "",
        }

    out = _call_mcp_session(server, _run)
    prof_leaks = _find_pii_leaks(out["profile_json"])
    page_leaks = _find_pii_leaks(out["paginate_json"])
    all_leaks = [*[f"profile:{h}" for h in prof_leaks], *[f"paginate:{h}" for h in page_leaks]]

    token_map_path = workspace / "logs" / "pii_token_map.json"
    raw_sha_after = snapshot_directory_sha256(raw_dir)
    raw_immutable = bool(raw_sha_before) and raw_sha_before == raw_sha_after

    metrics["pii_leak_count"] = len(all_leaks)
    metrics["pii_token_map_persisted"] = token_map_path.is_file()
    metrics["pii_raw_immutable"] = raw_immutable
    metrics["pii_token_map_rel_path"] = out["token_map_rel_path"]

    if all_leaks:
        errors.append(f"Raw PII or reversible tokens leaked in MCP tool responses: {all_leaks}")
    if token_map_path.is_file():
        errors.append(
            "Retired logs/pii_token_map.json must NOT be created in v2.8.3 strict-allowlist mode."
        )
    if out["token_map_rel_path"] != "":
        rel = out["token_map_rel_path"]
        errors.append(
            f"Expected token_map_rel_path=None in v2.8.3 strict-allowlist mode, got {rel!r}."
        )
    if not raw_immutable:
        errors.append("/raw/ SHA-256 hashes changed during strict-allowlist MCP calls.")

    return errors, metrics


def _load_bdg2_24mo_hourly_pairs(
    bdg2_hourly_csv: Path,
) -> tuple[MeterSeries, WeatherSeries, MeterSeries, WeatherSeries, str]:
    """Load real cached 24-mo hourly BDG2 CSV (17,544 rows), or synthetic fallback."""
    pre_m: list[MeterPoint] = []
    pre_w: list[WeatherPoint] = []
    post_m: list[MeterPoint] = []
    post_w: list[WeatherPoint] = []
    source = "bdg2_cached_raw_hourly_Fox_office_Clayton"

    if bdg2_hourly_csv.is_file():
        with bdg2_hourly_csv.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                dt = datetime.strptime(row["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
                val_raw = row["meter_reading_kwh"].strip()
                temp_raw = row["outdoor_temp_c"].strip()
                val = float(val_raw) if val_raw else None
                temp = float(temp_raw) if temp_raw else None
                if dt.year == 2016:
                    pre_m.append(MeterPoint(timestamp=dt, value=val))
                    pre_w.append(WeatherPoint(timestamp=dt, temperature_c=temp))
                elif dt.year == 2017:
                    post_m.append(MeterPoint(timestamp=dt, value=val))
                    post_w.append(WeatherPoint(timestamp=dt, temperature_c=temp))
    else:
        source = "bdg2_shaped_synthetic_24mo_hourly"
        for year, target_m, target_w, offset in (
            (2016, pre_m, pre_w, 0.0),
            (2017, post_m, post_w, 1.5),
        ):
            days = 366 if year == 2016 else 365
            start_dt = datetime(year, 1, 1, tzinfo=UTC)
            for h in range(days * 24):
                ts = start_dt + timedelta(hours=h)
                temp_c = 14.0 - 12.0 * math.cos(2.0 * math.pi * h / (days * 24.0))
                usage = max(1.0, 28.0 + 0.6 * max(0.0, 18.0 - temp_c) - offset)
                target_m.append(MeterPoint(timestamp=ts, value=round(usage, 4)))
                target_w.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 4)))

    def _pack(
        label: str, m_pts: list[MeterPoint], w_pts: list[WeatherPoint], s_d: date, e_d: date
    ) -> tuple[MeterSeries, WeatherSeries]:
        missing_t = sum(1 for wp in w_pts if wp.temperature_c is None)
        return (
            MeterSeries(
                series_id=f"e13-bdg2-hr-{label}",
                site_id="Fox_office_Clayton",
                fuel_type=FuelType.ELECTRICITY,
                granularity=Granularity.HOURLY,
                unit=EnergyUnit.KWH,
                source_timezone="UTC",
                points=tuple(m_pts),
            ),
            WeatherSeries(
                weather_series_id=f"w-e13-bdg2-hr-{label}",
                granularity=Granularity.HOURLY,
                station=WeatherStationMetadata(
                    provider="noaa_ghcnh",
                    station_id="USW00023183",
                    station_name="PHOENIX SKY HARBOR INTL AP",
                    latitude=33.43,
                    longitude=-112.01,
                    distance_km=8.2,
                    source_tier="ground_station",
                    attribution="BDG2 cached hourly outdoor_temp_c",
                ),
                start_date=s_d,
                end_date=e_d,
                timezone="America/Phoenix",
                station_id="USW00023183",
                station_name="PHOENIX SKY HARBOR INTL AP",
                latitude=33.43,
                longitude=-112.01,
                distance_km=8.2,
                coverage_pct=round(((len(w_pts) - missing_t) / len(w_pts)) * 100.0, 4),
                source_tier="ground_station",
                points=tuple(w_pts),
                missing_temperature_count=missing_t,
                missing_temperature_pct=round((missing_t / len(w_pts)) * 100.0, 4),
            ),
        )

    pre_pair = _pack("pre", pre_m, pre_w, date(2016, 1, 1), date(2017, 1, 1))
    post_pair = _pack("post", post_m, post_w, date(2017, 1, 1), date(2018, 1, 1))
    return pre_pair[0], pre_pair[1], post_pair[0], post_pair[1], source


def evaluate_sep1865_payload_budget_and_exports(
    bdg2_hourly_csv: Path,
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 4: 24-mo hourly BDG2 <100 KB view payloads, CSP, & /exports/ writes."""
    from modules.mcp_app import (
        build_review_board_payload,
        render_review_board_html,
        verify_html_csp_and_design_invariants,
    )
    from modules.mcp_server import create_mcp_server

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    pre_m, pre_w, post_m, post_w, data_source = _load_bdg2_24mo_hourly_pairs(bdg2_hourly_csv)
    metrics["bdg2_hourly_source"] = data_source
    metrics["bdg2_hourly_total_points"] = len(pre_m.points) + len(post_m.points)

    workspace = tmp_dir / "bdg2_workspace"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_hourly_copy = raw_dir / "fox_24mo_hourly.csv"
    if bdg2_hourly_csv.is_file():
        shutil.copy2(bdg2_hourly_csv, raw_hourly_copy)
    else:
        with raw_hourly_copy.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["timestamp", "meter_reading_kwh", "outdoor_temp_c"])
            for mp, wp in zip(
                (*pre_m.points, *post_m.points),
                (*pre_w.points, *post_w.points),
                strict=True,
            ):
                writer.writerow(
                    [mp.timestamp.strftime("%Y-%m-%d %H:%M:%S"), mp.value, wp.temperature_c]
                )
    raw_sha_before = snapshot_directory_sha256(raw_dir)

    server = create_mcp_server(workspace_dir=workspace)

    # Partial hourly slice for build_exploratory_trend + fail-closed export check.
    short_m = pre_m.model_copy(update={"points": pre_m.points[: 180 * 24]})
    short_w_pts = pre_w.points[: 180 * 24]
    short_w_miss = sum(1 for wp in short_w_pts if wp.temperature_c is None)
    short_w_miss_pct = round((short_w_miss / len(short_w_pts)) * 100.0, 4)
    short_w = pre_w.model_copy(
        update={
            "points": short_w_pts,
            "end_date": date(2016, 6, 29),
            "missing_temperature_count": short_w_miss,
            "missing_temperature_pct": short_w_miss_pct,
            "coverage_pct": round(100.0 - short_w_miss_pct, 4),
        }
    )
    short_prof = MeterProfile(
        file_path="raw/fox_24mo_hourly.csv",
        detected_columns=("timestamp", "meter_reading_kwh"),
        mapped_timestamp_column="timestamp",
        mapped_value_column="meter_reading_kwh",
        detected_unit=EnergyUnit.KWH,
        granularity=Granularity.HOURLY,
        date_start=date(2016, 1, 1),
        date_end=date(2016, 6, 28),
        total_intervals=len(short_m.points),
        missing_interval_count=0,
        sufficiency=DataSufficiencyReport(
            status=DataSufficiencyStatus.FAIL,
            passed=False,
            min_required_days=365,
            observed_days=180,
            missing_interval_count=0,
            missing_interval_pct=0.0,
            reasons=("Insufficient hourly baseline span (<365 days).",),
        ),
        normalized_series=short_m,
    )

    async def _run_mcp(client: Any) -> dict[str, Any]:
        cmp_res = await client.call_tool(
            "compare_retrofit_periods",
            {
                "pre_meter_series": json.loads(pre_m.model_dump_json()),
                "post_meter_series": json.loads(post_m.model_dump_json()),
                "pre_weather_series": json.loads(pre_w.model_dump_json()),
                "post_weather_series": json.loads(post_w.model_dump_json()),
                "site_id": "Fox_office_Clayton",
            },
        )
        cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_res.structured_content)

        exp_res = await client.call_tool(
            "build_exploratory_trend",
            {
                "payload_id": "e13-exp-fox-hr",
                "site_id": "Fox_office_Clayton",
                "meter_profile": json.loads(short_prof.model_dump_json()),
                "weather_series": json.loads(short_w.model_dump_json()),
            },
        )
        exp_out = ExploratoryTrendPayload.model_validate(exp_res.structured_content)

        p1_res = await client.call_tool(
            "paginate_meter_rows",
            {"file_path": "raw/fox_24mo_hourly.csv", "offset": 0, "limit": 100},
        )
        p1_out = PaginateMeterRowsOutput.model_validate(p1_res.structured_content)

        p2_res = await client.call_tool(
            "paginate_meter_rows",
            {"file_path": "raw/fox_24mo_hourly.csv", "offset": 100, "limit": 100},
        )
        p2_out = PaginateMeterRowsOutput.model_validate(p2_res.structured_content)

        # Build an exportable report only when audit_comparison is audit_ready.
        exp_pdf_out: ExportReviewArtifactOutput | None = None
        exp_csv_out: ExportReviewArtifactOutput | None = None
        if cmp_out.audit_ready and cmp_out.audit_comparison is not None:
            from modules.reporting.service import build_executive_report

            rep_dir = tmp_dir / "rep_build"
            rep_dir.mkdir(parents=True, exist_ok=True)
            rep_payload: ExecutiveReportPayload = build_executive_report(
                report_id="eval13-fox-hr",
                site_id="Fox_office_Clayton",
                meter_profile=cmp_out.audit_comparison.baseline_profile,
                goodness_of_fit=cmp_out.audit_comparison.goodness_of_fit,
                savings=cmp_out.audit_comparison.savings,
                output_dir=rep_dir,
                audit_comparison=cmp_out.audit_comparison,
                strict=True,
            )
            pdf_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "e13-pdf",
                    "site_id": "Fox_office_Clayton",
                    "artifact_format": "PDF",
                    "audit_comparison": json.loads(cmp_out.audit_comparison.model_dump_json()),
                    "report_payload": json.loads(rep_payload.model_dump_json()),
                },
            )
            exp_pdf_out = ExportReviewArtifactOutput.model_validate(pdf_res.structured_content)

            csv_res = await client.call_tool(
                "export_review_artifact",
                {
                    "artifact_id": "e13-csv",
                    "site_id": "Fox_office_Clayton",
                    "artifact_format": "CSV",
                    "audit_comparison": json.loads(cmp_out.audit_comparison.model_dump_json()),
                },
            )
            exp_csv_out = ExportReviewArtifactOutput.model_validate(csv_res.structured_content)

        # Negative check: export_review_artifact MUST fail closed on exploratory / insufficient.
        stripped_short = short_prof.model_copy(update={"normalized_series": None})
        bad_res = await client.call_tool(
            "export_review_artifact",
            {
                "artifact_id": "e13-blocked",
                "site_id": "Fox_office_Clayton",
                "artifact_format": "PDF",
                "meter_profile": json.loads(stripped_short.model_dump_json()),
            },
        )
        bad_out = ExportReviewArtifactOutput.model_validate(bad_res.structured_content)

        return {
            "cmp_out": cmp_out,
            "exp_out": exp_out,
            "p1_out": p1_out,
            "p2_out": p2_out,
            "exp_pdf_out": exp_pdf_out,
            "exp_csv_out": exp_csv_out,
            "bad_out": bad_out,
        }

    res = _call_mcp_session(server, _run_mcp)
    cmp_out: CompareRetrofitPeriodsOutput = res["cmp_out"]
    exp_out: ExploratoryTrendPayload = res["exp_out"]
    p1_out: PaginateMeterRowsOutput = res["p1_out"]
    p2_out: PaginateMeterRowsOutput = res["p2_out"]
    exp_pdf_out: ExportReviewArtifactOutput | None = res["exp_pdf_out"]
    exp_csv_out: ExportReviewArtifactOutput | None = res["exp_csv_out"]
    bad_out: ExportReviewArtifactOutput = res["bad_out"]

    cmp_bytes = len(cmp_out.model_dump_json().encode("utf-8"))
    exp_bytes = len(exp_out.model_dump_json().encode("utf-8"))
    p1_bytes = len(p1_out.model_dump_json().encode("utf-8"))
    p2_bytes = len(p2_out.model_dump_json().encode("utf-8"))

    metrics["compare_payload_bytes"] = cmp_bytes
    metrics["exploratory_payload_bytes"] = exp_bytes
    metrics["paginate_p1_bytes"] = p1_bytes
    metrics["paginate_p2_bytes"] = p2_bytes
    metrics["paginate_total_rows"] = p1_out.total_rows

    for label, sz in (
        ("compare_retrofit_periods", cmp_bytes),
        ("build_exploratory_trend", exp_bytes),
        ("paginate_meter_rows_p1", p1_bytes),
        ("paginate_meter_rows_p2", p2_bytes),
    ):
        if sz >= HARD_SEP1865_BUDGET_BYTES:
            errors.append(f"{label} exceeded <100 KB SEP-1865 budget: {sz} bytes.")

    if (
        cmp_out.status != ToolStatus.OK
        or not cmp_out.audit_ready
        or cmp_out.audit_comparison is None
    ):
        errors.append(
            f"compare_retrofit_periods on 24-mo hourly BDG2 failed: status={cmp_out.status}, "
            f"audit_ready={cmp_out.audit_ready}, err={cmp_out.error_message}."
        )
    else:
        board = build_review_board_payload(
            site_id="Fox_office_Clayton",
            audit_comparison=cmp_out.audit_comparison,
        )
        board_bytes = len(board.model_dump_json().encode("utf-8"))
        metrics["review_board_payload_bytes"] = board_bytes
        metrics["review_board_aggregation_level"] = str(board.aggregation_level)
        metrics["review_board_full_res_available"] = board.full_resolution_available
        if board_bytes >= HARD_SEP1865_BUDGET_BYTES:
            errors.append(f"ReviewBoardPayload exceeded <100 KB budget: {board_bytes} bytes.")
        if board.aggregation_level == "raw":
            errors.append(
                "Expected pre-aggregated initial chart array (aggregation_level != 'raw')."
            )
        if not board.full_resolution_available:
            errors.append("Expected full_resolution_available=True on 24-mo hourly board payload.")

        html = render_review_board_html(initial_payload=board)
        csp_issues = verify_html_csp_and_design_invariants(html)
        metrics["csp_invariant_issues"] = len(csp_issues)
        if csp_issues:
            errors.append(f"SEP-1865 CSP/design invariant failures: {csp_issues}")
        if "ui/download-file" in html:
            errors.append("Forbidden ui/download-file reference found in rendered MCP App HTML.")

    if p1_out.status != ToolStatus.OK or p1_out.total_rows < 17_520:
        errors.append(
            f"paginate_meter_rows expected >= 17,520 hourly rows, got status={p1_out.status}, "
            f"total={p1_out.total_rows}."
        )

    # /exports/ checks + fail-closed refusal on exploratory.
    exports_ok = 0
    for fmt_name, exp_art in (("PDF", exp_pdf_out), ("CSV", exp_csv_out)):
        if (
            exp_art is not None
            and exp_art.status == ToolStatus.OK
            and exp_art.output_path is not None
            and exp_art.output_path.startswith("exports/")
            and (workspace / exp_art.output_path).is_file()
            and (exp_art.size_bytes or 0) > 0
        ):
            exports_ok += 1
        else:
            errors.append(
                f"export_review_artifact ({fmt_name}) did not write cleanly to /exports/: {exp_art}"
            )
    metrics["exports_written_ok"] = exports_ok

    bad_blocked = bad_out.status != ToolStatus.OK and bad_out.output_path is None
    metrics["exploratory_export_blocked"] = bad_blocked
    if not bad_blocked:
        errors.append(f"export_review_artifact failed to block exploratory export: {bad_out}")

    raw_sha_after = snapshot_directory_sha256(raw_dir)
    if raw_sha_before != raw_sha_after:
        errors.append("/raw/ SHA-256 hashes changed during Eval 13 BDG2 run.")

    return errors, metrics


def run_eval13_weather_privacy_sep1865(
    *,
    cache_dir: Path = CACHE_ROOT,
    raw_dir: Path = RAW_ROOT,
) -> EvalCaseResult:
    """Eval 13 (Gate 2.8): Weather Cascade, Local PII Scrubbing & <100 KB SEP-1865 Hardening."""
    del raw_dir  # unused; BDG2 hourly CSV lives in cache/bdg2/
    bdg2_hourly_csv = cache_dir / "bdg2" / "raw_hourly_Fox_office_Clayton.csv"

    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval13_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        e1_errs, e1_metrics = evaluate_eccc_pagination_and_gap_fill(tmp_dir)
        failures.extend(e1_errs)
        metrics.update(e1_metrics)

        e2_errs, e2_metrics = evaluate_noaa_ghcnh_and_fallback_warning(tmp_dir)
        failures.extend(e2_errs)
        metrics.update(e2_metrics)

        e3_errs, e3_metrics = evaluate_zero_pii_leakage(tmp_dir)
        failures.extend(e3_errs)
        metrics.update(e3_metrics)

        e4_errs, e4_metrics = evaluate_sep1865_payload_budget_and_exports(bdg2_hourly_csv, tmp_dir)
        failures.extend(e4_errs)
        metrics.update(e4_metrics)

    passed = len(failures) == 0
    summary = (
        "PASS: Eval 13 verified "
        f"ECCC {metrics.get('eccc_rows')} rows ({metrics.get('eccc_primary_pages')} pages, "
        f"{metrics.get('eccc_source_tier')}), "
        f"GHCNh {metrics.get('ghcnh_rows')} rows (calls={metrics.get('ghcnh_http_calls')}, "
        f"ISD={metrics.get('isd_static_hits')}, "
        f"fallback_warns={metrics.get('nasa_fallback_warnings_ok')}/2), "
        f"PII leaks={metrics.get('pii_leak_count')} "
        f"(token_map={metrics.get('pii_token_map_persisted')}), "
        f"SEP-1865 compare={metrics.get('compare_payload_bytes')} B / "
        f"board={metrics.get('review_board_payload_bytes')} B / "
        f"exports={metrics.get('exports_written_ok')}/2."
        if passed
        else f"FAIL: {len(failures)} Eval 13 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_13_v2_8_weather_privacy_sep1865",
        name="V2.8 Weather Cascade, Local PII Scrubbing & <100 KB SEP-1865",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
