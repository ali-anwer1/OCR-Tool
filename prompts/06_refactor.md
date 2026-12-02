# Refactor: split oversized modules, remove duplication (no behaviour change)

**Do this after `prompts/05_docs-readme-launcher.md` is committed.**
This is a pure restructuring. The program must behave exactly as before.

## Ground rules
- **No logic changes.** No renamed public functions, no changed defaults, no new features, no bug fixes.
  If you find a bug, list it in your summary and leave it alone.
- **Keep every existing import path working.** Old modules become packages or thin re-exports, so all current
  imports in `tests/`, `_review/` and `src/` keep resolving. The required imports are listed at the bottom.
- **Don't edit tests,** except where a test imports a private name you had to move and a re-export isn't possible.
  List any test you touched, with the reason.
- **No reformatting sweeps.** Move code as-is; don't run a formatter over whole files. The diffs have to stay reviewable.
- **One commit per stage.** Run `pytest -q` after each stage; it must stay at **36 passed** (or 37 after the CSV BOM test).
  If a stage can't pass, stop and report rather than pushing on.
- **Targets:**
  - No module over ~500 lines, unless splitting it further would just scatter tightly coupled code. Say so if you leave one over.
  - No function over ~120 lines.

## Stage 0: baseline (no commit)
Before touching anything, save these to `_review/refactor_baseline/`:
- `pytest -q` output
- `python -m ocrtool --help` and `--help` for each subcommand
- `python -m ocrtool extract samples/synthetic_spec_digital.pdf --out _review/refactor_baseline/extract_digital`

## Stage 1: shared helpers and config
- **New `src/ocrtool/utils.py`:**
  - `_utc_now_iso` and `_atomic_write_text` are duplicated in `jobs.py` and `review.py`. Keep one copy here and import it in both places.
  - Check whether `safe_resolve_under` / `validate_run_id` logic is duplicated anywhere. If it is, consolidate it here.
    `ocrtool.jobs.safe_resolve_under` and `ocrtool.jobs.validate_run_id` must still import.
- **New `src/ocrtool/config.py`:**
  - Move all the `DEFAULT_*` constants into it: `DEFAULT_MODEL`, `DEFAULT_OLLAMA_URL`, `DEFAULT_MAX_CHARS_PER_CALL`,
    `DEFAULT_MAX_UNITS_PER_CALL`, `DEFAULT_TIMEOUT_SEC`, `DEFAULT_NUM_CTX` (`llm.py`), `DEFAULT_MAX_UPLOAD_BYTES` (`jobs.py`),
    `DEFAULT_MIN_TEXT_CHARS` (`preprocess.py`), `DEFAULT_LOW_CONF_THRESHOLD` (`schemas.py`).
  - Add a constant for the literal `0.80` threshold defaults used in function signatures, if any. It must be the same value.
  - Re-export each constant from its old module.
- Commit: `refactor: shared utils and config module`

## Stage 2: `templates.py` → `templates/` package
| File | Contents |
|---|---|
| `templates/base.py` | `TemplateSpec`, the `TEMPLATES` registry, `get_template`, `list_templates` |
| `templates/matching.py` | shared validation helpers: `normalize_for_match`, numeric token parsing, `_value_matches_cited`, `_unit_matches_context`, `_label_grounded`, `_build_validation_context`, `_resolve_citation`, `_append_low_conf_issue`, `_make_record` |
| `templates/compliance_matrix.py`, `invoice.py`, `asset_label.py`, `form.py` | each template's prompt, parse, dedup, validate and `TemplateSpec` |
| `templates/__init__.py` | re-exports everything `ocrtool.templates` exposed before |

- Registration order must stay the same; `list_templates()` returns the same order.
- Use `git mv` for the largest piece so history follows.
- Commit: `refactor: split templates into package, one file per template`

## Stage 3: `llm.py` → `llm/` package
| File | Contents |
|---|---|
| `llm/client.py` | `OllamaTimeoutError` / `OllamaRequestError` / `OllamaResponseError`, `call_ollama_template`, `call_ollama_requirements` |
| `llm/chunking.py` | `_format_single_element`, `format_elements_for_prompt`, `_group_page_units`, `chunk_elements_by_page`, `_split_chunk_prompt` |
| `llm/pipeline.py` | `_run_chunked_ollama_extraction`, `run_template_pipeline`, `run_requirements_pipeline`, `validate_requirements`, `_compute_status_summary` |
| `llm/reports.py` | `render_validation_report`, `render_template_report` |
| `llm/__init__.py` | re-exports every name previously importable from `ocrtool.llm`, including the `DEFAULT_*` constants |

- **Keep the legacy `requirements` path** (`run_requirements_pipeline`, `RequirementsOutput`, `requirements.*` files). It's still wanted.
- Commit: `refactor: split llm into client, chunking, pipeline, reports`

## Stage 4: break up `extract_document` (`extract.py`)
- Split the ~390-line `extract_document` into private helpers, roughly:
  1. resolve inputs and pages
  2. preprocess / render working pages
  3. run Docling
  4. collect elements and map confidence
  5. map bboxes back to source
  6. assemble `DocumentElements` and export
- **New `src/ocrtool/confidence.py`:** move `_NormCell`, `_clamp01`, `_finite_unit_score`, `_match_confidence` and `_run_rapidocr_fallback_on_pages`.
- **New `src/ocrtool/geometry.py`:** move `_to_schema_bbox`, `_docling_bbox_to_top_left`, `_box_area` and `_map_bbox_working_to_source`.
- `ocrtool.extract` must still export `extract_document`, `extract_batch`, `build_converter` and `resolve_models_dir`.
- Commit: `refactor: decompose extract_document; confidence and geometry modules`

## Stage 5: page rendering out of `jobs.py`
- **New `src/ocrtool/render.py`:**
  - holds `SourceRenderError` and a function that renders one page of a source PDF or image to a PNG
    (the current image/PDF branches of `JobManager.render_page_png`, unchanged)
  - `ocrtool.jobs.SourceRenderError` must still import, and `server.py` must still catch it
- `JobManager.render_page_png` keeps its caching and validation and delegates the actual rendering.
- **Important:** `tests/test_server_jobs_review.py` patches `ocrtool.jobs.build_converter`.
  `JobManager` must keep looking up `build_converter` through the `ocrtool.jobs` module namespace, so don't import it under another name elsewhere.
- Look for any other clearly separable chunk in `JobManager` (~690 lines), for example upload handling or run discovery.
  Extract it only if that's clean.
- Commit: `refactor: move page rendering out of JobManager`

## Stage 6: final check (no commit unless something needed fixing)
- Re-run everything from Stage 0 and diff it against the baseline:
  - `--help` output must be identical.
  - `elements.json` must match except for timing/timestamp fields. List which fields differed.
- Print a line-count table of `src/ocrtool/**/*.py`, before and after.
- Delete nothing in `_review/refactor_baseline/`; Claude will use it to verify.

## Imports that must keep working (from tests and harnesses)
```
from ocrtool import jobs                      # jobs.build_converter must be patchable
from ocrtool.cli import app
from ocrtool.extract import extract_document, extract_batch, build_converter, resolve_models_dir
from ocrtool.jobs import JobManager, safe_resolve_under, validate_run_id, SourceRenderError, RunBusyError, UploadTooLargeError
from ocrtool.llm import call_ollama_requirements, validate_requirements, run_requirements_pipeline,
                        run_template_pipeline, chunk_elements_by_page, DEFAULT_MODEL, DEFAULT_OLLAMA_URL
from ocrtool.preprocess import PagePreprocessMeta, render_pages_to_images, rotate_90_cw, parse_page_range,
                               SUPPORTED_IMAGE_EXTS, SUPPORTED_PDF_EXTS
from ocrtool.review import export_reviewed_spreadsheet, load_review_state, update_record_review
from ocrtool.schemas import (all current names)
from ocrtool.server import create_app
from ocrtool.spreadsheet import escape_csv_cell, _SAFE_NEGATIVE_MEASUREMENT_RE, export_template_spreadsheet
from ocrtool.templates import get_template, list_templates, TEMPLATES, TemplateSpec
```
Before starting, grep `tests/` and `_review/` for any other `from ocrtool... import` lines and keep those working too.

## After the refactor
Update `docs/architecture.md` (module map and diagram) to match the new layout, in a final commit:
`docs: update architecture for refactored layout`
