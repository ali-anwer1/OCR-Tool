"""Tests for offline extraction, per-element confidence, bboxes, and exports."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import patch

import cv2
from docx import Document

import ocrtool.extract as extract_mod
from ocrtool.extract import (
    _map_bbox_working_to_source,
    _map_label_to_type,
    extract_batch,
    extract_document,
)
from ocrtool.preprocess import PagePreprocessMeta, render_pages_to_images, rotate_90_cw
from ocrtool.schemas import BBox, BatchSummary, DocumentElements


def _assert_valid_outputs(
    out_dir: Path,
    expected_pages: int,
    expected_preprocessed: bool,
    check_full_docx_tables: bool = True,
) -> DocumentElements:
    md_path = out_dir / "document.md"
    json_path = out_dir / "elements.json"
    docx_path = out_dir / "document.docx"

    assert md_path.exists() and md_path.stat().st_size > 50
    assert json_path.exists() and json_path.stat().st_size > 100
    assert docx_path.exists() and docx_path.stat().st_size > 1000

    doc_el = DocumentElements.model_validate_json(json_path.read_text(encoding="utf-8"))
    assert doc_el.schema_version == "1.3"
    assert doc_el.engine.preprocessed is expected_preprocessed
    assert len(doc_el.pages) == expected_pages
    assert len(doc_el.elements) > 5

    types_seen = {el.type for el in doc_el.elements}
    assert "heading" in types_seen or "paragraph" in types_seen
    assert "table_cell" in types_seen

    for el in doc_el.elements:
        assert el.id.startswith("E")
        assert 1 <= el.page <= expected_pages
        assert el.bbox.origin == "top_left"
        assert len(el.bbox.norm) == 4
        assert all(0.0 <= v <= 1.0 for v in el.bbox.norm)
        assert el.bbox.x1 >= el.bbox.x0
        assert el.bbox.y1 >= el.bbox.y0
        assert el.ocr_confidence is not None
        assert 0.0 <= el.ocr_confidence <= 1.0
        if el.ocr_confidence_min is not None:
            assert el.ocr_confidence >= el.ocr_confidence_min

    # Verify Word export opens cleanly and contains extracted content
    word = Document(str(docx_path))
    all_word_text = "\n".join(p.text for p in word.paragraphs)
    for tbl in word.tables:
        for row in tbl.rows:
            all_word_text += "\n" + " ".join(c.text for c in row.cells)
    assert "IP66" in all_word_text
    assert len(word.tables) >= 1
    if check_full_docx_tables:
        for expected_val in ("24 V DC", "4.5 kg", "8 weeks", "36 months"):
            assert expected_val in all_word_text
    return doc_el


def test_extract_digital_pdf_both_modes(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Typed digital PDF skips rasterization by default and reports native_pdf in both modes."""
    digital_pdf = synthetic_docs["digital_pdf"]

    for pre in (True, False):
        out_dir = tmp_path / f"digital_{int(pre)}"
        extract_document(input_path=digital_pdf, out_dir=out_dir, preprocess=pre)
        doc_el = _assert_valid_outputs(
            out_dir,
            expected_pages=2,
            expected_preprocessed=False,
        )
        assert all(not p.preprocessed for p in doc_el.pages)
        assert all(el.text_source == "native_pdf" for el in doc_el.elements)
        assert all(el.confidence_source == "native_pdf" for el in doc_el.elements)
        assert all(el.ocr_confidence == 1.0 for el in doc_el.elements)
        assert all(el.bbox_working is None for el in doc_el.elements)


def test_extract_mixed_pdf(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Mixed PDF keeps page 1 native_pdf and preprocesses/OCRs only page 2."""
    mixed_pdf = synthetic_docs["mixed_pdf"]
    out_dir = tmp_path / "mixed"
    extract_document(input_path=mixed_pdf, out_dir=out_dir, preprocess=True)
    doc_el = _assert_valid_outputs(
        out_dir,
        expected_pages=2,
        expected_preprocessed=True,
        check_full_docx_tables=True,
    )
    p1_info, p2_info = doc_el.pages[0], doc_el.pages[1]
    assert p1_info.preprocessed is False
    assert p2_info.preprocessed is True

    p1_sources = {el.text_source for el in doc_el.elements if el.page == 1}
    p2_sources = {el.text_source for el in doc_el.elements if el.page == 2}
    assert p1_sources == {"native_pdf"}
    assert "ocr" in p2_sources


def test_extract_scanned_pdf_preprocessed_and_raw(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Compare extraction on multi-page simulated scanned PDF with and without preprocessing."""
    scanned_pdf = synthetic_docs["scanned_pdf"]

    res_pre = extract_document(
        input_path=scanned_pdf,
        out_dir=tmp_path / "scanned_pre",
        preprocess=True,
    )
    doc_pre = _assert_valid_outputs(
        tmp_path / "scanned_pre",
        expected_pages=2,
        expected_preprocessed=True,
    )
    assert any(el.text_source == "ocr" for el in doc_pre.elements)
    assert all(el.bbox_working is not None for el in doc_pre.elements)

    res_raw = extract_document(
        input_path=scanned_pdf,
        out_dir=tmp_path / "scanned_raw",
        preprocess=False,
    )
    doc_raw = _assert_valid_outputs(
        tmp_path / "scanned_raw",
        expected_pages=2,
        expected_preprocessed=False,
    )
    assert all(el.bbox_working is None for el in doc_raw.elements)
    assert res_pre["paths"]["elements"].exists()
    assert res_raw["paths"]["elements"].exists()


def test_bbox_inverse_mapping_accuracy(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify inverse deskew mapping restores source coordinates accurately."""
    # Analytical check on exact known center-point box
    pm = PagePreprocessMeta(
        page=1,
        preprocessed=True,
        skew_angle_deg=2.2,
        elapsed_sec=0.1,
        source_width=600.0,
        source_height=800.0,
        raster_width=1200,
        raster_height=1600,
    )
    centered = BBox(x0=250.0, y0=380.0, x1=350.0, y1=420.0, norm=[0.4, 0.4, 0.6, 0.6])
    mapped = _map_bbox_working_to_source(centered, 600.0, 800.0, pm)
    assert abs(((mapped.x0 + mapped.x1) / 2.0) - 300.0) < 0.1
    assert abs(((mapped.y0 + mapped.y1) / 2.0) - 400.0) < 0.1

    # End-to-end check on simulated scanned PDF (-1.8 deg tilt where raw boxes aren't collapsed)
    scanned_neg = synthetic_docs["scanned_neg_pdf"]
    r_pre = extract_document(scanned_neg, tmp_path / "neg_pre", preprocess=True)
    r_raw = extract_document(scanned_neg, tmp_path / "neg_raw", preprocess=False)
    pre_els = r_pre["doc_elements"].elements
    raw_by_key = {(e.page, e.text): e for e in r_raw["doc_elements"].elements}

    within_4pt = 0
    matched = 0
    for e in pre_els:
        r = raw_by_key.get((e.page, e.text))
        if r is None:
            continue
        matched += 1
        max_delta = max(
            abs(e.bbox.x0 - r.bbox.x0),
            abs(e.bbox.x1 - r.bbox.x1),
            abs(e.bbox.y0 - r.bbox.y0),
            abs(e.bbox.y1 - r.bbox.y1),
        )
        if max_delta <= 4.0:
            within_4pt += 1

    assert matched >= 15
    assert (within_4pt / matched) >= 0.90


def test_extract_png_image(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify extraction on a standalone skewed/noisy PNG."""
    png_path = synthetic_docs["scanned_png"]
    extract_document(
        input_path=png_path,
        out_dir=tmp_path / "png_pre",
        preprocess=True,
    )
    doc_png = _assert_valid_outputs(
        tmp_path / "png_pre",
        expected_pages=1,
        expected_preprocessed=True,
        check_full_docx_tables=False,
    )
    assert any("24" in el.text and "DC" in el.text for el in doc_png.elements)


def _forward_rotate_bbox(
    bbox: BBox,
    upright_w: float,
    upright_h: float,
    forward_cw_deg: int,
) -> tuple[float, float, float, float]:
    """Transform an upright top-left bbox into coordinates of an image rotated CW by forward_cw_deg."""
    deg = forward_cw_deg % 360
    if deg == 0:
        return bbox.x0, bbox.y0, bbox.x1, bbox.y1
    if deg == 90:
        # x' = upright_h - y, y' = x
        return upright_h - bbox.y1, bbox.x0, upright_h - bbox.y0, bbox.x1
    if deg == 180:
        return upright_w - bbox.x1, upright_h - bbox.y1, upright_w - bbox.x0, upright_h - bbox.y0
    if deg == 270:
        # x' = y, y' = upright_w - x
        return bbox.y0, upright_w - bbox.x1, bbox.y1, upright_w - bbox.x0
    raise ValueError(deg)


def test_gross_orientation_90_270_and_inverse_bbox(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify analytical and end-to-end 90/270 deg orientation recovery and <=4pt inverse bbox."""
    # 1. Analytical round-trip for 0, 90, 180, 270 deg + skew
    for rot_deg in (0, 90, 180, 270):
        src_w, src_h = (800.0, 600.0) if rot_deg in (90, 270) else (600.0, 800.0)
        ras_w, ras_h = 600, 800
        pm = PagePreprocessMeta(
            page=1,
            preprocessed=True,
            rotation_deg=rot_deg,
            skew_angle_deg=0.0,
            elapsed_sec=0.1,
            source_width=src_w,
            source_height=src_h,
            raster_width=ras_w,
            raster_height=ras_h,
        )
        work_box = BBox(
            x0=120.0,
            y0=160.0,
            x1=260.0,
            y1=210.0,
            norm=[120.0 / 600.0, 160.0 / 800.0, 260.0 / 600.0, 210.0 / 800.0],
        )
        mapped = _map_bbox_working_to_source(work_box, 600.0, 800.0, pm)
        # Forward rotate the upright box back by (360 - rot_deg) % 360 == source orientation
        forward_deg = (360 - rot_deg) % 360
        ex0, ey0, ex1, ey1 = _forward_rotate_bbox(work_box, 600.0, 800.0, forward_deg)
        assert abs(mapped.x0 - ex0) < 0.2
        assert abs(mapped.y0 - ey0) < 0.2
        assert abs(mapped.x1 - ex1) < 0.2
        assert abs(mapped.y1 - ey1) < 0.2

    # 2. End-to-end on clean rendered page 1 rotated 90 deg CW and 270 deg CW
    upright_img = render_pages_to_images(synthetic_docs["digital_pdf"], dpi=200)[0]
    upright_path = tmp_path / "upright.png"
    cv2.imwrite(str(upright_path), upright_img)
    up_res = extract_document(upright_path, tmp_path / "up_out", preprocess=False)
    up_h, up_w = upright_img.shape[:2]
    up_by_text = {e.text: e for e in up_res["doc_elements"].elements}

    for forward_cw, expected_recovery_rot in ((90, 270), (270, 90)):
        rot_img = rotate_90_cw(upright_img, forward_cw)
        rot_path = tmp_path / f"rot_{forward_cw}.png"
        cv2.imwrite(str(rot_path), rot_img)

        out_dir = tmp_path / f"out_rot_{forward_cw}"
        res = extract_document(rot_path, out_dir, preprocess=True)
        de = res["doc_elements"]
        assert de.pages[0].rotation_deg == expected_recovery_rot
        assert de.pages[0].width == float(rot_img.shape[1])
        assert de.pages[0].height == float(rot_img.shape[0])

        joined = " ".join(e.text for e in de.elements)
        assert "FMU-400" in joined
        assert "IP66" in joined

        matched = 0
        within_4pt = 0
        for e in de.elements:
            ref = up_by_text.get(e.text)
            if ref is None:
                continue
            matched += 1
            ex0, ey0, ex1, ey1 = _forward_rotate_bbox(ref.bbox, float(up_w), float(up_h), forward_cw)
            max_delta = max(
                abs(e.bbox.x0 - ex0),
                abs(e.bbox.y0 - ey0),
                abs(e.bbox.x1 - ex1),
                abs(e.bbox.y1 - ey1),
            )
            if max_delta <= 4.0:
                within_4pt += 1

        assert matched >= 10
        assert (within_4pt / matched) >= 0.90


def test_page_range_selection(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify --pages 2 on 2-page PDFs extracts only page 2 with original page == 2."""
    for key, pre in (("digital_pdf", False), ("scanned_pdf", True)):
        out_dir = tmp_path / f"pages_{key}"
        res = extract_document(
            synthetic_docs[key],
            out_dir,
            preprocess=pre,
            pages="2",
        )
        de = res["doc_elements"]
        assert len(de.pages) == 1
        assert de.pages[0].page == 2
        assert len(de.elements) >= 5
        assert all(el.page == 2 for el in de.elements)
        joined = " ".join(el.text for el in de.elements)
        assert "36 months" in joined
        assert "IP66" not in joined


def test_batch_folder_processing_and_error_isolation(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify batch reuses one DocumentConverter, isolates corrupt files, and writes batch_summary.json."""
    in_dir = tmp_path / "batch_in"
    in_dir.mkdir()
    shutil.copy2(synthetic_docs["digital_pdf"], in_dir / "valid_spec.pdf")
    shutil.copy2(synthetic_docs["scanned_png"], in_dir / "valid_page.png")
    (in_dir / "corrupt.pdf").write_bytes(b"not a real pdf document")

    out_dir = tmp_path / "batch_out"
    calls = {"count": 0}
    real_build = extract_mod.build_converter

    def counting_build(*args, **kwargs):
        calls["count"] += 1
        return real_build(*args, **kwargs)

    with patch("ocrtool.extract.build_converter", side_effect=counting_build):
        summary, summary_path = extract_batch(in_dir, out_dir, preprocess=True)

    assert calls["count"] == 1
    assert summary_path.exists()
    loaded = BatchSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))
    assert loaded.schema_version == "1.2"
    assert loaded.total_files == 3
    assert loaded.succeeded == 2
    assert loaded.failed == 1

    by_file = {f.file: f for f in loaded.files}
    assert by_file["valid_spec.pdf"].status == "ok"
    assert by_file["valid_spec.pdf"].pages == 2
    assert (Path(by_file["valid_spec.pdf"].out_dir) / "elements.json").exists()
    assert by_file["valid_page.png"].status == "ok"
    assert by_file["valid_page.png"].pages == 1
    assert by_file["corrupt.pdf"].status == "failed"
    assert by_file["corrupt.pdf"].error


def test_handwriting_label_and_review_flags(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify HANDWRITTEN_TEXT mapping and low_confidence_count / has_handwriting page summary."""
    assert _map_label_to_type("HANDWRITTEN_TEXT") == ("handwritten_text", None)

    res = extract_document(synthetic_docs["scanned_png"], tmp_path / "flags", preprocess=True)
    de = res["doc_elements"]
    p0 = de.pages[0]
    expected_low = sum(
        1 for e in de.elements if e.page == p0.page and e.ocr_confidence is not None and e.ocr_confidence < 0.80
    )
    assert p0.low_confidence_count == expected_low
    assert isinstance(p0.has_handwriting, bool)
