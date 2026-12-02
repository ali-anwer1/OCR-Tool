"""Two-tier per-element OCR confidence mapping and RapidOCR fallback."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ocrtool.geometry import _box_area, _clamp01  # noqa: F401
from ocrtool.preprocess import render_pages_to_images
from ocrtool.schemas import BBox, TextSource

_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_CACHE: dict[str, Any] = {}


def get_rapidocr_reader(rapidocr_dir: Path) -> Any:
    """Return a cached RapidOCR ONNX reader initialized from rapidocr_dir."""
    key = str(rapidocr_dir.resolve())
    with _RAPIDOCR_LOCK:
        cached = _RAPIDOCR_CACHE.get(key)
        if cached is not None:
            return cached

        from rapidocr import RapidOCR
        from rapidocr.utils.typings import EngineType

        params = {
            "Global.log_level": "warning",
            "EngineConfig.onnxruntime.intra_op_num_threads": 8,
            "EngineConfig.onnxruntime.use_cuda": False,
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Cls.engine_type": EngineType.ONNXRUNTIME,
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Det.model_path": str(rapidocr_dir / "PP-OCRv6_det_small.onnx"),
            "Cls.model_path": str(rapidocr_dir / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
            "Rec.model_path": str(rapidocr_dir / "PP-OCRv6_rec_small.onnx"),
        }
        reader = RapidOCR(params=params)
        _RAPIDOCR_CACHE[key] = reader
        return reader


def _finite_unit_score(value: Any) -> float | None:
    """Return a finite score clamped to [0.0, 1.0], or None for NaN/inf/missing."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(max(0.0, min(1.0, f)), 4)


@dataclass
class _NormCell:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    confidence: float | None
    from_ocr: bool


def _match_confidence(
    elem_bbox: BBox,
    cells: list[_NormCell],
) -> tuple[float | None, float | None, TextSource]:
    """Spatially join low-level OCR/PDF TextCells onto an element's bounding box."""
    if not cells:
        return None, None, "unknown"

    ex0, ey0, ex1, ey1 = elem_bbox.x0, elem_bbox.y0, elem_bbox.x1, elem_bbox.y1
    elem_area = _box_area(ex0, ey0, ex1, ey1)

    matched_ocr: list[_NormCell] = []
    matched_pdf: list[_NormCell] = []

    for c in cells:
        ix0 = max(ex0, c.x0)
        iy0 = max(ey0, c.y0)
        ix1 = min(ex1, c.x1)
        iy1 = min(ey1, c.y1)
        inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)

        cx = 0.5 * (c.x0 + c.x1)
        cy = 0.5 * (c.y0 + c.y1)
        center_inside = (ex0 - 2.0 <= cx <= ex1 + 2.0) and (ey0 - 2.0 <= cy <= ey1 + 2.0)

        cell_area = _box_area(c.x0, c.y0, c.x1, c.y1)
        min_area = min(elem_area, cell_area)
        overlap_ratio = (inter / min_area) if min_area > 0 else 0.0

        if center_inside or overlap_ratio >= 0.30:
            if c.from_ocr:
                matched_ocr.append(c)
            else:
                matched_pdf.append(c)

    if matched_ocr:
        source: TextSource = "hybrid" if matched_pdf else "ocr"
        scored = [(c, c.confidence) for c in matched_ocr if c.confidence is not None]
        if not scored:
            return None, None, source
        weights = [max(1, len(c.text.strip())) for c, _ in scored]
        weighted_sum = sum(score * w for (_, score), w in zip(scored, weights))
        mean_conf = _finite_unit_score(weighted_sum / sum(weights))
        min_conf = _finite_unit_score(min(score for _, score in scored))
        if mean_conf is not None and min_conf is not None and mean_conf < min_conf:
            mean_conf = min_conf
        return mean_conf, min_conf, source

    if matched_pdf:
        return 1.0, 1.0, "native_pdf"

    return None, None, "unknown"


def _run_rapidocr_fallback_on_pages(
    working_path: Path,
    pages_needed: set[int],
    page_dims: dict[int, tuple[float, float]],
    rapidocr_dir: Path,
) -> dict[int, list[_NormCell]]:
    """Tier 2 fallback: run RapidOCR ONNX directly on pages lacking cell confidences."""
    reader = get_rapidocr_reader(rapidocr_dir)
    images = render_pages_to_images(working_path, dpi=200)
    fallback_cells: dict[int, list[_NormCell]] = {}

    for page_no in sorted(pages_needed):
        idx = page_no - 1
        if idx < 0 or idx >= len(images):
            continue
        img = images[idx]
        img_h, img_w = img.shape[:2]
        page_w, page_h = page_dims.get(page_no, (float(img_w), float(img_h)))
        sx = page_w / img_w if img_w > 0 else 1.0
        sy = page_h / img_h if img_h > 0 else 1.0

        res = reader(img)
        cells: list[_NormCell] = []
        boxes = getattr(res, "boxes", None)
        txts = getattr(res, "txts", None)
        scores = getattr(res, "scores", None)
        if boxes is not None and txts is not None and scores is not None:
            for box, txt, score in zip(boxes, txts, scores):
                xs = [float(pt[0]) * sx for pt in box]
                ys = [float(pt[1]) * sy for pt in box]
                cells.append(
                    _NormCell(
                        x0=min(xs),
                        y0=min(ys),
                        x1=max(xs),
                        y1=max(ys),
                        text=str(txt),
                        confidence=_finite_unit_score(score),
                        from_ocr=True,
                    )
                )
        fallback_cells[page_no] = cells

    return fallback_cells
