"""Unit tests for US ZIP and Canadian postal/FSA geocoding."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from contracts import LocationQuery
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import LocationResolutionError
from modules.weather.geocoding import normalize_postal_code, resolve_location
from modules.weather.tests.conftest import make_nominatim_payload, make_zippopotam_payload


def test_direct_coordinates_skip_http(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = WeatherFileCache(cache_dir=tmp_path)
    resolved = resolve_location(
        LocationQuery(latitude=45.4215, longitude=-75.6972, country_code="CA"),
        client=client,
        cache=cache,
    )
    assert resolved.source == "direct_coordinates"
    assert resolved.latitude == 45.4215
    assert resolved.longitude == -75.6972
    assert calls == 0


@pytest.mark.parametrize(
    ("postal_code", "country_code", "expected"),
    [
        ("13210", "US", ("13210", "13210")),
        (" 13210-1234 ", "US", ("13210", "13210")),
        ("M5V 3L9", "CA", ("M5V", "M5V 3L9")),
        ("k1a0a6", "CA", ("K1A", "K1A 0A6")),
        (" h3a ", "CA", ("H3A", "H3A")),
    ],
)
def test_normalize_postal_code_valid(
    postal_code: str,
    country_code: str,
    expected: tuple[str, str],
) -> None:
    assert normalize_postal_code(postal_code, country_code) == expected


@pytest.mark.parametrize(
    ("postal_code", "country_code"),
    [
        ("ABCDE", "US"),
        ("123", "US"),
        ("99999", "CA"),
        ("D1A 1A1", "CA"),  # D is invalid in Canada Post position 1
        ("F5V 3L9", "CA"),  # F is invalid in position 1
        ("M5V-3L", "CA"),
    ],
)
def test_normalize_postal_code_invalid(postal_code: str, country_code: str) -> None:
    with pytest.raises(LocationResolutionError):
        normalize_postal_code(postal_code, country_code)


def test_us_zip_lookup_and_cache_hit(tmp_path: Path) -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(
            200,
            json=make_zippopotam_payload(
                post_code="13210",
                country="United States",
                place_name="Syracuse",
                latitude=43.0384,
                longitude=-76.1269,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = WeatherFileCache(cache_dir=tmp_path)
    query = LocationQuery(postal_code="13210-4400", country_code="US")

    first = resolve_location(query, client=client, cache=cache)
    second = resolve_location(query, client=client, cache=cache)

    assert first == second
    assert first.source == "zippopotam"
    assert first.postal_code == "13210"
    assert first.place_name == "Syracuse"
    assert requested_urls == ["https://api.zippopotam.us/us/13210"]


def test_canadian_postal_uses_fsa_for_zippopotam(tmp_path: Path) -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(
            200,
            json=make_zippopotam_payload(
                post_code="M5V",
                country="Canada",
                place_name="Toronto",
                latitude=43.6426,
                longitude=-79.3871,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = WeatherFileCache(cache_dir=tmp_path)
    resolved = resolve_location(
        LocationQuery(postal_code="M5V 3L9", country_code="CA"),
        client=client,
        cache=cache,
    )

    assert resolved.source == "zippopotam"
    assert resolved.postal_code == "M5V 3L9"
    assert resolved.country_code == "CA"
    assert requested_urls == ["https://api.zippopotam.us/ca/M5V"]


def test_nominatim_fallback_when_zippopotam_404(tmp_path: Path) -> None:
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "api.zippopotam.us":
            return httpx.Response(404)
        assert request.url.params["postalcode"] == "K1A 0A6"
        assert request.url.params["countrycodes"] == "ca"
        assert "meter-audit" in request.headers.get("User-Agent", "")
        return httpx.Response(
            200,
            json=make_nominatim_payload(
                display_name="Ottawa, Ontario, Canada",
                latitude=45.4236,
                longitude=-75.7009,
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = WeatherFileCache(cache_dir=tmp_path)
    resolved = resolve_location(
        LocationQuery(postal_code="k1a0a6", country_code="CA"),
        client=client,
        cache=cache,
    )

    assert seen_hosts == ["api.zippopotam.us", "nominatim.openstreetmap.org"]
    assert resolved.source == "nominatim"
    assert resolved.latitude == 45.4236
    assert resolved.longitude == -75.7009


def test_unresolvable_postal_raises_location_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.zippopotam.us":
            return httpx.Response(404)
        return httpx.Response(200, json=[])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cache = WeatherFileCache(cache_dir=tmp_path)
    with pytest.raises(LocationResolutionError, match="Unable to geocode"):
        resolve_location(
            LocationQuery(postal_code="99999", country_code="US"),
            client=client,
            cache=cache,
        )
