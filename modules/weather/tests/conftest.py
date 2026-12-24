"""Pytest configuration and reusable mock payload builders for weather tests."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Register the `integration` marker locally without touching pyproject.toml."""
    config.addinivalue_line(
        "markers",
        "integration: live external HTTP smoke test (skipped by default; run with -m integration)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip @pytest.mark.integration tests unless explicitly opted in."""
    if os.environ.get("RUN_LIVE_WEATHER_TESTS") == "1":
        return
    markexpr = str(getattr(config.option, "markexpr", "") or "").strip()
    if "integration" in markexpr and "not integration" not in markexpr:
        return
    skip_marker = pytest.mark.skip(
        reason="Skipped live integration test (run with -m integration or RUN_LIVE_WEATHER_TESTS=1)"
    )
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_marker)


def make_nasa_power_payload(
    t2m: Mapping[str, float | int | None],
    *,
    latitude: float = 43.0481,
    longitude: float = -76.1474,
    elevation_m: float | None = 120.5,
    fill_value: float = -999.0,
) -> dict[str, Any]:
    """Build a realistic NASA POWER temporal point JSON payload."""
    coords: list[float] = [longitude, latitude]
    if elevation_m is not None:
        coords.append(elevation_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": coords},
        "properties": {"parameter": {"T2M": dict(t2m)}},
        "header": {"title": "NASA/POWER", "fill_value": fill_value},
    }


def make_zippopotam_payload(
    *,
    post_code: str,
    country: str,
    place_name: str,
    latitude: float,
    longitude: float,
) -> dict[str, Any]:
    """Build a Zippopotam.us lookup response."""
    return {
        "post code": post_code,
        "country": country,
        "places": [
            {
                "place name": place_name,
                "latitude": str(latitude),
                "longitude": str(longitude),
            }
        ],
    }


def make_nominatim_payload(
    *,
    display_name: str,
    latitude: float,
    longitude: float,
) -> list[dict[str, Any]]:
    """Build an OSM Nominatim search response."""
    return [
        {
            "display_name": display_name,
            "lat": str(latitude),
            "lon": str(longitude),
        }
    ]
