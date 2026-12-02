# Fix request: ocrtool web UI + API — review of commit 7c0b381 (1 Dec 2026)

Tested on this machine:
- `pytest -q`: **26 passed** (5 min 14 s).
- In-process API edge-case checks: `_review/ui/api_checks.py`, output in `_review/ui/logs/api.txt`.
- Manual UI testing in a browser against `python -m ocrtool ui --runs-dir _review/ui/api_runs`.

The core flow works:
- Upload → extract → template → review → export reviewed works end to end.
- Overlays line up on skewed scans.
- Path traversal is blocked.
- Bad uploads are rejected.

Fix the issues below in priority order. **No new features in this pass.** Add a regression test for every P0/P1 item. Commit per priority group. Re-run `_review/ui/api_checks.py` at the end and update its expectations where your fixes change behaviour.

---

## P0 — data integrity

### P0-1. Re-running a template applies old review decisions to whatever rows come back
`<template>_review.json` is keyed only by `row_index`. When a template is re-run, the new `<template>.json` replaces the old one, but the review file is kept and merged by row number. Nothing checks that row N is still the same requirement.

**Seen:** after a UI re-run, row 1 kept its "edited" status and edited value. Here the LLM happened to return the same order. With a different model, think mode, or page range, approvals and edits would silently attach to different requirements, and "Approved" in the exported sheet would be wrong.

**Fix:**
- Store a fingerprint per reviewed record in `RecordReview`: normalized raw fields + `source_element_ids`.
- On merge/export, apply a review only if the fingerprint matches. On a re-run, re-bind reviews to the new row with the same fingerprint where one exists.
- Move unmatched reviews to an `orphaned` list and show them in the UI and report ("N earlier review decisions no longer match any row").
- Before re-running a template that has reviews, the UI must confirm with the user.

**Test:** review rows, re-run with records in a different order (mock the LLM), and assert each review follows its original record.

### P0-2. Spreadsheet formula injection in `.xlsx` exports
openpyxl stores any string starting with `=` as a live formula.

**Seen:** a reviewed value of `=HYPERLINK("http://example.com","click")` was written as cell type `f` (live formula) in `compliance_matrix_reviewed.xlsx`. The same path exists for raw LLM-extracted values in `<template>.xlsx`, and for values in OCR'd client documents.

**Fix:**
- In `spreadsheet.py` and `review.py`, write every text cell as a string. Set `cell.data_type = "s"`, or prefix with `'`, for values starting with `= + - @` or a tab/CR.
- Apply the same escaping in the CSV writers.
- Don't break legitimate values: `-20 °C to +60 °C` must still display as written.

**Test:** export rows whose values start with each of those characters. Assert no cell has `data_type == "f"` and the displayed text is unchanged.

### P0-3. Review edits accept any JSON type, then break export permanently
`PATCH .../records/{row}` with `edited_fields: {"value": {"nested": [1,2]}}` returns 200 and persists. The UI then shows `[object Object]`. Every later `export-reviewed` returns 400 (`Cannot convert {...} to Excel`) until the row is reset.

**Fix:** type `edited_fields` as `dict[str, str | int | float | bool | None]`, so FastAPI rejects other types with a 422.

---

## P1 — broken behaviour

### P1-4. Jobs interrupted by a server restart stay "running" forever
If the server stops mid-job, `job.json` keeps `status: extracting` (or `queued` / `running_template`). After restart, the UI auto-selects that run (it's the newest), shows a permanent EXTRACTING banner, and polls every 750 ms indefinitely.

**Fix:** in `JobManager.__init__`, mark any run in an active state as `failed`, with `error="Interrupted: server stopped before this job finished"`. Optionally offer a "Retry" button in the UI that re-queues it with the stored `options`.

### P1-5. Viewer shows phone photos in the wrong orientation; overlays miss the text
`jobs.render_page_png` opens images with PIL without applying EXIF orientation. The OCR path (cv2/Docling) does apply it.

**Seen:** a JPEG with EXIF orientation 8: the viewer PNG was 400×800 (sideways) while `elements.json` page size was 800×400. Boxes were drawn over blank areas.

Also suspicious: with preprocessing on, the same image reported `rotation_deg = 180` even though it was only 90° off before EXIF correction. Verify the gross-orientation detector on EXIF-rotated input.

**Fix:**
- Apply `ImageOps.exif_transpose` in `render_page_png`, and anywhere else a source image is opened (crops too).
- Make sure every path agrees on one coordinate frame: EXIF-corrected source.

**Test:** an EXIF-rotated JPEG (orientations 3, 6, 8). Viewer PNG dimensions equal the `PageInfo` dimensions, and a known text box lands on its text.

### P1-6. Polling wipes the review UI while any job runs on the open run
`app.js` `loadRun()` re-schedules itself every 750 ms **without** `preserveSelection`. Each tick it:
- re-fetches `/elements` and `/templates/...`,
- calls `viewer.setRun(...)`,
- calls `review.setRun(...)`, which resets `editingRowIndex` and `focusedRowIndex`.

**Seen:** after clicking Re-run Template, I opened the edit form on row 2. Within 3 s it closed and focus jumped back to row 1. Any typing in the edit form or note box is lost. The network log shows about 4 requests per second, each re-downloading the full `elements.json`.

**Fix:**
- While a job is active, poll **only** `GET /api/runs/{id}` (job status).
- Reload elements/template data once, when the status changes to `done` or `failed`.
- Never reset focus, edit state, zoom or page during polling.
- Also update the run dropdown label: it showed `spec.pdf [done]` while the banner said RUNNING_TEMPLATE.
- Ignore late responses for a run that is no longer selected (track a request token).

### P1-7. Inspector panel shows the previous run's element after switching runs
After switching from `spec.pdf` to `phone.jpg`, the bottom inspector still showed `E0005 … Firmware must operate offline…` from the spec. Clear the inspector in `viewer.setRun` / `viewer.clear`.

### P1-8. Status overwrites when a template is queued during another job on the same run
`submit_template` writes `status="queued"` into the same `job.json` that a running worker is updating. The banner flips between states, and if the running job finishes last it overwrites the queued state.

**Fix:** reject (409) template submission while that run has an active job, or keep a per-run queue list instead of one shared status. Disable the Run/Re-run buttons in the UI while the run is active.

---

## P2 — smaller issues
- **Validate `pages` at upload time.** Use `parse_page_range` against the real page count and return 400 instead of a queued job that fails later (`pages=abc` currently → 202 then `failed`).
- **Low-confidence threshold is inconsistent.** The Elements Inspector hard-codes `< 0.75` (`index.html` L58/L112, `app.js` L485). Everything else uses 0.80. Use one value from `/api/health` or a shared setting.
- **Re-running a template from the UI ignores options.** `triggerTemplate` always sends `think:false, crops:false`. Use the same options panel as upload, or the run's stored `options`.
- **404 noise for unrun templates.** `GET /templates/{tpl}` returns 404 for templates not yet run, producing console errors on every run switch. Return 200 with `{"exists": false}`, or have the UI check `job.templates_run` first.
- **`job.json` is downloadable** via `/files/job.json`. It's internal: block it like `_page_cache`, or explicitly allow it, but be consistent with `_RESERVED_FILENAMES`.
- **`--open <dir>` writes `_page_cache/` into the user's CLI output folder.** Put the cache for external runs under `runs_dir/_external_cache/<id>/` instead.
- **Run IDs use UTC timestamps** (e.g. `20261130_2235…` for a 1 Dec 06:35 local upload). Use local time in the ID, or show local time in the UI.
- **Upload size.** `api_create_run` reads the whole file into memory with no limit. Add a configurable cap (e.g. 200 MB) and stream to disk.
- **Shutdown.** Ctrl+C waits for the running job to finish (`shutdown(wait=True)`), which can take minutes. Cancel queued work (`cancel_futures=True`) and mark the in-flight job as interrupted (see P1-4).

## Acceptance
- `pytest -q` passes, including new tests for P0-1…P1-8.
- `_review/ui/api_checks.py` shows:
  - the formula cell exported as text,
  - the dict edit rejected with 422,
  - the stale run marked `failed` after restart,
  - viewer PNG dimensions matching page dimensions for the EXIF JPEG.
- Manual check: start a template re-run, open a row's edit form, type for 10 s. Nothing resets. When the run finishes, reviews stay attached to the same requirements.
