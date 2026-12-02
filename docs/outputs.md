# Outputs & Schemas

## Generated Files

### Document Extraction (`extract` / UI upload)
| File / Folder | Purpose |
|---|---|
| `elements.json` | Traceable document elements, page metadata, timings, and OCR confidence provenance (`schema_version: "1.3"`, backward-compatible with `"1.2"`). |
| `document.md` | Full document text exported as Markdown by Docling. |
| `document.docx` | Formatted Word document built from `elements.json`. |
| `crops\<element_id>.png` | Padded source-coordinate PNG crops per element (when `--crops` is enabled during `extract`). |

### Template & Review Outputs (`template`, `requirements`, UI review)
| File / Folder | Purpose |
|---|---|
| `<template>.json` | Immutable validated records, citations, bboxes, LLM call telemetry, and summary counts. |
| `<template>_report.md` | Markdown summary with validation table, low-confidence warnings, crop links, and any `Orphaned Review Decisions`. |
| `<template>.xlsx` | Raw workbook with `Extracted` (frozen header, auto-filter, status fills) and `Run Metadata` sheets. All string cells are forced to `data_type = "s"` (no live Excel formulas). |
| `<template>.csv` | Raw CSV written with UTF-8 BOM (`utf-8-sig`) and formula-prefix escaping (`'`). |
| `<template>_review.json` | Human review overrides (`approved` / `edited` / `rejected`), notes, content fingerprints, and `orphaned` reviews. Kept separate from immutable `<template>.json`. |
| `<template>_reviewed.xlsx` | Audited workbook adding `Review Status`, `Reviewer Note`, and `Original Value` columns, plus an `Orphaned Reviews` sheet when unmatched earlier reviews exist. |
| `<template>_reviewed.csv` | Audited CSV with UTF-8 BOM (`utf-8-sig`) and formula escaping (`'`). |
| `crops\<template>_0001.png` | Padded source-coordinate PNG crop for each extracted row (when `--crops` is enabled). |
| `requirements.json`, `validation_report.md`, `requirements.xlsx`, `requirements.csv` | Legacy equivalents written by `ocrtool requirements` (the UI automatically adapts `requirements.json` for `compliance_matrix`). |

### Workspace, Batch & Cache Files
| File / Folder | Purpose |
|---|---|
| `job.json` | UI run lifecycle state, options, progress, and discovered `templates_run` (blocked from `/api/runs/{id}/files/` download). |
| `settings.json` | Persisted UI preferences (`text_model`, `vision_model`, `default_mode`) and `failed_models` error history stored in the root `runs/` folder. |
| `batch_summary.json` | Per-file outcomes, counts, timings, and errors written by `ocrtool batch`. |
| `_page_cache\page_<n>.png` | Cached EXIF-corrected / rasterized page PNGs inside each UI run directory (`_external_cache\<run_id>\` under `runs_dir` for `--open` directories). |

---

## JSON Schema Reference (`schema_version: "1.3"`)

### `elements.json` (`DocumentElements`)
- `schema_version`: `"1.3"` (older `"1.2"` files remain readable)
- `source_file`, `source_path`: filename and optional resolved path for `--crops`
- `generated_at`: UTC ISO timestamp
- `engine`: `{name, version, ocr_engine, preprocessed, photo_mode, mode, table_mode, confidence_tier, notes}`
  - `mode`: `"document" | "photo" | "handwriting"`
  - `confidence_tier`: `"docling_cells" | "rapidocr_fallback" | "mixed" | "vision_agreement" | "none"`
  - `notes`: optional list of plain-English runtime warnings (e.g. handwriting vision model fallback reason)
- `pages[]` (`PageInfo`): `{page, width, height, preprocessed, rotation_deg, skew_angle_deg, page_ocr_score, low_confidence_count, has_handwriting, timings_sec: {preprocess, extract_est}}`
  - `rotation_deg`: `0 | 90 | 180 | 270`
  - `low_confidence_count`: count of elements on that page with `ocr_confidence < 0.80`
- `timings_sec`: `{preprocess_total, extract_total, confidence_map_total, export_total, total, sec_per_page}`
- `elements[]` (`DocumentElement`):
  - `id`: `"E0001"`
  - `type`: `heading | paragraph | list_item | table_cell | caption | footnote | page_header | page_footer | handwritten_text | other`
  - `level`: heading level or `null`
  - `text`: extracted string
  - `page`: original 1-indexed page number
  - `bbox`: `{x0, y0, x1, y1, origin: "top_left", norm: [nx0, ny0, nx1, ny1]}` in **source-file coordinates** (EXIF-corrected for images)
  - `bbox_working`: optional working-page bbox before inverse rotation/deskew mapping (`null` if page was not preprocessed)
  - `ocr_confidence`: char-weighted mean confidence (`0.0–1.0`, `>= ocr_confidence_min`, `1.0` for `native_pdf`, or `SequenceMatcher` agreement for `"vision_agreement"`)
  - `ocr_confidence_min`: minimum overlapping OCR cell confidence
  - `text_source`: `"ocr" | "native_pdf" | "hybrid" | "vision_llm" | "unknown"`
  - `confidence_source`: `"cell_match" | "rapidocr_fallback" | "page_score" | "native_pdf" | "vision_agreement" | "none"`
  - `is_handwritten`: boolean (`true` for `HANDWRITTEN_TEXT` and handwriting mode)
  - `ocr_text`: optional underlying RapidOCR line reading retained for cross-checking `"vision_llm"` elements
  - `vlm_rejected`: boolean (`true` if the hallucination guard rejected an empty/overlong vision reply and fell back to `ocr_text`)
  - `table`: `{table_id, row, col, row_span, col_span, is_header, column_header, row_header}` for `table_cell` items

### `<template>.json` / `requirements.json`
- `schema_version`: `"1.2"`, `template` (for `<template>.json`), `source_elements_file`, `source_file`, `model`, `think_enabled`, `num_ctx` (`8192`), `incomplete` (`bool`), `generated_at`, `timings_sec`, `summary`, `header` (`dict | null`)
- `llm_calls[]` (`LlmCallTiming`): `{chunk_index, pages, chars_sent, wall_time_sec, prompt_eval_count, eval_count, eval_duration_sec, tokens_per_sec, status ("ok" | "failed"), error}`
- `records[]` / `requirements[]`: `status` is `verified | missing_id | empty_citation | value_mismatch | unit_mismatch | label_unverified`, with `issues[]`, `pages[]`, `bboxes[]`, `min_ocr_confidence`, `low_confidence_warning`, `cited_texts`, and optional `crop_file` (`"crops/..."`).

### `batch_summary.json`, `job.json`, and `<template>_review.json`
- `batch_summary.json`: `{schema_version, input_dir, generated_at, total_files, succeeded, failed, total_elapsed_sec, files[]}`
- `job.json`: `{schema_version, run_id, source_file, source_relpath, created_at, updated_at, status, stage_message, progress: {current, total, detail}, options, templates_run, error, is_external}`
- `<template>_review.json`:
  - `{schema_version, template, updated_at, records: {<row_index>: RecordReview}, orphaned: [RecordReview]}`
  - `RecordReview`: `{row_index, review_status ("pending" | "approved" | "edited" | "rejected"), edited_fields (scalar values only), reviewer_note, updated_at, fingerprint, original_fields, original_source_element_ids}`
