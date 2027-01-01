"""Gate 2.8.1 tests: offline RapidOCR, 5-signal PDF triage, bilingual FR/EN, and raw cache."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from contracts import (
    EnergyUnit,
    FuelType,
    Granularity,
    IngestRawDocumentInput,
    ToolStatus,
)
from modules.ingestion import (
    CLEANED_CSV_COLUMNS,
    DEFAULT_OCR_MANIFEST_PATH,
    INGESTION_MANIFEST_REL_PATH,
    OCR_MODEL_DIR_ENV_VAR,
    OcrPageOutput,
    OcrTextBox,
    OfflineOcrModelError,
    OfflineRapidOcrEngine,
    extract_utility_bill_pdf,
    ingest_raw_document,
    ingest_raw_document_tool,
    parse_bilingual_number,
    profile_meter_file,
    render_pdf_pages_for_ocr,
    triage_pdf_page_text,
    verify_ocr_model_bundle,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_image_only_pdf_from_born_digital(
    src_pdf: Path,
    dst_pdf: Path,
    *,
    dpi: int = 250,
    hidden_text_layer: str | None = None,
) -> Path:
    """Rasterize `src_pdf` to PNG via pypdfium2 and embed as an image-only or garbled PDF."""
    images = render_pdf_pages_for_ocr(src_pdf, [1], dpi=dpi)
    img_path = dst_pdf.with_suffix(".png")
    images[1].save(img_path)

    c = canvas.Canvas(str(dst_pdf), pagesize=letter)
    page_w, page_h = letter
    if hidden_text_layer is not None:
        # Simulate legacy copier invisible text layer behind scanned image
        t = c.beginText(40, page_h - 40)
        t.setTextRenderMode(3)  # invisible
        t.setFont("Helvetica", 9)
        for line in hidden_text_layer.splitlines():
            t.textLine(line)
        c.drawText(t)
    c.drawImage(str(img_path), 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()
    img_path.unlink(missing_ok=True)
    return dst_pdf


def _build_french_hydro_quebec_source_pdf(path: Path) -> Path:
    """Build a crisp bilingual French Hydro-Québec utility bill PDF for rasterization."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFillColorRGB(1, 1, 1)
    c.rect(0, 0, letter[0], letter[1], fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(54, 735, "Fournisseur: Hydro-Québec")
    c.setFont("Helvetica", 12)
    c.drawString(54, 710, "Client: Les Immeubles Tremblay Ltée")
    c.drawString(54, 690, "Numéro de compte: 100234567")
    c.drawString(54, 670, "Adresse: 1250 boul. René-Lévesque, Montréal, QC H3B 4W8")

    c.setFont("Helvetica-Bold", 12)
    c.drawString(54, 635, "Historique de consommation")
    c.setFont("Helvetica", 12)
    c.drawString(54, 610, "15 janv. 2025 au 14 févr. 2025   1 399,50 kWh   Coût: 185,40 $")
    c.drawString(54, 585, "15 févr. 2025 au 16 mars 2025   1 245,80 kWh   Coût: 168,20 $")
    c.drawString(54, 560, "16 mars 2025 au 15 avr. 2025    1 110,25 kWh   Coût: 151,10 $")
    c.showPage()
    c.save()
    return path


class _SpyOcrEngine:
    """Counting test double for OcrPageEngine verifying call counts & low-confidence flags."""

    def __init__(self, boxes: tuple[OcrTextBox, ...] = (), *, name: str = "spy_ocr") -> None:
        self._boxes = boxes
        self._name = name
        self.call_count = 0

    @property
    def engine_name(self) -> str:
        return self._name

    @property
    def model_bundle_sha256(self) -> str:
        return "a" * 64

    def ocr_image(self, image: Any) -> OcrPageOutput:
        self.call_count += 1
        confs = [b.confidence for b in self._boxes]
        return OcrPageOutput(
            boxes=self._boxes,
            engine_name=self._name,
            model_bundle_sha256=self.model_bundle_sha256,
            mean_confidence=(sum(confs) / len(confs)) if confs else None,
            min_confidence=min(confs) if confs else None,
            offline_verified=True,
        )


def test_bilingual_number_parsing_and_french_csv(tmp_path: Path) -> None:
    assert parse_bilingual_number("1 399,50") == pytest.approx(1399.50)
    assert parse_bilingual_number("1\u00a0399,50") == pytest.approx(1399.50)
    assert parse_bilingual_number("75\u202f000") == pytest.approx(75000.0)
    assert parse_bilingual_number("1 245,80 $") == pytest.approx(1245.80)
    assert parse_bilingual_number("1,245.80") == pytest.approx(1245.80)
    assert parse_bilingual_number("12,345", prefer_french=True) == pytest.approx(12.345)
    assert parse_bilingual_number("12,345", prefer_french=False) == pytest.approx(12345.0)

    csv_path = tmp_path / "energir_fr.csv"
    csv_path.write_text(
        "Début;Fin;Consommation (m³)\n"
        "1er janv. 2025;1er févr. 2025;1 399,50\n"
        "1er févr. 2025;1er mars 2025;1 245,80\n"
        "1er mars 2025;1er avr. 2025;980,25\n"
        "1er avr. 2025;1er mai 2025;750,00\n",
        encoding="utf-8",
    )
    profile = profile_meter_file(csv_path, region_code="CA-QC", min_required_days=60)
    assert profile.granularity == Granularity.MONTHLY
    assert profile.detected_unit == EnergyUnit.M3
    assert profile.normalized_series is not None
    assert profile.normalized_series.fuel_type == FuelType.NATURAL_GAS
    assert len(profile.normalized_series.points) == 4
    # Converted from m³ to kWh using CA-QC HHV (38.0 / 3.6)
    expected_first = 1399.50 * (38.0 / 3.6)
    assert profile.normalized_series.points[0].value == pytest.approx(expected_first, rel=1e-4)


def test_five_signal_pdf_triage_classifier() -> None:
    # 1. Clean born-digital bilingual bill
    clean_text = (
        "Fournisseur: Hydro-Québec\n"
        "Période de facturation: 15 janv. 2025 au 14 févr. 2025 (30 jours)\n"
        "Consommation totale: 1 399,50 kWh\n"
        "Coût total: 185,40 $\n"
        "Puissance maximale: 24,5 kW\n"
        "Relevé précédent: 10000 | Relevé actuel: 11399,50"
    )
    rec_clean = triage_pdf_page_text(clean_text, page_number=1)
    assert rec_clean.classification == "born_digital"
    assert rec_clean.diacritic_integrity_ok is True
    assert rec_clean.cid_garbage_ratio == 0.0

    # 2. Scanned image-only (low chars or high image coverage + sparse text)
    rec_scanned = triage_pdf_page_text("Page 1", page_number=1, image_area_coverage=0.95)
    assert rec_scanned.classification == "scanned_image_only"

    rec_img_sparse = triage_pdf_page_text(
        "Hydro-Quebec Statement Page 1 of 2 - Scan Header",
        page_number=1,
        image_area_coverage=0.82,
    )
    assert rec_img_sparse.classification == "scanned_image_only"

    # 3. Garbled CID / replacement chars (> 2%)
    cid_text = (
        "Hydro Utility Bill (cid:42) (cid:43) (cid:19) (cid:88) "
        "Service Period 2025-01-01 to 2025-02-01 Usage 1200 kWh Cost $150.00"
    )
    rec_cid = triage_pdf_page_text(cid_text, page_number=1)
    assert rec_cid.classification == "garbled_text_layer"
    assert rec_cid.cid_garbage_ratio > 0.02

    # 4. Garbled mojibake & broken French stems
    mojibake_text = (
        "Hydro-QuÃ©bec PÃ©riode de facturation 15 janv. 2025 au 14 fÃ©vr. 2025 "
        "Consommation 75 000 mÂ³ CoÃ»t 1 245,80 $"
    )
    rec_moj = triage_pdf_page_text(mojibake_text, page_number=1)
    assert rec_moj.classification == "garbled_text_layer"
    assert rec_moj.diacritic_integrity_ok is False

    broken_fr = (
        "Facture ?nergir Qu?bec P?riode du 15 janv. 2025 au 14 f?vr. 2025 "
        "Consommation 1200 m3 Co?t 200 $"
    )
    rec_bfr = triage_pdf_page_text(broken_fr, page_number=1)
    assert rec_bfr.classification == "garbled_text_layer"
    assert rec_bfr.diacritic_integrity_ok is False

    # 5. Garbled OCR numerals (< 95% numeric parse rate with >= 5 candidates)
    bad_nums = (
        "Service Period 2025-01-01 to 2025-02-01\n"
        "Usage: 1O24 kWh | Demand: 2O.5 kW | Cost: l,250.00 | "
        "Tier1: 45.6.7 | Tier2: 1200 | Total: 2500"
    )
    rec_nums = triage_pdf_page_text(bad_nums, page_number=1)
    assert rec_nums.classification == "garbled_text_layer"
    assert rec_nums.numeric_parse_rate is not None
    assert rec_nums.numeric_parse_rate < 0.95

    # 6. Dense high-entropy gibberish (no dates, no units/currency, entropy > 5.3)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!@#%^&*()_+=~<>?/|;:'"
    gibberish = "".join(alphabet[(i * 7 + 3) % len(alphabet)] for i in range(240))
    rec_gib = triage_pdf_page_text(gibberish, page_number=1)
    assert rec_gib.classification == "garbled_text_layer"


def test_born_digital_pdf_runs_zero_ocr_calls(tmp_path: Path) -> None:
    pdf_path = tmp_path / "born_digital.pdf"
    doc = SimpleDocTemplate(str(pdf_path), pagesize=letter)
    styles = getSampleStyleSheet()
    tbl = Table(
        [
            ["Service Start", "Service End", "Usage (kWh)"],
            ["2025-01-01", "2025-02-01", "1250"],
            ["2025-02-01", "2025-03-01", "1180"],
        ]
    )
    tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    doc.build([Paragraph("Provider: Ontario Power", styles["Heading2"]), Spacer(1, 8), tbl])

    spy = _SpyOcrEngine()
    result = extract_utility_bill_pdf(pdf_path, ocr_engine=spy)
    assert spy.call_count == 0
    assert result.source_method == "pdfplumber"
    assert result.triage_summary is not None
    assert result.triage_summary.pages[0].classification == "born_digital"
    assert result.triage_summary.ocr_engine is None
    assert len(result.rows) == 2


def test_real_offline_rapidocr_scanned_and_garbled_french_pdf_sockets_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real offline RapidOCR on scanned + garbled Hydro-Québec PDF with sockets blocked."""
    src_pdf = _build_french_hydro_quebec_source_pdf(tmp_path / "source_hq.pdf")
    scanned_pdf = _make_image_only_pdf_from_born_digital(
        src_pdf,
        tmp_path / "HydroQC_123_Rue_Peel_Acme_Inc_Acct98765.pdf",
    )
    garbled_pdf = _make_image_only_pdf_from_born_digital(
        src_pdf,
        tmp_path / "copier_garbled_hq.pdf",
        hidden_text_layer=(
            "Hydro-QuÃ©bec (cid:42) (cid:43) P?riode du 15 janv. 2O25 au 14 f?vr. 2O25 "
            "Consommation 1O24,5O kWh CoÃ»t l,245,80 $"
        ),
    )

    # Hard-block ALL outbound network sockets to prove 100% offline CPU execution
    def _blocked_socket(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("NETWORK_BLOCKED_IN_OFFLINE_OCR_TEST")

    monkeypatch.setattr(socket, "socket", _blocked_socket)

    # 1. Verify model bundle SHA-256 passes offline
    bundle = verify_ocr_model_bundle()
    assert bundle.offline_verified is True
    assert len(bundle.bundle_sha256) == 64

    # 2. Scanned image-only French PDF via real OfflineRapidOcrEngine
    scanned_res = extract_utility_bill_pdf(scanned_pdf)
    assert scanned_res.source_method == "rapidocr_offline"
    assert scanned_res.triage_summary is not None
    assert scanned_res.triage_summary.offline_verified is True
    assert scanned_res.triage_summary.ocr_model_bundle_sha256 == bundle.bundle_sha256
    assert scanned_res.triage_summary.pages[0].classification == "scanned_image_only"
    assert len(scanned_res.rows) == 3
    extracted_vals = sorted(r.usage_value for r in scanned_res.rows if r.usage_value is not None)
    assert extracted_vals == pytest.approx([1110.25, 1245.80, 1399.50], rel=1e-3)
    assert scanned_res.provider_name is not None
    assert "Hydro-Québec" in scanned_res.provider_name
    # Account number must be tokenized, never raw
    assert "100234567" not in scanned_res.model_dump_json()

    # 3. Legacy-copier garbled text-layer PDF -> embedded layer discarded, clean OCR recovered
    garbled_res = extract_utility_bill_pdf(garbled_pdf)
    assert garbled_res.source_method == "rapidocr_offline"
    assert garbled_res.triage_summary is not None
    assert garbled_res.triage_summary.pages[0].classification == "garbled_text_layer"
    assert len(garbled_res.rows) == 3
    garbled_vals = sorted(r.usage_value for r in garbled_res.rows if r.usage_value is not None)
    assert garbled_vals == pytest.approx([1110.25, 1245.80, 1399.50], rel=1e-3)


def test_corrupt_or_missing_ocr_models_fail_closed_without_downloading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _blocked_socket(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("NETWORK_BLOCKED")

    monkeypatch.setattr(socket, "socket", _blocked_socket)

    # 1. Missing model directory via env var -> OfflineOcrModelError
    missing_dir = tmp_path / "does_not_exist"
    monkeypatch.setenv(OCR_MODEL_DIR_ENV_VAR, str(missing_dir))
    with pytest.raises(OfflineOcrModelError, match="does not exist"):
        verify_ocr_model_bundle()

    # 2. Tampered model file (wrong bytes / SHA-256) -> OfflineOcrModelError
    fake_models_dir = tmp_path / "fake_models"
    (fake_models_dir / "models").mkdir(parents=True)
    manifest = json.loads(DEFAULT_OCR_MANIFEST_PATH.read_text(encoding="utf-8"))
    for entry in manifest["models"].values():
        (fake_models_dir / entry["relative_path"]).write_bytes(b"corrupt_onnx_bytes")

    monkeypatch.setenv(OCR_MODEL_DIR_ENV_VAR, str(fake_models_dir))
    with pytest.raises(OfflineOcrModelError, match="(size mismatch|SHA-256 verification failed)"):
        OfflineRapidOcrEngine()

    # 3. Tampered bundle_sha256 in custom manifest -> OfflineOcrModelError
    monkeypatch.delenv(OCR_MODEL_DIR_ENV_VAR, raising=False)
    bad_manifest_path = tmp_path / "bad_manifest.json"
    bad_manifest = dict(manifest)
    bad_manifest["bundle_sha256"] = "0" * 64
    bad_manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(OfflineOcrModelError, match="bundle_sha256 mismatch"):
        verify_ocr_model_bundle(manifest_path=bad_manifest_path)


def test_low_ocr_confidence_flags_needs_human_review(tmp_path: Path) -> None:
    src_pdf = _build_french_hydro_quebec_source_pdf(tmp_path / "src_low.pdf")
    scanned_pdf = _make_image_only_pdf_from_born_digital(src_pdf, tmp_path / "low_conf.pdf")

    low_boxes = (
        OcrTextBox(
            polygon=((10.0, 100.0), (500.0, 100.0), (500.0, 120.0), (10.0, 120.0)),
            text="15 janv. 2025 au 14 févr. 2025  1 399,50 kWh",
            confidence=0.72,  # < 0.85 threshold
        ),
        OcrTextBox(
            polygon=((10.0, 150.0), (500.0, 150.0), (500.0, 170.0), (10.0, 170.0)),
            text="15 févr. 2025 au 16 mars 2025  1 245,80 kWh",
            confidence=0.96,
        ),
    )
    spy = _SpyOcrEngine(low_boxes)
    res = extract_utility_bill_pdf(scanned_pdf, ocr_engine=spy)
    assert res.needs_human_review is True
    jan_row = next(r for r in res.rows if r.service_start and "janv" in r.service_start)
    feb_row = next(r for r in res.rows if r.service_start and "févr" in r.service_start)
    assert jan_row.needs_human_review is True
    assert jan_row.min_ocr_confidence == pytest.approx(0.72)
    assert feb_row.needs_human_review is False

    profile = profile_meter_file(scanned_pdf, ocr_engine=spy)
    assert any(w.code == "LOW_OCR_CONFIDENCE" for w in profile.forensic_warnings)


def test_immutable_raw_opaque_cleaned_and_sha256_cache_hit_across_tools(tmp_path: Path) -> None:
    """Confirm /raw/ immutability, opaque /cleaned/ names, and ocr_calls == 1 across calls."""
    ws = tmp_path / "workspace"
    raw_dir = ws / "raw"
    raw_dir.mkdir(parents=True)

    src_pdf = _build_french_hydro_quebec_source_pdf(tmp_path / "src_cache.pdf")
    raw_pdf = raw_dir / "HydroQC_123_Rue_Peel_Acme_Inc_Acct98765.pdf"
    _make_image_only_pdf_from_born_digital(src_pdf, raw_pdf)
    raw_sha_before = _sha256(raw_pdf)

    ocr_boxes = (
        OcrTextBox(
            polygon=((10.0, 60.0), (400.0, 60.0), (400.0, 80.0), (10.0, 80.0)),
            text="Fournisseur: Hydro-Québec",
            confidence=0.99,
        ),
        OcrTextBox(
            polygon=((10.0, 110.0), (500.0, 110.0), (500.0, 130.0), (10.0, 130.0)),
            text="15 janv. 2025 au 14 févr. 2025  1 399,50 kWh",
            confidence=0.97,
        ),
        OcrTextBox(
            polygon=((10.0, 150.0), (500.0, 150.0), (500.0, 170.0), (10.0, 170.0)),
            text="15 févr. 2025 au 16 mars 2025  1 245,80 kWh",
            confidence=0.96,
        ),
    )
    spy = _SpyOcrEngine(ocr_boxes)

    # 1. First call via ingest_raw_document_tool -> cache_hit=False, OCR runs ONCE
    tool_out1 = ingest_raw_document_tool(
        IngestRawDocumentInput(file_path=str(raw_pdf)),
        workspace_dir=ws,
        ocr_engine=spy,
    )
    assert tool_out1.status == ToolStatus.OK
    assert tool_out1.cache_hit is False
    assert spy.call_count == 1
    assert tool_out1.cleaned_file_path is not None
    assert tool_out1.opaque_handle is not None
    assert tool_out1.source_sha256 == raw_sha_before
    assert tool_out1.manifest_rel_path == INGESTION_MANIFEST_REL_PATH

    # Raw file strictly untouched
    assert raw_pdf.exists()
    assert _sha256(raw_pdf) == raw_sha_before

    # Opaque /cleaned/ filename has ZERO raw filename tokens or client PII
    cleaned_rel = tool_out1.cleaned_file_path
    assert cleaned_rel.startswith("cleaned/elec_src_")
    assert cleaned_rel.endswith(".csv")
    for raw_tok in ("HydroQC", "Peel", "Acme", "98765"):
        assert raw_tok.lower() not in cleaned_rel.lower()
    # Serialized MCP tool output has ZERO client PII (addresses, names, account numbers)
    for forbidden_pii in ("Peel", "Acme", "98765"):
        assert forbidden_pii.lower() not in tool_out1.model_dump_json().lower()

    cleaned_path = ws / cleaned_rel
    assert cleaned_path.is_file()
    header_line = cleaned_path.read_text(encoding="utf-8").splitlines()[0]
    assert tuple(header_line.split(",")) == CLEANED_CSV_COLUMNS

    # Manifest persisted atomically
    manifest_path = ws / INGESTION_MANIFEST_REL_PATH
    assert manifest_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600

    # 2. Second call via profile_meter_file(..., workspace_dir=ws) -> CACHE HIT, OCR still == 1!
    prof2 = profile_meter_file(raw_pdf, workspace_dir=ws, ocr_engine=spy)
    assert spy.call_count == 1
    assert prof2.ingestion_provenance is not None
    assert prof2.ingestion_provenance.cache_hit is True
    assert prof2.pdf_triage is not None
    assert prof2.normalized_series is not None
    assert [p.value for p in prof2.normalized_series.points] == pytest.approx([1399.50, 1245.80])

    # 3. Third call via ingest_raw_document(..., force_reingest=False) -> CACHE HIT, OCR still == 1!
    entry3, _ = ingest_raw_document(raw_pdf, workspace_dir=ws, ocr_engine=spy)
    assert spy.call_count == 1
    assert entry3.cache_hit is True
    assert entry3.cleaned.rel_path == cleaned_rel

    # 4. Calling with force_reingest=True -> re-runs OCR and creates a NEW cleaned snapshot!
    entry4, _ = ingest_raw_document(raw_pdf, workspace_dir=ws, ocr_engine=spy, force_reingest=True)
    assert spy.call_count == 2
    assert entry4.cache_hit is False
    assert entry4.cleaned.rel_path != cleaned_rel
    assert cleaned_path.exists()
    assert (ws / entry4.cleaned.rel_path).exists()

    # 5. Tampering with /cleaned/ file invalidates cache cleanly
    tampered_path = ws / entry4.cleaned.rel_path
    shutil.copyfile(cleaned_path, tampered_path)
    tampered_path.write_text(tampered_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    entry5, _ = ingest_raw_document(raw_pdf, workspace_dir=ws, ocr_engine=spy)
    assert spy.call_count == 3
    assert entry5.cache_hit is False
