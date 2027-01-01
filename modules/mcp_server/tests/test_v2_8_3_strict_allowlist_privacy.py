"""Gate 2.8.3 (v2.8.3) adversarial EN/FR PII canary & strict-allowlist privacy test suite.

Verifies Law 25 / PIPEDA zero-PII egress enforcement across all ingestion, MCP server,
pagination, error-handling, and SEP-1865 ReviewBoard paths:
- Strict allowlist column/field projection (drops non-allowlisted raw headers/columns).
- One-way opaque SHA-256 handles (`raw/<fuel>_src_<sha8>.<ext>`, `cleaned/<handle>_<ts>.csv`).
- Zero reversible PII tokens (`CUST_`/`ACCT_`/`METER_`/`ADDR_`/`EMAIL_`/`PHONE_NNN`) in egress.
- Complete retirement of `logs/pii_token_map.json` from runtime execution.
- Immutable `/raw/` SHA-256 custody & fail-closed egress scanner.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl  # type: ignore[import-untyped]
from mcp import Client
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

from contracts import (
    CompareRetrofitPeriodsOutput,
    DataSufficiencyReport,
    DataSufficiencyStatus,
    EnergyUnit,
    FuelType,
    Granularity,
    IngestRawDocumentOutput,
    MeterPoint,
    MeterProfile,
    MeterSeries,
    PaginateMeterRowsOutput,
    ProfileMeterFileOutput,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.ingestion import (
    REVERSIBLE_TOKEN_RE,
    OcrPageOutput,
    OcrTextBox,
    build_opaque_site_and_series_ids,
    build_opaque_source_handle,
    build_opaque_source_rel_path,
    project_detected_columns,
    project_structured_source_note,
    sanitize_error_for_egress,
    sanitize_explicit_identifier,
    scan_egress_for_violations,
)
from modules.mcp_app import MAX_INITIAL_PAYLOAD_BYTES
from modules.mcp_server import create_mcp_server

# Synthetic bilingual EN/FR PII canaries (sole-proprietor + corporate + civic + contact).
EN_FR_PII_CANARIES: tuple[str, ...] = (
    "Jean Tremblay",
    "Jean_Tremblay",
    "Tremblay",
    "Clinique Dentaire Bouchard",
    "Bouchard",
    "Les Immeubles Gagnon",
    "Gagnon",
    "Acme Holdings Inc.",
    "9988-7766-5544",
    "443322110099",
    "MTR-884421",
    "HQ-991122",
    "884421",
    "991122",
    "1250 boul. René-Lévesque",
    "René-Lévesque",
    "H3B 4W8",
    "45 Rue Principale",
    "Rue Principale",
    "jean.tremblay@boulangerie.ca",
    "boulangerie.ca",
    "(514) 555-0199",
    "514-555-0199",
    "pii_token_map.json",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_zero_pii_and_tokens(payload_text: str, extra_forbidden: tuple[str, ...] = ()) -> None:
    lower = payload_text.lower()
    for canary in (*EN_FR_PII_CANARIES, *extra_forbidden):
        assert canary.lower() not in lower, f"PII canary {canary!r} leaked in egress payload!"
    matches = REVERSIBLE_TOKEN_RE.findall(payload_text)
    assert not matches, f"Reversible PII token leaked in egress payload: {matches}"
    violations = scan_egress_for_violations(payload_text)
    assert violations == (), f"Egress scanner flagged violations: {violations}"


class _AdversarialOcrEngine:
    """Offline mock OCR engine emitting realistic French/English PII + bill rows."""

    engine_name = "rapidocr_offline_test"
    model_bundle_sha256 = "0" * 64

    def ocr_image(self, _image: Any) -> OcrPageOutput:
        lines = [
            "Hydro-Quebec Facture - Client: Jean Tremblay / Clinique Dentaire Bouchard",
            "Numero de compte: 9988-7766-5544 | Compteur: HQ-991122",
            "Adresse: 1250 boul. René-Lévesque Ouest, Montreal, QC H3B 4W8",
            "Courriel: jean.tremblay@boulangerie.ca | Tel: (514) 555-0199",
            "2024-01-01 to 2024-02-01 1250 kWh",
            "2024-02-01 to 2024-03-01 1180 kWh",
            "2024-03-01 to 2024-04-01 1120 kWh",
        ]
        boxes = tuple(
            OcrTextBox(
                polygon=(
                    (10.0, float(20 + idx * 30)),
                    (500.0, float(20 + idx * 30)),
                    (500.0, float(40 + idx * 30)),
                    (10.0, float(40 + idx * 30)),
                ),
                text=line,
                confidence=0.96,
            )
            for idx, line in enumerate(lines)
        )
        return OcrPageOutput(
            boxes=boxes,
            min_confidence=0.96,
            mean_confidence=0.96,
            engine_name=self.engine_name,
            model_bundle_sha256=self.model_bundle_sha256,
            offline_verified=True,
        )


def test_allowlist_helpers_enforce_strict_projection_and_preserve_utility_signal() -> None:
    cols, ts_c, val_c, kw_c, kva_c = project_detected_columns(
        raw_columns=(
            "Date_Jean_Tremblay",
            "Hydro-Québec Consommation (kWh) - 45 Rue Principale",
            "Peak Demand Jean Tremblay (kW)",
            "Note_Locataire_Bouchard",
            "Account_9988-7766-5544",
        ),
        timestamp_col="Date_Jean_Tremblay",
        value_col="Hydro-Québec Consommation (kWh) - 45 Rue Principale",
        peak_kw_col="Peak Demand Jean Tremblay (kW)",
        companion_cols=("Meter_HQ-991122_Aux",),
    )
    assert ts_c == "timestamp_start"
    assert val_c == "hydro_quebec_kwh"
    assert kw_c == "peak_kw"
    assert kva_c is None
    assert cols == ("timestamp_start", "hydro_quebec_kwh", "peak_kw", "companion_channel_1")
    _assert_zero_pii_and_tokens(" ".join(cols))

    note = project_structured_source_note(
        read_type="estimated",
        checksum_status="passed",
        forensic_flags="METER_SWAP_DETECTED|Jean Tremblay|LOW_OCR_CONFIDENCE",
    )
    assert note == "read=estimated;checksum=passed;flags=METER_SWAP_DETECTED|LOW_OCR_CONFIDENCE"
    assert "Jean Tremblay" not in note

    handle = build_opaque_source_handle("abcdef0123456789", fuel_type=FuelType.ELECTRICITY)
    assert handle == "elec_src_abcdef01"
    rel = build_opaque_source_rel_path(
        "abcdef0123456789", ext=".CSV", fuel_type=FuelType.ELECTRICITY
    )
    assert rel == "raw/elec_src_abcdef01.csv"
    site_id, series_id = build_opaque_site_and_series_ids(handle)
    assert site_id == "site-elec_src_abcdef01"
    assert series_id == "series-elec_src_abcdef01"

    assert sanitize_explicit_identifier("SITE-QC-01", fallback=site_id) == "SITE-QC-01"
    assert sanitize_explicit_identifier("Jean Tremblay HQ", fallback=site_id) == site_id
    assert sanitize_explicit_identifier("jean.tremblay@boulangerie.ca", fallback=site_id) == site_id
    assert sanitize_explicit_identifier("CUST_001", fallback=site_id) == site_id

    err_msg = sanitize_error_for_egress(
        "Failed reading C:\\Users\\robwa\\Jean_Tremblay_H3B 4W8.csv for "
        "jean.tremblay@boulangerie.ca (514) 555-0199 CUST_001 logs/pii_token_map.json "
        "1250 boul. René-Lévesque Acct 99887766",
        raw_paths=("C:\\Users\\robwa\\Jean_Tremblay_H3B 4W8.csv",),
    )
    _assert_zero_pii_and_tokens(err_msg)


def test_csv_excel_and_ocr_pdf_zero_pii_egress_and_jurisdiction_preserved(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws_privacy"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)

    # 1. CSV with sole-proprietor filename, PII headers, free-text notes, and meter swap
    csv_path = (
        raw_dir
        / "Jean_Tremblay_Clinique_Dentaire_Bouchard_45_Rue_Principale_HQ-991122.csv"
    )
    csv_lines = [
        "id,Date_Jean_Tremblay,Hydro-Quebec Acct 9988-7766-5544 (kWh),"
        "Meter_ID_Bouchard,Note_Locataire_Gagnon"
    ]
    start = date(2024, 1, 1)
    for d in range(365):
        day = (start + timedelta(days=d)).isoformat()
        mid = "MTR-884421" if d < 180 else "HQ-991122"
        val = 110.0 + (d % 5) if d < 180 else 220.0 + (d % 5)
        csv_lines.append(
            f"ACCT-9988-7766-5544-{d},{day},{val:.1f},{mid},"
            "Jean Tremblay | 1250 boul. René-Lévesque H3B 4W8 | "
            "jean.tremblay@boulangerie.ca | (514) 555-0199"
        )
    csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
    csv_sha_before = _sha256_file(csv_path)

    # 2. Excel workbook with PII-laden filename & sheet names
    xlsx_path = raw_dir / "Les_Immeubles_Gagnon_1250_Rene_Levesque.xlsx"
    wb = openpyxl.Workbook()
    ws0 = wb.active
    assert ws0 is not None
    ws0.title = "Jean Tremblay - H3B 4W8"
    ws0.append(["Clinique Dentaire Bouchard", "9988-7766-5544"])
    ws1 = wb.create_sheet("45 Rue Principale - MTR-884421")
    ws1.append(["Date", "Consommation (kWh)", "Commentaire_Client"])
    for m in range(1, 13):
        ws1.append([f"2024-{m:02d}-01", 1000.0 + m * 15, "Jean Tremblay (514) 555-0199"])
    wb.save(xlsx_path)
    wb.close()
    xlsx_sha_before = _sha256_file(xlsx_path)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> dict[str, Any]:
        async with Client(server) as client:
            ing1_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{csv_path.name}"},
            )
            ing1 = IngestRawDocumentOutput.model_validate(ing1_res.structured_content)

            # Second call hits SHA-256 cache
            ing2_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{csv_path.name}"},
            )
            ing2 = IngestRawDocumentOutput.model_validate(ing2_res.structured_content)

            # Profile CSV (advisory Hydro-Québec jurisdiction hint preserved!)
            prof_csv_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": f"raw/{csv_path.name}"},
            )
            prof_csv = ProfileMeterFileOutput.model_validate(prof_csv_res.structured_content)

            # Profile Excel with PII sheet names
            prof_xlsx_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": f"raw/{xlsx_path.name}"},
            )
            prof_xlsx = ProfileMeterFileOutput.model_validate(prof_xlsx_res.structured_content)

            # Paginate raw CSV directly AND via opaque source rel_path fallback AND cleaned CSV
            pag_raw_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": f"raw/{csv_path.name}", "offset": 0, "limit": 20},
            )
            pag_raw = PaginateMeterRowsOutput.model_validate(pag_raw_res.structured_content)

            assert ing1.manifest_entry is not None
            pag_opaque_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": ing1.manifest_entry.source.rel_path, "offset": 0, "limit": 20},
            )
            pag_opaque = PaginateMeterRowsOutput.model_validate(pag_opaque_res.structured_content)

            assert ing1.cleaned_file_path is not None
            pag_cleaned_res = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": ing1.cleaned_file_path, "offset": 0, "limit": 400},
            )
            pag_cleaned = PaginateMeterRowsOutput.model_validate(
                pag_cleaned_res.structured_content
            )

            return {
                "ing1": ing1,
                "ing2": ing2,
                "prof_csv": prof_csv,
                "prof_xlsx": prof_xlsx,
                "pag_raw": pag_raw,
                "pag_opaque": pag_opaque,
                "pag_cleaned": pag_cleaned,
            }

    out = asyncio.run(_run())
    for key, model in out.items():
        _assert_zero_pii_and_tokens(model.model_dump_json(), extra_forbidden=(str(workspace),))
        assert "pii_token_map" not in model.model_dump_json(), key

    # Verify fresh & cache-hit ingestion invariants
    ing1: IngestRawDocumentOutput = out["ing1"]
    ing2: IngestRawDocumentOutput = out["ing2"]
    assert ing1.status == ToolStatus.OK
    assert ing1.cache_hit is False
    assert ing2.cache_hit is True
    assert ing1.profile is not None
    assert ing1.profile.file_path == ing1.cleaned_file_path
    assert ing1.manifest_entry is not None
    assert ing1.manifest_entry.source.rel_path.startswith("raw/elec_src_")
    assert ing1.profile.pii_redaction is not None
    assert ing1.profile.pii_redaction.token_map_rel_path is None

    # Verify meter swap used non-reversible ordinal slots
    swap_warn = next(
        w for w in ing1.profile.forensic_warnings if w.code == "METER_SWAP_DETECTED"
    )
    assert "meter_slot_1 -> meter_slot_2" in swap_warn.message

    # Verify Hydro-Québec advisory jurisdiction routing STILL triggers from allowlisted token
    prof_csv: ProfileMeterFileOutput = out["prof_csv"]
    assert prof_csv.profile is not None
    assert prof_csv.jurisdiction_hint is not None
    assert prof_csv.jurisdiction_hint.region == "QC"
    assert prof_csv.jurisdiction_hint.source == "utility_header"
    assert "hq_sge_sem" in prof_csv.jurisdiction_hint.suggested_profiles

    # Verify pagination synthesized opaque row IDs and dropped free-text notes
    pag_raw: PaginateMeterRowsOutput = out["pag_raw"]
    assert pag_raw.status == ToolStatus.OK
    assert pag_raw.rows[0].row_id == "row-000001"
    assert pag_raw.rows[0].source_note == ""

    # Verify opaque manifest fallback & cleaned CSV structured forensic notes
    pag_opaque: PaginateMeterRowsOutput = out["pag_opaque"]
    assert pag_opaque.status == ToolStatus.OK
    assert pag_opaque.total_rows == 365
    pag_cleaned: PaginateMeterRowsOutput = out["pag_cleaned"]
    assert any("flags=METER_SWAP_DETECTED" in r.source_note for r in pag_cleaned.rows)

    # Verify /raw/ immutability and ZERO logs/pii_token_map.json created
    assert _sha256_file(csv_path) == csv_sha_before
    assert _sha256_file(xlsx_path) == xlsx_sha_before
    assert not (workspace / "logs" / "pii_token_map.json").exists()

    # Verify cleaned CSV & manifest on disk also contain ZERO PII canaries
    assert ing1.cleaned_file_path is not None
    cleaned_disk = (workspace / ing1.cleaned_file_path).read_text(encoding="utf-8")
    _assert_zero_pii_and_tokens(cleaned_disk)
    manifest_disk = (workspace / "logs" / "ingestion_manifest.json").read_text(encoding="utf-8")
    _assert_zero_pii_and_tokens(manifest_disk)


def test_offline_ocr_scanned_pdf_zero_pii_egress(tmp_path: Path) -> None:
    from modules.ingestion import ingest_raw_document

    workspace = tmp_path / "ws_ocr"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)
    pdf_path = raw_dir / "Jean_Tremblay_Facture_9988-7766-5544.pdf"

    # Create a blank image-only PDF page so Stage 1 triages to Stage 2 offline OCR
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    c.showPage()
    c.save()
    pdf_sha_before = _sha256_file(pdf_path)

    entry, profile = ingest_raw_document(
        pdf_path,
        workspace_dir=workspace,
        min_required_days=30,
        ocr_engine=_AdversarialOcrEngine(),
    )
    assert _sha256_file(pdf_path) == pdf_sha_before
    assert not (workspace / "logs" / "pii_token_map.json").exists()
    _assert_zero_pii_and_tokens(entry.model_dump_json(), extra_forbidden=(str(workspace),))
    _assert_zero_pii_and_tokens(profile.model_dump_json(), extra_forbidden=(str(workspace),))
    assert profile.total_intervals == 3
    assert profile.file_path == entry.cleaned.rel_path


def test_malformed_error_messages_never_leak_pii_canaries(tmp_path: Path) -> None:
    workspace = tmp_path / "ws_errors"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)

    # 1. Unmapped PII column headers
    bad_headers_csv = raw_dir / "Jean_Tremblay_bad_headers.csv"
    bad_headers_csv.write_text(
        "Client_Jean_Tremblay_9988-7766-5544,Adresse_45_Rue_Principale\n1,2\n",
        encoding="utf-8",
    )

    # 2. Unparseable PII inside timestamp cell
    bad_ts_csv = raw_dir / "Clinique_Dentaire_Bouchard_bad_ts.csv"
    bad_ts_csv.write_text(
        "date,kwh\nJean Tremblay 45 Rue Principale H3B 4W8,100\n2024-01-02,110\n",
        encoding="utf-8",
    )

    # 3. Unparseable PII inside unit cell
    bad_unit_csv = raw_dir / "Les_Immeubles_Gagnon_bad_unit.csv"
    bad_unit_csv.write_text(
        "date,value,unit\n2024-01-01,100,Jean Tremblay 9988-7766-5544\n"
        "2024-01-02,110,kWh\n",
        encoding="utf-8",
    )

    # 4. Missing sheet in Excel workbook with PII sheet names
    bad_xlsx = raw_dir / "Jean_Tremblay_sheets.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Clinique Bouchard H3B 4W8"
    ws.append(["Date", "kWh"])
    ws.append(["2024-01-01", 100])
    wb.save(bad_xlsx)
    wb.close()

    # 5. Malformed Green Button XML with PII in numeric field
    bad_xml = raw_dir / "Jean_Tremblay_espi.xml"
    bad_xml.write_text(
        '<?xml version="1.0"?><feed><entry><content><ReadingType>'
        "<uom>Jean Tremblay 9988-7766-5544</uom></ReadingType></content></entry></feed>",
        encoding="utf-8",
    )

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> list[str]:
        error_payloads: list[str] = []
        async with Client(server) as client:
            for call_name, args in (
                ("profile_meter_file", {"file_path": f"raw/{bad_headers_csv.name}"}),
                ("profile_meter_file", {"file_path": f"raw/{bad_ts_csv.name}"}),
                ("profile_meter_file", {"file_path": f"raw/{bad_unit_csv.name}"}),
                (
                    "profile_meter_file",
                    {
                        "file_path": f"raw/{bad_xlsx.name}",
                        "column_hints": {"sheet_name": "Missing - Jean Tremblay H3B 4W8"},
                    },
                ),
                ("profile_meter_file", {"file_path": f"raw/{bad_xml.name}"}),
                (
                    "ingest_raw_document",
                    {"file_path": "raw/Jean_Tremblay_missing_9988-7766-5544.csv"},
                ),
                (
                    "paginate_meter_rows",
                    {"file_path": "../Jean_Tremblay_45_Rue_Principale_H3B_4W8.csv"},
                ),
            ):
                res = await client.call_tool(call_name, args)
                payload = json.dumps(res.structured_content)
                assert res.structured_content["status"] in ("error", "validation_error"), (
                    call_name,
                    args,
                    payload,
                )
                error_payloads.append(payload)
        return error_payloads

    payloads = asyncio.run(_run())
    for p in payloads:
        _assert_zero_pii_and_tokens(p, extra_forbidden=(str(workspace),))
    assert not (workspace / "logs" / "pii_token_map.json").exists()


def test_compare_and_open_review_board_zero_pii_and_fail_closed_guard(tmp_path: Path) -> None:
    workspace = tmp_path / "ws_board"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)

    pre_csv = raw_dir / "Jean_Tremblay_Pre_9988-7766-5544.csv"
    post_csv = raw_dir / "Jean_Tremblay_Post_9988-7766-5544.csv"

    def _write_year(path: Path, year: int, offset: float) -> WeatherSeries:
        lines = ["date,kwh,note_client"]
        w_pts: list[WeatherPoint] = []
        start_d = date(year, 1, 1)
        for d in range(365):
            cur = start_d + timedelta(days=d)
            temp_c = round(10.0 - 14.0 * ((d % 180) / 180.0 - 0.5), 2)
            kwh = round(250.0 + 4.5 * max(0.0, 18.0 - temp_c) - offset + (d % 5) * 1.1, 3)
            lines.append(
                f"{cur.isoformat()},{kwh},"
                "Jean Tremblay | 1250 boul. René-Lévesque H3B 4W8 | (514) 555-0199"
            )
            w_pts.append(
                WeatherPoint(
                    timestamp=datetime(cur.year, cur.month, cur.day, tzinfo=UTC),
                    temperature_c=temp_c,
                )
            )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return WeatherSeries(
            weather_series_id=f"w-{year}",
            granularity=Granularity.DAILY,
            station=WeatherStationMetadata(
                provider="eccc_geomet",
                station_id="7025250",
                station_name="MONTREAL INTL A",
                latitude=45.47,
                longitude=-73.74,
                distance_km=4.2,
                source_tier="ground_station",
                attribution="ECCC MSC GeoMet",
            ),
            start_date=date(year, 1, 1),
            end_date=date(year, 12, 31),
            timezone="America/Montreal",
            station_id="7025250",
            station_name="MONTREAL INTL A",
            latitude=45.47,
            longitude=-73.74,
            distance_km=4.2,
            coverage_pct=100.0,
            source_tier="ground_station",
            points=tuple(w_pts),
            missing_temperature_count=0,
            missing_temperature_pct=0.0,
        )

    pre_w = _write_year(pre_csv, 2023, 0.0)
    post_w = _write_year(post_csv, 2024, 30.0)
    pre_sha = _sha256_file(pre_csv)
    post_sha = _sha256_file(post_csv)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> dict[str, Any]:
        async with Client(server) as client:
            cmp_res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {"file_path": f"raw/{pre_csv.name}"},
                    "post_profile_input": {"file_path": f"raw/{post_csv.name}"},
                    "pre_weather_series": json.loads(pre_w.model_dump_json()),
                    "post_weather_series": json.loads(post_w.model_dump_json()),
                    "site_id": "SITE-MTL-01",
                },
            )
            cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_res.structured_content)
            assert cmp_out.status == ToolStatus.OK

            board_res = await client.call_tool(
                "open_review_board",
                {"comparison_output": json.loads(cmp_out.model_dump_json())},
            )
            assert not board_res.is_error
            board_json = json.dumps(board_res.structured_content)
            board_text = "\n".join(
                getattr(c, "text", "") for c in board_res.content if getattr(c, "text", None)
            )

            # Negative check: adversarial profile carrying an email MUST fail closed
            poison_pts = tuple(
                MeterPoint(
                    timestamp=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i),
                    value=100.0 + i,
                )
                for i in range(60)
            )
            poisoned_prof = MeterProfile(
                file_path="raw/elec_src_deadbeef.csv",
                detected_columns=("timestamp_start", "value"),
                mapped_timestamp_column="timestamp_start",
                mapped_value_column="value",
                detected_unit=EnergyUnit.KWH,
                granularity=Granularity.DAILY,
                date_start=date(2024, 1, 1),
                date_end=date(2024, 2, 29),
                total_intervals=60,
                missing_interval_count=0,
                sufficiency=DataSufficiencyReport(
                    status=DataSufficiencyStatus.FAIL,
                    passed=False,
                    min_required_days=365,
                    observed_days=60,
                    missing_interval_count=0,
                    missing_interval_pct=0.0,
                    reasons=("Contact jean.tremblay@boulangerie.ca for missing bills.",),
                ),
                normalized_series=MeterSeries(
                    series_id="series-poison",
                    site_id="SITE-POISON",
                    fuel_type=FuelType.ELECTRICITY,
                    granularity=Granularity.DAILY,
                    unit=EnergyUnit.KWH,
                    source_timezone="UTC",
                    points=poison_pts,
                ),
            )
            exp_res = await client.call_tool(
                "build_exploratory_trend",
                {
                    "payload_id": "exp-poison",
                    "site_id": "SITE-POISON",
                    "meter_profile": json.loads(poisoned_prof.model_dump_json()),
                },
            )
            blocked_board_res = await client.call_tool(
                "open_review_board",
                {"exploratory_trend": exp_res.structured_content},
            )

            return {
                "cmp_json": cmp_out.model_dump_json(),
                "board_json": board_json,
                "board_text": board_text,
                "blocked_is_error": blocked_board_res.is_error,
                "blocked_text": "\n".join(
                    getattr(c, "text", "")
                    for c in blocked_board_res.content
                    if getattr(c, "text", None)
                ),
            }

    out = asyncio.run(_run())
    _assert_zero_pii_and_tokens(out["cmp_json"], extra_forbidden=(str(workspace),))
    _assert_zero_pii_and_tokens(out["board_json"], extra_forbidden=(str(workspace),))
    _assert_zero_pii_and_tokens(out["board_text"], extra_forbidden=(str(workspace),))
    assert len(out["board_json"].encode("utf-8")) < MAX_INITIAL_PAYLOAD_BYTES

    # Fail-closed egress guard blocked the poisoned ReviewBoardPayload
    assert out["blocked_is_error"] is True
    assert "Privacy egress guard blocked" in out["blocked_text"]
    assert "jean.tremblay@boulangerie.ca" not in out["blocked_text"]

    # /raw/ untouched & zero token map
    assert _sha256_file(pre_csv) == pre_sha
    assert _sha256_file(post_csv) == post_sha
    assert not (workspace / "logs" / "pii_token_map.json").exists()


def test_red_team_regression_guards_cover_all_six_egress_vectors(tmp_path: Path) -> None:
    """Regression suite covering all 6 black-box red-team findings."""
    # 1a & 1b: JSON-escaped Windows host path + phone followed by '.' / '.csv'
    escaped_json = json.dumps({"file_path": r"C:\Users\robwa\Desktop\Jean_Tremblay.csv"})
    assert scan_egress_for_violations(escaped_json) != ()
    assert scan_egress_for_violations(json.dumps({"file_path": "raw/418-555-0147.csv"})) != ()
    assert scan_egress_for_violations("Contact 418-555-0147.") != ()

    workspace = tmp_path / "ws_rt"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True)

    # 2: Banner/PII text inside Date column in paginate_meter_rows
    banner_csv = raw_dir / "banner_dates.csv"
    banner_csv.write_text(
        "date,kwh\n"
        "Client: Jean Tremblay (Les Immeubles Gagnon),0\n"
        "2024-01-01,120.5\n",
        encoding="utf-8",
    )
    # Valid CSV for column_hints error test
    clean_csv = raw_dir / "clean_year.csv"
    clean_csv.write_text(
        "date,kwh\n"
        + "\n".join(f"2024-{(m):02d}-01,{1000 + m * 10}" for m in range(1, 13))
        + "\n",
        encoding="utf-8",
    )

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> dict[str, Any]:
        async with Client(server) as client:
            # 2: Paginate CSV with PII banner row under Date column
            pag = await client.call_tool(
                "paginate_meter_rows",
                {"file_path": "raw/banner_dates.csv", "offset": 0, "limit": 10},
            )
            pag_out = PaginateMeterRowsOutput.model_validate(pag.structured_content)

            # 3: Unsanitized path error envelopes across tools
            missing_pii = "raw/Jean_Tremblay_DoesNotExist_9988-7766-5544.csv"
            traversal_pii = "../outside/Jean_Tremblay_Secret_9988-7766-5544.csv"
            err_payloads: list[str] = []
            for tool_name, args in (
                ("fetch_tmy_weather", {"tmy_file_path": missing_pii}),
                ("fetch_tmy_weather", {"tmy_file_path": traversal_pii}),
                ("evaluate_fit", {"baseline_model_id": "m1", "baseline_model_path": missing_pii}),
                ("verify_audit_bundle", {"bundle_path": missing_pii}),
                ("verify_audit_bundle", {"bundle_path": traversal_pii}),
                (
                    "export_review_artifact",
                    {
                        "artifact_id": "a1",
                        "site_id": "SITE-1",
                        "artifact_format": "ZIP",
                        "raw_input_paths": [missing_pii],
                    },
                ),
            ):
                r = await client.call_tool(tool_name, args)
                err_payloads.append(json.dumps(r.structured_content))

            # 5: Poisoned site_id rejected/sanitized across compare & build_exploratory_trend
            cmp_bad_site = await client.call_tool(
                "compare_retrofit_periods",
                {"site_id": "jean.tremblay@boulangerie.ca"},
            )
            cmp_bad_spaces = await client.call_tool(
                "compare_retrofit_periods",
                {"site_id": "Jean Tremblay"},
            )
            cmp_bad_meter = await client.call_tool(
                "compare_retrofit_periods",
                {"site_id": "meter-HQ-991122"},
            )
            del_bad_flag = await client.call_tool(
                "delete_pre_audit_flag",
                {"flag_id": "Jean_Tremblay_9988-7766-5544"},
            )

            # 6: Invalid column_hints values never echo raw PII
            hint_err_1 = await client.call_tool(
                "profile_meter_file",
                {
                    "file_path": "raw/clean_year.csv",
                    "column_hints": {"target_unit": "Jean_Tremblay_9988-7766-5544"},
                },
            )
            hint_err_2 = await client.call_tool(
                "profile_meter_file",
                {
                    "file_path": "raw/clean_year.csv",
                    "column_hints": {"dayfirst": "Jean Tremblay"},
                },
            )
            hint_err_3 = await client.call_tool(
                "profile_meter_file",
                {
                    "file_path": "raw/clean_year.csv",
                    "column_hints": {"hhv_kwh_per_m3": "Jean Tremblay"},
                },
            )

            return {
                "pag_out": pag_out,
                "err_payloads": err_payloads,
                "cmp_bad_site": json.dumps(cmp_bad_site.structured_content),
                "cmp_bad_spaces": json.dumps(cmp_bad_spaces.structured_content),
                "cmp_bad_meter": json.dumps(cmp_bad_meter.structured_content),
                "del_bad_flag": json.dumps(del_bad_flag.structured_content),
                "hint_errs": [
                    json.dumps(hint_err_1.structured_content),
                    json.dumps(hint_err_2.structured_content),
                    json.dumps(hint_err_3.structured_content),
                ],
            }

    res = asyncio.run(_run())
    pag_out: PaginateMeterRowsOutput = res["pag_out"]
    assert pag_out.status == ToolStatus.OK
    assert {r.period_start for r in pag_out.rows} == {"2024-01-01", "row-000001"}
    _assert_zero_pii_and_tokens(pag_out.model_dump_json(), extra_forbidden=(str(workspace),))

    all_errs = (
        *res["err_payloads"],
        res["cmp_bad_site"],
        res["cmp_bad_spaces"],
        res["cmp_bad_meter"],
        res["del_bad_flag"],
        *res["hint_errs"],
    )
    for payload in all_errs:
        _assert_zero_pii_and_tokens(payload, extra_forbidden=(str(workspace),))

