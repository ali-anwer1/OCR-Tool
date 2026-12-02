# Development

## Running Tests

All tests generate synthetic documents programmatically in temporary directories (no real client documents):

```powershell
.\.venv\Scripts\pytest.exe -q
# Verbose:
.\.venv\Scripts\pytest.exe -v
```

Full suite runtime on Windows CPU (`AMD Ryzen 7 8840U`): ~6.5–9 minutes (`37 passed, 0 warnings`). Note that `pyproject.toml` filters three upstream Docling/Pydantic deprecation warnings so project warnings remain visible.

## Verification Harnesses (`_review/`)

The `_review\` directory holds repeatable offline verification scripts, batch launchers, fixtures, baselines, and session logs (see [`_review/README.md`](../_review/README.md) for the full table):

- `_review\harnesses\review_checks.py` + `_review\launchers\run_review.bat` / `run_dense.bat` — Stage 2/3 CLI extraction, dense table, and preprocessing checks.
- `_review\harnesses\api_checks.py` + `_review\launchers\run_ui_review*.bat` — In-process FastAPI `TestClient` edge-case checks (bad uploads, path traversal, EXIF orientation frame parity, formula injection, scalar validation, stale-job restart recovery).
- `_review\harnesses\followup_probe.py` + `_review\launchers\run_followup.bat` — Corrupt-source `422` probe and CSV formula-escaping probe.
- `_review\harnesses\hw_probe.py` / `vlm_probe.py` + `_review\launchers\run_hw_and_verify.bat` / `run_vlm.bat` — Handwriting fixture (`_review\fixtures\handwriting_note.jpeg`) OCR and Ollama vision timing probes.

Archived review logs (`_review\logs\YYYY-MM-DD_*\`), fixtures (`_review\fixtures\`), and baselines (`_review\baselines\`) are tracked in git, while rolling launcher logs (`_review\logs\latest_*\`) and generated run directories (`_review\scratch\`) are git-ignored.

## Prompt + Verification Workflow

Feature and fix passes follow an alternating workflow documented in [`prompts/README.md`](../prompts/README.md):
1. Claude reviews the codebase, runs `pytest` and `_review\harnesses\` probes, and writes a numbered specification under `prompts\NN_*.md`.
2. Antigravity implements the changes, adds targeted unit/integration tests, and commits per milestone.
3. Claude verifies the landed commits via `pytest` and `_review\launchers\` (recording rolling logs under `_review\logs\latest_*\` and archiving notable runs into dated `_review\logs\YYYY-MM-DD_*\` folders).

## Adding a New Template (High Level)

1. **Define schema, prompt & validator in `src/ocrtool/templates.py`:**
   - Add a JSON schema (`*_SCHEMA`) with `source_element_ids` on every extracted item.
   - Add a system prompt instructing the LLM to copy values verbatim and cite exact element IDs.
   - Implement `_parse_<name>`, `_dedup_<name>`, and `_validate_<name>_records` using `_resolve_citation`, `_value_matches_cited`, `_unit_matches_context`, and `_label_grounded`.
   - Register a `TemplateSpec` entry in `TEMPLATES` (order here controls the UI pill bar and upload dropdown).
2. **Expose in CLI (`src/ocrtool/cli.py`):**
   - Add the new template key to the `Literal[...]` type annotation on `template_name` in `cli.template`.
3. **Verify:**
   - Add unit/API tests covering schema validation, deterministic status checks, and Excel/CSV export in `tests/test_templates_spreadsheet_crops.py` and `tests/test_server_jobs_review.py`.
