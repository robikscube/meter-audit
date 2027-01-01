"""Isolated unit tests for deterministic local PII scrubbing across all ingestion paths."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
import pytest
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from contracts import SCHEMA_VERSION, PiiRedactionSummary, ProfileMeterFileInput, ToolStatus
from modules.ingestion import (
    PII_TOKEN_MAP_REL_PATH,
    REVERSIBLE_TOKEN_RE,
    FileLoadError,
    PiiTokenizer,
    SchemaMappingError,
    build_pii_redaction_summary,
    extract_utility_bill_pdf,
    load_or_create_tokenizer,
    load_raw_table,
    map_columns,
    persist_pii_token_map,
    profile_meter_file,
    profile_meter_file_tool,
)

_CUST_EN = "Acme Holdings Inc."
_CUST_FR = "Les Immeubles Tremblay Ltée"
_ACCT_RAW = "9988-7766-5544"
_ACCT_FR_RAW = "4433-2211-0099"
_METER_RAW = "MTR-884421"
_METER_FR_RAW = "SN-773311"
_ADDR_EN = "123 Main St, Toronto, ON M5V 2T6"
_ADDR_FR = "1250 boul. René-Lévesque Ouest, Montréal, QC H3B 4W8"
_EMAIL = "billing@tremblay-immeubles.ca"
_PHONE = "(514) 555-0199"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_no_forbidden(payload_text: str, forbidden: list[str]) -> None:
    lowered = payload_text.lower()
    for secret in forbidden:
        assert secret.lower() not in lowered, f"Leaked PII substring: {secret!r}"


def test_tokenizer_deterministic_monotonic_and_idempotent() -> None:
    tok = PiiTokenizer()
    assert tok.tokenize(_CUST_EN, "customer_name") == "CUST_001"
    assert tok.tokenize("  acme holdings inc.  ", "customer_name") == "CUST_001"
    assert tok.tokenize(_CUST_FR, "customer_name") == "CUST_002"
    assert tok.tokenize("CUST_001", "customer_name") == "CUST_001"

    assert tok.tokenize(_ACCT_RAW, "account_number") == "ACCT_001"
    assert tok.tokenize("998877665544", "account_number") == "ACCT_001"
    assert tok.tokenize(_ACCT_FR_RAW, "account_number") == "ACCT_002"

    assert tok.tokenize(_METER_RAW, "meter_serial") == "METER_001"
    assert tok.tokenize("mtr884421", "meter_serial") == "METER_001"

    assert tok.tokenize(_ADDR_EN, "civic_address") == "ADDR_001"
    assert tok.tokenize(_ADDR_FR, "civic_address") == "ADDR_002"

    assert tok.token_counts() == {
        "account_number": 2,
        "civic_address": 2,
        "customer_name": 2,
        "meter_serial": 1,
    }
    token_map = tok.to_token_map_dict()
    assert token_map["schema_version"] == SCHEMA_VERSION
    assert "updated_at" in token_map
    assert token_map["mappings"]["CUST_001"] == {
        "category": "customer_name",
        "raw_value": _CUST_EN,
    }
    assert token_map["mappings"]["ACCT_001"]["category"] == "account_number"
    assert token_map["mappings"]["METER_001"]["category"] == "meter_serial"
    assert token_map["mappings"]["ADDR_001"]["category"] == "civic_address"

    with pytest.raises(ValueError, match="Unsupported PII category"):
        tok.tokenize("secret", "ssn")  # type: ignore[arg-type]


def test_bilingual_scrub_text_and_no_over_redaction() -> None:
    tok = PiiTokenizer()
    en_text = (
        f"Customer: {_CUST_EN} | Account No.: {_ACCT_RAW} | "
        f"Meter S/N: {_METER_RAW} | Service Address: {_ADDR_EN} | "
        f"Email: {_EMAIL} | Phone: {_PHONE}"
    )
    scrubbed_en = tok.scrub_text(en_text)
    _assert_no_forbidden(
        scrubbed_en,
        [
            _CUST_EN,
            _ACCT_RAW,
            "5544",
            _METER_RAW,
            "884421",
            "123 Main St",
            "M5V 2T6",
            _EMAIL,
            _PHONE,
        ],
    )
    assert "CUST_001" in scrubbed_en
    assert "ACCT_001" in scrubbed_en
    assert "METER_001" in scrubbed_en
    assert "ADDR_001" in scrubbed_en
    assert "EMAIL_001" in scrubbed_en
    assert "PHONE_001" in scrubbed_en

    fr_text = (
        f"Client: {_CUST_FR} | Numéro de compte: {_ACCT_FR_RAW} | "
        f"No. de compteur: {_METER_FR_RAW} | Adresse: {_ADDR_FR}"
    )
    scrubbed_fr = tok.scrub_text(fr_text)
    _assert_no_forbidden(
        scrubbed_fr,
        [_CUST_FR, _ACCT_FR_RAW, "0099", _METER_FR_RAW, "773311", "René-Lévesque", "H3B 4W8"],
    )
    assert "CUST_002" in scrubbed_fr
    assert "ACCT_002" in scrubbed_fr
    assert "METER_002" in scrubbed_fr
    assert "ADDR_002" in scrubbed_fr

    # Legal suffixes & standalone French street / US ZIP
    extra = (
        "Nordic Energy SENC, 45 ch. du Lac, Syracuse, NY 13210; "
        "Apex Manufacturing LLC; Beta Foods Corp.; Gamma Logistics Ltd."
    )
    scrubbed_extra = tok.scrub_text(extra)
    _assert_no_forbidden(
        scrubbed_extra,
        [
            "Nordic Energy SENC",
            "45 ch. du Lac",
            "NY 13210",
            "Apex Manufacturing LLC",
            "Beta Foods Corp.",
            "Gamma Logistics Ltd.",
        ],
    )

    # Anti-over-redaction check: standard headers, numeric kWh readings, and dates stay verbatim
    clean_samples = [
        "timestamp",
        "kwh",
        "demand_kw",
        "temperature_c",
        "service_start",
        "service_end",
        "peak_kw",
        "meter_id",
        "2024-01-01 to 2024-02-01 12345 kWh Peak Demand: 42.5 kW Cost: $1,890.25",
        "01/15/2024 98765.4 kWh 22.1 C",
    ]
    for sample in clean_samples:
        assert tok.scrub_text(sample) == sample


def test_atomic_persistence_and_cross_file_stability(tmp_path: Path) -> None:
    map_path = tmp_path / "logs" / "pii_token_map.json"
    assert not map_path.exists()

    # load_or_create_tokenizer never raises if absent
    tok1 = load_or_create_tokenizer(map_path)
    t_cust = tok1.tokenize(_CUST_EN, "customer_name")
    t_acct = tok1.tokenize(_ACCT_RAW, "account_number")
    persist_pii_token_map(tok1.to_token_map_dict(), map_path)

    assert map_path.exists()
    raw_json = json.loads(map_path.read_text(encoding="utf-8"))
    assert raw_json["schema_version"] == SCHEMA_VERSION
    assert raw_json["mappings"][t_cust]["raw_value"] == _CUST_EN
    assert raw_json["mappings"][t_acct]["raw_value"] == _ACCT_RAW

    if os.name == "posix":
        mode = stat.S_IMODE(map_path.stat().st_mode)
        assert mode == 0o600

    summary = build_pii_redaction_summary(tok1, redaction_applied=True, token_map_persisted=True)
    assert isinstance(summary, PiiRedactionSummary)
    assert summary.token_map_rel_path == PII_TOKEN_MAP_REL_PATH
    assert summary.total_redactions == 2
    _assert_no_forbidden(summary.model_dump_json(), [_CUST_EN, _ACCT_RAW])

    # Reload for Post-retrofit file: identical entities keep exact tokens
    tok2 = load_or_create_tokenizer(map_path)
    assert tok2.tokenize(_CUST_EN.lower(), "customer_name") == t_cust
    assert tok2.tokenize(_ACCT_RAW, "account_number") == t_acct
    assert tok2.tokenize(_CUST_FR, "customer_name") == "CUST_002"

    summary_not_persisted = build_pii_redaction_summary(tok2, token_map_persisted=False)
    assert summary_not_persisted.token_map_rel_path is None


def test_csv_zero_pii_leakage_and_math_preserved(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    map_path = tmp_path / "logs" / "pii_token_map.json"
    csv_path = raw_dir / "Acme_Corp_123_Main_St_Acct98765.csv"

    header = (
        "Date,Acct 100234567 - kWh,Meter S/N 884421 Companion kWh"
    )
    rows = [header]
    start = datetime(2024, 1, 1, tzinfo=UTC)
    for idx in range(366):
        dt = (start + timedelta(days=idx)).strftime("%Y-%m-%d")
        kwh = 0.0 if 10 <= idx <= 13 else float(100 + (idx % 7) * 5)
        comp = 0.0 if 10 <= idx <= 13 else 25.0
        rows.append(f"{dt},{kwh:.1f},{comp:.1f}")
    csv_path.write_text("\n".join(rows), encoding="utf-8")
    before_hash = _sha256(csv_path)

    profile = profile_meter_file(
        csv_path,
        column_hints={"value": "Acct 100234567 - kWh"},
        fuel_type="natural_gas",
        meter_scope="submeter",
        companion_value_columns=["Meter S/N 884421 Companion kWh"],
        token_map_path=map_path,
    )
    # Raw file untouched
    assert _sha256(csv_path) == before_hash

    dumped = profile.model_dump_json()
    _assert_no_forbidden(
        dumped,
        [
            "Acme_Corp",
            "123_Main_St",
            "Acct98765",
            "98765",
            "100234567",
            "884421",
            str(raw_dir),
        ],
    )
    assert profile.pii_redaction is not None
    assert profile.pii_redaction.redaction_applied is True
    assert profile.pii_redaction.token_map_rel_path is None
    assert not map_path.exists()
    assert not REVERSIBLE_TOKEN_RE.search(dumped)

    # Numeric integrity & zero-dropout span preserved
    assert profile.total_intervals == 366
    assert profile.missing_interval_count == 4
    assert len(profile.zero_dropout_spans) == 1
    assert profile.zero_dropout_spans[0].converted_to_null is True
    assert "884421" not in profile.zero_dropout_spans[0].evidence
    assert "companion_channel_1" in profile.zero_dropout_spans[0].evidence
    assert profile.normalized_series is not None
    assert len(profile.normalized_series.points) == 366

    # SchemaMappingError must also suppress raw column headers
    tok = PiiTokenizer()
    with pytest.raises(SchemaMappingError) as exc_info:
        map_columns(["Acct 100234567 - foo", "123 Main St label"], pii_tokenizer=tok)
    _assert_no_forbidden(str(exc_info.value), ["100234567", "123 Main St"])

    # Pre/Post stability via canonical allowlist projection
    post_csv = raw_dir / "Post_Acme_Corp_Acct98765.csv"
    post_rows = ["Date,Acct 100234567 - kWh"] + [
        f"{(datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=i)).strftime('%Y-%m-%d')},80.0"
        for i in range(365)
    ]
    post_csv.write_text("\n".join(post_rows), encoding="utf-8")
    post_profile = profile_meter_file(post_csv, token_map_path=map_path)
    assert post_profile.mapped_value_column == profile.mapped_value_column == "value"
    assert not map_path.exists()


def test_excel_zero_pii_leakage_in_sheet_names_and_errors(tmp_path: Path) -> None:
    map_path = tmp_path / "logs" / "pii_token_map.json"
    xlsx_path = tmp_path / "Acme_Corp_Acct98765_Bills.xlsx"

    wb = openpyxl.Workbook()
    ws_cover = wb.active
    assert ws_cover is not None
    ws_cover.title = "Summary - Acme Holdings Inc."
    ws_cover.append(["Info"])
    ws_cover.append([f"Client: {_CUST_FR}"])

    ws_data = wb.create_sheet("123 Rue Peel Acct 55443322")
    ws_data.append(["Date", "Usage (kWh)"])
    for m in range(1, 13):
        ws_data.append([f"2024-{m:02d}-01", 1000 + m * 10])
    wb.save(xlsx_path)
    wb.close()
    before_hash = _sha256(xlsx_path)

    profile = profile_meter_file(xlsx_path, token_map_path=map_path)
    assert _sha256(xlsx_path) == before_hash
    _assert_no_forbidden(
        profile.model_dump_json(),
        ["Acme_Corp", "Acme Holdings Inc.", "98765", "123 Rue Peel", "55443322", str(tmp_path)],
    )
    assert profile.sufficiency.passed is True
    assert profile.normalized_series is not None
    assert profile.normalized_series.points[0].value == pytest.approx(1010.0)

    # Missing-sheet FileLoadError scrubs sheet names & path
    tok = PiiTokenizer()
    with pytest.raises(FileLoadError) as exc_info:
        load_raw_table(xlsx_path, sheet_name="Missing - Acme Holdings Inc.", pii_tokenizer=tok)
    _assert_no_forbidden(
        str(exc_info.value),
        ["Acme Holdings Inc.", "123 Rue Peel", "55443322", "98765"],
    )


def test_pdf_bilingual_full_tokenization_no_partial_mask(tmp_path: Path) -> None:
    map_path = tmp_path / "logs" / "pii_token_map.json"
    pdf_path = tmp_path / "Les_Immeubles_Tremblay_Ltee_Acct98765.pdf"

    doc = SimpleDocTemplate(str(pdf_path), pagesize=letter)
    styles = getSampleStyleSheet()
    table_rows = [["Service Start", "Service End", "Usage (kWh)", "Peak Demand (kW)", "Total Cost"]]
    for m in range(1, 13):
        next_y = 2024 if m < 12 else 2025
        next_m = m + 1 if m < 12 else 1
        table_rows.append(
            [
                f"2024-{m:02d}-01",
                f"{next_y}-{next_m:02d}-01",
                f"{1000 + m * 20}",
                f"{20.0 + m * 0.5:.1f}",
                f"${150 + m * 4}.00",
            ]
        )
    tbl = Table(table_rows)
    tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ]
        )
    )
    story: list[Any] = [
        Paragraph("Provider: Hydro-Québec", styles["Heading2"]),
        Paragraph(f"Client: {_CUST_FR}", styles["Normal"]),
        Paragraph(f"Numéro de compte: {_ACCT_RAW}", styles["Normal"]),
        Paragraph(f"No. de compteur: {_METER_RAW}", styles["Normal"]),
        Paragraph(f"Adresse: {_ADDR_FR}", styles["Normal"]),
        Paragraph(f"Email: {_EMAIL} | Téléphone: {_PHONE}", styles["Normal"]),
        Spacer(1, 12),
        tbl,
    ]
    doc.build(story)
    before_hash = _sha256(pdf_path)

    pdf_res = extract_utility_bill_pdf(pdf_path)
    assert _sha256(pdf_path) == before_hash
    pdf_json = pdf_res.model_dump_json()
    _assert_no_forbidden(
        pdf_json,
        [
            _CUST_FR,
            _ACCT_RAW,
            "5544",
            "****",
            _METER_RAW,
            "884421",
            "René-Lévesque",
            "H3B 4W8",
            _EMAIL,
            _PHONE,
            "98765",
            str(tmp_path),
        ],
    )
    assert pdf_res.account_number_redacted is not None
    assert pdf_res.account_number_redacted.startswith("ACCT_")

    out = profile_meter_file_tool(
        ProfileMeterFileInput(file_path=str(pdf_path)),
        token_map_path=map_path,
    )
    assert out.status == ToolStatus.OK
    assert out.profile is not None
    _assert_no_forbidden(
        out.model_dump_json(),
        [
            _CUST_FR,
            _ACCT_RAW,
            "5544",
            "****",
            _METER_RAW,
            "884421",
            "René-Lévesque",
            "H3B 4W8",
            _EMAIL,
            _PHONE,
            "98765",
            str(tmp_path),
        ],
    )
    assert out.profile.normalized_series is not None
    assert out.profile.normalized_series.points[0].value == pytest.approx(1020.0)


def test_espi_xml_zero_pii_leakage_and_ignores_entry_metadata(tmp_path: Path) -> None:
    map_path = tmp_path / "logs" / "pii_token_map.json"
    xml_path = tmp_path / "Acme_Corp_123_Main_St_Acct98765.xml"

    entries = []
    start = datetime(2024, 1, 1, tzinfo=UTC)
    for day in range(15):
        epoch = int((start + timedelta(days=day)).timestamp())
        entries.append(
            f"<espi:IntervalReading>"
            f"<espi:timePeriod><espi:duration>86400</espi:duration>"
            f"<espi:start>{epoch}</espi:start></espi:timePeriod>"
            f"<espi:value>{1200 + day}</espi:value>"
            f"</espi:IntervalReading>"
        )

    xml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:espi="http://naesb.org/espi">
  <title>{_CUST_EN} - Account {_ACCT_RAW}</title>
  <id>urn:uuid:{_METER_RAW}</id>
  <author><name>{_CUST_FR} - {_ADDR_EN}</name><email>{_EMAIL}</email></author>
  <entry>
    <title>ReadingType - {_CUST_EN} {_PHONE}</title>
    <content>
      <espi:ReadingType>
        <espi:commodity>1</espi:commodity>
        <espi:uom>72</espi:uom>
        <espi:powerOfTenMultiplier>3</espi:powerOfTenMultiplier>
      </espi:ReadingType>
    </content>
  </entry>
  <entry>
    <title>IntervalBlock - {_ADDR_FR}</title>
    <content>
      <espi:IntervalBlock>
        {"".join(entries)}
      </espi:IntervalBlock>
    </content>
  </entry>
</feed>
"""
    xml_path.write_text(xml_text, encoding="utf-8")
    before_hash = _sha256(xml_path)

    profile = profile_meter_file(xml_path, token_map_path=map_path)
    assert _sha256(xml_path) == before_hash
    _assert_no_forbidden(
        profile.model_dump_json(),
        [
            _CUST_EN,
            _CUST_FR,
            _ACCT_RAW,
            "5544",
            _METER_RAW,
            "884421",
            _ADDR_EN,
            "René-Lévesque",
            _EMAIL,
            _PHONE,
            "Acme_Corp",
            "123_Main_St",
            "98765",
            str(tmp_path),
        ],
    )
    assert profile.normalized_series is not None
    assert len(profile.normalized_series.points) == 15
    assert profile.normalized_series.points[0].value == pytest.approx(1200.0)


def test_bare_meter_serial_scrubbing_in_filename_and_text(tmp_path: Path) -> None:
    tok = PiiTokenizer()
    assert tok.scrub_text("MTR-884421") == "METER_001"
    assert tok.scrub_text("mtr-884421") == "METER_001"  # case-insensitive, same key
    assert tok.scrub_text("METER_884421") == "METER_002"
    assert tok.scrub_text("SN-123456") == "METER_003"
    assert tok.scrub_text("sn_123456") == "METER_003"
    assert tok.scrub_text("METER_001") == "METER_001"  # own token stays idempotent

    # Ordinary words, headers, and date-suffixed tokens must not be over-redacted
    for non_serial in (
        "meter_id",
        "meter_kwh",
        "sn_unit",
        "meter_2024-01-01",
        "MTR-2024-01-01",
        "kwh",
        "2024-01-01",
    ):
        assert tok.scrub_text(non_serial) == non_serial

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    map_path = tmp_path / "logs" / "pii_token_map.json"
    csv_path = raw_dir / "Acme_Building_Corp_123_Main_St_Acct987654321_MTR-884421.csv"
    rows = ["Date,Usage (kWh)"] + [
        f"{(datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i)).strftime('%Y-%m-%d')},100.0"
        for i in range(366)
    ]
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    profile = profile_meter_file(csv_path, token_map_path=map_path)
    assert profile.file_path.startswith("raw/elec_src_")
    assert profile.file_path.endswith(".csv")
    assert profile.normalized_series is not None
    assert profile.normalized_series.site_id.startswith("site-elec_src_")
    assert profile.normalized_series.series_id.startswith("series-elec_src_")
    assert not map_path.exists()
    _assert_no_forbidden(
        profile.model_dump_json(),
        [
            "Acme_Building_Corp",
            "123_Main_St",
            "Acct987654321",
            "987654321",
            "MTR-884421",
            "884421",
            "CUST_001",
            "ACCT_001",
            "METER_001",
            "ADDR_001",
        ],
    )
