# 08: Extraction modes (incl. handwriting), model pre-warming, model settings

**Order:** after 07 is committed. Do it as **3 commits** (A, B, C below), with `pytest -q` green after each.
Tests must never need a real Ollama or real model downloads: mock them.

## Background (measured by Claude on this PC, 2 Dec)
- The user's handwritten notepad photo (`_review/fixtures/handwriting_note.jpeg`) took **47 s**.
  - **44 s of that was the first-job model load.** A warm run of the same pipeline takes 3.1 s, and RapidOCR alone takes 0.4 s.
  - **The text was wrong in every OCR configuration:** `opcode →> ingtru ction type V decode ← fidds`.
  - **The errors are hidden:** it still reported `ocr_confidence` 0.91 and `has_handwriting=False`, so confidence can't be used to detect handwriting automatically.
- **The installed Ollama vision models read it exactly.** Expected text: `opcode → instruction / type / ↓ / decode ← fields`.

  | Model | First load | Warm |
  |---|---|---|
  | `qwen3.5:0.8b` | 11 s | 0.6 s |
  | `qwen3.5:2b` | 14.5 s | 1.2 s |
  | `qwen3.5:4b` | 18 s | 2.2 s |
  | `gemma3:4b` | 16 s | 1.5 s |

  `qwen2.5vl:7b` and `gemma4:e2b` fail with out-of-memory (Vulkan buffer) errors.
- This is one sample, and vision LLMs can invent plausible text. That's why the design below keeps the OCR reading
  as a cross-check and keeps each line's box, so the result stays traceable.

---

## Commit A: extraction modes + handwriting pipeline
### Modes
Add one user-facing option, `mode`: `"document" | "photo" | "handwriting"`. It's applied in the API, the CLI and job options.

| Mode | Meaning | Pipeline |
|---|---|---|
| `document` (default) | Typed or printed PDFs and scans | the current pipeline, unchanged (`preprocess=True`, `photo=False`) |
| `photo` | Phone photo of a printed page | the current pipeline with `photo=True` |
| `handwriting` | Handwritten notes, whiteboards, sticky notes | the new pipeline below |

**Backward compatibility:**
- `POST /api/runs` and the CLI still accept `photo` / `--photo`.
- If `mode` is absent, derive it: `photo=True` → `"photo"`, otherwise `"document"`. If both are given, `mode` wins.
- `extract`/`batch` get `--mode`. Existing flags keep working as overrides under the Advanced options.
- Store `mode` in `job.json` options and in `elements.json` `engine`.

### Handwriting pipeline (new module, e.g. `src/ocrtool/handwriting.py`)
Docling is **skipped** entirely in this mode.
1. **Load and preprocess the page**, the same way as `photo` mode: EXIF, gross orientation, deskew, illumination. Reuse the existing `preprocess` functions and `PagePreprocessMeta`.
   - For PDFs, render each selected page (respect `pages`) and process each one.
2. **Find the text lines** with RapidOCR, using the same ONNX models and params as `confidence.py`.
   - Run det + cls + rec on the working image to get each line's box, the OCR text (`ocr_text`) and the OCR score.
   - Reuse a single cached RapidOCR reader, because initialising it costs time.
3. **Read each line with the vision model.**
   - For each line box (top-to-bottom, then left-to-right), crop it with padding (~25% of the box height, at least 6 px) and send the crop as base64 PNG to Ollama `/api/chat`.
   - Request settings:
     - model = vision model (see Commit C)
     - `stream=false`, `think=false`, `options.temperature=0`, `options.num_predict=64`, `keep_alive="30m"`
     - prompt: *"Transcribe the handwritten text in this image exactly. Keep arrows as → ← ↑ ↓. Output only the text, nothing else."*
   - Strip quotes and backticks from the reply, and collapse whitespace.
   - Put the Ollama call in the existing `llm/client.py` (e.g. `call_ollama_vision`), reusing its timeout and error classes.
4. **Score each line by agreement:** `agreement = SequenceMatcher(None, norm(ocr_text), norm(vlm_text)).ratio()`,
   where `norm` lower-cases and keeps letters and digits only. An empty `norm` on both sides counts as 1.0.
   - **Hallucination guard:** if `len(norm(vlm_text)) > 2 * len(norm(ocr_text)) + 12`, or `vlm_text` is empty,
     set the element's text to `ocr_text` and set `vlm_rejected=True`.
5. **Build one element per line:**

   | Field | Value |
   |---|---|
   | `text` | the vision model's text (or the OCR text when rejected) |
   | `type` | `"paragraph"` |
   | `is_handwritten` | `True` |
   | `bbox` | the line box mapped to source coordinates with the existing `_map_bbox_working_to_source`, keeping `bbox_working` |
   | `text_source` | new literal `"vision_llm"` |
   | `confidence_source` | new literal `"vision_agreement"` |
   | `ocr_confidence` | `agreement` |
   | `ocr_text` | new optional field: OCR's reading |
   | `vlm_rejected` | new optional `bool`, default `False` |

   - Lines with agreement below the existing low-confidence threshold (0.80) are therefore flagged for review in the UI.
     That's intended: handwriting should be reviewed.
   - `PageInfo.has_handwriting = True`.
6. **Write `document.md` and `.docx` from the line elements in reading order.** Group lines whose vertical centres fall within ~0.6× of the median line height into one line, then join the groups with newlines.
   Templates must still work on handwriting runs, since they read `elements.json`.
7. **Fallback:** if Ollama is unreachable, the model isn't installed, the model has no vision capability, or a call errors (including out-of-memory):
   - Use the OCR text for the affected lines, with `confidence_source="rapidocr_fallback"`.
   - Add a plain-English note to new `engine.notes: list[str]`, e.g. "Handwriting model unavailable (reason) — showing basic OCR text, which is often wrong for handwriting."
   - The job still finishes as `done`. If a call fails with out-of-memory, stop calling that model for the rest of the job.
8. **Bump `schema_version` to `"1.3"`.** The changes are additive: the new literals plus the optional `ocr_text`, `vlm_rejected` and `engine.notes`.
   Old 1.2 files must still load. Update `docs/outputs.md`.

### Tests (Ollama mocked)
- **Line reading:** mocked vision replies become element texts with the correct bbox mapping; `agreement` is calculated as specified.
- **Hallucination guard:** a long invented reply falls back to the OCR text, with `vlm_rejected=True`.
- **Ollama down:** the job is `done`, `engine.notes` is populated, and `confidence_source` is `rapidocr_fallback`.
- **Out-of-memory error:** the model is called only once per job.
- **Mode handling:** `mode` is derived from the legacy `photo` flag, and the API and CLI accept `--mode`.
- **Schema:** a 1.2 `elements.json` still loads.

Commit: `feat(modes): document/photo/handwriting extraction modes with vision-LLM line reading`

---

## Commit B: pre-warm models at startup
- Add `create_app(..., prewarm: bool = False)`. The `ui` CLI command passes `prewarm=True`. **Tests keep the default `False`**, so they stay fast.
- On startup, a background thread in the lifespan:
  1. Builds the default Docling converter through the existing `JobManager` cache (fast tables, no force-OCR).
     It must use the same lock and cache, so a job submitted during warm-up waits rather than building a second one.
  2. Initialises the cached RapidOCR reader.
  3. If Ollama is reachable and the configured vision model is installed, preloads it (`/api/generate` with `{"model": m, "keep_alive": "30m"}` and no prompt).
     Text-model warming isn't needed.
  4. Any failure is recorded rather than raised.
- `/api/health` gains `warmup: {"ocr": "loading|ready|failed", "vision_model": "skipped|loading|ready|failed", "detail": str|null}`.
- **UI:**
  - The Models status label shows **Loading models…** until `ocr` is `ready`, then **Ready**.
  - Uploads are still allowed during warm-up.
  - While warm-up is still running, the queue shows "Preparing models (first run only)…".
- **Tests:**
  - `prewarm=True` with a patched `ocrtool.jobs.build_converter` calls it exactly once.
  - A job submitted during warm-up reuses that same converter.

Commit: `perf: pre-warm OCR converter and vision model at UI startup`

---

## Commit C: model settings
- **Settings file:** `settings.json` in the runs dir, holding `{"text_model": str, "vision_model": str, "default_mode": "document"}`.
  - Defaults come from `config.py`: `DEFAULT_MODEL` (`qwen3.5:4b`), a new `DEFAULT_VISION_MODEL = "qwen3.5:2b"`, and `"document"`.
  - The 2b is the default rather than the 0.8b because a single sample isn't enough to trust the smallest model; the user can change it.
  - Write it atomically with `utils._atomic_write_text`.
- **API:**
  - **`GET /api/settings`:** returns the current settings.
  - **`PUT /api/settings`:** validates the values. If Ollama is reachable, both models must be installed, and `vision_model` must have the `vision` capability.
    If Ollama isn't reachable, it accepts the values and returns a warning.
  - **`/api/health` additions:**
    - `ollama_model_info: [{name, parameter_size, capabilities}]`, fetched via Ollama `/api/show`. Cache it for 5 minutes, because health is polled.
    - `failed_models: {name: last_error}`, which records out-of-memory and load errors seen during jobs and is persisted in `settings.json`.
- **Which model a job uses:** an explicit request parameter wins, then `settings.json`, then the `config.py` default.
  This applies to uploads, template runs and template re-runs.
- **CLI:** add `--vision-model` to `extract` and `batch`. `--model` stays as it is. The CLI does not read `settings.json`; that's UI-only.
- **UI:**
  - A **Settings** button (gear) in the top bar opens a panel with three controls:
    - **Text model (templates)** dropdown: models with `completion` capability, excluding embedding-only ones.
    - **Handwriting model** dropdown: models with both `vision` and `completion`.
    - **Default mode** selector.
  - Show each model's parameter size. Mark entries in `failed_models` as "(failed to load last time)".
  - Remove the free-text "Ollama model" box from the upload dialog; uploads use the settings.
- **Upload dialog:** a mode picker with three cards (Printed document / Photo of a document / Handwritten notes), pre-selected from `default_mode`.
  The existing options (preprocess, force OCR, table mode, pages, DPI, crops) move into a collapsed **Advanced** section.
  Keep the wording plain; prompt 09 adds the help text.
- **Tests:**
  - settings get/put, with validation against mocked Ollama capabilities
  - the precedence order (request > settings > default)
  - the health cache
  - `failed_models` recording

Commit: `feat(settings): selectable text and handwriting models, persisted settings, mode picker`

---

## After all three
- Update `docs/web-app.md`, `docs/cli.md`, `docs/outputs.md` and `docs/troubleshooting.md`. Add troubleshooting entries for "handwriting comes out wrong" and "model failed to load (out of memory) → pick a smaller one in Settings".
- In your summary, list any design point you had to change and why. Claude will verify on this PC with the fixture photo
  (target: handwriting mode reads it correctly, and a warm run takes under 5 s).
