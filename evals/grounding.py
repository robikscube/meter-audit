"""Eval 4: Deterministic zero-hallucination number-grounding verifier.

Every numerical claim (energy, %, currency, CO₂, ASHRAE fit metrics, and numeric
comparison table cells) in a generated Markdown or HTML report must trace verbatim
to deterministic JSON outputs from ``evaluate_fit`` and ``calculate_savings``.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Sequence
from typing import Final

from pydantic import BaseModel, ConfigDict

from evals.contracts_adapter import GoodnessOfFitData, SavingsData


class UngroundedClaim(BaseModel):
    """A numeric claim in report prose/table that failed verbatim grounding."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    line_number: int
    raw_text: str
    parsed_value: float | None
    kind: str
    reason: str


class GroundingAuditResult(BaseModel):
    """Result returned by ``audit_report_grounding``."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    passed: bool
    total_claims: int
    matched_claims: int
    ungrounded_claims: tuple[UngroundedClaim, ...]
    summary: str


# Number literal (supports optional leading sign, comma grouping, decimal fraction)
_NUM = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"

_NON_FINITE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:NaN|nan|Infinity|-Infinity|inf|-inf)\b"
)
_HTML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"<[^>]+>")
_CODE_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"```.*?```", re.DOTALL)
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b")
_MONTH_YEAR_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{4}\b",
    re.IGNORECASE,
)
_STD_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:ASHRAE(?:\s+Guideline)?\s+14|M&V\s+2\.0|Option\s+C|COP\s+\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_UNIT_ID_RE: Final[re.Pattern[str]] = re.compile(r"\b\d+_\d+\b")
_ALGO_THRESHOLD_RE: Final[re.Pattern[str]] = re.compile(r"\(\s*\|M_i\|\s*>\s*\d+(?:\.\d+)?\s*\)")
_HEADING_OR_LIST_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(?:#{1,6}\s+)?\d+[.)]\s+")

_CLAIM_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("currency", re.compile(rf"(?:USD|CAD|\$)\s*({_NUM})|({_NUM})\s*(?:USD|CAD)\b", re.IGNORECASE)),
    (
        "carbon",
        re.compile(
            rf"({_NUM})\s*(?:kg\s*CO[₂2]|tCO[₂2]|tons?\s*CO[₂2]|metric\s+tons?\s*CO[₂2])\b",
            re.IGNORECASE,
        ),
    ),
    ("energy", re.compile(rf"({_NUM})\s*(?:kWh|MWh|Wh|therms?|kBtu)\b", re.IGNORECASE)),
    ("percent", re.compile(rf"({_NUM})\s*(?:%|percent\b)", re.IGNORECASE)),
    (
        "fit_metric",
        re.compile(
            rf"(?:CV\s*\(\s*RMSE\s*\)|NMBE|R\s*[²^]2?|R-squared)\s*(?:=|:|of|is|was)?\s*({_NUM})",
            re.IGNORECASE,
        ),
    ),
)
_TABLE_NUMBER_RE: Final[re.Pattern[str]] = re.compile(rf"(?<![A-Za-z0-9_])({_NUM})(?![A-Za-z0-9_])")
_TABLE_SEP_RE: Final[re.Pattern[str]] = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")


def _strip_html_preserve_lines(text: str) -> str:
    if "<" not in text or ">" not in text:
        return text
    # Convert block/row tags to newlines so table/line positions stay readable.
    normalized = re.sub(r"</?(?:tr|p|div|li|h[1-6]|br)\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    normalized = re.sub(r"</t[dh]>", " | ", normalized, flags=re.IGNORECASE)
    normalized = _HTML_TAG_RE.sub("", normalized)
    return html.unescape(normalized)


def _mask_non_claim_metadata(line: str) -> str:
    masked = _HEADING_OR_LIST_RE.sub(lambda m: " " * len(m.group(0)), line)
    masked = _ISO_DATE_RE.sub(lambda m: " " * len(m.group(0)), masked)
    masked = _MONTH_YEAR_RE.sub(lambda m: " " * len(m.group(0)), masked)
    masked = _STD_ID_RE.sub(lambda m: " " * len(m.group(0)), masked)
    masked = _UNIT_ID_RE.sub(lambda m: " " * len(m.group(0)), masked)
    masked = _ALGO_THRESHOLD_RE.sub(lambda m: " " * len(m.group(0)), masked)
    return masked


def _build_ground_truth_pool(
    fit_result: GoodnessOfFitData,
    savings_result: SavingsData,
    extra_grounded_values: Sequence[float] = (),
) -> list[float]:
    values: list[float] = [
        fit_result.cv_rmse,
        fit_result.nmbe,
        fit_result.r_squared,
        savings_result.counterfactual_kwh,
        savings_result.actual_kwh,
        savings_result.avoided_kwh,
        savings_result.savings_pct,
        savings_result.uncertainty_pct,
    ]
    if savings_result.confidence_level is not None:
        values.append(savings_result.confidence_level * 100.0)
    for opt in (
        savings_result.rate_per_kwh,
        savings_result.co2_factor,
        savings_result.cost_saved,
        savings_result.co2_saved_kg,
    ):
        if opt is not None:
            values.append(opt)

    for row in savings_result.monthly_comparison:
        values.extend([row.counterfactual_kwh, row.actual_kwh, row.avoided_kwh])

    values.extend(float(v) for v in extra_grounded_values)
    return values


def _parse_claim_number(token: str, *, allow_comma_formatting: bool) -> float | None:
    if "," in token and not allow_comma_formatting:
        return None
    cleaned = token.replace(",", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value


def _matches_pool(value: float, pool: list[float], *, abs_tol: float) -> bool:
    return any(abs(value - ref) <= abs_tol for ref in pool)


def _extract_spans_from_line(
    line: str,
    *,
    is_table_row: bool,
) -> list[tuple[int, int, str, str]]:
    """Return non-overlapping ``(start, end, kind, num_token)`` tuples for one line."""
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, int, str, str]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in taken)

    for kind, pattern in _CLAIM_PATTERNS:
        for match in pattern.finditer(line):
            start, end = match.span()
            if overlaps(start, end):
                continue
            token = next((g for g in match.groups() if g is not None), None)
            if token is None:
                continue
            taken.append((start, end))
            found.append((start, end, kind, token))

    if is_table_row:
        for cell_match in re.finditer(r"[^|]+", line):
            cell_start = cell_match.start()
            cell_text = cell_match.group(0)
            for num_match in _TABLE_NUMBER_RE.finditer(cell_text):
                start = cell_start + num_match.start()
                end = cell_start + num_match.end()
                if overlaps(start, end):
                    continue
                token = num_match.group(1)
                # Ignore standalone 4-digit calendar years inside table cells.
                if re.fullmatch(r"(?:19|20|21)\d{2}", token):
                    continue
                taken.append((start, end))
                found.append((start, end, "table_cell", token))

    found.sort(key=lambda item: item[0])
    return found


def audit_report_grounding(
    report_text: str,
    fit_result: GoodnessOfFitData,
    savings_result: SavingsData,
    *,
    abs_tol: float = 1e-9,
    allow_comma_formatting: bool = True,
    extra_grounded_values: Sequence[float] = (),
) -> GroundingAuditResult:
    """Verify every numeric claim in ``report_text`` matches ``fit_result`` / ``savings_result``."""
    pool = _build_ground_truth_pool(
        fit_result, savings_result, extra_grounded_values=extra_grounded_values
    )

    # Strip fenced code blocks while preserving line count.
    text = _CODE_FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), report_text)
    text = _strip_html_preserve_lines(text)

    total_claims = 0
    matched_claims = 0
    ungrounded: list[UngroundedClaim] = []

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if _TABLE_SEP_RE.match(raw_line):
            continue

        # Flag explicit NaN / Infinity text anywhere in report body.
        for nf in _NON_FINITE_RE.finditer(raw_line):
            total_claims += 1
            ungrounded.append(
                UngroundedClaim(
                    line_number=line_no,
                    raw_text=nf.group(0),
                    parsed_value=None,
                    kind="non_finite",
                    reason="Report contains non-finite numeric token (NaN/Infinity).",
                )
            )

        masked = _mask_non_claim_metadata(raw_line)
        is_table_row = raw_line.count("|") >= 2
        spans = _extract_spans_from_line(masked, is_table_row=is_table_row)

        for start, end, kind, token in spans:
            total_claims += 1
            parsed = _parse_claim_number(token, allow_comma_formatting=allow_comma_formatting)
            snippet = raw_line[start:end].strip()
            if parsed is None:
                ungrounded.append(
                    UngroundedClaim(
                        line_number=line_no,
                        raw_text=snippet,
                        parsed_value=None,
                        kind=kind,
                        reason=f"Could not parse numeric claim token {token!r}.",
                    )
                )
                continue

            if _matches_pool(parsed, pool, abs_tol=abs_tol):
                matched_claims += 1
            else:
                ungrounded.append(
                    UngroundedClaim(
                        line_number=line_no,
                        raw_text=snippet,
                        parsed_value=parsed,
                        kind=kind,
                        reason=(
                            f"Claimed value {parsed} does not match any authoritative value "
                            f"from evaluate_fit/calculate_savings within tolerance {abs_tol}."
                        ),
                    )
                )

    passed = len(ungrounded) == 0
    summary = (
        f"PASS: {matched_claims}/{total_claims} numeric claims grounded verbatim."
        if passed
        else f"FAIL: {len(ungrounded)} ungrounded numeric claim(s) out of {total_claims} total."
    )
    return GroundingAuditResult(
        passed=passed,
        total_claims=total_claims,
        matched_claims=matched_claims,
        ungrounded_claims=tuple(ungrounded),
        summary=summary,
    )
