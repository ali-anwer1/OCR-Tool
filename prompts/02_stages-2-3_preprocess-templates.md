# Handoff Specification: Stages 2 & 3 for `ocrtool` (`ocr-plus`)

## 1. Current Baseline (Verified State)
- **Workspace**: `<repo root> (e.g. C:\path\to\ocr-plus)`
- **Git HEAD**: `511d8fd` (`chore(p2): expand tests, furniture layer, cleanup, and README updates`)
- **Environment**: Windows, Python `3.14.7` isolated in `.venv/` (global `pip list` has only `pip`).
- **Hardware**: AMD Ryzen 7 8840U, 16 GB RAM, CPU-only (no discrete GPU).
- **Installed key packages**: `docling==2.153.0`, `onnxruntime==1.32.0`, `rapidocr==3.10.0`, `opencv-python-headless==5.1.0.95`, `python-docx==1.2.0`, `pypdfium2==5.15.2`, `openpyxl==3.1.5` (already installed — no new downloads needed for Excel export), `httpx==0.28.1`, `pydantic==2.14.4`, `typer==0.27.3`, `rich==15.0.0`, `pytest==9.2.0`, `fpdf2==2.9.0`.
- **Offline models**: Stored locally under `models/docling/` (`docling-layout-heron`, `TableFormer`, `RapidOcr` PP-OCRv6 small ONNX).
- **Local LLM**: Ollama running on `http://127.0.0.1:11434` with `qwen3.5:4b` (default `--no-think`, `num_ctx=8192`).
- **Existing modules (`src/ocrtool/`)**:
  - `schemas.py` (`schema_version = "1.1"`)
  - `preprocess.py` (per-page text-layer detection, ±15° skew correction, bilateral denoise, CLAHE contrast, unsharp mask)
  - `extract.py` (offline Docling + 2-tier per-element OCR confidence + inverse deskew bbox mapping back to source coordinates)
  - `export.py` (`document.md`, `elements.json`, `document.docx`)
  - `llm.py` (resilient chunked `qwen3.5:4b` extraction + deterministic validator: `verified`, `missing_id`, `empty_citation`, `value_mismatch`, `unit_mismatch`, `label_unverified`)
  - `cli.py` (`ocrtool extract`, `ocrtool requirements`)
- **Baseline checks**: `.\.venv\Scripts\pytest.exe -v` (11 passed, 0 warnings), `.\.venv\Scripts\python.exe _review\review_checks.py quick` and `dense` passing.

---

## 2. Hard Constraints & Ground Rules
- **100% offline at runtime**: Enforce `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `enable_remote_services=False`, and local `models/docling/`. Do **not** modify `models/` or download new packages/models (>1 GB or otherwise) without explicit user approval.
- **Strict environment isolation**: Use `.venv\Scripts\python.exe` and `.venv\Scripts\pip.exe` only. Never install packages globally.
- **No real client documents**: Keep `samples/` git-ignored; generate all test inputs programmatically in `tests/`.
- **Backward compatibility**:
  - Keep `ocrtool extract <file> --out <dir>` and `ocrtool requirements <out_dir>` working with all existing flags and behaviors.
  - Keep `_review/review_checks.py quick` and `_review/review_checks.py dense` passing.
  - If adding or changing fields in `elements.json` / `requirements.json`, bump `schema_version` to `"1.2"` and update `README.md`.
- **Modular separation**: Keep `preprocess`, `extract`, `export`, and `llm` cleanly separated; add new focused modules (`templates.py`, `spreadsheet.py`, `crops.py`) rather than bloating existing files.
- **Git hygiene**: Show a concise plan and wait for approval before coding. Commit cleanly after **Stage 2** and again after **Stage 3**.
- **Out of scope for Stages 2–3**: No web UI, no database, no multi-user auth, no vision-language models (VLMs).

---

## 3. Stage 2 — Real-World Extraction Hardening

### S2-1. Gross Orientation Handling (`0° / 90° / 180° / 270°`) + Exact Inverse BBox Mapping
- **Problem**: Current deskew only handles `±15°`. Phone photos and duplex scans frequently arrive rotated `90°`, `180°`, or `270°`.
- **Implementation**:
  - In `preprocess.py`, detect gross orientation (`0 | 90 | 180 | 270` degrees) on pages that undergo preprocessing using RapidOCR's existing angle/text-orientation signal or a fast 4-way probe before running fine `±15°` deskew.
  - Add `rotation_deg: int = 0` (`0 | 90 | 180 | 270`) to `PagePreprocessMeta` and `PageInfo`.
  - In `extract.py`, compose the exact inverse of **both** fine deskew (`-skew_angle_deg`) and gross rotation (`-rotation_deg`) when mapping `bbox_working` back to source-file `bbox`, taking the axis-aligned bounding box of the 4 transformed corners in source dimensions (`source_width`, `source_height`).
- **Acceptance**:
  - A synthetic page rotated `90°` and `270°` extracts readable text cleanly and maps `bbox` back to the source page's rotated orientation within `<= 4 pt` of expected ground truth.

### S2-2. Photo / Uneven-Lighting Cleanup Mode (`--photo`)
- **Problem**: Phone photos of asset labels and shadowed desk scans have uneven illumination that reduces OCR accuracy under standard CLAHE alone.
- **Implementation**:
  - Add `--photo` / `--no-photo` (plus optional `"auto"` or explicit boolean flag, defaulting to `False` so clean scans stay fast) in `preprocess.py` and `cli.py` (`extract` and `batch`).
  - When active, apply background illumination normalization (e.g., morphological closing / large-kernel median or Gaussian division) prior to CLAHE and bilateral denoise so shadows are flattened without eroding thin strokes.
- **Acceptance**:
  - Unit/extraction test on a synthetic shadowed, uneven-lighting asset-label PNG demonstrates improved contrast and accurate OCR extraction.

### S2-3. Page Range Selection (`--pages`) & Batch Folder Processing (`batch`)
- **Implementation**:
  - Add `--pages` (e.g., `--pages 1-3,5`) to `ocrtool extract` to process only selected 1-indexed pages from multi-page PDFs (preserving original 1-indexed page numbers in `PageInfo` and `DocumentElement.page`).
  - Add `python -m ocrtool batch <input_dir> --out <out_dir>` supporting `--preprocess/--no-preprocess`, `--photo`, `--force-ocr`, `--table-mode`, `--recursive/--no-recursive`:
    - Processes all `.png`, `.jpg`, `.jpeg`, `.pdf` files in `<input_dir>`.
    - **Reuses a single initialized `DocumentConverter`** across files of the same pipeline config to eliminate repeated model-load overhead (~4–5s per file).
    - Writes each file's outputs to `<out_dir>/<relative_stem>/` plus `<out_dir>/batch_summary.json` with per-file status (`ok | failed`), page count, element count, elapsed seconds, and error isolation (one corrupt file does not abort the batch).
- **Acceptance**:
  - Test `--pages 2` on a 2-page PDF extracts only page 2 with `page == 2`.
  - Test `batch` on a temp folder containing a valid PDF, a valid PNG, and one invalid/corrupt file succeeds for the valid files and records the failure in `batch_summary.json`.

### S2-4. Low-Confidence & Handwriting Review Flags
- **Implementation**:
  - In `schemas.py` / `extract.py`, add per-page summary metadata on `PageInfo` (e.g. `low_confidence_count: int = 0` for elements `< 0.75`, `has_handwriting: bool = False` if Docling emits `HANDWRITTEN_TEXT` labels) and map `HANDWRITTEN_TEXT` cleanly in `_map_label_to_type` (or preserve a `handwriting` flag).
- **Acceptance**:
  - Verified in `elements.json` schema tests and surfaced in the CLI extraction summary table.

---

## 4. Stage 3 — Work Output Templates & Excel/CSV Export

### S3-1. Pluggable Extraction Templates (`src/ocrtool/templates.py`)
- **Implementation**:
  - Extract prompt/schema/validator definitions cleanly so `llm.py` runs any named template through the same resilient chunking, timeout/split retry, context-truncation detection, and deduplication engine.
  - Built-in templates:
    1. `compliance_matrix` (default): backward-compatible with `requirements` (`requirement`, `value`, `unit`, optional `mandatory: bool`, `source_element_ids`) + existing deterministic checks (`value_mismatch`, `unit_mismatch`, `label_unverified`, `missing_id`, `empty_citation`).
    2. `invoice`: header fields (`vendor`, `invoice_no`, `invoice_date`, `currency`, `grand_total`) + `line_items` (`description`, `quantity`, `unit_price`, `line_total`, `source_element_ids`), deterministically verifying cited IDs and numeric values/totals against `elements.json`.
    3. `asset_label`: (`manufacturer`, `model`, `serial_number`, `part_number`, `ratings`, `asset_tag`, `source_element_ids`) with deterministic citation and value verification.
    4. `form`: (`field_name`, `field_value`, `checked_state`, `source_element_ids`) with deterministic citation and value/label verification.
  - CLI:
    - `python -m ocrtool template <out_dir> --template <compliance_matrix|invoice|asset_label|form> [--xlsx/--no-xlsx] [--csv/--no-csv] [--crops/--no-crops]`
    - Keep `python -m ocrtool requirements <out_dir>` working identically (writing `requirements.json` and `validation_report.md`, plus optional `--xlsx` / `--crops` flags if requested).

### S3-2. Excel (`.xlsx`) & CSV Export (`src/ocrtool/spreadsheet.py`)
- **Implementation** (using already-installed `openpyxl==3.1.5`, zero new dependencies):
  - Write `<out_dir>/<template>.xlsx` and `<out_dir>/<template>.csv`.
  - **Sheet 1 (`Extracted`)**: Template columns + traceability columns (`Status`, `Pages`, `Source IDs`, `Min OCR Conf`, `Issues`, `Cited Source Text`, and `Crop File` when `--crops` is enabled).
  - Conditional cell fills on `Status` / confidence: green for `verified` (with `min_ocr_confidence >= 0.80`), amber for `low_confidence_warning`, red for any mismatch/missing status; frozen header row, auto-filter, wrapped text, sensible column widths.
  - **Sheet 2 (`Run Metadata`)**: Source file, template name, model, `schema_version`, per-chunk LLM timings & `tok/s`, summary counts, and prominent `INCOMPLETE RUN` warning row if any chunk failed.

### S3-3. Optional Verification Crops (`src/ocrtool/crops.py`)
- **Implementation**:
  - When `--crops` is passed to `template` or `requirements` (or `extract --crops` / standalone helper), render cropped PNG snippets (with small pixel padding, e.g. 12 px) from the original source PDF/image using source-coordinate `bbox`es into `<out_dir>/crops/<row_or_elem_id>.png`.
  - Link relative crop paths in `validation_report.md` and record the crop filename in `.xlsx` so a human reviewer can inspect flagged/extracted values directly against the original scan without a web UI.

---

## 5. Verification Checklist (Required Before Finishing)
1. **Unit & Integration Tests (`.\.venv\Scripts\pytest.exe -v`)**:
   - All existing 11 tests still pass with 0 warnings.
   - New tests cover:
     - `90°` / `270°` rotated synthetic page extraction + inverse bbox accuracy (`<= 4 pt`).
     - `--photo` shadowed/uneven-lighting preprocessing.
     - `--pages` range selection and `ocrtool batch` (converter reuse + error isolation + `batch_summary.json`).
     - All 4 templates (`compliance_matrix`, `invoice`, `asset_label`, `form`) with unit tests + mocked `httpx` responses.
     - `.xlsx` & `.csv` validation via `openpyxl` (sheets, headers, row values, fills, metadata).
     - `--crops` PNG generation and non-empty cropped image verification.
2. **Regression Acceptance (`_review/review_checks.py`)**:
   - `.\.venv\Scripts\python.exe _review\review_checks.py quick` passes all checks.
   - `.\.venv\Scripts\python.exe _review\review_checks.py dense` completes with high verification rate and writes `requirements.json`.
3. **Documentation**:
   - Update `README.md` with Stage 2–3 CLI commands, template guide, Excel/crop output details, and updated `schema_version` (`1.2` if bumped).
4. **Git Status**:
   - Two clean commits (`feat(stage2): ...` and `feat(stage3): ...`), `samples/` untouched/untracked, `models/` untouched, `git status` clean.
