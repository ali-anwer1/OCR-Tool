# Docs, README and launcher

**Do this after `prompts/04_followup-csv-bom-housekeeping.md` is committed.**
This is documentation and one launcher script only: **no changes to `src/` or `tests/`**.

## Goal
A coworker who isn't technical should be able to open the repo, double-click one file, and be using the web app
within a minute, without reading anything long. The technical detail stays, but it moves out of the README
into an organised `docs/` folder.

## Rules for every doc
- **Write from the code, not from memory.** Check every command, flag, default, file name and UI label against
  the source (`cli.py`, `--help` output, `web/index.html`, `web/static/*.js`). If something in the current
  README doesn't match the code, follow the code and list the mismatch in your final summary.
- Keep only the existing content that's still accurate; drop the rest.
- **Non-technical docs** (`README.md`, `getting-started.md`, `web-app.md`, `templates.md`, `troubleshooting.md`):
  - Plain English, short sentences, second person ("Click **Upload Document**").
  - Numbered steps for tasks.
  - No jargon without a one-line explanation. Don't mention Docling, ONNX, schema fields, bboxes,
    FastAPI, etc. unless the reader needs it; when you must, say "the box drawn around the text", not "bbox".
  - Use the exact on-screen labels, in bold.
  - Each doc stays under about 150 lines.
- **Technical docs** (`cli.md`, `outputs.md`, `architecture.md`, `development.md`):
  - Normal developer tone. Organised with headings, tables for options, and code blocks for commands.
- **Screenshots:** add placeholders like `![Upload dialog](images/web-upload.png)` and create an empty `docs/images/` folder
  containing a `.gitkeep`. Claude will capture the real screenshots later. List every placeholder filename
  in your final summary.
- Windows paths and PowerShell/cmd commands throughout. Assume the repo is already cloned.

## 1. `start_ui.bat` (repo root)
Double-click to start. In order, it should:
1. `cd` to the batch file's own folder (`%~dp0`).
2. If `.venv\Scripts\python.exe` is missing, print "OCR Plus isn't installed on this PC yet - see docs\getting-started.md (one-time setup)",
   then `pause` and exit.
3. If the app is already running (`curl.exe -s -o nul -w "%{http_code}" http://127.0.0.1:8765/api/health` returns 200),
   just open `http://127.0.0.1:8765` in the default browser and exit.
4. If Ollama doesn't answer at `http://127.0.0.1:11434/api/tags`, print a warning in plain English:
   "Ollama isn't running. You can still extract text, but templates (compliance matrix, invoice, etc.) won't work.
   Start Ollama from the Start menu, then refresh the page." Then **continue**; don't exit.
5. Run `.venv\Scripts\python.exe -m ocrtool ui --port 8765 --runs-dir runs`. It already opens the browser.
   Before that, print a short line: "OCR Plus is running at http://127.0.0.1:8765 - keep this window open; close it to stop."
6. If the server exits with an error (for example the port is in use), print a message pointing to
   `docs\troubleshooting.md` and `pause` so the window doesn't vanish.

Use only built-in Windows tools (`curl.exe` ships with Windows 10/11), CRLF line endings, and no PowerShell dependency.

## 2. `README.md` (replace; about 60-80 lines)
Sections, in this order:
1. **Title + 2 sentences:** what OCR Plus does, and that it runs entirely on this PC (nothing is uploaded anywhere).
2. **Start it:** "Double-click `start_ui.bat`. Your browser opens at http://127.0.0.1:8765." Add one line on stopping it.
3. **What you can do with it:** a 4-row table of the templates (Compliance matrix / Invoice / Asset label / Form). Columns:
   "Use it for", "Example document", "What you get" (for example "Excel sheet of requirement, value, unit, checked against the page").
4. **First time on this PC?** One line linking to `docs/getting-started.md`.
5. **Documentation:** a link list to every file in `docs/`, split into "Using OCR Plus" (non-technical) and "Technical".
6. **Privacy note:** don't commit client documents; `samples/` and `runs/` are git-ignored.
7. **Command line:** one example (`.venv\Scripts\python.exe -m ocrtool extract file.pdf --out out\file`) and a link to `docs/cli.md`.

Move the feature list, schema, benchmarks and known limitations out to the docs listed below. Don't delete them.

## 3. `docs/`
| File | Audience | Content |
|---|---|---|
| `getting-started.md` | non-technical | **Part A "If OCR Plus is already set up on your PC":** start it, upload your first document, review, download the Excel file. **Part B "One-time setup (for whoever installs it)":** Python, venv, `pip install -e ".[dev]"`, model download command, installing Ollama and pulling `qwen3.5:4b`. Use the existing README setup commands, verified. |
| `web-app.md` | non-technical | A tour of the screen: top bar (**Runs**, **+ Upload Document**), page viewer, and the 3 tabs (**Template Review**, **Elements Inspector**, **Report & Downloads**). The upload options explained in plain words (when to tick "photo", what "pages" means). Reviewing: approve / edit / reject, notes, and keyboard shortcuts as a small table. What the row colours mean. Where the downloaded files are and which one to send to someone. |
| `templates.md` | non-technical | For each of the 4 templates: what it's for, the fields it extracts, and a small example of the output. A table of the check results (`verified`, `missing_id`, `empty_citation`, `value_mismatch`, `unit_mismatch`, `label_unverified`, plus the invoice arithmetic check and low-confidence flag), each with a plain-English "what it means" and "what to do". Get these from `templates.py` and `llm.py`. |
| `troubleshooting.md` | non-technical | Symptom → fix entries: page doesn't open; "Ollama isn't running"; port 8765 in use; models missing; run stuck or failed (where to see the error); upload rejected (type or size limit); Excel shows `Â°C` in old CSVs (fixed for new exports; use the .xlsx); handwriting reads badly; it's slow (expected times per page). |
| `cli.md` | technical | Every command (`extract`, `batch`, `requirements`, `template`, `ui`) with an options table generated from the real `--help` output, plus examples. |
| `outputs.md` | technical | Every file a run produces (`elements.json`, `document.md/.docx`, `<template>.json/.md/.xlsx/.csv`, `<template>_review.json`, `_reviewed.xlsx/.csv`, `crops/`, `job.json`, `batch_summary.json`). The schema 1.2 section moved from the README. |
| `architecture.md` | technical | Pipeline diagram (Mermaid): upload → preprocess → extract → elements.json → LLM chunks → validator → template output → review → export. Module map table. Offline guarantees. Benchmarks and known limitations moved from the README. **Write this against the current layout and keep it short. It gets updated after `prompts/06_refactor.md`.** |
| `development.md` | technical | Running tests (~6.5 min), the `_review/` harnesses and launchers, the Antigravity-prompt + Claude-verification workflow, and adding a new template (high level). |

## 4. Finish
- Check that every relative link in `README.md` and `docs/` resolves to an existing file.
- Commit: `docs: plain-language README, start_ui.bat launcher, and docs/ folder`
- In your summary, list: README/code mismatches found, screenshot placeholders, and anything you were unsure about.
