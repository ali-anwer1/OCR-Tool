# Getting Started

Follow **Part A** if someone already installed OCR Plus on your PC. Follow **Part B** once on a new PC while you have internet access.

## Part A — If OCR Plus Is Already Set Up on Your PC

1. Open the project folder and double-click [`start_ui.bat`](../start_ui.bat).
2. Wait a few seconds for your web browser to open at `http://127.0.0.1:8765`.
   - Leave the black command window open while you work. Close it when you finish.
   - If a warning says Ollama isn't running, start **Ollama** from the Windows Start menu and refresh the page.
3. Click **+ Upload Document** in the top-right corner.

![OCR Plus workbench](images/web-main.png)

4. Drag and drop a `.pdf`, `.png`, `.jpg`, or `.jpeg` file into the box (or click **browse file**).
5. Choose a template under **Auto-run template (optional)** if you want a spreadsheet right away (for example, **Compliance Matrix** or **Invoice**). Leave it on **OCR extraction only** if you just want text.

![Upload dialog](images/web-upload.png)

6. Click **Start Extraction**. A blue progress bar at the top shows how the job is going.
7. When it finishes, check your results in the **Template Review** tab on the right:
   - Click any row to jump straight to that spot on the original page on the left.
   - Click **Approve**, **Reject**, or **Edit** on a row to confirm or fix it.
8. Click **Export Reviewed**, then open the **Report & Downloads** tab and click **Reviewed Excel (...)** to download the finished spreadsheet.

---

## Part B — One-Time Setup (For Whoever Installs It)

You only need an internet connection during these steps. After setup, OCR Plus runs offline.

### 1. Install Python and Project Dependencies

1. Make sure **Python 3.11 or newer** is installed on Windows (tested on Python 3.14.7).
2. Open **PowerShell** in the project folder and run:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\pip.exe install -e ".[dev]"
```

> **Updating later:** If you pull a newer version of OCR Plus (including the QR-code phone upload feature), re-run `.\.venv\Scripts\pip.exe install -e ".[dev]"` once while online to install any added dependencies.

### 2. Download the Offline OCR Models (~700 MB)

Still in PowerShell in the project folder, run:

```powershell
$env:HF_HOME = "$PWD\models\_hf_cache"
.\.venv\Scripts\docling-tools.exe models download layout tableformer rapidocr --rapidocr-backend-lang onnxruntime:en --rapidocr-model-size small -o models/docling
```

This saves the page-layout, table, and text-reading models into `models\docling`.

### 3. Install Ollama and Download the Local AI Model

1. Download and install **Ollama** for Windows, then make sure Ollama is running.
2. In PowerShell, pull the default local model (`qwen3.5:4b`) and verify it appears:

```powershell
ollama pull qwen3.5:4b
ollama list
```

3. Double-click `start_ui.bat`. Look at the top-right pills in the browser: both **Models: Ready** and **Ollama: Online (...)** should be green.

See [Web App Guide](web-app.md) for a tour of every button, or [Troubleshooting](troubleshooting.md) if anything looks wrong.
