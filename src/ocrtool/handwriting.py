"""Handwriting extraction pipeline: preprocessing, RapidOCR line finding, and Vision LLM reading."""

from __future__ import annotations

import base64
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import pypdfium2 as pdfium

import ocrtool.llm as _llm_pkg
import ocrtool.llm.client as _llm_client
from ocrtool.confidence import _finite_unit_score, get_rapidocr_reader
from ocrtool.config import DEFAULT_LOW_CONF_THRESHOLD, DEFAULT_OLLAMA_URL, DEFAULT_VISION_MODEL
from ocrtool.export import export_all
from ocrtool.geometry import _map_bbox_working_to_source, _to_schema_bbox
from ocrtool.llm.client import (
    OllamaOutOfMemoryError,
    OllamaRequestError,
    OllamaResponseError,
    OllamaTimeoutError,
    call_ollama_vision,
    is_oom_error_message,
    preflight_vision_model,
)
from ocrtool.preprocess import (
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_PDF_EXTS,
    PagePreprocessMeta,
    _read_image_unicode,
    enhance_page_full,
    parse_page_range,
)
from ocrtool.schemas import (
    DocumentElement,
    DocumentElements,
    EngineInfo,
    ExtractionMode,
    PageInfo,
)

_ORIG_VISION_FN = call_ollama_vision


@dataclass
class _RawLine:
    x0: float
    y0: float
    x1: float
    y1: float
    ocr_text: str
    ocr_score: float | None

    @property
    def cy(self) -> float:
        return 0.5 * (self.y0 + self.y1)

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)


def resolve_mode(mode: str | None, photo: bool = False) -> ExtractionMode:
    """Resolve effective extraction mode, letting an explicit mode override legacy photo."""
    if mode is not None and str(mode).strip():
        clean = str(mode).strip().lower()
        if clean not in ("document", "photo", "handwriting"):
            raise ValueError(
                f"Unsupported extraction mode: {mode!r}. Expected document, photo, or handwriting."
            )
        return clean  # type: ignore[return-value]
    return "photo" if photo else "document"


def norm_for_agreement(text: str) -> str:
    """Normalize text for vision/OCR agreement comparison (lowercase alphanumeric only)."""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def compute_vision_agreement(ocr_text: str, vlm_text: str) -> float:
    """Compute SequenceMatcher agreement ratio on normalized OCR and vision strings."""
    a = norm_for_agreement(ocr_text)
    b = norm_for_agreement(vlm_text)
    if not a and not b:
        return 1.0
    return round(SequenceMatcher(None, a, b).ratio(), 4)


def is_hallucinated_vlm_reply(ocr_text: str, vlm_text: str) -> bool:
    """Return True when a vision reply is empty or far longer than OCR text."""
    if not (vlm_text or "").strip():
        return True
    return len(norm_for_agreement(vlm_text)) > 2 * len(norm_for_agreement(ocr_text)) + 12


def _group_lines_reading_order(lines: list[_RawLine]) -> list[list[_RawLine]]:
    """Group line boxes into visual lines (0.6 * median height) sorted top-to-bottom, L-to-R."""
    if not lines:
        return []
    med_h = statistics.median(line.height for line in lines)
    y_tol = max(4.0, 0.6 * med_h)

    sorted_y = sorted(lines, key=lambda ln: (ln.cy, ln.x0))
    groups: list[list[_RawLine]] = []
    group_centers: list[float] = []

    for line in sorted_y:
        if groups and abs(line.cy - group_centers[-1]) <= y_tol:
            groups[-1].append(line)
            group_centers[-1] = sum(item.cy for item in groups[-1]) / len(groups[-1])
        else:
            groups.append([line])
            group_centers.append(line.cy)

    for grp in groups:
        grp.sort(key=lambda ln: ln.x0)
    return groups


def _crop_line_to_b64_png(
    bgr: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> str:
    """Crop a single line box with padding (~25% height, >= 6 px) and encode as base64 PNG."""
    img_h, img_w = bgr.shape[:2]
    pad = max(6, int(round(0.25 * max(1.0, y1 - y0))))
    cx0 = max(0, int(round(x0)) - pad)
    cy0 = max(0, int(round(y0)) - pad)
    cx1 = min(img_w, int(round(x1)) + pad)
    cy1 = min(img_h, int(round(y1)) + pad)
    if cx1 <= cx0 or cy1 <= cy0:
        crop = bgr
    else:
        crop = bgr[cy0:cy1, cx0:cx1]
    ok, buf = cv2.imencode(".png", crop)
    if not ok:
        raise RuntimeError("Failed to encode line crop as PNG")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _extract_rapidocr_lines(reader: Any, working_bgr: np.ndarray) -> list[_RawLine]:
    """Run RapidOCR on working_bgr and convert polygons to clipped _RawLine entries."""
    img_h, img_w = working_bgr.shape[:2]
    res = reader(working_bgr)
    boxes = getattr(res, "boxes", None)
    txts = getattr(res, "txts", None)
    scores = getattr(res, "scores", None)
    if boxes is None or txts is None or scores is None:
        return []

    lines: list[_RawLine] = []
    for box, txt, score in zip(boxes, txts, scores):
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        x0 = max(0.0, min(xs))
        y0 = max(0.0, min(ys))
        x1 = min(float(img_w), max(xs))
        y1 = min(float(img_h), max(ys))
        if x1 <= x0 or y1 <= y0:
            continue
        lines.append(
            _RawLine(
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                ocr_text=str(txt).strip(),
                ocr_score=_finite_unit_score(score),
            )
        )
    return lines


def _prepare_handwriting_pages(
    input_path: Path,
    *,
    preprocess: bool,
    dpi: int,
    pages: list[int] | None,
    rapidocr_dir: Path,
) -> list[tuple[np.ndarray, PagePreprocessMeta]]:
    """Load and preprocess selected image/PDF pages using photo-mode normalization."""
    ext = input_path.suffix.lower()
    if ext not in SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS:
        raise ValueError(f"Unsupported input format: {input_path.suffix}")

    if ext in SUPPORTED_IMAGE_EXTS:
        if pages is not None and pages != [1]:
            raise ValueError(
                f"Page selection {pages} is invalid for single-page image {input_path.name}."
            )
        t0 = time.perf_counter()
        bgr = _read_image_unicode(input_path)
        src_h, src_w = bgr.shape[:2]
        if not preprocess:
            meta = PagePreprocessMeta(
                page=1,
                preprocessed=False,
                skew_angle_deg=0.0,
                elapsed_sec=0.0,
                rotation_deg=0,
                working_page=1,
                source_width=float(src_w),
                source_height=float(src_h),
                raster_width=src_w,
                raster_height=src_h,
            )
            return [(bgr, meta)]

        enhanced, skew_angle, rot_deg = enhance_page_full(
            bgr,
            photo=True,
            detect_orientation=True,
            rapidocr_dir=rapidocr_dir,
        )
        elapsed = round(time.perf_counter() - t0, 4)
        meta = PagePreprocessMeta(
            page=1,
            preprocessed=True,
            skew_angle_deg=skew_angle,
            elapsed_sec=elapsed,
            rotation_deg=rot_deg,
            working_page=1,
            source_width=float(src_w),
            source_height=float(src_h),
            raster_width=int(enhanced.shape[1]),
            raster_height=int(enhanced.shape[0]),
        )
        return [(enhanced, meta)]

    src_pdf = pdfium.PdfDocument(str(input_path))
    try:
        num_pages = len(src_pdf)
        if num_pages == 0:
            raise ValueError(f"PDF has no pages: {input_path}")
        if pages is not None:
            for pno in pages:
                if pno < 1 or pno > num_pages:
                    raise ValueError(
                        f"Page {pno} out of bounds for PDF with {num_pages} page(s)."
                    )
            selected_indices = [p - 1 for p in pages]
        else:
            selected_indices = list(range(num_pages))

        scale = dpi / 72.0
        prepared: list[tuple[np.ndarray, PagePreprocessMeta]] = []
        for pos, idx in enumerate(selected_indices):
            t0 = time.perf_counter()
            page = src_pdf[idx]
            try:
                src_w, src_h = page.get_size()
                pil_rgb = page.render(scale=scale).to_pil().convert("RGB")
            finally:
                page.close()
            bgr = cv2.cvtColor(np.array(pil_rgb), cv2.COLOR_RGB2BGR)
            if preprocess:
                working, skew_angle, rot_deg = enhance_page_full(
                    bgr,
                    photo=True,
                    detect_orientation=True,
                    rapidocr_dir=rapidocr_dir,
                )
            else:
                working, skew_angle, rot_deg = bgr, 0.0, 0
            elapsed = round(time.perf_counter() - t0, 4)
            prepared.append(
                (
                    working,
                    PagePreprocessMeta(
                        page=idx + 1,
                        preprocessed=preprocess,
                        skew_angle_deg=skew_angle,
                        elapsed_sec=elapsed,
                        rotation_deg=rot_deg,
                        working_page=pos + 1,
                        source_width=float(src_w),
                        source_height=float(src_h),
                        raster_width=int(working.shape[1]),
                        raster_height=int(working.shape[0]),
                    ),
                )
            )
        return prepared
    finally:
        src_pdf.close()


def _resolve_vision_callable() -> tuple[Callable[..., tuple[str, dict[str, Any]]], bool]:
    """Return active vision callable and whether it has been monkeypatched for tests."""
    if call_ollama_vision is not _ORIG_VISION_FN:
        return call_ollama_vision, True
    if _llm_pkg.call_ollama_vision is not _ORIG_VISION_FN:
        return _llm_pkg.call_ollama_vision, True
    return _llm_client.call_ollama_vision, False


def _add_note(notes: list[str], note: str) -> None:
    if note not in notes:
        notes.append(note)


def _unavailable_note(reason: str) -> str:
    return (
        f"Handwriting model unavailable ({reason}) \u2014 "
        "showing basic OCR text, which is often wrong for handwriting."
    )


def extract_handwriting_document(
    input_path: Path,
    out_dir: Path,
    *,
    preprocess: bool = True,
    models_dir: Path | None = None,
    dpi: int = 250,
    pages: str | list[int] | None = None,
    crops: bool = False,
    vision_model: str = DEFAULT_VISION_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    on_model_error: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Run handwriting line detection via RapidOCR + per-line Ollama vision transcription."""
    from ocrtool.extract import _enforce_offline_env, resolve_models_dir

    resolved_models = resolve_models_dir(models_dir)
    _enforce_offline_env(resolved_models)
    rapidocr_dir = resolved_models / "docling" / "RapidOcr"

    selected_pages = (
        parse_page_range(pages) if isinstance(pages, str) else pages
    )
    t_total_start = time.perf_counter()

    prepared_pages = _prepare_handwriting_pages(
        input_path,
        preprocess=preprocess,
        dpi=dpi,
        pages=selected_pages,
        rapidocr_dir=rapidocr_dir,
    )
    reader = get_rapidocr_reader(rapidocr_dir)

    vision_fn, is_patched = _resolve_vision_callable()
    notes: list[str] = []
    vision_disabled = False
    if not is_patched:
        preflight_err = preflight_vision_model(vision_model, ollama_url=ollama_url)
        if preflight_err is not None:
            vision_disabled = True
            _add_note(notes, _unavailable_note(preflight_err))
            if on_model_error is not None and is_oom_error_message(preflight_err):
                on_model_error(vision_model, preflight_err)

    elements: list[DocumentElement] = []
    pages_info: list[PageInfo] = []
    page_md_blocks: list[str] = []
    used_vision = False
    used_fallback = False
    elem_counter = 0

    t_extract_start = time.perf_counter()
    for working_bgr, pm in prepared_pages:
        t_page_start = time.perf_counter()
        work_h, work_w = working_bgr.shape[:2]
        raw_lines = _extract_rapidocr_lines(reader, working_bgr)
        grouped_lines = _group_lines_reading_order(raw_lines)

        page_group_texts: list[str] = []
        page_confs: list[float] = []
        low_conf_count = 0

        for grp in grouped_lines:
            grp_texts: list[str] = []
            for ln in grp:
                elem_counter += 1
                work_bbox = _to_schema_bbox(
                    ln.x0, ln.y0, ln.x1, ln.y1, float(work_w), float(work_h)
                )
                src_bbox = _map_bbox_working_to_source(
                    work_bbox, float(work_w), float(work_h), pm
                )

                vlm_text: str | None = None
                if not vision_disabled:
                    crop_b64 = _crop_line_to_b64_png(
                        working_bgr, ln.x0, ln.y0, ln.x1, ln.y1
                    )
                    try:
                        vlm_text, _ = vision_fn(
                            crop_b64,
                            model=vision_model,
                            ollama_url=ollama_url,
                        )
                    except OllamaOutOfMemoryError as exc:
                        vision_disabled = True
                        _add_note(notes, _unavailable_note(f"out of memory: {exc}"))
                        if on_model_error is not None:
                            on_model_error(vision_model, str(exc))
                    except RuntimeError as exc:
                        msg = str(exc)
                        if isinstance(exc, OllamaRequestError) and not (
                            "404" in msg or "capabilities" in msg.lower()
                        ):
                            _add_note(notes, _unavailable_note(msg))
                            if is_oom_error_message(msg) and on_model_error is not None:
                                vision_disabled = True
                                on_model_error(vision_model, msg)
                        elif isinstance(exc, (OllamaTimeoutError, OllamaResponseError)):
                            _add_note(notes, _unavailable_note(msg))
                        else:
                            vision_disabled = True
                            _add_note(notes, _unavailable_note(msg))

                if vlm_text is not None:
                    used_vision = True
                    rejected = is_hallucinated_vlm_reply(ln.ocr_text, vlm_text)
                    final_text = ln.ocr_text if rejected else vlm_text
                    agreement = compute_vision_agreement(ln.ocr_text, vlm_text)
                    text_source = "vision_llm"
                    conf_source = "vision_agreement"
                    conf_val: float | None = agreement
                    conf_min: float | None = agreement
                else:
                    used_fallback = True
                    rejected = False
                    final_text = ln.ocr_text
                    text_source = "ocr"
                    conf_source = "rapidocr_fallback"
                    conf_val = ln.ocr_score
                    conf_min = ln.ocr_score

                if conf_val is not None:
                    page_confs.append(conf_val)
                    if conf_val < DEFAULT_LOW_CONF_THRESHOLD:
                        low_conf_count += 1

                grp_texts.append(final_text)
                elements.append(
                    DocumentElement(
                        id=f"E{elem_counter:04d}",
                        type="paragraph",
                        text=final_text,
                        page=pm.page,
                        bbox=src_bbox,
                        bbox_working=work_bbox,
                        ocr_confidence=conf_val,
                        ocr_confidence_min=conf_min,
                        text_source=text_source,  # type: ignore[arg-type]
                        confidence_source=conf_source,  # type: ignore[arg-type]
                        is_handwritten=True,
                        ocr_text=ln.ocr_text,
                        vlm_rejected=rejected,
                    )
                )
            if grp_texts:
                page_group_texts.append(" ".join(grp_texts))

        if page_group_texts:
            page_md_blocks.append("\n".join(page_group_texts))

        page_score = (
            round(sum(page_confs) / len(page_confs), 4) if page_confs else None
        )
        pages_info.append(
            PageInfo(
                page=pm.page,
                width=float(pm.source_width or work_w),
                height=float(pm.source_height or work_h),
                preprocessed=pm.preprocessed,
                rotation_deg=pm.rotation_deg,
                skew_angle_deg=pm.skew_angle_deg,
                page_ocr_score=page_score,
                low_confidence_count=low_conf_count,
                has_handwriting=True,
                timings_sec={
                    "preprocess": pm.elapsed_sec,
                    "extract_est": round(time.perf_counter() - t_page_start, 4),
                },
            )
        )

    extract_total = round(time.perf_counter() - t_extract_start, 4)
    if used_vision and used_fallback:
        conf_tier = "mixed"
    elif used_vision:
        conf_tier = "vision_agreement"
    elif used_fallback:
        conf_tier = "rapidocr_fallback"
    else:
        conf_tier = "none"

    markdown_text = "\n\n---\n\n".join(page_md_blocks)
    preprocess_total = round(sum(pm.elapsed_sec for _, pm in prepared_pages), 4)
    num_pages = max(1, len(pages_info))
    total_before_export = time.perf_counter() - t_total_start

    doc_elements = DocumentElements(
        schema_version="1.3",
        source_file=input_path.name,
        source_path=str(input_path.resolve()),
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        engine=EngineInfo(
            name="handwriting-vision",
            version="1.0",
            ocr_engine="rapidocr-onnxruntime",
            preprocessed=any(pm.preprocessed for _, pm in prepared_pages),
            photo_mode=True,
            mode="handwriting",
            table_mode="fast",
            confidence_tier=conf_tier,  # type: ignore[arg-type]
            notes=notes,
        ),
        pages=pages_info,
        timings_sec={
            "preprocess_total": preprocess_total,
            "extract_total": extract_total,
            "confidence_map_total": 0.0,
            "export_total": 0.0,
            "total": round(total_before_export, 4),
            "sec_per_page": round(total_before_export / num_pages, 4),
        },
        elements=elements,
    )

    paths, export_sec = export_all(doc_elements, markdown_text, out_dir)
    if crops:
        from ocrtool.crops import generate_element_crops

        generate_element_crops(input_path, doc_elements, out_dir)
        paths["crops_dir"] = out_dir / "crops"

    total_elapsed = round(time.perf_counter() - t_total_start, 4)
    doc_elements.timings_sec["export_total"] = export_sec
    doc_elements.timings_sec["total"] = total_elapsed
    doc_elements.timings_sec["sec_per_page"] = round(total_elapsed / num_pages, 4)
    paths["elements"].write_text(doc_elements.model_dump_json(indent=2), encoding="utf-8")

    return {
        "doc_elements": doc_elements,
        "markdown": markdown_text,
        "paths": paths,
    }
