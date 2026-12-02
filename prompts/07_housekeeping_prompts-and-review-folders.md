# 07: Housekeeping. Organise prompts and the `_review/` folder

**Order:** do this first, before 08–10. **No changes to `src/` or `tests/`.**
Use `git mv` for tracked files so history is kept. Untracked files (`DOCS_README_PROMPT.md`, `REFACTOR_PROMPT.md`,
`_review/refactor_baseline/`, `_review/hw_probe/`): plain `mv`, then `git add`.

## 1. `prompts/` folder (Claude has already created it, with prompts 07–10 inside)
Move and rename the older prompts so the numbers show the order they were run in:

| New name | Old name | Date | Resulting commits |
|---|---|---|---|
| `prompts/01_initial-review-fixes.md` | `ANTIGRAVITY_FIX_PROMPT.md` | 27 Nov | `2e34d34` `1861b5e` `511d8fd` |
| `prompts/02_stages-2-3_preprocess-templates.md` | `STAGE_2_3_PROMPT.md` | 30 Nov | `fce1966` `cc7c55f` |
| *(no prompt file: given in chat)* | — | 30 Nov | stage 4 `375015c`, stage 5 `7c0b381` |
| `prompts/03_ui-review-fixes.md` | `UI_FIX_PROMPT.md` | 1 Dec | `f9e14cc` `7f8525e` `cbdae53` |
| `prompts/04_followup-csv-bom-housekeeping.md` | `FOLLOWUP_COMMIT_PROMPT.md` | 2 Dec | `e792794` `48aa0c7` `ccb3c68` |
| `prompts/05_docs-readme-launcher.md` | `DOCS_README_PROMPT.md` | 2 Dec | `00b284c` |
| `prompts/06_refactor.md` | `REFACTOR_PROMPT.md` | 2 Dec | `cd13c7d` … `78c31e3` |
| `prompts/07_…` to `10_…` | (already in place) | 2 Dec | (fill in as each lands) |

Create `prompts/README.md` containing:
- A one-paragraph explanation of the workflow: Claude reviews and tests, writes a numbered prompt, Antigravity implements and commits, then Claude verifies.
- The table above, including the stage 4–5 gap row.
- The naming rule: `NN_short-kebab-description.md`, numbered in execution order, never renumbered.

Inside the moved files, leave the content alone, except where a prompt refers to another prompt by its old file name: update that name.

## 2. `_review/` layout
Target:
```
_review/
  README.md            # what each harness checks, which launcher runs it, where logs go
  harnesses/           # review_checks.py, api_checks.py, followup_probe.py, hw_probe.py, vlm_probe.py
  launchers/           # run_review.bat, run_dense.bat, run_ui_review.bat, run_ui_review2.bat,
                       # run_followup.bat, run_hw_and_verify.bat, run_vlm.bat
  fixtures/            # handwriting_note.jpeg   (was _review/hw_probe/note.jpeg)
  baselines/
    refactor-2026-12-02/   # was _review/refactor_baseline/ (help.txt, pytest.txt, line_counts_before.txt, extract_digital/)
  logs/
    2026-11-27_initial-review/        # was _review/logs/*
    2026-12-01_ui-review/             # was _review/ui/logs/*
    2026-12-01_ui-retest/             # was _review/ui/logs2/*
    2026-12-02_followup-verify/       # was _review/ui/logs3/*
    2026-12-02_refactor-verify-handwriting/  # was _review/hw_probe/logs/*
  scratch/             # git-ignored: every generated run/output directory goes here
```

**Fix paths after moving:**
- **Harness `ROOT`:** every harness in `harnesses/` must resolve the repo root as `Path(__file__).resolve().parents[2]`.
  `review_checks.py` currently uses `parents[1]`.
- **Harness inputs and outputs:**
  - Fixtures resolve to `_review/fixtures/`. `hw_probe.py` and `vlm_probe.py` currently read `note.jpeg` next to the script.
  - All generated output dirs go under `_review/scratch/<harness-name>/`: `api_runs*`, `followup_runs`, `out`, `out_*`, `extract_digital_after`, `excel_probe`.
- **Launchers:**
  - Each one must `cd /d "%~dp0..\.."` to reach the repo root. `run_review.bat` / `run_dense.bat` currently use `%~dp0..`.
  - Each one calls `_review\harnesses\<script>.py`.
  - Each writes its logs to `_review\logs\latest_<launcher-name>\`, overwritten on each run. Claude copies a log into a dated folder when a session's results are worth keeping.
- **`.gitignore`:**
  - Replace the old `_review/...` output entries with `_review/scratch/`.
  - Keep `_review/logs/**`, `_review/baselines/**` and `_review/fixtures/**` tracked.
  - `_review/logs/latest_*/` is ignored.
- `_review/hw_probe/out_*`, `_review/hw_probe/extract_digital_after/` and `_review/ui/excel_probe/` are generated: move them into `_review/scratch/`.
- Delete any empty old folders (`_review/ui/`, `_review/hw_probe/`, `_review/refactor_baseline/`) and `_review/__pycache__/`.

## 3. References
Update every path that mentions the old locations: `docs/development.md` (the "Verification Harnesses" section),
`README.md`, `docs/*.md`, and the launchers and harnesses themselves. Grep the repo for each old filename to confirm nothing is left.

## 4. Check, then commit
- Double-check nothing outside `prompts/`, `_review/`, `docs/`, `README.md` and `.gitignore` changed.
- Run `python -m py_compile` on every file in `_review/harnesses/`.
- Run `pytest -q`; it should still show 37 passed. (`src/` is untouched, so this is just a sanity check.)
- Commit: `chore: number Antigravity prompts under prompts/ and reorganise _review into harnesses/launchers/logs`
- `git status` must be clean afterwards. In your summary, list every move.
