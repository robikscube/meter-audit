"""Strict automated number-grounding verifier for executive M&V reports.

Enforces the Golden Rule (AGENTS.md): every numeric claim in a user-facing
report must trace verbatim to deterministic contract outputs from
``evaluate_fit``, ``calculate_savings``, and ``meter_profile``.

Two independent deterministic verification layers run on every payload:
1. Structured claim binding: resolves each ``GroundedMetricClaim`` to its
   exact JSON field, checks ``expected_value`` and parsed ``rendered_text``
   precision/sign, and verifies presence in both Markdown and visible HTML text.
2. Unconstrained full-text audit: extracts every date/month and numeric token
   from Markdown and visible HTML text (excluding ``<style>``, ``<script>``,
   ``<svg>``, HTML attributes, URLs, and verbatim metadata identifiers) and
   checks every value against the deterministic payload ledger.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, ConfigDict

from contracts import ExecutiveReportPayload, GroundedMetricClaim, NreDetectionResult

_SKIP_HTML_TAGS = frozenset({"style", "script", "svg"})
_BLOCK_HTML_TAGS = frozenset(
    {
        "br",
        "div",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "main",
        "p",
        "section",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
    }
)

_FIELD_SEGMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")

# Explicit, minimal domain-standard constants allowed in prose/headings.
_DOMAIN_CONSTANTS_RE = re.compile(
    r"(?:"
    r"M&V\s+2\.0"
    r"|ASHRAE\s+Guideline\s+14"
    r"|ASHRAE\s+G14"
    r"|tCO2e?"
    r"|tCO₂e?"
    r"|CO2e?"
    r"|CO₂e?"
    r"|R2"
    r"|R²"
    r"|m3"
    r"|m³"
    r")",
    re.IGNORECASE,
)

# Order matters: full ISO datetimes before ISO dates before YYYY-MM periods.
_ISO_DATETIME_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?\b"
)
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_YEAR_MONTH_RE = re.compile(r"\b\d{4}-\d{2}\b")

_NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.])([±+-]?\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)")


class GroundingViolation(BaseModel):
    """Single deterministic verification failure discovered during auditing."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    code: Literal[
        "missing_source_field",
        "expected_value_mismatch",
        "rendered_value_mismatch",
        "claim_missing_in_markdown",
        "claim_missing_in_html",
        "ungrounded_number_in_markdown",
        "ungrounded_number_in_html",
        "ungrounded_date_in_markdown",
        "ungrounded_date_in_html",
    ]
    location: str
    detail: str
    offending_text: str | None = None
    expected_value: float | None = None
    observed_value: float | None = None


class GroundingVerificationResult(BaseModel):
    """Aggregate result returned by ``verify_report_grounding``."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    passed: bool
    checked_claim_count: int
    checked_markdown_number_count: int
    checked_html_number_count: int
    verified_claims: tuple[GroundedMetricClaim, ...]
    violations: tuple[GroundingViolation, ...]


class GroundingVerificationError(ValueError):
    """Raised when ``assert_report_grounded`` detects one or more violations."""

    def __init__(self, result: GroundingVerificationResult) -> None:
        self.result = result
        lines = [
            f"Number-grounding verification failed with {len(result.violations)} violation(s):"
        ]
        for violation in result.violations:
            lines.append(f"  - [{violation.code}] {violation.location}: {violation.detail}")
        super().__init__("\n".join(lines))


class _VisibleTextExtractor(HTMLParser):
    """Extract visible text from HTML while skipping style, script, and SVG bodies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        lower = tag.lower()
        if lower in _SKIP_HTML_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and lower in _BLOCK_HTML_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_HTML_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and lower in _BLOCK_HTML_TAGS:
            self._parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if self._skip_depth == 0 and tag.lower() in _BLOCK_HTML_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        return " ".join("".join(self._parts).split())


def _extract_html_visible_text(html_content: str) -> str:
    parser = _VisibleTextExtractor()
    parser.feed(html_content)
    parser.close()
    return parser.get_text()


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _normalize_minus(text: str) -> str:
    return text.replace("\u2212", "-")


def _parse_number_token(raw_token: str) -> tuple[float, int, bool] | None:
    """Parse a numeric token into ``(value, decimal_places, allow_abs_sign)``."""
    token = _normalize_minus(raw_token.strip())
    allow_abs_sign = False
    if token.startswith("±"):
        allow_abs_sign = True
        token = token[1:]
    token = token.replace("$", "").replace(",", "").replace("%", "").strip()
    if not token:
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    decimal_places = len(token.split(".", maxsplit=1)[1]) if "." in token else 0
    return value, decimal_places, allow_abs_sign


def _matches_deterministic_value(
    observed: float,
    decimal_places: int,
    expected: float,
    *,
    allow_abs_sign: bool = False,
) -> bool:
    """Check whether ``observed`` strictly matches ``expected`` with sign and precision."""
    if not (math.isfinite(observed) and math.isfinite(expected)):
        return False

    if allow_abs_sign:
        lhs = abs(observed)
        rhs = abs(expected)
    else:
        # Enforce exact sign (allowing -0.0 == 0.0).
        if (
            observed != 0.0
            and expected != 0.0
            and math.copysign(1.0, observed) != math.copysign(1.0, expected)
        ):
            return False
        lhs = observed
        rhs = expected

    diff = abs(lhs - rhs)
    if diff <= 1e-6:
        return True

    # Allow half-ulp rounding only at >= 2 decimal places (e.g., $85.425 -> $85.43).
    # Rejects coarse rounding such as 569.5 -> 570 or 18.98 -> 19.0.
    if decimal_places >= 2:
        half_ulp = 0.5 * (10.0 ** (-decimal_places))
        return diff <= half_ulp + 1e-9

    return False


def _resolve_field_path(root: object, path: str) -> tuple[bool, float | None]:
    """Resolve a dotted/indexed field path on a Pydantic contract model."""
    current: object = root
    for segment in path.split("."):
        match = _FIELD_SEGMENT_RE.match(segment)
        if match is None:
            return False, None
        attr_name = match.group(1)
        index_str = match.group(2)
        if not hasattr(current, attr_name):
            return False, None
        current = getattr(current, attr_name)
        if index_str is not None:
            if not isinstance(current, (list, tuple)):
                return False, None
            idx = int(index_str)
            if idx < 0 or idx >= len(current):
                return False, None
            current = current[idx]

    if isinstance(current, bool) or not isinstance(current, (int, float)):
        return False, None
    value = float(current)
    if not math.isfinite(value):
        return False, None
    return True, value


def _build_numeric_ledger(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
) -> list[float]:
    """Collect every authorized deterministic numeric value from the payload."""
    fit = payload.goodness_of_fit
    savings = payload.savings
    profile = payload.meter_profile

    values: list[float] = [
        # Goodness-of-fit values
        float(fit.cv_rmse),
        float(fit.nmbe),
        float(fit.r_squared),
        float(fit.n_observations),
        float(fit.thresholds.max_cv_rmse),
        float(fit.thresholds.max_abs_nmbe),
        # Headline savings values
        float(savings.counterfactual_kwh),
        float(savings.actual_kwh),
        float(savings.avoided_kwh),
        float(savings.savings_pct),
        float(savings.uncertainty_pct),
        float(savings.confidence_level),
        float(round(savings.confidence_level * 100.0, 6)),
        float(len(savings.monthly_comparison)),
        # Meter profile values
        float(profile.total_intervals),
        float(profile.missing_interval_count),
        float(len(profile.outlier_timestamps)),
        float(profile.sufficiency.min_required_days),
        float(profile.sufficiency.observed_days),
        float(profile.sufficiency.missing_interval_count),
        float(profile.sufficiency.missing_interval_pct),
    ]

    if fit.thresholds.min_r_squared is not None:
        values.append(float(fit.thresholds.min_r_squared))
    if savings.rate_per_kwh is not None:
        values.append(float(savings.rate_per_kwh))
    if savings.co2_factor_kg_per_kwh is not None:
        values.append(float(savings.co2_factor_kg_per_kwh))
    if savings.cost_saved is not None:
        values.append(float(savings.cost_saved))
    if savings.energy_cost_saved is not None:
        values.append(float(savings.energy_cost_saved))
    if savings.demand_cost_saved is not None:
        values.append(float(savings.demand_cost_saved))
    if savings.emission_factor_metadata is not None:
        values.append(float(savings.emission_factor_metadata.kg_co2e_per_kwh))
        values.append(float(savings.emission_factor_metadata.effective_year))
    if savings.co2_saved_kg is not None:
        values.append(float(savings.co2_saved_kg))

    if nre_result is not None:
        values.extend(
            [
                float(nre_result.penalty_value),
                float(nre_result.min_segment_size),
                float(nre_result.n_observations),
                float(len(nre_result.change_points)),
            ]
        )
        for cp in nre_result.change_points:
            values.extend(
                [
                    float(cp.index),
                    float(cp.pre_mean_residual),
                    float(cp.post_mean_residual),
                    float(cp.mean_shift),
                    float(cp.z_score),
                ]
            )

    for row in savings.monthly_comparison:
        values.extend(
            [
                float(row.counterfactual_kwh),
                float(row.actual_kwh),
                float(row.avoided_kwh),
            ]
        )
        if row.avg_temperature_c is not None:
            values.append(float(row.avg_temperature_c))

    for rec in profile.audit_trail:
        values.append(float(rec.affected_rows))
        if rec.conversion_factor is not None:
            values.append(float(rec.conversion_factor))

    return [v for v in values if math.isfinite(v)]


def _build_date_ledger(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
) -> tuple[set[str], set[str], set[str]]:
    """Build sets of authorized ISO datetimes, ISO dates, and YYYY-MM periods."""
    datetimes: set[str] = set()
    dates: set[str] = set()
    year_months: set[str] = set()

    def _register_date(d: date) -> None:
        dates.add(d.isoformat())
        year_months.add(d.strftime("%Y-%m"))

    def _register_dt(dt: datetime) -> None:
        datetimes.add(dt.isoformat())
        iso_z = dt.isoformat().replace("+00:00", "Z")
        datetimes.add(iso_z)
        _register_date(dt.date())

    _register_dt(payload.generated_at)
    _register_date(payload.meter_profile.date_start)
    _register_date(payload.meter_profile.date_end)
    for outlier_ts in payload.meter_profile.outlier_timestamps:
        _register_dt(outlier_ts)

    _register_date(payload.savings.reporting_start)
    _register_date(payload.savings.reporting_end)
    for row in payload.savings.monthly_comparison:
        _register_date(row.period_start)
        _register_date(row.period_end)

    if nre_result is not None:
        for cp in nre_result.change_points:
            _register_date(cp.change_date)
            _register_date(cp.segment_start)
            _register_date(cp.segment_end)

    return datetimes, dates, year_months


def _build_metadata_allowlist(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
) -> list[str]:
    """Collect verbatim metadata identifiers and upstream prose strings to exclude."""
    candidates: set[str] = {
        payload.report_id,
        payload.site_id,
        payload.schema_version,
        payload.goodness_of_fit.baseline_model_id,
        payload.savings.baseline_model_id,
        payload.meter_profile.file_path,
        payload.meter_profile.mapped_timestamp_column,
        payload.meter_profile.mapped_value_column,
    }
    candidates.update(payload.meter_profile.detected_columns)
    candidates.update(chart.file_path for chart in payload.charts)
    candidates.update(payload.goodness_of_fit.diagnostic_flags)
    candidates.update(payload.meter_profile.sufficiency.reasons)
    if payload.savings.tariff_id is not None:
        candidates.add(payload.savings.tariff_id)
    if payload.savings.emission_factor_metadata is not None:
        ef = payload.savings.emission_factor_metadata
        candidates.update((ef.source, ef.edition, ef.region_code, ef.country_code, ef.attribution))
    if nre_result is not None:
        candidates.update(
            (nre_result.method, nre_result.baseline_model_id, nre_result.diagnostic_summary)
        )
        for cp in nre_result.change_points:
            candidates.add(cp.explanation)
    for rec in payload.meter_profile.audit_trail:
        candidates.add(rec.step)
        candidates.add(rec.description)
        if rec.source_field is not None:
            candidates.add(rec.source_field)
        if rec.target_field is not None:
            candidates.add(rec.target_field)

    # Filter out empty strings and sort longest-first to prevent partial masking.
    filtered = [s for s in candidates if s and any(ch.isalnum() for ch in s)]
    return sorted(filtered, key=len, reverse=True)


def _strip_markdown_urls(text: str) -> str:
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    return text


def _contains_claim_text(haystack: str, rendered_text: str) -> bool:
    """Check that ``rendered_text`` appears verbatim without merged adjacent digits."""
    norm_haystack = _normalize_minus(_normalize_whitespace(haystack))
    norm_needle = _normalize_minus(_normalize_whitespace(rendered_text))
    if not norm_needle:
        return False

    prefix = r"(?<!\d)" if norm_needle[0].isdigit() else ""
    suffix = r"(?!\d)" if norm_needle[-1].isdigit() else ""
    pattern = re.compile(f"{prefix}{re.escape(norm_needle)}{suffix}")
    return pattern.search(norm_haystack) is not None


def _audit_full_text(
    text: str,
    *,
    source_kind: Literal["markdown", "html"],
    metadata_strings: list[str],
    numeric_ledger: list[float],
    allowed_datetimes: set[str],
    allowed_dates: set[str],
    allowed_year_months: set[str],
) -> tuple[int, list[GroundingViolation]]:
    """Audit all dates and numeric tokens in free text against deterministic ledgers."""
    violations: list[GroundingViolation] = []
    scrubbed = _normalize_minus(text)

    if source_kind == "markdown":
        scrubbed = _strip_markdown_urls(scrubbed)

    for meta in metadata_strings:
        scrubbed = scrubbed.replace(_normalize_minus(meta), " ")

    scrubbed = _DOMAIN_CONSTANTS_RE.sub(" ", scrubbed)

    date_code: Literal["ungrounded_date_in_markdown", "ungrounded_date_in_html"] = (
        "ungrounded_date_in_markdown" if source_kind == "markdown" else "ungrounded_date_in_html"
    )
    num_code: Literal["ungrounded_number_in_markdown", "ungrounded_number_in_html"] = (
        "ungrounded_number_in_markdown"
        if source_kind == "markdown"
        else "ungrounded_number_in_html"
    )

    def _check_datetime(match: re.Match[str]) -> str:
        token = match.group(0)
        if token not in allowed_datetimes:
            violations.append(
                GroundingViolation(
                    code=date_code,
                    location=source_kind,
                    detail=f"Timestamp '{token}' does not match any timestamp in the contract.",
                    offending_text=token,
                )
            )
        return " "

    def _check_date(match: re.Match[str]) -> str:
        token = match.group(0)
        if token not in allowed_dates:
            violations.append(
                GroundingViolation(
                    code=date_code,
                    location=source_kind,
                    detail=f"Date '{token}' does not match any date in the contract.",
                    offending_text=token,
                )
            )
        return " "

    def _check_year_month(match: re.Match[str]) -> str:
        token = match.group(0)
        if token not in allowed_year_months:
            violations.append(
                GroundingViolation(
                    code=date_code,
                    location=source_kind,
                    detail=f"Period '{token}' does not match any reporting period in the contract.",
                    offending_text=token,
                )
            )
        return " "

    scrubbed = _ISO_DATETIME_RE.sub(_check_datetime, scrubbed)
    scrubbed = _ISO_DATE_RE.sub(_check_date, scrubbed)
    scrubbed = _YEAR_MONTH_RE.sub(_check_year_month, scrubbed)

    checked_numbers = 0
    for match in _NUMBER_TOKEN_RE.finditer(scrubbed):
        raw = match.group(1)
        parsed = _parse_number_token(raw)
        if parsed is None:
            continue
        checked_numbers += 1
        observed, decimal_places, allow_abs_sign = parsed
        matched = any(
            _matches_deterministic_value(
                observed,
                decimal_places,
                expected,
                allow_abs_sign=allow_abs_sign,
            )
            for expected in numeric_ledger
        )
        if not matched:
            violations.append(
                GroundingViolation(
                    code=num_code,
                    location=source_kind,
                    detail=(
                        f"Numeric token '{raw}' (parsed={observed}) does not match any "
                        f"deterministic value in the payload."
                    ),
                    offending_text=raw,
                    observed_value=observed,
                )
            )

    return checked_numbers, violations


def verify_report_grounding(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
) -> GroundingVerificationResult:
    """Verify that every structured claim and free-text number traces to contract JSON."""
    violations: list[GroundingViolation] = []
    verified_claims: list[GroundedMetricClaim] = []

    html_visible = _extract_html_visible_text(payload.html_report)

    for claim in payload.grounded_claims:
        claim_ok = True
        root: object = (
            payload.goodness_of_fit if claim.source_tool == "evaluate_fit" else payload.savings
        )
        found, actual_value = _resolve_field_path(root, claim.source_field)
        if not found or actual_value is None:
            claim_ok = False
            violations.append(
                GroundingViolation(
                    code="missing_source_field",
                    location=f"claim:{claim.claim_id}",
                    detail=(
                        f"Field '{claim.source_field}' was not found or is non-numeric on "
                        f"'{claim.source_tool}'."
                    ),
                    offending_text=claim.source_field,
                )
            )
        else:
            if abs(claim.expected_value - actual_value) > 1e-6:
                claim_ok = False
                violations.append(
                    GroundingViolation(
                        code="expected_value_mismatch",
                        location=f"claim:{claim.claim_id}",
                        detail=(
                            f"expected_value ({claim.expected_value}) does not match "
                            f"{claim.source_tool}.{claim.source_field} ({actual_value})."
                        ),
                        expected_value=actual_value,
                        observed_value=claim.expected_value,
                    )
                )

            parsed = _parse_number_token(
                re.sub(r"[^\d.,+\-±$\u2212]+", " ", claim.rendered_text).split()[0]
                if re.search(r"\d", claim.rendered_text)
                else ""
            )
            if parsed is None:
                claim_ok = False
                violations.append(
                    GroundingViolation(
                        code="rendered_value_mismatch",
                        location=f"claim:{claim.claim_id}",
                        detail=(
                            f"Could not parse a numeric value from rendered_text "
                            f"'{claim.rendered_text}'."
                        ),
                        offending_text=claim.rendered_text,
                        expected_value=actual_value,
                    )
                )
            else:
                observed, decimal_places, allow_abs_sign = parsed
                if not _matches_deterministic_value(
                    observed,
                    decimal_places,
                    actual_value,
                    allow_abs_sign=allow_abs_sign,
                ):
                    claim_ok = False
                    violations.append(
                        GroundingViolation(
                            code="rendered_value_mismatch",
                            location=f"claim:{claim.claim_id}",
                            detail=(
                                f"rendered_text '{claim.rendered_text}' (parsed={observed}) "
                                f"deviates from {claim.source_tool}.{claim.source_field} "
                                f"({actual_value})."
                            ),
                            offending_text=claim.rendered_text,
                            expected_value=actual_value,
                            observed_value=observed,
                        )
                    )

        if not _contains_claim_text(payload.markdown_report, claim.rendered_text):
            claim_ok = False
            violations.append(
                GroundingViolation(
                    code="claim_missing_in_markdown",
                    location=f"claim:{claim.claim_id}",
                    detail=(
                        f"Claim rendered_text '{claim.rendered_text}' was not found in "
                        f"markdown_report."
                    ),
                    offending_text=claim.rendered_text,
                )
            )

        if not _contains_claim_text(html_visible, claim.rendered_text):
            claim_ok = False
            violations.append(
                GroundingViolation(
                    code="claim_missing_in_html",
                    location=f"claim:{claim.claim_id}",
                    detail=(
                        f"Claim rendered_text '{claim.rendered_text}' was not found in "
                        f"html_report visible text."
                    ),
                    offending_text=claim.rendered_text,
                )
            )

        verified_claims.append(claim.model_copy(update={"verified": claim_ok}))

    numeric_ledger = _build_numeric_ledger(payload, nre_result=nre_result)
    allowed_datetimes, allowed_dates, allowed_year_months = _build_date_ledger(
        payload, nre_result=nre_result
    )
    metadata_strings = _build_metadata_allowlist(payload, nre_result=nre_result)

    md_num_count, md_violations = _audit_full_text(
        payload.markdown_report,
        source_kind="markdown",
        metadata_strings=metadata_strings,
        numeric_ledger=numeric_ledger,
        allowed_datetimes=allowed_datetimes,
        allowed_dates=allowed_dates,
        allowed_year_months=allowed_year_months,
    )
    html_num_count, html_violations = _audit_full_text(
        html_visible,
        source_kind="html",
        metadata_strings=metadata_strings,
        numeric_ledger=numeric_ledger,
        allowed_datetimes=allowed_datetimes,
        allowed_dates=allowed_dates,
        allowed_year_months=allowed_year_months,
    )

    violations.extend(md_violations)
    violations.extend(html_violations)

    return GroundingVerificationResult(
        passed=len(violations) == 0,
        checked_claim_count=len(verified_claims),
        checked_markdown_number_count=md_num_count,
        checked_html_number_count=html_num_count,
        verified_claims=tuple(verified_claims),
        violations=tuple(violations),
    )


def assert_report_grounded(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
) -> GroundingVerificationResult:
    """Run ``verify_report_grounding`` and raise ``GroundingVerificationError`` on failure."""
    result = verify_report_grounding(payload, nre_result=nre_result)
    if not result.passed:
        raise GroundingVerificationError(result)
    return result
