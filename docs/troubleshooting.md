# Troubleshooting

## The web page doesn't open or won't connect
1. Check the black command window opened by [`start_ui.bat`](../start_ui.bat) — keep it open while using OCR Plus.
2. Look for the line `OCR Plus is running at http://127.0.0.1:8765`.
3. Open `http://127.0.0.1:8765` manually in Edge or Chrome.
4. If the window says **OCR Plus isn't installed on this PC yet**, run the one-time setup in [Getting Started](getting-started.md#part-b--one-time-setup-for-whoever-installs-it).

## "Ollama isn't running" or `Ollama: Offline (OCR-only)`
- You can still upload documents and view extracted text, tables, and bounding boxes.
- To run templates (**Compliance Matrix**, **Invoice**, **Asset Label**, **Form Fields**):
  1. Open **Ollama** from the Windows Start menu.
  2. Wait a few seconds, then refresh the browser page. The top-right pill should turn green (**Ollama: Online (...)**).
  3. Make sure the default model is installed by running `ollama pull qwen3.5:4b` in PowerShell.

## Port 8765 is already in use
- Another copy of OCR Plus (or another local tool) is already listening on port `8765`.
- Close any old OCR Plus command window first. If another program needs `8765`, launch from PowerShell on a different port:

```powershell
.\.venv\Scripts\python.exe -m ocrtool ui --port 8766 --runs-dir runs
```

## `Models: Missing` (or missing offline models error)
- The local OCR model files are missing from `models\docling`.
- Connect to the internet once and run the model download command in [Getting Started](getting-started.md#2-download-the-offline-ocr-models-700-mb).

## A run is stuck or shows `FAILED`
- If OCR Plus was closed while a job was running, that run is automatically marked `failed` (`Interrupted: server stopped before this job finished`) the next time you start the app so it does not spin forever.
- Read the red banner at the top of the screen (or check `job.json` inside `runs\<run_id>\`) to see the exact error message.
- Upload the document again to re-run it.

## Upload is rejected
- **Unsupported file format:** Only `.pdf`, `.png`, `.jpg`, and `.jpeg` files are accepted. Convert `.docx`, `.xlsx`, or `.tiff` files to PDF or PNG first.
- **Empty file or invalid page range:** Check that the PDF is not empty and that **Page range (optional)** only lists real page numbers (for example `1-3,5`).
- **File too large (413):** Uploads are capped at **200 MB** by default. Split very large PDFs or pass a smaller **Page range (optional)**.

## Excel shows `Â°C` instead of `°C` in a `.csv` file
- Earlier CSV exports omitted the UTF-8 byte-order mark (BOM), so Excel guessed ANSI encoding when opened by double-clicking.
- New `.csv` exports include the UTF-8 BOM and display `°C`, `µ`, and `Ω` properly. For older runs, open the **Reviewed Excel** (`.xlsx`) or **Raw Excel** (`.xlsx`) file instead, or re-export.

## Handwriting comes out wrong
- Switch the upload mode to **Handwritten notes** (in the **+ Upload Document** dialog, or `--mode handwriting` on the CLI) instead of **Printed document**. Printed OCR (`RapidOCR`) often misreads cursive or sketchy lettering while still reporting high confidence.
- Check that Ollama is running and a vision-capable model (such as `qwen3.5:2b`) is chosen as **Handwriting model** in **⚙ Settings**. If Ollama is offline or unavailable, OCR Plus falls back to basic RapidOCR text and records a warning banner in the element inspector.
- Lines whose vision reading and RapidOCR cross-check disagree (`< 0.80` agreement) are highlighted in **Low Conf (< 0.80)** so you can check `OCR cross-check` and edit them if needed.

## Model failed to load (out of memory)
- Some larger vision or chat models exceed available RAM/VRAM and fail with an allocation or Vulkan buffer error. OCR Plus remembers failed loads in **⚙ Settings** (`(failed to load last time)`).
- Open **⚙ Settings** and switch to a smaller model installed in Ollama (for example `qwen3.5:2b` or `qwen3.5:0.8b` instead of a 7B+ model).

## Phone can't open the link
- **Different network or guest Wi-Fi:** Make sure your phone is on the **same Wi-Fi network** as the computer. Guest Wi-Fi networks often enable client isolation so phones cannot reach PCs on the network.
- **Windows Firewall blocked it:** If Windows prompted when you first clicked **Phone upload** (or if the prompt was dismissed), open **Windows Defender Firewall → Allow an app or feature through Windows Defender Firewall** and allow Python / `.venv\Scripts\python.exe` on **Private** networks only.
- **Wrong network adapter:** Computers with VPNs, WSL, or virtual machines often have multiple IP addresses. Open the **Network** dropdown in the **Phone upload** dialog, pick your router Wi-Fi address (usually `192.168.x.x`), and rescan the updated QR code.
- **Code expired or stopped:** Links automatically stop working after their timer finishes, after 20 uploads, or when you click **Stop**. Click **New code** on the computer to generate a fresh QR code.

## Processing feels slow
- Everything runs on your PC's CPU without uploading to cloud GPUs. Typical timings on a laptop CPU are:
  - **Typed digital PDF:** ~2–6 seconds per page.
  - **Scanned PDF or photo:** ~8–12 seconds per page.
  - **Template extraction (`qwen3.5:4b`):** ~30–60 seconds for a short document.
- Keep **Enable Qwen thinking tokens (slower)** unticked and **Table mode** on `fast (CPU-friendly)` unless you specifically need extra accuracy, and use **Page range (optional)** when you only need a few pages of a long PDF.
