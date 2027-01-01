"""Gate 2.8.1 (v2.8.1) evaluation: Eval 14 (Sovereign Local Raw-to-Structured Ingestion).

Validates all Gate 2.8.1 acceptance criteria end-to-end strictly offline:

1. **Born-Digital PDF Fast Path**:
   - Clean born-digital PDF classifies as ``born_digital`` with ``0`` OCR calls.
2. **Offline Local CPU RapidOCR (Bilingual FR/EN, 250 DPI, Zero Outbound Network)**:
   - Scanned image-only Hydro-Québec (electricity, kWh) and Énergir (natural gas, m³)
     French PDFs rasterized at ``250 DPI`` run through real offline ``RapidOCR`` with
     ``socket.socket`` hard-blocked (``0`` outbound socket calls), preserving French
     diacritics and formatting (``Hydro-Québec``, ``Énergir``, ``févr.``, ``août``,
     ``déc.``, ``m³``, ``1 399,50 kWh``).
   - Legacy-copier garbled text-layer PDF (``(cid:XX)`` / ``Ã©`` / ``1O24``) classifies
     as ``garbled_text_layer``, discards the embedded text layer, and recovers clean
     numeric rows via offline ``RapidOCR``.
3. **Fail-Closed Model Integrity**:
   - Corrupt model file SHA-256 and corrupt ``bundle_sha256`` fail closed with
     ``OfflineOcrModelError`` and ``0`` outbound network downloads.
4. **Live MCP Shared SHA-256 Deduplication Cache & Immutable ``/raw/``**:
   - Calling live MCP ``ingest_raw_document`` followed by ``profile_meter_file`` (and a
     second ``ingest_raw_document``) on the same scanned PDF executes real offline
     ``RapidOCR`` exactly once (``ocr_calls == 1``), hits the shared SHA-256 cache
     (``cache_hit == True``), keeps ``/raw/`` SHA-256 immutable, writes an opaque
     ``/cleaned/<handle>_<UTC>.csv`` without client PII, and atomically persists
     ``logs/ingestion_manifest.json``.
5. **All 8 Deterministic Forensic Pre-Flight Rules**:
   - Invoice checksum pass + mismatch (``INVOICE_CHECKSUM_MISMATCH``).
   - Fuel-aware zero-dropouts (electricity ``ZERO_ELECTRICITY_TO_NULL`` vs summer gas
     ``VALID_SEASONAL_ZERO``).
   - Irregular billing cycles (``<25d`` nulled, ``36–70d`` flagged/retained, ``>70d`` nulled).
   - Estimated-read chaining (``<=70d`` merged, ``>70d`` nulled, trailing flagged).
   - Cancel-rebill reconciliation + unmatched conflicting duplicate fail-closed.
   - DST 23h/25h hourly checks (``DST_SPRING_PHANTOM_HOUR``,
     ``DST_FALL_MISSING_FOLD_HOUR``) + daily ``LOCAL_MIDNIGHT_ALIGNED``.
   - Explicit meter swap + CT multiplier step shift (no auto-rescale) + solar net-export
     (no silent zero-clamping).
   - Monotonic baseline drift (Mann-Kendall + Theil-Sen, zero detrending) + seasonal
     non-false-positive.
6. **Workspace Containment & ``.mcpb`` v0.4 / v2.8.1 Validation**:
   - Unset ``workspace_dir``, ``../`` traversal, outside absolute paths, and remote-mode
     host paths are rejected fail-closed.
   - ``.mcpb`` v0.4 / ``version == "2.8.1"`` / ``server.type == "uv"`` exposes ``22``
     tools including ``ingest_raw_document``, bundles
     ``modules/ingestion/ocr_models/manifest.json``, and leaks ``0`` forbidden entries.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import json
import math
import os
import socket
import tempfile
import unittest.mock
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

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
    FuelType,
    Granularity,
    IngestRawDocumentOutput,
    ProfileMeterFileOutput,
    ToolStatus,
)
from evals.datasets.manifest import CACHE_ROOT, RAW_ROOT
from evals.metrics import EvalCaseResult
from evals.v2_6_evals import snapshot_directory_sha256

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
_EXPECTED_MCPB_TOOL_COUNT: Final[int] = 23
_EXPECTED_MCPB_VERSION: Final[str] = "2.8.3"
_REQUIRED_OCR_MANIFEST_ARCNAME: Final[str] = "modules/ingestion/ocr_models/manifest.json"
_ALLOWED_MCPB_DOCS: Final[frozenset[str]] = frozenset({"docs/privacy_deployment_brief.md"})
_FORBIDDEN_MCPB_PREFIXES: Final[tuple[str, ...]] = (
    "apps/demo_ui/",
    "docs/",
    "packages/",
)
_FORBIDDEN_MCPB_EXACT: Final[frozenset[str]] = frozenset(
    {"apps/demo_ui", "docs", "packages", "prd.md", "AGENTS.md", "design.md", "DESIGN.md"}
)


def _norm_zip_path(name: str) -> str:
    return name.replace("\\", "/").removeprefix("./")


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _call_mcp_session(server: Any, fn: Any) -> Any:
    mcp_mod = importlib.import_module("mcp")
    client_cls = mcp_mod.Client

    async def _invoke() -> Any:
        async with client_cls(server) as client:
            return await fn(client)

    return asyncio.run(_invoke())


@contextlib.contextmanager
def _block_outbound_sockets() -> Iterator[list[str]]:
    """Temporarily replace ``socket.socket`` so any outbound network attempt fails closed."""
    calls: list[str] = []

    class _BlockedSocket(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append(f"socket({args!r}, {kwargs!r})")
            raise RuntimeError("NETWORK_BLOCKED_IN_EVAL14_OFFLINE_OCR")

    with unittest.mock.patch.object(socket, "socket", _BlockedSocket):
        yield calls


def _make_image_only_pdf(
    src_pdf: Path,
    dst_pdf: Path,
    *,
    dpi: int = 250,
    hidden_text_layer: str | None = None,
) -> Path:
    """Rasterize ``src_pdf`` at ``dpi`` via ``pypdfium2`` and embed as image-only/garbled PDF."""
    from modules.ingestion import render_pdf_pages_for_ocr

    images = render_pdf_pages_for_ocr(src_pdf, [1], dpi=dpi)
    img_path = dst_pdf.with_suffix(".png")
    images[1].save(img_path)

    dst_pdf.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(dst_pdf), pagesize=letter)
    page_w, page_h = letter
    if hidden_text_layer is not None:
        t = c.beginText(40, page_h - 40)
        t.setTextRenderMode(3)  # invisible copier text layer
        t.setFont("Helvetica", 9)
        for line in hidden_text_layer.splitlines():
            t.textLine(line)
        c.drawText(t)
    c.drawImage(str(img_path), 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()
    img_path.unlink(missing_ok=True)
    return dst_pdf


def _build_hydro_quebec_source_pdf(path: Path) -> Path:
    """Build crisp bilingual French Hydro-Québec electricity bill PDF for 250 DPI rasterization."""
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
    c.drawString(54, 585, "15 juil. 2025 au 14 août 2025    1 245,80 kWh   Coût: 168,20 $")
    c.drawString(54, 560, "15 nov. 2025 au 14 déc. 2025     1 110,25 kWh   Coût: 151,10 $")
    c.showPage()
    c.save()
    return path


def _build_energir_source_pdf(path: Path) -> Path:
    """Build crisp bilingual French Énergir natural gas bill PDF with ``m³`` for 250 DPI OCR."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFillColorRGB(1, 1, 1)
    c.rect(0, 0, letter[0], letter[1], fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(54, 735, "Fournisseur: Énergir")
    c.setFont("Helvetica", 12)
    c.drawString(54, 710, "Client: Immeubles Saint-Laurent Inc.")
    c.drawString(54, 690, "Numéro de compte: 200987654")

    c.setFont("Helvetica-Bold", 12)
    c.drawString(54, 645, "Historique de consommation de gaz naturel")
    c.setFont("Helvetica", 12)
    c.drawString(54, 615, "15 janv. 2025 au 14 févr. 2025   2 450,00 m³   Coût: 890,50 $")
    c.drawString(54, 590, "15 juil. 2025 au 14 août 2025    185,25 m³     Coût: 112,40 $")
    c.drawString(54, 565, "15 nov. 2025 au 14 déc. 2025     1 920,50 m³   Coût: 715,80 $")
    c.showPage()
    c.save()
    return path


def _build_checksum_bill_pdf(
    path: Path,
    *,
    tier1_kwh: float,
    tier2_kwh: float,
    billed_total_kwh: float,
    prev_read: float,
    curr_read: float,
) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(54, 740, "Provider: Metro Electric Utility")
    c.drawString(54, 720, "Service Period: 2025-01-01 to 2025-02-01")
    c.drawString(54, 700, f"Previous Read: {prev_read:.0f}")
    c.drawString(54, 680, f"Current Read: {curr_read:.0f}")
    c.drawString(54, 660, "Multiplier: 1.0")
    c.drawString(54, 635, f"Tier 1: {tier1_kwh:.1f} kWh")
    c.drawString(54, 615, f"Tier 2: {tier2_kwh:.1f} kWh")
    c.drawString(54, 590, f"Total Usage: {billed_total_kwh:.1f} kWh")
    c.showPage()
    c.save()
    return path


class _ZeroCallSpyOcrEngine:
    """Spy OCR engine asserting born-digital PDFs never invoke OCR."""

    def __init__(self) -> None:
        self.call_count = 0

    @property
    def engine_name(self) -> str:
        return "spy_zero_ocr"

    @property
    def model_bundle_sha256(self) -> str:
        return "0" * 64

    def ocr_image(self, image: Any) -> Any:
        self.call_count += 1
        raise AssertionError("OCR should never be called for born-digital PDFs.")


def evaluate_born_digital_zero_ocr(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 1: Born-digital PDF classifies as ``born_digital`` with ``0`` OCR calls."""
    from modules.ingestion import extract_utility_bill_pdf

    errors: list[str] = []
    pdf_path = tmp_dir / "born_digital_bill.pdf"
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

    spy = _ZeroCallSpyOcrEngine()
    res = extract_utility_bill_pdf(pdf_path, ocr_engine=spy)

    page_cls = (
        res.triage_summary.pages[0].classification
        if res.triage_summary is not None and res.triage_summary.pages
        else ""
    )
    metrics: dict[str, float | int | bool | str] = {
        "born_digital_classification": page_cls,
        "born_digital_ocr_calls": spy.call_count,
        "born_digital_source_method": res.source_method,
        "born_digital_rows": len(res.rows),
    }

    if spy.call_count != 0:
        errors.append(f"Born-digital PDF invoked OCR {spy.call_count} time(s) (expected 0).")
    if page_cls != "born_digital":
        errors.append(f"Expected classification='born_digital', got {page_cls!r}.")
    if res.source_method != "pdfplumber":
        errors.append(f"Expected source_method='pdfplumber', got {res.source_method!r}.")
    if res.triage_summary is None or res.triage_summary.ocr_engine is not None:
        errors.append("Expected triage_summary.ocr_engine=None for born-digital PDF.")
    if len(res.rows) != 2:
        errors.append(f"Expected 2 extracted rows for born-digital PDF, got {len(res.rows)}.")

    return errors, metrics


def evaluate_offline_rapidocr_bilingual_and_garbled(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 2: 250 DPI scanned FR bills + garbled copier PDF via offline RapidOCR."""
    from modules.ingestion import (
        extract_utility_bill_pdf,
        get_default_offline_ocr_engine,
        render_pdf_pages_for_ocr,
        verify_ocr_model_bundle,
    )

    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    hq_src = _build_hydro_quebec_source_pdf(tmp_dir / "src_hq.pdf")
    hq_scanned = _make_image_only_pdf(hq_src, tmp_dir / "scanned_hq_250dpi.pdf", dpi=250)
    hq_garbled = _make_image_only_pdf(
        hq_src,
        tmp_dir / "garbled_copier_hq.pdf",
        dpi=250,
        hidden_text_layer=(
            "Hydro-QuÃ©bec (cid:42) (cid:43) P?riode du 15 janv. 2O25 au 14 f?vr. 2O25 "
            "Consommation 1O24,5O kWh CoÃ»t l,245,80 $ Volume 75 000 mÂ³"
        ),
    )
    en_src = _build_energir_source_pdf(tmp_dir / "src_energir.pdf")
    en_scanned = _make_image_only_pdf(en_src, tmp_dir / "scanned_energir_250dpi.pdf", dpi=250)

    # Pre-import RapidOCR Python module so urllib3's import-time HAS_IPV6 probe
    # completes before we hard-block socket.socket for model verification & OCR inference.
    importlib.import_module("rapidocr.main")

    with _block_outbound_sockets() as socket_calls:
        bundle = verify_ocr_model_bundle()
        hq_res = extract_utility_bill_pdf(hq_scanned)
        en_res = extract_utility_bill_pdf(en_scanned)
        garbled_res = extract_utility_bill_pdf(hq_garbled)

        # Also inspect raw RapidOCR text on both 250 DPI rasters to verify verbatim diacritics.
        engine = get_default_offline_ocr_engine()
        hq_img = render_pdf_pages_for_ocr(hq_scanned, [1], dpi=250)[1]
        en_img = render_pdf_pages_for_ocr(en_scanned, [1], dpi=250)[1]
        hq_raw_text = "\n".join(b.text for b in engine.ocr_image(hq_img).boxes)
        en_raw_text = "\n".join(b.text for b in engine.ocr_image(en_img).boxes)

    combined_ocr_text = f"{hq_raw_text}\n{en_raw_text}"
    required_fr_tokens = (
        "Hydro-Québec",
        "Énergir",
        "févr.",
        "août",
        "déc.",
        "m³",
        "1 399,50 kWh",
    )
    matched_tokens = [tok for tok in required_fr_tokens if tok in combined_ocr_text]
    missing_tokens = [tok for tok in required_fr_tokens if tok not in combined_ocr_text]

    hq_cls = (
        hq_res.triage_summary.pages[0].classification
        if hq_res.triage_summary is not None and hq_res.triage_summary.pages
        else ""
    )
    en_cls = (
        en_res.triage_summary.pages[0].classification
        if en_res.triage_summary is not None and en_res.triage_summary.pages
        else ""
    )
    garbled_cls = (
        garbled_res.triage_summary.pages[0].classification
        if garbled_res.triage_summary is not None and garbled_res.triage_summary.pages
        else ""
    )

    metrics["ocr_outbound_socket_calls"] = len(socket_calls)
    metrics["ocr_bundle_offline_verified"] = bundle.offline_verified
    metrics["scanned_hq_classification"] = hq_cls
    metrics["scanned_energir_classification"] = en_cls
    metrics["garbled_classification"] = garbled_cls
    metrics["french_diacritic_tokens_matched"] = len(matched_tokens)
    metrics["french_diacritic_tokens_total"] = len(required_fr_tokens)
    metrics["scanned_hq_rows"] = len(hq_res.rows)
    metrics["scanned_energir_rows"] = len(en_res.rows)
    metrics["garbled_recovered_rows"] = len(garbled_res.rows)

    if socket_calls:
        errors.append(f"Offline RapidOCR attempted outbound socket call(s): {socket_calls}.")
    if not bundle.offline_verified:
        errors.append("OCR model bundle offline_verified is False.")
    if hq_res.source_method != "rapidocr_offline" or hq_cls != "scanned_image_only":
        errors.append(
            f"Hydro-Québec scanned PDF expected rapidocr_offline/scanned_image_only, "
            f"got {hq_res.source_method!r}/{hq_cls!r}."
        )
    if en_res.source_method != "rapidocr_offline" or en_cls != "scanned_image_only":
        errors.append(
            f"Énergir scanned PDF expected rapidocr_offline/scanned_image_only, "
            f"got {en_res.source_method!r}/{en_cls!r}."
        )
    if garbled_res.source_method != "rapidocr_offline" or garbled_cls != "garbled_text_layer":
        errors.append(
            f"Garbled copier PDF expected rapidocr_offline/garbled_text_layer, "
            f"got {garbled_res.source_method!r}/{garbled_cls!r}."
        )
    if missing_tokens:
        errors.append(
            f"Offline RapidOCR missed required French diacritic/format token(s): {missing_tokens}."
        )

    expected_hq_vals = [1110.25, 1245.80, 1399.50]
    for label, res in (("scanned_hq", hq_res), ("garbled_hq", garbled_res)):
        got_vals = sorted(r.usage_value for r in res.rows if r.usage_value is not None)
        if len(got_vals) != 3 or any(
            abs(a - b) > 0.5 for a, b in zip(got_vals, expected_hq_vals, strict=True)
        ):
            errors.append(
                f"{label}: expected values {expected_hq_vals}, got {got_vals}."
            )
        if "100234567" in res.model_dump_json():
            errors.append(f"{label}: raw account number 100234567 leaked in extraction JSON.")

    expected_en_vals = [185.25, 1920.50, 2450.00]
    got_en_vals = sorted(r.usage_value for r in en_res.rows if r.usage_value is not None)
    if len(got_en_vals) != 3 or any(
        abs(a - b) > 0.5 for a, b in zip(got_en_vals, expected_en_vals, strict=True)
    ):
        errors.append(
            f"scanned_energir: expected values {expected_en_vals}, got {got_en_vals}."
        )

    return errors, metrics


def evaluate_corrupt_model_fail_closed(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 3: Corrupt model SHA-256 fails closed with ``OfflineOcrModelError``."""
    from modules.ingestion import (
        DEFAULT_OCR_MANIFEST_PATH,
        OCR_MODEL_DIR_ENV_VAR,
        OfflineOcrModelError,
        OfflineRapidOcrEngine,
        verify_ocr_model_bundle,
    )

    errors: list[str] = []
    manifest = json.loads(DEFAULT_OCR_MANIFEST_PATH.read_text(encoding="utf-8"))

    fake_dir = tmp_dir / "corrupt_ocr_models"
    (fake_dir / "models").mkdir(parents=True, exist_ok=True)
    for entry in manifest["models"].values():
        (fake_dir / entry["relative_path"]).write_bytes(b"corrupt_onnx_payload")

    bad_manifest_path = tmp_dir / "corrupt_bundle_manifest.json"
    bad_manifest = dict(manifest)
    bad_manifest["bundle_sha256"] = "0" * 64
    bad_manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")

    corrupt_file_rejected = False
    corrupt_bundle_rejected = False
    prev_env = os.environ.get(OCR_MODEL_DIR_ENV_VAR)

    with _block_outbound_sockets() as socket_calls:
        try:
            os.environ[OCR_MODEL_DIR_ENV_VAR] = str(fake_dir)
            try:
                OfflineRapidOcrEngine()
                errors.append("Expected OfflineOcrModelError for corrupt ONNX model bytes.")
            except OfflineOcrModelError:
                corrupt_file_rejected = True

            os.environ.pop(OCR_MODEL_DIR_ENV_VAR, None)
            try:
                verify_ocr_model_bundle(manifest_path=bad_manifest_path)
                errors.append("Expected OfflineOcrModelError for corrupt bundle_sha256.")
            except OfflineOcrModelError:
                corrupt_bundle_rejected = True
        finally:
            if prev_env is None:
                os.environ.pop(OCR_MODEL_DIR_ENV_VAR, None)
            else:
                os.environ[OCR_MODEL_DIR_ENV_VAR] = prev_env

    if socket_calls:
        errors.append(f"Corrupt model check attempted outbound download(s): {socket_calls}.")

    metrics: dict[str, float | int | bool | str] = {
        "corrupt_model_file_rejected": corrupt_file_rejected,
        "corrupt_bundle_sha_rejected": corrupt_bundle_rejected,
        "corrupt_model_socket_calls": len(socket_calls),
    }
    return errors, metrics


def evaluate_mcp_live_cache_and_immutability(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 4: Live MCP ``ingest_raw_document`` + ``profile_meter_file`` shared SHA cache."""
    import modules.ingestion.pdf_extractor as pdf_extractor_mod
    from modules.ingestion import CLEANED_CSV_COLUMNS, get_default_offline_ocr_engine
    from modules.mcp_server import create_mcp_server

    errors: list[str] = []
    workspace = tmp_dir / "mcp_cache_workspace"
    raw_dir = workspace / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    src_pdf = _build_hydro_quebec_source_pdf(tmp_dir / "src_mcp_cache.pdf")
    raw_pdf = raw_dir / "HydroQC_123_Rue_Peel_Acme_Inc_Acct987654321.pdf"
    _make_image_only_pdf(src_pdf, raw_pdf, dpi=250)
    raw_sha_before = snapshot_directory_sha256(raw_dir)
    expected_source_sha = _sha256_bytes(raw_pdf)

    real_engine = get_default_offline_ocr_engine()
    ocr_calls = 0

    class _CountingRealOcrSpy:
        @property
        def engine_name(self) -> str:
            return real_engine.engine_name

        @property
        def model_bundle_sha256(self) -> str:
            return real_engine.model_bundle_sha256

        def ocr_image(self, image: Any) -> Any:
            nonlocal ocr_calls
            ocr_calls += 1
            return real_engine.ocr_image(image)

    spy = _CountingRealOcrSpy()
    server = create_mcp_server(workspace_dir=workspace)
    socket_calls: list[str] = []

    def _return_spy() -> _CountingRealOcrSpy:
        return spy

    async def _run(
        client: Any,
    ) -> tuple[IngestRawDocumentOutput, ProfileMeterFileOutput, IngestRawDocumentOutput]:
        with _block_outbound_sockets() as calls:
            first_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            first_out = IngestRawDocumentOutput.model_validate(first_res.structured_content)

            prof_res = await client.call_tool(
                "profile_meter_file",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            prof_out = ProfileMeterFileOutput.model_validate(prof_res.structured_content)

            second_res = await client.call_tool(
                "ingest_raw_document",
                {"file_path": f"raw/{raw_pdf.name}"},
            )
            second_out = IngestRawDocumentOutput.model_validate(second_res.structured_content)
        socket_calls.extend(calls)
        return first_out, prof_out, second_out

    with unittest.mock.patch.object(
        pdf_extractor_mod, "get_default_offline_ocr_engine", _return_spy
    ):
        first_out, prof_out, second_out = _call_mcp_session(server, _run)

    raw_sha_after = snapshot_directory_sha256(raw_dir)
    raw_immutable = bool(raw_sha_before) and raw_sha_before == raw_sha_after
    manifest_path = workspace / "logs" / "ingestion_manifest.json"
    cleaned_rel = first_out.cleaned_file_path or ""
    cleaned_path = workspace / cleaned_rel if cleaned_rel else Path("")

    prof_cache_hit = bool(
        prof_out.profile is not None
        and prof_out.profile.ingestion_provenance is not None
        and prof_out.profile.ingestion_provenance.cache_hit
    )

    metrics: dict[str, float | int | bool | str] = {
        "mcp_cache_ocr_calls": ocr_calls,
        "mcp_first_cache_hit": first_out.cache_hit,
        "mcp_profile_cache_hit": prof_cache_hit,
        "mcp_second_cache_hit": second_out.cache_hit,
        "mcp_raw_immutable": raw_immutable,
        "mcp_manifest_exists": manifest_path.is_file(),
        "mcp_cleaned_rel_path": cleaned_rel,
        "mcp_cache_socket_calls": len(socket_calls),
    }

    if socket_calls:
        errors.append(f"Live MCP ingestion made outbound socket calls: {socket_calls}.")
    if first_out.status != ToolStatus.OK:
        errors.append(
            f"First ingest_raw_document failed: {first_out.status} ({first_out.error_message})."
        )
    if first_out.cache_hit is not False:
        errors.append("Expected first ingest_raw_document cache_hit=False.")
    if prof_out.status not in {ToolStatus.OK, ToolStatus.INSUFFICIENT_DATA} or not prof_cache_hit:
        errors.append(
            f"Expected profile_meter_file shared SHA-256 cache_hit=True, "
            f"got status={prof_out.status}, cache_hit={prof_cache_hit}."
        )
    if second_out.status != ToolStatus.OK or second_out.cache_hit is not True:
        errors.append(
            f"Expected second ingest_raw_document cache_hit=True, "
            f"got status={second_out.status}, cache_hit={second_out.cache_hit}."
        )
    if second_out.cleaned_file_path != first_out.cleaned_file_path:
        errors.append("Cache hit returned different cleaned_file_path than first ingest.")
    if ocr_calls != 1:
        errors.append(f"Expected ocr_calls == 1 across 3 MCP calls, got {ocr_calls}.")
    if not raw_immutable:
        errors.append("/raw/ SHA-256 changed during live MCP ingestion.")
    if first_out.source_sha256 != expected_source_sha:
        errors.append("source_sha256 does not match raw PDF SHA-256.")
    if not cleaned_rel.startswith("cleaned/") or not cleaned_rel.endswith(".csv"):
        errors.append(f"Expected opaque cleaned/<handle>_<UTC>.csv path, got {cleaned_rel!r}.")
    for forbidden_tok in ("HydroQC", "Peel", "Acme", "987654321"):
        if forbidden_tok.lower() in cleaned_rel.lower():
            errors.append(f"Opaque /cleaned/ filename leaked raw token: {forbidden_tok!r}.")
    for forbidden_pii in ("Peel", "Acme", "987654321"):
        if forbidden_pii.lower() in first_out.model_dump_json().lower():
            errors.append(f"ingest_raw_document JSON leaked client PII: {forbidden_pii!r}.")
    if not cleaned_path.is_file():
        errors.append(f"Expected /cleaned/ CSV on disk at {cleaned_path}.")
    else:
        header = tuple(cleaned_path.read_text(encoding="utf-8").splitlines()[0].split(","))
        if header != CLEANED_CSV_COLUMNS:
            errors.append(f"Unexpected /cleaned/ CSV header: {header!r}.")
    if first_out.manifest_rel_path != "logs/ingestion_manifest.json" or not manifest_path.is_file():
        errors.append("Missing atomic logs/ingestion_manifest.json in workspace.")
    else:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest_data.get("entries", [])
        if not entries or entries[-1].get("source", {}).get("sha256") != expected_source_sha:
            errors.append("logs/ingestion_manifest.json missing expected source SHA-256 entry.")

    return errors, metrics


def evaluate_forensic_preflight_rules(
    tmp_dir: Path,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 5: Verify all 8 deterministic forensic pre-flight rules."""
    from modules.ingestion import ingest_raw_document, profile_meter_file

    errors: list[str] = []
    passed_rules = 0
    ws = tmp_dir / "forensic_ws"
    ws.mkdir(parents=True, exist_ok=True)

    # Rule A: Invoice checksum pass & mismatch
    pass_pdf = _build_checksum_bill_pdf(
        tmp_dir / "chk_pass.pdf",
        tier1_kwh=800.0,
        tier2_kwh=400.0,
        billed_total_kwh=1200.0,
        prev_read=10000.0,
        curr_read=11200.0,
    )
    fail_pdf = _build_checksum_bill_pdf(
        tmp_dir / "chk_fail.pdf",
        tier1_kwh=800.0,
        tier2_kwh=400.0,
        billed_total_kwh=1500.0,
        prev_read=10000.0,
        curr_read=11200.0,
    )
    e_ok, p_ok = ingest_raw_document(pass_pdf, workspace_dir=ws)
    e_fail, p_fail = ingest_raw_document(fail_pdf, workspace_dir=ws)
    mismatch = next(
        (w for w in p_fail.forensic_warnings if w.code == "INVOICE_CHECKSUM_MISMATCH"), None
    )
    if (
        e_ok.reconciliation.invoice_checksum.passed_count == 1
        and e_ok.reconciliation.invoice_checksum.failed_count == 0
        and not any(w.code == "INVOICE_CHECKSUM_MISMATCH" for w in p_ok.forensic_warnings)
        and e_fail.reconciliation.invoice_checksum.failed_count == 1
        and e_fail.reconciliation.needs_human_review is True
        and mismatch is not None
        and mismatch.severity == "error"
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule A (invoice checksum pass/mismatch) failed.")

    # Rule B: Fuel-aware zero-dropouts (electricity nulled vs summer gas preserved)
    elec_csv = tmp_dir / "elec_zero.csv"
    elec_csv.write_text(
        "\n".join(
            ["Date,Usage (kWh)"]
            + [f"2024-{m:02d}-01,{0.0 if m == 5 else 1000.0}" for m in range(1, 13)]
        ),
        encoding="utf-8",
    )
    p_elec = profile_meter_file(elec_csv, fuel_type="electricity", meter_scope="whole_building")

    gas_csv = tmp_dir / "gas_summer.csv"
    start_gas = datetime(2024, 6, 1, tzinfo=UTC)
    gas_rows = ["Date,Usage (m3)"] + [
        f"{(start_gas + timedelta(days=d)).strftime('%Y-%m-%d')},{0.0 if 10 <= d <= 15 else 12.0}"
        for d in range(30)
    ]
    gas_csv.write_text("\n".join(gas_rows), encoding="utf-8")
    p_gas = profile_meter_file(gas_csv, fuel_type="natural_gas", min_required_days=20)
    if (
        any(w.code == "ZERO_ELECTRICITY_TO_NULL" for w in p_elec.forensic_warnings)
        and p_elec.normalized_series is not None
        and p_elec.normalized_series.points[4].value is None
        and any(w.code == "VALID_SEASONAL_ZERO" for w in p_gas.forensic_warnings)
        and p_gas.normalized_series is not None
        and p_gas.normalized_series.points[12].value == 0.0
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule B (fuel-aware zero-dropout elec vs summer gas) failed.")

    # Rule C: Irregular billing cycles (<25d, 36-70d, >70d)
    irreg_csv = tmp_dir / "irregular.csv"
    irreg_csv.write_text(
        "Service Start,Service End,Usage (kWh)\n"
        "2024-01-01,2024-02-01,1000\n"
        "2024-02-01,2024-02-15,420\n"
        "2024-02-15,2024-04-05,1650\n"
        "2024-04-05,2024-06-25,2700\n"
        "2024-06-25,2024-07-26,990\n"
        "2024-07-26,2024-08-26,1010\n",
        encoding="utf-8",
    )
    e_irreg, p_irreg = ingest_raw_document(irreg_csv, workspace_dir=ws, min_required_days=60)
    irreg_codes = {w.code for w in p_irreg.forensic_warnings}
    irreg_vals = (
        [pt.value for pt in p_irreg.normalized_series.points]
        if p_irreg.normalized_series is not None
        else []
    )
    if (
        e_irreg.reconciliation.off_cycle_short_bills == 1
        and e_irreg.reconciliation.extended_monthly_bills == 1
        and e_irreg.reconciliation.excessive_span_bills_gt_70d == 1
        and {"OFF_CYCLE_SHORT_BILL", "EXTENDED_MONTHLY_BILL", "EXCESSIVE_BILLING_SPAN_GT_70D"}
        <= irreg_codes
        and len(irreg_vals) >= 4
        and irreg_vals[1] is None
        and irreg_vals[2] == 1650.0
        and irreg_vals[3] is None
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule C (irregular billing cycles <25d/36-70d/>70d) failed.")

    # Rule D: Estimated-read chaining (<=70d merged, >70d nulled, trailing flagged)
    est_csv = tmp_dir / "est_chains.csv"
    est_csv.write_text(
        "Service Start,Service End,Usage (kWh),Read Type\n"
        "2024-01-01,2024-02-01,1000,Estimated\n"
        "2024-02-01,2024-03-01,1150,Actual\n"
        "2024-03-01,2024-04-01,980,Actual\n"
        "2024-04-01,2024-05-01,900,Estimated\n"
        "2024-05-01,2024-06-01,910,Estimated\n"
        "2024-06-01,2024-07-01,920,Actual\n"
        "2024-07-01,2024-08-01,940,Estimated\n",
        encoding="utf-8",
    )
    e_est, p_est = ingest_raw_document(est_csv, workspace_dir=ws, min_required_days=60)
    est_codes = {w.code for w in p_est.forensic_warnings}
    est_pts = p_est.normalized_series.points if p_est.normalized_series is not None else ()
    if (
        e_est.reconciliation.estimated_chains_merged == 1
        and {
            "ESTIMATED_READ_CHAINED",
            "ESTIMATED_CHAIN_EXCEEDS_70D",
            "TRAILING_ESTIMATED_READ",
        }
        <= est_codes
        and len(est_pts) == 6
        and est_pts[0].value == 2150.0
        and est_pts[0].is_estimated is False
        and est_pts[2].value is None
        and est_pts[5].is_estimated is True
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule D (estimated-read chaining <=70d) failed.")

    # Rule E: Cancel-rebill reconciliation + conflicting duplicate fail-closed
    cr_csv = tmp_dir / "cancel_rebill.csv"
    cr_csv.write_text(
        "Service Start,Service End,Usage (kWh),Status\n"
        "2024-01-01,2024-02-01,1000,Actual\n"
        "2024-02-01,2024-03-01,1500,Actual\n"
        "2024-02-01,2024-03-01,-1500,Annulation\n"
        "2024-02-01,2024-03-01,1120,Réfacturation\n"
        "2024-03-01,2024-04-01,900,Actual\n"
        "2024-03-01,2024-04-01,1300,Actual\n"
        "2024-04-01,2024-05-01,950,Actual\n",
        encoding="utf-8",
    )
    e_cr, p_cr = ingest_raw_document(cr_csv, workspace_dir=ws, min_required_days=60)
    cr_codes = {w.code for w in p_cr.forensic_warnings}
    cr_pts = p_cr.normalized_series.points if p_cr.normalized_series is not None else ()
    feb_pt = next((pt for pt in cr_pts if pt.timestamp.month == 2), None)
    mar_pt = next((pt for pt in cr_pts if pt.timestamp.month == 3), None)
    if (
        e_cr.reconciliation.cancel_rebill_pairs_reconciled == 1
        and {"CANCEL_REBILL_RECONCILED", "CONFLICTING_DUPLICATE_BILL"} <= cr_codes
        and feb_pt is not None
        and feb_pt.value == 1120.0
        and mar_pt is not None
        and mar_pt.value is None
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule E (cancel-rebill reconciliation) failed.")

    # Rule F: DST 23h/25h hourly transitions + daily local-midnight alignment
    bad_spring = tmp_dir / "dst_spring_phantom.csv"
    bad_spring.write_text(
        "\n".join(
            ["Timestamp,Usage (kWh)"]
            + [f"2024-03-10 {h:02d}:00:00,{50.0 + h * 0.1}" for h in range(24)]
            + [f"2024-03-11 {h:02d}:00:00,50.0" for h in range(24)]
        ),
        encoding="utf-8",
    )
    p_phantom = profile_meter_file(
        bad_spring, source_timezone="America/Montreal", min_required_days=1
    )
    miss_fall = tmp_dir / "dst_fall_missing.csv"
    miss_fall.write_text(
        "\n".join(
            ["Timestamp,Usage (kWh)"]
            + [f"2024-11-03 {h:02d}:00:00,55.0" for h in range(24)]
            + [f"2024-11-04 {h:02d}:00:00,55.0" for h in range(24)]
        ),
        encoding="utf-8",
    )
    p_fall = profile_meter_file(
        miss_fall, source_timezone="America/Montreal", min_required_days=1
    )
    daily_mtl = tmp_dir / "daily_mtl.csv"
    daily_mtl.write_text(
        "\n".join(
            ["Date,Usage (kWh)"]
            + [
                f"{(datetime(2024, 1, 1) + timedelta(days=d)).strftime('%Y-%m-%d')},120.0"
                for d in range(10)
            ]
        ),
        encoding="utf-8",
    )
    p_daily = profile_meter_file(
        daily_mtl, source_timezone="America/Montreal", min_required_days=5
    )
    mtl_tz = ZoneInfo("America/Montreal")
    first_daily_ts = (
        p_daily.normalized_series.points[0].timestamp
        if p_daily.normalized_series is not None
        else None
    )
    if (
        p_phantom.granularity == Granularity.HOURLY
        and any(w.code == "DST_SPRING_PHANTOM_HOUR" for w in p_phantom.forensic_warnings)
        and any(w.code == "DST_FALL_MISSING_FOLD_HOUR" for w in p_fall.forensic_warnings)
        and any(w.code == "LOCAL_MIDNIGHT_ALIGNED" for w in p_daily.forensic_warnings)
        and first_daily_ts == datetime(2024, 1, 1, 5, 0, tzinfo=UTC)
        and first_daily_ts.astimezone(mtl_tz).hour == 0
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule F (DST 23h/25h + local-midnight alignment) failed.")

    # Rule G: CT/meter-swap step shift + behind-the-meter solar net-export
    ct_csv = tmp_dir / "ct_swap.csv"
    ct_rows = ["Date,Usage (kWh),Meter ID"]
    s_ct = datetime(2024, 1, 1)
    for d in range(40):
        dt = (s_ct + timedelta(days=d)).strftime("%Y-%m-%d")
        val = 100.0 + (d % 3) if d < 20 else 200.0 + (d % 3)
        mid = "MTR-111111" if d < 20 else "MTR-222222"
        ct_rows.append(f"{dt},{val:.1f},{mid}")
    ct_csv.write_text("\n".join(ct_rows), encoding="utf-8")
    p_ct = profile_meter_file(ct_csv, min_required_days=30)
    swap_w = next((w for w in p_ct.forensic_warnings if w.code == "METER_SWAP_DETECTED"), None)
    ct_w = next(
        (w for w in p_ct.forensic_warnings if w.code == "SUSPECTED_CT_MULTIPLIER_SHIFT"), None
    )

    solar_csv = tmp_dir / "solar_pv.csv"
    s_sol = datetime(2024, 6, 1, 0, 0)
    sol_rows = ["Timestamp,Usage (kWh)"]
    for d in range(5):
        for h in range(24):
            ts_s = (s_sol + timedelta(days=d, hours=h)).strftime("%Y-%m-%d %H:%M:%S")
            sol_rows.append(f"{ts_s},{-8.5 if 11 <= h <= 14 else 12.0:.2f}")
    solar_csv.write_text("\n".join(sol_rows), encoding="utf-8")
    p_sol = profile_meter_file(
        solar_csv,
        fuel_type=FuelType.ELECTRICITY,
        source_timezone="America/Toronto",
        min_required_days=3,
    )
    sol_w = next(
        (w for w in p_sol.forensic_warnings if w.code == "SOLAR_NET_EXPORT_DETECTED"), None
    )
    if (
        swap_w is not None
        and "111111" not in swap_w.message
        and "222222" not in swap_w.message
        and ct_w is not None
        and ct_w.metrics.get("nearest_standard_ct_ratio") == 2.0
        and p_ct.normalized_series is not None
        and p_ct.normalized_series.points[25].value == 201.0
        and sol_w is not None
        and sol_w.severity == "error"
        and p_sol.normalized_series is not None
        and all(pt.value != 0.0 for pt in p_sol.normalized_series.points)
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule G (CT/meter-swap + solar net-export) failed.")

    # Rule H: Monotonic baseline drift + seasonal non-false-positive
    drift_csv = tmp_dir / "drift.csv"
    drift_lines = ["Date,Usage (kWh)"] + [
        f"2024-{m:02d}-01,{1000.0 + m * 35.0:.1f}" for m in range(1, 13)
    ]
    drift_csv.write_text("\n".join(drift_lines), encoding="utf-8")
    p_drift = profile_meter_file(drift_csv)
    drift_w = next(
        (w for w in p_drift.forensic_warnings if w.code == "MONOTONIC_BASELINE_DRIFT_DETECTED"),
        None,
    )

    seas_csv = tmp_dir / "seasonal.csv"
    seas_csv.write_text(
        "\n".join(
            ["Date,Usage (kWh)"]
            + [
                f"2024-{m:02d}-01,{1200.0 + 400.0 * math.cos(2.0 * math.pi * (m - 1) / 11.0):.1f}"
                for m in range(1, 13)
            ]
        ),
        encoding="utf-8",
    )
    p_seas = profile_meter_file(seas_csv)
    if (
        drift_w is not None
        and drift_w.metrics.get("direction") == "increasing"
        and float(drift_w.metrics.get("kendall_tau", 0.0)) >= 0.30
        and float(drift_w.metrics.get("p_value", 1.0)) < 0.05
        and p_drift.normalized_series is not None
        and p_drift.normalized_series.points[0].value == 1035.0
        and not any(
            w.code == "MONOTONIC_BASELINE_DRIFT_DETECTED" for w in p_seas.forensic_warnings
        )
    ):
        passed_rules += 1
    else:
        errors.append("Forensic Rule H (monotonic baseline drift) failed.")

    return errors, {"forensic_rules_passed": passed_rules, "forensic_rules_total": 8}


def evaluate_workspace_containment_and_mcpb(
    tmp_dir: Path,
    *,
    repo_root: Path | None = None,
) -> tuple[list[str], dict[str, float | int | bool | str]]:
    """Criterion 6: Workspace traversal/unset rejection & ``.mcpb`` v0.4 / v2.8.1 validation."""
    from modules.mcp_server import create_mcp_server

    resolved_repo = repo_root if repo_root is not None else _REPO_ROOT
    errors: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    workspace = tmp_dir / "sec_ws"
    (workspace / "raw").mkdir(parents=True, exist_ok=True)
    outside = tmp_dir / "outside.csv"
    outside.write_text("Date,Usage (kWh)\n2024-01-01,100.0\n", encoding="utf-8")

    server_no_ws = create_mcp_server(artifact_dir=tmp_dir / "models_no_ws")
    server_ws = create_mcp_server(workspace_dir=workspace)
    server_remote = create_mcp_server(workspace_dir=workspace, remote_mode=True)

    async def _check_unset(client: Any) -> IngestRawDocumentOutput:
        res = await client.call_tool("ingest_raw_document", {"file_path": str(outside)})
        return IngestRawDocumentOutput.model_validate(res.structured_content)

    async def _check_traversal(client: Any) -> list[IngestRawDocumentOutput]:
        outs: list[IngestRawDocumentOutput] = []
        for bad in ("../outside.csv", str(outside.resolve()), "raw/../../outside.csv"):
            res = await client.call_tool("ingest_raw_document", {"file_path": bad})
            outs.append(IngestRawDocumentOutput.model_validate(res.structured_content))
        return outs

    async def _check_remote(client: Any) -> IngestRawDocumentOutput:
        res = await client.call_tool("ingest_raw_document", {"file_path": "raw/any.csv"})
        return IngestRawDocumentOutput.model_validate(res.structured_content)

    unset_out = _call_mcp_session(server_no_ws, _check_unset)
    trav_outs = _call_mcp_session(server_ws, _check_traversal)
    remote_out = _call_mcp_session(server_remote, _check_remote)

    unset_blocked = (
        unset_out.status == ToolStatus.VALIDATION_ERROR
        and unset_out.error_message is not None
        and "workspace_dir" in unset_out.error_message
    )
    trav_blocked_count = sum(
        1
        for o in trav_outs
        if o.status == ToolStatus.VALIDATION_ERROR and o.cleaned_file_path is None
    )
    remote_blocked = remote_out.status == ToolStatus.VALIDATION_ERROR

    metrics["containment_unset_rejected"] = unset_blocked
    metrics["containment_traversal_rejected"] = trav_blocked_count
    metrics["containment_remote_rejected"] = remote_blocked

    if not unset_blocked:
        errors.append("Unset workspace_dir was not rejected fail-closed by ingest_raw_document.")
    if trav_blocked_count != 3:
        errors.append(
            f"Expected 3/3 traversal/outside probes rejected, got {trav_blocked_count}/3."
        )
    if not remote_blocked:
        errors.append("Remote mode did not reject host file_path on ingest_raw_document.")

    # .mcpb v0.4 / v2.8.1 manifest + archive validation
    build_mod = importlib.import_module("deploy.mcpb.build_mcpb")
    manifest = build_mod.validate_mcpb_manifest(Path(build_mod.MANIFEST_PATH))
    archive_path = tmp_dir / "meter-audit-eval14.mcpb"
    built_path = Path(build_mod.build_mcpb_archive(archive_path, repo_root=resolved_repo))
    build_mod.validate_mcpb_archive(built_path)

    manifest_version = str(manifest.get("manifest_version", ""))
    pkg_version = str(manifest.get("version", ""))
    server_type = str(manifest.get("server", {}).get("type", ""))
    tool_names = {str(t.get("name", "")) for t in manifest.get("tools", []) if isinstance(t, dict)}

    with zipfile.ZipFile(built_path, "r") as zf:
        entries = sorted(_norm_zip_path(n) for n in zf.namelist() if not n.endswith("/"))

    entry_set = set(entries)
    has_ocr_manifest = _REQUIRED_OCR_MANIFEST_ARCNAME in entry_set
    forbidden = [
        name
        for name in entries
        if name not in _ALLOWED_MCPB_DOCS
        and (
            name in _FORBIDDEN_MCPB_EXACT
            or any(name.startswith(prefix) for prefix in _FORBIDDEN_MCPB_PREFIXES)
        )
    ]

    metrics["mcpb_manifest_version"] = manifest_version
    metrics["mcpb_version"] = pkg_version
    metrics["mcpb_server_type"] = server_type
    metrics["mcpb_tool_count"] = len(tool_names)
    metrics["mcpb_has_ocr_manifest"] = has_ocr_manifest
    metrics["mcpb_forbidden_entries"] = len(forbidden)
    metrics["mcpb_entry_count"] = len(entries)

    if manifest_version != "0.4":
        errors.append(f"Expected .mcpb manifest_version=='0.4', got {manifest_version!r}.")
    if pkg_version != _EXPECTED_MCPB_VERSION:
        errors.append(
            f"Expected .mcpb version=={_EXPECTED_MCPB_VERSION!r}, got {pkg_version!r}."
        )
    if server_type != "uv":
        errors.append(f"Expected .mcpb server.type=='uv', got {server_type!r}.")
    if len(tool_names) != _EXPECTED_MCPB_TOOL_COUNT or "ingest_raw_document" not in tool_names:
        errors.append(
            f"Expected {_EXPECTED_MCPB_TOOL_COUNT} .mcpb tools including 'ingest_raw_document', "
            f"got {len(tool_names)}."
        )
    if not has_ocr_manifest:
        errors.append(f".mcpb archive missing {_REQUIRED_OCR_MANIFEST_ARCNAME!r}.")
    if forbidden:
        errors.append(f".mcpb archive leaked forbidden entries: {forbidden[:10]}.")

    return errors, metrics


def run_eval14_raw_ingestion(
    *,
    cache_dir: Path = CACHE_ROOT,
    raw_dir: Path = RAW_ROOT,
    repo_root: Path | None = None,
) -> EvalCaseResult:
    """Eval 14 (Gate 2.8.1): Sovereign local offline OCR, forensics, cache & ``.mcpb``."""
    del cache_dir, raw_dir  # Self-contained offline PDF/CSV/MCP verification.
    failures: list[str] = []
    metrics: dict[str, float | int | bool | str] = {}

    with tempfile.TemporaryDirectory(prefix="meter_audit_eval14_") as tmp_str:
        tmp_dir = Path(tmp_str)
        for label, fn in (
            ("born_digital", evaluate_born_digital_zero_ocr),
            ("offline_ocr", evaluate_offline_rapidocr_bilingual_and_garbled),
            ("corrupt_model", evaluate_corrupt_model_fail_closed),
            ("mcp_cache", evaluate_mcp_live_cache_and_immutability),
            ("forensics", evaluate_forensic_preflight_rules),
        ):
            errs, m = fn(tmp_dir)
            failures.extend(f"[{label}] {e}" for e in errs)
            metrics.update(m)

        sec_errs, sec_m = evaluate_workspace_containment_and_mcpb(
            tmp_dir, repo_root=repo_root
        )
        failures.extend(f"[security_mcpb] {e}" for e in sec_errs)
        metrics.update(sec_m)

    passed = len(failures) == 0
    summary = (
        "PASS: born_digital=0 OCR; offline RapidOCR FR diacritics="
        f"{metrics.get('french_diacritic_tokens_matched', 0)}/"
        f"{metrics.get('french_diacritic_tokens_total', 0)} "
        f"(sockets={metrics.get('ocr_outbound_socket_calls', -1)}); "
        f"garbled={metrics.get('garbled_classification', '')}; "
        f"MCP cache ocr_calls={metrics.get('mcp_cache_ocr_calls', -1)} "
        f"(raw_immutable={metrics.get('mcp_raw_immutable', False)}); "
        f"forensics={metrics.get('forensic_rules_passed', 0)}/"
        f"{metrics.get('forensic_rules_total', 8)}; "
        f".mcpb v{metrics.get('mcpb_version', '')} ({metrics.get('mcpb_tool_count', 0)} tools, "
        f"forbidden={metrics.get('mcpb_forbidden_entries', -1)})."
        if passed
        else f"FAIL: {len(failures)} Eval 14 check(s) failed."
    )
    return EvalCaseResult(
        eval_id="eval_14_v2_8_1_raw_ingestion",
        name="V2.8.1 Sovereign Local Raw-to-Structured Ingestion Pipeline",
        passed=passed,
        summary=summary,
        metrics=metrics,
        failures=tuple(failures),
    )
