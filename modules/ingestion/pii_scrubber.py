"""Legacy pure-stdlib deterministic local PII tokenizer and bilingual EN/FR scrubber.

.. deprecated:: 2.8.3
   Retired from all runtime MCP egress paths in Gate 2.8.3 (``v2.8.3``). Runtime
   ingestion, server, and review-board paths now enforce strict allowlist-only column/field
   projection and one-way opaque SHA-256 source handles (see ``modules.ingestion.allowlist``)
   with zero ``logs/pii_token_map.json`` creation and zero reversible tokens
   (``CUST_001``/``ACCT_001``/``METER_001``/``ADDR_001``) in LLM-visible outputs.
   Retained solely for backwards compatibility with isolated legacy unit tests.

Zero external dependencies (stdlib only).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from contracts import SCHEMA_VERSION, PiiRedactionSummary

PiiCategory = Literal["customer_name", "account_number", "meter_serial", "civic_address"]
_InternalCategory = Literal[
    "customer_name",
    "account_number",
    "meter_serial",
    "civic_address",
    "email",
    "phone",
]

PII_TOKEN_MAP_REL_PATH: Final[Literal["logs/pii_token_map.json"]] = "logs/pii_token_map.json"

_CATEGORY_PREFIX: Final[dict[_InternalCategory, str]] = {
    "customer_name": "CUST",
    "account_number": "ACCT",
    "meter_serial": "METER",
    "civic_address": "ADDR",
    "email": "EMAIL",
    "phone": "PHONE",
}
_VALID_PUBLIC_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"customer_name", "account_number", "meter_serial", "civic_address"}
)
_PREFIX_TO_CATEGORY: Final[dict[str, _InternalCategory]] = {
    prefix: cat for cat, prefix in _CATEGORY_PREFIX.items()
}
_SAFE_REL_DIRS: Final[frozenset[str]] = frozenset({"raw", "cleaned", "exports", "logs"})

# Matches already-assigned opaque tokens so re-scrubbing is strictly idempotent.
_OWN_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3}$"
)
_OWN_TOKEN_ANYWHERE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9])(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3}(?![A-Za-z0-9])"
)

# Stop lookahead for labeled fields so adjacent labels on the same line stay intact.
_NEXT_LABEL_STOP: Final[str] = (
    r"(?="
    r"(?:\s*[|\r\n;])"
    r"|(?:\s+(?:account|acct|compte|num[ée]ro\s+de\s+compte|no\.?\s*de\s+compte|"
    r"n[°º]\s*de\s+compte|meter\s*(?:#|no\.?|number|s/n|serial)|compteur|"
    r"num[ée]ro\s+de\s+s[ée]rie|no\.?\s*de\s+s[ée]rie|no\.?\s*de\s+compteur|"
    r"serial\s*(?:#|no\.?|number)|s/n|"
    r"(?:service|billing|mailing|premise|site)\s+address|adresse|"
    r"customer|client|nom\s+du\s+client|titulaire|"
    r"phone|tel(?:ephone)?|t[ée]l[ée]phone|t[ée]l\.?|fax|"
    r"email|e-mail|courriel|"
    r"service\s+period|billing\s+period|p[ée]riode|"
    r"total\s+(?:usage|consumption|amount|cost)|usage|consumption|"
    r"peak\s+demand|demand|kwh|mwh|therms?|gj|cost|amount\s+due)\s*[:#\-])"
    r"|$)"
)

# 1. Emails
_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?![A-Za-z0-9])"
)

# 2. Phone numbers (require formatting separators to avoid matching kWh readings or integers)
_PHONE_LABELED_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:phone|tel(?:ephone)?|t[ée]l[ée]phone|t[ée]l\.?|fax|t[ée]l[ée]c\.?)\s*[:#\-]?\s*)"
    r"(\+?1?[\s.\-]?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?:\s*(?:ext\.?|x|poste)\s*\d{1,6})?)"
    r"(?![A-Za-z0-9])"
)
_PHONE_BARE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9.\-])"
    r"((?:\+1[\s.\-])?(?:\(\d{3}\)[\s.\-]?\d{3}[\s.\-]\d{4}|\d{3}[\s.\-]\d{3}[\s.\-]\d{4}))"
    r"(?![A-Za-z0-9.\-])"
)

# 3. Account numbers (EN/FR labeled + bare acct98765 / acct_98765)
_ACCOUNT_LABELED_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:num[ée]ro\s+de\s+compte|no\.?\s*de\s+compte|n[°º]\s*de\s+compte|"
    r"account\s*(?:number|no\.?|#)|acct\.?\s*(?:number|no\.?|#)|"
    r"compte\s*(?:no\.?|#)?|account|acct)"
    r"\s*[:#\-_ ]?\s*)"
    r"([A-Za-z0-9][A-Za-z0-9\-/]{3,23})"
    r"(?![A-Za-z0-9])"
)
_ACCOUNT_BARE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])(acct[\s_\-#:.]*)([A-Za-z0-9]*\d{4,}[A-Za-z0-9\-]*)(?![A-Za-z0-9])"
)

# 4. Meter serial numbers (bare MTR-884421 / METER_884421 / SN-123456 + EN/FR labeled)
_METER_BARE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:mtr|meter|sn)[-_])"
    r"([A-Za-z0-9]*\d{3,}[A-Za-z0-9\-]*)"
    r"(?![A-Za-z0-9])"
)
_METER_LABELED_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:num[ée]ro\s+de\s+compteur|no\.?\s*de\s+compteur|n[°º]\s*de\s+compteur|"
    r"num[ée]ro\s+de\s+s[ée]rie|no\.?\s*de\s+s[ée]rie|n[°º]\s*de\s+s[ée]rie|"
    r"meter\s*(?:serial(?:\s*(?:number|no\.?|#))?|s/n|number|no\.?|#|id)|"
    r"serial\s*(?:number|no\.?|#)|s/n|compteur\s*(?:no\.?|#)?)"
    r"\s*[:#\-_ ]?\s*)"
    r"([A-Za-z0-9][A-Za-z0-9\-/]{3,23})"
    r"(?![A-Za-z0-9])"
)

# 5. Labeled civic / service / billing addresses (EN/FR)
_ADDR_LABELED_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:service|billing|mailing|premise|site)\s+address|"
    r"adresse\s+(?:de\s+service|de\s+facturation|postale|civique)|"
    r"adresse|address)"
    r"(\s*[:\-]\s*)"
    rf"([^\r\n|;]{{6,140}}?){_NEXT_LABEL_STOP}"
)

# 6. Unlabeled street addresses (EN/FR) + CA postal codes + state-anchored US ZIP codes
_CA_POSTAL: Final[str] = r"[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTVWXYZ][\s\-]?\d[ABCEGHJ-NPRSTVWXYZ]\d"
_US_STATES: Final[str] = (
    r"AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|"
    r"MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
_CA_PROVINCES: Final[str] = r"AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT"

_EN_STREET_TYPES: Final[str] = (
    r"Street|St\.?|Avenue|Ave\.?|Boulevard|Blvd\.?|Road|Rd\.?|Drive|Dr\.?|"
    r"Lane|Ln\.?|Court|Ct\.?|Way|Parkway|Pkwy\.?|Place|Pl\.?|Square|Sq\.?|"
    r"Crescent|Cres\.?|Terrace|Terr\.?|Circle|Cir\.?|Highway|Hwy\.?"
)
_FR_STREET_TYPES: Final[str] = (
    r"Rue|Boulevard|Boul\.?|Chemin|Ch\.?|Avenue|Av\.?|Rang|All[ée]e|"
    r"C[ôo]te|Mont[ée]e|Impasse|Imp\.?|Ruelle"
)
_TRAILING_ADDR_TAIL: Final[str] = (
    r"(?:[\s,]+(?:Suite|Ste\.?|Apt\.?|Unit|Bureau|Bur\.?|Floor|Fl\.?)\s*[#]?\s*[A-Za-z0-9\-]+)?"
    rf"(?:[\s,]+[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\-. ]{{1,28}}"
    rf"[\s,]+(?:{_CA_PROVINCES}|{_US_STATES})"
    rf"(?:[\s,]+(?:{_CA_POSTAL}|\d{{5}}(?:-\d{{4}})?))?)?"
)

_FR_STREET_WORD: Final[str] = (
    r"(?!(?:(?:CUST|ACCT|METER|ADDR|EMAIL|PHONE)_\d{3,}|"
    r"acct|account|compte|meter|compteur|serial|client|customer|email|phone|tel)(?![A-Za-z0-9]))"
    r"[A-Za-z0-9À-ÖØ-öø-ÿ'\-.]+"
)
_EN_STREET_ADDR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"(\d{1,6}(?:[\s_]+[A-Za-z0-9À-ÖØ-öø-ÿ'\-.]+){1,4}"
    rf"[\s_]+(?:{_EN_STREET_TYPES})(?![A-Za-z0-9])"
    rf"{_TRAILING_ADDR_TAIL})"
)
_FR_STREET_ADDR_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    rf"(\d{{1,6}}(?:[\s_,]+(?:{_FR_STREET_TYPES}))"
    rf"[\s_]+{_FR_STREET_WORD}"
    rf"(?:[\s_]+{_FR_STREET_WORD}){{0,4}}"
    rf"{_TRAILING_ADDR_TAIL})"
)
_CA_POSTAL_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?i)(?<![A-Za-z0-9])({_CA_POSTAL})(?![A-Za-z0-9])"
)
_US_STATE_ZIP_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![A-Za-z0-9])({_US_STATES})([\s,]+)(\d{{5}}(?:-\d{{4}})?)(?![A-Za-z0-9])"
)

# 7. Labeled customer/client names (EN/FR)
_CUSTOMER_LABELED_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:customer\s+name|client\s+name|account\s+holder|billed\s+to|bill\s+to|"
    r"service\s+for|nom\s+du\s+client|factur[ée]\s+[àa]|titulaire|customer|client|nom)"
    r"\s*[:\-]\s*)"
    rf"([^\r\n|;]{{2,80}}?){_NEXT_LABEL_STOP}"
)

# 8. Unlabeled legal-entity customer names (EN/FR suffixes)
_LEGAL_SUFFIX: Final[str] = (
    r"Inc\.?|Ltd\.?|LLC|L\.L\.C\.|LLP|Corp\.?|Corporation|Limited|Co\.|"
    r"Lt[ée]e|S\.E\.N\.C\.R\.L\.|SENCRL|S\.E\.N\.C\.|SENC|SARL|S\.A\."
)
_LEGAL_ENTITY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([A-ZÀ-ÖØ-Þ][A-Za-z0-9À-ÖØ-öø-ÿ&'\-.]*(?:[\s_]+[A-Za-z0-9À-ÖØ-öø-ÿ&'\-.]+){0,5}"
    rf"[\s_,]+(?:{_LEGAL_SUFFIX}))"
    r"(?![A-Za-z0-9])"
)

# Guard against mis-classifying common energy/date words as account/meter/customer tokens.
_NON_PII_WORDS: Final[frozenset[str]] = frozenset(
    {
        "n/a",
        "na",
        "none",
        "null",
        "unknown",
        "kwh",
        "wh",
        "mwh",
        "kw",
        "kva",
        "gj",
        "mj",
        "therms",
        "therm",
        "ccf",
        "mcf",
        "m3",
        "usage",
        "consumption",
        "energy",
        "timestamp",
        "date",
        "value",
        "unit",
        "reading",
        "summary",
        "total",
        "id",
        "number",
        "no",
        "serial",
        "name",
        "address",
        "service",
        "billing",
    }
)
_DATE_ONLY_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}[-/]\d{2}[-/]\d{2}$")
_STANDARD_HEADER_WORDS: Final[frozenset[str]] = frozenset(
    {
        "timestamp",
        "datetime",
        "date",
        "time",
        "kwh",
        "wh",
        "mwh",
        "gj",
        "mj",
        "m3",
        "ccf",
        "mcf",
        "therm",
        "therms",
        "kw",
        "kva",
        "demand_kw",
        "peak_kw",
        "peak_kva",
        "temperature_c",
        "temp_c",
        "temp",
        "usage",
        "value",
        "unit",
        "units",
        "read_type",
        "quality_flag",
        "meter_id",
        "account_id",
        "service_start",
        "service_end",
        "bill_date",
        "start_date",
        "end_date",
        "total_cost",
        "note",
        "notes",
        "provider_name",
        "account_number_redacted",
    }
)


def _normalize_lookup_key(value: str, category: _InternalCategory) -> str:
    collapsed = re.sub(r"\s+", " ", value.strip()).lower()
    if category == "phone":
        digits = re.sub(r"\D+", "", collapsed)
        return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits
    if category in {"account_number", "meter_serial"}:
        return re.sub(r"[\s\-_./]+", "", collapsed)
    # Trim trailing punctuation artifacts (e.g., "Acme Corp.," -> "acme corp.")
    return collapsed.strip(" ,;:|")


def _looks_like_identifier_token(raw: str) -> bool:
    """Return True if value looks like an account/meter identifier (not header word/date)."""
    stripped = raw.strip()
    if not stripped or _OWN_TOKEN_RE.match(stripped):
        return False
    lowered = stripped.lower()
    if lowered in _NON_PII_WORDS or _DATE_ONLY_RE.match(stripped):
        return False
    digit_count = sum(1 for ch in stripped if ch.isdigit())
    return digit_count >= 3


def _token_sort_key(token: str) -> tuple[str, int, str]:
    if "_" in token:
        prefix, _, num = token.partition("_")
        if num.isdigit():
            return (prefix, int(num), token)
    return (token, 0, token)


def _clean_filename_stem(stem: str) -> str:
    # Keep token characters readable without leaving orphaned trailing underscores.
    return stem.strip()


class PiiTokenizer:
    """Legacy per-category PII tokenizer (retired from runtime MCP egress in v2.8.3)."""

    def __init__(self) -> None:
        self._key_to_token: dict[tuple[_InternalCategory, str], str] = {}
        self._token_to_entry: dict[str, dict[str, str]] = {}
        self._counters: dict[_InternalCategory, int] = {}

    def _tokenize_internal(self, value: str, category: _InternalCategory) -> str:
        cleaned = value.strip()
        if not cleaned:
            return value
        if _OWN_TOKEN_RE.match(cleaned) or cleaned in self._token_to_entry:
            return cleaned

        norm_key = _normalize_lookup_key(cleaned, category)
        if not norm_key:
            return value

        cache_key = (category, norm_key)
        existing = self._key_to_token.get(cache_key)
        if existing is not None:
            return existing

        next_idx = self._counters.get(category, 0) + 1
        self._counters[category] = next_idx
        prefix = _CATEGORY_PREFIX[category]
        token = f"{prefix}_{next_idx:03d}"
        self._key_to_token[cache_key] = token
        self._token_to_entry[token] = {"category": category, "raw_value": cleaned}
        return token

    def tokenize(self, value: str, category: PiiCategory) -> str:
        """Assign or retrieve a deterministic opaque token for a PII entity."""
        if category not in _VALID_PUBLIC_CATEGORIES:
            raise ValueError(
                f"Unsupported PII category {category!r}. "
                f"Expected one of {sorted(_VALID_PUBLIC_CATEGORIES)}."
            )
        return self._tokenize_internal(value, category)

    def scrub_text(self, text: str) -> str:
        """Deterministically redact bilingual EN/FR PII patterns inside free text."""
        if not text:
            return text
        if text.strip().lower() in _STANDARD_HEADER_WORDS:
            return text
        if _OWN_TOKEN_RE.match(text.strip()) or text.strip() in self._token_to_entry:
            return text

        out = text

        # 1. Emails
        out = _EMAIL_RE.sub(lambda m: self._tokenize_internal(m.group(0), "email"), out)

        # 2. Phone numbers (labeled first, then formatted standalone North American)
        def _replace_labeled_phone(match: re.Match[str]) -> str:
            token = self._tokenize_internal(match.group(2), "phone")
            return f"{match.group(1)}{token}"

        out = _PHONE_LABELED_RE.sub(_replace_labeled_phone, out)
        out = _PHONE_BARE_RE.sub(lambda m: self._tokenize_internal(m.group(1), "phone"), out)

        # 3. Account numbers (bare Acct98765 first for clean filename stems, then EN/FR labeled)
        def _replace_account_labeled(match: re.Match[str]) -> str:
            raw_val = match.group(2)
            if not _looks_like_identifier_token(raw_val):
                return match.group(0)
            token = self._tokenize_internal(raw_val, "account_number")
            return f"{match.group(1)}{token}"

        def _replace_account_bare(match: re.Match[str]) -> str:
            raw_val = match.group(2)
            full_val = match.group(0)
            if (
                _OWN_TOKEN_RE.match(full_val)
                or full_val in self._token_to_entry
                or not _looks_like_identifier_token(raw_val)
            ):
                return full_val
            return self._tokenize_internal(raw_val, "account_number")

        out = _ACCOUNT_BARE_RE.sub(_replace_account_bare, out)
        out = _ACCOUNT_LABELED_RE.sub(_replace_account_labeled, out)

        # 4. Meter serial numbers (bare MTR-884421 first for filename stems, then EN/FR labeled)
        def _replace_meter_bare(match: re.Match[str]) -> str:
            full_val = match.group(0)
            suffix = match.group(2)
            if (
                _OWN_TOKEN_RE.match(full_val)
                or full_val in self._token_to_entry
                or not _looks_like_identifier_token(suffix)
            ):
                return full_val
            return self._tokenize_internal(full_val, "meter_serial")

        def _replace_meter_labeled(match: re.Match[str]) -> str:
            raw_val = match.group(2)
            if not _looks_like_identifier_token(raw_val):
                return match.group(0)
            token = self._tokenize_internal(raw_val, "meter_serial")
            return f"{match.group(1)}{token}"

        out = _METER_BARE_RE.sub(_replace_meter_bare, out)
        out = _METER_LABELED_RE.sub(_replace_meter_labeled, out)

        # 5. Labeled civic / service / billing addresses (EN/FR)
        def _replace_addr_labeled(match: re.Match[str]) -> str:
            raw_val = match.group(3).strip()
            if (
                not raw_val
                or raw_val.lower() in _NON_PII_WORDS
                or _OWN_TOKEN_RE.match(raw_val)
            ):
                return match.group(0)
            token = self._tokenize_internal(raw_val, "civic_address")
            return f"{match.group(1)}{match.group(2)}{token}"

        out = _ADDR_LABELED_RE.sub(_replace_addr_labeled, out)

        # 6. Unlabeled street addresses (FR then EN), CA postal codes, state-anchored US ZIPs
        def _replace_street_addr(match: re.Match[str]) -> str:
            candidate = match.group(1).strip()
            if _OWN_TOKEN_ANYWHERE_RE.search(candidate):
                return match.group(0)
            return self._tokenize_internal(candidate, "civic_address")

        out = _FR_STREET_ADDR_RE.sub(_replace_street_addr, out)
        out = _EN_STREET_ADDR_RE.sub(_replace_street_addr, out)

        def _replace_ca_postal(match: re.Match[str]) -> str:
            candidate = match.group(1)
            if _OWN_TOKEN_RE.match(candidate):
                return match.group(0)
            return self._tokenize_internal(candidate, "civic_address")

        out = _CA_POSTAL_RE.sub(_replace_ca_postal, out)

        def _replace_us_state_zip(match: re.Match[str]) -> str:
            token = self._tokenize_internal(f"{match.group(1)} {match.group(3)}", "civic_address")
            return token

        out = _US_STATE_ZIP_RE.sub(_replace_us_state_zip, out)

        # 7. Labeled customer / client names (EN/FR)
        def _replace_customer_labeled(match: re.Match[str]) -> str:
            raw_val = match.group(2).strip()
            if (
                not raw_val
                or raw_val.lower() in _NON_PII_WORDS
                or _OWN_TOKEN_RE.match(raw_val)
                or re.fullmatch(r"[\d\s.,\-/$]+", raw_val)
            ):
                return match.group(0)
            token = self._tokenize_internal(raw_val, "customer_name")
            return f"{match.group(1)}{token}"

        out = _CUSTOMER_LABELED_RE.sub(_replace_customer_labeled, out)

        # 8. Unlabeled legal-entity customer names (EN/FR suffixes)
        def _replace_legal_entity(match: re.Match[str]) -> str:
            candidate = match.group(1).strip()
            if _OWN_TOKEN_ANYWHERE_RE.search(candidate):
                return match.group(0)
            return self._tokenize_internal(candidate, "customer_name")

        out = _LEGAL_ENTITY_RE.sub(_replace_legal_entity, out)

        # 9. Exact re-match pass for already-registered raw values (len >= 4) so
        #    cross-file/previously-tokenized entities without labels never leak.
        known_raws = sorted(
            (
                (entry["raw_value"], token)
                for token, entry in self._token_to_entry.items()
                if len(entry["raw_value"]) >= 4
            ),
            key=lambda pair: len(pair[0]),
            reverse=True,
        )
        for raw_val, token in known_raws:
            pattern = re.compile(
                rf"(?<![A-Za-z0-9]){re.escape(raw_val)}(?![A-Za-z0-9])",
                re.IGNORECASE,
            )
            out = pattern.sub(token, out)

        return out

    def scrub_path(self, path_like: str | Path, *, keep_safe_rel_dir: bool = False) -> str:
        """Strip host directory prefixes and scrub PII inside a filename stem."""
        raw_str = str(path_like).strip()
        if not raw_str:
            return raw_str
        parts = [p for p in re.split(r"[\\/]", raw_str) if p]
        if not parts:
            return raw_str
        filename = parts[-1]
        if "." in filename and not filename.startswith("."):
            stem, ext = filename.rsplit(".", 1)
            scrubbed_name = f"{self.scrub_text(_clean_filename_stem(stem))}.{ext}"
        else:
            scrubbed_name = self.scrub_text(filename)

        if keep_safe_rel_dir and len(parts) == 2 and parts[0].lower() in _SAFE_REL_DIRS:
            return f"{parts[0].lower()}/{scrubbed_name}"
        return scrubbed_name

    def token_counts(self) -> dict[str, int]:
        """Return deterministic per-category count of unique assigned tokens."""
        counts: Counter[str] = Counter()
        for entry in self._token_to_entry.values():
            counts[entry["category"]] += 1
        return {cat: counts[cat] for cat in sorted(counts)}

    def to_token_map_dict(self) -> dict[str, Any]:
        """Serialize the reversible local-only token lookup map matching v2.8.0 schema."""
        ordered_mappings = {
            token: {
                "category": self._token_to_entry[token]["category"],
                "raw_value": self._token_to_entry[token]["raw_value"],
            }
            for token in sorted(self._token_to_entry, key=_token_sort_key)
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mappings": ordered_mappings,
        }

    def load_token_map_dict(self, data: Mapping[str, Any]) -> None:
        """Restore previously persisted token mappings for cross-file determinism."""
        raw_mappings = data.get("mappings")
        if not isinstance(raw_mappings, Mapping):
            return
        for token, entry in raw_mappings.items():
            if not isinstance(token, str) or not isinstance(entry, Mapping):
                continue
            category = entry.get("category")
            raw_value = entry.get("raw_value")
            if not isinstance(category, str) or not isinstance(raw_value, str):
                continue
            if category not in _CATEGORY_PREFIX:
                continue
            typed_cat: _InternalCategory = category
            norm_key = _normalize_lookup_key(raw_value, typed_cat)
            if not norm_key:
                continue
            self._key_to_token[(typed_cat, norm_key)] = token
            self._token_to_entry[token] = {"category": typed_cat, "raw_value": raw_value.strip()}
            if "_" in token:
                prefix, _, suffix = token.partition("_")
                if suffix.isdigit() and _PREFIX_TO_CATEGORY.get(prefix) == typed_cat:
                    idx = int(suffix)
                    if idx > self._counters.get(typed_cat, 0):
                        self._counters[typed_cat] = idx


def load_or_create_tokenizer(resolved_path: Path | None = None) -> PiiTokenizer:
    """Load an existing local token map if present, otherwise return a fresh PiiTokenizer."""
    tokenizer = PiiTokenizer()
    if resolved_path is None or not resolved_path.exists():
        return tokenizer
    payload = json.loads(resolved_path.read_text(encoding="utf-8"))
    if isinstance(payload, Mapping):
        tokenizer.load_token_map_dict(payload)
    return tokenizer


def persist_pii_token_map(token_map: Mapping[str, Any], resolved_path: Path) -> Path:
    """Legacy helper (unused by v2.8.3+ runtime): atomically write a PII token map."""
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(token_map), indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=resolved_path.parent,
        prefix=".pii_token_map_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, resolved_path)
        with contextlib.suppress(OSError):
            os.chmod(resolved_path, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return resolved_path


def build_pii_redaction_summary(
    tokenizer: PiiTokenizer,
    *,
    redaction_applied: bool = True,
    token_map_persisted: bool = False,
) -> PiiRedactionSummary:
    """Build non-sensitive summary metadata for ``MeterProfile.pii_redaction``."""
    counts = tokenizer.token_counts()
    total = sum(counts.values())
    return PiiRedactionSummary(
        redaction_applied=redaction_applied,
        total_redactions=total,
        token_counts=counts,
        token_map_rel_path=PII_TOKEN_MAP_REL_PATH if token_map_persisted else None,
    )
