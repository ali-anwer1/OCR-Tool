# Prompts

Implementation passes in this repository follow an alternating review-and-build workflow: Claude reviews the codebase and runs verification harnesses (`_review/`), captures the findings and requirements into a numbered specification file in this folder, Antigravity implements the changes and commits each milestone with passing tests, and Claude verifies the landed commits before drafting the next pass.

## Prompt Index

| File | Previous name | Date | Resulting commits |
|---|---|---|---|
| `prompts/01_initial-review-fixes.md` | `ANTIGRAVITY_FIX_PROMPT.md` | 27 Nov | `2e34d34` `1861b5e` `511d8fd` |
| `prompts/02_stages-2-3_preprocess-templates.md` | `STAGE_2_3_PROMPT.md` | 30 Nov | `fce1966` `cc7c55f` |
| *(no prompt file: given in chat)* | — | 30 Nov | stage 4 `375015c`, stage 5 `7c0b381` |
| `prompts/03_ui-review-fixes.md` | `UI_FIX_PROMPT.md` | 1 Dec | `f9e14cc` `7f8525e` `cbdae53` |
| `prompts/04_followup-csv-bom-housekeeping.md` | `FOLLOWUP_COMMIT_PROMPT.md` | 2 Dec | `e792794` `48aa0c7` `ccb3c68` |
| `prompts/05_docs-readme-launcher.md` | `DOCS_README_PROMPT.md` | 2 Dec | `00b284c` |
| `prompts/06_refactor.md` | `REFACTOR_PROMPT.md` | 2 Dec | `cd13c7d` … `78c31e3` |
| `prompts/07_housekeeping_prompts-and-review-folders.md` | — | 2 Dec | *(housekeeping pass)* |
| `prompts/08_modes-handwriting-prewarm-model-settings.md` | — | 2 Dec | *(pending)* |
| `prompts/09_in-app-guidance-and-help.md` | — | 2 Dec | *(pending)* |
| `prompts/10_phone-upload-qr.md` | — | 2 Dec | *(pending)* |

## Naming Rule

- Format: `NN_short-kebab-description.md`, numbered strictly in execution order and never renumbered.
