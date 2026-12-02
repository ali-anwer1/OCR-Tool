"""Offline Docling extraction pipeline with 2-tier per-element OCR confidence."""

from __future__ import annotations

import os
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any, Literal

from ocrtool.confidence import (
    _NormCell,
    _finite_unit_score,
    _match_confidence,
    _run_rapidocr_fallback_on_pages,
)
from ocrtool.config import DEFAULT_OLLAMA_URL, DEFAULT_VISION_MODEL
from ocrtool.export import export_all
from ocrtool.geometry import (
    _docling_bbox_to_top_left,
    _map_bbox_working_to_source,
    _to_schema_bbox,
)
from ocrtool.handwriting import extract_handwriting_document, resolve_mode
from ocrtool.preprocess import (
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_PDF_EXTS,
    PagePreprocessMeta,
    parse_page_range,
    preprocess_document,
)
from ocrtool.schemas import (
    DEFAULT_LOW_CONF_THRESHOLD,
    BatchFileResult,
    BatchSummary,
    DocumentElement,
    DocumentElements,
    ElementType,
    EngineInfo,
    ExtractionMode,
    PageInfo,
    TableCellMeta,
)


def _enforce_offline_env(models_dir: Path) -> None:
    """Force HuggingFace / telemetry flags offline before Docling loads models."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["DO_NOT_TRACK"] = "1"
    os.environ["ANONYMIZED_TELEMETRY"] = "false"
    os.environ["HF_HOME"] = str((models_dir / "_hf_cache").resolve())


def resolve_models_dir(models_dir: Path | None = None) -> Path:
    """Resolve and validate the local offline models directory."""
    if models_dir is not None:
        base = models_dir
    elif os.environ.get("OCRTOOL_MODELS_DIR"):
        base = Path(os.environ["OCRTOOL_MODELS_DIR"])
    else:
        repo_candidate = Path(__file__).resolve().parents[2] / "models"
        cwd_candidate = Path.cwd() / "models"
        base = repo_candidate if repo_candidate.exists() else cwd_candidate

    docling_dir = base / "docling"
    rapidocr_dir = docling_dir / "RapidOcr"
    required_onnx = [
        rapidocr_dir / "PP-OCRv6_det_small.onnx",
        rapidocr_dir / "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        rapidocr_dir / "PP-OCRv6_rec_small.onnx",
    ]
    missing = [p for p in [docling_dir, *required_onnx] if not p.exists()]
    if missing:
        missing_str = "\n  - ".join(str(m) for m in missing)
        raise FileNotFoundError(
            "Offline Docling/RapidOCR models are missing:\n"
            f"  - {missing_str}\n"
            "Run the one-time offline model prefetch first:\n"
            "  docling-tools models download layout tableformer rapidocr "
            "--rapidocr-backend-lang onnxruntime:en --rapidocr-model-size small "
            f"-o {docling_dir}"
        )
    return base


def _map_label_to_type(label_name: str) -> tuple[ElementType, int | None]:
    name = label_name.upper()
    if name == "TITLE":
        return "heading", 1
    if name == "SECTION_HEADER":
        return "heading", 2
    if name in ("PARAGRAPH", "TEXT"):
        return "paragraph", None
    if name == "HANDWRITTEN_TEXT":
        return "handwritten_text", None
    if name == "LIST_ITEM":
        return "list_item", None
    if name == "CAPTION":
        return "caption", None
    if name == "FOOTNOTE":
        return "footnote", None
    if name == "PAGE_HEADER":
        return "page_header", None
    if name == "PAGE_FOOTER":
        return "page_footer", None
    return "other", None


def build_converter(
    table_mode: Literal["fast", "accurate"],
    force_ocr: bool,
    docling_models_dir: Path,
) -> Any:
    """Construct a reusable offline Docling DocumentConverter."""
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        OcrMode,
        PdfPipelineOptions,
        RapidOcrOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption

    pipeline_options = PdfPipelineOptions(
        artifacts_path=docling_models_dir,
        enable_remote_services=False,
        accelerator_options=AcceleratorOptions(
            num_threads=8,
            device=AcceleratorDevice.CPU,
        ),
        do_ocr=True,
        ocr_options=RapidOcrOptions(
            lang=["en"],
            backend="onnxruntime",
            model_size="small",
            mode=OcrMode.FULL_PAGE if force_ocr else OcrMode.DEFAULT,
        ),
        do_table_structure=True,
        table_structure_options=TableStructureOptions(
            mode=TableFormerMode.FAST if table_mode == "fast" else TableFormerMode.ACCURATE
        ),
        generate_parsed_pages=True,
    )
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=pipeline_options),
        }
    )


def _resolve_selected_pages(input_path: Path, pages: str | list[int] | None) -> list[int] | None:
    if pages is None:
        return None
    if isinstance(pages, str):
        ext = input_path.suffix.lower()
        if ext in SUPPORTED_IMAGE_EXTS:
            total_pages = 1
        elif ext in SUPPORTED_PDF_EXTS:
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(str(input_path))
            try:
                total_pages = len(pdf)
            finally:
                pdf.close()
        else:
            raise ValueError(f"Unsupported input format '{ext}' for {input_path.name}.")
        return parse_page_range(pages, total_pages)
    return sorted({int(p) for p in pages})


def _collect_page_dims_and_scores(
    conv_result: Any,
) -> tuple[dict[int, tuple[float, float]], dict[int, float | None]]:
    doc = conv_result.document
    page_dims: dict[int, tuple[float, float]] = {}
    for pno, p_obj in doc.pages.items():
        page_dims[int(pno)] = (float(p_obj.size.width), float(p_obj.size.height))
    for cp in conv_result.pages:
        if cp.page_no not in page_dims and cp.size is not None:
            page_dims[cp.page_no] = (float(cp.size.width), float(cp.size.height))

    page_ocr_scores: dict[int, float | None] = {}
    if conv_result.confidence and conv_result.confidence.pages:
        for pno, pconf in conv_result.confidence.pages.items():
            page_ocr_scores[int(pno)] = _finite_unit_score(getattr(pconf, "ocr_score", None))
    return page_dims, page_ocr_scores


def _collect_tier1_cells(
    conv_result: Any,
    page_dims: dict[int, tuple[float, float]],
) -> dict[int, list[_NormCell]]:
    tier1_cells: dict[int, list[_NormCell]] = {}
    for cp in conv_result.pages:
        pno = int(cp.page_no)
        _, ph = page_dims.get(pno, (1.0, 1.0))
        raw_cells = []
        if cp.parsed_page is not None and cp.parsed_page.textline_cells:
            raw_cells = list(cp.parsed_page.textline_cells)
        elif cp.cells:
            raw_cells = list(cp.cells)

        norm_list: list[_NormCell] = []
        for tc in raw_cells:
            if not getattr(tc, "text", "").strip():
                continue
            bbox = tc.rect.to_bounding_box()
            cx0, cy0, cx1, cy1 = _docling_bbox_to_top_left(bbox, ph)
            from_ocr = bool(getattr(tc, "from_ocr", False))
            raw_conf = getattr(tc, "confidence", None)
            conf_val = _finite_unit_score(raw_conf) if from_ocr else 1.0
            norm_list.append(
                _NormCell(
                    x0=cx0,
                    y0=cy0,
                    x1=cx1,
                    y1=cy1,
                    text=tc.text,
                    confidence=conf_val,
                    from_ocr=from_ocr,
                )
            )
        tier1_cells[pno] = norm_list
    return tier1_cells


def _extract_table_elements(
    item: Any,
    prov_list: list[Any],
    tid: str,
    page_dims: dict[int, tuple[float, float]],
    next_elem_id: Any,
) -> list[DocumentElement]:
    tbl_pno = int(prov_list[0].page_no) if prov_list else 1
    pw, ph = page_dims.get(tbl_pno, (1.0, 1.0))
    fallback_bbox = (
        _docling_bbox_to_top_left(prov_list[0].bbox, ph)
        if prov_list
        else (0.0, 0.0, pw, ph)
    )

    col_headers: dict[int, list[str]] = {}
    row_headers: dict[int, list[str]] = {}
    for cell in item.data.table_cells:
        txt = (cell.text or "").strip()
        if not txt:
            continue
        if cell.column_header:
            for c in range(cell.start_col_offset_idx, cell.end_col_offset_idx):
                col_headers.setdefault(c, []).append(txt)
        if cell.row_header:
            for r in range(cell.start_row_offset_idx, cell.end_row_offset_idx):
                row_headers.setdefault(r, []).append(txt)

    sorted_cells = sorted(
        item.data.table_cells,
        key=lambda c: (c.start_row_offset_idx, c.start_col_offset_idx),
    )
    table_elements: list[DocumentElement] = []
    for cell in sorted_cells:
        txt = (cell.text or "").strip()
        if not txt:
            continue
        if cell.bbox is not None:
            cx0, cy0, cx1, cy1 = _docling_bbox_to_top_left(cell.bbox, ph)
        else:
            cx0, cy0, cx1, cy1 = fallback_bbox

        schema_bbox = _to_schema_bbox(cx0, cy0, cx1, cy1, pw, ph)
        c_hdr = " / ".join(col_headers.get(cell.start_col_offset_idx, [])) or None
        r_hdr = " / ".join(row_headers.get(cell.start_row_offset_idx, [])) or None

        if c_hdr is None and cell.start_row_offset_idx > 0:
            row0 = [
                c.text.strip()
                for c in sorted_cells
                if c.start_row_offset_idx == 0
                and c.start_col_offset_idx == cell.start_col_offset_idx
                and c.text.strip()
            ]
            c_hdr = row0[0] if row0 else None

        if r_hdr is None and cell.start_col_offset_idx > 0:
            col0 = [
                c.text.strip()
                for c in sorted_cells
                if c.start_col_offset_idx == 0
                and c.start_row_offset_idx == cell.start_row_offset_idx
                and c.text.strip()
            ]
            r_hdr = col0[0] if col0 else None

        table_elements.append(
            DocumentElement(
                id=next_elem_id(),
                type="table_cell",
                level=None,
                text=txt,
                page=tbl_pno,
                bbox=schema_bbox,
                table=TableCellMeta(
                    table_id=tid,
                    row=cell.start_row_offset_idx,
                    col=cell.start_col_offset_idx,
                    row_span=cell.row_span,
                    col_span=cell.col_span,
                    is_header=bool(cell.column_header or cell.row_header),
                    column_header=c_hdr,
                    row_header=r_hdr,
                ),
            )
        )
    return table_elements


def _collect_document_elements(
    doc: Any,
    page_dims: dict[int, tuple[float, float]],
) -> list[DocumentElement]:
    from docling_core.types.doc import DocItemLabel, TableItem
    from docling_core.types.doc.common.content_layer import ContentLayer

    elements: list[DocumentElement] = []
    elem_counter = 0
    table_counter = 0

    def next_elem_id() -> str:
        nonlocal elem_counter
        elem_counter += 1
        return f"E{elem_counter:04d}"

    for item, tree_level in doc.iterate_items(
        included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}
    ):
        prov_list = getattr(item, "prov", None) or []
        if isinstance(item, TableItem):
            table_counter += 1
            elements.extend(
                _extract_table_elements(
                    item,
                    prov_list,
                    f"T{table_counter:03d}",
                    page_dims,
                    next_elem_id,
                )
            )
            continue

        txt = (getattr(item, "text", None) or "").strip()
        if not txt or not prov_list:
            continue

        label = getattr(item, "label", DocItemLabel.TEXT)
        label_name = label.name if hasattr(label, "name") else str(label)
        el_type, default_lvl = _map_label_to_type(label_name)
        lvl = getattr(item, "level", None) if el_type == "heading" else None
        if el_type == "heading" and lvl is None:
            lvl = default_lvl or max(1, int(tree_level))

        prov = prov_list[0]
        pno = int(prov.page_no)
        pw, ph = page_dims.get(pno, (1.0, 1.0))
        ex0, ey0, ex1, ey1 = _docling_bbox_to_top_left(prov.bbox, ph)
        schema_bbox = _to_schema_bbox(ex0, ey0, ex1, ey1, pw, ph)

        elements.append(
            DocumentElement(
                id=next_elem_id(),
                type=el_type,
                level=lvl,
                text=txt,
                page=pno,
                bbox=schema_bbox,
                is_handwritten=(el_type == "handwritten_text"),
            )
        )
    return elements


def _map_element_confidences(
    elements: list[DocumentElement],
    tier1_cells: dict[int, list[_NormCell]],
    page_ocr_scores: dict[int, float | None],
    working_path: Path,
    page_dims: dict[int, tuple[float, float]],
    rapidocr_dir: Path,
    force_ocr: bool,
) -> Literal["docling_cells", "rapidocr_fallback", "mixed", "none"]:
    is_native_page: dict[int, bool] = {
        pno: ((not force_ocr) and bool(cells_list) and all(not c.from_ocr for c in cells_list))
        for pno, cells_list in tier1_cells.items()
    }

    tier1_matched_any = False
    pages_needing_fallback: set[int] = set()
    for el in elements:
        mean_c, min_c, src = _match_confidence(el.bbox, tier1_cells.get(el.page, []))
        if src != "unknown":
            tier1_matched_any = True
            el.ocr_confidence = mean_c
            el.ocr_confidence_min = min_c
            el.text_source = src
            el.confidence_source = "native_pdf" if src == "native_pdf" else "cell_match"
        elif is_native_page.get(el.page, False):
            tier1_matched_any = True
            el.ocr_confidence = 1.0
            el.ocr_confidence_min = 1.0
            el.text_source = "native_pdf"
            el.confidence_source = "native_pdf"
        else:
            pages_needing_fallback.add(el.page)

    tier2_used = False
    if pages_needing_fallback:
        fallback_map = _run_rapidocr_fallback_on_pages(
            working_path=working_path,
            pages_needed=pages_needing_fallback,
            page_dims=page_dims,
            rapidocr_dir=rapidocr_dir,
        )
        for el in elements:
            if el.text_source != "unknown":
                continue
            mean_c, min_c, src = _match_confidence(el.bbox, fallback_map.get(el.page, []))
            if src != "unknown":
                tier2_used = True
                el.ocr_confidence = mean_c
                el.ocr_confidence_min = min_c
                el.text_source = src
                el.confidence_source = "rapidocr_fallback"
            else:
                pg_score = _finite_unit_score(page_ocr_scores.get(el.page))
                if pg_score is not None:
                    el.ocr_confidence = pg_score
                    el.ocr_confidence_min = pg_score
                    el.text_source = "unknown"
                    el.confidence_source = "page_score"
                else:
                    el.text_source = "unknown"
                    el.confidence_source = "none"

    if tier1_matched_any and tier2_used:
        return "mixed"
    if tier1_matched_any:
        return "docling_cells"
    if tier2_used:
        return "rapidocr_fallback"
    return "none"


def _map_elements_to_source_coords(
    elements: list[DocumentElement],
    pre_by_working: dict[int, PagePreprocessMeta],
    page_dims: dict[int, tuple[float, float]],
) -> None:
    for el in elements:
        work_pno = el.page
        pm = pre_by_working.get(work_pno)
        if pm is not None:
            if pm.preprocessed:
                work_w, work_h = page_dims.get(work_pno, (pm.source_width, pm.source_height))
                el.bbox_working = el.bbox
                el.bbox = _map_bbox_working_to_source(el.bbox, work_w, work_h, pm)
            el.page = pm.page


def _build_pages_info(
    page_dims: dict[int, tuple[float, float]],
    pre_by_working: dict[int, PagePreprocessMeta],
    elements: list[DocumentElement],
    page_ocr_scores: dict[int, float | None],
    per_page_extract_est: float,
) -> list[PageInfo]:
    pages_info: list[PageInfo] = []
    for work_pno in sorted(page_dims):
        pw, ph = page_dims[work_pno]
        pm = pre_by_working.get(work_pno)
        orig_pno = pm.page if pm else work_pno
        out_w = pm.source_width if (pm and pm.source_width > 0) else pw
        out_h = pm.source_height if (pm and pm.source_height > 0) else ph
        rot_val = (pm.rotation_deg % 360) if pm else 0
        if rot_val not in (0, 90, 180, 270):
            rot_val = 0
        page_els = [e for e in elements if e.page == orig_pno]
        low_conf_cnt = sum(
            1
            for e in page_els
            if e.ocr_confidence is not None and e.ocr_confidence < DEFAULT_LOW_CONF_THRESHOLD
        )
        has_hw = any(e.is_handwritten or e.type == "handwritten_text" for e in page_els)
        pages_info.append(
            PageInfo(
                page=orig_pno,
                width=round(out_w, 2),
                height=round(out_h, 2),
                preprocessed=pm.preprocessed if pm else False,
                rotation_deg=rot_val,  # type: ignore[arg-type]
                skew_angle_deg=pm.skew_angle_deg if pm else 0.0,
                page_ocr_score=page_ocr_scores.get(work_pno),
                low_confidence_count=low_conf_cnt,
                has_handwriting=has_hw,
                timings_sec={
                    "preprocess": pm.elapsed_sec if pm else 0.0,
                    "extract_est": per_page_extract_est,
                },
            )
        )
    return pages_info


def extract_document(
    input_path: Path,
    out_dir: Path,
    preprocess: bool = True,
    force_ocr: bool = False,
    table_mode: Literal["fast", "accurate"] = "fast",
    models_dir: Path | None = None,
    dpi: int = 250,
    photo: bool = False,
    mode: ExtractionMode | None = None,
    pages: str | list[int] | None = None,
    converter: Any | None = None,
    crops: bool = False,
    vision_model: str = DEFAULT_VISION_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    on_model_error: Any = None,
) -> dict[str, Any]:
    """Run preprocessing, offline Docling or handwriting extraction, confidence mapping, and export."""
    effective_mode = resolve_mode(mode, photo=photo)
    if effective_mode == "handwriting":
        return extract_handwriting_document(
            input_path=input_path,
            out_dir=out_dir,
            preprocess=preprocess,
            models_dir=models_dir,
            dpi=dpi,
            pages=pages,
            crops=crops,
            vision_model=vision_model,
            ollama_url=ollama_url,
            on_model_error=on_model_error,
        )

    effective_photo = effective_mode == "photo"
    resolved_models = resolve_models_dir(models_dir)
    _enforce_offline_env(resolved_models)

    t_total_start = time.perf_counter()
    docling_models_dir = resolved_models / "docling"
    rapidocr_dir = docling_models_dir / "RapidOcr"
    selected_pages = _resolve_selected_pages(input_path, pages)

    with tempfile.TemporaryDirectory(prefix="ocrtool_pre_") as tmp_dir_str:
        pre_res = preprocess_document(
            input_path=input_path,
            work_dir=Path(tmp_dir_str),
            enabled=preprocess,
            dpi=dpi,
            force_ocr=force_ocr,
            photo=effective_photo,
            pages=selected_pages,
            rapidocr_dir=rapidocr_dir,
        )

        active_converter = (
            converter
            if converter is not None
            else build_converter(
                table_mode=table_mode,
                force_ocr=force_ocr,
                docling_models_dir=docling_models_dir,
            )
        )

        t_extract_start = time.perf_counter()
        conv_result = active_converter.convert(pre_res.working_path)
        extract_total = round(time.perf_counter() - t_extract_start, 4)

        doc = conv_result.document
        num_pages = max(1, len(doc.pages) if doc.pages else len(conv_result.pages))
        per_page_extract_est = round(extract_total / num_pages, 4)

        page_dims, page_ocr_scores = _collect_page_dims_and_scores(conv_result)
        pre_by_working = {(m.working_page or m.page): m for m in pre_res.page_meta}

        t_conf_start = time.perf_counter()
        tier1_cells = _collect_tier1_cells(conv_result, page_dims)
        elements = _collect_document_elements(doc, page_dims)
        conf_tier = _map_element_confidences(
            elements,
            tier1_cells,
            page_ocr_scores,
            pre_res.working_path,
            page_dims,
            rapidocr_dir,
            force_ocr,
        )
        _map_elements_to_source_coords(elements, pre_by_working, page_dims)
        conf_map_total = round(time.perf_counter() - t_conf_start, 4)

        pages_info = _build_pages_info(
            page_dims, pre_by_working, elements, page_ocr_scores, per_page_extract_est
        )
        markdown_text = doc.export_to_markdown()
        total_before_export = time.perf_counter() - t_total_start

        doc_elements = DocumentElements(
            source_file=input_path.name,
            source_path=str(input_path.resolve()),
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            engine=EngineInfo(
                name="docling",
                version=pkg_version("docling"),
                ocr_engine="rapidocr-onnxruntime",
                preprocessed=pre_res.preprocessed,
                photo_mode=effective_photo,
                mode=effective_mode,
                table_mode=table_mode,
                confidence_tier=conf_tier,
            ),
            pages=pages_info,
            timings_sec={
                "preprocess_total": pre_res.total_elapsed_sec,
                "extract_total": extract_total,
                "confidence_map_total": conf_map_total,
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


def extract_batch(
    input_dir: Path,
    out_dir: Path,
    *,
    preprocess: bool = True,
    photo: bool = False,
    mode: ExtractionMode | None = None,
    force_ocr: bool = False,
    table_mode: Literal["fast", "accurate"] = "fast",
    recursive: bool = False,
    models_dir: Path | None = None,
    dpi: int = 250,
    vision_model: str = DEFAULT_VISION_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
) -> tuple[BatchSummary, Path]:
    """Extract all supported images/PDFs in input_dir, reusing one Docling DocumentConverter."""
    if not input_dir.exists() or not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")

    effective_mode = resolve_mode(mode, photo=photo)
    resolved_models = resolve_models_dir(models_dir)
    _enforce_offline_env(resolved_models)
    docling_models_dir = resolved_models / "docling"

    supported = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS
    candidates = input_dir.rglob("*") if recursive else input_dir.glob("*")
    files = sorted(
        (p for p in candidates if p.is_file() and p.suffix.lower() in supported),
        key=lambda p: p.relative_to(input_dir).as_posix(),
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    t_batch_start = time.perf_counter()

    converter = (
        build_converter(
            table_mode=table_mode,
            force_ocr=force_ocr,
            docling_models_dir=docling_models_dir,
        )
        if files and effective_mode != "handwriting"
        else None
    )

    # Disambiguate output folder names if e.g. foo.pdf and foo.png live in the same dir
    stem_counts: dict[tuple[Path, str], int] = {}
    for fpath in files:
        rel = fpath.relative_to(input_dir)
        key = (rel.parent, fpath.stem)
        stem_counts[key] = stem_counts.get(key, 0) + 1

    results: list[BatchFileResult] = []
    succeeded = 0
    failed = 0

    for fpath in files:
        rel = fpath.relative_to(input_dir)
        key = (rel.parent, fpath.stem)
        folder_name = (
            f"{fpath.stem}_{fpath.suffix.lstrip('.').lower()}"
            if stem_counts[key] > 1
            else fpath.stem
        )
        file_out_dir = out_dir / rel.parent / folder_name

        t_file = time.perf_counter()
        try:
            res = extract_document(
                input_path=fpath,
                out_dir=file_out_dir,
                preprocess=preprocess,
                force_ocr=force_ocr,
                table_mode=table_mode,
                models_dir=resolved_models,
                dpi=dpi,
                photo=photo,
                mode=effective_mode,
                converter=converter,
                vision_model=vision_model,
                ollama_url=ollama_url,
            )
            de: DocumentElements = res["doc_elements"]
            elapsed = round(time.perf_counter() - t_file, 4)
            succeeded += 1
            results.append(
                BatchFileResult(
                    file=fpath.name,
                    relative_path=rel.as_posix(),
                    out_dir=str(file_out_dir),
                    status="ok",
                    pages=len(de.pages),
                    elements=len(de.elements),
                    elapsed_sec=elapsed,
                )
            )
        except Exception as exc:
            elapsed = round(time.perf_counter() - t_file, 4)
            failed += 1
            results.append(
                BatchFileResult(
                    file=fpath.name,
                    relative_path=rel.as_posix(),
                    out_dir=str(file_out_dir),
                    status="failed",
                    elapsed_sec=elapsed,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )

    summary = BatchSummary(
        input_dir=str(input_dir),
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        total_files=len(files),
        succeeded=succeeded,
        failed=failed,
        total_elapsed_sec=round(time.perf_counter() - t_batch_start, 4),
        files=results,
    )
    summary_path = out_dir / "batch_summary.json"
    summary_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return summary, summary_path
