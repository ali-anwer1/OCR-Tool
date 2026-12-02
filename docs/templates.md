# Templates & Checks

Every template asks the local AI (`Ollama`) to extract structured rows and cite the exact text block IDs (`E0001`, `E0002`, ...) it read from. OCR Plus then runs automatic checks against the extracted page text so you never have to trust the AI blindly.

## Built-in Templates

### 1. Compliance Matrix
- **Best for:** Engineering specs, tender documents, and technical datasheets.
- **Fields extracted:** `Requirement`, `Value`, `Unit`, `Mandatory` (`true`/`false`).
- **Example output:**

| Requirement | Value | Unit | Mandatory | Validation |
|---|---|---|---|---|
| Supply voltage | `24 V DC ± 10%` | `V DC` | `yes` | `verified` |
| Operating temperature | `-20 °C to +60 °C` | `°C` | `yes` | `verified` |

### 2. Invoice
- **Best for:** Supplier invoices and purchase bills.
- **Fields extracted:** `Row Type` (`header:...` or `line_item`), header fields (`Vendor`, `Invoice No`, `Invoice Date`, `Currency`, `Grand Total`), and line-item fields (`Description`, `Quantity`, `Unit Price`, `Line Total`).
- **Extra check:** Whenever `Quantity`, `Unit Price`, and `Line Total` are all numbers, OCR Plus checks `Quantity * Unit Price = Line Total` (within `0.02` rounding tolerance).
- **Example output:**

| Row Type | Vendor / Description | Quantity | Unit Price | Line Total | Validation |
|---|---|---|---|---|---|
| `header:vendor` | `Acme Sensors Ltd` | | | | `verified` |
| `line_item` | `Industrial Sensor Unit` | `4` | `125.00` | `500.00` | `verified` |

### 3. Asset Label
- **Best for:** Equipment nameplates, rating stickers, and asset tags (especially phone photos).
- **Fields extracted:** `Manufacturer`, `Model`, `Serial Number`, `Part Number`, `Ratings`, `Asset Tag`.
- **Example output:**

| Manufacturer | Model | Serial Number | Part Number | Ratings | Asset Tag |
|---|---|---|---|---|---|
| `Kestrel Controls` | `KL-400` | `5CG1234XYZ` | `PN-8821` | `24 VDC 2.5 A` | `KL-00451` |

### 4. Form Fields
- **Best for:** Filled inspection checklists, onboarding forms, and sign-off sheets.
- **Fields extracted:** `Field Name`, `Field Value`, `Checked State` (`checked`, `unchecked`, `unknown`, or blank if not a checkbox).
- **Example output:**

| Field Name | Field Value | Checked State | Validation |
|---|---|---|---|
| `Inspector Name` | `A. Rahman` | | `verified` |
| `Enclosure seal intact` | | `checked` | `verified` |

---

## Automatic Check Results

Every row receives a validation badge and (if OCR confidence was low) a confidence warning:

| Check result | What it means | What to do |
|---|---|---|
| `verified` | Every number, word, unit, and label matched the cited text on the page (and invoice line math matched, if applicable). | Quick-check on the page and click **Approve** (or press `a`). |
| `missing_id` | The AI cited a text block ID that does not exist in this document. | Click **Edit**, fix or verify against the page, or re-run the template. |
| `empty_citation` | The AI did not cite any text block on the page for this row. | Search for the value on the page; **Edit** or **Reject** if it was invented. |
| `value_mismatch` | The extracted value, a number in it, or an invoice `Quantity * Unit Price = Line Total` calculation did not match the cited text. | Click the row to inspect the green box on the page and **Edit** the value or **Reject**. |
| `unit_mismatch` | The extracted unit (for example `°C` or `V DC`) was not found in the cited text or its table headers. | Check the page and table headers; click **Edit** to correct the unit. |
| `label_unverified` | The requirement name, invoice description, or form field name did not match words in the cited text, table headers, or section heading. | Verify the row really belongs to that part of the page before approving. |
| **Low Conf (< 0.80)** warning | The row is grounded, but at least one cited OCR text block had confidence below `0.80` (for example blurry text or handwriting). | Zoom in on the highlighted box on the left pane to verify the spelling and digits by eye. |
