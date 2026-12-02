# CLI Reference

Run commands from PowerShell in the repository root using the virtual environment Python (or the installed console script):

```powershell
.\.venv\Scripts\python.exe -m ocrtool --help
# or
.\.venv\Scripts\ocrtool.exe --help
```

## Commands Overview

| Command | Purpose |
|---|---|
| `extract` | Extract `document.md`, traceable `elements.json`, `document.docx`, and optional element `crops/` from a PNG, JPG, or PDF. |
| `batch` | Batch-extract all `.png`, `.jpg`, `.jpeg`, and `.pdf` files in a folder with `DocumentConverter` reuse and `batch_summary.json`. |
| `requirements` | Run local Ollama (`compliance_matrix`) requirements extraction & validation on `<out_dir>\elements.json`. |
| `template` | Run a pluggable extraction template (`compliance_matrix`, `invoice`, `asset_label`, `form`) with `.json`, `_report.md`, `.xlsx`, `.csv`, and optional row `crops/`. |
| `ui` | Launch the offline FastAPI visual workbench (`http://127.0.0.1:8765` by default). |

---

## `extract`

```powershell
.\.venv\Scripts\python.exe -m ocrtool extract <FILE> --out <OUT_DIR> [OPTIONS]
```

| Argument / Option | Short | Type / Values | Default | Description |
|---|---|---|---|---|
| `file` | — | `<path>` | Required | Input PNG, JPG/JPEG, or PDF. |
| `--out` | `-o` | `<path>` | Required | Output directory. |
| `--preprocess` / `--no-preprocess` | — | flag | `--preprocess` | Enable or disable OpenCV gross orientation (`0/90/180/270`), deskew, denoise, and CLAHE contrast enhancement. |
| `--force-ocr` | — | flag | `false` | Force full-page OCR even when a PDF page already has a digital text layer (`>= 20` non-whitespace chars). |
| `--table-mode` | — | `fast` \| `accurate` | `fast` | Docling TableFormer mode (`fast` is CPU-friendly). |
| `--models-dir` | — | `<path>` | `None` | Local offline models directory (defaults to `./models` or `OCRTOOL_MODELS_DIR`). |
| `--dpi` | — | `<int>` (`100..400`) | `250` | Rasterization DPI when preprocessing PDFs. |
| `--photo` / `--no-photo` | — | flag | `--no-photo` | Apply LAB L-channel shadow / illumination normalization before OCR. |
| `--mode` | — | `document` \| `photo` \| `handwriting` | `None` (derives from `--photo`) | Extraction mode (`mode` overrides `--photo`). |
| `--pages` | — | `<str>` | `None` | 1-indexed page selection for PDFs (e.g. `'1-3,5'`). Original page numbers are preserved. |
| `--crops` / `--no-crops` | — | flag | `--no-crops` | Render padded verification PNG crops for extracted elements into `<out>\crops\`. |
| `--vision-model` | — | `<str>` | `qwen3.5:2b` | Local Ollama vision model for `--mode handwriting`. |
| `--ollama-url` | — | `<str>` | `http://127.0.0.1:11434` | Local Ollama base URL for `--mode handwriting`. |

Examples:

```powershell
.\.venv\Scripts\python.exe -m ocrtool extract samples\spec.pdf --out samples\out_pre --preprocess
.\.venv\Scripts\python.exe -m ocrtool extract samples\label_photo.jpg --out samples\out_photo --mode photo --crops
.\.venv\Scripts\python.exe -m ocrtool extract samples\notes.jpg --out samples\out_hw --mode handwriting --vision-model qwen3.5:2b
.\.venv\Scripts\python.exe -m ocrtool extract samples\spec.pdf --out samples\out_p2 --pages 2
.\.venv\Scripts\python.exe -m ocrtool extract samples\spec.pdf --out samples\out_acc --table-mode accurate --force-ocr
```

---

## `batch`

```powershell
.\.venv\Scripts\python.exe -m ocrtool batch <INPUT_DIR> --out <OUT_DIR> [OPTIONS]
```

| Argument / Option | Short | Type / Values | Default | Description |
|---|---|---|---|---|
| `input_dir` | — | `<directory>` | Required | Folder of PNG, JPG/JPEG, and PDF files. |
| `--out` | `-o` | `<path>` | Required | Root output directory. |
| `--preprocess` / `--no-preprocess` | — | flag | `--preprocess` | Enable or disable OpenCV preprocessing. |
| `--photo` / `--no-photo` | — | flag | `--no-photo` | Apply uneven-lighting / shadow illumination normalization. |
| `--mode` | — | `document` \| `photo` \| `handwriting` | `None` | Extraction mode (`mode` overrides `--photo`). |
| `--force-ocr` | — | flag | `false` | Force full-page OCR even when digital PDF text is present. |
| `--table-mode` | — | `fast` \| `accurate` | `fast` | Docling TableFormer mode (`fast` or `accurate`). |
| `--recursive` / `--no-recursive` | — | flag | `--no-recursive` | Recurse into subdirectories of `input_dir`. |
| `--models-dir` | — | `<path>` | `None` | Local offline models directory (defaults to `./models` or `OCRTOOL_MODELS_DIR`). |
| `--dpi` | — | `<int>` (`100..400`) | `250` | Rasterization DPI when preprocessing PDFs. |
| `--vision-model` | — | `<str>` | `qwen3.5:2b` | Local Ollama vision model for `--mode handwriting`. |
| `--ollama-url` | — | `<str>` | `http://127.0.0.1:11434` | Local Ollama base URL for `--mode handwriting`. |

Example:

```powershell
.\.venv\Scripts\python.exe -m ocrtool batch samples\inbox --out samples\batch_out --recursive --photo
```

---

## `requirements`

Legacy/convenience wrapper for the `compliance_matrix` pipeline writing `requirements.json` and `validation_report.md` (with optional `.xlsx` / `.csv`).

```powershell
.\.venv\Scripts\python.exe -m ocrtool requirements <OUT_DIR> [OPTIONS]
```

| Argument / Option | Type / Values | Default | Description |
|---|---|---|---|
| `out_dir` | `<directory>` | Required | Directory containing `elements.json`. |
| `--model` | `<str>` | `qwen3.5:4b` | Local Ollama model name. |
| `--ollama-url` | `<str>` | `http://127.0.0.1:11434` | Local Ollama base URL. |
| `--think` / `--no-think` | flag | `--no-think` | Enable Qwen thinking tokens (slower on CPU). |
| `--max-chars-per-call` | `<int>` | `4000` | Max formatted element characters per Ollama request. |
| `--timeout` | `<float>` | `300.0` | Per-call HTTP timeout in seconds for Ollama. |
| `--num-ctx` | `<int>` | `8192` | Context window size passed to Ollama. |
| `--low-conf-threshold` | `<float>` | `0.8` | Flag verified requirements citing OCR elements below this confidence. |
| `--xlsx` / `--no-xlsx` | flag | `--no-xlsx` | Also export `requirements.xlsx`. |
| `--csv` / `--no-csv` | flag | `--no-csv` | Also export `requirements.csv`. |
| `--crops` / `--no-crops` | flag | `--no-crops` | Generate verification PNG crops under `<out_dir>\crops\`. |
| `--source` | `<path>` | `None` | Original source PDF/image path for `--crops` (overrides `elements.json` `source_path`). |

Example:

```powershell
.\.venv\Scripts\python.exe -m ocrtool requirements samples\out_pre --xlsx --csv --crops
```

---

## `template`

```powershell
.\.venv\Scripts\python.exe -m ocrtool template <OUT_DIR> [OPTIONS]
```

| Argument / Option | Short | Type / Values | Default | Description |
|---|---|---|---|---|
| `out_dir` | — | `<directory>` | Required | Directory containing `elements.json`. |
| `--template` | `-t` | `compliance_matrix` \| `invoice` \| `asset_label` \| `form` | `compliance_matrix` | Extraction template to run. |
| `--xlsx` / `--no-xlsx` | — | flag | `--xlsx` | Write `<template>.xlsx` workbook. |
| `--csv` / `--no-csv` | — | flag | `--csv` | Write `<template>.csv` table. |
| `--crops` / `--no-crops` | — | flag | `--no-crops` | Generate verification PNG crops under `<out_dir>\crops\`. |
| `--source` | — | `<path>` | `None` | Original source PDF/image path for `--crops` (overrides `elements.json` `source_path`). |
| `--model` | — | `<str>` | `qwen3.5:4b` | Local Ollama model name. |
| `--ollama-url` | — | `<str>` | `http://127.0.0.1:11434` | Local Ollama base URL. |
| `--think` / `--no-think` | — | flag | `--no-think` | Enable Qwen thinking tokens (slower on CPU). |
| `--max-chars-per-call` | — | `<int>` | `4000` | Max formatted element characters per Ollama request. |
| `--timeout` | — | `<float>` | `300.0` | Per-call HTTP timeout in seconds for Ollama. |
| `--num-ctx` | — | `<int>` | `8192` | Context window size passed to Ollama. |
| `--low-conf-threshold` | — | `<float>` | `0.8` | Flag verified records citing OCR elements below this confidence. |

Examples:

```powershell
.\.venv\Scripts\python.exe -m ocrtool template samples\out_invoice --template invoice --xlsx --csv --crops
.\.venv\Scripts\python.exe -m ocrtool template samples\out_photo --template asset_label --crops
.\.venv\Scripts\python.exe -m ocrtool template samples\out_form --template form
```

---

## `ui`

```powershell
.\.venv\Scripts\python.exe -m ocrtool ui [OPTIONS]
```

| Option | Type / Values | Default | Description |
|---|---|---|---|
| `--port` | `<int>` (`1..65535`) | `8765` | Local HTTP port. |
| `--host` | `<str>` | `127.0.0.1` | Bind address. |
| `--runs-dir` | `<path>` | `runs` | Directory for UI workspace runs. |
| `--open` | `<directory>` | `None` | Mount an existing CLI output directory into the UI (page cache stays under `<runs_dir>\_external_cache\`). |
| `--models-dir` | `<path>` | `None` | Local offline models directory (defaults to `./models` or `OCRTOOL_MODELS_DIR`). |
| `--ollama-url` | `<str>` | `http://127.0.0.1:11434` | Local Ollama base URL. |
| `--no-browser` | flag | `false` | Do not automatically open the browser tab on startup. |
| `--phone-port` | `<int>` (`1..65535`) | `None` (`8766` or Settings) | Port for the optional LAN phone-upload server when active. |

Examples:

```powershell
.\.venv\Scripts\python.exe -m ocrtool ui --port 8765 --runs-dir runs
.\.venv\Scripts\python.exe -m ocrtool ui --port 8765 --runs-dir runs --open samples\out_pre --no-browser
```
