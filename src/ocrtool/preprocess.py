"""OpenCV preprocessing module with orientation, illumination cleanup, and page-range support."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps

from ocrtool.config import DEFAULT_MIN_TEXT_CHARS  # noqa: F401 (re-export)

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
SUPPORTED_PDF_EXTS = {".pdf"}

_ORIENTATION_READERS: dict[str, Any] = {}


@dataclass
class PagePreprocessMeta:
    page: int
    preprocessed: bool
    skew_angle_deg: float
    elapsed_sec: float
    rotation_deg: int = 0
    working_page: int = 0
    source_width: float = 0.0
    source_height: float = 0.0
    raster_width: int | None = None
    raster_height: int | None = None


@dataclass
class PreprocessResult:
    source_path: Path
    working_path: Path
    preprocessed: bool
    page_meta: list[PagePreprocessMeta] = field(default_factory=list)
    total_elapsed_sec: float = 0.0


def _read_image_unicode(path: Path) -> np.ndarray:
    """Read an image safely on Windows with EXIF orientation applied."""
    try:
        with Image.open(str(path)) as img:
            oriented = ImageOps.exif_transpose(img)
            try:
                rgb = np.array(oriented.convert("RGB"))
            finally:
                if oriented is not img:
                    oriented.close()
    except Exception as exc:
        raise ValueError(f"Failed to decode image file: {path}") from exc
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _write_png_unicode(path: Path, img_bgr: np.ndarray) -> None:
    """Write a PNG safely on Windows even if the path contains spaces or Unicode."""
    ok, buf = cv2.imencode(".png", img_bgr)
    if not ok:
        raise ValueError(f"Failed to encode PNG for: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(str(path))


def _rotate_binary(binary: np.ndarray, angle_deg: float) -> np.ndarray:
    h, w = binary.shape[:2]
    center = (w / 2.0, h / 2.0)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    return cv2.warpAffine(
        binary,
        mat,
        (w, h),
        flags=cv2.INTER_NEAREST,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )


def estimate_skew_angle(gray: np.ndarray, max_angle: float = 15.0) -> float:
    """Estimate document skew angle in degrees via horizontal projection variance.

    Positive return value means the image should be rotated counter-clockwise by
    that angle in OpenCV `getRotationMatrix2D` to become horizontal.
    Angles smaller than 0.3 degrees are treated as 0.0 to avoid unnecessary resampling.
    """
    h, w = gray.shape[:2]
    if h < 40 or w < 40:
        return 0.0

    max_dim = 900.0
    scale = min(1.0, max_dim / max(h, w))
    if scale < 1.0:
        small = cv2.resize(
            gray,
            (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = gray

    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if int(np.count_nonzero(binary)) < 50:
        return 0.0

    def score_angle(angle: float) -> float:
        rotated = _rotate_binary(binary, angle)
        row_sums = np.sum(rotated, axis=1, dtype=np.float64)
        return float(np.var(row_sums))

    coarse_angles = np.arange(-max_angle, max_angle + 0.01, 1.0)
    best_coarse = float(max(coarse_angles, key=score_angle))

    fine_start = max(-max_angle, best_coarse - 1.0)
    fine_end = min(max_angle, best_coarse + 1.0)
    fine_angles = np.arange(fine_start, fine_end + 0.001, 0.2)
    best_angle = float(max(fine_angles, key=score_angle))

    if abs(best_angle) < 0.3:
        return 0.0
    return round(best_angle, 2)


def deskew_image(img: np.ndarray, angle_deg: float) -> np.ndarray:
    """Rotate image around its center to remove skew, filling borders with white."""
    if abs(angle_deg) < 0.3:
        return img
    h, w = img.shape[:2]
    center = (w / 2.0, h / 2.0)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    border_val = (255, 255, 255) if img.ndim == 3 else 255
    return cv2.warpAffine(
        img,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )


def rotate_90_cw(img: np.ndarray, rotation_deg: int) -> np.ndarray:
    """Rotate an image clockwise by 0, 90, 180, or 270 degrees."""
    rot = rotation_deg % 360
    if rot == 0:
        return img
    if rot == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if rot == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if rot == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    raise ValueError(f"Unsupported gross rotation angle: {rotation_deg}")


def _resolve_rapidocr_dir(rapidocr_dir: Path | None = None) -> Path | None:
    """Locate local RapidOCR ONNX directory without downloading anything."""
    candidates: list[Path] = []
    if rapidocr_dir is not None:
        candidates.append(rapidocr_dir)
    if os.environ.get("OCRTOOL_MODELS_DIR"):
        candidates.append(Path(os.environ["OCRTOOL_MODELS_DIR"]) / "docling" / "RapidOcr")
    candidates.append(Path(__file__).resolve().parents[2] / "models" / "docling" / "RapidOcr")
    candidates.append(Path.cwd() / "models" / "docling" / "RapidOcr")

    for cand in candidates:
        if (
            (cand / "PP-OCRv6_det_small.onnx").exists()
            and (cand / "ch_ppocr_mobile_v2.0_cls_mobile.onnx").exists()
            and (cand / "PP-OCRv6_rec_small.onnx").exists()
        ):
            return cand
    return None


def _get_orientation_reader(rapidocr_dir: Path) -> Any:
    """Return a cached offline RapidOCR instance for gross orientation probing."""
    key = str(rapidocr_dir.resolve())
    reader = _ORIENTATION_READERS.get(key)
    if reader is not None:
        return reader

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
    _ORIENTATION_READERS[key] = reader
    return reader


def detect_gross_orientation(bgr_img: np.ndarray, rapidocr_dir: Path | None = None) -> int:
    """Detect gross clockwise rotation (0, 90, 180, or 270 deg) needed to make page upright."""
    resolved = _resolve_rapidocr_dir(rapidocr_dir)
    if resolved is None:
        return 0

    h, w = bgr_img.shape[:2]
    if h < 40 or w < 40:
        return 0

    max_dim = 960.0
    scale = min(1.0, max_dim / max(h, w))
    if scale < 1.0:
        small = cv2.resize(
            bgr_img,
            (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = bgr_img

    reader = _get_orientation_reader(resolved)
    det_res = reader(small, use_det=True, use_cls=False, use_rec=False)
    boxes = getattr(det_res, "boxes", None)
    if boxes is None or len(boxes) == 0:
        return 0

    horiz_weight = 0.0
    vert_weight = 0.0
    for box in boxes:
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        dx = max(xs) - min(xs)
        dy = max(ys) - min(ys)
        area = dx * dy
        if dx > 1.25 * dy:
            horiz_weight += area
        elif dy > 1.25 * dx:
            vert_weight += area

    if vert_weight > horiz_weight * 1.2:
        candidates: tuple[int, ...] = (90, 270)
    elif horiz_weight > vert_weight * 1.2:
        candidates = (0, 180)
    else:
        candidates = (0, 90, 180, 270)

    scores_by_deg: dict[int, float] = {}
    for deg in candidates:
        rot_img = rotate_90_cw(small, deg)
        rec_res = reader(rot_img, use_det=True, use_cls=False, use_rec=True)
        txts = getattr(rec_res, "txts", None) or ()
        scrs = getattr(rec_res, "scores", None) or ()
        rec_boxes = getattr(rec_res, "boxes", None)
        total = 0.0
        for txt, scr in zip(txts, scrs):
            if scr is None:
                continue
            alnum_len = sum(1 for ch in str(txt) if ch.isalnum())
            if alnum_len > 0:
                total += float(scr) * alnum_len
        if rec_boxes is not None and len(rec_boxes) > 0:
            rot_h = sum(
                1 for b in rec_boxes
                if (max(float(p[0]) for p in b) - min(float(p[0]) for p in b))
                >= (max(float(p[1]) for p in b) - min(float(p[1]) for p in b))
            )
            if rot_h == 0 and total > 0:
                total *= 0.5
        scores_by_deg[deg] = total

    best_deg = max(candidates, key=lambda d: scores_by_deg[d])
    best_score = scores_by_deg[best_deg]

    if 0 in scores_by_deg:
        score_0 = scores_by_deg[0]
        if best_deg != 0 and best_score > score_0 * 1.10 and best_score >= 5.0:
            return best_deg
        return 0

    return best_deg if best_score >= 3.0 else 0


def normalize_illumination(bgr_img: np.ndarray) -> np.ndarray:
    """Flatten uneven lighting/shadows using LAB L-channel background division."""
    h, w = bgr_img.shape[:2]
    if h < 16 or w < 16:
        return bgr_img

    lab = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)

    dw = max(32, w // 4)
    dh = max(32, h // 4)
    l_small = cv2.resize(l_ch, (dw, dh), interpolation=cv2.INTER_AREA)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25))
    bg_small = cv2.morphologyEx(l_small, cv2.MORPH_CLOSE, kernel)
    bg_small = cv2.GaussianBlur(bg_small, (15, 15), 0)
    bg_full = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)

    l_norm = np.clip((l_ch.astype(np.float32) / np.maximum(bg_full, 1.0)) * 245.0, 0.0, 255.0).astype(
        np.uint8
    )
    merged = cv2.merge((l_norm, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def enhance_page(bgr_img: np.ndarray, photo: bool = False) -> tuple[np.ndarray, float]:
    """Apply optional illumination normalization, deskew, denoise, CLAHE, and sharpening."""
    work_bgr = normalize_illumination(bgr_img) if photo else bgr_img
    gray = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2GRAY)
    skew_angle = estimate_skew_angle(gray)
    deskewed = deskew_image(work_bgr, skew_angle)

    denoised = cv2.bilateralFilter(deskewed, d=5, sigmaColor=35, sigmaSpace=35)

    lab = cv2.cvtColor(denoised, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_ch)
    lab_enhanced = cv2.merge((l_enhanced, a_ch, b_ch))
    contrasted = cv2.cvtColor(lab_enhanced, cv2.COLOR_LAB2BGR)

    blurred = cv2.GaussianBlur(contrasted, (0, 0), sigmaX=1.0)
    sharpened = cv2.addWeighted(contrasted, 1.2, blurred, -0.2, 0)
    return sharpened, skew_angle


def enhance_page_full(
    bgr_img: np.ndarray,
    *,
    photo: bool = False,
    detect_orientation: bool = True,
    rapidocr_dir: Path | None = None,
) -> tuple[np.ndarray, float, int]:
    """Detect gross 90-degree orientation, rotate upright, and run enhance_page."""
    rot_deg = 0
    if detect_orientation:
        probe_img = normalize_illumination(bgr_img) if photo else bgr_img
        rot_deg = detect_gross_orientation(probe_img, rapidocr_dir=rapidocr_dir)
    upright = rotate_90_cw(bgr_img, rot_deg)
    enhanced, skew_angle = enhance_page(upright, photo=photo)
    return enhanced, skew_angle, rot_deg


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """Parse a 1-indexed page selection like '1-3,5' into a sorted list of unique page numbers."""
    if total_pages < 1:
        raise ValueError("Document has no pages.")
    raw = spec.strip()
    if not raw:
        raise ValueError("Page range specification cannot be empty.")

    selected: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty token in page range: '{spec}'")
        if "-" in token:
            pieces = token.split("-")
            if len(pieces) != 2 or not pieces[0].strip().isdigit() or not pieces[1].strip().isdigit():
                raise ValueError(f"Invalid page range segment '{token}' in '{spec}'")
            start, end = int(pieces[0].strip()), int(pieces[1].strip())
            if start < 1 or end > total_pages or start > end:
                raise ValueError(
                    f"Page range '{token}' out of bounds for document with {total_pages} page(s)."
                )
            selected.update(range(start, end + 1))
        else:
            if not token.isdigit():
                raise ValueError(f"Invalid page number '{token}' in '{spec}'")
            pno = int(token)
            if pno < 1 or pno > total_pages:
                raise ValueError(
                    f"Page {pno} out of bounds for document with {total_pages} page(s)."
                )
            selected.add(pno)

    if not selected:
        raise ValueError(f"No pages selected from '{spec}'.")
    return sorted(selected)


def render_pages_to_images(path: Path, dpi: int = 200) -> list[np.ndarray]:
    """Render a PDF or load an image file into a list of BGR numpy arrays."""
    ext = path.suffix.lower()
    if ext in SUPPORTED_IMAGE_EXTS:
        return [_read_image_unicode(path)]
    if ext in SUPPORTED_PDF_EXTS:
        images: list[np.ndarray] = []
        pdf = pdfium.PdfDocument(str(path))
        try:
            scale = dpi / 72.0
            for idx in range(len(pdf)):
                page = pdf[idx]
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil().convert("RGB")
                rgb = np.array(pil_img)
                images.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
                page.close()
        finally:
            pdf.close()
        return images
    raise ValueError(f"Unsupported file type '{ext}'. Expected PNG, JPG, or PDF.")


def _page_non_whitespace_chars(page: pdfium.PdfPage) -> int:
    tp = page.get_textpage()
    try:
        txt = tp.get_text_bounded() or ""
    finally:
        tp.close()
    return len("".join(txt.split()))


def preprocess_document(
    input_path: Path,
    work_dir: Path,
    enabled: bool = True,
    dpi: int = 250,
    force_ocr: bool = False,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
    photo: bool = False,
    pages: list[int] | None = None,
    rapidocr_dir: Path | None = None,
) -> PreprocessResult:
    """Preprocess an input PNG/JPG/PDF, skipping PDF pages that already have a text layer."""
    ext = input_path.suffix.lower()
    if ext not in SUPPORTED_IMAGE_EXTS and ext not in SUPPORTED_PDF_EXTS:
        raise ValueError(
            f"Unsupported input format '{ext}' for {input_path.name}. "
            "Supported formats: .png, .jpg, .jpeg, .pdf"
        )

    if ext in SUPPORTED_IMAGE_EXTS:
        if pages is not None and pages != [1]:
            raise ValueError(
                f"Page selection {pages} is invalid for single-page image {input_path.name}."
            )
        bgr = _read_image_unicode(input_path)
        img_h, img_w = bgr.shape[:2]
        if not enabled:
            return PreprocessResult(
                source_path=input_path,
                working_path=input_path,
                preprocessed=False,
                page_meta=[
                    PagePreprocessMeta(
                        page=1,
                        preprocessed=False,
                        skew_angle_deg=0.0,
                        elapsed_sec=0.0,
                        rotation_deg=0,
                        working_page=1,
                        source_width=float(img_w),
                        source_height=float(img_h),
                    )
                ],
                total_elapsed_sec=0.0,
            )

        work_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        enhanced, skew_angle, rot_deg = enhance_page_full(
            bgr,
            photo=photo,
            detect_orientation=True,
            rapidocr_dir=rapidocr_dir,
        )
        out_img_path = work_dir / f"{input_path.stem}_preprocessed.png"
        _write_png_unicode(out_img_path, enhanced)
        elapsed = round(time.perf_counter() - t0, 4)
        return PreprocessResult(
            source_path=input_path,
            working_path=out_img_path,
            preprocessed=True,
            page_meta=[
                PagePreprocessMeta(
                    page=1,
                    preprocessed=True,
                    skew_angle_deg=skew_angle,
                    elapsed_sec=elapsed,
                    rotation_deg=rot_deg,
                    working_page=1,
                    source_width=float(img_w),
                    source_height=float(img_h),
                    raster_width=int(enhanced.shape[1]),
                    raster_height=int(enhanced.shape[0]),
                )
            ],
            total_elapsed_sec=elapsed,
        )

    # PDF handling: inspect per-page text layer on selected pages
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

        is_subset = selected_indices != list(range(num_pages))

        page_sizes: dict[int, tuple[float, float]] = {}
        needs_pre: dict[int, bool] = {}
        for idx in selected_indices:
            page = src_pdf[idx]
            try:
                pw, ph = page.get_size()
                page_sizes[idx] = (float(pw), float(ph))
                if not enabled:
                    needs_pre[idx] = False
                elif force_ocr:
                    needs_pre[idx] = True
                else:
                    needs_pre[idx] = _page_non_whitespace_chars(page) < min_text_chars
            finally:
                page.close()

        if not any(needs_pre.values()):
            meta = [
                PagePreprocessMeta(
                    page=idx + 1,
                    preprocessed=False,
                    skew_angle_deg=0.0,
                    elapsed_sec=0.0,
                    rotation_deg=0,
                    working_page=pos + 1,
                    source_width=page_sizes[idx][0],
                    source_height=page_sizes[idx][1],
                )
                for pos, idx in enumerate(selected_indices)
            ]
            if not is_subset:
                return PreprocessResult(
                    source_path=input_path,
                    working_path=input_path,
                    preprocessed=False,
                    page_meta=meta,
                    total_elapsed_sec=0.0,
                )

            work_dir.mkdir(parents=True, exist_ok=True)
            subset_pdf_path = work_dir / f"{input_path.stem}_subset.pdf"
            dest_pdf = pdfium.PdfDocument.new()
            try:
                dest_pdf.import_pages(src_pdf, pages=selected_indices)
                dest_pdf.save(str(subset_pdf_path))
            finally:
                dest_pdf.close()
            return PreprocessResult(
                source_path=input_path,
                working_path=subset_pdf_path,
                preprocessed=False,
                page_meta=meta,
                total_elapsed_sec=0.0,
            )

        work_dir.mkdir(parents=True, exist_ok=True)
        t_total_start = time.perf_counter()
        page_meta_list: list[PagePreprocessMeta] = []
        scale = dpi / 72.0
        out_pdf_path = work_dir / f"{input_path.stem}_preprocessed.pdf"

        dest_pdf = pdfium.PdfDocument.new()
        try:
            for pos, idx in enumerate(selected_indices):
                src_w, src_h = page_sizes[idx]
                work_page_no = pos + 1
                if not needs_pre[idx]:
                    dest_pdf.import_pages(src_pdf, pages=[idx])
                    page_meta_list.append(
                        PagePreprocessMeta(
                            page=idx + 1,
                            preprocessed=False,
                            skew_angle_deg=0.0,
                            elapsed_sec=0.0,
                            rotation_deg=0,
                            working_page=work_page_no,
                            source_width=src_w,
                            source_height=src_h,
                        )
                    )
                    continue

                t0 = time.perf_counter()
                page = src_pdf[idx]
                try:
                    pil_rgb = page.render(scale=scale).to_pil().convert("RGB")
                finally:
                    page.close()

                bgr = cv2.cvtColor(np.array(pil_rgb), cv2.COLOR_RGB2BGR)
                enhanced_bgr, skew_angle, rot_deg = enhance_page_full(
                    bgr,
                    photo=photo,
                    detect_orientation=True,
                    rapidocr_dir=rapidocr_dir,
                )
                enhanced_rgb = cv2.cvtColor(enhanced_bgr, cv2.COLOR_BGR2RGB)
                pil_img = Image.fromarray(enhanced_rgb)

                tmp_single_pdf = work_dir / f"_page_{idx + 1}.pdf"
                pil_img.save(str(tmp_single_pdf), "PDF", resolution=float(dpi))
                tmp_doc = pdfium.PdfDocument(str(tmp_single_pdf))
                try:
                    dest_pdf.import_pages(tmp_doc, pages=[0])
                finally:
                    tmp_doc.close()

                elapsed = round(time.perf_counter() - t0, 4)
                page_meta_list.append(
                    PagePreprocessMeta(
                        page=idx + 1,
                        preprocessed=True,
                        skew_angle_deg=skew_angle,
                        elapsed_sec=elapsed,
                        rotation_deg=rot_deg,
                        working_page=work_page_no,
                        source_width=src_w,
                        source_height=src_h,
                        raster_width=int(enhanced_bgr.shape[1]),
                        raster_height=int(enhanced_bgr.shape[0]),
                    )
                )
            dest_pdf.save(str(out_pdf_path))
        finally:
            dest_pdf.close()

        total_elapsed = round(time.perf_counter() - t_total_start, 4)
        return PreprocessResult(
            source_path=input_path,
            working_path=out_pdf_path,
            preprocessed=True,
            page_meta=page_meta_list,
            total_elapsed_sec=total_elapsed,
        )
    finally:
        src_pdf.close()
