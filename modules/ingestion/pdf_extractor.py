"""Hybrid two-stage PDF utility bill extractor.

Stage 1: Deterministic offline `pdfplumber` text/table extraction for born-digital PDFs.
Stage 2: `pypdfium2` 200 DPI page rendering + pluggable multimodal VLM adapter for
         scanned/sparse PDFs. Fails closed with `PdfExtractionError(needs_human_review=True)`
         when scanned/unparseable and no VLM callable is configured.

Golden Rule: never invent, estimate, or interpolate missing consumption values.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

import pandas as pd  # type: ignore[import-untyped]
import pdfplumber
import pypdfium2 as pdfium  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import PdfExtractionError
from modules.ingestion.pii_scrubber import PiiTokenizer
from modules.ingestion.schema_mapper import extract_unit_from_header

DEFAULT_RENDER_DPI = 200
_MIN_TEXT_CHARS_PER_PAGE = 25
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
    r"(?im)^\s*(?:utility|provider|supplier|billed\s+by)\s*[:\-]\s*([^\r\n]{2,80})$"
)
_PROVIDER_FALLBACK_RE = re.compile(
    r"(?i)\b(?:utility|energy|electric|electricity|power|gas|hydro|coned|pg&e|enbridge)\b"
)

_DATE_TOKEN = (
    r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    r"|\d{4}[-/]\d{1,2}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r"|[A-Za-z]{3,9}\s+\d{4})"
)
_UNIT_TOKEN = r"(?:kWh|Wh|MWh|therms?|thm|CCF|MCF|m3|m³|sm3|GJ|MJ|MMBtu|Btu)"
_NUM_TOKEN = r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?"

_PERIOD_ROW_RE = re.compile(
    rf"(?P<start>{_DATE_TOKEN})\s*(?:to|through|thru|–|—|-)\s*(?P<end>{_DATE_TOKEN})"
    rf"[^\r\n]{{0,50}}?(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})\b",
    re.IGNORECASE,
)
_SINGLE_DATE_ROW_RE = re.compile(
    rf"(?P<bill_date>{_DATE_TOKEN})"
    rf"\s+(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})\b",
    re.IGNORECASE,
)
_SUMMARY_PERIOD_RE = re.compile(
    rf"(?i)(?:service|billing|meter|read)\s*(?:period|dates?)\s*[:\-]\s*"
    rf"(?P<start>{_DATE_TOKEN})\s*(?:to|through|thru|–|—|-)\s*(?P<end>{_DATE_TOKEN})"
)
_SUMMARY_USAGE_RE = re.compile(
    rf"(?i)(?:total\s+)?(?:usage|consumption|energy\s+used|billed\s+usage)\s*[:\-]?\s*"
    rf"(?P<usage>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})\b"
)
_PEAK_KW_RE = re.compile(
    rf"(?i)(?:peak|max(?:imum)?|billed)?\s*demand\s*[:\-]?\s*(?P<kw>{_NUM_TOKEN})\s*kW\b"
)
_PEAK_KVA_RE = re.compile(
    rf"(?i)(?:(?:peak|max(?:imum)?|billed)?\s*demand\s*[:\-]?\s*(?P<kva1>{_NUM_TOKEN})\s*kVA\b"
    rf"|(?:peak|max(?:imum)?|billed)\s*kVA\s*[:\-]?\s*(?P<kva2>{_NUM_TOKEN})\b)"
)
_COST_RE = re.compile(
    rf"(?i)(?:total\s+(?:amount\s+due|charges?|cost|bill)|amount\s+due|cost)\s*[:\-]?\s*"
    rf"\$?\s*(?P<cost>{_NUM_TOKEN})"
)
_INLINE_NUM_UNIT_RE = re.compile(
    rf"^\s*(?P<num>{_NUM_TOKEN})\s*(?P<unit>{_UNIT_TOKEN})?\s*$",
    re.IGNORECASE,
)
_HEADER_DATE_TOKENS = ("date", "period", "start", "end", "month", "from", "to", "bill", "read")
_HEADER_USAGE_TOKENS = (
    "usage",
    "consumption",
    "energy",
    "kwh",
    "wh",
    "mwh",
    "therm",
    "ccf",
    "mcf",
    "m3",
    "m³",
    "gj",
)
_SKIP_ROW_TOKENS = ("total", "subtotal", "grand total", "average", "avg", "summary")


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
    source_method: Literal["pdfplumber", "multimodal_vlm"] = "pdfplumber"
    page_number: int = 1
    raw_excerpt: str | None = None
    needs_human_review: bool = False

    @field_validator("usage_value", "peak_kw", "peak_kva", "total_cost")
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
    """Complete result from the hybrid two-stage PDF utility bill extractor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    page_count: int
    source_method: Literal["pdfplumber", "multimodal_vlm", "hybrid"]
    rows: tuple[ExtractedBillRow, ...]
    scanned_pages: tuple[int, ...] = ()
    provider_name: str | None = None
    account_number_redacted: str | None = None
    needs_human_review: bool = False


class VlmPageExtractor(Protocol):
    """Pluggable multimodal VLM adapter callable for scanned or sparse PDF pages."""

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
    """Tokenize account numbers deterministically, returning `(redacted_text, count, last_token)`.

    Replaces legacy partial ``****1234`` masking with full opaque tokens (e.g. ``ACCT_001``)
    via :class:`PiiTokenizer`.
    """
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
    for line in text.splitlines()[:6]:
        cleaned = line.strip()
        if (
            3 <= len(cleaned) <= 70
            and _PROVIDER_FALLBACK_RE.search(cleaned)
            and not _ACCOUNT_LABEL_RE.search(cleaned)
            and not re.search(r"(?i)statement|invoice|summary\s+page|page\s+\d", cleaned)
        ):
            return cleaned
    return None


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    cleaned = raw.replace("$", "").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _parse_usage_cell(raw: str | None) -> tuple[float | None, str | None]:
    if raw is None:
        return None, None
    text = raw.strip()
    if not text:
        return None, None
    match = _INLINE_NUM_UNIT_RE.match(text)
    if match:
        return _parse_float(match.group("num")), match.group("unit")
    return _parse_float(text), None


def _normalize_cell(cell: Any) -> str:
    if cell is None:
        return ""
    return re.sub(r"\s+", " ", str(cell)).strip()


def _find_table_column_indices(headers: Sequence[str]) -> dict[str, int] | None:
    norm_headers = [h.lower() for h in headers]
    has_date = any(any(tok in h for tok in _HEADER_DATE_TOKENS) for h in norm_headers)
    has_usage = any(any(tok in h for tok in _HEADER_USAGE_TOKENS) for h in norm_headers)
    if not (has_date and has_usage):
        return None

    indices: dict[str, int] = {}
    for idx, h in enumerate(norm_headers):
        if "start" in h or "from" in h:
            indices.setdefault("service_start", idx)
        elif "end" in h or h == "to" or "thru" in h or "through" in h:
            indices.setdefault("service_end", idx)
        elif "date" in h or "month" in h or "period" in h:
            indices.setdefault("bill_date", idx)
        elif ("peak" in h or "demand" in h or "billed" in h) and "kva" in h and "kvah" not in h:
            indices.setdefault("peak_kva", idx)
        elif (
            ("peak" in h or "demand" in h or "billed" in h)
            and "kw" in h
            and "kwh" not in h
            and "kva" not in h
        ):
            indices.setdefault("peak_kw", idx)
        elif any(tok in h for tok in ("cost", "charge", "amount", "$", "usd", "cad")):
            indices.setdefault("total_cost", idx)
        elif h in {"unit", "units", "uom"}:
            indices.setdefault("unit", idx)
        elif any(tok in h for tok in _HEADER_USAGE_TOKENS) and "cost" not in h:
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
) -> list[ExtractedBillRow]:
    extracted: list[ExtractedBillRow] = []

    for table in tables:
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

        for raw_row in table[header_idx + 1 :]:
            cells = [_normalize_cell(c) for c in raw_row]
            if not any(cells):
                continue
            first_non_empty = next((c.lower() for c in cells if c), "")
            if any(
                first_non_empty == tok or first_non_empty.startswith(f"{tok} ")
                for tok in _SKIP_ROW_TOKENS
            ):
                continue

            usage_raw = cells[col_map["usage"]] if col_map["usage"] < len(cells) else ""
            usage_val, inline_unit = _parse_usage_cell(usage_raw)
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

            # Handle single combined period cell like "2024-01-01 - 2024-01-31"
            if svc_start is None and svc_end is None and bill_date is not None:
                range_m = re.match(
                    rf"^\s*(?P<s>{_DATE_TOKEN})\s*(?:to|through|thru|–|—|-)\s*(?P<e>{_DATE_TOKEN})\s*$",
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
                _parse_float(cells[col_map["peak_kw"]])
                if "peak_kw" in col_map and col_map["peak_kw"] < len(cells)
                else None
            )
            peak_kva = (
                _parse_float(cells[col_map["peak_kva"]])
                if "peak_kva" in col_map and col_map["peak_kva"] < len(cells)
                else None
            )
            total_cost = (
                _parse_float(cells[col_map["total_cost"]])
                if "total_cost" in col_map and col_map["total_cost"] < len(cells)
                else None
            )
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
                    source_method="pdfplumber",
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(excerpt),
                    needs_human_review=False,
                )
            )
    return extracted


def _extract_peak_kva(text: str) -> float | None:
    match = _PEAK_KVA_RE.search(text)
    if not match:
        return None
    raw = match.group("kva1") or match.group("kva2")
    return _parse_float(raw)


def _extract_rows_from_text(
    redacted_text: str,
    *,
    page_number: int,
    provider_name: str | None,
    account_redacted: str | None,
) -> list[ExtractedBillRow]:
    extracted: list[ExtractedBillRow] = []
    for line in redacted_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(stripped.lower().startswith(tok) for tok in ("grand total", "subtotal")):
            continue
        period_m = _PERIOD_ROW_RE.search(stripped)
        if period_m:
            usage_val = _parse_float(period_m.group("usage"))
            if usage_val is None:
                continue
            kw_m = _PEAK_KW_RE.search(stripped)
            cost_m = _COST_RE.search(stripped)
            extracted.append(
                ExtractedBillRow(
                    service_start=period_m.group("start"),
                    service_end=period_m.group("end"),
                    usage_value=usage_val,
                    unit=period_m.group("unit"),
                    peak_kw=_parse_float(kw_m.group("kw")) if kw_m else None,
                    peak_kva=_extract_peak_kva(stripped),
                    total_cost=_parse_float(cost_m.group("cost")) if cost_m else None,
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method="pdfplumber",
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(stripped),
                    needs_human_review=False,
                )
            )
            continue

        single_m = _SINGLE_DATE_ROW_RE.search(stripped)
        if single_m:
            usage_val = _parse_float(single_m.group("usage"))
            if usage_val is None:
                continue
            kw_m = _PEAK_KW_RE.search(stripped)
            cost_m = _COST_RE.search(stripped)
            extracted.append(
                ExtractedBillRow(
                    bill_date=single_m.group("bill_date"),
                    usage_value=usage_val,
                    unit=single_m.group("unit"),
                    peak_kw=_parse_float(kw_m.group("kw")) if kw_m else None,
                    peak_kva=_extract_peak_kva(stripped),
                    total_cost=_parse_float(cost_m.group("cost")) if cost_m else None,
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method="pdfplumber",
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(stripped),
                    needs_human_review=False,
                )
            )

    if extracted:
        return extracted

    # Single-bill summary block fallback (e.g., "Service Period: ... \n Total Usage: 1,245 kWh")
    sum_period = _SUMMARY_PERIOD_RE.search(redacted_text)
    sum_usage = _SUMMARY_USAGE_RE.search(redacted_text)
    if sum_period and sum_usage:
        usage_val = _parse_float(sum_usage.group("usage"))
        if usage_val is not None:
            kw_m = _PEAK_KW_RE.search(redacted_text)
            cost_m = _COST_RE.search(redacted_text)
            snippet = f"{sum_period.group(0)}; {sum_usage.group(0)}"
            extracted.append(
                ExtractedBillRow(
                    service_start=sum_period.group("start"),
                    service_end=sum_period.group("end"),
                    usage_value=usage_val,
                    unit=sum_usage.group("unit"),
                    peak_kw=_parse_float(kw_m.group("kw")) if kw_m else None,
                    peak_kva=_extract_peak_kva(redacted_text),
                    total_cost=_parse_float(cost_m.group("cost")) if cost_m else None,
                    provider_name=provider_name,
                    account_number_redacted=account_redacted,
                    source_method="pdfplumber",
                    page_number=page_number,
                    raw_excerpt=_truncate_excerpt(snippet),
                    needs_human_review=False,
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
    scale = dpi / 72.0
    images: dict[int, Any] = {}
    pdf_doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(pdf_doc)
        for page_num in page_numbers:
            if page_num < 1 or page_num > total_pages:
                raise PdfExtractionError(
                    f"Requested page {page_num} is out of bounds for {total_pages}-page PDF.",
                    needs_human_review=True,
                )
            page = pdf_doc[page_num - 1]
            bitmap = page.render(scale=scale)
            try:
                images[page_num] = bitmap.to_pil()
            finally:
                bitmap.close()
                page.close()
    finally:
        pdf_doc.close()
    return images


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
    render_dpi: int = DEFAULT_RENDER_DPI,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> PdfExtractionResult:
    """Extract structured utility bill rows from a born-digital or scanned PDF."""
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
    scanned_pages: list[int] = []
    provider_name: str | None = None
    account_redacted: str | None = None
    total_redactions = 0
    page_count = 0

    try:
        page_count = len(pdf.pages)
        if page_count == 0:
            raise PdfExtractionError(
                f"PDF utility bill '{safe_name}' contains zero pages (needs_human_review=True).",
                needs_human_review=True,
            )

        for idx, page in enumerate(pdf.pages, start=1):
            raw_text = page.extract_text() or ""
            non_ws_len = len(re.sub(r"\s+", "", raw_text))
            if non_ws_len < _MIN_TEXT_CHARS_PER_PAGE:
                scanned_pages.append(idx)
                continue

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

            tables = page.extract_tables() or []
            page_rows = _extract_rows_from_tables(
                tables,
                page_number=idx,
                provider_name=provider_name,
                account_redacted=account_redacted,
                tokenizer=tokenizer,
            )
            if not page_rows:
                page_rows = _extract_rows_from_text(
                    redacted_text,
                    page_number=idx,
                    provider_name=provider_name,
                    account_redacted=account_redacted,
                )
            stage1_rows.extend(page_rows)
    finally:
        pdf.close()

    local_audit.record(
        "pdf_text_extraction",
        (
            f"Stage 1 pdfplumber inspected {page_count} page(s) in '{safe_name}': "
            f"extracted {len(stage1_rows)} row(s); sparse/scanned pages={scanned_pages or 'none'}."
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

    # Determine whether Stage 2 vision fallback is needed
    target_vlm_pages: list[int]
    if scanned_pages:
        target_vlm_pages = list(scanned_pages)
    elif not stage1_rows:
        target_vlm_pages = list(range(1, page_count + 1))
    else:
        target_vlm_pages = []

    vlm_rows: list[ExtractedBillRow] = []
    if target_vlm_pages:
        if vlm_extractor is None:
            raise PdfExtractionError(
                f"needs_human_review=True: PDF '{safe_name}' requires OCR/VLM extraction for "
                f"page(s) {target_vlm_pages} (scanned or unstructured layout), and no multimodal "
                "VLM extractor is configured. Provide a VLM callable or upload CSV/Excel data.",
                needs_human_review=True,
                scanned_pages=tuple(target_vlm_pages),
            )

        rendered_images = render_pdf_pages(path, target_vlm_pages, dpi=render_dpi)
        local_audit.record(
            "pdf_page_render",
            (
                f"Rendered {len(rendered_images)} page(s) {target_vlm_pages} via pypdfium2 "
                f"at {render_dpi} DPI for Stage 2 multimodal VLM fallback."
            ),
            source_field=safe_name,
            target_field="pypdfium2",
            affected_rows=len(rendered_images),
        )

        vlm_redactions = 0
        for page_num in target_vlm_pages:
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

            vlm_rows.extend(page_vlm_rows)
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

    all_rows = stage1_rows + vlm_rows
    if not all_rows:
        raise PdfExtractionError(
            f"needs_human_review=True: No structured utility bill rows could be extracted "
            f"from '{safe_name}'.",
            needs_human_review=True,
            scanned_pages=tuple(target_vlm_pages),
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

    method: Literal["pdfplumber", "multimodal_vlm", "hybrid"]
    if stage1_rows and vlm_rows:
        method = "hybrid"
    elif vlm_rows:
        method = "multimodal_vlm"
    else:
        method = "pdfplumber"

    return PdfExtractionResult(
        file_path=safe_name,
        page_count=page_count,
        source_method=method,
        rows=tuple(all_rows_sorted),
        scanned_pages=tuple(scanned_pages),
        provider_name=provider_name,
        account_number_redacted=account_redacted,
        needs_human_review=needs_review,
    )


def pdf_result_to_dataframe(result: PdfExtractionResult) -> pd.DataFrame:
    """Convert extracted PDF bill rows into a canonical tabular DataFrame."""
    has_period_range = any(
        r.service_start is not None and r.service_end is not None for r in result.rows
    )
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
        if any(r.peak_kw is not None for r in result.rows):
            rec["peak_kw"] = row.peak_kw
        if any(r.peak_kva is not None for r in result.rows):
            rec["peak_kva"] = row.peak_kva
        if any(r.total_cost is not None for r in result.rows):
            rec["total_cost"] = row.total_cost
        if any(r.provider_name is not None for r in result.rows):
            rec["provider_name"] = row.provider_name
        if any(r.account_number_redacted is not None for r in result.rows):
            rec["account_number_redacted"] = row.account_number_redacted
        rec["source_method"] = row.source_method
        rec["page_number"] = row.page_number
        rec["needs_human_review"] = row.needs_human_review
        records.append(rec)

    return pd.DataFrame(records)
