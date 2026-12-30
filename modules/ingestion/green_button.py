"""Hardened offline Green Button Download My Data (NAESB REQ.21 ESPI XML) parser.

Security:
- Uses Python stdlib `xml.parsers.expat` streaming parser ONLY (no `xml.etree`,
  `xml.dom.minidom`, `xml.sax`, or `lxml`).
- Rejects DTD declarations, internal/external entity declarations, notation declarations,
  and external entity references (XXE / billion-laughs protection, Bandit B314/B405 clean).
- Enforces byte size, nesting depth, and total element count caps.

Interoperability:
- Supports US DOE Green Button Atom feeds and Ontario OEB Regulation 633/21 DMD exports
  (including missing REST `<link rel="self">` anchors, multi-`IntervalBlock` concatenation,
  `LocalTimeParameters` metadata logging, `uom=38` average power W -> Wh integration via
  interval duration, and Canadian natural gas `uom=42` m3).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from xml.parsers import expat

import pandas as pd  # type: ignore[import-untyped]

from contracts import FuelType
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import FileLoadError, SchemaMappingError, UnsupportedUnitError
from modules.ingestion.pii_scrubber import PiiTokenizer

MAX_GREEN_BUTTON_XML_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MiB
MAX_XML_DEPTH: Final[int] = 32
MAX_XML_ELEMENTS: Final[int] = 1_000_000

# NAESB REQ.21 ESPI commodity codes
_ESPI_COMMODITY_ELECTRICITY: Final[frozenset[int]] = frozenset({1, 2})
_ESPI_COMMODITY_GAS: Final[frozenset[int]] = frozenset({7})

# NAESB REQ.21 ESPI Unit of Measure (uom) codes
_ESPI_UOM_JOULES: Final[int] = 31
_ESPI_UOM_WATTS: Final[int] = 38
_ESPI_UOM_M3: Final[int] = 42
_ESPI_UOM_WH: Final[int] = 72
_ESPI_UOM_FT3: Final[int] = 119
_ESPI_UOM_THERMS: Final[int] = 169

# NAESB ESPI ReadingQuality codes commonly representing estimated values
_ESPI_ESTIMATED_QUALITY_CODES: Final[frozenset[int]] = frozenset({7, 8, 9, 11})


@dataclass(frozen=True)
class GreenButtonReading:
    """Single parsed ESPI IntervalReading scaled to its canonical energy unit."""

    start: datetime
    end: datetime | None
    value: float
    unit: str
    is_estimated: bool = False


@dataclass(frozen=True)
class GreenButtonParseResult:
    """Structured result of parsing a Green Button ESPI XML payload."""

    readings: tuple[GreenButtonReading, ...]
    fuel_type: FuelType
    source_unit: str
    power_of_ten_multiplier: int
    espi_uom: int
    espi_commodity: int | None
    tz_offset_seconds: int | None
    dst_offset_seconds: int | None
    converted_from_power_w: bool


@dataclass
class _ReadingTypeRec:
    self_href: str | None = None
    commodity: int | None = None
    uom: int | None = None
    power_of_ten_multiplier: int = 0


@dataclass
class _MeterReadingRec:
    self_href: str | None = None
    up_href: str | None = None
    reading_type_href: str | None = None


@dataclass
class _RawIntervalReading:
    start_epoch: int | None = None
    duration_seconds: int | None = None
    value: float | None = None
    quality: int | None = None


@dataclass
class _IntervalBlockRec:
    up_href: str | None = None
    block_start_epoch: int | None = None
    block_duration_seconds: int | None = None
    readings: list[_RawIntervalReading] = field(default_factory=list)


@dataclass
class _LocalTimeParamsRec:
    tz_offset: int | None = None
    dst_offset: int | None = None


@dataclass
class _ParsedEspiDocument:
    reading_types: list[_ReadingTypeRec] = field(default_factory=list)
    meter_readings: list[_MeterReadingRec] = field(default_factory=list)
    interval_blocks: list[_IntervalBlockRec] = field(default_factory=list)
    local_time_params: list[_LocalTimeParamsRec] = field(default_factory=list)


def _local_name(tag: str) -> str:
    if "|" in tag:
        return tag.rsplit("|", 1)[-1]
    if ":" in tag:
        return tag.rsplit(":", 1)[-1]
    return tag


def _parse_int(text: str, field_name: str) -> int:
    cleaned = text.strip()
    try:
        return int(cleaned)
    except ValueError as exc:
        raise FileLoadError(
            f"Invalid integer value '{cleaned}' for ESPI field '{field_name}'."
        ) from exc


def _parse_float(text: str, field_name: str) -> float:
    cleaned = text.strip()
    try:
        val = float(cleaned)
    except ValueError as exc:
        raise FileLoadError(
            f"Invalid numeric value '{cleaned}' for ESPI field '{field_name}'."
        ) from exc
    if not math.isfinite(val):
        raise FileLoadError(f"Non-finite numeric value '{cleaned}' for ESPI field '{field_name}'.")
    return val


def _normalize_href(href: str | None) -> str | None:
    if href is None:
        return None
    cleaned = href.strip().rstrip("/")
    return cleaned or None


def _parse_espi_xml_bytes(raw_bytes: bytes) -> _ParsedEspiDocument:
    """Stream-parse ESPI XML bytes using hardened stdlib `xml.parsers.expat`."""
    if not raw_bytes:
        raise FileLoadError("Green Button XML input is empty.")
    if len(raw_bytes) > MAX_GREEN_BUTTON_XML_BYTES:
        raise FileLoadError(
            f"Green Button XML payload ({len(raw_bytes)} bytes) exceeds maximum allowed size "
            f"({MAX_GREEN_BUTTON_XML_BYTES} bytes)."
        )

    doc = _ParsedEspiDocument()
    stack: list[str] = []
    text_buf: list[str] = []
    element_count = 0

    in_entry = False
    entry_self_href: str | None = None
    entry_up_href: str | None = None
    entry_related_hrefs: list[str] = []

    curr_rt: _ReadingTypeRec | None = None
    curr_mr: _MeterReadingRec | None = None
    curr_ib: _IntervalBlockRec | None = None
    curr_ir: _RawIntervalReading | None = None
    curr_ltp: _LocalTimeParamsRec | None = None
    in_ib_interval = False
    in_ir_time_period = False
    in_reading_quality = False

    def _reject_dtd(*_args: Any) -> None:
        raise FileLoadError(
            "XML DTD declarations are forbidden in Green Button uploads (XXE/DoS protection)."
        )

    def _reject_entity(*_args: Any) -> None:
        raise FileLoadError(
            "XML entity declarations are forbidden in Green Button uploads (XXE/DoS protection)."
        )

    def _reject_notation(*_args: Any) -> None:
        raise FileLoadError("XML notation declarations are forbidden in Green Button uploads.")

    def _reject_external_entity(*_args: Any) -> int:
        raise FileLoadError(
            "XML external entity references are forbidden in Green Button uploads."
        )

    def _on_start(name: str, attrs: dict[str, str]) -> None:
        nonlocal element_count, in_entry, entry_self_href, entry_up_href, entry_related_hrefs
        nonlocal curr_rt, curr_mr, curr_ib, curr_ir, curr_ltp
        nonlocal in_ib_interval, in_ir_time_period, in_reading_quality, text_buf

        element_count += 1
        if element_count > MAX_XML_ELEMENTS:
            raise FileLoadError(
                f"Green Button XML exceeds maximum element count ({MAX_XML_ELEMENTS})."
            )
        if len(stack) >= MAX_XML_DEPTH:
            raise FileLoadError(
                f"Green Button XML exceeds maximum nesting depth ({MAX_XML_DEPTH})."
            )

        local = _local_name(name)
        stack.append(local)
        text_buf = []

        if local == "entry":
            in_entry = True
            entry_self_href = None
            entry_up_href = None
            entry_related_hrefs = []
        elif local == "link" and in_entry:
            rel = attrs.get("rel", "").strip().lower()
            href = _normalize_href(attrs.get("href"))
            if href is not None:
                if rel == "self":
                    entry_self_href = href
                elif rel == "up":
                    entry_up_href = href
                elif rel == "related":
                    entry_related_hrefs.append(href)
        elif local == "ReadingType":
            curr_rt = _ReadingTypeRec(self_href=entry_self_href)
        elif local == "MeterReading":
            rt_href = next((h for h in entry_related_hrefs if "readingtype" in h.lower()), None)
            if rt_href is None and entry_related_hrefs:
                rt_href = entry_related_hrefs[0]
            curr_mr = _MeterReadingRec(
                self_href=entry_self_href,
                up_href=entry_up_href,
                reading_type_href=rt_href,
            )
        elif local == "IntervalBlock":
            curr_ib = _IntervalBlockRec(up_href=entry_up_href)
        elif local == "interval" and curr_ib is not None and curr_ir is None:
            in_ib_interval = True
        elif local == "IntervalReading" and curr_ib is not None:
            curr_ir = _RawIntervalReading()
        elif local == "timePeriod" and curr_ir is not None:
            in_ir_time_period = True
        elif local == "ReadingQuality" and curr_ir is not None:
            in_reading_quality = True
        elif local == "LocalTimeParameters":
            curr_ltp = _LocalTimeParamsRec()

    def _on_char(data: str) -> None:
        if text_buf is not None and (
            curr_rt is not None
            or curr_ib is not None
            or curr_ltp is not None
            or curr_ir is not None
        ):
            text_buf.append(data)

    def _on_end(name: str) -> None:
        nonlocal in_entry, curr_rt, curr_mr, curr_ib, curr_ir, curr_ltp
        nonlocal in_ib_interval, in_ir_time_period, in_reading_quality, text_buf

        local = _local_name(name)
        text = "".join(text_buf).strip()
        text_buf = []

        if curr_rt is not None and text:
            if local == "commodity":
                curr_rt.commodity = _parse_int(text, "ReadingType.commodity")
            elif local == "uom":
                curr_rt.uom = _parse_int(text, "ReadingType.uom")
            elif local == "powerOfTenMultiplier":
                curr_rt.power_of_ten_multiplier = _parse_int(
                    text, "ReadingType.powerOfTenMultiplier"
                )

        if curr_ltp is not None and text:
            if local == "tzOffset":
                curr_ltp.tz_offset = _parse_int(text, "LocalTimeParameters.tzOffset")
            elif local == "dstOffset":
                curr_ltp.dst_offset = _parse_int(text, "LocalTimeParameters.dstOffset")

        if curr_ir is not None and text:
            if in_ir_time_period and local == "start":
                curr_ir.start_epoch = _parse_int(text, "IntervalReading.timePeriod.start")
            elif in_ir_time_period and local == "duration":
                curr_ir.duration_seconds = _parse_int(text, "IntervalReading.timePeriod.duration")
            elif local == "value" and not in_reading_quality:
                curr_ir.value = _parse_float(text, "IntervalReading.value")
            elif local == "quality" and in_reading_quality:
                curr_ir.quality = _parse_int(text, "IntervalReading.ReadingQuality.quality")
        elif in_ib_interval and curr_ib is not None and text:
            if local == "start":
                curr_ib.block_start_epoch = _parse_int(text, "IntervalBlock.interval.start")
            elif local == "duration":
                curr_ib.block_duration_seconds = _parse_int(text, "IntervalBlock.interval.duration")

        if local == "timePeriod":
            in_ir_time_period = False
        elif local == "ReadingQuality":
            in_reading_quality = False
        elif local == "interval":
            in_ib_interval = False
        elif local == "IntervalReading" and curr_ir is not None and curr_ib is not None:
            curr_ib.readings.append(curr_ir)
            curr_ir = None
        elif local == "IntervalBlock" and curr_ib is not None:
            doc.interval_blocks.append(curr_ib)
            curr_ib = None
        elif local == "ReadingType" and curr_rt is not None:
            doc.reading_types.append(curr_rt)
            curr_rt = None
        elif local == "MeterReading" and curr_mr is not None:
            doc.meter_readings.append(curr_mr)
            curr_mr = None
        elif local == "LocalTimeParameters" and curr_ltp is not None:
            doc.local_time_params.append(curr_ltp)
            curr_ltp = None
        elif local == "entry":
            in_entry = False

        if stack:
            stack.pop()

    parser = expat.ParserCreate(namespace_separator="|")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_entity
    parser.NotationDeclHandler = _reject_notation
    parser.ExternalEntityRefHandler = _reject_external_entity
    parser.StartElementHandler = _on_start
    parser.EndElementHandler = _on_end
    parser.CharacterDataHandler = _on_char

    try:
        parser.Parse(raw_bytes, True)
    except FileLoadError:
        raise
    except expat.ExpatError as exc:
        raise FileLoadError(f"Malformed Green Button ESPI XML: {exc}") from exc

    return doc


def _normalize_fuel_hint(fuel_type: FuelType | str | None) -> FuelType | None:
    if fuel_type is None:
        return None
    if isinstance(fuel_type, FuelType):
        return fuel_type
    norm = fuel_type.strip().lower().replace("-", "_").replace(" ", "_")
    if norm in {"gas", "natural_gas", "ng"}:
        return FuelType.NATURAL_GAS
    if norm in {"electric", "electricity", "elec"}:
        return FuelType.ELECTRICITY
    raise UnsupportedUnitError(
        f"Unsupported fuel_type '{fuel_type}'. Expected 'electricity' or 'natural_gas'."
    )


def _infer_commodity_fuel(rt: _ReadingTypeRec) -> FuelType:
    if rt.commodity in _ESPI_COMMODITY_GAS:
        return FuelType.NATURAL_GAS
    if rt.commodity in _ESPI_COMMODITY_ELECTRICITY:
        return FuelType.ELECTRICITY
    if rt.uom in {_ESPI_UOM_M3, _ESPI_UOM_FT3, _ESPI_UOM_THERMS}:
        return FuelType.NATURAL_GAS
    if rt.uom in {_ESPI_UOM_WH, _ESPI_UOM_WATTS}:
        return FuelType.ELECTRICITY
    return FuelType.ELECTRICITY


def _resolve_unit_and_scale(
    uom: int,
    power_of_ten_multiplier: int,
) -> tuple[str, float, bool]:
    """Return `(canonical_unit_str, value_multiplier_to_that_unit, is_power_watts)`.

    Examples:
    - uom=72 (Wh), mult=0 -> ('Wh', 1.0, False)
    - uom=72 (Wh), mult=3 -> ('kWh', 1.0, False)
    - uom=72 (Wh), mult=-3 -> ('Wh', 0.001, False)
    - uom=169 (therms), mult=0 -> ('therms', 1.0, False)
    - uom=119 (ft3), mult=2 -> ('ccf', 1.0, False); mult=0 -> ('ccf', 0.01, False)
    - uom=42 (m3), mult=0 -> ('m3', 1.0, False)
    - uom=31 (J), mult=9 -> ('GJ', 1.0, False); mult=6 -> ('MJ', 1.0, False)
    - uom=38 (W), mult=0 -> ('Wh', 1.0, True)  # integrated via interval duration
    """
    scale = 10.0**power_of_ten_multiplier

    if uom == _ESPI_UOM_WH:
        if power_of_ten_multiplier == 3:
            return "kWh", 1.0, False
        if power_of_ten_multiplier == 6:
            return "MWh", 1.0, False
        return "Wh", scale, False
    if uom == _ESPI_UOM_THERMS:
        return "therms", scale, False
    if uom == _ESPI_UOM_M3:
        return "m3", scale, False
    if uom == _ESPI_UOM_FT3:
        # 1 CCF = 100 ft3
        return "ccf", scale / 100.0, False
    if uom == _ESPI_UOM_JOULES:
        if power_of_ten_multiplier == 9:
            return "GJ", 1.0, False
        if power_of_ten_multiplier == 6:
            return "MJ", 1.0, False
        return "GJ", scale / 1e9, False
    if uom == _ESPI_UOM_WATTS:
        # Ontario OEB quirk: active power (W) converted to Wh via duration_seconds / 3600
        return "Wh", scale, True

    raise UnsupportedUnitError(
        f"Unsupported ESPI ReadingType uom code '{uom}'. Supported codes: "
        f"{_ESPI_UOM_WH} (Wh), {_ESPI_UOM_THERMS} (therms), {_ESPI_UOM_M3} (m3), "
        f"{_ESPI_UOM_FT3} (ft3/CCF), {_ESPI_UOM_JOULES} (J/GJ), {_ESPI_UOM_WATTS} (W w/ duration)."
    )


def _match_reading_type_for_block(
    block: _IntervalBlockRec,
    doc: _ParsedEspiDocument,
) -> _ReadingTypeRec | None:
    mr_by_self = {mr.self_href: mr for mr in doc.meter_readings if mr.self_href is not None}
    rt_by_self = {rt.self_href: rt for rt in doc.reading_types if rt.self_href is not None}

    if block.up_href is not None and block.up_href in mr_by_self:
        mr = mr_by_self[block.up_href]
        if mr.reading_type_href is not None and mr.reading_type_href in rt_by_self:
            return rt_by_self[mr.reading_type_href]
        # Partial/suffix href matching for static DMD files with relative links
        if mr.reading_type_href is not None:
            mr_rt_suffix = mr.reading_type_href.rsplit("/", 1)[-1]
            for href, rt in rt_by_self.items():
                if href.rsplit("/", 1)[-1] == mr_rt_suffix:
                    return rt

    # Ontario OEB DMD quirk: static exports may omit REST `self`/`up` links
    if len(doc.reading_types) == 1:
        return doc.reading_types[0]
    return None


def parse_green_button_xml(
    source: str | Path | bytes,
    *,
    fuel_type: FuelType | str | None = None,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> GreenButtonParseResult:
    """Parse a Green Button Download My Data (ESPI XML) file or raw bytes safely.

    Accepts a file path (`str | Path`) or raw XML `bytes`. Rejects DTD/XXE/entity declarations
    and oversized XML inputs via hardened stdlib `xml.parsers.expat`.
    """
    tokenizer = pii_tokenizer or (audit.pii_tokenizer if audit is not None else None)
    local_audit = audit if audit is not None else AuditTrailBuilder(pii_tokenizer=tokenizer)
    fuel_hint = _normalize_fuel_hint(fuel_type)

    if isinstance(source, bytes):
        raw_bytes = source
        source_label = "<inline-xml>"
    else:
        path = Path(source)
        safe_label = tokenizer.scrub_path(path) if tokenizer is not None else path.name
        if not path.exists():
            raise FileLoadError(f"Green Button XML file not found: {safe_label}")
        if not path.is_file():
            raise FileLoadError(f"Path is not a file: {safe_label}")
        if path.stat().st_size > MAX_GREEN_BUTTON_XML_BYTES:
            raise FileLoadError(
                f"Green Button XML file '{safe_label}' exceeds maximum allowed size "
                f"({MAX_GREEN_BUTTON_XML_BYTES} bytes)."
            )
        raw_bytes = path.read_bytes()
        source_label = safe_label

    doc = _parse_espi_xml_bytes(raw_bytes)
    if not doc.interval_blocks:
        raise FileLoadError(
            f"No ESPI IntervalBlock elements found in Green Button XML '{source_label}'."
        )

    # Pair each IntervalBlock with its ReadingType (preserving order)
    grouped: dict[tuple[FuelType, int, int, int | None], list[_IntervalBlockRec]] = {}
    for block in doc.interval_blocks:
        rt = _match_reading_type_for_block(block, doc)
        if rt is None or rt.uom is None:
            raise UnsupportedUnitError(
                f"Green Button XML '{source_label}' is missing a linked ReadingType.uom "
                "for one or more IntervalBlock entries."
            )
        inferred_fuel = _infer_commodity_fuel(rt)
        key = (inferred_fuel, rt.uom, rt.power_of_ten_multiplier, rt.commodity)
        grouped.setdefault(key, []).append(block)

    available_fuels = sorted({k[0].value for k in grouped})
    if fuel_hint is not None:
        matching_keys = [k for k in grouped if k[0] == fuel_hint]
        if not matching_keys:
            raise SchemaMappingError(
                f"No ESPI IntervalBlock found for requested fuel_type='{fuel_hint.value}'. "
                f"Available commodities in file: {available_fuels}."
            )
        selected_keys = matching_keys
    elif len(available_fuels) > 1:
        raise SchemaMappingError(
            f"Green Button XML '{source_label}' contains multiple commodities "
            f"({available_fuels}). Pass fuel_type='electricity' or fuel_type='natural_gas' "
            "to disambiguate."
        )
    else:
        selected_keys = list(grouped.keys())

    # If multiple reading-type groups share the same fuel (e.g., powerOfTenMultiplier shift),
    # prefer the group with the most IntervalReading rows when units differ, or combine if equal.
    selected_key = max(
        selected_keys,
        key=lambda k: sum(len(b.readings) for b in grouped[k]),
    )
    sel_fuel, sel_uom, sel_mult, sel_commodity = selected_key
    selected_blocks = grouped[selected_key]

    unit_str, value_scale, is_power_w = _resolve_unit_and_scale(sel_uom, sel_mult)

    readings: list[GreenButtonReading] = []
    power_integrated_count = 0
    estimated_count = 0
    for block in selected_blocks:
        for raw_ir in block.readings:
            if raw_ir.start_epoch is None or raw_ir.value is None:
                continue
            start_dt = datetime.fromtimestamp(raw_ir.start_epoch, tz=UTC)
            duration = raw_ir.duration_seconds
            end_dt = (
                start_dt + timedelta(seconds=duration)
                if duration is not None and duration > 0
                else None
            )
            scaled_val = raw_ir.value * value_scale
            if is_power_w:
                if duration is None or duration <= 0:
                    raise UnsupportedUnitError(
                        "ESPI ReadingType uses active power uom=38 (W) without a positive "
                        "interval duration; cannot integrate to energy (Wh)."
                    )
                scaled_val *= duration / 3600.0
                power_integrated_count += 1

            is_est = (
                raw_ir.quality is not None and raw_ir.quality in _ESPI_ESTIMATED_QUALITY_CODES
            )
            if is_est:
                estimated_count += 1

            readings.append(
                GreenButtonReading(
                    start=start_dt,
                    end=end_dt,
                    value=scaled_val,
                    unit=unit_str,
                    is_estimated=is_est,
                )
            )

    if not readings:
        raise FileLoadError(
            f"Green Button XML '{source_label}' contained IntervalBlock elements but no valid "
            "IntervalReading entries with start timestamp and value."
        )

    tz_offset = doc.local_time_params[0].tz_offset if doc.local_time_params else None
    dst_offset = doc.local_time_params[0].dst_offset if doc.local_time_params else None

    local_audit.record(
        "green_button_parse",
        (
            f"Parsed {len(readings)} ESPI IntervalReading(s) from '{source_label}' "
            f"(fuel={sel_fuel.value}, uom={sel_uom}, powerOfTenMultiplier={sel_mult}, "
            f"unit={unit_str}, blocks={len(selected_blocks)})."
        ),
        source_field=source_label,
        target_field=unit_str,
        affected_rows=len(readings),
    )
    if tz_offset is not None or dst_offset is not None:
        local_audit.record(
            "green_button_local_time_params",
            (
                f"Detected ESPI LocalTimeParameters (tzOffset={tz_offset}s, "
                f"dstOffset={dst_offset}s); epoch timestamps preserved in UTC."
            ),
            source_field="LocalTimeParameters",
            target_field="UTC",
        )
    if power_integrated_count > 0:
        local_audit.record(
            "green_button_power_to_energy",
            (
                f"Integrated {power_integrated_count} ESPI active-power (uom=38, W) reading(s) "
                "to energy (Wh) using interval duration (W * duration_s / 3600)."
            ),
            source_field="W",
            target_field="Wh",
            affected_rows=power_integrated_count,
        )
    if estimated_count > 0:
        local_audit.record(
            "green_button_estimated_quality",
            f"Flagged {estimated_count} ESPI reading(s) with estimated ReadingQuality code.",
            source_field="ReadingQuality",
            target_field="is_estimated",
            affected_rows=estimated_count,
        )

    return GreenButtonParseResult(
        readings=tuple(readings),
        fuel_type=sel_fuel,
        source_unit=unit_str,
        power_of_ten_multiplier=sel_mult,
        espi_uom=sel_uom,
        espi_commodity=sel_commodity,
        tz_offset_seconds=tz_offset,
        dst_offset_seconds=dst_offset,
        converted_from_power_w=power_integrated_count > 0,
    )


def green_button_result_to_dataframe(result: GreenButtonParseResult) -> pd.DataFrame:
    """Convert a parsed Green Button result into a canonical tabular DataFrame."""
    has_end = all(r.end is not None for r in result.readings)
    records: list[dict[str, Any]] = []
    for r in result.readings:
        rec: dict[str, Any] = {}
        if has_end and r.end is not None:
            rec["start_timestamp"] = r.start.isoformat()
            rec["end_timestamp"] = r.end.isoformat()
        else:
            rec["timestamp"] = r.start.isoformat()
        rec["value"] = r.value
        rec["unit"] = r.unit
        if r.is_estimated:
            rec["read_type"] = "Estimated"
        else:
            rec["read_type"] = "Actual"
        records.append(rec)
    return pd.DataFrame(records)
