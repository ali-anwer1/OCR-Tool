# Review Harnesses & Logs (`_review/`)

Offline verification scripts, batch launchers, fixtures, baselines, and captured logs used to audit `ocrtool`.

## Directory Layout

| Folder | Tracked? | Purpose |
|---|---|---|
| `_review/harnesses/` | Yes | Python verification and probe scripts. |
| `_review/launchers/` | Yes | Windows `.bat` wrappers that run harnesses from the repo root. |
| `_review/fixtures/` | Yes | Real-world test fixtures (e.g. `handwriting_note.jpeg`). |
| `_review/baselines/` | Yes | Captured pre-change snapshots (e.g. `refactor-2026-12-02/`). |
| `_review/logs/<YYYY-MM-DD_session>/` | Yes | Archived log outputs from notable review runs. |
| `_review/logs/latest_<launcher>/` | Git-ignored | Rolling log output overwritten each time a launcher runs. Copy into a dated folder when keeping a snapshot. |
| `_review/scratch/` | Git-ignored | Generated output directories (`elements.json`, test workspaces, CSV probes). |

## Harnesses & Launchers

| Harness | What it checks | Launcher(s) | Rolling logs | Scratch output |
|---|---|---|---|---|
| `harnesses/review_checks.py` | `quick`: validator checks, deskew bbox drift, confidence rounding, Ollama timeout handling, digital PDF preprocessing parity.<br>`dense`: 45-row dense table chunking & extraction. | `launchers/run_review.bat` (`quick` + `pytest` + `dense`)<br>`launchers/run_dense.bat` (`dense` only) | `logs/latest_run_review/`<br>`logs/latest_run_dense/` | `scratch/review_checks/` |
| `harnesses/api_checks.py` | FastAPI `TestClient` checks: bad uploads, path traversal, EXIF orientations `3`/`6`/`8`, spreadsheet formula injection, non-scalar `422` rejection, fingerprint rebinding & orphans, busy `409` guard, stale-job recovery. | `launchers/run_ui_review.bat`<br>`launchers/run_ui_review2.bat` | `logs/latest_run_ui_review/`<br>`logs/latest_run_ui_review2/` | `scratch/api_checks/` |
| `harnesses/followup_probe.py` | Corrupt PDF/image page rendering (`422`) and `escape_csv_cell` edge cases. | `launchers/run_followup.bat` | `logs/latest_run_followup/` | `scratch/followup_probe/` |
| `harnesses/hw_probe.py` | Handwriting fixture (`fixtures/handwriting_note.jpeg`) cold/warm Docling timings, raw RapidOCR timings, and Ollama vision probe. | `launchers/run_hw_and_verify.bat` (also diffs CLI `--help` / digital `extract` and runs `pytest`) | `logs/latest_run_hw_and_verify/` | `scratch/hw_probe/`<br>`scratch/extract_digital_after/` |
| `harnesses/vlm_probe.py` | Local Ollama vision-model handwriting transcription benchmark (cold & warm). | `launchers/run_vlm.bat` | `logs/latest_run_vlm/` | — |
