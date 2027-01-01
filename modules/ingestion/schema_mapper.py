"""Deterministic column mapping with explicit column_hints override and audit trail."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import SchemaMappingError
from modules.ingestion.pii_scrubber import PiiTokenizer

_START_DATE_ALIASES = (
    "start_date",
    "bill_start",
    "billing_start",
    "period_start",
    "service_start",
    "from_date",
    "service_from",
    "read_start",
    "interval_start",
    "start",
    "start_time",
    "start_timestamp",
    "timestamp_start",
    "date_debut",
    "periode_debut",
    "debut_periode",
    "debut",
)
_END_DATE_ALIASES = (
    "end_date",
    "bill_end",
    "billing_end",
    "period_end",
    "service_end",
    "to_date",
    "service_to",
    "read_end",
    "interval_end",
    "end",
    "end_time",
    "end_timestamp",
    "timestamp_end",
    "date_fin",
    "periode_fin",
    "fin_periode",
    "fin",
)
_TIMESTAMP_ALIASES = (
    "timestamp",
    "datetime",
    "date_time",
    "reading_date",
    "read_date",
    "meter_date",
    "bill_date",
    "billing_date",
    "date",
    "month",
    "billing_period",
    "period",
    "periode",
    "periode_de_facturation",
    "date_facture",
    "mois",
    "service_date",
    "time",
)
_VALUE_ALIASES = (
    "energy_consumption",
    "energy_usage",
    "total_usage",
    "billed_usage",
    "consumption",
    "consommation",
    "usage",
    "energy",
    "energie",
    "electricity",
    "electricite",
    "electric_usage",
    "gas_usage",
    "gas_consumption",
    "natural_gas",
    "gaz_naturel",
    "gaz",
    "kwh",
    "wh",
    "mwh",
    "therms",
    "therm",
    "ccf",
    "mcf",
    "m3",
    "gj",
    "mj",
    "mmbtu",
    "btu",
    "gas",
    "electric",
    "volume",
    "quantity",
    "quantite",
    "reading",
    "value",
    "meter_value",
)
_UNIT_ALIASES = (
    "unit",
    "units",
    "uom",
    "unite",
    "unites",
    "energy_unit",
    "unit_of_measure",
    "measurement_unit",
)
_QUALITY_ALIASES = (
    "read_type",
    "reading_type",
    "type_releve",
    "quality_flag",
    "quality",
    "is_estimated",
    "estimated",
    "estime",
    "estimate_flag",
    "read_status",
    "status",
    "statut",
    "flag",
)
_METER_ID_ALIASES = (
    "meter_id",
    "meter",
    "meter_serial",
    "compteur",
    "no_compteur",
    "numero_compteur",
    "account_id",
    "service_id",
    "sp_id",
    "pod_id",
)
_PEAK_KW_ALIASES = (
    "peak_kw",
    "max_kw",
    "billed_kw",
    "billed_demand_kw",
    "peak_demand_kw",
    "demand_kw",
    "max_demand_kw",
    "puissance_kw",
    "appel_puissance_kw",
    "demande_kw",
    "kw_peak",
    "kw_demand",
    "kw",
)
_PEAK_KVA_ALIASES = (
    "peak_kva",
    "max_kva",
    "billed_kva",
    "billed_demand_kva",
    "peak_demand_kva",
    "demand_kva",
    "max_demand_kva",
    "puissance_kva",
    "demande_kva",
    "kva_peak",
    "kva_demand",
    "kva",
)

_VALUE_EXCLUSION_TOKENS = (
    "cost",
    "cout",
    "dollar",
    "price",
    "prix",
    "rate",
    "tarif",
    "charge",
    "bill_amount",
    "amount",
    "montant",
    "usd",
    "cad",
    "tax",
    "fee",
    "demand",
    "demande",
    "puissance",
    "kw_peak",
    "peak_kw",
    "kva",
    "kvar",
    "temp",
    "temperature",
    "cdd",
    "hdd",
    "days",
    "jours",
    "duration",
    "subtotal",
    "invoice_subtotal",
    "line_item",
    "prev_index",
    "curr_index",
    "previous_read",
    "current_read",
    "multiplier",
    "confidence",
    "checksum",
    "forensic",
)

# Capture embedded unit inside parentheses/brackets or after underscore/space at header end.
_EMBEDDED_UNIT_BRACKET_RE = re.compile(
    r"[\(\[]\s*(m³|m\^3|m3|sm3|kwh|wh|mwh|therms?|thm|ccf|mcf|gj|mj|mmbtu|btu|kw|mw|kva)\s*[\)\]]",
    re.IGNORECASE,
)
_EMBEDDED_UNIT_SUFFIX_RE = re.compile(
    r"(?:^|[_\-\s/])(m³|m\^3|m3|sm3|kwh|wh|mwh|therms?|thm|ccf|mcf|gj|mj|mmbtu|btu|kw|mw|kva)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ColumnMapping:
    """Resolved mapping from raw CSV/Excel headers to canonical meter roles."""

    timestamp_col: str
    end_timestamp_col: str | None
    value_col: str
    unit_col: str | None
    quality_flag_col: str | None
    meter_id_col: str | None
    header_unit_hint: str | None
    peak_kw_col: str | None = None
    peak_kva_col: str | None = None


def _norm_header(header: str) -> str:
    cleaned = header.replace("\ufeff", "").replace("³", "3").replace("^", "")
    # Fold Latin diacritics (e.g., "Période" -> "periode", "Énergie" -> "energie")
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_folded = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_folded.strip().lower())
    return cleaned.strip("_")


def extract_unit_from_header(header: str) -> str | None:
    """Extract an embedded energy/power unit token from a column header if present."""
    bracket_match = _EMBEDDED_UNIT_BRACKET_RE.search(header)
    if bracket_match:
        return bracket_match.group(1)

    stripped = header.strip()
    suffix_match = _EMBEDDED_UNIT_SUFFIX_RE.search(stripped)
    if suffix_match:
        return suffix_match.group(1)
    return None


def _col_position_label(columns: Sequence[str], col: str) -> str:
    try:
        idx = list(columns).index(col)
    except ValueError:
        return "col_unknown"
    return f"col_{idx}"


def _resolve_hint(
    columns: Sequence[str],
    hint_value: str,
    role: str,
    *,
    tokenizer: PiiTokenizer | None = None,
) -> str:
    _ = tokenizer
    for col in columns:
        if col == hint_value:
            return col
    norm_hint = _norm_header(hint_value)
    for col in columns:
        if _norm_header(col) == norm_hint:
            return col
    raise SchemaMappingError(
        f"Hinted column for role '{role}' not found among {len(columns)} detected column(s) "
        "(raw column headers suppressed for privacy)."
    )


def _rank_candidates(
    columns: Sequence[str],
    aliases: Sequence[str],
    *,
    exclude_cols: set[str] | None = None,
    penalize_tokens: Sequence[str] = (),
) -> list[tuple[int, str]]:
    excluded = exclude_cols or set()
    scored: list[tuple[int, str]] = []
    for col in columns:
        if col in excluded:
            continue
        norm = _norm_header(col)
        tokens = set(norm.split("_"))
        if any(p in tokens or (len(p) > 3 and p in norm) for p in penalize_tokens):
            continue

        best_score = 0
        for priority, alias in enumerate(aliases):
            # Higher score for earlier/more-specific alias matches.
            rank_bonus = max(1, len(aliases) - priority)
            if norm == alias:
                best_score = max(best_score, 1000 + rank_bonus)
            elif norm.startswith(f"{alias}_") or norm.endswith(f"_{alias}"):
                best_score = max(best_score, 500 + rank_bonus)
            elif f"_{alias}_" in f"_{norm}_":
                best_score = max(best_score, 200 + rank_bonus)
        if best_score > 0:
            scored.append((best_score, col))

    scored.sort(key=lambda item: item[0], reverse=True)
    return scored


def _pick_single_required(
    columns: Sequence[str],
    ranked: list[tuple[int, str]],
    role: str,
    *,
    tokenizer: PiiTokenizer | None = None,
) -> str:
    _ = tokenizer
    if not ranked:
        raise SchemaMappingError(
            f"Could not identify a column for required role '{role}' among {len(columns)} "
            "detected column(s) (raw headers suppressed). Pass column_hints to disambiguate."
        )
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        tied = [_col_position_label(columns, col) for score, col in ranked if score == ranked[0][0]]
        raise SchemaMappingError(
            f"Ambiguous columns for required role '{role}' (positions {tied}; raw headers "
            f"suppressed). Pass column_hints={{'{role}': '<column_name>'}} to disambiguate."
        )
    # Also flag close ties in the same score tier when multiple distinct usage/value cols exist.
    if (
        role == "value"
        and len(ranked) > 1
        and ranked[0][0] < 1000
        and ranked[1][0] < 1000
        and (ranked[0][0] // 100) == (ranked[1][0] // 100)
    ):
        tied_tier = [col for score, col in ranked if (score // 100) == (ranked[0][0] // 100)]
        # Allow a single explicit energy-unit column over generic "usage"/"value" wording.
        unit_specific = [col for col in tied_tier if extract_unit_from_header(col) is not None]
        if len(unit_specific) == 1:
            return unit_specific[0]
        if len(tied_tier) > 1:
            tied_pos = [_col_position_label(columns, col) for col in tied_tier]
            raise SchemaMappingError(
                f"Ambiguous columns for required role '{role}' (positions {tied_pos}; "
                "raw headers suppressed). "
                f"Pass column_hints={{'{role}': '<column_name>'}} to disambiguate."
            )
    return ranked[0][1]


def _pick_optional(ranked: list[tuple[int, str]]) -> str | None:
    if not ranked:
        return None
    return ranked[0][1]


def map_columns(
    columns: Sequence[str],
    column_hints: Mapping[str, str] | None = None,
    *,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> ColumnMapping:
    """Resolve raw headers to canonical meter column roles with full audit logging."""
    if not columns:
        raise SchemaMappingError("Cannot map columns from an empty column list.")

    tokenizer = pii_tokenizer or (audit.pii_tokenizer if audit is not None else None)
    hints = column_hints or {}
    used: set[str] = set()

    # 1. Timestamp / billing period start & end
    start_hint = hints.get("start_date") or hints.get("timestamp")
    end_hint = hints.get("end_date")
    end_col: str | None = None

    if start_hint is not None:
        timestamp_col = _resolve_hint(columns, start_hint, "timestamp", tokenizer=tokenizer)
        used.add(timestamp_col)
        if end_hint is not None:
            end_col = _resolve_hint(columns, end_hint, "end_date", tokenizer=tokenizer)
            used.add(end_col)
    else:
        start_candidates = _rank_candidates(columns, _START_DATE_ALIASES)
        end_candidates = _rank_candidates(columns, _END_DATE_ALIASES)
        if end_hint is not None:
            end_col = _resolve_hint(columns, end_hint, "end_date", tokenizer=tokenizer)
            used.add(end_col)
            ts_candidates = _rank_candidates(
                columns, _START_DATE_ALIASES + _TIMESTAMP_ALIASES, exclude_cols=used
            )
            timestamp_col = _pick_single_required(
                columns, ts_candidates, "timestamp", tokenizer=tokenizer
            )
            used.add(timestamp_col)
        elif start_candidates and end_candidates and start_candidates[0][1] != end_candidates[0][1]:
            timestamp_col = start_candidates[0][1]
            end_col = end_candidates[0][1]
            used.update({timestamp_col, end_col})
        else:
            ts_candidates = _rank_candidates(columns, _TIMESTAMP_ALIASES, exclude_cols=used)
            timestamp_col = _pick_single_required(
                columns, ts_candidates, "timestamp", tokenizer=tokenizer
            )
            used.add(timestamp_col)

    # 2. Value / consumption
    value_hint = hints.get("value")
    if value_hint is not None:
        value_col = _resolve_hint(columns, value_hint, "value", tokenizer=tokenizer)
    else:
        value_candidates = _rank_candidates(
            columns,
            _VALUE_ALIASES,
            exclude_cols=used,
            penalize_tokens=_VALUE_EXCLUSION_TOKENS,
        )
        value_col = _pick_single_required(
            columns, value_candidates, "value", tokenizer=tokenizer
        )
    used.add(value_col)

    # 3. Optional unit, quality flag, meter_id columns
    unit_hint_col = hints.get("unit_column")
    if unit_hint_col is not None:
        unit_col: str | None = _resolve_hint(
            columns, unit_hint_col, "unit_column", tokenizer=tokenizer
        )
    else:
        unit_col = _pick_optional(_rank_candidates(columns, _UNIT_ALIASES, exclude_cols=used))
    if unit_col is not None:
        used.add(unit_col)

    quality_hint_col = hints.get("quality_flag")
    if quality_hint_col is not None:
        quality_col: str | None = _resolve_hint(
            columns, quality_hint_col, "quality_flag", tokenizer=tokenizer
        )
    else:
        quality_col = _pick_optional(
            _rank_candidates(
                columns,
                _QUALITY_ALIASES,
                exclude_cols=used,
                penalize_tokens=("checksum", "forensic"),
            )
        )
    if quality_col is not None:
        used.add(quality_col)

    meter_hint_col = hints.get("meter_id")
    if meter_hint_col is not None:
        meter_id_col: str | None = _resolve_hint(
            columns, meter_hint_col, "meter_id", tokenizer=tokenizer
        )
    else:
        meter_id_col = _pick_optional(
            _rank_candidates(columns, _METER_ID_ALIASES, exclude_cols=used)
        )
    if meter_id_col is not None:
        used.add(meter_id_col)

    peak_kw_hint = hints.get("peak_kw")
    if peak_kw_hint is not None:
        peak_kw_col: str | None = _resolve_hint(
            columns, peak_kw_hint, "peak_kw", tokenizer=tokenizer
        )
    else:
        peak_kw_col = _pick_optional(
            _rank_candidates(
                columns,
                _PEAK_KW_ALIASES,
                exclude_cols=used,
                penalize_tokens=("kwh", "kva", "kvah", "kvar", "cost", "rate", "charge", "$"),
            )
        )
    if peak_kw_col is not None:
        used.add(peak_kw_col)

    peak_kva_hint = hints.get("peak_kva")
    if peak_kva_hint is not None:
        peak_kva_col: str | None = _resolve_hint(
            columns, peak_kva_hint, "peak_kva", tokenizer=tokenizer
        )
    else:
        peak_kva_col = _pick_optional(
            _rank_candidates(
                columns,
                _PEAK_KVA_ALIASES,
                exclude_cols=used,
                penalize_tokens=("kvah", "kwh", "kvar", "cost", "rate", "charge", "$"),
            )
        )

    header_unit_hint = extract_unit_from_header(value_col)

    if audit is not None:
        ts_role = "period_start" if end_col is not None else "timestamp"
        ts_source_desc = "explicit hint" if start_hint is not None else "header match"
        ts_pos = _col_position_label(columns, timestamp_col)
        audit.record(
            "column_mapping",
            f"Mapped '{ts_pos}' -> '{ts_role}' ({ts_source_desc}).",
            source_field=ts_pos,
            target_field=ts_role,
        )
        if end_col is not None:
            end_source_desc = "explicit hint" if end_hint is not None else "header match"
            end_pos = _col_position_label(columns, end_col)
            audit.record(
                "column_mapping",
                f"Mapped '{end_pos}' -> 'period_end' ({end_source_desc}).",
                source_field=end_pos,
                target_field="period_end",
            )
        val_source_desc = "explicit hint" if value_hint is not None else "header match"
        val_pos = _col_position_label(columns, value_col)
        audit.record(
            "column_mapping",
            f"Mapped '{val_pos}' -> 'value' ({val_source_desc}).",
            source_field=val_pos,
            target_field="value",
        )
        if unit_col is not None:
            u_desc = "explicit hint" if unit_hint_col is not None else "header match"
            u_pos = _col_position_label(columns, unit_col)
            audit.record(
                "column_mapping",
                f"Mapped '{u_pos}' -> 'unit' ({u_desc}).",
                source_field=u_pos,
                target_field="unit",
            )
        if quality_col is not None:
            q_desc = "explicit hint" if quality_hint_col is not None else "header match"
            q_pos = _col_position_label(columns, quality_col)
            audit.record(
                "column_mapping",
                f"Mapped '{q_pos}' -> 'quality_flag' ({q_desc}).",
                source_field=q_pos,
                target_field="quality_flag",
            )
        if meter_id_col is not None:
            m_desc = "explicit hint" if meter_hint_col is not None else "header match"
            m_pos = _col_position_label(columns, meter_id_col)
            audit.record(
                "column_mapping",
                f"Mapped '{m_pos}' -> 'meter_slot' ({m_desc}).",
                source_field=m_pos,
                target_field="meter_slot",
            )
        if peak_kw_col is not None:
            kw_desc = "explicit hint" if peak_kw_hint is not None else "header match"
            kw_pos = _col_position_label(columns, peak_kw_col)
            audit.record(
                "column_mapping",
                f"Mapped '{kw_pos}' -> 'peak_kw' ({kw_desc}).",
                source_field=kw_pos,
                target_field="peak_kw",
            )
        if peak_kva_col is not None:
            kva_desc = "explicit hint" if peak_kva_hint is not None else "header match"
            kva_pos = _col_position_label(columns, peak_kva_col)
            audit.record(
                "column_mapping",
                f"Mapped '{kva_pos}' -> 'peak_kva' ({kva_desc}).",
                source_field=kva_pos,
                target_field="peak_kva",
            )

    return ColumnMapping(
        timestamp_col=timestamp_col,
        end_timestamp_col=end_col,
        value_col=value_col,
        unit_col=unit_col,
        quality_flag_col=quality_col,
        meter_id_col=meter_id_col,
        header_unit_hint=header_unit_hint,
        peak_kw_col=peak_kw_col,
        peak_kva_col=peak_kva_col,
    )
