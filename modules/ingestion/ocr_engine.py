"""Strictly offline local CPU RapidOCR (ONNXRuntime) engine and spatial table reconstruction.

Zero outbound network calls and zero runtime model downloads:
- Resolves pinned local ONNX models from ``modules/ingestion/ocr_models/manifest.json``
  (either ``mode == "wheel_builtin"`` inside the installed ``rapidocr`` wheel, or an
  explicit local directory via ``METER_AUDIT_OCR_MODEL_DIR`` / ``model_dir``).
- Verifies every model file's existence, byte size, SHA-256 digest, and aggregate
  ``bundle_sha256`` BEFORE instantiating ``RapidOCR``.
- Fails closed with ``OfflineOcrModelError`` on any missing or tampered asset.
- Never invokes visualization helpers (``.vis()``) that attempt font downloads.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np
import pypdfium2 as pdfium  # type: ignore[import-untyped]

from modules.ingestion.exceptions import OfflineOcrModelError, PdfExtractionError

DEFAULT_OCR_RENDER_DPI: Final[int] = 250
OCR_REVIEW_CONFIDENCE_THRESHOLD: Final[float] = 0.85
OCR_MODEL_DIR_ENV_VAR: Final[str] = "METER_AUDIT_OCR_MODEL_DIR"
DEFAULT_OCR_MANIFEST_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "ocr_models" / "manifest.json"
)
_HASH_CHUNK_BYTES: Final[int] = 65536


@dataclass(frozen=True)
class VerifiedOcrModelBundle:
    """Cryptographically verified local ONNX model paths for offline RapidOCR."""

    engine: str
    mode: str
    bundle_sha256: str
    det_model_path: Path
    cls_model_path: Path
    rec_model_path: Path
    rec_keys_path: Path | None = None
    offline_verified: bool = True


@dataclass(frozen=True)
class OcrTextBox:
    """Single OCR text detection with 4-point polygon coordinates and confidence."""

    polygon: tuple[tuple[float, float], ...]
    text: str
    confidence: float

    @property
    def x_min(self) -> float:
        return min(pt[0] for pt in self.polygon)

    @property
    def x_max(self) -> float:
        return max(pt[0] for pt in self.polygon)

    @property
    def y_min(self) -> float:
        return min(pt[1] for pt in self.polygon)

    @property
    def y_max(self) -> float:
        return max(pt[1] for pt in self.polygon)

    @property
    def y_center(self) -> float:
        return 0.5 * (self.y_min + self.y_max)

    @property
    def height(self) -> float:
        return max(1.0, self.y_max - self.y_min)


@dataclass(frozen=True)
class OcrPageOutput:
    """Deterministic OCR output for a single rendered PDF page."""

    boxes: tuple[OcrTextBox, ...]
    engine_name: str
    model_bundle_sha256: str | None = None
    mean_confidence: float | None = None
    min_confidence: float | None = None
    offline_verified: bool = True


@dataclass(frozen=True)
class ReconstructedOcrRow:
    """Single visual row reconstructed deterministically from OCR polygon boxes."""

    cells: tuple[str, ...]
    text_line: str
    min_confidence: float
    mean_confidence: float
    y_center: float
    x_bounds: tuple[tuple[float, float], ...]


class OcrPageEngine(Protocol):
    """Injectable protocol for offline page OCR (real RapidOCR or fast unit-test double)."""

    @property
    def engine_name(self) -> str: ...

    @property
    def model_bundle_sha256(self) -> str | None: ...

    def ocr_image(self, image: Any) -> OcrPageOutput: ...


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a local file in 64 KiB chunks."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _resolve_model_root(
    manifest: Mapping[str, Any],
    manifest_path: Path,
    model_dir: Path | None,
) -> Path:
    if model_dir is not None:
        return model_dir.resolve()
    env_override = os.environ.get(OCR_MODEL_DIR_ENV_VAR)
    if env_override:
        return Path(env_override).expanduser().resolve()

    mode = str(manifest.get("mode", "")).strip()
    if mode == "wheel_builtin":
        pkg_name = str(manifest.get("model_package", "rapidocr")).strip() or "rapidocr"
        try:
            mod = importlib.import_module(pkg_name)
        except Exception as exc:
            raise OfflineOcrModelError(
                f"Offline OCR package '{pkg_name}' could not be imported: {exc}"
            ) from exc
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            raise OfflineOcrModelError(
                f"Offline OCR package '{pkg_name}' has no filesystem __file__ path."
            )
        return Path(mod_file).resolve().parent

    return manifest_path.resolve().parent


def _resolve_single_model_file(root: Path, entry: Mapping[str, Any]) -> Path:
    rel_path = str(entry.get("relative_path", "")).strip()
    filename = str(entry.get("filename", "")).strip()

    candidates: list[Path] = []
    if rel_path:
        candidates.append((root / rel_path).resolve())
    if filename:
        candidates.append((root / filename).resolve())

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    label = rel_path or filename or "<unnamed>"
    raise OfflineOcrModelError(
        f"Offline OCR model file missing: '{label}' not found under '{root}'. "
        "Runtime model downloads are disabled."
    )


def verify_ocr_model_bundle(
    *,
    manifest_path: Path | None = None,
    model_dir: Path | None = None,
) -> VerifiedOcrModelBundle:
    """Verify manifest integrity, every pinned ONNX file SHA-256, and bundle_sha256."""
    resolved_manifest = (
        manifest_path.resolve() if manifest_path is not None else DEFAULT_OCR_MANIFEST_PATH
    )
    if not resolved_manifest.is_file():
        raise OfflineOcrModelError(
            f"Offline OCR model manifest not found: '{resolved_manifest}'."
        )

    try:
        manifest = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OfflineOcrModelError(
            f"Failed to parse offline OCR manifest '{resolved_manifest}': {exc}"
        ) from exc

    if not isinstance(manifest, Mapping):
        raise OfflineOcrModelError("Offline OCR manifest root must be a JSON object.")

    models = manifest.get("models")
    if not isinstance(models, Mapping):
        raise OfflineOcrModelError("Offline OCR manifest is missing 'models' object.")

    expected_bundle_sha = str(manifest.get("bundle_sha256", "")).strip().lower()
    if len(expected_bundle_sha) != 64:
        raise OfflineOcrModelError(
            "Offline OCR manifest is missing a valid 64-character 'bundle_sha256'."
        )

    root_dir = _resolve_model_root(manifest, resolved_manifest, model_dir)
    if not root_dir.exists() or not root_dir.is_dir():
        raise OfflineOcrModelError(
            f"Offline OCR model directory does not exist: '{root_dir}'."
        )

    resolved_paths: dict[str, Path] = {}
    bundle_lines: list[str] = []

    for required_key in ("det", "cls", "rec"):
        if required_key not in models:
            raise OfflineOcrModelError(
                f"Offline OCR manifest is missing required model entry '{required_key}'."
            )

    for key, raw_entry in models.items():
        if not isinstance(raw_entry, Mapping):
            raise OfflineOcrModelError(f"Offline OCR manifest entry '{key}' must be an object.")
        expected_sha = str(raw_entry.get("sha256", "")).strip().lower()
        rel_path = str(raw_entry.get("relative_path", "")).strip()
        if len(expected_sha) != 64 or not rel_path:
            raise OfflineOcrModelError(
                f"Offline OCR manifest entry '{key}' is missing valid 'relative_path' or 'sha256'."
            )

        file_path = _resolve_single_model_file(root_dir, raw_entry)
        expected_size = raw_entry.get("size_bytes")
        actual_size = file_path.stat().st_size
        if isinstance(expected_size, int) and actual_size != expected_size:
            raise OfflineOcrModelError(
                f"Offline OCR model '{key}' size mismatch for '{file_path.name}': "
                f"expected {expected_size} bytes, got {actual_size} bytes."
            )

        actual_sha = compute_file_sha256(file_path)
        if actual_sha != expected_sha:
            raise OfflineOcrModelError(
                f"Offline OCR model '{key}' SHA-256 verification failed for '{file_path.name}': "
                f"expected {expected_sha}, got {actual_sha}. Refusing to load or download."
            )

        resolved_paths[str(key)] = file_path
        bundle_lines.append(f"{rel_path}:{actual_sha}\n")

    bundle_lines.sort()
    computed_bundle_sha = hashlib.sha256("".join(bundle_lines).encode("utf-8")).hexdigest()
    if computed_bundle_sha != expected_bundle_sha:
        raise OfflineOcrModelError(
            f"Offline OCR bundle_sha256 mismatch: expected {expected_bundle_sha}, "
            f"computed {computed_bundle_sha}."
        )

    rec_keys_path = resolved_paths.get("rec_keys") or resolved_paths.get("dict")
    return VerifiedOcrModelBundle(
        engine=str(manifest.get("engine", "rapidocr_onnxruntime")),
        mode=str(manifest.get("mode", "wheel_builtin")),
        bundle_sha256=computed_bundle_sha,
        det_model_path=resolved_paths["det"],
        cls_model_path=resolved_paths["cls"],
        rec_model_path=resolved_paths["rec"],
        rec_keys_path=rec_keys_path,
        offline_verified=True,
    )


_RAPIDOCR_SESSION_CACHE: dict[tuple[str, str, str, str, str], Any] = {}


def _get_or_create_rapidocr_instance(bundle: VerifiedOcrModelBundle) -> Any:
    cache_key = (
        bundle.bundle_sha256,
        str(bundle.det_model_path),
        str(bundle.cls_model_path),
        str(bundle.rec_model_path),
        str(bundle.rec_keys_path or ""),
    )
    cached = _RAPIDOCR_SESSION_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        from rapidocr import EngineType, RapidOCR
    except Exception as exc:
        raise OfflineOcrModelError(
            f"Failed to import offline RapidOCR runtime: {exc}"
        ) from exc

    params: dict[str, Any] = {
        "Global.use_det": True,
        "Global.use_cls": True,
        "Global.use_rec": True,
        "Global.log_level": "error",
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.model_path": str(bundle.det_model_path),
        "Cls.engine_type": EngineType.ONNXRUNTIME,
        "Cls.model_path": str(bundle.cls_model_path),
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.model_path": str(bundle.rec_model_path),
    }
    if bundle.rec_keys_path is not None:
        params["Rec.rec_keys_path"] = str(bundle.rec_keys_path)

    instance = RapidOCR(params=params)
    _RAPIDOCR_SESSION_CACHE[cache_key] = instance
    return instance


class OfflineRapidOcrEngine:
    """Strictly offline CPU RapidOCR (ONNXRuntime) wrapper with SHA-256 verification."""

    def __init__(
        self,
        *,
        manifest_path: Path | None = None,
        model_dir: Path | None = None,
    ) -> None:
        self._bundle = verify_ocr_model_bundle(
            manifest_path=manifest_path,
            model_dir=model_dir,
        )
        self._rapidocr = _get_or_create_rapidocr_instance(self._bundle)

    @property
    def bundle(self) -> VerifiedOcrModelBundle:
        return self._bundle

    @property
    def engine_name(self) -> str:
        return self._bundle.engine

    @property
    def model_bundle_sha256(self) -> str:
        return self._bundle.bundle_sha256

    def ocr_image(self, image: Any) -> OcrPageOutput:
        """Run offline CPU RapidOCR on a PIL Image or RGB numpy ndarray."""
        if isinstance(image, np.ndarray):
            img_array = image
        elif hasattr(image, "convert"):
            img_array = np.asarray(image.convert("RGB"))
        else:
            img_array = np.asarray(image)

        raw_result = self._rapidocr(img_array)
        boxes_raw = getattr(raw_result, "boxes", None)
        txts_raw = getattr(raw_result, "txts", None)
        scores_raw = getattr(raw_result, "scores", None)

        parsed_boxes: list[OcrTextBox] = []
        if boxes_raw is not None and txts_raw is not None and scores_raw is not None:
            for raw_box, raw_txt, raw_score in zip(boxes_raw, txts_raw, scores_raw, strict=False):
                text = str(raw_txt).strip()
                if not text:
                    continue
                conf = float(raw_score)
                if not math.isfinite(conf):
                    continue
                clamped_conf = min(1.0, max(0.0, conf))
                pts = tuple((float(pt[0]), float(pt[1])) for pt in raw_box)
                if len(pts) < 4:
                    continue
                parsed_boxes.append(
                    OcrTextBox(polygon=pts, text=text, confidence=clamped_conf)
                )

        if parsed_boxes:
            confs = [b.confidence for b in parsed_boxes]
            mean_conf: float | None = round(sum(confs) / len(confs), 6)
            min_conf: float | None = round(min(confs), 6)
        else:
            mean_conf = None
            min_conf = None

        return OcrPageOutput(
            boxes=tuple(parsed_boxes),
            engine_name=self.engine_name,
            model_bundle_sha256=self.model_bundle_sha256,
            mean_confidence=mean_conf,
            min_confidence=min_conf,
            offline_verified=True,
        )


def get_default_offline_ocr_engine(
    *,
    manifest_path: Path | None = None,
    model_dir: Path | None = None,
) -> OfflineRapidOcrEngine:
    """Return a SHA-256-verified OfflineRapidOcrEngine (reuses verified ONNX sessions)."""
    return OfflineRapidOcrEngine(manifest_path=manifest_path, model_dir=model_dir)


def render_pdf_pages_for_ocr(
    pdf_path: str | Path,
    page_numbers: Sequence[int],
    *,
    dpi: int = DEFAULT_OCR_RENDER_DPI,
) -> dict[int, Any]:
    """Render selected 1-indexed PDF pages to PIL images via pypdfium2 at `dpi`."""
    scale = dpi / 72.0
    images: dict[int, Any] = {}
    pdf_doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(pdf_doc)
        for page_num in page_numbers:
            if page_num < 1 or page_num > total_pages:
                raise PdfExtractionError(
                    f"Requested page {page_num} is out of bounds for {total_pages}-page PDF.",
                    needs_human_review=True,
                )
            page = pdf_doc[page_num - 1]
            bitmap = page.render(scale=scale)
            try:
                images[page_num] = bitmap.to_pil()
            finally:
                bitmap.close()
                page.close()
    finally:
        pdf_doc.close()
    return images


def reconstruct_spatial_rows(
    boxes: Sequence[OcrTextBox],
    *,
    y_tolerance_ratio: float = 0.55,
    column_gap_ratio: float = 0.85,
) -> tuple[ReconstructedOcrRow, ...]:
    """Cluster RapidOCR 4-point polygon boxes into deterministic visual rows and cells."""
    valid = [b for b in boxes if b.text.strip()]
    if not valid:
        return ()

    heights = [b.height for b in valid]
    median_h = float(np.median(np.array(heights, dtype=np.float64)))
    y_tol = max(4.0, y_tolerance_ratio * median_h)
    col_gap_tol = max(10.0, column_gap_ratio * median_h)

    ordered = sorted(valid, key=lambda b: (b.y_center, b.x_min))
    raw_clusters: list[list[OcrTextBox]] = []
    cluster_y_means: list[float] = []

    for box in ordered:
        placed = False
        for idx, mean_y in enumerate(cluster_y_means):
            if abs(box.y_center - mean_y) <= y_tol:
                raw_clusters[idx].append(box)
                cluster_y_means[idx] = sum(b.y_center for b in raw_clusters[idx]) / len(
                    raw_clusters[idx]
                )
                placed = True
                break
        if not placed:
            raw_clusters.append([box])
            cluster_y_means.append(box.y_center)

    # Sort visual rows top-to-bottom
    indexed_clusters = sorted(
        zip(cluster_y_means, raw_clusters, strict=True),
        key=lambda item: item[0],
    )

    rows: list[ReconstructedOcrRow] = []
    for row_y, cluster in indexed_clusters:
        left_to_right = sorted(cluster, key=lambda b: b.x_min)
        cells: list[str] = []
        x_bounds: list[tuple[float, float]] = []
        curr_texts: list[str] = [left_to_right[0].text.strip()]
        curr_x_min = left_to_right[0].x_min
        curr_x_max = left_to_right[0].x_max

        for nxt in left_to_right[1:]:
            gap = nxt.x_min - curr_x_max
            if gap > col_gap_tol:
                cells.append(" ".join(curr_texts))
                x_bounds.append((curr_x_min, curr_x_max))
                curr_texts = [nxt.text.strip()]
                curr_x_min = nxt.x_min
                curr_x_max = nxt.x_max
            else:
                curr_texts.append(nxt.text.strip())
                curr_x_max = max(curr_x_max, nxt.x_max)

        cells.append(" ".join(curr_texts))
        x_bounds.append((curr_x_min, curr_x_max))

        confs = [b.confidence for b in left_to_right]
        text_line = "  ".join(re.sub(r"\s+", " ", c).strip() for c in cells if c.strip())
        rows.append(
            ReconstructedOcrRow(
                cells=tuple(cells),
                text_line=text_line,
                min_confidence=round(min(confs), 6),
                mean_confidence=round(sum(confs) / len(confs), 6),
                y_center=round(row_y, 2),
                x_bounds=tuple(x_bounds),
            )
        )

    return tuple(rows)


def reconstruct_spatial_table(
    rows: Sequence[ReconstructedOcrRow],
) -> tuple[list[list[str]], list[tuple[float, float]]]:
    """Project X-intervals across multi-cell OCR rows into an aligned 2D table.

    Returns ``(table_rows, row_confidences)`` where each confidence entry is
    ``(min_confidence, mean_confidence)`` aligned with ``table_rows``.
    """
    multi_rows = [r for r in rows if len(r.cells) >= 2]
    if len(multi_rows) < 2:
        return [], []

    # Collect cell X-intervals from multi-cell rows and merge overlapping intervals into columns.
    intervals: list[tuple[float, float]] = [
        bound for row in multi_rows for bound in row.x_bounds
    ]
    intervals.sort(key=lambda b: (b[0], b[1]))

    col_spans: list[list[float]] = []
    for x0, x1 in intervals:
        if not col_spans:
            col_spans.append([x0, x1])
            continue
        prev = col_spans[-1]
        # Merge if intervals overlap or nearly overlap (within 8 px)
        if x0 <= prev[1] + 8.0:
            prev[1] = max(prev[1], x1)
        else:
            col_spans.append([x0, x1])

    if len(col_spans) < 2:
        return [], []

    col_centers = [0.5 * (c[0] + c[1]) for c in col_spans]
    table_rows: list[list[str]] = []
    row_confs: list[tuple[float, float]] = []

    for row in multi_rows:
        grid_row = [""] * len(col_spans)
        for cell_text, (cx0, cx1) in zip(row.cells, row.x_bounds, strict=True):
            cell_center = 0.5 * (cx0 + cx1)
            best_col = min(
                range(len(col_centers)),
                key=lambda idx: abs(col_centers[idx] - cell_center),
            )
            if grid_row[best_col]:
                grid_row[best_col] = f"{grid_row[best_col]} {cell_text}".strip()
            else:
                grid_row[best_col] = cell_text
        table_rows.append(grid_row)
        row_confs.append((row.min_confidence, row.mean_confidence))

    return table_rows, row_confs
