"""Tests for OpenCV preprocessing (deskew, denoise, contrast, switchability)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from ocrtool.extract import extract_document
from ocrtool.preprocess import (
    _read_image_unicode,
    deskew_image,
    enhance_page,
    estimate_skew_angle,
    normalize_illumination,
    parse_page_range,
    preprocess_document,
)


def test_skew_estimation_and_correction() -> None:
    """Create a synthetic rotated text-like image and verify deskew recovers ~0 angle."""
    img = np.full((600, 800), 255, dtype=np.uint8)
    for y in range(100, 500, 45):
        cv2.putText(
            img,
            "REQUIREMENT 24 V DC IP66 SPECIFICATION",
            (60, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            0,
            2,
        )

    # Rotate by +3.5 degrees to simulate skew
    mat = cv2.getRotationMatrix2D((400.0, 300.0), 3.5, 1.0)
    skewed = cv2.warpAffine(
        img,
        mat,
        (800, 600),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )

    est = estimate_skew_angle(skewed)
    assert abs(est) > 1.5

    corrected = deskew_image(skewed, est)
    residual = estimate_skew_angle(corrected)
    assert abs(residual) <= 0.6


def test_enhance_page_improves_contrast() -> None:
    """Verify enhance_page expands dynamic range on a low-contrast synthetic image."""
    img = np.full((400, 600, 3), 180, dtype=np.uint8)
    cv2.putText(
        img,
        "TEST CONTRAST",
        (50, 200),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.2,
        (110, 110, 110),
        3,
    )
    enhanced, skew = enhance_page(img)
    assert enhanced.shape == img.shape
    assert enhanced.dtype == np.uint8
    assert isinstance(skew, float)
    # Enhanced image should have higher contrast spread than input
    assert float(np.std(enhanced)) > float(np.std(img))


def test_preprocess_switchable(synthetic_docs: dict[str, Path], tmp_path: Path) -> None:
    """Verify --no-preprocess passes input through untouched and --preprocess transforms it."""
    png_path = synthetic_docs["scanned_png"]

    res_off = preprocess_document(png_path, tmp_path / "off", enabled=False)
    assert res_off.preprocessed is False
    assert res_off.working_path == png_path
    assert res_off.total_elapsed_sec == 0.0

    res_on = preprocess_document(png_path, tmp_path / "on", enabled=True)
    assert res_on.preprocessed is True
    assert res_on.working_path != png_path
    assert res_on.working_path.exists()
    assert len(res_on.page_meta) == 1
    assert abs(res_on.page_meta[0].skew_angle_deg) > 0.5
    out_img = _read_image_unicode(res_on.working_path)
    assert out_img.shape[0] > 0 and out_img.shape[1] > 0


def test_parse_page_range() -> None:
    """Verify 1-indexed page range parsing, deduplication, and bounds errors."""
    import pytest

    assert parse_page_range("2", 5) == [2]
    assert parse_page_range("1-3, 5, 2", 5) == [1, 2, 3, 5]

    for bad in ("", "0", "6", "3-1", "1-6", "abc"):
        with pytest.raises(ValueError):
            parse_page_range(bad, 5)


def test_photo_mode_uneven_lighting(tmp_path: Path) -> None:
    """Verify --photo flattens uneven illumination and extracts shadowed asset-label text."""
    h, w = 620, 950
    base = np.full((h, w, 3), 245, dtype=np.uint8)
    lines = [
        "EQUIPMENT ASSET PLATE",
        "Manufacturer: Acme Controls",
        "Model: FMU-400",
        "Serial Number: SN-987654",
        "Rating: 24 V DC IP66",
    ]
    for idx, txt in enumerate(lines):
        cv2.putText(
            base,
            txt,
            (60, 110 + idx * 100),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.15,
            (20, 20, 20),
            2,
            cv2.LINE_AA,
        )

    # Apply strong diagonal lighting gradient (dark shadow in top-left, bright bottom-right)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    illum = 0.25 + 0.75 * ((0.55 * xx / w) + (0.45 * yy / h))
    shadowed = np.clip(base.astype(np.float32) * illum[:, :, None], 0, 255).astype(np.uint8)

    norm = normalize_illumination(shadowed)
    # Background illumination spread should shrink markedly after normalization
    bg_before = float(np.percentile(shadowed, 90) - np.percentile(shadowed, 30))
    bg_after = float(np.percentile(norm, 90) - np.percentile(norm, 30))
    assert bg_after < bg_before

    photo_path = tmp_path / "shadowed_label.png"
    cv2.imwrite(str(photo_path), shadowed)

    res = extract_document(photo_path, tmp_path / "photo_out", preprocess=True, photo=True)
    doc_el = res["doc_elements"]
    assert doc_el.engine.photo_mode is True
    joined = " ".join(el.text for el in doc_el.elements)
    assert "Acme" in joined
    assert "FMU-400" in joined
    assert "987654" in joined
    assert "24" in joined and "DC" in joined
