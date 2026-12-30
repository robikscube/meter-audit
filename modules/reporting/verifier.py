"""Strict automated number-grounding verifier for executive M&V reports.

Enforces deterministic M&V integrity: every numeric claim in a user-facing
report must trace verbatim to deterministic contract outputs from
``evaluate_fit``, ``calculate_savings``, ``calculate_dual_fuel_savings``, and
``meter_profile``.

Supports both ``en`` (dot decimal, comma thousands) and ``fr`` (comma decimal,
space thousands) formatting while strictly rejecting tampered or hallucinated
numbers in either locale (including injected English-format decimals in French
reports).
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, ConfigDict

from contracts import (
    AuditComparisonPayload,
    ExecutiveReportPayload,
    GroundedMetricClaim,
    LocaleCode,
    NreDetectionResult,
)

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

# Explicit, minimal domain-standard constants allowed in EN & FR prose/headings.
_DOMAIN_CONSTANTS_RE = re.compile(
    r"(?:"
    r"M&V\s+2\.0"
    r"|ASHRAE\s+Guideline\s+14"
    r"|Ligne\s+directrice\s+14(?:\s+de\s+l['’]ASHRAE)?"
    r"|ASHRAE\s+G14"
    r"|ASHRAE\s+14"
    r"|ISO[\s_-]+50015(?::2014)?"
    r"|LBNL\s+Rule\s+1"
    r"|Règle\s+1\s+LBNL"
    r"|24-month"
    r"|24\s+mois"
    r"|base\s+18\s*°C"
    r"|18\s*°C"
    r"|HDD\s*18"
    r"|CDD\s*18"
    r"|DJC\s*18"
    r"|DJR\s*18"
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

_NUMBER_TOKEN_EN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])([±+-]?\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
)
# In French mode, match space-grouped decimal-comma tokens AND also catch
# ungrouped dot-decimal numbers so injected EN-format hallucinations cannot hide.
_NUMBER_TOKEN_FR_RE = re.compile(
    r"(?<![A-Za-z0-9_.,])("
    r"[±+-]?\$?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+)(?:,\d+)?(?![0-9])"
    r"|[±+-]?\$?\d+(?:[.,]\d+)?"
    r")"
)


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


def _parse_number_token(
    raw_token: str,
    *,
    locale: LocaleCode = "en",
) -> tuple[float, int, bool] | None:
    """Parse a numeric token into ``(value, decimal_places, allow_abs_sign)``."""
    token = _normalize_minus(raw_token.strip())
    allow_abs_sign = False
    if token.startswith("±"):
        allow_abs_sign = True
        token = token[1:]
    token = token.replace("$", "").replace("%", "").strip()
    if not token:
        return None

    if locale == "fr":
        # Remove French thousands spaces (ASCII, NBSP, narrow NBSP).
        token = re.sub(r"[ \u00a0\u202f]", "", token)
        if "," in token and "." not in token:
            token = token.replace(",", ".")
        elif "," in token and "." in token:
            return None
    else:
        token = token.replace(",", "")

    try:
        value = float(token)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    decimal_places = len(token.split(".", maxsplit=1)[1]) if "." in token else 0
    return value, decimal_places, allow_abs_sign


def _extract_claim_number_token(rendered_text: str, *, locale: LocaleCode) -> str:
    """Extract the leading numeric expression from a claim's ``rendered_text``."""
    norm = _normalize_minus(rendered_text.strip())
    regex = _NUMBER_TOKEN_FR_RE if locale == "fr" else _NUMBER_TOKEN_EN_RE
    match = regex.search(norm)
    return match.group(1) if match is not None else ""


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
    audit_comparison: AuditComparisonPayload | None = None,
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

    if profile.sufficiency.observed_hours is not None:
        values.append(float(profile.sufficiency.observed_hours))
    if profile.sufficiency.min_required_hours is not None:
        values.append(float(profile.sufficiency.min_required_hours))
    for span in profile.zero_dropout_spans:
        values.append(float(span.zero_days))

    if fit.thresholds.min_r_squared is not None:
        values.append(float(fit.thresholds.min_r_squared))
    if fit.cv_rmse_autocorr is not None:
        values.append(float(fit.cv_rmse_autocorr))
    if fit.n_prime is not None:
        values.append(float(fit.n_prime))
    if fit.program_verdict is not None:
        for gate in fit.program_verdict.gates:
            if gate.observed_value is not None:
                values.append(float(gate.observed_value))
            if gate.threshold_value is not None:
                values.append(float(gate.threshold_value))
    if fit.mds_triage is not None:
        mds = fit.mds_triage
        values.extend(
            [
                float(mds.confidence_level),
                float(round(mds.confidence_level * 100.0, 6)),
                float(mds.fsu_ceiling_pct),
                float(mds.t_statistic),
                float(mds.n_baseline),
                float(mds.n_prime_raw),
                float(mds.n_prime_effective),
                float(mds.m_reporting),
                float(mds.num_model_params),
                float(mds.cv_rmse_pct),
                float(mds.mds_pct),
            ]
        )
        for opt_mds in (
            mds.lag1_autocorr,
            mds.cv_rmse_autocorr_pct,
            mds.mds_mwh_per_year,
            mds.target_savings_pct,
            mds.program_cliff_pct,
            mds.upgrade_to_daily_mds_pct,
            mds.upgrade_assumed_rho,
            mds.daily_aggregated_cv_rmse_pct,
            mds.daily_aggregated_mds_pct,
        ):
            if opt_mds is not None:
                values.append(float(opt_mds))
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
    if savings.carbon_levy_saved is not None:
        values.append(float(savings.carbon_levy_saved))
    if savings.emission_factor_metadata is not None:
        values.append(float(savings.emission_factor_metadata.kg_co2e_per_kwh))
        values.append(float(savings.emission_factor_metadata.effective_year))
    if savings.co2_saved_kg is not None:
        values.append(float(savings.co2_saved_kg))

    # Cold-climate slope-break diagnostic values
    sb = (
        payload.slope_break_diagnostic
        if payload.slope_break_diagnostic is not None
        else savings.slope_break_diagnostic
    )
    if sb is not None:
        values.extend([float(sb.threshold_temp_c), float(sb.cold_observation_count)])
        for opt_val in (
            sb.warm_slope_kwh_per_c,
            sb.cold_slope_kwh_per_c,
            sb.slope_ratio,
            sb.breakpoint_temp_c,
        ):
            if opt_val is not None:
                values.append(float(opt_val))

    # Dual-fuel summary values
    if payload.dual_fuel_summary is not None:
        df = payload.dual_fuel_summary
        values.extend(
            [
                float(df.net_counterfactual_kwh),
                float(df.net_actual_kwh),
                float(df.net_avoided_kwh),
                float(df.net_savings_pct),
            ]
        )
        if df.net_cost_saved is not None:
            values.append(float(df.net_cost_saved))
        if df.net_co2_saved_kg is not None:
            values.append(float(df.net_co2_saved_kg))
        for stream in (df.electricity_savings, df.gas_savings):
            values.extend(
                [
                    float(stream.counterfactual_kwh),
                    float(stream.actual_kwh),
                    float(stream.avoided_kwh),
                    float(stream.savings_pct),
                ]
            )
            if stream.cost_saved is not None:
                values.append(float(stream.cost_saved))
            if stream.co2_saved_kg is not None:
                values.append(float(stream.co2_saved_kg))

    # Manual NRA counts (needed for checklist evidence like NRE=1, NRA=2)
    nra_entries = payload.manual_nra_entries or savings.manual_nra_entries
    values.append(float(len(nra_entries)))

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
        if nre_result.filtered_nre_summary is not None:
            fnre = nre_result.filtered_nre_summary
            values.extend(
                [
                    float(fnre.raw_pelt_break_count),
                    float(fnre.filtered_break_count),
                    float(fnre.suppressed_break_count),
                    float(fnre.slope_threshold),
                    float(fnre.min_segment_days),
                    float(fnre.proximity_k),
                ]
            )
    else:
        values.append(0.0)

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

    if audit_comparison is not None:
        values.append(float(audit_comparison.reporting_span_days))
        for ws in (
            audit_comparison.pre_weather_summary,
            audit_comparison.post_weather_summary,
        ):
            values.extend([float(ws.observed_intervals), float(ws.coverage_pct)])
            if ws.expected_intervals is not None:
                values.append(float(ws.expected_intervals))
            for opt_w in (
                ws.mean_temp_c,
                ws.min_temp_c,
                ws.max_temp_c,
                ws.hdd_18c,
                ws.cdd_18c,
            ):
                if opt_w is not None:
                    values.append(float(opt_w))
        wc = audit_comparison.weather_comparison
        for opt_d in (wc.mean_temp_delta_c, wc.hdd_18c_delta, wc.cdd_18c_delta):
            if opt_d is not None:
                values.append(float(opt_d))

    return [v for v in values if math.isfinite(v)]


def _build_date_ledger(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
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
    for span in payload.meter_profile.zero_dropout_spans:
        _register_date(span.span_start)
        _register_date(span.span_end)

    _register_date(payload.savings.reporting_start)
    _register_date(payload.savings.reporting_end)
    for row in payload.savings.monthly_comparison:
        _register_date(row.period_start)
        _register_date(row.period_end)

    if payload.dual_fuel_summary is not None:
        _register_date(payload.dual_fuel_summary.reporting_start)
        _register_date(payload.dual_fuel_summary.reporting_end)

    for entry in payload.manual_nra_entries or payload.savings.manual_nra_entries:
        _register_date(entry.event_date)
        if entry.end_date is not None:
            _register_date(entry.end_date)

    if payload.static_factor_checklist is not None:
        _register_dt(payload.static_factor_checklist.recorded_at)

    if nre_result is not None:
        for cp in nre_result.change_points:
            _register_date(cp.change_date)
            _register_date(cp.segment_start)
            _register_date(cp.segment_end)

    if audit_comparison is not None:
        for ws in (
            audit_comparison.pre_weather_summary,
            audit_comparison.post_weather_summary,
        ):
            _register_date(ws.period_start)
            _register_date(ws.period_end)
        for prof in (audit_comparison.baseline_profile, audit_comparison.reporting_profile):
            _register_date(prof.date_start)
            _register_date(prof.date_end)

    return datetimes, dates, year_months


def _build_metadata_allowlist(
    payload: ExecutiveReportPayload,
    *,
    nre_result: NreDetectionResult | None = None,
    audit_comparison: AuditComparisonPayload | None = None,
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
    if payload.goodness_of_fit.program_verdict is not None:
        verdict = payload.goodness_of_fit.program_verdict
        candidates.update(
            (
                verdict.profile_id,
                verdict.profile_name,
                verdict.vintage,
                verdict.failure_diagnosis,
            )
        )
        candidates.update(verdict.routing_guidance)
        for gate in verdict.gates:
            candidates.update((gate.gate_id, gate.label, gate.detail))
            if gate.unit is not None:
                candidates.add(gate.unit)
    if payload.goodness_of_fit.mds_triage is not None:
        mds = payload.goodness_of_fit.mds_triage
        candidates.add(mds.profile_id)
        if mds.hourly_autocorr_caveat is not None:
            candidates.add(mds.hourly_autocorr_caveat)
    if payload.static_factor_checklist is not None:
        sfc = payload.static_factor_checklist
        candidates.update((sfc.checklist_id, sfc.site_id, sfc.program_profile))
        if sfc.summary_note is not None:
            candidates.add(sfc.summary_note)
        for resp in (
            sfc.upcoming_24mo_renovations,
            sfc.occupancy_or_shift_changes,
            sfc.planned_solar_pv_or_ev,
            sfc.fuel_switching_boundaries,
            sfc.pos_rebate_clawback_conflicts,
        ):
            if resp.notes:
                candidates.add(resp.notes)
    candidates.update(payload.meter_profile.sufficiency.reasons)
    if payload.branding is not None:
        candidates.add(payload.branding.firm_name)
        if payload.branding.auditor_name is not None:
            candidates.add(payload.branding.auditor_name)
        if payload.branding.auditor_contact is not None:
            candidates.add(payload.branding.auditor_contact)
    if payload.savings.tariff_id is not None:
        candidates.add(payload.savings.tariff_id)
    if payload.savings.emission_factor_metadata is not None:
        ef = payload.savings.emission_factor_metadata
        candidates.update((ef.source, ef.edition, ef.region_code, ef.country_code, ef.attribution))
    if payload.dual_fuel_summary is not None:
        candidates.add(payload.dual_fuel_summary.site_id)
        candidates.add(payload.dual_fuel_summary.currency)
    sb = (
        payload.slope_break_diagnostic
        if payload.slope_break_diagnostic is not None
        else payload.savings.slope_break_diagnostic
    )
    if sb is not None:
        candidates.add(sb.diagnostic_note)
    for entry in payload.manual_nra_entries or payload.savings.manual_nra_entries:
        candidates.add(entry.entry_id)
        candidates.add(entry.category)
        candidates.add(entry.description)
        if entry.reported_by is not None:
            candidates.add(entry.reported_by)
        if entry.estimated_impact_note is not None:
            candidates.add(entry.estimated_impact_note)
    for item in payload.compliance_checklist:
        candidates.add(item.standard)
        candidates.add(item.requirement_id)
        candidates.add(item.requirement_label)
    if nre_result is not None:
        candidates.update(
            (nre_result.method, nre_result.baseline_model_id, nre_result.diagnostic_summary)
        )
        for cp in nre_result.change_points:
            candidates.add(cp.explanation)
        if nre_result.filtered_nre_summary is not None:
            candidates.add(nre_result.filtered_nre_summary.filter_method)
    for rec in payload.meter_profile.audit_trail:
        candidates.add(rec.step)
        candidates.add(rec.description)
        if rec.source_field is not None:
            candidates.add(rec.source_field)
        if rec.target_field is not None:
            candidates.add(rec.target_field)

    if audit_comparison is not None:
        candidates.add(audit_comparison.comparison_id)
        candidates.add(audit_comparison.weather_comparison.summary_note)
        if audit_comparison.partial_reporting_note is not None:
            candidates.add(audit_comparison.partial_reporting_note)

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
    locale: LocaleCode,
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
        norm_meta = _normalize_minus(meta)
        if norm_meta.isdigit():
            scrubbed = re.sub(
                rf"(?<![A-Za-z0-9_-]){re.escape(norm_meta)}(?![A-Za-z0-9_-])",
                " ",
                scrubbed,
            )
        else:
            scrubbed = scrubbed.replace(norm_meta, " ")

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

    regex = _NUMBER_TOKEN_FR_RE if locale == "fr" else _NUMBER_TOKEN_EN_RE
    checked_numbers = 0
    for match in regex.finditer(scrubbed):
        raw = match.group(1)
        parsed = _parse_number_token(raw, locale=locale)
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
    audit_comparison: AuditComparisonPayload | None = None,
    locale: LocaleCode | None = None,
) -> GroundingVerificationResult:
    """Verify that every structured claim and free-text number traces to contract JSON."""
    effective_locale: LocaleCode = locale if locale is not None else payload.locale
    violations: list[GroundingViolation] = []
    verified_claims: list[GroundedMetricClaim] = []

    html_visible = _extract_html_visible_text(payload.html_report)

    for claim in payload.grounded_claims:
        claim_ok = True
        if claim.source_tool == "evaluate_fit":
            root: object | None = payload.goodness_of_fit
        elif claim.source_tool == "calculate_dual_fuel_savings":
            root = payload.dual_fuel_summary
        else:
            root = payload.savings

        found, actual_value = (
            _resolve_field_path(root, claim.source_field) if root is not None else (False, None)
        )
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

            raw_claim_token = _extract_claim_number_token(
                claim.rendered_text, locale=effective_locale
            )
            parsed = _parse_number_token(raw_claim_token, locale=effective_locale)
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

    numeric_ledger = _build_numeric_ledger(
        payload, nre_result=nre_result, audit_comparison=audit_comparison
    )
    allowed_datetimes, allowed_dates, allowed_year_months = _build_date_ledger(
        payload, nre_result=nre_result, audit_comparison=audit_comparison
    )
    metadata_strings = _build_metadata_allowlist(
        payload, nre_result=nre_result, audit_comparison=audit_comparison
    )

    md_num_count, md_violations = _audit_full_text(
        payload.markdown_report,
        source_kind="markdown",
        locale=effective_locale,
        metadata_strings=metadata_strings,
        numeric_ledger=numeric_ledger,
        allowed_datetimes=allowed_datetimes,
        allowed_dates=allowed_dates,
        allowed_year_months=allowed_year_months,
    )
    html_num_count, html_violations = _audit_full_text(
        html_visible,
        source_kind="html",
        locale=effective_locale,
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
    audit_comparison: AuditComparisonPayload | None = None,
    locale: LocaleCode | None = None,
) -> GroundingVerificationResult:
    """Run ``verify_report_grounding`` and raise ``GroundingVerificationError`` on failure."""
    result = verify_report_grounding(
        payload,
        nre_result=nre_result,
        audit_comparison=audit_comparison,
        locale=locale,
    )
    if not result.passed:
        raise GroundingVerificationError(result)
    return result
