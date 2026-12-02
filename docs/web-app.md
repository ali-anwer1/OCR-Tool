# Web App Guide

OCR Plus opens in your browser at `http://127.0.0.1:8765` with the original document on the left and your review table on the right.

## Top Bar

- **Run dropdown**: Switch between past document runs. The tag next to the name shows whether a run is `[done]`, `[running_template]`, or `[failed]`.
- **Runs**: Opens a slide-out history list showing run time, status, page count, and detected text regions.
- **Models: Ready** / **Ollama: Online**: Green pills mean the local text-reading models and local AI (`Ollama`) are ready. On startup, the Models pill may briefly show **Models: Loading models…** while the OCR models pre-warm; you can still upload documents immediately. If Ollama shows **Ollama: Offline (OCR-only)**, you can still upload and read text, but templates and vision-LLM handwriting reading fall back.
- **⚙ Settings**: Opens the Settings dialog to choose the **Text model (templates)**, **Handwriting model**, and **Default mode**.
- **+ Upload Document**: Opens the **Upload Document for Extraction** window.

## Upload Options Explained

First pick a document mode card (pre-selected from **Default mode** in **Settings**):

| Mode | When to use it |
|---|---|
| **Printed document** | Typed or printed PDFs and scans (`document` mode). |
| **Photo of a document** | Phone photos of printed pages with shadows or uneven lighting (`photo` mode). |
| **Handwritten notes** | Handwritten notepads, whiteboards, or sticky notes (`handwriting` mode: finds lines with RapidOCR and transcribes each line with your configured Handwriting model). |

Below the mode cards, pick an **Auto-run template (optional)**, or open **Advanced options** when needed:

| Option | When to use it |
|---|---|
| **Preprocess (deskew / denoise / CLAHE)** | Leave ticked for scans and photos. It straightens crooked pages and boosts contrast. Digital PDFs with selectable text skip this automatically. |
| **Force full-page OCR** | Tick only if a PDF has broken or garbled embedded text and you want OCR to re-read the whole page. |
| **Generate verification PNG crops** | Tick to save small cropped image snippets for each extracted row (handy for visual sign-off, slightly slower). |
| **Page range (optional)** | Leave blank for all pages, or type pages like `1-3,5` to read only what you need. |
| **Table mode** | Keep `fast (CPU-friendly)` for normal speed. Pick `accurate` for very dense or complex tables. |
| **DPI** | Rasterization DPI for PDF preprocessing and handwriting page rendering (`100–400`, default `250`). |
| **Enable Qwen thinking tokens (slower)** | Leave unticked for speed. Tick only if you want slower, deeper reasoning on tricky pages. |

## Left Pane: Document Viewer

![Document viewer with boxes](images/web-viewer.png)

1. Use **Prev**, the page dropdown, or **Next** to move between pages.
2. Badges next to the page selector show if the page was rotated (`Rot`), straightened (`Skew`), has low-confidence text (`Low Conf`), or contains handwriting (`Handwriting`).
3. Use the overlay filter dropdown (**All Elements**, **Low Conf (< 0.80)**, **Cited by Selected Row**, **Tables Only**, **Handwriting Only**, **Hide Overlays**) to choose which boxes drawn around the text appear.
4. Click **-**, **+**, **Fit Width**, or **Fit Page** to zoom, or drag the page to pan around.
5. Click any box drawn around the text to inspect its exact text and confidence score in the bar at the bottom.

## Right Pane: Three Tabs

### 1. Template Review

![Template review tab](images/web-review.png)

1. Pick a template pill (**Compliance Matrix**, **Invoice**, **Asset Label**, **Form Fields**) and click **Run Template** (or **Re-run Template**).
   - If you already reviewed rows and click **Re-run Template**, OCR Plus asks you to confirm. Matching reviews stay attached to their rows; any old decisions that no longer match a row appear in an amber warning banner instead of being lost.
2. Use the filter pills (**All**, **Needs Review**, **Mismatched**, **Low Conf**, **Approved / Edited**) to focus on items that need attention.
3. Click any row to jump the left viewer to the matching page and highlight its green box.
4. Use **✓** / **✕** in the table, or use the detail card below to click **Edit**, **Approve**, **Reject**, **Reset**, add a note, and click **Save Note** or **Save Edit**.

| Badge / Status | Meaning |
|---|---|
| Green (`verified`, `approved`, `edited`) | Matched the source text or signed off by a reviewer |
| Amber (`pending`, low confidence `< 0.80`) | Not yet reviewed, or OCR confidence was below `0.80` — double-check the page |
| Red (`rejected`, `value_mismatch`, `unit_mismatch`, etc.) | Rejected by reviewer, or automatic check found a mismatch against the source text |

**Keyboard shortcuts** (when typing is not active):

| Key | Action | Key | Action |
|---|---|---|---|
| `j` / `k` | Next / previous row | `r` | Reject focused row |
| `a` | Approve focused row | `Esc` | Cancel open edit |
| `e` | Toggle inline edit | | |

### 2. Elements Inspector

![Elements inspector tab](images/web-elements.png)

Search every detected text block by ID or text, filter by **All Pages**, **All Types**, **Low Conf (< 0.80)**, or **Handwritten**, and click any row to jump to its box on the page.

### 3. Report & Downloads

![Report and downloads tab](images/web-downloads.png)

Switch between **document.md** and **Template Report**, and download your files:
- **Which file to send someone:** Click **Export Reviewed** in **Template Review**, then download **Reviewed Excel (...)**. It includes your edits, approval status, notes, and original values for auditing.
- **Raw Excel (...)** / **Raw CSV (...)** hold the unedited AI output; **Word (.docx)** and **Markdown (.md)** hold the full extracted document text.
