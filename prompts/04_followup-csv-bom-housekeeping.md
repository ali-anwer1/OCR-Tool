# Follow-up: commit verified fixes, CSV BOM, housekeeping

Claude verified the uncommitted changes in `jobs.py`, `server.py`, `spreadsheet.py` and
`tests/test_server_jobs_review.py` on 2 Dec 2026. Do the three tasks below **in order, as separate commits**.
Don't change anything else.

## Verification results (for context; no action needed)
- `pytest -q`: **36 passed** (6m26s). That's the 34 from before plus the 2 new tests.
- `_review/ui/api_checks.py`: identical to the previous run, except `GET /pages/99.png` on a corrupt PDF
  now returns **422** where it used to raise a traceback/500.
- `_review/ui/followup_probe.py`:
  - Garbage, half-truncated and tail-truncated PDFs → 422 on pages 1/2/99.
  - Corrupt JPG/PNG → 422 on page 1 and 404 on pages 2/99 (an image has only one page, so that's correct).
  - `escape_csv_cell` keeps all 12 legitimate negative values and escapes every formula/DDE payload tried.
  - `-1 A1` and `-5 HYPERLINK` pass unescaped. That's acceptable: there are no `(`, `|`, `!` or quotes, so
    there's no function call or DDE, and Excel opens both as plain text (checked manually).

## Task 1: commit the follow-ups as they are
```
fix(followup): 422 for corrupt source on page render; keep multi-word negative units unescaped in CSV
```
Include only the four modified files.

## Task 2: write CSVs as UTF-8 with BOM
**Problem (confirmed in Excel on this machine):** CSVs are written as `encoding="utf-8"` with no BOM.
When a user double-clicks one, Excel decodes it as ANSI, so `25 °C` shows up as `25 Â°C`.
The same file written with a BOM displays correctly. Units like °C, µ, Ω and ² are common in spec sheets,
so this affects the main compliance use case.

**Fix:** use `encoding="utf-8-sig"` in both CSV writers:
- `src/ocrtool/spreadsheet.py` (~line 175), the template CSV
- `src/ocrtool/review.py` (~line 448), the reviewed CSV

Also check whether any other code path writes `requirements.csv`. If one does, apply the same change there.

**Tests:**
- Add one test asserting that both CSV outputs start with `b"\xef\xbb\xbf"` and round-trip a `°C` value.
- Any existing test that reads these CSVs back with `encoding="utf-8"` will now see `﻿` in the first
  header cell. Switch those reads to `utf-8-sig` rather than stripping the BOM.

Run `pytest -q`, then commit:
```
fix(csv): write UTF-8 BOM so Excel shows °C/µ/Ω correctly
```

## Task 3: housekeeping
This follows the existing convention: harness scripts and text logs under `_review/` are tracked, run outputs aren't.
1. Add to `.gitignore`:
   ```
   _review/out/
   _review/ui/api_runs*/
   _review/ui/followup_runs/
   _review/ui/excel_probe/
   ```
2. Commit:
   - `prompts/02_stages-2-3_preprocess-templates.md`, `prompts/03_ui-review-fixes.md`, `prompts/04_followup-csv-bom-housekeeping.md`
   - `_review/ui/*.py`, `_review/ui/*.bat`
   - `_review/ui/logs*/*.txt`

   Commit message:
   ```
   chore: track review harnesses and Antigravity prompts; ignore review run outputs
   ```
3. Run `git status` and confirm the tree is clean.
