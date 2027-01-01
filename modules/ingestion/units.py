"""Two-tier explicit energy unit conversion registry and value sanitization.

Tier 1: Exact physical energy constants (SI / NIST / US EIA).
Tier 2: Volumetric natural gas HHV factors (NRCan / ECCC provincial & US EIA),
        overridable via explicit parameters.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

import pandas as pd  # type: ignore[import-untyped]

from contracts import EnergyUnit, FuelType
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import UnsupportedUnitError
from modules.ingestion.pii_scrubber import PiiTokenizer

# Exact IT calorie / Btu conversion per NIST SP 811 & US EIA.
_MJ_PER_BTU_IT: Final[float] = 1.05505585262e-3
_KWH_PER_MJ: Final[float] = 1.0 / 3.6
_KWH_PER_BTU_IT: Final[float] = _MJ_PER_BTU_IT * _KWH_PER_MJ
_KWH_PER_US_THERM: Final[float] = 100_000.0 * _KWH_PER_BTU_IT  # ~29.307107 kWh

# Tier 1: Exact physical energy units -> kWh
_TIER1_TO_KWH: Final[dict[str, tuple[float, str]]] = {
    "wh": (0.001, "SI exact (1 Wh = 0.001 kWh)"),
    "kwh": (1.0, "SI exact (identity)"),
    "mwh": (1000.0, "SI exact (1 MWh = 1000 kWh)"),
    "mj": (_KWH_PER_MJ, "SI exact (1 MJ = 1/3.6 kWh)"),
    "gj": (1000.0 * _KWH_PER_MJ, "SI exact (1 GJ = 1000/3.6 kWh)"),
    "btu": (_KWH_PER_BTU_IT, "NIST/ISO IT (1 Btu = 1.05505585262e-3 MJ)"),
    "therms": (_KWH_PER_US_THERM, "NIST/US EIA (1 US therm = 100,000 Btu_IT)"),
    "mmbtu": (1_000_000.0 * _KWH_PER_BTU_IT, "NIST/US EIA (1 MMBtu = 10 US therms)"),
}

# Tier 2: Representative Canadian provincial / national natural gas HHV values (MJ/m3)
# Sources: NRCan / ECCC National Inventory Report & provincial LDC published ranges.
PROVINCIAL_GAS_HHV_MJ_PER_M3: Final[dict[str, float]] = {
    "CA": 38.50,
    "CA-ON": 38.80,
    "CA-QC": 38.00,
    "CA-BC": 39.00,
    "CA-AB": 39.20,
    "CA-MB": 37.89,
    "CA-SK": 38.30,
}

REGION_GAS_HHV_KWH_PER_M3: Final[dict[str, float]] = {
    region: mj / 3.6 for region, mj in PROVINCIAL_GAS_HHV_MJ_PER_M3.items()
}

_REGION_ALIASES: Final[dict[str, str]] = {
    "ca": "CA",
    "can": "CA",
    "canada": "CA",
    "on": "CA-ON",
    "ontario": "CA-ON",
    "ca-on": "CA-ON",
    "qc": "CA-QC",
    "quebec": "CA-QC",
    "québec": "CA-QC",
    "ca-qc": "CA-QC",
    "bc": "CA-BC",
    "british columbia": "CA-BC",
    "ca-bc": "CA-BC",
    "ab": "CA-AB",
    "alberta": "CA-AB",
    "ca-ab": "CA-AB",
    "mb": "CA-MB",
    "manitoba": "CA-MB",
    "ca-mb": "CA-MB",
    "sk": "CA-SK",
    "saskatchewan": "CA-SK",
    "ca-sk": "CA-SK",
    "us": "US",
    "usa": "US",
    "united states": "US",
}

_PROVINCIAL_CITATIONS: Final[dict[str, str]] = {
    "CA": "NRCan representative default HHV (38.50 MJ/m3 ~= 10.6944 kWh/m3); verify utility bill",
    "CA-ON": "Ontario representative HHV (38.80 MJ/m3 ~= 10.7778 kWh/m3); verify utility bill",
    "CA-QC": "Quebec representative HHV (38.00 MJ/m3 ~= 10.5556 kWh/m3); verify utility bill",
    "CA-BC": "British Columbia representative HHV (39.00 MJ/m3 ~= 10.8333 kWh/m3); "
    "verify utility bill",
    "CA-AB": "Alberta representative HHV (39.20 MJ/m3 ~= 10.8889 kWh/m3); verify utility bill",
    "CA-MB": "Manitoba representative HHV (37.89 MJ/m3 ~= 10.5250 kWh/m3); verify utility bill",
    "CA-SK": "Saskatchewan representative HHV (38.30 MJ/m3 ~= 10.6389 kWh/m3); verify utility bill",
}

# Tier 2: Default volumetric natural gas HHV factors -> kWh (always logged & overridable)
DEFAULT_NRCAN_HHV_KWH_PER_M3: Final[float] = 38.5 / 3.6  # ~10.6944 kWh/m3
DEFAULT_EIA_THERM_FACTOR_PER_CCF: Final[float] = 1.038  # US EIA avg ~1,038 Btu/ft3

_UNIT_ALIASES: Final[dict[str, str]] = {
    "wh": "wh",
    "watt hour": "wh",
    "watt hours": "wh",
    "watthour": "wh",
    "watthours": "wh",
    "kwh": "kwh",
    "kilowatt hour": "kwh",
    "kilowatt hours": "kwh",
    "kilowatthour": "kwh",
    "kilowatthours": "kwh",
    "mwh": "mwh",
    "megawatt hour": "mwh",
    "megawatt hours": "mwh",
    "megawatthour": "mwh",
    "megawatthours": "mwh",
    "mj": "mj",
    "megajoule": "mj",
    "megajoules": "mj",
    "gj": "gj",
    "gigajoule": "gj",
    "gigajoules": "gj",
    "btu": "btu",
    "btus": "btu",
    "mmbtu": "mmbtu",
    "therm": "therms",
    "therms": "therms",
    "thm": "therms",
    "us therm": "therms",
    "us therms": "therms",
    "m3": "m3",
    "m^3": "m3",
    "m³": "m3",
    "sm3": "m3",
    "cubic meter": "m3",
    "cubic meters": "m3",
    "cubic metre": "m3",
    "cubic metres": "m3",
    "cbm": "m3",
    "ccf": "ccf",
    "100 cf": "ccf",
    "100cf": "ccf",
    "mcf": "mcf",
    "1000 cf": "mcf",
    "1000cf": "mcf",
}

_NON_ENERGY_UNITS: Final[frozenset[str]] = frozenset(
    {"w", "kw", "mw", "gw", "va", "kva", "mva", "var", "kvar", "hp", "amp", "amps", "v", "volt"}
)

_CANONICAL_TO_ENERGY_UNIT: Final[dict[str, EnergyUnit]] = {
    "wh": EnergyUnit.WH,
    "kwh": EnergyUnit.KWH,
    "mwh": EnergyUnit.MWH,
    "therms": EnergyUnit.THERMS,
    "ccf": EnergyUnit.CCF,
    "m3": EnergyUnit.M3,
    "gj": EnergyUnit.GJ,
}

_GAS_UNITS: Final[frozenset[str]] = frozenset({"therms", "m3", "ccf", "mcf", "gj", "mj", "mmbtu"})
_MISSING_SENTINELS: Final[frozenset[str]] = frozenset(
    {"", "n/a", "na", "null", "none", "nan", "-", "--", "---", "#n/a", "#value!", "missing"}
)
_INLINE_VALUE_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d{1,3}(?:[\s\u00a0\u202f\u2007]\d{3})+(?:[.,]\d+)?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d{1,3}(?:\.\d{3})+,\d+"
    r"|\d+(?:[.,]\d+)?))\s*([A-Za-zµμ][A-Za-zµμ³\^0-9]*)?\s*$"
)
_SPACE_GROUPED_RE = re.compile(
    r"^[+-]?\d{1,3}(?:[\s\u00a0\u202f\u2007]\d{3})+(?:[.,]\d+)?$"
)
_DOT_THOUSANDS_COMMA_DEC_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+$")
_COMMA_THOUSANDS_DOT_DEC_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_PLAIN_COMMA_DEC_RE = re.compile(r"^[+-]?\d+,\d+$")


def parse_bilingual_number(raw: str, *, prefer_french: bool = False) -> float | None:
    """Parse English or French-Canadian/SI formatted numeric strings deterministically.

    Supports:
    - Space / NBSP / thin-space thousands with comma or dot decimals (``1 399,50``, ``75 000``)
    - Comma decimals (``125,5``, ``1399,50``)
    - English comma thousands with optional dot decimals (``1,234.56``, ``1,234``)
    - European dot thousands with comma decimals (``1.234,56``)
    - Scientific notation and plain floats.
    """
    cleaned = (
        raw.replace("\ufeff", "")
        .replace("\u00a0", " ")
        .replace("\u202f", " ")
        .replace("\u2007", " ")
    )
    cleaned = cleaned.replace("$", "").strip()
    if not cleaned:
        return None

    candidate: str
    if _SPACE_GROUPED_RE.match(cleaned):
        candidate = cleaned.replace(" ", "").replace(",", ".")
    elif _DOT_THOUSANDS_COMMA_DEC_RE.match(cleaned):
        candidate = cleaned.replace(".", "").replace(",", ".")
    elif _COMMA_THOUSANDS_DOT_DEC_RE.match(cleaned):
        # Single comma followed by 3 digits (e.g. "12,345"): French decimal if prefer_french
        if prefer_french and "." not in cleaned and cleaned.count(",") == 1:
            candidate = cleaned.replace(",", ".")
        else:
            candidate = cleaned.replace(",", "")
    elif _PLAIN_COMMA_DEC_RE.match(cleaned):
        candidate = cleaned.replace(",", ".")
    else:
        candidate = cleaned.replace(" ", "").replace(",", "")

    try:
        num = float(candidate)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


@dataclass(frozen=True)
class NormalizedValuesResult:
    """Output of sanitizing and unit-normalizing a meter value column."""

    values: tuple[float | None, ...]
    raw_source_units: tuple[str | None, ...]
    detected_unit: EnergyUnit
    target_unit: EnergyUnit
    fuel_type: FuelType
    used_default_hhv_assumption: bool
    unparseable_count: int
    missing_sentinel_count: int
    hhv_factor_kwh_per_unit: float | None = None
    hhv_region: str | None = None


def resolve_hhv_region(
    *,
    country_code: str | None = None,
    region_code: str | None = None,
) -> str | None:
    """Normalize a country/province/region hint into a canonical HHV region code."""
    if region_code is not None:
        cleaned = region_code.strip().lower().replace("_", "-")
        if cleaned in _REGION_ALIASES:
            return _REGION_ALIASES[cleaned]
        compact = cleaned.replace("-", " ")
        if compact in _REGION_ALIASES:
            return _REGION_ALIASES[compact]
        if country_code is not None and country_code.strip().upper() == "CA":
            prefixed = f"ca-{cleaned}"
            if prefixed in _REGION_ALIASES:
                return _REGION_ALIASES[prefixed]
        return region_code.strip().upper()

    if country_code is not None:
        cleaned_cc = country_code.strip().lower()
        return _REGION_ALIASES.get(cleaned_cc, country_code.strip().upper())

    return None


def get_regional_hhv_kwh_per_m3(
    *,
    country_code: str | None = None,
    region_code: str | None = None,
) -> tuple[float, str, str]:
    """Return `(kwh_per_m3, canonical_region, citation)` for Canadian/default natural gas HHV."""
    resolved = resolve_hhv_region(country_code=country_code, region_code=region_code)
    if resolved is not None and resolved in REGION_GAS_HHV_KWH_PER_M3:
        return (
            REGION_GAS_HHV_KWH_PER_M3[resolved],
            resolved,
            _PROVINCIAL_CITATIONS[resolved],
        )
    return (
        DEFAULT_NRCAN_HHV_KWH_PER_M3,
        "CA",
        _PROVINCIAL_CITATIONS["CA"],
    )


def normalize_unit_token(raw_unit: str, *, pii_tokenizer: PiiTokenizer | None = None) -> str:
    """Normalize a raw unit label to a canonical internal token or raise UnsupportedUnitError."""
    safe_raw = pii_tokenizer.scrub_text(raw_unit) if pii_tokenizer is not None else raw_unit
    cleaned = raw_unit.strip().lower().replace("_", " ").replace("-", " ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if cleaned in _NON_ENERGY_UNITS:
        raise UnsupportedUnitError(
            f"Unit '{safe_raw}' is a power/electrical demand unit, not an energy consumption unit."
        )
    canonical = _UNIT_ALIASES.get(cleaned)
    if canonical is None:
        # Try stripping spaces (e.g., "k wh" -> "kwh" or "m 3" -> "m3")
        compact = cleaned.replace(" ", "")
        if compact in _NON_ENERGY_UNITS:
            raise UnsupportedUnitError(
                f"Unit '{safe_raw}' is a power/electrical demand unit, "
                "not an energy consumption unit."
            )
        canonical = _UNIT_ALIASES.get(compact)
    if canonical is None:
        raise UnsupportedUnitError(
            f"Unsupported energy unit '{safe_raw}'. "
            f"Supported units: {sorted(set(_UNIT_ALIASES.values()))}"
        )
    return canonical


def _kwh_factor(
    canonical_unit: str,
    *,
    hhv_kwh_per_m3: float | None = None,
    therm_factor: float | None = None,
    country_code: str | None = None,
    region_code: str | None = None,
) -> tuple[float, str, bool, str | None]:
    resolved_region = resolve_hhv_region(country_code=country_code, region_code=region_code)

    if canonical_unit in _TIER1_TO_KWH:
        factor, citation = _TIER1_TO_KWH[canonical_unit]
        if canonical_unit == "therms":
            return factor, citation, False, resolved_region or "US"
        if canonical_unit == "mmbtu":
            return factor, citation, False, resolved_region or "US"
        if canonical_unit in {"gj", "mj"}:
            return factor, citation, False, resolved_region or "SI"
        return factor, citation, False, None

    if canonical_unit == "m3":
        if hhv_kwh_per_m3 is not None:
            if hhv_kwh_per_m3 <= 0 or not math.isfinite(hhv_kwh_per_m3):
                raise UnsupportedUnitError("hhv_kwh_per_m3 must be a positive finite number.")
            return (
                hhv_kwh_per_m3,
                f"User/utility-supplied HHV ({hhv_kwh_per_m3:.6g} kWh/m3)",
                False,
                resolved_region or "custom",
            )
        factor, reg_key, citation = get_regional_hhv_kwh_per_m3(
            country_code=country_code, region_code=region_code
        )
        return factor, citation, True, reg_key

    if canonical_unit == "ccf":
        if therm_factor is not None:
            if therm_factor <= 0 or not math.isfinite(therm_factor):
                raise UnsupportedUnitError("therm_factor must be a positive finite number.")
            return (
                therm_factor * _KWH_PER_US_THERM,
                f"User/utility-supplied therm factor ({therm_factor:.6g} therms/CCF)",
                False,
                resolved_region or "custom",
            )
        return (
            DEFAULT_EIA_THERM_FACTOR_PER_CCF * _KWH_PER_US_THERM,
            "US EIA average default HHV (1.038 therms/CCF ~= 30.4208 kWh/CCF); "
            "verify utility bill",
            True,
            resolved_region or "US",
        )

    if canonical_unit == "mcf":
        if therm_factor is not None:
            if therm_factor <= 0 or not math.isfinite(therm_factor):
                raise UnsupportedUnitError("therm_factor must be a positive finite number.")
            return (
                10.0 * therm_factor * _KWH_PER_US_THERM,
                f"User/utility-supplied therm factor (10 x {therm_factor:.6g} therms/MCF)",
                False,
                resolved_region or "custom",
            )
        return (
            10.0 * DEFAULT_EIA_THERM_FACTOR_PER_CCF * _KWH_PER_US_THERM,
            "US EIA average default HHV (10.38 therms/MCF ~= 304.2078 kWh/MCF); "
            "verify utility bill",
            True,
            resolved_region or "US",
        )

    raise UnsupportedUnitError(f"No conversion factor defined for unit '{canonical_unit}'.")


def convert_energy_value(
    value: float,
    from_unit: str,
    to_unit: EnergyUnit = EnergyUnit.KWH,
    *,
    hhv_kwh_per_m3: float | None = None,
    therm_factor: float | None = None,
    country_code: str | None = None,
    region_code: str | None = None,
) -> tuple[float, float, str]:
    """Convert an energy value from `from_unit` to `to_unit`.

    Returns `(converted_value, conversion_factor, standard_citation)`.
    """
    if isinstance(value, bool) or not math.isfinite(value):
        raise UnsupportedUnitError(f"Cannot convert non-finite energy value: {value!r}")

    src = normalize_unit_token(from_unit)
    dst = normalize_unit_token(to_unit.value)
    src_to_kwh, src_cite, _, _ = _kwh_factor(
        src,
        hhv_kwh_per_m3=hhv_kwh_per_m3,
        therm_factor=therm_factor,
        country_code=country_code,
        region_code=region_code,
    )
    dst_to_kwh, dst_cite, _, _ = _kwh_factor(
        dst,
        hhv_kwh_per_m3=hhv_kwh_per_m3,
        therm_factor=therm_factor,
        country_code=country_code,
        region_code=region_code,
    )
    factor = 1.0 if src == dst else src_to_kwh / dst_to_kwh
    citation = src_cite if dst == "kwh" else f"{src_cite} -> {dst_cite}"
    return value * factor, factor, citation


def _parse_single_value_cell(raw: Any) -> tuple[float | None, str | None, str]:
    """Parse one raw value cell into `(numeric_value, inline_unit, status)`.

    `status` is one of `"ok"`, `"missing"`, or `"unparseable"`.
    """
    if raw is None:
        return None, None, "missing"
    if isinstance(raw, bool):
        return None, None, "unparseable"
    if isinstance(raw, (int, float)):
        if math.isnan(raw) or not math.isfinite(raw):
            return None, None, "missing"
        return float(raw), None, "ok"
    if pd.isna(raw):
        return None, None, "missing"

    text = str(raw).replace("\ufeff", "").strip()
    if text.lower() in _MISSING_SENTINELS:
        return None, None, "missing"

    # Strip trailing parenthetical qualifiers like "(est)" after unit parsing would fail.
    match = _INLINE_VALUE_UNIT_RE.match(text)
    if match:
        num = parse_bilingual_number(match.group(1))
        inline_unit = match.group(2)
        if num is None:
            return None, None, "unparseable"
        return num, inline_unit, "ok"

    # Plain float parse fallback (e.g. scientific notation "1.2e3").
    num = parse_bilingual_number(text)
    if num is None:
        return None, None, "unparseable"
    return num, None, "ok"


def _infer_fuel_type(
    source_units: Sequence[str],
    header_hint: str,
    explicit_fuel: FuelType | str | None,
) -> FuelType:
    if explicit_fuel is not None:
        if isinstance(explicit_fuel, FuelType):
            return explicit_fuel
        norm = explicit_fuel.strip().lower().replace("-", "_").replace(" ", "_")
        if norm in {"gas", "natural_gas", "ng"}:
            return FuelType.NATURAL_GAS
        if norm in {"electric", "electricity", "elec"}:
            return FuelType.ELECTRICITY
        raise UnsupportedUnitError(
            f"Unsupported fuel_type '{explicit_fuel}'. Expected 'electricity' or 'natural_gas'."
        )

    lowered_header = header_hint.lower()
    if any(tok in lowered_header for tok in ("gas", "therm", "ccf", "mcf", "m3", "m³", "gj")):
        return FuelType.NATURAL_GAS
    if any(u in _GAS_UNITS for u in source_units):
        return FuelType.NATURAL_GAS
    return FuelType.ELECTRICITY


def parse_and_normalize_values(
    raw_values: Sequence[Any],
    *,
    unit_column_values: Sequence[Any] | None = None,
    unit_hint: str | None = None,
    header_unit_hint: str | None = None,
    target_unit: EnergyUnit | None = None,
    value_header: str = "",
    fuel_type_hint: FuelType | str | None = None,
    hhv_kwh_per_m3: float | None = None,
    therm_factor: float | None = None,
    country_code: str | None = None,
    region_code: str | None = None,
    audit: AuditTrailBuilder | None = None,
) -> NormalizedValuesResult:
    """Sanitize numeric values and convert row-by-row (supporting mixed units) to `target_unit`."""
    tokenizer = audit.pii_tokenizer if audit is not None else None
    resolved_target = target_unit if target_unit is not None else EnergyUnit.KWH
    dst_canonical = normalize_unit_token(resolved_target.value, pii_tokenizer=tokenizer)
    dst_to_kwh, dst_cite, dst_default_hhv, _ = _kwh_factor(
        dst_canonical,
        hhv_kwh_per_m3=hhv_kwh_per_m3,
        therm_factor=therm_factor,
        country_code=country_code,
        region_code=region_code,
    )

    normalized: list[float | None] = []
    source_units: list[str | None] = []
    conversion_counts: Counter[str] = Counter()
    conversion_meta: dict[str, tuple[float, float, str, bool, str | None]] = {}
    used_default_hhv = dst_default_hhv
    missing_sentinels = 0
    unparseable = 0

    for idx, raw in enumerate(raw_values):
        num, inline_unit, status = _parse_single_value_cell(raw)

        # Resolve row unit priority: inline > per-row unit col > explicit hint > header unit
        row_unit_raw: str | None = inline_unit
        if (
            row_unit_raw is None
            and unit_column_values is not None
            and idx < len(unit_column_values)
        ):
            cell_u = unit_column_values[idx]
            if cell_u is not None and not (isinstance(cell_u, float) and math.isnan(cell_u)):
                text_u = str(cell_u).strip()
                if text_u and text_u.lower() not in _MISSING_SENTINELS:
                    row_unit_raw = text_u
        if row_unit_raw is None:
            row_unit_raw = unit_hint or header_unit_hint

        if status == "missing":
            missing_sentinels += 1
            normalized.append(None)
            source_units.append(
                normalize_unit_token(row_unit_raw, pii_tokenizer=tokenizer)
                if row_unit_raw
                else None
            )
            continue
        if status == "unparseable":
            unparseable += 1
            normalized.append(None)
            source_units.append(
                normalize_unit_token(row_unit_raw, pii_tokenizer=tokenizer)
                if row_unit_raw
                else None
            )
            continue

        assert num is not None
        if row_unit_raw is None:
            raise UnsupportedUnitError(
                "Could not determine energy unit from value header, inline suffix, or unit column. "
                "Provide column_hints={'unit': '<unit>'} (e.g. 'kWh', 'Wh', 'therms', 'm3')."
            )

        src_canonical = normalize_unit_token(row_unit_raw, pii_tokenizer=tokenizer)
        src_to_kwh, src_cite, src_default_hhv, src_region = _kwh_factor(
            src_canonical,
            hhv_kwh_per_m3=hhv_kwh_per_m3,
            therm_factor=therm_factor,
            country_code=country_code,
            region_code=region_code,
        )
        factor = 1.0 if src_canonical == dst_canonical else src_to_kwh / dst_to_kwh
        converted = num * factor
        if not math.isfinite(converted):
            unparseable += 1
            normalized.append(None)
            source_units.append(src_canonical)
            continue

        if src_default_hhv:
            used_default_hhv = True

        normalized.append(converted)
        source_units.append(src_canonical)
        conversion_counts[src_canonical] += 1
        citation = src_cite if dst_canonical == "kwh" else f"{src_cite} -> {dst_cite}"
        conversion_meta[src_canonical] = (
            factor,
            src_to_kwh,
            citation,
            src_default_hhv,
            src_region,
        )

    non_null_units = [u for u in source_units if u is not None]
    hhv_factor_kwh_per_unit: float | None = None
    hhv_region: str | None = None
    if non_null_units:
        dominant_unit = Counter(non_null_units).most_common(1)[0][0]
        detected_unit = _CANONICAL_TO_ENERGY_UNIT.get(dominant_unit, resolved_target)
        if dominant_unit in _GAS_UNITS and dominant_unit in conversion_meta:
            hhv_factor_kwh_per_unit = conversion_meta[dominant_unit][1]
            hhv_region = conversion_meta[dominant_unit][4]
    else:
        detected_unit = resolved_target

    fuel_type = _infer_fuel_type(non_null_units, value_header, fuel_type_hint)

    if audit is not None:
        for src_u, count in sorted(conversion_counts.items()):
            factor, _, citation, is_default_hhv, src_region = conversion_meta[src_u]
            if src_u == dst_canonical:
                audit.record(
                    "unit_verification",
                    f"Verified {count} reading(s) already in canonical unit '{resolved_target}'.",
                    source_field=src_u,
                    target_field=resolved_target.value,
                    conversion_factor=1.0,
                    affected_rows=count,
                )
            else:
                hhv_prefix = "[DEFAULT HHV ASSUMPTION] " if is_default_hhv else ""
                region_note = f" [region={src_region}]" if src_region else ""
                audit.record(
                    "unit_conversion",
                    (
                        f"{hhv_prefix}Converted {count} reading(s) from '{src_u}' to "
                        f"'{resolved_target.value}' (x{factor:.6g}{region_note}; {citation})."
                    ),
                    source_field=src_u,
                    target_field=resolved_target.value,
                    conversion_factor=factor,
                    affected_rows=count,
                )
        if missing_sentinels > 0:
            audit.record(
                "missing_value_sanitization",
                f"Mapped {missing_sentinels} blank/sentinel reading(s) to null (no imputation).",
                source_field=value_header or "value",
                target_field="value",
                affected_rows=missing_sentinels,
            )
        if unparseable > 0:
            audit.record(
                "unparseable_value_flag",
                f"Set {unparseable} unparseable reading(s) to null (no imputation).",
                source_field=value_header or "value",
                target_field="value",
                affected_rows=unparseable,
            )

    return NormalizedValuesResult(
        values=tuple(normalized),
        raw_source_units=tuple(source_units),
        detected_unit=detected_unit,
        target_unit=resolved_target,
        fuel_type=fuel_type,
        used_default_hhv_assumption=used_default_hhv,
        unparseable_count=unparseable,
        missing_sentinel_count=missing_sentinels,
        hhv_factor_kwh_per_unit=hhv_factor_kwh_per_unit,
        hhv_region=hhv_region,
    )
