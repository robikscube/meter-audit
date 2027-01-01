"""Messy CSV/TSV and Excel loader with encoding, delimiter, preamble, and footer handling."""

from __future__ import annotations

import csv
import importlib.util
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pandas as pd  # type: ignore[import-untyped]
from charset_normalizer import from_bytes

from contracts import FuelType, PdfTriageSummary
from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import FileLoadError
from modules.ingestion.green_button import (
    green_button_result_to_dataframe,
    parse_green_button_xml,
)
from modules.ingestion.ocr_engine import OcrPageEngine
from modules.ingestion.pdf_extractor import (
    PdfExtractionResult,
    VlmPageExtractor,
    extract_utility_bill_pdf,
    pdf_result_to_dataframe,
)
from modules.ingestion.pii_scrubber import PiiTokenizer

_CSV_EXTENSIONS = {".csv", ".tsv", ".txt"}
_OPENPYXL_EXTENSIONS = {".xlsx", ".xlsm"}
_CALAMINE_EXTENSIONS = {".xls", ".xlsb", ".ods"}
_PDF_EXTENSIONS = {".pdf"}
_XML_EXTENSIONS = {".xml", ".espi"}
_CANDIDATE_DELIMITERS = (",", ";", "\t", "|")

_HEADER_DATE_TOKENS = (
    "date",
    "time",
    "timestamp",
    "datetime",
    "month",
    "mois",
    "period",
    "période",
    "periode",
    "start",
    "début",
    "debut",
    "end",
    "fin",
    "bill",
    "facture",
    "read",
    "relevé",
    "releve",
)
_HEADER_VALUE_TOKENS = (
    "usage",
    "consumption",
    "consommation",
    "energy",
    "énergie",
    "energie",
    "kwh",
    "wh",
    "mwh",
    "therm",
    "therms",
    "ccf",
    "mcf",
    "m3",
    "m³",
    "gj",
    "mj",
    "mmbtu",
    "btu",
    "gas",
    "gaz",
    "electric",
    "electricity",
    "électricité",
    "electricite",
    "volume",
    "value",
    "reading",
    "quantity",
    "quantité",
    "quantite",
)
_FOOTER_TOKENS = (
    "total",
    "subtotal",
    "sous-total",
    "sous total",
    "grand total",
    "average",
    "avg",
    "moyenne",
    "sum",
    "somme",
    "summary",
    "sommaire",
    "notes",
    "note",
    "remarque",
    "disclaimer",
    "end of report",
)
_EU_DECIMAL_PATTERN = re.compile(
    r"^-?\d{1,3}(?:[\s\u00a0\u202f]\d{3})+,\d+$|^-?\d{1,3}(?:\.\d{3})*,\d+$|^-?\d+,\d+$"
)
_DATE_LIKE_PATTERN = re.compile(
    r"^\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?|"
    r"^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|"
    r"^[A-Za-z]{3,9}\s+\d{4}$"
)


@dataclass(frozen=True)
class RawTable:
    """Intermediate raw table loaded from a CSV/TSV, Excel, PDF, or ESPI XML file."""

    df: pd.DataFrame
    file_path: str
    detected_columns: tuple[str, ...]
    encoding: str | None
    delimiter: str | None
    sheet_name: str | None
    excel_epoch: str | None
    skipped_preamble_rows: int
    skipped_footer_rows: int
    inferred_fuel_type: FuelType | None = None
    pdf_triage: PdfTriageSummary | None = None
    pdf_extraction_result: PdfExtractionResult | None = None


def _normalize_cell_text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, float) and pd.isna(cell):
        return ""
    text = str(cell).replace("\ufeff", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _is_blank_row(row: list[Any]) -> bool:
    return all(_normalize_cell_text(cell) == "" for cell in row)


def _decode_bytes(raw_bytes: bytes, audit: AuditTrailBuilder) -> tuple[str, str]:
    if not raw_bytes:
        raise FileLoadError("Input file is empty.")

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
        text = raw_bytes.decode("utf-8-sig")
        audit.record(
            "encoding_detection",
            "Detected UTF-8 BOM and decoded with utf-8-sig to strip leading marker.",
            source_field="raw_bytes",
            target_field=encoding,
        )
        return text, encoding

    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
        text = raw_bytes.decode("utf-16")
        audit.record(
            "encoding_detection",
            "Detected UTF-16 BOM and decoded file with utf-16.",
            source_field="raw_bytes",
            target_field=encoding,
        )
        return text, encoding

    try:
        text = raw_bytes.decode("utf-8-sig")
        return text, "utf-8-sig"
    except UnicodeDecodeError:
        matches = from_bytes(raw_bytes)
        match = matches.best()
        if match is None or match.encoding is None:
            raise FileLoadError("Unable to detect text encoding for CSV file.") from None
        # Prefer Western Latin encodings (cp1252/latin_1) on tiny files when a single-byte
        # superscript like '³' (0xB3) would otherwise be misread as CJK half-width katakana.
        chosen_encoding = match.encoding
        if len(raw_bytes) < 1024 and b"\xb3" in raw_bytes:
            for candidate in matches:
                if candidate.encoding in {"cp1252", "latin_1", "windows-1252"}:
                    chosen_encoding = candidate.encoding
                    match = candidate
                    break
            else:
                try:
                    raw_bytes.decode("cp1252")
                    chosen_encoding = "cp1252"
                except UnicodeDecodeError:
                    pass
        text = raw_bytes.decode(chosen_encoding)
        audit.record(
            "encoding_detection",
            (
                f"UTF-8 decoding failed; fell back to charset_normalizer detected "
                f"'{chosen_encoding}'."
            ),
            source_field="raw_bytes",
            target_field=chosen_encoding,
        )
        return text, chosen_encoding


def _detect_delimiter(text: str, ext: str) -> str:
    if ext == ".tsv":
        return "\t"

    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    if not non_empty_lines:
        raise FileLoadError("CSV file contains no non-empty lines.")

    # Prefer dense lines (likely table header/data) rather than sparse metadata preambles.
    delimiter_scores: dict[str, int] = {}
    for delim in _CANDIDATE_DELIMITERS:
        counts = [line.count(delim) for line in non_empty_lines[:40]]
        nonzero = [c for c in counts if c > 0]
        if not nonzero:
            continue
        modal_count, modal_freq = Counter(nonzero).most_common(1)[0]
        delimiter_scores[delim] = modal_count * modal_freq

    sample_lines = sorted(
        non_empty_lines[:40],
        key=lambda ln: max(ln.count(d) for d in _CANDIDATE_DELIMITERS),
        reverse=True,
    )[:15]
    sample = "\n".join(sample_lines)

    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(_CANDIDATE_DELIMITERS))
        sniffed = dialect.delimiter
        if sniffed in _CANDIDATE_DELIMITERS:
            return sniffed
    except csv.Error:
        pass

    if delimiter_scores:
        return max(delimiter_scores.items(), key=lambda item: item[1])[0]
    return ","


def _cell_looks_like_data(val: Any) -> bool:
    if isinstance(val, datetime):
        return True
    text = _normalize_cell_text(val)
    if not text:
        return False
    if _DATE_LIKE_PATTERN.match(text):
        return True
    cleaned = text.replace(",", "").replace(" ", "")
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def _score_header_row(rows: list[list[Any]], idx: int) -> float:
    row = rows[idx]
    texts = [_normalize_cell_text(c) for c in row]
    non_empty = [t for t in texts if t]
    if len(non_empty) < 2:
        return -1.0

    # Penalize rows that look like data rows (dates/numbers dominating cells).
    data_like = sum(1 for c in row if _cell_looks_like_data(c))
    if data_like >= len(non_empty):
        return -1.0

    # Penalize single metadata key:value rows like "Account Number:, 12345"
    first_lower = non_empty[0].lower()
    if len(non_empty) == 2 and first_lower.endswith(":"):
        return -1.0

    joined_lower = " ".join(non_empty).lower()
    score = 0.0
    if any(tok in joined_lower for tok in _HEADER_DATE_TOKENS):
        score += 5.0
    if any(tok in joined_lower for tok in _HEADER_VALUE_TOKENS):
        score += 5.0

    # Bonus if individual header cells look cleanly textual
    text_cells = sum(1 for c in row if _normalize_cell_text(c) and not _cell_looks_like_data(c))
    score += min(text_cells, 6) * 0.6

    # Bonus if the next non-empty row contains data-like values and matching width
    for nxt in range(idx + 1, min(idx + 5, len(rows))):
        if _is_blank_row(rows[nxt]):
            continue
        nxt_non_empty = [c for c in rows[nxt] if _normalize_cell_text(c)]
        if len(nxt_non_empty) >= 2:
            nxt_data = sum(1 for c in nxt_non_empty if _cell_looks_like_data(c))
            if nxt_data >= 1:
                score += 2.0
            if abs(len(nxt_non_empty) - len(non_empty)) <= 1:
                score += 1.0
        break

    return score


def _find_header_index(rows: list[list[Any]]) -> int:
    limit = min(len(rows), 30)
    best_idx = -1
    best_score = -1.0
    for idx in range(limit):
        if _is_blank_row(rows[idx]):
            continue
        score = _score_header_row(rows, idx)
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_idx >= 0 and best_score > 0:
        return best_idx

    # Fallback: first row with >= 2 non-empty cells
    for idx, row in enumerate(rows[:limit]):
        if sum(1 for c in row if _normalize_cell_text(c)) >= 2:
            return idx
    raise FileLoadError("Could not detect a valid header row with at least 2 columns.")


def _is_footer_row(row: list[Any]) -> bool:
    if _is_blank_row(row):
        return True
    first_non_empty = next((_normalize_cell_text(c) for c in row if _normalize_cell_text(c)), "")
    lowered = first_non_empty.lower().rstrip(":.")
    if lowered in _FOOTER_TOKENS:
        return True
    for prefix in (
        "total ",
        "subtotal ",
        "grand total",
        "average ",
        "note:",
        "notes:",
        "disclaimer",
    ):
        if lowered.startswith(prefix):
            return True
    return False


def _sanitize_headers(
    raw_header: list[Any],
    data_rows: list[list[Any]],
    audit: AuditTrailBuilder,
) -> tuple[list[str], list[int]]:
    max_width = max([len(raw_header), *(len(r) for r in data_rows)], default=len(raw_header))
    kept_indices: list[int] = []
    raw_names: list[str] = []

    for col_idx in range(max_width):
        header_text = _normalize_cell_text(raw_header[col_idx]) if col_idx < len(raw_header) else ""
        has_data = any(
            col_idx < len(r) and _normalize_cell_text(r[col_idx]) != "" for r in data_rows
        )
        if header_text == "" and not has_data:
            continue
        kept_indices.append(col_idx)
        raw_names.append(header_text if header_text else f"unnamed_{col_idx + 1}")

    seen: Counter[str] = Counter()
    final_names: list[str] = []
    renamed_dups = 0
    for name in raw_names:
        seen[name] += 1
        if seen[name] == 1:
            final_names.append(name)
        else:
            final_names.append(f"{name}_{seen[name]}")
            renamed_dups += 1

    if renamed_dups > 0:
        audit.record(
            "header_sanitization",
            f"Disambiguated {renamed_dups} duplicate column header(s) with numeric suffixes.",
            affected_rows=renamed_dups,
        )

    return final_names, kept_indices


def _normalize_european_decimals(
    df: pd.DataFrame,
    delimiter: str | None,
    audit: AuditTrailBuilder,
) -> pd.DataFrame:
    # Support European `;` CSVs and French-Canadian space/comma numbers in CSV/Excel.
    converted_cells = 0
    converted_cols: list[str] = []
    result = df.copy()
    for col in result.columns:
        col_changed = 0
        new_vals: list[Any] = []
        for val in result[col].tolist():
            if isinstance(val, str):
                stripped = val.replace("\u00a0", " ").replace("\u202f", " ").strip()
                if delimiter == ";" and _EU_DECIMAL_PATTERN.match(stripped):
                    normalized = stripped.replace(" ", "").replace(".", "").replace(",", ".")
                    new_vals.append(normalized)
                    col_changed += 1
                    continue
                if re.match(r"^-?\d{1,3}(?: \d{3})+,\d+$", stripped):
                    normalized = stripped.replace(" ", "").replace(",", ".")
                    new_vals.append(normalized)
                    col_changed += 1
                    continue
            new_vals.append(val)
        if col_changed > 0:
            result[col] = new_vals
            converted_cells += col_changed
            converted_cols.append(str(col))

    if converted_cells > 0:
        audit.record(
            "decimal_normalization",
            (
                f"Converted European/French-Canadian decimal commas to dots "
                f"(columns: {', '.join(converted_cols)})."
            ),
            source_field=", ".join(converted_cols),
            target_field="decimal_dot",
            affected_rows=converted_cells,
        )
    return result


def _scrub_path(path: Path, tokenizer: PiiTokenizer | None) -> str:
    if tokenizer is None:
        return path.name
    return tokenizer.scrub_path(path)


def _scrub_text(text: str, tokenizer: PiiTokenizer | None) -> str:
    if tokenizer is None:
        return text
    return tokenizer.scrub_text(text)


def _build_raw_table(
    rows: list[list[Any]],
    *,
    file_path: str,
    encoding: str | None,
    delimiter: str | None,
    sheet_name: str | None,
    excel_epoch: str | None,
    audit: AuditTrailBuilder,
) -> RawTable:
    tokenizer = audit.pii_tokenizer
    display_ref = _scrub_path(Path(file_path), tokenizer)
    if not rows:
        raise FileLoadError(f"No rows found in file: {display_ref}")

    header_idx = _find_header_index(rows)
    skipped_preamble = header_idx
    if skipped_preamble > 0:
        audit.record(
            "preamble_trim",
            f"Skipped {skipped_preamble} preamble metadata/blank row(s) before detected header.",
            source_field=f"rows_1_to_{skipped_preamble}",
            target_field=f"header_row_{header_idx + 1}",
            affected_rows=skipped_preamble,
        )

    raw_header = rows[header_idx]
    candidate_data_rows = rows[header_idx + 1 :]

    # Trim trailing blank and summary footer rows.
    end_idx = len(candidate_data_rows)
    skipped_footer = 0
    while end_idx > 0 and _is_footer_row(candidate_data_rows[end_idx - 1]):
        end_idx -= 1
        skipped_footer += 1

    # Filter fully blank interior rows and count them.
    data_rows: list[list[Any]] = []
    skipped_interior_blank = 0
    for r in candidate_data_rows[:end_idx]:
        if _is_blank_row(r):
            skipped_interior_blank += 1
        else:
            data_rows.append(r)

    if skipped_footer > 0:
        audit.record(
            "footer_trim",
            f"Skipped {skipped_footer} trailing blank/summary footer row(s).",
            affected_rows=skipped_footer,
        )
    if skipped_interior_blank > 0:
        audit.record(
            "blank_row_trim",
            f"Skipped {skipped_interior_blank} completely blank interior row(s).",
            affected_rows=skipped_interior_blank,
        )

    if not data_rows:
        raise FileLoadError(
            f"No data rows remain after header/footer trimming in: {display_ref}"
        )

    columns, kept_indices = _sanitize_headers(raw_header, data_rows, audit)
    records = [
        [r[col_idx] if col_idx < len(r) else None for col_idx in kept_indices] for r in data_rows
    ]
    df = pd.DataFrame(records, columns=columns)
    df = _normalize_european_decimals(df, delimiter, audit)

    return RawTable(
        df=df,
        file_path=file_path,
        detected_columns=tuple(columns),
        encoding=encoding,
        delimiter=delimiter,
        sheet_name=sheet_name,
        excel_epoch=excel_epoch,
        skipped_preamble_rows=skipped_preamble,
        skipped_footer_rows=skipped_footer,
    )


def _load_csv(path: Path, audit: AuditTrailBuilder) -> RawTable:
    raw_bytes = path.read_bytes()
    text, encoding = _decode_bytes(raw_bytes, audit)
    delimiter = _detect_delimiter(text, path.suffix.lower())
    tokenizer = audit.pii_tokenizer
    safe_name = _scrub_path(path, tokenizer)
    if delimiter != ",":
        label = "\\t" if delimiter == "\t" else delimiter
        audit.record(
            "delimiter_detection",
            f"Detected non-comma CSV delimiter '{label}'.",
            source_field=safe_name,
            target_field=label,
        )

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows: list[list[Any]] = [list(row) for row in reader]
    return _build_raw_table(
        rows,
        file_path=str(path),
        encoding=encoding,
        delimiter=delimiter,
        sheet_name=None,
        excel_epoch=None,
        audit=audit,
    )


def _score_sheet_rows(rows: list[list[Any]]) -> float:
    if len(rows) < 2:
        return -1.0
    limit = min(len(rows), 25)
    best = -1.0
    for idx in range(limit):
        if _is_blank_row(rows[idx]):
            continue
        score = _score_header_row(rows, idx)
        if score > best:
            best = score
    return best


def _load_openpyxl(path: Path, sheet_hint: str | None, audit: AuditTrailBuilder) -> RawTable:
    tokenizer = audit.pii_tokenizer
    safe_name = _scrub_path(path, tokenizer)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        epoch_dt = wb.epoch
        excel_epoch = epoch_dt.strftime("%Y-%m-%d") if isinstance(epoch_dt, datetime) else None
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise FileLoadError(f"Excel workbook has no sheets: {safe_name}")

        selected_name: str
        selected_rows: list[list[Any]]
        safe_sheet_names = [_scrub_text(s, tokenizer) for s in sheet_names]

        if sheet_hint is not None:
            matched_sheet = next(
                (s for s in sheet_names if s.strip().lower() == sheet_hint.strip().lower()),
                None,
            )
            if matched_sheet is None:
                raise FileLoadError(
                    f"Requested sheet '{_scrub_text(sheet_hint, tokenizer)}' not found. "
                    f"Available sheets: {safe_sheet_names}"
                )
            selected_name = matched_sheet
            safe_selected = _scrub_text(selected_name, tokenizer)
            ws = wb[selected_name]
            selected_rows = [list(r) for r in ws.iter_rows(values_only=True)]
            audit.record(
                "sheet_selection",
                f"Selected Excel sheet '{safe_selected}' from explicit hint.",
                source_field=safe_name,
                target_field=safe_selected,
            )
        else:
            best_score = -2.0
            selected_name = sheet_names[0]
            selected_rows = []
            for sname in sheet_names:
                ws = wb[sname]
                srows = [list(r) for r in ws.iter_rows(values_only=True)]
                score = _score_sheet_rows(srows)
                if score > best_score:
                    best_score = score
                    selected_name = sname
                    selected_rows = srows
            safe_selected = _scrub_text(selected_name, tokenizer)
            if selected_name != sheet_names[0] or len(sheet_names) > 1:
                audit.record(
                    "sheet_selection",
                    (
                        f"Selected Excel sheet '{safe_selected}' "
                        f"from workbook sheets {safe_sheet_names}."
                    ),
                    source_field=safe_name,
                    target_field=safe_selected,
                )

        if excel_epoch == "1904-01-01":
            audit.record(
                "excel_epoch_detection",
                "Detected Mac legacy 1904-01-01 Excel date epoch.",
                source_field=safe_selected,
                target_field=excel_epoch,
            )
    finally:
        wb.close()

    return _build_raw_table(
        selected_rows,
        file_path=str(path),
        encoding=None,
        delimiter=None,
        sheet_name=selected_name,
        excel_epoch=excel_epoch,
        audit=audit,
    )


def _load_calamine(path: Path, sheet_hint: str | None, audit: AuditTrailBuilder) -> RawTable:
    tokenizer = audit.pii_tokenizer
    safe_name = _scrub_path(path, tokenizer)
    if importlib.util.find_spec("python_calamine") is None:
        raise FileLoadError(
            f"Unsupported legacy Excel/ODS format '{path.suffix}' without optional "
            "'python-calamine' installed. Convert to .xlsx or install python-calamine."
        )
    sheet_arg: str | int = sheet_hint if sheet_hint is not None else 0
    try:
        df = pd.read_excel(path, sheet_name=sheet_arg, header=None, engine="calamine")
    except Exception as exc:
        raise FileLoadError(
            f"Failed to read '{safe_name}' with calamine engine: {_scrub_text(str(exc), tokenizer)}"
        ) from exc

    rows: list[list[Any]] = df.values.tolist()
    sheet_name = sheet_hint if sheet_hint is not None else "sheet_0"
    safe_sheet = _scrub_text(sheet_name, tokenizer)
    audit.record(
        "sheet_selection",
        f"Loaded '{safe_name}' ({safe_sheet}) using optional calamine backend.",
        source_field=safe_name,
        target_field=safe_sheet,
    )
    return _build_raw_table(
        rows,
        file_path=str(path),
        encoding=None,
        delimiter=None,
        sheet_name=sheet_name,
        excel_epoch=None,
        audit=audit,
    )


def _load_pdf(
    path: Path,
    audit: AuditTrailBuilder,
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
) -> RawTable:
    result = extract_utility_bill_pdf(
        path,
        vlm_extractor=vlm_extractor,
        ocr_engine=ocr_engine,
        audit=audit,
        pii_tokenizer=audit.pii_tokenizer,
    )
    df = pdf_result_to_dataframe(result)
    return RawTable(
        df=df,
        file_path=result.file_path,
        detected_columns=tuple(str(col) for col in df.columns),
        encoding=None,
        delimiter=None,
        sheet_name=None,
        excel_epoch=None,
        skipped_preamble_rows=0,
        skipped_footer_rows=0,
        pdf_triage=result.triage_summary,
        pdf_extraction_result=result,
    )


def _load_green_button(
    path: Path,
    audit: AuditTrailBuilder,
    fuel_type: FuelType | str | None = None,
) -> RawTable:
    result = parse_green_button_xml(
        path,
        fuel_type=fuel_type,
        audit=audit,
        pii_tokenizer=audit.pii_tokenizer,
    )
    df = green_button_result_to_dataframe(result)
    return RawTable(
        df=df,
        file_path=_scrub_path(path, audit.pii_tokenizer),
        detected_columns=tuple(str(col) for col in df.columns),
        encoding="utf-8",
        delimiter=None,
        sheet_name=None,
        excel_epoch=None,
        skipped_preamble_rows=0,
        skipped_footer_rows=0,
        inferred_fuel_type=result.fuel_type,
    )


def load_raw_table(
    file_path: str | Path,
    *,
    sheet_name: str | None = None,
    fuel_type: FuelType | str | None = None,
    vlm_extractor: VlmPageExtractor | None = None,
    ocr_engine: OcrPageEngine | None = None,
    audit: AuditTrailBuilder | None = None,
    pii_tokenizer: PiiTokenizer | None = None,
) -> RawTable:
    """Load a messy CSV/TSV, Excel, PDF, or Green Button ESPI XML file into a RawTable."""
    path = Path(file_path)
    tokenizer = pii_tokenizer or (audit.pii_tokenizer if audit is not None else None)
    safe_ref = _scrub_path(path, tokenizer)
    if not path.exists():
        raise FileLoadError(f"Meter file not found: {safe_ref}")
    if not path.is_file():
        raise FileLoadError(f"Path is not a file: {safe_ref}")

    local_audit = audit if audit is not None else AuditTrailBuilder(pii_tokenizer=tokenizer)
    ext = path.suffix.lower()

    if ext in _CSV_EXTENSIONS:
        return _load_csv(path, local_audit)
    if ext in _OPENPYXL_EXTENSIONS:
        return _load_openpyxl(path, sheet_name, local_audit)
    if ext in _CALAMINE_EXTENSIONS:
        return _load_calamine(path, sheet_name, local_audit)
    if ext in _PDF_EXTENSIONS:
        return _load_pdf(path, local_audit, vlm_extractor=vlm_extractor, ocr_engine=ocr_engine)
    if ext in _XML_EXTENSIONS:
        return _load_green_button(path, local_audit, fuel_type=fuel_type)

    supported = sorted(
        _CSV_EXTENSIONS
        | _OPENPYXL_EXTENSIONS
        | _CALAMINE_EXTENSIONS
        | _PDF_EXTENSIONS
        | _XML_EXTENSIONS
    )
    raise FileLoadError(f"Unsupported file extension '{ext}'. Supported extensions: {supported}")
