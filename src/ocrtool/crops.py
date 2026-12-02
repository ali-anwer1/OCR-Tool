"""Source-coordinate verification crop rendering for extracted records and elements."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium

from ocrtool.preprocess import (
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_PDF_EXTS,
    _read_image_unicode,
    _write_png_unicode,
)
from ocrtool.schemas import DocumentElements


def resolve_source_file(
    out_dir: Path,
    doc_elements: DocumentElements,
    explicit_source: Path | None = None,
) -> Path:
    """Locate the original source PDF/image for rendering verification crops."""
    if explicit_source is not None:
        if explicit_source.exists():
            return explicit_source
        raise FileNotFoundError(f"Explicit --source file not found: {explicit_source}")

    if doc_elements.source_path:
        cand = Path(doc_elements.source_path)
        if cand.exists():
            return cand

    sibling = out_dir.parent / doc_elements.source_file
    if sibling.exists():
        return sibling

    in_dir = out_dir / doc_elements.source_file
    if in_dir.exists():
        return in_dir

    raise FileNotFoundError(
        f"Could not locate original source file '{doc_elements.source_file}' for --crops. "
        "Pass --source <path-to-original-pdf-or-image>."
    )


def _load_needed_page_images(
    source_path: Path,
    pages: set[int],
    dpi: int = 200,
) -> dict[int, np.ndarray]:
    """Load only the required 1-indexed source pages as BGR numpy arrays."""
    if not pages:
        return {}

    ext = source_path.suffix.lower()
    if ext in SUPPORTED_IMAGE_EXTS:
        img = _read_image_unicode(source_path)
        return {1: img} if 1 in pages else {}

    if ext in SUPPORTED_PDF_EXTS:
        images: dict[int, np.ndarray] = {}
        pdf = pdfium.PdfDocument(str(source_path))
        try:
            scale = dpi / 72.0
            total = len(pdf)
            for pno in sorted(pages):
                if pno < 1 or pno > total:
                    continue
                page = pdf[pno - 1]
                try:
                    pil_img = page.render(scale=scale).to_pil().convert("RGB")
                finally:
                    page.close()
                images[pno] = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
        finally:
            pdf.close()
        return images

    raise ValueError(f"Unsupported source format '{ext}' for crops: {source_path}")


def _crop_from_bboxes(
    img: np.ndarray,
    bboxes: list[dict],
    pad_px: int = 12,
) -> np.ndarray | None:
    """Crop the padded union of normalized bboxes from an image."""
    if img is None or img.size == 0 or not bboxes:
        return None

    img_h, img_w = img.shape[:2]
    x0s: list[float] = []
    y0s: list[float] = []
    x1s: list[float] = []
    y1s: list[float] = []

    for entry in bboxes:
        bbox_dict = entry.get("bbox", entry) if isinstance(entry, dict) else {}
        norm = bbox_dict.get("norm")
        if norm and len(norm) == 4:
            nx0, ny0, nx1, ny1 = [float(v) for v in norm]
            x0s.append(nx0 * img_w)
            y0s.append(ny0 * img_h)
            x1s.append(nx1 * img_w)
            y1s.append(ny1 * img_h)

    if not x0s:
        return None

    left = max(0, int(np.floor(min(x0s))) - pad_px)
    top = max(0, int(np.floor(min(y0s))) - pad_px)
    right = min(img_w, int(np.ceil(max(x1s))) + pad_px)
    bottom = min(img_h, int(np.ceil(max(y1s))) + pad_px)

    if right <= left or bottom <= top:
        return None
    return img[top:bottom, left:right]


def generate_record_crops(
    source_path: Path,
    doc_elements: DocumentElements,
    records: list[Any],
    out_dir: Path,
    prefix: str = "row",
    pad_px: int = 12,
    dpi: int = 200,
) -> list[str | None]:
    """Render padded PNG verification crops for validated records into <out_dir>/crops/."""
    del doc_elements  # normalized coordinates in record.bboxes are already relative to source page
    needed_pages: set[int] = set()
    for rec in records:
        bboxes = getattr(rec, "bboxes", None) or []
        if bboxes:
            first_page = bboxes[0].get("page")
            if first_page is not None:
                needed_pages.add(int(first_page))

    page_imgs = _load_needed_page_images(source_path, needed_pages, dpi=dpi)
    crops_dir = out_dir / "crops"
    rel_paths: list[str | None] = []

    for idx, rec in enumerate(records, start=1):
        bboxes = getattr(rec, "bboxes", None) or []
        if not bboxes:
            rec.crop_file = None
            rel_paths.append(None)
            continue

        target_page = bboxes[0].get("page")
        if target_page is None or int(target_page) not in page_imgs:
            rec.crop_file = None
            rel_paths.append(None)
            continue

        pno = int(target_page)
        page_bboxes = [b for b in bboxes if int(b.get("page", pno)) == pno]
        cropped = _crop_from_bboxes(page_imgs[pno], page_bboxes, pad_px=pad_px)
        if cropped is None:
            rec.crop_file = None
            rel_paths.append(None)
            continue

        filename = f"{prefix}_{idx:04d}.png"
        _write_png_unicode(crops_dir / filename, cropped)
        rel = f"crops/{filename}"
        rec.crop_file = rel
        rel_paths.append(rel)

    return rel_paths


def generate_element_crops(
    source_path: Path,
    doc_elements: DocumentElements,
    out_dir: Path,
    element_ids: list[str] | None = None,
    pad_px: int = 12,
    dpi: int = 200,
) -> dict[str, str]:
    """Render padded PNG verification crops for extracted elements into <out_dir>/crops/."""
    selected = (
        [el for el in doc_elements.elements if el.id in set(element_ids)]
        if element_ids is not None
        else list(doc_elements.elements)
    )
    needed_pages = {el.page for el in selected}
    page_imgs = _load_needed_page_images(source_path, needed_pages, dpi=dpi)
    crops_dir = out_dir / "crops"
    written: dict[str, str] = {}

    for el in selected:
        img = page_imgs.get(el.page)
        if img is None:
            continue
        cropped = _crop_from_bboxes(img, [{"bbox": el.bbox.model_dump()}], pad_px=pad_px)
        if cropped is None:
            continue
        filename = f"{el.id}.png"
        _write_png_unicode(crops_dir / filename, cropped)
        written[el.id] = f"crops/{filename}"

    return written
