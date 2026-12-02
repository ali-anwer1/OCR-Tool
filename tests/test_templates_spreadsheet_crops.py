"""Stage 3 tests: pluggable templates, Excel/CSV export, verification crops, and CLI smoke tests."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import cv2
import httpx
import openpyxl
from typer.testing import CliRunner

from ocrtool.cli import app
from ocrtool.extract import extract_document
from ocrtool.llm import run_requirements_pipeline, run_template_pipeline
from ocrtool.schemas import (
    BBox,
    DocumentElement,
    DocumentElements,
    EngineInfo,
    PageInfo,
    TableCellMeta,
    TemplateOutput,
)
from ocrtool.templates import get_template, list_templates


def _make_doc_elements(source_file: str = "synthetic.pdf", source_path: str | None = None) -> DocumentElements:
    return DocumentElements(
        source_file=source_file,
        source_path=source_path,
        generated_at="2026-11-30T00:00:00Z",
        engine=EngineInfo(version="2.153.0", preprocessed=True, confidence_tier="docling_cells"),
        pages=[PageInfo(page=1, width=600.0, height=800.0)],
        timings_sec={"total": 1.0, "sec_per_page": 1.0},
        elements=[
            DocumentElement(
                id="E0001",
                type="heading",
                level=1,
                text="Vendor: Acme Robotics Ltd",
                page=1,
                bbox=BBox(x0=30, y0=20, x1=320, y1=45, norm=[0.05, 0.025, 0.533, 0.056]),
                ocr_confidence=0.97,
                ocr_confidence_min=0.97,
                text_source="ocr",
                confidence_source="cell_match",
            ),
            DocumentElement(
                id="E0002",
                type="paragraph",
                text="Invoice No: INV-2026-042 | Date: 2026-11-15 | Currency: USD | Grand Total: 250.00",
                page=1,
                bbox=BBox(x0=30, y0=55, x1=520, y1=80, norm=[0.05, 0.068, 0.867, 0.10]),
                ocr_confidence=0.96,
                ocr_confidence_min=0.96,
                text_source="ocr",
                confidence_source="cell_match",
            ),
            DocumentElement(
                id="E0003",
                type="table_cell",
                text="Sensor Module FMU-400 | Qty: 2 | Unit Price: 125.00 | Total: 250.00",
                page=1,
                bbox=BBox(x0=30, y0=100, x1=540, y1=130, norm=[0.05, 0.125, 0.90, 0.162]),
                ocr_confidence=0.94,
                ocr_confidence_min=0.94,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(table_id="T001", row=1, col=0, row_header="Sensor Module"),
            ),
            DocumentElement(
                id="E0004",
                type="table_cell",
                text="Cable Harness | Qty: 3 | Unit Price: 10.00 | Total: 99.00",
                page=1,
                bbox=BBox(x0=30, y0=140, x1=540, y1=170, norm=[0.05, 0.175, 0.90, 0.212]),
                ocr_confidence=0.65,
                ocr_confidence_min=0.65,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(table_id="T001", row=2, col=0, row_header="Cable Harness"),
            ),
            DocumentElement(
                id="E0005",
                type="paragraph",
                text="Model: FMU-400 | Serial: SN-987654 | Part: P/N-400A | Ratings: 24 V DC IP66 | Asset Tag: AT-009",
                page=1,
                bbox=BBox(x0=30, y0=190, x1=540, y1=220, norm=[0.05, 0.237, 0.90, 0.275]),
                ocr_confidence=0.72,
                ocr_confidence_min=0.72,
                text_source="ocr",
                confidence_source="cell_match",
            ),
            DocumentElement(
                id="E0006",
                type="paragraph",
                text="Site Inspection Passed: [X] Yes",
                page=1,
                bbox=BBox(x0=30, y0=240, x1=320, y1=265, norm=[0.05, 0.30, 0.533, 0.331]),
                ocr_confidence=0.92,
                ocr_confidence_min=0.92,
                text_source="ocr",
                confidence_source="cell_match",
            ),
            DocumentElement(
                id="E0007",
                type="table_cell",
                text="24 V DC ± 10%",
                page=1,
                bbox=BBox(x0=30, y0=280, x1=220, y1=305, norm=[0.05, 0.35, 0.367, 0.381]),
                ocr_confidence=0.95,
                ocr_confidence_min=0.95,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(
                    table_id="T002",
                    row=1,
                    col=1,
                    column_header="Specified Value",
                    row_header="Supply Voltage",
                ),
            ),
        ],
    )


def _mock_client_returning(payload_obj: dict):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            req = httpx.Request("POST", url)
            return httpx.Response(
                200,
                json={
                    "message": {"content": _json_str(payload_obj)},
                    "prompt_eval_count": 180,
                    "eval_count": 55,
                    "eval_duration": 1_000_000_000,
                },
                request=req,
            )

    return FakeClient


def _json_str(obj: dict) -> str:
    return json.dumps(obj)


def test_all_four_templates_validation_and_mocked_pipeline(tmp_path: Path) -> None:
    """Verify all 4 built-in templates via mocked httpx responses and deterministic validators."""
    assert set(list_templates()) == {"compliance_matrix", "invoice", "asset_label", "form"}

    doc_el = _make_doc_elements()
    out_dir = tmp_path / "tpl"
    out_dir.mkdir()
    (out_dir / "elements.json").write_text(doc_el.model_dump_json(indent=2), encoding="utf-8")

    # 1. compliance_matrix
    comp_payload = {
        "requirements": [
            {
                "requirement": "Supply Voltage",
                "value": "24 V DC ± 10%",
                "unit": "V DC",
                "mandatory": True,
                "source_element_ids": ["E0007"],
            },
            {
                "requirement": "Missing ID Check",
                "value": "10 kg",
                "unit": "kg",
                "mandatory": False,
                "source_element_ids": ["E9999"],
            },
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(comp_payload)):
        out_comp, paths_comp = run_template_pipeline(out_dir, "compliance_matrix")
    assert out_comp.schema_version == "1.2"
    assert out_comp.summary["verified"] == 1
    assert out_comp.summary["missing_id"] == 1
    assert paths_comp["xlsx"].exists() and paths_comp["csv"].exists()

    # 2. invoice (includes header, verified line item, and arithmetic mismatch line item)
    inv_payload = {
        "header": {
            "vendor": {"value": "Acme Robotics Ltd", "source_element_ids": ["E0001"]},
            "invoice_no": {"value": "INV-2026-042", "source_element_ids": ["E0002"]},
            "invoice_date": {"value": "2026-11-15", "source_element_ids": ["E0002"]},
            "currency": {"value": "USD", "source_element_ids": ["E0002"]},
            "grand_total": {"value": "250.00", "source_element_ids": ["E0002"]},
        },
        "line_items": [
            {
                "description": "Sensor Module FMU-400",
                "quantity": "2",
                "unit_price": "125.00",
                "line_total": "250.00",
                "source_element_ids": ["E0003"],
            },
            {
                "description": "Cable Harness",
                "quantity": "3",
                "unit_price": "10.00",
                "line_total": "99.00",
                "source_element_ids": ["E0004"],
            },
        ],
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(inv_payload)):
        out_inv, paths_inv = run_template_pipeline(out_dir, "invoice")
    assert out_inv.header is not None
    assert out_inv.header["vendor"]["status"] == "verified"
    line_recs = [r for r in out_inv.records if r.fields["row_type"] == "line_item"]
    assert line_recs[0].status == "verified"
    assert line_recs[1].status == "value_mismatch"
    assert any("arithmetic" in iss.lower() for iss in line_recs[1].issues)

    # 3. asset_label (verified but low_confidence_warning since E0005 conf == 0.72 < 0.80)
    asset_payload = {
        "assets": [
            {
                "manufacturer": "Acme Robotics Ltd",
                "model": "FMU-400",
                "serial_number": "SN-987654",
                "part_number": "P/N-400A",
                "ratings": "24 V DC IP66",
                "asset_tag": "AT-009",
                "source_element_ids": ["E0001", "E0005"],
            },
            {
                "manufacturer": "",
                "model": "WRONG-999",
                "serial_number": "",
                "part_number": "",
                "ratings": "",
                "asset_tag": "",
                "source_element_ids": ["E0005"],
            },
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(asset_payload)):
        out_asset, paths_asset = run_template_pipeline(out_dir, "asset_label")
    assert out_asset.records[0].status == "verified"
    assert out_asset.records[0].low_confidence_warning is True
    assert out_asset.records[1].status == "value_mismatch"

    # 4. form
    form_payload = {
        "fields": [
            {
                "field_name": "Site Inspection Passed",
                "field_value": "Yes",
                "checked_state": "checked",
                "source_element_ids": ["E0006"],
            },
            {
                "field_name": "Unrelated Field",
                "field_value": "Yes",
                "checked_state": "checked",
                "source_element_ids": ["E0006"],
            },
            {
                "field_name": "Missing Citation",
                "field_value": "No",
                "checked_state": "unchecked",
                "source_element_ids": [],
            },
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(form_payload)):
        out_form, _ = run_template_pipeline(out_dir, "form")
    assert [r.status for r in out_form.records] == [
        "verified",
        "label_unverified",
        "empty_citation",
    ]
    assert get_template("form").name == "form"


def test_spreadsheet_xlsx_and_csv_formatting_and_incomplete_banner(tmp_path: Path) -> None:
    """Verify openpyxl workbook sheets, headers, status fills, filters, CSV, and INCOMPLETE RUN."""
    doc_el = _make_doc_elements()
    out_dir = tmp_path / "sheet"
    out_dir.mkdir()
    (out_dir / "elements.json").write_text(doc_el.model_dump_json(indent=2), encoding="utf-8")

    # First call fails twice (after split/retry) -> incomplete=True; verify mixed green/amber/red fills
    # Use 2 pages so chunk 1 (page 1) succeeds with green+amber+red records, and chunk 2 (page 2) fails
    doc_el.pages.append(PageInfo(page=2, width=600.0, height=800.0))
    doc_el.elements.append(
        DocumentElement(
            id="E0008",
            type="paragraph",
            text="Page 2 note: Warranty 36 months.",
            page=2,
            bbox=BBox(x0=30, y0=40, x1=300, y1=65, norm=[0.05, 0.05, 0.5, 0.08]),
            ocr_confidence=0.95,
            ocr_confidence_min=0.95,
            text_source="ocr",
            confidence_source="cell_match",
        )
    )
    (out_dir / "elements.json").write_text(doc_el.model_dump_json(indent=2), encoding="utf-8")

    # Force page 1 and page 2 into separate chunks via max_units_per_call=1? No, keep page 1 together via high limit,
    # Wait: chunk_elements_by_page puts page 1 and page 2 in same chunk if total <= max_chars. Use max_chars_per_call=220!
    class FakeClientPartialFail:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            req = httpx.Request("POST", url)
            msg = json["messages"][1]["content"]
            if "E0008" in msg:
                return httpx.Response(500, text="simulated server error", request=req)
            payload = {
                "assets": [
                    {
                        "manufacturer": "Acme Robotics Ltd",
                        "model": "",
                        "serial_number": "",
                        "part_number": "",
                        "ratings": "",
                        "asset_tag": "",
                        "source_element_ids": ["E0001"],  # conf 0.97 -> GREEN
                    },
                    {
                        "manufacturer": "",
                        "model": "FMU-400",
                        "serial_number": "",
                        "part_number": "",
                        "ratings": "",
                        "asset_tag": "",
                        "source_element_ids": ["E0005"],  # conf 0.72 -> AMBER
                    },
                    {
                        "manufacturer": "",
                        "model": "BAD-VAL",
                        "serial_number": "",
                        "part_number": "",
                        "ratings": "",
                        "asset_tag": "",
                        "source_element_ids": ["E0005"],  # value_mismatch -> RED
                    },
                ]
            }
            return httpx.Response(
                200,
                json={
                    "message": {"content": _json_str(payload)},
                    "prompt_eval_count": 120,
                    "eval_count": 40,
                    "eval_duration": 1_000_000_000,
                },
                request=req,
            )

    with patch("ocrtool.llm.httpx.Client", FakeClientPartialFail):
        output, paths = run_template_pipeline(
            out_dir,
            "asset_label",
            max_chars_per_call=650,
            write_xlsx=True,
            write_csv=True,
        )

    assert output.incomplete is True
    wb = openpyxl.load_workbook(paths["xlsx"])
    assert wb.sheetnames == ["Extracted", "Run Metadata"]

    ws = wb["Extracted"]
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref is not None
    hdrs = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Manufacturer" in hdrs and "Status" in hdrs and "Min OCR Conf" in hdrs
    status_col = hdrs.index("Status") + 1

    # Row 2 = green, Row 3 = amber, Row 4 = red
    assert ws.cell(row=2, column=status_col).fill.start_color.rgb.endswith("C6EFCE")
    assert ws.cell(row=3, column=status_col).fill.start_color.rgb.endswith("FFEB9C")
    assert ws.cell(row=4, column=status_col).fill.start_color.rgb.endswith("FFC7CE")

    meta_ws = wb["Run Metadata"]
    assert meta_ws.cell(row=1, column=1).value == "INCOMPLETE RUN"
    assert meta_ws.cell(row=1, column=1).fill.start_color.rgb.endswith("FFC7CE")
    meta_text = "\n".join(
        str(meta_ws.cell(row=r, column=1).value) + "=" + str(meta_ws.cell(row=r, column=2).value)
        for r in range(1, meta_ws.max_row + 1)
    )
    assert "Template=asset_label" in meta_text
    assert "Schema Version=1.2" in meta_text

    with paths["csv"].open("r", encoding="utf-8-sig", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == 3
    assert csv_rows[0]["Manufacturer"] == "Acme Robotics Ltd"
    assert csv_rows[2]["Status"] == "value_mismatch"


def test_verification_crops_for_pdf_and_png(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Verify --crops generates valid non-empty PNGs and links them in reports & Excel."""
    # 1. PDF extraction + template --crops
    pdf_out = tmp_path / "pdf_crops"
    res_pdf = extract_document(synthetic_docs["scanned_pdf"], pdf_out, preprocess=True)
    de_pdf: DocumentElements = res_pdf["doc_elements"]
    target_el = next(el for el in de_pdf.elements if "4.5" in el.text or "24" in el.text)

    comp_payload = {
        "requirements": [
            {
                "requirement": "Target Value",
                "value": target_el.text,
                "unit": "",
                "mandatory": True,
                "source_element_ids": [target_el.id],
            }
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(comp_payload)):
        tpl_out, tpl_paths = run_template_pipeline(
            pdf_out,
            "compliance_matrix",
            write_xlsx=True,
            write_csv=True,
            crops=True,
        )

    assert tpl_out.records[0].crop_file is not None
    crop_file = pdf_out / tpl_out.records[0].crop_file
    assert crop_file.exists()
    img = cv2.imread(str(crop_file))
    assert img is not None and img.shape[0] > 10 and img.shape[1] > 10
    assert tpl_out.records[0].crop_file in tpl_paths["report"].read_text(encoding="utf-8")

    wb = openpyxl.load_workbook(tpl_paths["xlsx"])
    ws = wb["Extracted"]
    hdrs = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "Crop File" in hdrs
    crop_col = hdrs.index("Crop File") + 1
    assert ws.cell(row=2, column=crop_col).value == tpl_out.records[0].crop_file

    # 2. PNG extraction with extract(..., crops=True) + requirements(..., crops=True)
    png_out = tmp_path / "png_crops"
    res_png = extract_document(synthetic_docs["scanned_png"], png_out, preprocess=True, crops=True)
    assert "crops_dir" in res_png["paths"]
    assert any(res_png["paths"]["crops_dir"].glob("E*.png"))

    png_el = res_png["doc_elements"].elements[0]
    req_payload = {
        "requirements": [
            {
                "requirement": png_el.text,
                "value": png_el.text,
                "unit": "",
                "mandatory": True,
                "source_element_ids": [png_el.id],
            }
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(req_payload)):
        req_out, _, rep_path = run_requirements_pipeline(
            png_out,
            write_xlsx=True,
            write_csv=True,
            crops=True,
        )
    assert req_out.requirements[0].crop_file is not None
    assert (png_out / req_out.requirements[0].crop_file).exists()
    assert req_out.requirements[0].crop_file in rep_path.read_text(encoding="utf-8")
    assert (png_out / "requirements.xlsx").exists()
    assert (png_out / "requirements.csv").exists()


def test_cli_smoke_extract_batch_and_template(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """Smoke-test Typer CLI for extract --pages, batch, and template commands."""
    runner = CliRunner()

    # 1. extract --pages 2
    out_p2 = tmp_path / "cli_p2"
    r1 = runner.invoke(
        app,
        [
            "extract",
            str(synthetic_docs["digital_pdf"]),
            "--out",
            str(out_p2),
            "--pages",
            "2",
        ],
    )
    assert r1.exit_code == 0, r1.output
    de_p2 = DocumentElements.model_validate_json((out_p2 / "elements.json").read_text(encoding="utf-8"))
    assert [p.page for p in de_p2.pages] == [2]

    # 2. batch
    batch_in = tmp_path / "cli_batch_in"
    batch_in.mkdir()
    shutil.copy2(synthetic_docs["digital_pdf"], batch_in / "doc.pdf")
    batch_out = tmp_path / "cli_batch_out"
    r2 = runner.invoke(app, ["batch", str(batch_in), "--out", str(batch_out)])
    assert r2.exit_code == 0, r2.output
    assert (batch_out / "batch_summary.json").exists()

    # 3. template
    payload = {
        "fields": [
            {
                "field_name": "Hardware Warranty",
                "field_value": "36 months",
                "checked_state": "",
                "source_element_ids": [
                    next(e.id for e in de_p2.elements if "36 months" in e.text)
                ],
            }
        ]
    }
    with patch("ocrtool.llm.httpx.Client", _mock_client_returning(payload)):
        r3 = runner.invoke(
            app,
            ["template", str(out_p2), "--template", "form", "--xlsx", "--csv", "--crops"],
        )
    assert r3.exit_code == 0, r3.output
    tpl_loaded = TemplateOutput.model_validate_json((out_p2 / "form.json").read_text(encoding="utf-8"))
    assert tpl_loaded.summary["verified"] == 1
    assert (out_p2 / "form.xlsx").exists()
    assert (out_p2 / "form.csv").exists()
    assert any((out_p2 / "crops").glob("form_*.png"))
