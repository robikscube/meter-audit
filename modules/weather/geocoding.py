"""US ZIP and Canadian postal/FSA geocoding with local caching."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from contracts import LocationQuery
from modules.weather.cache import WeatherFileCache
from modules.weather.errors import LocationResolutionError

ZIPPOPOTAM_BASE_URL = "https://api.zippopotam.us"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
DEFAULT_USER_AGENT = "meter-audit/0.1.0 (automated-mv2-weather)"

_US_ZIP_RE = re.compile(r"^(\d{5})(?:-\d{4})?$")
_CA_FSA_RE = re.compile(r"^([ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z])$")
_CA_FULL_RE = re.compile(r"^([ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z])[ -]?(\d[ABCEGHJ-NPRSTV-Z]\d)$")
_GENERIC_POSTAL_RE = re.compile(r"^[A-Z0-9][A-Z0-9 -]*$")

GeocodeSource = Literal["direct_coordinates", "zippopotam", "nominatim"]


@dataclass(frozen=True, slots=True)
class ResolvedLocation:
    """Normalized geographic coordinates resolved from a LocationQuery."""

    latitude: float
    longitude: float
    country_code: str
    postal_code: str | None = None
    place_name: str | None = None
    source: GeocodeSource = "direct_coordinates"


def normalize_postal_code(postal_code: str, country_code: str) -> tuple[str, str]:
    """Validate and normalize a postal/ZIP code.

    Returns ``(zippopotam_lookup_code, canonical_full_code)``.
    """
    cc = country_code.strip().upper()
    raw = postal_code.strip().upper()
    if not raw:
        raise LocationResolutionError("Postal/ZIP code must not be empty.")

    if cc == "US":
        match = _US_ZIP_RE.fullmatch(raw)
        if not match:
            raise LocationResolutionError(
                f"Invalid US ZIP code '{postal_code}'. "
                "Expected 5-digit ZIP or ZIP+4 (e.g. '13210')."
            )
        zip5 = match.group(1)
        return zip5, zip5

    if cc == "CA":
        full_match = _CA_FULL_RE.fullmatch(raw)
        if full_match:
            fsa, ldu = full_match.group(1), full_match.group(2)
            return fsa, f"{fsa} {ldu}"
        fsa_match = _CA_FSA_RE.fullmatch(raw)
        if fsa_match:
            fsa = fsa_match.group(1)
            return fsa, fsa
        raise LocationResolutionError(
            f"Invalid Canadian postal code '{postal_code}'. "
            "Expected a valid 3-character FSA (e.g. 'M5V') or 6-character code (e.g. 'M5V 3L9')."
        )

    cleaned = " ".join(raw.split())
    if not _GENERIC_POSTAL_RE.fullmatch(cleaned):
        raise LocationResolutionError(f"Invalid postal code '{postal_code}' for country '{cc}'.")
    return cleaned, cleaned


def _parse_coord(raw: object, label: str, low: float, high: float) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value) or value < low or value > high:
        raise LocationResolutionError(f"Geocoded {label} out of valid bounds [{low}, {high}].")
    return value


def _try_zippopotam(
    *,
    client: httpx.Client,
    country_code: str,
    lookup_code: str,
    canonical_code: str,
    user_agent: str,
) -> ResolvedLocation | None:
    url = f"{ZIPPOPOTAM_BASE_URL}/{country_code.lower()}/{lookup_code}"
    try:
        response = client.get(url, headers={"User-Agent": user_agent})
    except httpx.TransportError:
        return None

    if response.status_code != 200:
        return None

    try:
        payload = response.json()
    except ValueError:
        return None

    if not isinstance(payload, dict):
        return None
    places = payload.get("places")
    if not isinstance(places, list) or not places:
        return None
    first = places[0]
    if not isinstance(first, dict):
        return None

    lat = _parse_coord(first.get("latitude"), "latitude", -90.0, 90.0)
    lon = _parse_coord(first.get("longitude"), "longitude", -180.0, 180.0)
    if lat is None or lon is None:
        return None

    place_raw = first.get("place name")
    place_name = place_raw.strip() if isinstance(place_raw, str) and place_raw.strip() else None
    return ResolvedLocation(
        latitude=lat,
        longitude=lon,
        country_code=country_code,
        postal_code=canonical_code,
        place_name=place_name,
        source="zippopotam",
    )


def _try_nominatim(
    *,
    client: httpx.Client,
    country_code: str,
    canonical_code: str,
    user_agent: str,
) -> ResolvedLocation | None:
    params = {
        "postalcode": canonical_code,
        "countrycodes": country_code.lower(),
        "format": "jsonv2",
        "limit": "1",
    }
    try:
        response = client.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers={"User-Agent": user_agent},
        )
    except httpx.TransportError:
        return None

    if response.status_code != 200:
        return None

    try:
        payload = response.json()
    except ValueError:
        return None

    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    if not isinstance(first, dict):
        return None

    lat = _parse_coord(first.get("lat"), "latitude", -90.0, 90.0)
    lon = _parse_coord(first.get("lon"), "longitude", -180.0, 180.0)
    if lat is None or lon is None:
        return None

    display_raw = first.get("display_name")
    place_name = (
        display_raw.strip() if isinstance(display_raw, str) and display_raw.strip() else None
    )
    return ResolvedLocation(
        latitude=lat,
        longitude=lon,
        country_code=country_code,
        postal_code=canonical_code,
        place_name=place_name,
        source="nominatim",
    )


def _from_cache(cached: dict[str, Any], country_code: str, canonical_code: str) -> ResolvedLocation:
    lat = _parse_coord(cached.get("latitude"), "latitude", -90.0, 90.0)
    lon = _parse_coord(cached.get("longitude"), "longitude", -180.0, 180.0)
    if lat is None or lon is None:
        raise LocationResolutionError(
            f"Corrupted cached geocode entry for {country_code}:{canonical_code}."
        )
    raw_source = cached.get("source")
    source: GeocodeSource
    if raw_source == "nominatim":
        source = "nominatim"
    elif raw_source == "zippopotam":
        source = "zippopotam"
    else:
        source = "direct_coordinates"
    place_raw = cached.get("place_name")
    place_name = place_raw if isinstance(place_raw, str) and place_raw else None
    return ResolvedLocation(
        latitude=lat,
        longitude=lon,
        country_code=country_code,
        postal_code=canonical_code,
        place_name=place_name,
        source=source,
    )


def resolve_location(
    location: LocationQuery,
    *,
    client: httpx.Client,
    cache: WeatherFileCache | None = None,
    user_agent: str = DEFAULT_USER_AGENT,
) -> ResolvedLocation:
    """Resolve a LocationQuery into concrete latitude/longitude coordinates."""
    if location.latitude is not None and location.longitude is not None:
        return ResolvedLocation(
            latitude=location.latitude,
            longitude=location.longitude,
            country_code=location.country_code,
            postal_code=location.postal_code,
            place_name=None,
            source="direct_coordinates",
        )

    assert location.postal_code is not None
    lookup_code, canonical_code = normalize_postal_code(location.postal_code, location.country_code)

    cache_key: str | None = None
    if cache is not None:
        cache_key = cache.make_key(
            "geocode",
            {"country_code": location.country_code, "postal_code": canonical_code},
        )
        cached = cache.get("geocode", cache_key)
        if cached is not None:
            try:
                return _from_cache(cached, location.country_code, canonical_code)
            except LocationResolutionError:
                pass

    resolved = _try_zippopotam(
        client=client,
        country_code=location.country_code,
        lookup_code=lookup_code,
        canonical_code=canonical_code,
        user_agent=user_agent,
    )
    if resolved is None:
        resolved = _try_nominatim(
            client=client,
            country_code=location.country_code,
            canonical_code=canonical_code,
            user_agent=user_agent,
        )

    if resolved is None:
        raise LocationResolutionError(
            f"Unable to geocode postal code '{canonical_code}' ({location.country_code}). "
            "Verify the code or provide explicit latitude and longitude."
        )

    if cache is not None and cache_key is not None:
        cache.set(
            "geocode",
            cache_key,
            {
                "latitude": resolved.latitude,
                "longitude": resolved.longitude,
                "country_code": resolved.country_code,
                "postal_code": resolved.postal_code,
                "place_name": resolved.place_name,
                "source": resolved.source,
            },
        )
    return resolved
