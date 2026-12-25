"""Versioned US EPA eGRID and Canada ECCC NIR regional grid CO2e emission factors.

All values are pinned to authoritative published editions for reproducible, auditable
GHG accounting:

- **US EPA eGRID2023 (Rev. 2):** Total output CO2e emission rates (lb/MWh), converted
  to kg CO2e/kWh via ``0.45359237 / 1000``. Public Domain (17 U.S.C. § 105).
- **Canada ECCC NIR2024 (1990–2022, Part 3, Annex 13) — Average:** Electricity
  consumption intensities (g CO2e/kWh), converted to kg CO2e/kWh via ``/ 1000``.
  Open Government Licence – Canada.
- **Canada Provincial Marginal / Operating-Margin Benchmarks — Marginal:** ECCC NIR2024
  does not publish marginal operating margin (MOM) tables; when ``factor_basis="marginal"``
  is requested for Canadian regions, published provincial marginal/operating-margin
  benchmarks (e.g., TAF Ontario 2024 short-run marginal ~207 g CO2e/kWh; gas-margin
  benchmark for Alberta ~590 g CO2e/kWh) are returned with explicit basis disclosure.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from contracts import CountryCode, EmissionFactorBasis, GridEmissionFactor

_LB_PER_MWH_TO_KG_PER_KWH: Final[float] = 0.45359237 / 1000.0
_EPA_EDITION: Final[str] = "eGRID2023"
_EPA_YEAR: Final[int] = 2023
_EPA_ATTRIBUTION: Final[str] = (
    "U.S. EPA Emissions & Generation Resource Integrated Database (eGRID2023, Rev. 2), "
    "total output CO2e emission rate (Public Domain)."
)

_ECCC_EDITION: Final[str] = "NIR2024"
_ECCC_YEAR: Final[int] = 2022
_ECCC_ATTRIBUTION: Final[str] = (
    "Environment and Climate Change Canada, National Inventory Report 1990–2022 "
    "(NIR2024, Part 3, Annex 13), electricity consumption intensity "
    "(Open Government Licence – Canada)."
)

_CA_MARGINAL_EDITION: Final[str] = "NIR2024+marginal-benchmark"
_CA_MARGINAL_YEAR: Final[int] = 2024
_CA_MARGINAL_ATTRIBUTION_NOTE: Final[str] = (
    "NOTE: ECCC NIR2024 Annex 13 publishes average consumption intensities only, not marginal "
    "operating margin (MOM) tables. Value reflects published provincial marginal / "
    "operating-margin benchmark for electrification screening; verify with local ISO/utility "
    "dispatch factors for formal offset claims."
)


def _epa_factor(region_code: str, lb_co2e_per_mwh: float) -> GridEmissionFactor:
    return GridEmissionFactor(
        source="epa_egrid",
        edition=_EPA_EDITION,
        region_code=region_code,
        country_code="US",
        effective_year=_EPA_YEAR,
        kg_co2e_per_kwh=round(lb_co2e_per_mwh * _LB_PER_MWH_TO_KG_PER_KWH, 6),
        factor_basis="average",
        attribution=_EPA_ATTRIBUTION,
    )


def _eccc_factor(region_code: str, g_co2e_per_kwh: float) -> GridEmissionFactor:
    return GridEmissionFactor(
        source="eccc_nir",
        edition=_ECCC_EDITION,
        region_code=region_code,
        country_code="CA",
        effective_year=_ECCC_YEAR,
        kg_co2e_per_kwh=round(g_co2e_per_kwh / 1000.0, 6),
        factor_basis="average",
        attribution=_ECCC_ATTRIBUTION,
    )


def _eccc_marginal_factor(
    region_code: str,
    g_co2e_per_kwh: float,
    specific_note: str,
) -> GridEmissionFactor:
    return GridEmissionFactor(
        source="eccc_nir",
        edition=_CA_MARGINAL_EDITION,
        region_code=region_code,
        country_code="CA",
        effective_year=_CA_MARGINAL_YEAR,
        kg_co2e_per_kwh=round(g_co2e_per_kwh / 1000.0, 6),
        factor_basis="marginal",
        attribution=f"{specific_note} {_CA_MARGINAL_ATTRIBUTION_NOTE}",
    )


# EPA eGRID2023 (Rev. 2) — all 27 subregions + US national average + major states (lb CO2e/MWh).
_EPA_EGRID2023_LB_PER_MWH: Final[dict[str, float]] = {
    # National average
    "US": 770.884,
    # All 27 eGRID2023 subregions
    "AKGD": 905.109,
    "AKMS": 522.400,
    "AZNM": 706.189,
    "CAMX": 429.983,
    "ERCT": 736.629,
    "FRCC": 784.785,
    "HIMS": 1133.294,
    "HIOA": 1498.947,
    "MROE": 1404.963,
    "MROW": 926.552,
    "NEWE": 543.178,
    "NWPP": 635.267,
    "NYCW": 865.744,
    "NYLI": 1189.333,
    "NYUP": 242.776,
    "PRMS": 1548.530,
    "RFCE": 599.170,
    "RFCM": 975.978,
    "RFCW": 916.054,
    "RMPA": 1042.539,
    "SPNO": 867.740,
    "SPSO": 875.567,
    "SRMV": 741.741,
    "SRMW": 1248.582,
    "SRSO": 846.007,
    "SRTV": 903.306,
    "SRVC": 596.326,
    # Key US state-level total output CO2e rates (eGRID2023 Table 3)
    "US-CA": 394.8,
    "US-CO": 1091.1,
    "US-FL": 789.1,
    "US-GA": 717.4,
    "US-IL": 474.4,
    "US-MA": 830.1,
    "US-MI": 797.4,
    "US-NC": 626.4,
    "US-NJ": 470.2,
    "US-NY": 466.6,
    "US-OH": 1068.3,
    "US-PA": 647.9,
    "US-TX": 771.2,
    "US-VA": 539.6,
    "US-WA": 266.6,
}

# ECCC NIR2024 (1990–2022, Annex 13) — CA national average + all 13 provinces/territories
# (g CO2e/kWh consumption intensity).
_ECCC_NIR2024_G_PER_KWH: Final[dict[str, float]] = {
    "CA": 114.0,
    "CA-AB": 540.0,
    "CA-BC": 15.0,
    "CA-MB": 2.0,
    "CA-NB": 300.0,
    "CA-NL": 17.0,
    "CA-NS": 690.0,
    "CA-NT": 490.0,
    "CA-NU": 760.0,
    "CA-ON": 30.0,
    "CA-PE": 300.0,  # Mirrors NB due to heavy interprovincial import reliance
    "CA-QC": 1.7,
    "CA-SK": 730.0,
    "CA-YT": 134.0,
}

# Published provincial marginal / operating-margin benchmarks (g CO2e/kWh) paired with
# explicit provenance notes.
_CA_MARGINAL_BENCHMARKS_G_PER_KWH: Final[dict[str, tuple[float, str]]] = {
    "CA": (260.0, "Canada blended marginal operating-margin screening benchmark."),
    "CA-AB": (
        590.0,
        "Alberta AESO natural-gas operating-margin benchmark (transitioning fossil pool).",
    ),
    "CA-BC": (
        15.0,
        "British Columbia hydro-anchored proxy (mirrors NIR2024 consumption intensity; "
        "thermal imports may raise winter spot marginal emissions).",
    ),
    "CA-MB": (2.0, "Manitoba hydro-anchored proxy (mirrors NIR2024 consumption intensity)."),
    "CA-NB": (450.0, "New Brunswick fossil/import operating-margin screening benchmark."),
    "CA-NL": (
        17.0,
        "Newfoundland and Labrador hydro-anchored proxy (mirrors NIR2024 consumption intensity).",
    ),
    "CA-NS": (720.0, "Nova Scotia thermal operating-margin screening benchmark."),
    "CA-NT": (490.0, "Northwest Territories benchmark (mirrors NIR2024 consumption intensity)."),
    "CA-NU": (760.0, "Nunavut diesel-grid benchmark (mirrors NIR2024 consumption intensity)."),
    "CA-ON": (
        207.0,
        "Ontario short-run marginal emission factor benchmark (The Atmospheric Fund, 2024 "
        "guidance, reflecting natural-gas peaker dispatch on the margin).",
    ),
    "CA-PE": (
        450.0,
        "Prince Edward Island operating-margin benchmark (mirrors NB import margin).",
    ),
    "CA-QC": (
        1.7,
        "Quebec hydro-anchored direct-combustion proxy (mirrors NIR2024 consumption intensity; "
        "Hydro-Quebec life-cycle figure is higher when infrastructure/imports are included).",
    ),
    "CA-SK": (760.0, "Saskatchewan thermal operating-margin screening benchmark."),
    "CA-YT": (134.0, "Yukon benchmark (mirrors NIR2024 consumption intensity)."),
}

GRID_EMISSION_FACTORS: Final[dict[str, GridEmissionFactor]] = {
    **{code: _epa_factor(code, val) for code, val in _EPA_EGRID2023_LB_PER_MWH.items()},
    **{code: _eccc_factor(code, val) for code, val in _ECCC_NIR2024_G_PER_KWH.items()},
}

CA_MARGINAL_EMISSION_FACTORS: Final[dict[str, GridEmissionFactor]] = {
    code: _eccc_marginal_factor(code, val, note)
    for code, (val, note) in _CA_MARGINAL_BENCHMARKS_G_PER_KWH.items()
}


def list_supported_emission_regions() -> tuple[str, ...]:
    """Return sorted tuple of supported EPA eGRID2023 and ECCC NIR2024 region codes."""
    return tuple(sorted(GRID_EMISSION_FACTORS))


def lookup_emission_factor(
    region_code: str,
    *,
    factor_basis: EmissionFactorBasis = "average",
) -> GridEmissionFactor:
    """Look up a versioned ``GridEmissionFactor`` by normalized region code and basis.

    Raises ``ValueError`` for unknown region codes or unsupported marginal lookups
    (fail-closed; never silently falls back).
    """
    normalized = region_code.strip().upper()
    if factor_basis == "marginal":
        ca_marginal = CA_MARGINAL_EMISSION_FACTORS.get(normalized)
        if ca_marginal is not None:
            return ca_marginal
        if normalized in GRID_EMISSION_FACTORS:
            raise ValueError(
                f"Marginal emission factor basis ('marginal') is only supported for Canadian "
                f"regions in V2.1 (got '{region_code}'). Use factor_basis='average' or provide "
                "an explicit co2_factor_kg_per_kwh override."
            )
    factor = GRID_EMISSION_FACTORS.get(normalized)
    if factor is None:
        raise ValueError(
            f"Unsupported emission_region_code '{region_code}'. "
            f"Use an EPA eGRID2023 code (e.g. 'US', 'NYUP', 'CAMX', 'ERCT', 'US-CA') "
            f"or ECCC NIR2024 code (e.g. 'CA', 'CA-ON', 'CA-QC', 'CA-BC', 'CA-AB')."
        )
    return factor


def _infer_country_code(region_code: str) -> CountryCode:
    normalized = region_code.strip().upper()
    if normalized in GRID_EMISSION_FACTORS:
        return GRID_EMISSION_FACTORS[normalized].country_code
    if normalized == "CA" or normalized.startswith("CA-"):
        return "CA"
    return "US"


def resolve_emission_factor(
    *,
    region_code: str | None,
    user_override_kg_per_kwh: float | None,
    factor_basis: EmissionFactorBasis = "average",
) -> tuple[float | None, GridEmissionFactor | None]:
    """Resolve effective ``(co2_factor_kg_per_kwh, emission_factor_metadata)``.

    Precedence:
    1. Neither supplied -> ``(None, None)``.
    2. User override only -> ``(user_override, None)`` (exact V1 backwards compatibility).
    3. User override + region code -> user override wins with ``source="user_override"``
       provenance metadata preserving requested ``factor_basis``.
    4. Region code only -> authoritative lookup from EPA eGRID2023 or ECCC NIR2024
       (average) / provincial marginal benchmark (marginal).
    """
    if user_override_kg_per_kwh is not None:
        if region_code is None:
            return user_override_kg_per_kwh, None
        norm = region_code.strip().upper()
        meta = GridEmissionFactor(
            source="user_override",
            edition="user_override",
            region_code=norm,
            country_code=_infer_country_code(norm),
            effective_year=datetime.now(UTC).year,
            kg_co2e_per_kwh=user_override_kg_per_kwh,
            factor_basis=factor_basis,
            attribution="Explicit user-supplied CO2e emission factor override.",
        )
        return user_override_kg_per_kwh, meta

    if region_code is not None:
        factor = lookup_emission_factor(region_code, factor_basis=factor_basis)
        return factor.kg_co2e_per_kwh, factor

    return None, None
