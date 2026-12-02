# Fix request for ocrtool (ocr-plus) — review findings, 27 Nov 2026

You built `ocrtool` in this folder. A review and test run on this machine (Windows, Python 3.14.7, `.venv`, Ollama `qwen3.5:4b`) found the problems below. Fix them in priority order. **Do not add new features** (no UI, no new output types, no new commands) in this pass.

Evidence lives in `_review/`:
- `_review/review_checks.py`: reproduction script. Run with `quick` (checks 1–5) or `dense` (check 6).
- `_review/logs/*.txt`: output from the run that found these issues.

Use `review_checks.py` as part of your acceptance testing, and update it if your fixes change the APIs it calls.

## Ground rules
- Step 0: this folder is not a git repo. Run `git init`, then commit the current state as a baseline **before** changing anything. The existing `.gitignore` is fine. Commit after each priority group.
- Stay 100% offline at runtime. Don't touch `models/`.
- If you change the meaning of any `elements.json` / `requirements.json` field or add fields, bump `schema_version` to `"1.1"` and update the README schema section.
- Finish with: the full `pytest -v` suite passing, `python _review\review_checks.py quick` and `python _review\review_checks.py dense` showing the expected results listed under each item, and a README that reflects reality.

---

## P0 — correctness / crashes

### P0-1. Typed (digital) PDFs crash with `--no-preprocess`
**Repro:** `extract_document(samples/synthetic_spec_digital.pdf, ..., preprocess=False)`
**Result:**
```
pydantic ValidationError: PageInfo.page_ocr_score  Input should be less than or equal to 1 [input_value=nan]
```
Docling reports `ocr_score = NaN` for pages where no OCR ran. `extract.py` ~L334–338 passes it straight into `PageInfo`.

**Fix:** treat NaN/inf scores as `None`, everywhere a Docling score is read. Also make sure the per-element fallback at ~L547 never uses a NaN.

**Accept:**
- A typed PDF extracts without error in both modes.
- With `--no-preprocess`, the elements have `text_source == "native_pdf"` and `ocr_confidence == 1.0`.

### P0-2. Preprocessing rasterizes typed PDFs (on by default)
**Repro:** a typed PDF with default `--preprocess` gave `text_source={'ocr': 36}`: zero `native_pdf` elements, at 27.6 s/page. The text layer is thrown away and everything is re-OCR'd from images. That is slower, less accurate, and makes the README's `native_pdf` claim false by default.

**Fix:** in `preprocess.py`, detect per page whether a real text layer exists. Use pypdfium2 `page.get_textpage()` and a minimum-character threshold, e.g. ≥ 20 non-whitespace chars.
- All pages have text → skip preprocessing entirely and pass the original PDF through.
- No pages have text → current behaviour.
- Mixed → only rasterize and enhance the image-only pages. Build the working PDF from the original text pages plus the enhanced image pages, preserving page order.
- Record a per-page `preprocessed: bool` in `PageInfo`.
- Keep `--force-ocr` able to override this. `--force-ocr` with `--preprocess` should still rasterize every page.

**Accept:**
- A typed PDF with default flags yields `native_pdf` elements.
- The scanned sample still gets preprocessed.
- Add a test for a mixed PDF (page 1 typed, page 2 scanned image).

### P0-3. The validator never checks the requirement label or the unit
**Repro (`review_checks.py` check 2):** both of these come back `verified`:
- `requirement="Operating Temperature", value="4.5 kg"` citing the *Maximum Weight* value cell.
- `requirement="Maximum Weight", value="4.5", unit="lb"` citing a cell that says `4.5 kg`.

For a compliance tool, "verified" must mean the value belongs to the stated requirement.

**Fix in `llm.validate_requirements`:**
- **Label grounding.** For each requirement, build a context string: cited element texts + each cited table cell's `row_header` and `column_header` + the nearest preceding heading on the same page.
  - Require a meaningful token overlap between the normalized `requirement` and that context. Ignore stopwords and generic words like "requirement", "specification", "value", "rating", "limit", "target".
  - On failure → new status `label_unverified`.
- **Unit check.** If `unit` is non-empty, its normalized form must appear in the cited text or headers. On failure → new status `unit_mismatch`.
  - Normalize the same way as values (°C → degC, etc.).
  - Allow common equivalents only via a small explicit alias table (e.g. `V`, `VDC`, `V DC`). No fuzzy guessing.
- **Status priority:** `missing_id` > `empty_citation` > `value_mismatch` > `unit_mismatch` > `label_unverified` > `verified`.
- Add the new statuses to `schemas.ValidationStatus` and to the report.
- Tighten the system prompt so the model must cite the label cell together with the value cell for table rows.

**Accept:**
- Both repro cases above are no longer `verified`.
- The 10 legitimate requirements from the synthetic scanned spec still verify end-to-end with qwen3.5:4b.
- Unit tests cover each new status.

### P0-4. One slow or malformed LLM response kills the whole run and saves nothing
**Repro:**
- Check 5: `httpx.ReadTimeout` escapes uncaught. Only `ConnectError` is handled.
- Check 6: a single dense page (45-row spec table, 10,963 chars, under the 12,000-char chunk limit) sent as 1 chunk. It hit the hard-coded 180 s timeout → `PIPELINE FAILED after 180.2s: httpx.ReadTimeout`, and `requirements.json` was **not written**.

At ~13–15 tok/s on this CPU, 180 s ≈ 2,400 output tokens. 45 requirements need more than that.

**Fix in `llm.py`:**
- Catch `httpx.TimeoutException`, `httpx.HTTPStatusError`, `json.JSONDecodeError` and pydantic `ValidationError` **per chunk**.
  - Retry once. On a timeout, the retry should split the chunk in half by element lines.
  - Record failures in `LlmCallTiming` (add `status: "ok"|"failed"`, `error: str|None`), keep going, and always write `requirements.json` + `validation_report.md`, with a visible "incomplete run" banner if any chunk failed.
- Size chunks for output, not just input. Lower the default `--max-chars-per-call` (start at ~5,000 and measure), and/or cap chunk size by the number of table rows / candidate lines.
- Add a CLI `--timeout` option (default 300).
- Detect silent context truncation: if `prompt_eval_count >= num_ctx - 256`, mark the chunk failed with a clear error. Make `num_ctx` a CLI option.
- De-duplicate requirements across chunks (same normalized requirement + value + cited IDs).

**Accept:**
- `review_checks.py dense` completes and writes `requirements.json`, with most of the 45 rows verified.
- Unit tests with a mocked `httpx` cover: timeout → split-and-retry, bad JSON → chunk marked failed and run continues, Ollama down → existing clear error.

---

## P1 — traceability accuracy

### P1-5. Bounding boxes point at the deskewed working copy, not the user's file
**Repro (check 3):** for the same text, bboxes from the preprocessed run are offset from the raw run (the true position in the scanned input) by **dx up to 14 pt, dy up to 11 pt**. That's ~0.75 of a text line, for skews of −2.2° / +1.8°.

**Fix:** after extraction, map every bbox back to source-file coordinates.
- Apply the inverse of the deskew rotation (same centre, same angle, in rasterized-pixel space), then scale to PDF points.
- Take the axis-aligned box of the 4 rotated corners.
- Store source coordinates in `bbox`. Optionally keep the old box as `bbox_working`.
- Pages that were not preprocessed (P0-2) need no transform.

**Accept:** for matching text between the preprocessed and raw runs of `samples/synthetic_spec_scanned.pdf`, the max corner difference is ≤ 4 pt for at least 90% of elements. Add this as a test.

### P1-6. Confidence provenance is misleading
- `extract.py` ~L547–550: when neither tier matches, the element gets the **page-level** score but is labelled `text_source="ocr"`.
  - **Fix:** add `confidence_source: "cell_match" | "rapidocr_fallback" | "page_score" | "native_pdf" | "none"` to `DocumentElement`.
  - Page-level fallbacks must say `page_score` and leave `text_source="unknown"`.
- Tier-2 RapidOCR fallback runs a full page OCR if even one element on a native page is unmatched.
  - **Fix:** skip tier 2 for pages with no OCR text (fully native pages); use `native_pdf` there.
- Rounding bug (check 4): `out_raw` E0029 has `ocr_confidence=0.9999 < ocr_confidence_min=1.0`.
  - **Fix:** round both values the same way, then enforce `mean >= min`.

### P1-7. Number matching is stricter than it should be
Check 2 shows these as `value_mismatch`:
- `"4.50 kg"` vs cited `"4.5 kg"`
- `"-20 to 60"` vs cited `"-20 °C to +60 °C"`

**Fix:** compare numbers as numbers. Parse to `Decimal`, so `4.50 == 4.5`, and treat an explicit `+` as optional. Keep the sign check for `-` (−20 ≠ 20). Keep `"4"` vs `"4.5"` as a mismatch (it correctly is today).

---

## P2 — tests, cleanup, docs
- **Tests:**
  - `synthetic_docs["digital_pdf"]` is built but never used. Add digital-PDF tests for both preprocess modes.
  - Mark the live Ollama test with a `skipif` when `http://127.0.0.1:11434/api/tags` is unreachable or `qwen3.5:4b` is not listed.
  - Strengthen the DOCX test: check that all table values (e.g. `24 V DC`, `4.5 kg`, `36 months`) appear in `document.docx`, not just `IP66`.
- **`llm.py` cleanup:**
  - Delete the thinking-out-loud comment at ~L299–300.
  - The comment at ~L311–313 describes a "numeric tokens + word overlap" fallback that doesn't exist. Delete it, or make it match the P0-3/P1-7 logic.
- **`page_header` / `page_footer`:** `doc.iterate_items()` uses the BODY layer by default, so these types never appear. Either iterate the furniture layer too, or remove them from the schema. Pick one and document it.
- **Timings:** per-page `extract` time is `total / pages`. Rename it to `extract_est`, or measure it per page.
- **Deprecation warnings** seen in pytest (12 warnings). Resolve the ones that are ours:
  - `force_full_page_ocr` is deprecated → use `OcrMode.FULL_PAGE`.
  - `generate_table_images` is deprecated.
- **README:**
  - State that the benchmark uses a synthetic document generated by the test suite.
  - Add the P0-4 timeout/chunking behaviour.
  - Update the schema section.

## Reference: current baseline (before fixes)
- `pytest -v`: 7 passed, 12 warnings, 114 s. Live Ollama test: 10/10 verified, 57.9 s, 14.7 tok/s.
- Scanned 2-page spec: preprocess 8.7 s/page, raw 3.9 s/page (warm run).
- Typed PDF, default flags: all OCR, 27.6 s/page (cold run). Typed PDF, `--no-preprocess`: crash (P0-1).
