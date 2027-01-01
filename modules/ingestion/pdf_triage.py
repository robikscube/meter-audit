"""Deterministic 5-signal per-page PDF triage classifier.

Distinguishes born-digital pages from image-only scans and legacy-copier garbled
text layers before deciding whether Stage 1 (pdfplumber) or Stage 2 (offline RapidOCR)
should extract utility billing rows.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any, Final

from contracts import PdfPageTriageClassification, PdfPageTriageRecord

_MIN_TEXT_CHARS: Final[int] = 25
_IMAGE_HEAVY_COVERAGE: Final[float] = 0.70
_IMAGE_HEAVY_MIN_CHARS: Final[int] = 80
_MAX_CID_GARBAGE_RATIO: Final[float] = 0.02
_MIN_NUMERIC_PARSE_RATE: Final[float] = 0.95
_MIN_NUMERIC_CANDIDATES: Final[int] = 5
_MIN_PRINTABLE_LATIN_RATIO: Final[float] = 0.92
_DENSE_GIBBERISH_MIN_CHARS: Final[int] = 150
_DENSE_GIBBERISH_MAX_ENTROPY: Final[float] = 5.3

_CID_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"\(cid:\d+\)")

# UTF-8-decoded-as-Latin-1 mojibake markers common on broken Québec / bilingual PDFs.
_MOJIBAKE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Ã©|Ã¨|Ãª|Ã«|Ã\xa0|Ã |Ã¢|Ã§|Ã´|Ã»|Ã¹|Ã®|Ã¯|Ã‰|Ãˆ|ÃŠ|Ã‡|Â³|Â²|Â°|â€™|â€“|â€”|â€œ|â€\x9d)"
)

# Broken French utility stems where accents collapsed to '?' or replacement placeholders.
_BROKEN_FRENCH_STEM_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:"
    r"p[?\ufffd]riode|"
    r"qu[?\ufffd]bec|"
    r"[?\ufffd]nergir|"
    r"f[?\ufffd]vr\.?|"
    r"d[?\ufffd]c\.?|"
    r"ao[?\ufffd]t|"
    r"co[?\ufffd]t|"
    r"montr[?\ufffd]al|"
    r"num[?\ufffd]ro|"
    r"consomm[?\ufffd]|"
    r"factur[?\ufffd]|"
    r"[?\ufffd]lectricit[?\ufffd]|"
    r"r[?\ufffd]fact"
    r")"
)

# Bilingual numeric grammar (English or French-Canadian/SI numbers, after stripping currency/unit).
_CLEAN_NUMERIC_RE: Final[re.Pattern[str]] = re.compile(
    r"^[+-]?(?:"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d{1,3}(?:\.\d{3})+,\d+"
    r"|\d+(?:[.,]\d+)?"
    r")$"
)
_CORRUPT_OCR_NUM_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^[lIO|][.,]\d{2,}$|^\d+[OIlS]\d*(?:[.,]\d+)?$|^\d+[.,]\d+[.,]\d+$"
)

# Tokens containing digits that are NOT consumption/financial numbers (excluded from numeric rate).
_EXCLUDE_NON_NUMERIC_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)^(?:"
    r"\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?"  # ISO date / YYYY-MM
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"  # slash/dash date
    r"|\d{1,2}:\d{2}(?::\d{2})?"  # time of day
    r"|1er|2e|3e|\d+(?:st|nd|rd|th)"  # ordinals
    r"|[A-Za-z]{2,}[\-_:#]?\d+[A-Za-z0-9\-_]*"  # identifiers (ACCT_001, MTR-8844, H3B)
    r"|[A-Za-z]\d[A-Za-z]"  # Canadian postal half 1
    r"|\d[A-Za-z]\d"  # Canadian postal half 2
    r"|\d{2,4}(?:-\d{2,4}){2,}"  # account/phone dashed numbers (9988-7766-1234, 514-555-0199)
    r"|m3|m³|sm3|co2|co₂|no2|v\d+(?:\.\d+)*"  # chemical/SI/version tokens
    r")$"
)
_TRAILING_UNIT_OR_CURR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:kwh|mwh|wh|kw|kva|gj|mj|m3|m³|sm3|therms?|thm|ccf|mcf|mmbtu|btu|cad|usd|%|°c|c|\$)$"
)
_LEADING_CURR_RE: Final[re.Pattern[str]] = re.compile(r"^[\$€£]+")

_DATE_ANCHOR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:"
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    r"|\b(?:jan(?:vier|v\.?|uary)?|f[ée]v(?:r\.?|rier)?|feb(?:ruary)?|mar(?:s|ch)?|"
    r"avr(?:il|\.)?|apr(?:il)?|mai|may|juin|jun(?:e)?|juil(?:let|\.)?|jul(?:y)?|"
    r"ao[ûu]t|aug(?:ust)?|sept(?:embre|\.)?|sep(?:tember)?|oct(?:obre|ober|\.)?|"
    r"nov(?:embre|ember|\.)?|d[ée]c(?:embre|\.)?|dec(?:ember)?)\b"
    r")"
)
_DOMAIN_ANCHOR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:\bkwh\b|\bmwh\b|\bkw\b|\bkva\b|\bm3\b|m³|\bgj\b|\btherms?\b|\bccf\b|\$|"
    r"\bhydro\b|\b[ée]nergir\b|\busage\b|\bconsommation\b|\bperiod\b|\bp[ée]riode\b|"
    r"\bmeter\b|\bcompteur\b|\baccount\b|\bcompte\b|\bbill\b|\bfacture\b)"
)

_ALLOWED_EXTRA_CHARS: Final[frozenset[str]] = frozenset(
    "\u00a0\u202f\u2007\u2013\u2014\u2018\u2019\u201c\u201d\u00ab\u00bb"
    "\u00b0\u00b2\u00b3\u00b5\u03bc\u2022\u00b1\u00d7\u00f7\u2264\u2265"
    "\u20ac\u00a3\u00a2\u00a7\u2026\u2116"
)


def _compute_image_area_coverage(page: Any) -> float:
    width = float(getattr(page, "width", 0.0) or 0.0)
    height = float(getattr(page, "height", 0.0) or 0.0)
    page_area = width * height
    if page_area <= 0.0:
        return 0.0
    images = getattr(page, "images", None) or ()
    total_img_area = 0.0
    for img in images:
        try:
            x0 = max(0.0, float(img.get("x0", 0.0)))
            x1 = min(width, float(img.get("x1", 0.0)))
            top = max(0.0, float(img.get("top", 0.0)))
            bottom = min(height, float(img.get("bottom", 0.0)))
            if x1 > x0 and bottom > top:
                total_img_area += (x1 - x0) * (bottom - top)
        except (TypeError, ValueError, AttributeError):
            continue
    return min(1.0, total_img_area / page_area)


def _compute_cid_garbage_ratio(raw_text: str, non_ws_chars: int) -> float:
    if non_ws_chars <= 0:
        return 0.0
    cid_chars = sum(len(m.group(0)) for m in _CID_TOKEN_RE.finditer(raw_text))
    bad_chars = 0
    for ch in raw_text:
        if ch.isspace():
            continue
        code = ord(ch)
        if ch == "\ufffd" or (0xE000 <= code <= 0xF8FF) or code < 0x20 or (0x7F <= code <= 0x9F):
            bad_chars += 1
    return min(1.0, (cid_chars + bad_chars) / non_ws_chars)


def _compute_numeric_parse_rate(raw_text: str) -> tuple[float | None, int]:
    """Return `(numeric_parse_rate, candidate_count)` over bilingual numeric tokens."""
    # Pre-strip CID tokens so `(cid:42)` doesn't inflate numeric candidates.
    cleaned_text = _CID_TOKEN_RE.sub(" ", raw_text)
    raw_tokens = re.split(r"\s+", cleaned_text)

    candidates = 0
    valid = 0
    for raw_tok in raw_tokens:
        tok = raw_tok.strip("()[]{}:;\"'`<>•|")
        if not tok:
            continue
        if _EXCLUDE_NON_NUMERIC_RE.match(tok):
            continue

        has_digit = any(ch.isdigit() for ch in tok)
        looks_corrupt_num = bool(_CORRUPT_OCR_NUM_PREFIX_RE.match(tok))
        if not has_digit and not looks_corrupt_num:
            continue

        stripped = _LEADING_CURR_RE.sub("", tok)
        stripped = _TRAILING_UNIT_OR_CURR_RE.sub("", stripped).strip()
        if not stripped:
            continue
        if _EXCLUDE_NON_NUMERIC_RE.match(stripped):
            continue

        # Ignore pure alphanumeric words/codes like "Rate2", "Tier1", "Phase3", "L1", "G9"
        # unless they look like corrupted OCR numerals (multiple digits mixed with O/I/l/S).
        if re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ]{1,12}\d{1,2}", stripped):
            continue

        candidates += 1
        if _CLEAN_NUMERIC_RE.match(stripped):
            valid += 1

    if candidates == 0:
        return None, 0
    return round(valid / candidates, 6), candidates


def _is_printable_latin_or_si(ch: str) -> bool:
    code = ord(ch)
    if 0x20 <= code <= 0x7E:
        return True
    if 0x00C0 <= code <= 0x024F:  # Latin-1 Supplement letters + Latin Extended-A/B
        return True
    return ch in _ALLOWED_EXTRA_CHARS


def _check_diacritic_integrity(raw_text: str, non_ws_chars: int) -> tuple[bool, str | None]:
    if non_ws_chars == 0:
        return True, None
    if _MOJIBAKE_RE.search(raw_text):
        return False, "utf8_latin1_mojibake_detected"
    broken_stems = _BROKEN_FRENCH_STEM_RE.findall(raw_text)
    if broken_stems:
        return False, "broken_french_diacritic_stems"

    # Check orphaned combining marks (Mn without preceding Latin letter)
    prev_ch = ""
    for ch in raw_text:
        if unicodedata.category(ch) == "Mn" and (not prev_ch or not prev_ch.isalpha()):
            return False, "orphaned_combining_diacritic"
        prev_ch = ch

    cleaned = _CID_TOKEN_RE.sub("", raw_text)
    non_ws = [ch for ch in cleaned if not ch.isspace()]
    if non_ws:
        printable = sum(1 for ch in non_ws if _is_printable_latin_or_si(ch))
        if (printable / len(non_ws)) < _MIN_PRINTABLE_LATIN_RATIO:
            return False, "low_printable_latin_ratio"

    return True, None


def _shannon_entropy(text: str) -> float:
    non_ws = [ch for ch in text if not ch.isspace()]
    n = len(non_ws)
    if n == 0:
        return 0.0
    counts = Counter(non_ws)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def triage_pdf_page_text(
    raw_text: str,
    *,
    page_number: int,
    image_area_coverage: float = 0.0,
) -> PdfPageTriageRecord:
    """Classify a single PDF page deterministically from extracted text and image coverage."""
    non_ws_chars = len(re.sub(r"\s+", "", raw_text))
    cid_ratio = round(_compute_cid_garbage_ratio(raw_text, non_ws_chars), 6)
    numeric_rate, numeric_candidates = _compute_numeric_parse_rate(raw_text)
    diacritic_ok, diacritic_reason = _check_diacritic_integrity(raw_text, non_ws_chars)

    classification: PdfPageTriageClassification = "born_digital"
    fallback_reason: str | None = None

    # Signal 1: Scanned / image-only page
    if non_ws_chars < _MIN_TEXT_CHARS or (
        image_area_coverage >= _IMAGE_HEAVY_COVERAGE and non_ws_chars < _IMAGE_HEAVY_MIN_CHARS
    ):
        classification = "scanned_image_only"
        fallback_reason = (
            "low_embedded_text_density"
            if non_ws_chars < _MIN_TEXT_CHARS
            else "high_image_coverage_sparse_text"
        )
    # Signal 2: CID / replacement / PUA / control character ratio
    elif cid_ratio > _MAX_CID_GARBAGE_RATIO:
        classification = "garbled_text_layer"
        fallback_reason = f"cid_garbage_ratio_exceeded:{cid_ratio:.4f}"
    # Signal 3: Numeric parse rate on candidate tokens
    elif (
        numeric_candidates >= _MIN_NUMERIC_CANDIDATES
        and numeric_rate is not None
        and numeric_rate < _MIN_NUMERIC_PARSE_RATE
    ):
        classification = "garbled_text_layer"
        fallback_reason = f"numeric_parse_rate_below_threshold:{numeric_rate:.4f}"
    # Signal 4: Diacritic / mojibake / printable Latin integrity
    elif not diacritic_ok:
        classification = "garbled_text_layer"
        fallback_reason = diacritic_reason or "diacritic_integrity_failed"
    # Signal 5: Dense high-entropy gibberish with zero date/unit/currency anchors
    elif (
        non_ws_chars >= _DENSE_GIBBERISH_MIN_CHARS
        and not _DATE_ANCHOR_RE.search(raw_text)
        and not _DOMAIN_ANCHOR_RE.search(raw_text)
        and _shannon_entropy(raw_text) > _DENSE_GIBBERISH_MAX_ENTROPY
    ):
        classification = "garbled_text_layer"
        fallback_reason = "dense_high_entropy_gibberish"

    extraction_method = (
        "pdfplumber" if classification == "born_digital" else "pending_ocr_fallback"
    )
    return PdfPageTriageRecord(
        page_number=page_number,
        classification=classification,
        text_density_chars=non_ws_chars,
        numeric_parse_rate=numeric_rate,
        cid_garbage_ratio=cid_ratio,
        diacritic_integrity_ok=diacritic_ok,
        extraction_method=extraction_method,
        fallback_reason=fallback_reason,
    )


def triage_pdf_page(page: Any, *, page_number: int) -> tuple[PdfPageTriageRecord, str]:
    """Run deterministic 5-signal triage on a `pdfplumber` Page object."""
    raw_text = str(page.extract_text() or "")
    img_coverage = _compute_image_area_coverage(page)
    record = triage_pdf_page_text(
        raw_text,
        page_number=page_number,
        image_area_coverage=img_coverage,
    )
    return record, raw_text
