"""Source page rasterization to PNG (EXIF-corrected images and PDFs)."""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from ocrtool.preprocess import SUPPORTED_IMAGE_EXTS, SUPPORTED_PDF_EXTS


class SourceRenderError(RuntimeError):
    """Raised when a source PDF or image is corrupt or unreadable while rendering a page."""


def render_source_page_to_png(
    src_path: Path,
    page_no: int,
    out_path: Path,
    *,
    dpi: int = 180,
) -> None:
    """Render a single 1-indexed page from an image or PDF to out_path as PNG."""
    ext = src_path.suffix.lower()
    if ext in SUPPORTED_IMAGE_EXTS:
        if page_no != 1:
            raise IndexError(f"Image source has only 1 page (requested {page_no})")
        try:
            with Image.open(str(src_path)) as img:
                oriented = ImageOps.exif_transpose(img)
                try:
                    oriented.convert("RGB").save(str(out_path), "PNG")
                finally:
                    if oriented is not img:
                        oriented.close()
        except (OSError, ValueError) as exc:
            raise SourceRenderError(
                f"Cannot render page {page_no}: source image is corrupt or unreadable ({exc})"
            ) from exc
        return

    if ext in SUPPORTED_PDF_EXTS:
        try:
            pdf = pdfium.PdfDocument(str(src_path))
        except (pdfium.PdfiumError, OSError) as exc:
            raise SourceRenderError(
                f"Cannot render page {page_no}: source PDF is corrupt or unreadable ({exc})"
            ) from exc
        try:
            total = len(pdf)
            if page_no > total:
                raise IndexError(f"Page {page_no} out of range (1..{total})")
            try:
                page = pdf[page_no - 1]
                try:
                    pil_img = page.render(scale=dpi / 72.0).to_pil().convert("RGB")
                    pil_img.save(str(out_path), "PNG")
                finally:
                    page.close()
            except (pdfium.PdfiumError, OSError) as exc:
                raise SourceRenderError(
                    f"Cannot render page {page_no}: source PDF is corrupt or unreadable ({exc})"
                ) from exc
        finally:
            pdf.close()
        return

    raise ValueError(f"Unsupported source extension: {ext}")
