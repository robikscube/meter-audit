"""Unit tests for PVGIS TMY API and local NREL TMY3 / EPW file loaders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from contracts import (
    CalculateSavingsInput,
    DetectNreInput,
    Granularity,
    LocationQuery,
    ToolStatus,
)
from contracts.tests.factories import make_meter_series
from modules.weather import (
    WeatherClientConfig,
    WeatherProviderError,
    fetch_tmy_weather,
    load_epw_file,
    load_local_tmy_file,
    load_tmy3_file,
)


def _make_pvgis_payload(
    *,
    latitude: float = 43.0481,
    longitude: float = -76.1474,
    elevation: float = 122.0,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    # Build two full days across Jan and Feb plus missing sentinel on Jan 2 hour 00.
    for month, day, temp in [(1, 1, 0.0), (1, 2, 2.0), (2, 1, 5.0)]:
        for hour in range(24):
            t2m: float = 99.9 if (month == 1 and day == 2 and hour == 0) else temp + (hour % 2)
            rows.append(
                {
                    "time(UTC)": f"2015{month:02d}{day:02d}:{hour:02d}10",
                    "T2m": t2m,
                }
            )
    return {
        "inputs": {
            "location": {
                "latitude": latitude,
                "longitude": longitude,
                "elevation": elevation,
            }
        },
        "outputs": {"tmy_hourly": rows},
    }


def test_pvgis_tmy_daily_and_monthly_and_cache(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.host == "re.jrc.ec.europa.eu"
        assert request.url.path == "/api/v5_2/tmy"
        assert request.url.params["outputformat"] == "json"
        return httpx.Response(200, json=_make_pvgis_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = WeatherClientConfig(cache_dir=tmp_path)
    loc = LocationQuery(latitude=43.0481, longitude=-76.1474, country_code="US")

    daily_out = fetch_tmy_weather(
        loc, granularity=Granularity.DAILY, config=cfg, http_client=client
    )
    monthly_out = fetch_tmy_weather(
        loc, granularity=Granularity.MONTHLY, config=cfg, http_client=client
    )

    assert calls == 1  # second call served from disk cache
    assert daily_out.status == ToolStatus.OK
    assert daily_out.weather_series is not None
    d_series = daily_out.weather_series
    assert d_series.is_tmy is True
    assert d_series.station.provider == "pvgis_tmy"
    assert d_series.station.elevation_m == 122.0
    assert len(d_series.points) == 365
    assert d_series.points[0].temperature_c == pytest.approx(0.5)
    # Jan 2 has 11 even hours (2.0) and 12 odd hours (3.0) after scrubbing 99.9 at hour 0
    assert d_series.points[1].temperature_c == pytest.approx(round((11 * 2.0 + 12 * 3.0) / 23, 4))
    assert d_series.points[2].temperature_c is None

    assert monthly_out.status == ToolStatus.OK
    assert monthly_out.weather_series is not None
    m_series = monthly_out.weather_series
    assert m_series.is_tmy is True
    assert m_series.station.provider == "pvgis_tmy"
    assert len(m_series.points) == 12
    assert m_series.points[0].temperature_c is not None
    assert m_series.points[1].temperature_c == pytest.approx(5.5)
    assert m_series.points[2].temperature_c is None


def test_load_tmy3_file_daily_and_monthly(tmp_path: Path) -> None:
    tmy3_path = tmp_path / "725190TYA.CSV"
    lines = [
        '725190,"SYRACUSE HANCOCK INTL AP",NY,-5.0,43.117,-76.100,124',
        "Date (MM/DD/YYYY),Time (HH:MM),GHI (W/m^2),Dry-bulb (C),Dry-bulb source,Dry-bulb unc",
        "01/01/2005,01:00,0,-2.0,A,7",
        "01/01/2005,24:00,0,0.0,A,7",
        "01/02/2005,01:00,0,99.9,A,7",  # missing sentinel must be scrubbed
        "02/01/2005,01:00,0,4.0,A,7",
    ]
    tmy3_path.write_text("\n".join(lines), encoding="utf-8")

    daily = load_tmy3_file(tmy3_path, granularity=Granularity.DAILY)
    assert daily.is_tmy is True
    assert daily.station.provider == "tmy3_local"
    assert daily.station.station_id == "TMY3-725190"
    assert daily.station.elevation_m == 124.0
    assert len(daily.points) == 365
    assert daily.points[0].temperature_c == pytest.approx(-1.0)
    assert daily.points[1].temperature_c is None  # only hour was sentinel 99.9
    assert daily.points[31].temperature_c == pytest.approx(4.0)  # Feb 1

    monthly = load_local_tmy_file(tmy3_path, granularity=Granularity.MONTHLY)
    assert monthly.is_tmy is True
    assert monthly.station.provider == "tmy3_local"
    assert len(monthly.points) == 12
    assert monthly.points[0].temperature_c == pytest.approx(-1.0)
    assert monthly.points[1].temperature_c == pytest.approx(4.0)
    assert monthly.points[2].temperature_c is None


def test_load_epw_file_dry_bulb_column_7(tmp_path: Path) -> None:
    epw_path = tmp_path / "ottawa.epw"
    lines = [
        "LOCATION,Ottawa,ON,CAN,CWEC,716280,45.32,-75.67,-5.0,114.0",
        "DESIGN CONDITIONS,0",
        "TYPICAL/EXTREME PERIODS,0",
        "GROUND TEMPERATURES,0",
        "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
        "COMMENTS 1,Synthetic unit test header",
        "COMMENTS 2,EPW format test",
        "DATA PERIODS,1,1,Data,Sunday,1/1,12/31",
        "2005,1,1,1,0,?, -8.0,0,0,0",
        "2005,1,1,2,0,?, -6.0,0,0,0",
        "2005,1,2,1,0,?, 99.9,0,0,0",
        "2005,6,15,12,0,?, 22.5,0,0,0",
    ]
    epw_path.write_text("\n".join(lines), encoding="utf-8")

    out = fetch_tmy_weather(tmy_file_path=epw_path, granularity=Granularity.MONTHLY)
    assert out.status == ToolStatus.OK
    assert out.weather_series is not None
    series = out.weather_series
    assert series.is_tmy is True
    assert series.station.provider == "tmy3_local"
    assert series.station.station_id == "EPW-716280"
    assert series.station.elevation_m == 114.0
    assert series.points[0].temperature_c == pytest.approx(-7.0)
    assert series.points[5].temperature_c == pytest.approx(22.5)

    daily = load_epw_file(epw_path, granularity=Granularity.DAILY)
    assert daily.points[0].temperature_c == pytest.approx(-7.0)
    assert daily.points[1].temperature_c is None


def test_tmy_cannot_be_used_in_calculate_savings_or_detect_nre(tmp_path: Path) -> None:
    epw_path = tmp_path / "sample.epw"
    epw_path.write_text(
        "\n".join(
            [
                "LOCATION,Toronto,ON,CAN,CWEC,716240,43.68,-79.63,-5.0,173.0",
                "DESIGN CONDITIONS,0",
                "TYPICAL/EXTREME PERIODS,0",
                "GROUND TEMPERATURES,0",
                "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
                "COMMENTS 1,Test",
                "COMMENTS 2,Test",
                "DATA PERIODS,1,1,Data,Sunday,1/1,12/31",
                "2005,1,1,1,0,?,-3.0,0,0,0",
                "2005,2,1,1,0,?,-1.0,0,0,0",
            ]
        ),
        encoding="utf-8",
    )
    tmy_monthly = load_local_tmy_file(epw_path, granularity=Granularity.MONTHLY)
    assert tmy_monthly.is_tmy is True

    meter = make_meter_series(granularity=Granularity.MONTHLY)
    with pytest.raises(ValidationError, match="TMY weather series"):
        CalculateSavingsInput(
            baseline_model_id="bm-1",
            post_meter_series=meter,
            post_weather_series=tmy_monthly,
        )
    with pytest.raises(ValidationError, match="TMY weather series"):
        DetectNreInput(
            baseline_model_id="bm-1",
            post_meter_series=meter,
            post_weather_series=tmy_monthly,
        )


def test_tmy_validation_and_bad_extension(tmp_path: Path) -> None:
    out = fetch_tmy_weather()
    assert out.status == ToolStatus.VALIDATION_ERROR

    bad_path = tmp_path / "weather.txt"
    bad_path.write_text("not tmy", encoding="utf-8")
    with pytest.raises(WeatherProviderError, match="Unsupported"):
        load_local_tmy_file(bad_path)
