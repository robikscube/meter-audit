"""Hybrid offline PDF utility bill extractor with 5-signal triage & RapidOCR fallback.

Stage 1: Deterministic 5-signal per-page triage (`pdf_triage.py`) + offline `pdfplumber`
         extraction (ruled tables -> borderless text tables -> bilingual EN/FR text parser)
         for clean born-digital pages.
Stage 2: `pypdfium2` 250 DPI page rendering + strictly offline local CPU `RapidOCR`
         (ONNXRuntime, SHA-256 verified weights) + deterministic XY-band spatial table
         reconstruction for scanned/image-only, garbled-text-layer, or vector-only pages.
         Optional caller-supplied `vlm_extractor` is retained strictly for explicit opt-in.

Golden Rule: never invent, estimate, or interpolate missing consumption values.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

import pandas as pd  # type: ignore[import-untyped]
import pdfplumber
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from contracts import PdfPageTriageRecord, PdfTriageSummary
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import PdfExtractionError
from modules.ingestion.ocr_engine import (
    DEFAULT_OCR_RENDER_DPI,
    OCR_REVIEW_CONFIDENCE_THRESHOLD,
    OcrPageEngine,
    get_default_offline_ocr_engine,
    reconstruct_spatial_rows,
    reconstruct_spatial_table,
    render_pdf_pages_for_ocr,
)
from modules.ingestion.pdf_triage import triage_pdf_page
from modules.ingestion.pii_scrubber import PiiTokenizer
from modules.ingestion.schema_mapper import extract_unit_from_header
from modules.ingestion.units import parse_bilingual_number

DEFAULT_RENDER_DPI = DEFAULT_OCR_RENDER_DPI
_MAX_EXCERPT_LEN = 180

_ACCOUNT_LABEL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:num[ée]ro\s+de\s+compte|no\.?\s*de\s+compte|n[°º]\s*de\s+compte|"
    r"account\s*(?:#|no\.?|number)?|acct\.?\s*(?:#|no\.?|number)?|compte\s*(?:#|no\.?)?)"
    r"\s*[:#\-]?\s*)"
    r"([A-Za-z0-9][A-Za-z0-9\-]{3,23})"
    r"(?![A-Za-z0-9])"
)
_OWN_TOKEN_RE = re.compile(r"^(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3,}$")
_PROVIDER_LABEL_RE = re.compile(
    r"(?im)^\s*(?:utility|provider|supplier|billed\s+by|fournisseur)\s*[:\-]\s*([^\r\n]{2,80})$"
)
_PROVIDER_FALLBACK_RE = re.compile(
    r"(?i)\b(?:utility|energy|electric|electricity|power|gas|hydro|[ée]nergir|enbridge|coned|pg&e)\b"
)

_FR_EN_MONTH = (
    r"(?:janvier|janv\.?|january|jan\.?|"
    r"f[ée]vrier|f[ée]vr\.?|february|feb\.?|"
    r"mars|march|mar\.?|"
    r"avril|avr\.?|april|apr\.?|"
    r"mai|may|"
    r"juin|june|jun\.?|"
    r"juillet|juil\.?|july|jul\.?|"
    r"ao[ûu]t|august|aug\.?|"
    r"septembre|sept\.?|september|sep\.?|"
    r"octobre|october|oct\.?|"
    r"novembre|november|nov\.?|"
    r"d[ée]cembre|d[ée]c\.?|december|dec\.?)"
)
_DATE_TOKEN = (
    r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    r"|\d{4}[-/]\d{1,2}"
    rf"|(?:1er|\d{{1,2}})\s+{_FR_EN_MONTH}\s+\d{{4}}"
    rf"|{_FR_EN_MONTH}\s+\d{{1,2}},?\s+\d{{4}}"
    rf"|{_FR_EN_MONTH}\s+\d{{4}})"
)
_UNIT_TOKEN = r"(?:kWh|Wh|MWh|therms?|thm|CCF|MCF|m3|m³|sm3|GJ|MJ|MMBtu|Btu)"
_NUM_TOKEN = (
    r"(?:\d{1,3}(?:[\s\u00a0\u202f]\d{3})+(?:[.,]\d+)?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d{1,3}(?:\.\d{3})+,\d+"
    r"|\d+(?:[.,]\d+)?)"
)

_PERIOD_SEP = r"(?:to|through|thru|au|jusqu['’]au|–|—|-)"
_PERIOD_ROW_RE = re.compile(
    rf"(?:du\s+)?(?P<start>{_DATE_TOKEN})\s*{_PERIOD_SEP}\s*(?P<end>{_DATE_TOKEN})"
    rf"[^\r\n]{{0,65}}?(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SINGLE_DATE_ROW_RE = re.compile(
    rf"(?P<bill_date>{_DATE_TOKEN})"
    rf"\s+(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SUMMARY_PERIOD_RE = re.compile(
    rf"(?i)(?:(?:service|billing|meter|read)\s*(?:period|dates?)|"
    rf"p[ée]riode\s*(?:de\s+facturation|de\s+consommation)?)\s*[:\-]?\s*"
    rf"(?:du\s+)?(?P<start>{_DATE_TOKEN})\s*{_PERIOD_SEP}\s*(?P<end>{_DATE_TOKEN})"
)
_SUMMARY_USAGE_RE = re.compile(
    rf"(?i)(?:(?:total\s+)?(?:usage|consumption|energy\s+used|billed\s+usage)|"
    rf"consommation(?:\s+totale|\s+factur[ée]e)?|volume\s+factur[ée])\s*[:\-]?\s*"
    rf"(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})(?![A-Za-z0-9])"
)
_PEAK_KW_RE = re.compile(
    rf"(?i)(?:(?:peak|max(?:imum)?|billed)?\s*demand|"
    rf"puissance(?:\s+maximale|\s+factur[ée]e|\s+appel[ée]e)?)\s*[:\-]?\s*"
    rf"(?P<kw>{_NUM_TOKEN})\s*kW\b"
)
_PEAK_KVA_RE = re.compile(
    rf"(?i)(?:(?:(?:peak|max(?:imum)?|billed)?\s*demand|puissance)\s*[:\-]?\s*"
    rf"(?P<kva1>{_NUM_TOKEN})\s*kVA\b"
    rf"|(?:peak|max(?:imum)?|billed)\s*kVA\s*[:\-]?\s*(?P<kva2>{_NUM_TOKEN})\b)"
)
_COST_RE = re.compile(
    rf"(?i)(?:(?:total\s+(?:amount\s+due|charges?|cost|bill)|amount\s+due|cost|"
    rf"montant(?:\s+total|\s+[àa]\s+payer)?|co[ûu]t(?:\s+total)?)\s*[:\-]?\s*)"
    rf"(?:\$\s*(?P<cost1>{_NUM_TOKEN})|(?P<cost2>{_NUM_TOKEN})\s*\$)"
)
_BILLING_DAYS_RE = re.compile(
    r"(?i)(?:nombre\s+de\s+jours\s*[:\-]?\s*(?P<d1>\d{1,3})|"
    r"\(?(?P<d2>\d{1,3})\s*(?:jours|days)\b\)?)"
)
_PREV_READ_RE = re.compile(
    rf"(?i)(?:previous\s+(?:read(?:ing)?|index)|relev[ée]\s+pr[ée]c[ée]dent|"
    rf"index\s+pr[ée]c[ée]dent)\s*[:\-]?\s*(?P<val>{_NUM_TOKEN})"
)
_CURR_READ_RE = re.compile(
    rf"(?i)(?:current\s+(?:read(?:ing)?|index)|present\s+read(?:ing)?|"
    rf"relev[ée]\s+actuel|index\s+actuel)\s*[:\-]?\s*(?P<val>{_NUM_TOKEN})"
)
_MULTIPLIER_RE = re.compile(
    rf"(?i)(?:meter\s+)?(?:multiplier|multiplicateur|facteur\s+multiplicateur)\s*[:\-]?\s*"
    rf"(?P<val>{_NUM_TOKEN})"
)
_LINE_ITEM_RE = re.compile(
    rf"(?im)^\s*(?:tier\s*\d+|tranche\s*\d+|block\s*\d+|palier\s*\d+|"
    rf"on[\-\s]?peak|mid[\-\s]?peak|off[\-\s]?peak|heures?\s+(?:de\s+pointe|creuses)|"
    rf"step\s*\d+|energy\s+tier\s*\d+)[^\r\n]{{0,40}}?"
    rf"(?P<val>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})(?![A-Za-z0-9])"
)
_INLINE_NUM_UNIT_RE = re.compile(
    rf"^\s*(?P<num>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})?\s*$",
    re.IGNORECASE,
)

_HEADER_DATE_TOKENS = (
    "date",
    "period",
    "periode",
    "start",
    "debut",
    "end",
    "fin",
    "month",
    "mois",
    "from",
    "to",
    "bill",
    "facture",
    "read",
    "releve",
)
_HEADER_USAGE_TOKENS = (
    "usage",
    "consumption",
    "consommation",
    "energy",
    "energie",
    "kwh",
    "wh",
    "mwh",
    "therm",
    "ccf",
    "mcf",
    "m3",
    "m³",
    "gj",
    "volume",
    "quantite",
)
_SKIP_ROW_TOKENS = (
    "total",
    "subtotal",
    "sous-total",
    "sous total",
    "grand total",
    "average",
    "avg",
    "moyenne",
    "summary",
    "sommaire",
)


class ExtractedBillRow(BaseModel):
    """Structured utility bill row extracted from a PDF page."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    service_start: str | None = None
    service_end: str | None = None
    bill_date: str | None = None
    usage_value: float | None = None
    unit: str | None = None
    peak_kw: float | None = None
    peak_kva: float | None = None
    total_cost: float | None = None
    provider_name: str | None = None
    account_number_redacted: str | None = None
    source_method: Literal["pdfplumber", "rapidocr_offline", "multimodal_vlm"] = "pdfplumber"
    page_number: int = 1
    raw_excerpt: str | None = None
    needs_human_review: bool = False
    min_ocr_confidence: float | None = None
    mean_ocr_confidence: float | None = None
    previous_read: float | None = None
    current_read: float | None = None
    meter_multiplier: float | None = None
    invoice_subtotal_value: float | None = None
    line_item_values: tuple[float, ...] = ()
    billing_days: int | None = None
    is_estimated: bool = False
    read_status: str | None = None

    @field_validator(
        "usage_value",
        "peak_kw",
        "peak_kva",
        "total_cost",
        "previous_read",
        "current_read",
        "meter_multiplier",
        "invoice_subtotal_value",
    )
    @classmethod
    def _validate_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Extracted numeric value must be finite.")
        return value

    @field_validator("page_number")
    @classmethod
    def _validate_page_number(cls, value: int) -> int:
        if value < 1:
            raise ValueError("page_number must be >= 1.")
        return value


class PdfExtractionResult(BaseModel):
    """Complete result from the hybrid offline PDF utility bill extractor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    page_count: int
    source_method: Literal["pdfplumber", "rapidocr_offline", "multimodal_vlm", "hybrid"]
    rows: tuple[ExtractedBillRow, ...]
    scanned_pages: tuple[int, ...] = ()
    provider_name: str | None = None
    account_number_redacted: str | None = None
    needs_human_review: bool = False
    triage_summary: PdfTriageSummary | None = None
    document_table_subtotal: float | None = None


class VlmPageExtractor(Protocol):
    """Pluggable multimodal VLM adapter callable (explicit opt-in only)."""

    def __call__(
        self,
        page_image: Any,
        page_number: int,
        context: str,
    ) -> Sequence[ExtractedBillRow | Mapping[str, Any]]: ...


def redact_account_numbers(
    text: str,
    *,
    tokenizer: PiiTokenizer | None = None,
) -> tuple[str, int, str | None]:
    """Tokenize account numbers deterministically -> `(redacted_text, count, last_token)`."""
    active_tokenizer = tokenizer if tokenizer is not None else PiiTokenizer()
    count = 0
    last_token: str | None = None

    def _replace(match: re.Match[str]) -> str:
        nonlocal count, last_token
        raw_acct = match.group(2)
        if _OWN_TOKEN_RE.match(raw_acct):
            return match.group(0)
        if sum(1 for ch in raw_acct if ch.isdigit()) < 3:
            return match.group(0)
        count += 1
        token = active_tokenizer.tokenize(raw_acct, "account_number")
        last_token = token
        return f"{match.group(1)}{token}"

    redacted = _ACCOUNT_LABEL_RE.sub(_replace, text)
    return redacted, count, last_token


def _fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").lower()


def _truncate_excerpt(text: str) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= _MAX_EXCERPT_LEN:
        return compact
    return compact[: _MAX_EXCERPT_LEN - 3] + "..."


def _detect_provider(text: str) -> str | None:
    match = _PROVIDER_LABEL_RE.search(text)
    if match:
        candidate = match.group(1).strip()
        if candidate:
            return candidate[:80]
    for line in text.splitlines()[:8]:
        cleaned = line.strip()
        if (
            3 <= len(cleaned) <= 70
            and _PROVIDER_FALLBACK_RE.search(cleaned)
            and not _ACCOUNT_LABEL_RE.search(cleaned)
            and not re.search(r"(?i)statement|invoice|facture|summary\s+page|page\s+\d", cleaned)
        ):
            return cleaned
    return None


def _is_french_context(text: str) -> bool:
    return bool(
        re.search(
            r"(?i)(?:p[ée]riode|consommation|hydro[\-\s]qu[ée]bec|[ée]nergir|"
            r"num[ée]ro\s+de\s+compte|factur[ée]|jours|co[ûu]t|montant|relev[ée])",
            text,
        )
    )


def _parse_float(raw: str | None, *, prefer_french: bool = False) -> float | None:
    if raw is None:
        return None
    return parse_bilingual_number(raw, prefer_french=prefer_french)


def _parse_usage_cell(
    raw: str | None,
    *,
    prefer_french: bool = False,
) -> tuple[float | None, str | None]:
    if raw is None:
        return None, None
    text = raw.strip()
    if not text:
        return None, None
    match = _INLINE_NUM_UNIT_RE.match(text)
    if match:
        return _parse_float(match.group("num"), prefer_french=prefer_french), match.group("unit")
    return _parse_float(text, prefer_french=prefer_french), None


def _normalize_cell(cell: Any) -> str:
    if cell is None:
        return ""
    return re.sub(r"\s+", " ", str(cell)).strip()


def _find_table_column_indices(headers: Sequence[str]) -> dict[str, int] | None:
    norm_headers = [_fold_ascii(h) for h in headers]
    has_date = any(any(tok in h for tok in _HEADER_DATE_TOKENS) for h in norm_headers)
    has_usage = any(any(tok in h for tok in _HEADER_USAGE_TOKENS) for h in norm_headers)
    if not (has_date and has_usage):
        return None

    indices: dict[str, int] = {}
    for idx, h in enumerate(norm_headers):
        if "start" in h or "from" in h or "debut" in h:
            indices.setdefault("service_start", idx)
        elif "end" in h or h == "to" or "thru" in h or "through" in h or "fin" in h:
            indices.setdefault("service_end", idx)
        elif "date" in h or "month" in h or "mois" in h or "period" in h or "periode" in h:
            indices.setdefault("bill_date", idx)
        elif (
            ("peak" in h or "demand" in h or "billed" in h or "puissance" in h)
            and "kva" in h
            and "kvah" not in h
        ):
            indices.setdefault("peak_kva", idx)
        elif (
            ("peak" in h or "demand" in h or "billed" in h or "puissance" in h)
            and "kw" in h
            and "kwh" not in h
            and "kva" not in h
        ):
            indices.setdefault("peak_kw", idx)
        elif any(
            tok in h for tok in ("cost", "cout", "charge", "amount", "montant", "$", "usd", "cad")
        ):
            indices.setdefault("total_cost", idx)
        elif h in {"unit", "units", "uom", "unite", "unites"}:
            indices.setdefault("unit", idx)
        elif any(tok in h for tok in ("days", "jours")):
            indices.setdefault("billing_days", idx)
        elif any(tok in h for tok in ("status", "statut", "read_type", "type")):
            indices.setdefault("read_status", idx)
        elif any(tok in h for tok in _HEADER_USAGE_TOKENS) and "cost" not in h and "cout" not in h:
            indices.setdefault("usage", idx)

    if "usage" not in indices:
        return None
    if "service_start" not in indices and "bill_date" not in indices:
        return None
    return indices


def _extract_rows_from_tables(
    tables: Sequence[Sequence[Sequence[Any]]],
    *,
    page_number: int,
    provider_name: str | None,
    account_redacted: str | None,
    tokenizer: PiiTokenizer,
    prefer_french: bool = False,
    source_method: Literal["pdfplumber", "rapidocr_offline"] = "pdfplumber",
    row_confidences_by_table: Sequence[Sequence[tuple[float, float]]] | None = None,
) -> tuple[list[ExtractedBillRow], float | None]:
    """Extract bill rows and optional printed table-subtotal from 2D tables."""
    extracted: list[ExtractedBillRow] = []
    printed_subtotal: float | None = None

    for t_idx, table in enumerate(tables):
        if not table or len(table) < 2:
            continue
        header_idx: int | None = None
        col_map: dict[str, int] | None = None
        header_cells: list[str] = []
        for idx, raw_row in enumerate(table[:5]):
            cells = [_normalize_cell(c) for c in raw_row]
            candidate = _find_table_column_indices(cells)
            if candidate is not None:
                header_idx = idx
                col_map = candidate
                header_cells = cells
                break
        if header_idx is None or col_map is None:
            continue

        usage_header = header_cells[col_map["usage"]]
        header_unit = extract_unit_from_header(usage_header)
        if header_unit is None:
            m = re.search(rf"\b({_UNIT_TOKEN})\b", usage_header, re.IGNORECASE)
            if m:
                header_unit = m.group(1)

        table_confs = (
            row_confidences_by_table[t_idx]
            if row_confidences_by_table is not None and t_idx < len(row_confidences_by_table)
            else None
        )

        for raw_offset, raw_row in enumerate(table[header_idx + 1 :], start=header_idx + 1):
            cells = [_normalize_cell(c) for c in raw_row]
            if not any(cells):
                continue
            first_non_empty = next((_fold_ascii(c) for c in cells if c), "")
            if any(
                first_non_empty == tok or first_non_empty.startswith(f"{tok} ")
                for tok in _SKIP_ROW_TOKENS
            ):
                # Capture printed Total / Subtotal usage for checksum verification!
                if first_non_empty.startswith(("total", "subtotal", "sous-total", "sous total")):
                    usage_raw = cells[col_map["usage"]] if col_map["usage"] < len(cells) else ""
                    sub_val, _ = _parse_usage_cell(usage_raw, prefer_french=prefer_french)
                    if sub_val is not None and sub_val > 0.0:
                        printed_subtotal = sub_val
                continue

            usage_raw = cells[col_map["usage"]] if col_map["usage"] < len(cells) else ""
            usage_val, inline_unit = _parse_usage_cell(usage_raw, prefer_french=prefer_french)
            if usage_val is None:
                continue

            row_unit: str | None = inline_unit
            if row_unit is None and "unit" in col_map and col_map["unit"] < len(cells):
                cell_u = cells[col_map["unit"]]
                row_unit = cell_u or None
            if row_unit is None:
                row_unit = header_unit

            svc_start = (
                cells[col_map["service_start"]]
                if "service_start" in col_map and col_map["service_start"] < len(cells)
                else None
            ) or None
            svc_end = (
                cells[col_map["service_end"]]
                if "service_end" in col_map and col_map["service_end"] < len(cells)
                else None
            ) or None
            bill_date = (
                cells[col_map["bill_date"]]
                if "bill_date" in col_map and col_map["bill_date"] < len(cells)
                else None
            ) or None

            # Handle combined period cell ("2024-01-01 - 2024-01-31", "du 15 janv. au 14 févr.")
            if svc_start is None and svc_end is None and bill_date is not None:
                range_m = re.match(
                    rf"^\s*(?:du\s+)?(?P<s>{_DATE_TOKEN})\s*{_PERIOD_SEP}\s*(?P<e>{_DATE_TOKEN})\s*$",
                    bill_date,
                    re.IGNORECASE,
                )
                if range_m:
                    svc_start = range_m.group("s")
                    svc_end = range_m.group("e")
                    bill_date = None

            if svc_start is None and bill_date is None:
                continue

            peak_kw = (
                _parse_float(cells[col_map["peak_kw"]], prefer_french=prefer_french)
                if "peak_kw" in col_map and col_map["peak_kw"] < len(cells)
                else None
            )
            peak_kva = (
                _parse_float(cells[col_map["peak_kva"]], prefer_french=prefer_french)
                if "peak_kva" in col_map and col_map["peak_kva"] < len(cells)
                else None
            )
            total_cost = (
                _parse_float(cells[col_map["total_cost"]], prefer_french=prefer_french)
                if "total_cost" in col_map and col_map["total_cost"] < len(cells)
                else None
            )
            billing_days: int | None = None
            if "billing_days" in col_map and col_map["billing_days"] < len(cells):
                d_val = _parse_float(cells[col_map["billing_days"]], prefer_french=prefer_french)
                if d_val is not None and d_val > 0:
                    billing_days = int(round(d_val))

            read_status: str | None = None
            is_estimated = False
            if "read_status" in col_map and col_map["read_status"] < len(cells):
                raw_st = cells[col_map["read_status"]].strip()
                if raw_st:
                    read_status = raw_st
                    if _fold_ascii(raw_st) in {"est", "estimated", "estime", "estimee", "e"}:
                        is_estimated = True

            min_conf: float | None = None
            mean_conf: float | None = None
            needs_review = False
            if table_confs is not None and raw_offset < len(table_confs):
                min_conf, mean_conf = table_confs[raw_offset]
                needs_review = min_conf < OCR_REVIEW_CONFIDENCE_THRESHOLD

            excerpt, _, _ = redact_account_numbers(
                " | ".join(c for c in cells if c),
                tokenizer=tokenizer,
            )
            excerpt = tokenizer.scrub_text(excerpt)

            extracted.append(
                ExtractedBillRow(
                    service_start=svc_start,
                    service_end=svc_end,
                    bill_date=bill_date,
                    usage_value=usage_val,
                    unit=row_unit,
                    peak_kw=peak_kw,
                    peak_kva=peak_kva,
                    total_cost=total_cost,
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method=source_method,
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(excerpt),
                    needs_human_review=needs_review,
                    min_ocr_confidence=min_conf,
                    mean_ocr_confidence=mean_conf,
                    billing_days=billing_days,
                    is_estimated=is_estimated,
                    read_status=read_status,
                )
            )
    return extracted, printed_subtotal


def _extract_peak_kva(text: str, *, prefer_french: bool = False) -> float | None:
    match = _PEAK_KVA_RE.search(text)
    if not match:
        return None
    raw = match.group("kva1") or match.group("kva2")
    return _parse_float(raw, prefer_french=prefer_french)


def _extract_cost(text: str, *, prefer_french: bool = False) -> float | None:
    match = _COST_RE.search(text)
    if not match:
        return None
    raw = match.group("cost1") or match.group("cost2")
    return _parse_float(raw, prefer_french=prefer_french)


def _extract_billing_days(text: str) -> int | None:
    match = _BILLING_DAYS_RE.search(text)
    if not match:
        return None
    raw = match.group("d1") or match.group("d2")
    if raw is None:
        return None
    try:
        val = int(raw)
    except ValueError:
        return None
    return val if val > 0 else None


def _extract_invoice_checksum_fields(
    text: str,
    *,
    prefer_french: bool = False,
) -> tuple[float | None, float | None, float | None, tuple[float, ...]]:
    """Extract meter index deltas (prev, curr, multiplier) and line-item values from bill text."""
    prev_m = _PREV_READ_RE.search(text)
    curr_m = _CURR_READ_RE.search(text)
    mult_m = _MULTIPLIER_RE.search(text)
    prev_val = _parse_float(prev_m.group("val"), prefer_french=prefer_french) if prev_m else None
    curr_val = _parse_float(curr_m.group("val"), prefer_french=prefer_french) if curr_m else None
    mult_val = _parse_float(mult_m.group("val"), prefer_french=prefer_french) if mult_m else None

    line_items: list[float] = []
    for m in _LINE_ITEM_RE.finditer(text):
        val = _parse_float(m.group("val"), prefer_french=prefer_french)
        if val is not None:
            line_items.append(val)

    return prev_val, curr_val, mult_val, tuple(line_items)


def _extract_rows_from_text(
    redacted_text: str,
    *,
    page_number: int,
    provider_name: str | None,
    account_redacted: str | None,
    prefer_french: bool = False,
    source_method: Literal["pdfplumber", "rapidocr_offline"] = "pdfplumber",
    line_confidences: Sequence[tuple[float, float]] | None = None,
    page_ocr_confidences: tuple[float | None, float | None] = (None, None),
) -> list[ExtractedBillRow]:
    extracted: list[ExtractedBillRow] = []
    lines = redacted_text.splitlines()
    prev_read, curr_read, mult_val, line_items = _extract_invoice_checksum_fields(
        redacted_text, prefer_french=prefer_french
    )

    for line_idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        folded = _fold_ascii(stripped)
        if any(
            folded.startswith(tok)
            for tok in ("grand total", "subtotal", "sous-total", "sous total")
        ):
            continue

        min_c: float | None = None
        mean_c: float | None = None
        if line_confidences is not None and line_idx < len(line_confidences):
            min_c, mean_c = line_confidences[line_idx]
        elif source_method == "rapidocr_offline":
            min_c, mean_c = page_ocr_confidences
        needs_rev = min_c is not None and min_c < OCR_REVIEW_CONFIDENCE_THRESHOLD

        period_m = _PERIOD_ROW_RE.search(stripped)
        if period_m:
            usage_val = _parse_float(period_m.group("usage"), prefer_french=prefer_french)
            if usage_val is None:
                continue
            kw_m = _PEAK_KW_RE.search(stripped)
            extracted.append(
                ExtractedBillRow(
                    service_start=period_m.group("start"),
                    service_end=period_m.group("end"),
                    usage_value=usage_val,
                    unit=period_m.group("unit"),
                    peak_kw=(
                        _parse_float(kw_m.group("kw"), prefer_french=prefer_french)
                        if kw_m
                        else None
                    ),
                    peak_kva=_extract_peak_kva(stripped, prefer_french=prefer_french),
                    total_cost=_extract_cost(stripped, prefer_french=prefer_french),
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method=source_method,
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(stripped),
                    needs_human_review=needs_rev,
                    min_ocr_confidence=min_c,
                    mean_ocr_confidence=mean_c,
                    billing_days=_extract_billing_days(stripped),
                )
            )
            continue

        single_m = _SINGLE_DATE_ROW_RE.search(stripped)
        if single_m:
            usage_val = _parse_float(single_m.group("usage"), prefer_french=prefer_french)
            if usage_val is None:
                continue
            kw_m = _PEAK_KW_RE.search(stripped)
            extracted.append(
                ExtractedBillRow(
                    bill_date=single_m.group("bill_date"),
                    usage_value=usage_val,
                    unit=single_m.group("unit"),
                    peak_kw=(
                        _parse_float(kw_m.group("kw"), prefer_french=prefer_french)
                        if kw_m
                        else None
                    ),
                    peak_kva=_extract_peak_kva(stripped, prefer_french=prefer_french),
                    total_cost=_extract_cost(stripped, prefer_french=prefer_french),
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method=source_method,
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(stripped),
                    needs_human_review=needs_rev,
                    min_ocr_confidence=min_c,
                    mean_ocr_confidence=mean_c,
                    billing_days=_extract_billing_days(stripped),
                )
            )

    if extracted:
        # If single bill row on the page and page-level meter reads/line items exist, attach them
        if len(extracted) == 1 and (
            line_items or (prev_read is not None and curr_read is not None)
        ):
            r0 = extracted[0]
            extracted[0] = r0.model_copy(
                update={
                    "previous_read": prev_read,
                    "current_read": curr_read,
                    "meter_multiplier": mult_val,
                    "invoice_subtotal_value": r0.usage_value,
                    "line_item_values": line_items,
                }
            )
        return extracted

    # Single-bill summary block fallback (EN & FR)
    sum_period = _SUMMARY_PERIOD_RE.search(redacted_text)
    sum_usage = _SUMMARY_USAGE_RE.search(redacted_text)
    if sum_period and sum_usage:
        usage_val = _parse_float(sum_usage.group("usage"), prefer_french=prefer_french)
        if usage_val is not None:
            kw_m = _PEAK_KW_RE.search(redacted_text)
            snippet = f"{sum_period.group(0)}; {sum_usage.group(0)}"
            min_c, mean_c = (
                page_ocr_confidences if source_method == "rapidocr_offline" else (None, None)
            )
            needs_rev = min_c is not None and min_c < OCR_REVIEW_CONFIDENCE_THRESHOLD
            extracted.append(
                ExtractedBillRow(
                    service_start=sum_period.group("start"),
                    service_end=sum_period.group("end"),
                    usage_value=usage_val,
                    unit=sum_usage.group("unit"),
                    peak_kw=(
                        _parse_float(kw_m.group("kw"), prefer_french=prefer_french)
                        if kw_m
                        else None
                    ),
                    peak_kva=_extract_peak_kva(redacted_text, prefer_french=prefer_french),
                    total_cost=_extract_cost(redacted_text, prefer_french=prefer_french),
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method=source_method,
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(snippet),
                    needs_human_review=needs_rev,
                    min_ocr_confidence=min_c,
                    mean_ocr_confidence=mean_c,
                    previous_read=prev_read,
                    current_read=curr_read,
                    meter_multiplier=mult_val,
                    invoice_subtotal_value=usage_val,
                    line_item_values=line_items,
                    billing_days=_extract_billing_days(redacted_text),
                )
            )
    return extracted


def render_pdf_pages(
    pdf_path: str | Path,
    page_numbers: Sequence[int],
    *,
    dpi: int = DEFAULT_RENDER_DPI,
) -> dict[int, Any]:
    """Render selected 1-indexed PDF pages to PIL images via pypdfium2 at `dpi`."""
    return render_pdf_pages_for_ocr(pdf_path, page_numbers, dpi=dpi)


def _coerce_vlm_row(
    item: ExtractedBillRow | Mapping[str, Any],
    *,
    page_number: int,
    fallback_provider: str | None,
    fallback_account_redacted: str | None,
    tokenizer: PiiTokenizer,
) -> tuple[ExtractedBillRow, int]:
    """Validate and sanitize a single VLM-returned bill row."""
    if isinstance(item, ExtractedBillRow):
        base = item
    else:
        try:
            base = ExtractedBillRow.model_validate(dict(item))
        except ValidationError as exc:
            raise PdfExtractionError(
                f"VLM extractor returned invalid bill row schema on page {page_number}: {exc}",
                needs_human_review=True,
                scanned_pages=(page_number,),
            ) from exc

    redaction_count = 0
    account_redacted = base.account_number_redacted or fallback_account_redacted
    if base.account_number_redacted is not None and not _OWN_TOKEN_RE.match(
        base.account_number_redacted
    ):
        account_redacted = tokenizer.tokenize(base.account_number_redacted, "account_number")
        redaction_count += 1

    redacted_provider = base.provider_name or fallback_provider
    if redacted_provider is not None:
        redacted_provider = tokenizer.scrub_text(redacted_provider)

    redacted_excerpt = base.raw_excerpt
    if redacted_excerpt is not None:
        redacted_excerpt, excerpt_hits, _ = redact_account_numbers(
            redacted_excerpt, tokenizer=tokenizer
        )
        redacted_excerpt = tokenizer.scrub_text(redacted_excerpt)
        redaction_count += excerpt_hits
        redacted_excerpt = _truncate_excerpt(redacted_excerpt)

    coerced = base.model_copy(
        update={
            "source_method": "multimodal_vlm",
            "page_number": page_number,
            "provider_name": redacted_provider,
            "account_number_redacted": account_redacted,
            "raw_excerpt": redacted_excerpt,
            "needs_human_review": True,
        }
    )
    return coerced, redaction_count


def extract_utility_bill_pdf(
    file_path: str | Path,
    *,
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    use_offline_ocr: bool = True,
    render_dpi: int = DEFAULT_RENDER_DPI,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> PdfExtractionResult:
    """Extract structured utility bill rows from a born-digital, garbled, or scanned PDF."""
    tokenizer = (
        pii_tokenizer
        or (audit.pii_tokenizer if audit is not None else None)
        or PiiTokenizer()
    )
    path = Path(file_path)
    safe_name = tokenizer.scrub_path(path)
    if not path.exists():
        raise PdfExtractionError(f"PDF file not found: {safe_name}", needs_human_review=False)

    local_audit = audit if audit is not None else AuditTrailBuilder(pii_tokenizer=tokenizer)

    try:
        pdf = pdfplumber.open(path)
    except Exception as exc:
        raise PdfExtractionError(
            f"Failed to open PDF utility bill '{safe_name}' (needs_human_review=True): "
            f"{tokenizer.scrub_text(str(exc))}",
            needs_human_review=True,
        ) from exc

    stage1_rows: list[ExtractedBillRow] = []
    triage_records: dict[int, PdfPageTriageRecord] = {}
    stage2_pages: list[int] = []
    scanned_or_garbled_pages: list[int] = []
    provider_name: str | None = None
    account_redacted: str | None = None
    total_redactions = 0
    page_count = 0
    document_table_subtotal: float | None = None

    try:
        page_count = len(pdf.pages)
        if page_count == 0:
            raise PdfExtractionError(
                f"PDF utility bill '{safe_name}' contains zero pages (needs_human_review=True).",
                needs_human_review=True,
            )

        for idx, page in enumerate(pdf.pages, start=1):
            triage_rec, raw_text = triage_pdf_page(page, page_number=idx)
            triage_records[idx] = triage_rec

            if triage_rec.classification in {"scanned_image_only", "garbled_text_layer"}:
                scanned_or_garbled_pages.append(idx)
                stage2_pages.append(idx)
                continue

            # Born-digital page -> Stage 1 pdfplumber extraction
            prefer_fr = _is_french_context(raw_text)
            redacted_text, hits, acct_token = redact_account_numbers(
                raw_text, tokenizer=tokenizer
            )
            redacted_text = tokenizer.scrub_text(redacted_text)
            total_redactions += hits
            if acct_token is not None and account_redacted is None:
                account_redacted = acct_token
            if provider_name is None:
                detected_prov = _detect_provider(redacted_text)
                if detected_prov is not None:
                    provider_name = tokenizer.scrub_text(detected_prov)

            # 1a. Ruled tables
            tables = page.extract_tables() or []
            page_rows, table_sub = _extract_rows_from_tables(
                tables,
                page_number=idx,
                provider_name=provider_name,
                account_redacted=account_redacted,
                tokenizer=tokenizer,
                prefer_french=prefer_fr,
                source_method="pdfplumber",
            )
            if table_sub is not None and document_table_subtotal is None:
                document_table_subtotal = table_sub

            # 1b. Borderless text-aligned tables
            if not page_rows:
                borderless_tables = (
                    page.extract_tables(
                        table_settings={
                            "vertical_strategy": "text",
                            "horizontal_strategy": "text",
                        }
                    )
                    or []
                )
                page_rows, b_sub = _extract_rows_from_tables(
                    borderless_tables,
                    page_number=idx,
                    provider_name=provider_name,
                    account_redacted=account_redacted,
                    tokenizer=tokenizer,
                    prefer_french=prefer_fr,
                    source_method="pdfplumber",
                )
                if b_sub is not None and document_table_subtotal is None:
                    document_table_subtotal = b_sub

            # 1c. Bilingual text-line & summary-block regex parser
            if not page_rows:
                page_rows = _extract_rows_from_text(
                    redacted_text,
                    page_number=idx,
                    provider_name=provider_name,
                    account_redacted=account_redacted,
                    prefer_french=prefer_fr,
                    source_method="pdfplumber",
                )

            if page_rows:
                stage1_rows.extend(page_rows)
            else:
                # Reclassify born_digital page that yielded 0 bill rows -> OCR fallback
                triage_records[idx] = triage_rec.model_copy(
                    update={
                        "classification": "born_digital_no_rows_fallback",
                        "extraction_method": "pending_ocr_fallback",
                        "fallback_reason": "vector_or_unstructured_layout",
                    }
                )
                stage2_pages.append(idx)
    finally:
        pdf.close()

    local_audit.record(
        "pdf_text_extraction",
        (
            f"Stage 1 pdfplumber triaged {page_count} page(s) in '{safe_name}': "
            f"extracted {len(stage1_rows)} row(s); Stage 2 OCR/fallback pages="
            f"{stage2_pages or 'none'}."
        ),
        source_field=safe_name,
        target_field="pdfplumber",
        affected_rows=len(stage1_rows),
    )

    if total_redactions > 0:
        local_audit.record(
            "account_redaction",
            (
                f"Tokenized {total_redactions} account-number occurrence(s) "
                f"(token format: {account_redacted or 'ACCT_001'})."
            ),
            source_field="account_number",
            target_field="account_number_redacted",
            affected_rows=total_redactions,
        )

    stage2_rows: list[ExtractedBillRow] = []
    ocr_engine_used: str | None = None
    ocr_bundle_sha: str | None = None
    offline_verified = True

    if stage2_pages:
        if vlm_extractor is not None:
            rendered_images = render_pdf_pages(path, stage2_pages, dpi=render_dpi)
            local_audit.record(
                "pdf_page_render",
                (
                    f"Rendered {len(rendered_images)} page(s) {stage2_pages} via pypdfium2 "
                    f"at {render_dpi} DPI for Stage 2 multimodal VLM fallback."
                ),
                source_field=safe_name,
                target_field="pypdfium2",
                affected_rows=len(rendered_images),
            )
            vlm_redactions = 0
            for page_num in stage2_pages:
                raw_vlm_items = vlm_extractor(
                    rendered_images[page_num],
                    page_num,
                    (
                        f"file={safe_name}; page={page_num}/{page_count}; "
                        f"provider={provider_name or 'unknown'}"
                    ),
                )
                page_vlm_rows: list[ExtractedBillRow] = []
                for raw_item in raw_vlm_items:
                    coerced, r_hits = _coerce_vlm_row(
                        raw_item,
                        page_number=page_num,
                        fallback_provider=provider_name,
                        fallback_account_redacted=account_redacted,
                        tokenizer=tokenizer,
                    )
                    vlm_redactions += r_hits
                    page_vlm_rows.append(coerced)
                    if provider_name is None and coerced.provider_name is not None:
                        provider_name = coerced.provider_name
                    if account_redacted is None and coerced.account_number_redacted is not None:
                        account_redacted = coerced.account_number_redacted

                stage2_rows.extend(page_vlm_rows)
                triage_records[page_num] = triage_records[page_num].model_copy(
                    update={"extraction_method": "multimodal_vlm"}
                )
                local_audit.record(
                    "pdf_vlm_extraction",
                    (
                        f"Stage 2 multimodal_vlm extracted {len(page_vlm_rows)} row(s) from page "
                        f"{page_num} (flagged needs_human_review=True)."
                    ),
                    source_field=f"page_{page_num}",
                    target_field="multimodal_vlm",
                    affected_rows=len(page_vlm_rows),
                )
            if vlm_redactions > 0:
                local_audit.record(
                    "account_redaction",
                    f"Tokenized {vlm_redactions} account-number value(s) from VLM output.",
                    source_field="account_number",
                    target_field="account_number_redacted",
                    affected_rows=vlm_redactions,
                )
        elif use_offline_ocr:
            active_ocr = ocr_engine if ocr_engine is not None else get_default_offline_ocr_engine()
            ocr_engine_used = active_ocr.engine_name
            ocr_bundle_sha = active_ocr.model_bundle_sha256
            rendered_images = render_pdf_pages_for_ocr(path, stage2_pages, dpi=render_dpi)
            local_audit.record(
                "pdf_page_render",
                (
                    f"Rendered {len(rendered_images)} page(s) {stage2_pages} via pypdfium2 "
                    f"at {render_dpi} DPI for offline local CPU OCR ({ocr_engine_used})."
                ),
                source_field=safe_name,
                target_field="pypdfium2",
                affected_rows=len(rendered_images),
            )

            ocr_redactions = 0
            for page_num in stage2_pages:
                ocr_out = active_ocr.ocr_image(rendered_images[page_num])
                offline_verified = offline_verified and ocr_out.offline_verified
                spatial_rows = reconstruct_spatial_rows(ocr_out.boxes)
                ocr_raw_text = "\n".join(r.text_line for r in spatial_rows)
                prefer_fr = _is_french_context(ocr_raw_text)

                redacted_ocr_text, hits, acct_token = redact_account_numbers(
                    ocr_raw_text, tokenizer=tokenizer
                )
                redacted_ocr_text = tokenizer.scrub_text(redacted_ocr_text)
                ocr_redactions += hits
                if acct_token is not None and account_redacted is None:
                    account_redacted = acct_token
                if provider_name is None:
                    detected_prov = _detect_provider(redacted_ocr_text)
                    if detected_prov is not None:
                        provider_name = tokenizer.scrub_text(detected_prov)

                # Try deterministic XY-band spatial table reconstruction first
                spatial_table, spatial_confs = reconstruct_spatial_table(spatial_rows)
                page_ocr_rows: list[ExtractedBillRow] = []
                if spatial_table:
                    page_ocr_rows, ocr_table_sub = _extract_rows_from_tables(
                        [spatial_table],
                        page_number=page_num,
                        provider_name=provider_name,
                        account_redacted=account_redacted,
                        tokenizer=tokenizer,
                        prefer_french=prefer_fr,
                        source_method="rapidocr_offline",
                        row_confidences_by_table=[spatial_confs],
                    )
                    if ocr_table_sub is not None and document_table_subtotal is None:
                        document_table_subtotal = ocr_table_sub

                # Fallback to bilingual text-line / summary parser on reconstructed rows
                if not page_ocr_rows and redacted_ocr_text.strip():
                    line_confs = [(r.min_confidence, r.mean_confidence) for r in spatial_rows]
                    page_ocr_rows = _extract_rows_from_text(
                        redacted_ocr_text,
                        page_number=page_num,
                        provider_name=provider_name,
                        account_redacted=account_redacted,
                        prefer_french=prefer_fr,
                        source_method="rapidocr_offline",
                        line_confidences=line_confs,
                        page_ocr_confidences=(ocr_out.min_confidence, ocr_out.mean_confidence),
                    )

                stage2_rows.extend(page_ocr_rows)
                triage_records[page_num] = triage_records[page_num].model_copy(
                    update={
                        "extraction_method": ocr_out.engine_name,
                        "mean_ocr_confidence": ocr_out.mean_confidence,
                        "min_ocr_confidence": ocr_out.min_confidence,
                    }
                )
                local_audit.record(
                    "pdf_offline_ocr_extraction",
                    (
                        f"Stage 2 offline {ocr_out.engine_name} extracted {len(page_ocr_rows)} "
                        f"row(s) from page {page_num} "
                        f"(min_conf={ocr_out.min_confidence}, mean_conf={ocr_out.mean_confidence})."
                    ),
                    source_field=f"page_{page_num}",
                    target_field=ocr_out.engine_name,
                    affected_rows=len(page_ocr_rows),
                )

            if ocr_redactions > 0:
                local_audit.record(
                    "account_redaction",
                    f"Tokenized {ocr_redactions} account-number value(s) from offline OCR output.",
                    source_field="account_number",
                    target_field="account_number_redacted",
                    affected_rows=ocr_redactions,
                )
        else:
            raise PdfExtractionError(
                f"needs_human_review=True: PDF '{safe_name}' requires OCR/VLM extraction for "
                f"page(s) {stage2_pages} and offline OCR is disabled.",
                needs_human_review=True,
                scanned_pages=tuple(stage2_pages),
            )

    all_rows = stage1_rows + stage2_rows
    if not all_rows:
        raise PdfExtractionError(
            f"needs_human_review=True: No structured utility bill rows could be extracted "
            f"from '{safe_name}'.",
            needs_human_review=True,
            scanned_pages=tuple(scanned_or_garbled_pages or stage2_pages),
        )

    all_rows_sorted = sorted(
        all_rows,
        key=lambda r: (r.page_number, r.service_start or r.bill_date or ""),
    )
    needs_review = any(r.needs_human_review for r in all_rows_sorted)
    if needs_review:
        review_count = sum(1 for r in all_rows_sorted if r.needs_human_review)
        local_audit.record(
            "pdf_human_review_flag",
            (
                f"Flagged {review_count} PDF-extracted row(s) with needs_human_review=True "
                "for auditor verification."
            ),
            source_field="source_method",
            target_field="needs_human_review",
            affected_rows=review_count,
        )

    method: Literal["pdfplumber", "rapidocr_offline", "multimodal_vlm", "hybrid"]
    if stage1_rows and stage2_rows:
        method = "hybrid"
    elif stage2_rows:
        if any(r.source_method == "multimodal_vlm" for r in stage2_rows):
            method = "multimodal_vlm"
        else:
            method = "rapidocr_offline"
    else:
        method = "pdfplumber"

    ordered_triage = tuple(triage_records[p] for p in sorted(triage_records))
    triage_summary = PdfTriageSummary(
        page_count=page_count,
        pages=ordered_triage,
        ocr_engine=ocr_engine_used,
        ocr_model_bundle_sha256=ocr_bundle_sha,
        offline_verified=offline_verified,
    )

    return PdfExtractionResult(
        file_path=safe_name,
        page_count=page_count,
        source_method=method,
        rows=tuple(all_rows_sorted),
        scanned_pages=tuple(scanned_or_garbled_pages),
        provider_name=provider_name,
        account_number_redacted=account_redacted,
        needs_human_review=needs_review,
        triage_summary=triage_summary,
        document_table_subtotal=document_table_subtotal,
    )


def pdf_result_to_dataframe(result: PdfExtractionResult) -> pd.DataFrame:
    """Convert extracted PDF bill rows into a canonical tabular DataFrame."""
    has_period_range = any(
        r.service_start is not None and r.service_end is not None for r in result.rows
    )
    has_peak_kw = any(r.peak_kw is not None for r in result.rows)
    has_peak_kva = any(r.peak_kva is not None for r in result.rows)
    has_cost = any(r.total_cost is not None for r in result.rows)
    has_provider = any(r.provider_name is not None for r in result.rows)
    has_acct = any(r.account_number_redacted is not None for r in result.rows)
    has_est = any(r.is_estimated for r in result.rows)
    has_status = any(r.read_status is not None for r in result.rows)

    records: list[dict[str, Any]] = []
    for row in result.rows:
        rec: dict[str, Any] = {}
        if has_period_range:
            rec["service_start"] = row.service_start or row.bill_date
            rec["service_end"] = row.service_end
        else:
            rec["bill_date"] = row.bill_date or row.service_start
        rec["usage"] = row.usage_value
        rec["unit"] = row.unit
        if has_peak_kw:
            rec["peak_kw"] = row.peak_kw
        if has_peak_kva:
            rec["peak_kva"] = row.peak_kva
        if has_cost:
            rec["total_cost"] = row.total_cost
        if has_provider:
            rec["provider_name"] = row.provider_name
        if has_acct:
            rec["account_number_redacted"] = row.account_number_redacted
        if has_est:
            rec["is_estimated"] = row.is_estimated
        if has_status:
            rec["read_status"] = row.read_status
        rec["source_method"] = row.source_method
        rec["page_number"] = row.page_number
        rec["needs_human_review"] = row.needs_human_review
        records.append(rec)

    return pd.DataFrame(records)
