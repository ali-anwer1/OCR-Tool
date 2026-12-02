# OCR Plus (`ocrtool`)

OCR Plus reads scanned PDFs, digital PDFs, and phone photos, turns them into searchable text and tables, and extracts structured spreadsheets you can check side by side against the original page. Everything runs 100% locally on this PC — no documents or data are uploaded anywhere.

## Start It

Double-click [`start_ui.bat`](start_ui.bat). Your web browser opens automatically at `http://127.0.0.1:8765`.

Keep the black command window open while you work; close that window (or press `Ctrl+C` in it) to stop OCR Plus.

## What You Can Do With It

| Template | Use it for | Example document | What you get |
|---|---|---|---|
| **Compliance Matrix** | Pulling technical requirements, values, and units from specs | Equipment or tender specification PDF | Excel sheet of requirement, value, unit, and mandatory flag checked against the page |
| **Invoice** | Extracting vendor info, totals, and line items | Scanned or digital supplier invoice | Excel sheet with header details, line items, and automatic `qty * unit_price = total` check |
| **Asset Label** | Capturing nameplate details from equipment photos | Phone photo of a serial/rating plate | Excel sheet with manufacturer, model, serial number, part number, ratings, and asset tag |
| **Form Fields** | Reading filled forms and checkboxes | Inspection checklist or application form | Excel sheet with field name, field value, and checkbox state (`checked` / `unchecked`) |

## First Time on This PC?

If OCR Plus has not been installed on this machine yet, follow the one-time setup steps in [Getting Started](docs/getting-started.md).

## Documentation

### Using OCR Plus
- [Getting Started](docs/getting-started.md) — First run walkthrough and one-time PC setup
- [Web App Guide](docs/web-app.md) — Screen tour, upload options, reviewing rows, and downloading Excel files
- [Phone Upload (QR)](docs/phone-upload.md) — Send photos from your phone camera over local Wi-Fi using an expiring QR code
- [Templates & Checks](docs/templates.md) — What each template extracts and what every check badge means
- [Troubleshooting](docs/troubleshooting.md) — Common issues (Ollama, port 8765, missing models, Excel formatting, speed)

### Technical
- [CLI Reference](docs/cli.md) — All `ocrtool` commands (`extract`, `batch`, `requirements`, `template`, `ui`) and options
- [Outputs & Schemas](docs/outputs.md) — Every generated file, Excel/CSV behavior, and JSON schema `1.2`
- [Architecture](docs/architecture.md) — Processing pipeline, module map, offline guarantees, benchmarks, and limitations
- [Development](docs/development.md) — Running tests, `_review/` verification harnesses, and adding a new template

## Privacy Note

Do not commit real client documents or test outputs to git. Both `samples/` and `runs/` are git-ignored.

## Command Line

To extract a document from PowerShell without opening the web app:

```powershell
.\.venv\Scripts\python.exe -m ocrtool extract file.pdf --out out\file
```

See [CLI Reference](docs/cli.md) for batch processing and template commands.
