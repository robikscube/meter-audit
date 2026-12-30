"""Advisory, non-PII jurisdiction-to-program-profile hint routing for MCP server tools (v2.7.1).

Strictly region-level metadata only:
- Derives `(country, region)` from already-available non-PII signals (`user_input`,
  `weather_station` metadata, or `utility_header` column/HHV tokens).
- Never retains street addresses, postal codes, account numbers, or client names.
- Never overrides an explicit `program_profile` or alters `modules/mv_engine/` math.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from contracts import (
    BaselineModelArtifact,
    JurisdictionCountry,
    JurisdictionHintSource,
    JurisdictionProfileHint,
    LocationQuery,
    MeterProfile,
    ProgramProfileId,
    WeatherSeries,
)

DEFAULT_FALLBACK_PROFILE: Final[ProgramProfileId] = "ashrae_14_2023"

JURISDICTION_PROFILE_MAP: Final[dict[tuple[str, str], tuple[ProgramProfileId, ...]]] = {
    ("CA", "ON"): ("ieso_epp_v1_2_2", "ieso_xlerate_v3_2"),
    ("CA", "QC"): ("hq_sge_sem",),
    ("CA", "NS"): ("ens_p4p",),
    ("US", "CA"): ("cpuc_nmec_v2_1",),
}

_CA_PROVINCES: Final[frozenset[str]] = frozenset(
    {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}
)
_US_STATES: Final[frozenset[str]] = frozenset(
    {
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID",
        "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO",
        "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
        "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    }
)

_REGION_NAME_ALIASES: Final[dict[str, tuple[JurisdictionCountry, str]]] = {
    "ontario": ("CA", "ON"),
    "quebec": ("CA", "QC"),
    "québec": ("CA", "QC"),
    "nova scotia": ("CA", "NS"),
    "nouvelle-écosse": ("CA", "NS"),
    "british columbia": ("CA", "BC"),
    "alberta": ("CA", "AB"),
    "manitoba": ("CA", "MB"),
    "saskatchewan": ("CA", "SK"),
    "new brunswick": ("CA", "NB"),
    "california": ("US", "CA"),
    "new york": ("US", "NY"),
    "massachusetts": ("US", "MA"),
    "texas": ("US", "TX"),
    "washington": ("US", "WA"),
    "oregon": ("US", "OR"),
    "illinois": ("US", "IL"),
}

_CA_FSA_PREFIX_TO_PROVINCE: Final[dict[str, str]] = {
    "A": "NL",
    "B": "NS",
    "C": "PE",
    "E": "NB",
    "G": "QC",
    "H": "QC",
    "J": "QC",
    "K": "ON",
    "L": "ON",
    "M": "ON",
    "N": "ON",
    "P": "ON",
    "R": "MB",
    "S": "SK",
    "T": "AB",
    "V": "BC",
    "Y": "YT",
}

_UTILITY_HEADER_SIGNATURES: Final[tuple[tuple[tuple[str, ...], JurisdictionCountry, str], ...]] = (
    (("hydro_one", "toronto_hydro", "ieso", "alectra", "enbridge_ontario", "oeb"), "CA", "ON"),
    (("hydro_quebec", "hydro-quebec", "hydroquebec", "energir", "énergir", "hq_sge"), "CA", "QC"),
    (("nova_scotia_power", "nspower", "efficiency_ns", "efficiencyns"), "CA", "NS"),
    (("pge", "pg_e", "pg&e", "sce_", "sdge", "sdg&e", "cpuc", "nmec"), "US", "CA"),
)

_ISO_PAIR_RE: Final[re.Pattern[str]] = re.compile(r"\b(CA|US)[-_: ]([A-Z]{2})\b")
_STATION_REGION_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:,\s*|\()([A-Z]{2})(?:\s*,?\s*(US|CA)\b|\)|\b(?:\s*$))"
)
_CA_POSTAL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Z]\d[A-Z]")
_US_ZIP_RE: Final[re.Pattern[str]] = re.compile(r"^(\d{5})(?:-\d{4})?$")


def _normalize_country(raw: str | None) -> JurisdictionCountry:
    if not raw:
        return "UNKNOWN"
    code = raw.strip().upper()
    if code == "CA":
        return "CA"
    if code == "US":
        return "US"
    return "UNKNOWN"


def _parse_region_token(
    raw_region: str | None,
    *,
    country_hint: str | None = None,
) -> tuple[JurisdictionCountry, str | None]:
    """Parse a region token into strictly `(country, ISO 3166-2 2-letter code)`."""
    country = _normalize_country(country_hint)
    if not raw_region:
        return country, None

    text = raw_region.strip()
    if not text:
        return country, None

    upper = text.upper()
    pair_match = _ISO_PAIR_RE.search(upper)
    if pair_match:
        c_code = _normalize_country(pair_match.group(1))
        r_code = pair_match.group(2)
        if (c_code == "CA" and r_code in _CA_PROVINCES) or (
            c_code == "US" and r_code in _US_STATES
        ):
            return c_code, r_code

    lowered = text.lower()
    if lowered in _REGION_NAME_ALIASES:
        return _REGION_NAME_ALIASES[lowered]

    if len(upper) == 2 and upper.isascii() and upper.isalpha():
        if country == "CA" and upper in _CA_PROVINCES:
            return "CA", upper
        if country == "US" and upper in _US_STATES:
            return "US", upper
        if upper in _CA_PROVINCES and upper not in _US_STATES:
            return "CA", upper
        if upper in _US_STATES and upper not in _CA_PROVINCES:
            return "US", upper

    return country, None


def _derive_from_location(
    location: LocationQuery | None,
) -> tuple[JurisdictionCountry, str | None]:
    """Extract only `(country, region)` from a LocationQuery, discarding postal codes."""
    if location is None:
        return "UNKNOWN", None
    country = _normalize_country(location.country_code)
    postal = (location.postal_code or "").strip().upper()
    if postal:
        if _CA_POSTAL_RE.match(postal):
            prov = _CA_FSA_PREFIX_TO_PROVINCE.get(postal[0])
            return "CA", prov
        zip_match = _US_ZIP_RE.match(postal)
        if zip_match:
            zip_num = int(zip_match.group(1))
            if 90001 <= zip_num <= 96162:
                return "US", "CA"
            return "US", None
    return country, None


def _derive_from_weather_series(
    weather_series: WeatherSeries | None,
) -> tuple[JurisdictionCountry, str | None]:
    """Extract `(country, region)` from non-PII weather station metadata."""
    if weather_series is None:
        return "UNKNOWN", None
    station = weather_series.station
    provider = station.provider
    provider_country: JurisdictionCountry = (
        "CA"
        if provider == "eccc_geomet"
        else ("US" if provider in {"noaa_ncei", "eeweather_noaa"} else "UNKNOWN")
    )
    combined = f"{station.station_id} {station.attribution}"
    upper = combined.upper()

    pair_match = _ISO_PAIR_RE.search(upper)
    if pair_match:
        c_code = _normalize_country(pair_match.group(1))
        r_code = pair_match.group(2)
        if (c_code == "CA" and r_code in _CA_PROVINCES) or (
            c_code == "US" and r_code in _US_STATES
        ):
            return c_code, r_code

    for match in _STATION_REGION_RE.finditer(upper):
        r_code = match.group(1)
        explicit_c = _normalize_country(match.group(2)) if match.group(2) else provider_country
        if explicit_c == "CA" and r_code in _CA_PROVINCES:
            return "CA", r_code
        if explicit_c == "US" and r_code in _US_STATES:
            return "US", r_code
        if r_code in _CA_PROVINCES and r_code not in _US_STATES:
            return "CA", r_code
        if r_code in _US_STATES and r_code not in _CA_PROVINCES:
            return "US", r_code

    lowered = combined.lower()
    for alias, pair in _REGION_NAME_ALIASES.items():
        if alias in lowered:
            return pair

    return provider_country, None


def _derive_from_meter_profile(
    profile: MeterProfile | None,
) -> tuple[JurisdictionCountry, str | None]:
    """Extract `(country, region)` from non-PII utility headers or normalized HHV region."""
    if profile is None:
        return "UNKNOWN", None

    if profile.normalized_series is not None and profile.normalized_series.hhv_region:
        c_code, r_code = _parse_region_token(profile.normalized_series.hhv_region)
        if r_code is not None:
            return c_code, r_code

    header_blob = " ".join(
        [
            *profile.detected_columns,
            profile.mapped_timestamp_column,
            profile.mapped_value_column,
        ]
    ).lower()
    for tokens, c_code, r_code in _UTILITY_HEADER_SIGNATURES:
        if any(tok in header_blob for tok in tokens):
            return c_code, r_code

    return "UNKNOWN", None


def suggest_profiles_for_jurisdiction(
    country: JurisdictionCountry,
    region: str | None,
) -> tuple[ProgramProfileId, ...]:
    """Return suggested v2.7 compliance profile IDs for a `(country, region)` pair."""
    if country == "UNKNOWN" or not region:
        return ()
    return JURISDICTION_PROFILE_MAP.get((country, region.upper()), ())


def build_jurisdiction_profile_hint(
    *,
    country_code: str | None = None,
    region_code: str | None = None,
    location: LocationQuery | None = None,
    weather_series: Sequence[WeatherSeries | None] = (),
    meter_profiles: Sequence[MeterProfile | None] = (),
    baseline_model: BaselineModelArtifact | None = None,
    explicit_program_profile: ProgramProfileId | None = None,
) -> JurisdictionProfileHint:
    """Derive a non-PII `JurisdictionProfileHint` from available metadata.

    Precedence:
    1. Explicit `region_code` / `country_code` (`source='user_input'`).
    2. Weather station metadata (`source='weather_station'`).
    3. Utility header / HHV region metadata (`source='utility_header'`).
    4. Location query coarse region (`source='user_input'`, postal code discarded).
    5. Fallback (`country='UNKNOWN'`, `region=None`, `source='none'`, `suggested_profiles=()`).

    Never overrides an explicit `program_profile`. Sets `requires_user_confirmation=False`
    only when an explicit non-default program profile was already selected by the caller.
    """
    country: JurisdictionCountry = "UNKNOWN"
    region: str | None = None
    source: JurisdictionHintSource = "none"

    if region_code or country_code:
        c_in, r_in = _parse_region_token(region_code, country_hint=country_code)
        if r_in is not None:
            country, region, source = c_in, r_in, "user_input"
        elif c_in != "UNKNOWN":
            country, source = c_in, "user_input"

    if region is None:
        for ws in weather_series:
            c_ws, r_ws = _derive_from_weather_series(ws)
            if r_ws is not None:
                country, region, source = c_ws, r_ws, "weather_station"
                break
            if country == "UNKNOWN" and c_ws != "UNKNOWN":
                country, source = c_ws, "weather_station"

    if region is None:
        for prof in meter_profiles:
            c_mp, r_mp = _derive_from_meter_profile(prof)
            if r_mp is not None:
                country, region, source = c_mp, r_mp, "utility_header"
                break

    if region is None and location is not None:
        c_loc, r_loc = _derive_from_location(location)
        if r_loc is not None:
            country, region, source = c_loc, r_loc, "user_input"
        elif country == "UNKNOWN" and c_loc != "UNKNOWN":
            country, source = c_loc, "user_input"

    if region is None and baseline_model is not None and baseline_model.site_id:
        c_site, r_site = _parse_region_token(baseline_model.site_id)
        if r_site is not None:
            country, region, source = c_site, r_site, "utility_header"

    suggested = suggest_profiles_for_jurisdiction(country, region)
    explicit_non_default = (
        explicit_program_profile is not None
        and explicit_program_profile != DEFAULT_FALLBACK_PROFILE
    )
    requires_confirmation = not explicit_non_default

    return JurisdictionProfileHint(
        country=country,
        region=region,
        source=source,
        suggested_profiles=suggested,
        fallback_profile=DEFAULT_FALLBACK_PROFILE,
        requires_user_confirmation=requires_confirmation,
    )
