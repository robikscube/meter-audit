"""Unit and MCP integration tests for v2.7.1 Location-Aware Program Profile Routing."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from mcp import Client

from contracts import (
    CompareRetrofitPeriodsOutput,
    EnergyUnit,
    FuelType,
    Granularity,
    LocationQuery,
    MeterPoint,
    MeterSeries,
    ProfileMeterFileOutput,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from contracts.tests.factories import make_meter_profile, make_weather_series
from modules.mcp_server import create_mcp_server
from modules.mcp_server.jurisdiction import (
    build_jurisdiction_profile_hint,
    suggest_profiles_for_jurisdiction,
)


@pytest.mark.parametrize(
    ("country", "region", "expected"),
    [
        ("CA", "ON", ("ieso_epp_v1_2_2", "ieso_xlerate_v3_2")),
        ("CA", "QC", ("hq_sge_sem",)),
        ("CA", "NS", ("ens_p4p",)),
        ("US", "CA", ("cpuc_nmec_v2_1",)),
        ("CA", "BC", ()),
        ("US", "NY", ()),
        ("UNKNOWN", None, ()),
    ],
)
def test_region_to_profile_mapping(
    country: str,
    region: str | None,
    expected: tuple[str, ...],
) -> None:
    assert suggest_profiles_for_jurisdiction(country, region) == expected  # type: ignore[arg-type]


def test_build_hint_from_weather_station_and_utility_headers() -> None:
    qc_station = WeatherStationMetadata(
        provider="eccc_geomet",
        station_id="7025250",
        latitude=45.47,
        longitude=-73.74,
        attribution="ECCC MSC GeoMet — Montreal/Pierre Elliott Trudeau Intl, QC",
    )
    qc_weather = make_weather_series().model_copy(update={"station": qc_station})
    qc_hint = build_jurisdiction_profile_hint(weather_series=(qc_weather,))
    assert qc_hint.country == "CA"
    assert qc_hint.region == "QC"
    assert qc_hint.source == "weather_station"
    assert qc_hint.suggested_profiles == ("hq_sge_sem",)
    assert qc_hint.fallback_profile == "ashrae_14_2023"
    assert qc_hint.requires_user_confirmation is True

    ca_station = WeatherStationMetadata(
        provider="noaa_ncei",
        station_id="USW00023234",
        latitude=37.62,
        longitude=-122.38,
        attribution="NOAA NCEI — SAN FRANCISCO INTERNATIONAL AIRPORT, CA US",
    )
    ca_weather = make_weather_series().model_copy(update={"station": ca_station})
    ca_hint = build_jurisdiction_profile_hint(weather_series=(ca_weather,))
    assert ca_hint.country == "US"
    assert ca_hint.region == "CA"
    assert ca_hint.source == "weather_station"
    assert ca_hint.suggested_profiles == ("cpuc_nmec_v2_1",)

    on_profile = make_meter_profile().model_copy(
        update={"detected_columns": ("billing_date", "hydro_one_kwh")}
    )
    on_hint = build_jurisdiction_profile_hint(meter_profiles=(on_profile,))
    assert on_hint.country == "CA"
    assert on_hint.region == "ON"
    assert on_hint.source == "utility_header"
    assert on_hint.suggested_profiles == ("ieso_epp_v1_2_2", "ieso_xlerate_v3_2")


def test_postal_code_derives_region_without_leaking_pii() -> None:
    loc = LocationQuery(postal_code="M5V 2T6", country_code="CA")
    hint = build_jurisdiction_profile_hint(location=loc)
    assert hint.country == "CA"
    assert hint.region == "ON"
    assert hint.source == "user_input"
    assert hint.suggested_profiles == ("ieso_epp_v1_2_2", "ieso_xlerate_v3_2")
    dumped = hint.model_dump_json()
    assert "M5V" not in dumped
    assert "2T6" not in dumped

    ns_loc = LocationQuery(postal_code="B3H 4R2", country_code="CA")
    ns_hint = build_jurisdiction_profile_hint(location=ns_loc)
    assert ns_hint.country == "CA"
    assert ns_hint.region == "NS"
    assert ns_hint.suggested_profiles == ("ens_p4p",)

    us_ca_loc = LocationQuery(postal_code="94107", country_code="US")
    us_ca_hint = build_jurisdiction_profile_hint(location=us_ca_loc)
    assert us_ca_hint.country == "US"
    assert us_ca_hint.region == "CA"
    assert us_ca_hint.suggested_profiles == ("cpuc_nmec_v2_1",)
    assert "94107" not in us_ca_hint.model_dump_json()


def test_unknown_region_fallback() -> None:
    hint = build_jurisdiction_profile_hint()
    assert hint.country == "UNKNOWN"
    assert hint.region is None
    assert hint.source == "none"
    assert hint.suggested_profiles == ()
    assert hint.fallback_profile == "ashrae_14_2023"
    assert hint.requires_user_confirmation is True

    ny_hint = build_jurisdiction_profile_hint(country_code="US", region_code="NY")
    assert ny_hint.country == "US"
    assert ny_hint.region == "NY"
    assert ny_hint.suggested_profiles == ()
    assert ny_hint.fallback_profile == "ashrae_14_2023"


def _make_daily_pair(
    *,
    start_year: int,
    savings_factor: float = 1.0,
    station: WeatherStationMetadata,
) -> tuple[MeterSeries, WeatherSeries]:
    start = date(start_year, 1, 1)
    m_pts: list[MeterPoint] = []
    w_pts: list[WeatherPoint] = []
    for i in range(365):
        day = start + timedelta(days=i)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        temp_c = 10.0 - 16.0 * math.cos(2.0 * math.pi * (i - 15) / 365.0)
        heating = max(0.0, 18.0 - temp_c)
        kwh = (110.0 + 9.5 * heating) * savings_factor + (i % 3) * 0.5
        m_pts.append(MeterPoint(timestamp=ts, value=round(kwh, 3)))
        w_pts.append(WeatherPoint(timestamp=ts, temperature_c=round(temp_c, 2)))
    meter = MeterSeries(
        series_id=f"m-{start_year}",
        site_id="site-on-test",
        fuel_type=FuelType.ELECTRICITY,
        unit=EnergyUnit.KWH,
        granularity=Granularity.DAILY,
        source_timezone="UTC",
        points=tuple(m_pts),
    )
    weather = WeatherSeries(
        weather_series_id=f"w-{start_year}",
        granularity=Granularity.DAILY,
        station=station,
        start_date=start,
        end_date=start + timedelta(days=364),
        points=tuple(w_pts),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
    )
    return meter, weather


def test_mcp_profile_and_compare_emit_hint_without_silently_overriding_profile(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "ontario_daily.csv"
    lines = ["date,hydro_one_kwh"]
    start = date(2023, 1, 1)
    for i in range(365):
        day = start + timedelta(days=i)
        lines.append(f"{day.isoformat()},{150.0 + (i % 5)}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    server = create_mcp_server(artifact_dir=tmp_path / "models", workspace_dir=tmp_path)

    on_station = WeatherStationMetadata(
        provider="eccc_geomet",
        station_id="6158731",
        latitude=43.68,
        longitude=-79.63,
        attribution="ECCC MSC GeoMet — Toronto Pearson Intl, ON",
    )
    pre_m, pre_w = _make_daily_pair(start_year=2023, savings_factor=1.0, station=on_station)
    post_m, post_w = _make_daily_pair(start_year=2024, savings_factor=0.82, station=on_station)

    async def _run() -> None:
        async with Client(server) as client:
            # 1. profile_meter_file emits advisory ON hint in both structuredContent & text content
            prof_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": str(csv_path)},
            )
            assert prof_res.structured_content is not None
            prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)
            assert prof_out.jurisdiction_hint is not None
            assert prof_out.jurisdiction_hint.country == "CA"
            assert prof_out.jurisdiction_hint.region == "ON"
            assert prof_out.jurisdiction_hint.source == "utility_header"
            assert prof_out.jurisdiction_hint.suggested_profiles == (
                "ieso_epp_v1_2_2",
                "ieso_xlerate_v3_2",
            )
            assert prof_out.jurisdiction_hint.requires_user_confirmation is True
            # Echoed in text content block for non-structured clients
            assert prof_res.content
            text_payload = getattr(prof_res.content[0], "text", "")
            assert "jurisdiction_hint" in text_payload
            assert "ieso_epp_v1_2_2" in text_payload

            # 2. compare_retrofit_periods with default profile keeps ashrae_14_2023 (no silent
            #    override) while advising ON profiles with requires_user_confirmation=True
            cmp_default_res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_m.model_dump_json()),
                    "post_meter_series": json.loads(post_m.model_dump_json()),
                    "pre_weather_series": json.loads(pre_w.model_dump_json()),
                    "post_weather_series": json.loads(post_w.model_dump_json()),
                    "site_id": "site-on-test",
                },
            )
            assert cmp_default_res.structured_content is not None
            cmp_default = CompareRetrofitPeriodsOutput.model_validate(
                cmp_default_res.structured_content
            )
            assert cmp_default.audit_ready is True
            assert cmp_default.audit_comparison is not None
            verdict_default = cmp_default.audit_comparison.goodness_of_fit.program_verdict
            assert verdict_default is not None
            assert verdict_default.profile_id == "ashrae_14_2023"
            assert cmp_default.jurisdiction_hint is not None
            assert cmp_default.jurisdiction_hint.region == "ON"
            assert cmp_default.jurisdiction_hint.suggested_profiles == (
                "ieso_epp_v1_2_2",
                "ieso_xlerate_v3_2",
            )
            assert cmp_default.jurisdiction_hint.requires_user_confirmation is True

            # 3. compare_retrofit_periods with explicit program_profile respects it verbatim
            #    and marks requires_user_confirmation=False
            cmp_explicit_res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_meter_series": json.loads(pre_m.model_dump_json()),
                    "post_meter_series": json.loads(post_m.model_dump_json()),
                    "pre_weather_series": json.loads(pre_w.model_dump_json()),
                    "post_weather_series": json.loads(post_w.model_dump_json()),
                    "site_id": "site-on-test",
                    "program_profile": "hq_sge_sem",
                },
            )
            assert cmp_explicit_res.structured_content is not None
            cmp_explicit = CompareRetrofitPeriodsOutput.model_validate(
                cmp_explicit_res.structured_content
            )
            assert cmp_explicit.audit_comparison is not None
            verdict_explicit = cmp_explicit.audit_comparison.goodness_of_fit.program_verdict
            assert verdict_explicit is not None
            assert verdict_explicit.profile_id == "hq_sge_sem"
            assert cmp_explicit.jurisdiction_hint is not None
            assert cmp_explicit.jurisdiction_hint.region == "ON"
            assert cmp_explicit.jurisdiction_hint.requires_user_confirmation is False

    asyncio.run(_run())
