# 09: In-app guidance for first-time and occasional users

**Order:** after 08 is committed. This is UI plus two small API endpoints. **The extraction and LLM pipelines are not touched.**

## Goal
Someone who has never used OCR Plus, and isn't technical, can open the page and get from upload to a downloaded Excel file without outside help.
Every option on screen should say what it does in plain English.

## Writing rules for all UI text
- **Plain words.** Say "the box around the text", not "bbox"; say "reading the page", not "Docling extraction".
- **Short.** Hints are one line; tooltips are no more than 2 sentences.
- **Labels match.** The text must match the labels in `docs/web-app.md`, and that doc must be updated where labels change.

## 1. Empty state / welcome
When no run is selected, the main area shows:
- A title and one sentence: "Turn scans, photos and PDFs into text and spreadsheets — everything stays on this computer."
- **3 numbered steps** with small icons: **Upload** a document → **Wait** while it's read (usually a few seconds per page) → **Review** the results and **Download** Excel.
- Two buttons: **Upload a document** (opens the upload dialog) and **Try a sample**.
- A one-line explanation of the status labels in the top bar ("Models: Ready" means it can read documents; "Ollama: Online" means it can fill templates).

## 2. "Try a sample"
- Add a sample file at `src/ocrtool/assets/sample_spec.pdf`, a copy of `samples/synthetic_spec_digital.pdf` (synthetic, safe to ship).
  Include it as package data in `pyproject.toml`.
- Add **`POST /api/runs/sample`**:
  - It creates a run from that file in `document` mode, through the same submit path as a normal upload.
  - If Ollama is online, it also queues the `compliance_matrix` template with the configured text model.
  - It returns the same shape as `POST /api/runs`.
- The UI opens the new run and shows a dismissible banner: "This is a sample spec sheet. Click a row on the right to see where it came from on the page."

## 3. Upload dialog
- **Mode cards** (added in 08): each card gets an icon, a one-line description and "Best for: …" examples.
  - **Printed document:** "PDFs, scans, printed forms."
  - **Photo of a document:** "Phone photos with shadows or at an angle."
  - **Handwritten notes:** "Notebook pages, whiteboards. Slower; check the result."
- **Advanced options:** collapsed by default, labelled **Advanced (usually not needed)**, with a one-line hint under each option:
  - **Pages:** "Only read some pages, e.g. 1-3,5. Leave empty for all."
  - **Force OCR:** "Re-read the page as an image even if the PDF already has text. Use if text comes out garbled."
  - **Table mode:** "Accurate is slower but better for complex tables."
  - **DPI:** "Image sharpness for PDFs. Higher = slower; rarely needs changing."
  - **Crops:** "Save a small picture of each extracted item, for checking."
  - Rename the **preprocess** checkbox to "Clean up the image (straighten, sharpen)".
- **Template choice:** a one-line description per template, taken from the template's `display_name` plus a new short `description` field on `TemplateSpec`.
- **Footer:** add "Files stay on this computer. Max size: N MB." (N from the server's upload cap).

## 4. Tooltips and legends
- Write a small accessible tooltip component: an ⓘ button that shows a popover on click or focus, closes with Esc, and works on touch.
  Don't rely on `title=` alone.
- **Add tooltips to:**
  - the status labels
  - each overlay filter (All Elements, Low Conf, Cited by Selected Row, Tables Only, Handwriting Only, Hide)
  - each of the 3 tabs
  - the page diagnostics (Rot, Skew, Low Conf, Handwriting)
  - the Approve / Edit / Reject / Reset buttons
- **Template Review:**
  - Add a colour legend above the table: green = checked against the page, amber = needs a look, red = doesn't match the page.
  - Each row's status gets a tooltip with the plain-English meaning, worded the same as `docs/templates.md`.
  - For handwriting runs, add a one-line banner: "Handwriting was read by an AI model. Lines marked amber disagree with the basic OCR — please check them."
- **Shortcuts:** show "Press ? for keyboard shortcuts". Pressing `?` (when not typing in a field) shows the shortcuts in an overlay.

## 5. Help panel
- A **?** **Help** button in the top bar opens a side drawer with three tabs:
  - **Using OCR Plus** (`docs/web-app.md`)
  - **Templates & results** (`docs/templates.md`)
  - **Problems?** (`docs/troubleshooting.md`)
- Add **`GET /api/help/{doc}`**:
  - Whitelist only `web-app`, `templates`, `troubleshooting` (and `phone-upload`, once prompt 10 adds it). Anything else returns 404.
  - Resolve the docs folder as the repo's `docs/`, located relative to the package (editable install). If it's missing, return a friendly 404.
  - Render the markdown server-side with the existing `markdown-it-py` dependency. Don't allow raw HTML in the rendered output.
  - Rewrite relative image links to a static route serving `docs/images/`, restricted to that folder.
- **Show tips again:** add this to the drawer. It resets the first-visit hint (below).

## 6. First-visit hint
- On the first visit, show a 3-step coach mark that points to **Upload**, the page viewer and the results tabs, with **Next** / **Skip** buttons.
- Remember that it was dismissed in `localStorage`, wrapped in try/catch. If storage fails, just show it once per page load.

## 7. Plain-language progress and errors
- **Job stage messages:** map them to friendly text, e.g. "Cleaning up the image…", "Reading page 2 of 5…", "Reading handwriting (line 4 of 12)…", "Filling the template…".
  Keep the raw message available under a **Details** toggle.
- **Errors:** map known failures to plain sentences with a next step, and put the raw error under **Details**:
  - Ollama down
  - model out of memory
  - corrupt file (422)
  - file too large
  - wrong file type
  - run busy (409)

## Tests
- `/api/help/{doc}`: 200 for whitelisted names; 404 for unknown names and traversal attempts (`../`, `%2e%2e`, absolute paths); raw HTML in markdown is escaped.
- `/api/runs/sample`: creates a run; queues a template only when Ollama (mocked) is online; the sample file is found via package data.
- `TemplateSpec.description` is non-empty for all 4 templates.

## Docs
- Update `docs/web-app.md` to match the new labels, and mention **Try a sample** and **Help**.
- Add the new screenshot placeholders and list them in your summary; Claude will capture them.

Commit: `feat(ui): first-run guidance, sample document, tooltips, help drawer, plain-language messages`
