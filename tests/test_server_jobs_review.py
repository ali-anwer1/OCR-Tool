"""Tests for Stage 4: JobManager, review persistence, reviewed Excel/CSV export, and FastAPI server."""

from __future__ import annotations

import io
import time
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from ocrtool import jobs as jobs_mod
from ocrtool.extract import extract_document
from ocrtool.jobs import JobManager, safe_resolve_under, validate_run_id
from ocrtool.schemas import DocumentElements, LlmCallTiming, RequirementsOutput, ValidatedRequirement
from ocrtool.server import create_app


def _poll_until_done(client: TestClient, run_id: str, timeout_sec: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    last_payload: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/runs/{run_id}")
        assert resp.status_code == 200
        last_payload = resp.json()
        status = last_payload["job"]["status"]
        if status in ("done", "failed"):
            return last_payload
        time.sleep(0.15)
    raise TimeoutError(f"Run {run_id} did not finish within {timeout_sec}s: {last_payload}")


def test_path_traversal_helpers_and_api_rejection(tmp_path: Path) -> None:
    """Reject directory escapes, drive prefixes, and invalid run IDs."""
    with pytest.raises(ValueError):
        validate_run_id("../escape")
    with pytest.raises(ValueError):
        validate_run_id("bad/id")
    with pytest.raises(ValueError):
        validate_run_id(".hidden")

    base = tmp_path / "run1"
    base.mkdir()
    (base / "ok.txt").write_text("hi", encoding="utf-8")
    assert safe_resolve_under(base, "ok.txt") == (base / "ok.txt").resolve()

    for bad in ("../secret.txt", "..\\secret.txt", "/etc/passwd", "C:\\Windows\\win.ini", "a/../../b"):
        with pytest.raises(PermissionError):
            safe_resolve_under(base, bad)

    app = create_app(runs_dir=tmp_path / "runs")
    with TestClient(app) as client:
        # Invalid run_id
        r1 = client.get("/api/runs/bad..id")
        assert r1.status_code in (400, 403)

        r2 = client.get("/api/runs/..%2Fetc")
        assert r2.status_code in (400, 403, 404)

        # Create a run dir directly to test file traversal and internal file block
        run_dir = tmp_path / "runs" / "run_safe"
        run_dir.mkdir(parents=True)
        (run_dir / "document.md").write_text("# Doc", encoding="utf-8")
        cache_dir = run_dir / "_page_cache"
        cache_dir.mkdir()
        (cache_dir / "page_1.png").write_bytes(b"fake")

        r3 = client.get("/api/runs/run_safe/files/..%2F..%2Fsecret.txt")
        assert r3.status_code in (400, 403)

        r4 = client.get("/api/runs/run_safe/files/_page_cache/page_1.png")
        assert r4.status_code == 403

        r5 = client.get("/api/runs/run_safe/files/document.md")
        assert r5.status_code == 200
        assert "# Doc" in r5.text


def test_upload_lifecycle_converter_reuse_and_corrupt_isolation(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """Verify upload -> extraction -> page PNG -> converter reuse -> corrupt isolation."""
    runs_dir = tmp_path / "runs"
    calls: list[tuple[str, bool]] = []
    real_build_converter = jobs_mod.build_converter

    def _spy_build_converter(*, table_mode: str = "fast", force_ocr: bool = False, **kwargs):
        calls.append((table_mode, force_ocr))
        return real_build_converter(table_mode=table_mode, force_ocr=force_ocr, **kwargs)

    with patch("ocrtool.jobs.build_converter", side_effect=_spy_build_converter):
        app = create_app(runs_dir=runs_dir)
        with TestClient(app) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            hdata = health.json()
            assert hdata["models_ok"] is True
            assert len(hdata["templates"]) == 4

            # 1. Upload synthetic PNG (default preprocess=True, table_mode="fast", force_ocr=False)
            png_bytes = synthetic_docs["scanned_png"].read_bytes()
            up1 = client.post(
                "/api/runs",
                files={"file": ("panel.png", png_bytes, "image/png")},
                data={"preprocess": "true", "table_mode": "fast", "force_ocr": "false"},
            )
            assert up1.status_code == 202
            run1_id = up1.json()["run_id"]
            done1 = _poll_until_done(client, run1_id)
            assert done1["job"]["status"] == "done"
            assert done1["artifacts"]["elements"] == "elements.json"
            assert done1["artifacts"]["markdown"] == "document.md"
            assert done1["artifacts"]["docx"] == "document.docx"

            # Verify cached page PNG rendering
            pg_resp = client.get(f"/api/runs/{run1_id}/pages/1.png")
            assert pg_resp.status_code == 200
            assert pg_resp.headers["content-type"].startswith("image/png")
            with Image.open(io.BytesIO(pg_resp.content)) as im:
                assert im.width > 100 and im.height > 100
            assert (runs_dir / run1_id / "_page_cache" / "page_1.png").exists()

            # Out-of-range page returns 404
            assert client.get(f"/api/runs/{run1_id}/pages/99.png").status_code == 404

            # Elements + Markdown endpoints
            el_resp = client.get(f"/api/runs/{run1_id}/elements")
            assert el_resp.status_code == 200
            assert len(el_resp.json()["elements"]) > 0

            md_resp = client.get(f"/api/runs/{run1_id}/markdown/document")
            assert md_resp.status_code == 200
            assert "<" in md_resp.json()["html"]

            # 2. Upload corrupt PDF -> fails cleanly without breaking worker
            corrupt_up = client.post(
                "/api/runs",
                files={"file": ("broken.pdf", b"%PDF-1.4\nnot-a-valid-pdf-stream", "application/pdf")},
                data={"preprocess": "true", "table_mode": "fast", "force_ocr": "false"},
            )
            assert corrupt_up.status_code == 202
            corrupt_id = corrupt_up.json()["run_id"]
            corrupt_done = _poll_until_done(client, corrupt_id)
            assert corrupt_done["job"]["status"] == "failed"
            assert corrupt_done["job"]["error"]

            # 3. Upload valid digital PDF with SAME (fast, False) -> reuses cached converter
            pdf_bytes = synthetic_docs["digital_pdf"].read_bytes()
            up2 = client.post(
                "/api/runs",
                files={"file": ("spec.pdf", pdf_bytes, "application/pdf")},
                data={"preprocess": "false", "table_mode": "fast", "force_ocr": "false"},
            )
            assert up2.status_code == 202
            run2_id = up2.json()["run_id"]
            done2 = _poll_until_done(client, run2_id)
            assert done2["job"]["status"] == "done"
            assert len(done2["pages_summary"]) == 2

            # Page 2 PNG rendering from PDF
            pg2 = client.get(f"/api/runs/{run2_id}/pages/2.png")
            assert pg2.status_code == 200
            assert (runs_dir / run2_id / "_page_cache" / "page_2.png").exists()

            # List runs includes all 3, newest first
            list_resp = client.get("/api/runs")
            assert list_resp.status_code == 200
            ids = [r["run_id"] for r in list_resp.json()["runs"]]
            assert set(ids) == {run1_id, corrupt_id, run2_id}

    # build_converter must have been called only ONCE for ("fast", False)
    assert calls == [("fast", False)]


def test_template_api_review_persistence_and_reviewed_excel(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """Verify template API run, PATCH review persistence, immutability, and _reviewed.xlsx."""
    runs_dir = tmp_path / "runs"
    run_id = "test_review_run"
    run_dir = runs_dir / run_id
    extract_document(
        input_path=synthetic_docs["digital_pdf"],
        out_dir=run_dir,
        preprocess=False,
    )
    doc_el = DocumentElements.model_validate_json((run_dir / "elements.json").read_text(encoding="utf-8"))
    # Pick a real element containing "24 V DC" or first table_cell so validation can ground it
    target_el = next(
        (e for e in doc_el.elements if "24 V" in e.text or "24" in e.text),
        doc_el.elements[0],
    )

    def _fake_ollama_template(prompt_body: str, spec, **kwargs):
        return (
            [
                {
                    "requirement": "Supply Voltage",
                    "value": "24 V DC",
                    "unit": "V",
                    "mandatory": True,
                    "source_element_ids": [target_el.id],
                }
            ],
            {
                "wall_time_sec": 0.12,
                "prompt_eval_count": 100,
                "eval_count": 30,
                "eval_duration_sec": 0.1,
                "tokens_per_sec": 300.0,
            },
        )

    app = create_app(runs_dir=runs_dir)
    with patch("ocrtool.llm.call_ollama_template", side_effect=_fake_ollama_template):
        with TestClient(app) as client:
            trig = client.post(
                f"/api/runs/{run_id}/templates/compliance_matrix",
                json={"model": "qwen3.5:4b", "think": False, "crops": True},
            )
            assert trig.status_code == 202
            done = _poll_until_done(client, run_id)
            assert done["job"]["status"] == "done"
            assert "compliance_matrix" in done["job"]["templates_run"]

            raw_json_bytes = (run_dir / "compliance_matrix.json").read_bytes()

            # Fetch merged template
            tpl_get = client.get(f"/api/runs/{run_id}/templates/compliance_matrix")
            assert tpl_get.status_code == 200
            tpl_data = tpl_get.json()
            assert len(tpl_data["records"]) == 1
            rec0 = tpl_data["records"][0]
            assert rec0["review_status"] == "pending"
            assert rec0["fields"]["value"] == "24 V DC"

            # Patch record 1: edit value, add note, approve
            patch_resp = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={
                    "review_status": "approved",
                    "edited_fields": {"value": "24 V DC +/- 10%"},
                    "reviewer_note": "Confirmed against nameplate table",
                },
            )
            assert patch_resp.status_code == 200
            pdata = patch_resp.json()
            assert pdata["summary"]["approved"] == 1
            assert pdata["records"][0]["fields"]["value"] == "24 V DC +/- 10%"
            assert pdata["records"][0]["raw_fields"]["value"] == "24 V DC"
            assert pdata["records"][0]["reviewer_note"] == "Confirmed against nameplate table"

            # Raw compliance_matrix.json must stay byte-identical (immutable)
            assert (run_dir / "compliance_matrix.json").read_bytes() == raw_json_bytes
            assert (run_dir / "compliance_matrix_review.json").exists()

            # Unknown field rejected with 400
            bad_patch = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={"edited_fields": {"nonexistent_col": "abc"}},
            )
            assert bad_patch.status_code == 400

            # Export reviewed spreadsheet
            exp_resp = client.post(
                f"/api/runs/{run_id}/templates/compliance_matrix/export-reviewed",
                json={},
            )
            assert exp_resp.status_code == 200
            exp_data = exp_resp.json()
            assert exp_data["files"]["xlsx"] == "compliance_matrix_reviewed.xlsx"
            assert exp_data["files"]["csv"] == "compliance_matrix_reviewed.csv"

            xlsx_dl = client.get(exp_data["download_urls"]["xlsx"])
            assert xlsx_dl.status_code == 200
            wb = openpyxl.load_workbook(io.BytesIO(xlsx_dl.content))
            assert wb.sheetnames == ["Extracted", "Run Metadata"]
            ws = wb["Extracted"]
            headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
            assert "Review Status" in headers
            assert "Reviewer Note" in headers
            assert "Original Value" in headers
            val_col = headers.index("Value") + 1
            rev_col = headers.index("Review Status") + 1
            note_col = headers.index("Reviewer Note") + 1
            orig_col = headers.index("Original Value") + 1
            assert ws.cell(row=2, column=val_col).value == "24 V DC +/- 10%"
            assert ws.cell(row=2, column=rev_col).value == "approved"
            assert ws.cell(row=2, column=note_col).value == "Confirmed against nameplate table"
            assert "24 V DC -> 24 V DC +/- 10%" in str(ws.cell(row=2, column=orig_col).value)

            # Reset review back to pending
            reset_resp = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={"reset": True},
            )
            assert reset_resp.status_code == 200
            assert reset_resp.json()["records"][0]["review_status"] == "pending"
            assert reset_resp.json()["records"][0]["fields"]["value"] == "24 V DC"


def test_open_existing_cli_dir_and_legacy_requirements_fallback(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """Verify --open mounts existing CLI output dir and adapts legacy requirements.json."""
    cli_out = tmp_path / "cli_out"
    extract_document(
        input_path=synthetic_docs["digital_pdf"],
        out_dir=cli_out,
        preprocess=False,
    )
    doc_el = DocumentElements.model_validate_json((cli_out / "elements.json").read_text(encoding="utf-8"))
    el0 = doc_el.elements[0]

    legacy_req = RequirementsOutput(
        source_elements_file="elements.json",
        model="qwen3.5:4b",
        think_enabled=False,
        generated_at="2026-11-30T00:00:00Z",
        timings_sec={"llm_total": 0.5, "validation": 0.01, "total": 0.51},
        llm_calls=[
            LlmCallTiming(chunk_index=1, pages=[1], chars_sent=100, wall_time_sec=0.5, status="ok")
        ],
        summary={"total": 1, "verified": 1, "unsupported_or_mismatched": 0, "low_confidence_warnings": 0},
        requirements=[
            ValidatedRequirement(
                requirement="Enclosure",
                value="aluminum",
                unit="",
                mandatory=True,
                source_element_ids=[el0.id],
                status="verified",
                pages=[1],
                cited_texts={el0.id: el0.text},
            )
        ],
    )
    (cli_out / "requirements.json").write_text(legacy_req.model_dump_json(indent=2), encoding="utf-8")

    app = create_app(runs_dir=tmp_path / "runs", open_dir=cli_out)
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        open_id = health["default_open_run_id"]
        assert open_id == "open_cli_out"

        runs = client.get("/api/runs").json()["runs"]
        assert any(r["run_id"] == open_id and r["is_external"] is True for r in runs)

        assert client.get(f"/api/runs/{open_id}/elements").status_code == 200
        assert client.get(f"/api/runs/{open_id}/pages/1.png").status_code == 200
        tpl = client.get(f"/api/runs/{open_id}/templates/compliance_matrix")
        assert tpl.status_code == 200
        assert tpl.json()["records"][0]["fields"]["requirement"] == "Enclosure"


def test_ui_static_assets_offline_and_served(tmp_path: Path) -> None:
    """Verify UI HTML/CSS/JS assets are served locally with zero external CDN URLs."""
    import re

    app = create_app(runs_dir=tmp_path / "runs")
    allowed_namespaces = {"http://www.w3.org/2000/svg"}
    with TestClient(app) as client:
        for asset in ("/", "/static/styles.css", "/static/app.js", "/static/viewer.js", "/static/review.js"):
            resp = client.get(asset)
            assert resp.status_code == 200, f"Failed asset: {asset}"
            urls = re.findall(r"https?://[^\s\"'`<>]+", resp.text)
            external = [u for u in urls if u not in allowed_namespaces]
            assert external == [], f"Unexpected external URL(s) in {asset}: {external}"
        css = client.get("/static/styles.css").text
        assert "[hidden]" in css


def test_p0_1_review_fingerprint_rebind_and_orphans(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """P0-1: Re-running a template re-binds reviews by fingerprint and isolates unmatched ones."""
    runs_dir = tmp_path / "runs"
    run_id = "p0_1_rebind_run"
    run_dir = runs_dir / run_id
    extract_document(
        input_path=synthetic_docs["digital_pdf"],
        out_dir=run_dir,
        preprocess=False,
    )
    doc_el = DocumentElements.model_validate_json((run_dir / "elements.json").read_text(encoding="utf-8"))
    el0 = doc_el.elements[0]
    el1 = doc_el.elements[min(1, len(doc_el.elements) - 1)]

    rec_a = {
        "requirement": "Supply Voltage",
        "value": "24 V DC",
        "unit": "V",
        "mandatory": True,
        "source_element_ids": [el0.id],
    }
    rec_b = {
        "requirement": "Operating Temp",
        "value": "-20 to +60 C",
        "unit": "C",
        "mandatory": True,
        "source_element_ids": [el1.id],
    }
    rec_c = {
        "requirement": "Enclosure Rating",
        "value": "IP65",
        "unit": "",
        "mandatory": False,
        "source_element_ids": [el0.id],
    }

    phases = [
        [rec_a, rec_b],          # Initial run: row 1 = A, row 2 = B
        [rec_c, rec_a],          # Re-run 1: reversed/changed -> row 1 = C, row 2 = A (B dropped!)
        [rec_a, rec_b, rec_c],   # Re-run 2: B restored at row 2 -> B should re-bind!
    ]
    current_phase = {"idx": 0}

    def _fake_ollama_template(prompt_body: str, spec, **kwargs):
        # Only emit records for the first chunk (p.1) so multi-page chunking doesn't advance phase
        is_page1 = "(p.1," in prompt_body
        items = phases[current_phase["idx"]] if is_page1 else []
        return (
            items,
            {
                "wall_time_sec": 0.05,
                "prompt_eval_count": 50,
                "eval_count": 20,
                "eval_duration_sec": 0.04,
                "tokens_per_sec": 500.0,
            },
        )

    app = create_app(runs_dir=runs_dir)
    with patch("ocrtool.llm.call_ollama_template", side_effect=_fake_ollama_template):
        with TestClient(app) as client:
            # 1. Initial template run
            assert client.post(f"/api/runs/{run_id}/templates/compliance_matrix", json={}).status_code == 202
            assert _poll_until_done(client, run_id)["job"]["status"] == "done"

            # Review row 1 (A: edited+approved) and row 2 (B: rejected+note)
            r_p1 = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={"review_status": "approved", "edited_fields": {"value": "24 V DC nominal"}, "reviewer_note": "Note A"},
            )
            assert r_p1.status_code == 200
            r_p2 = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/2",
                json={"review_status": "rejected", "reviewer_note": "Note B"},
            )
            assert r_p2.status_code == 200

            # 2. Re-run 1: [C, A] -> A's review must move to row 2; C (row 1) must be pending; B must be orphaned
            current_phase["idx"] = 1
            assert client.post(f"/api/runs/{run_id}/templates/compliance_matrix", json={}).status_code == 202
            assert _poll_until_done(client, run_id)["job"]["status"] == "done"

            tpl1 = client.get(f"/api/runs/{run_id}/templates/compliance_matrix").json()
            assert tpl1["summary"]["orphaned"] == 1
            assert len(tpl1["orphaned_reviews"]) == 1
            assert tpl1["orphaned_reviews"][0]["reviewer_note"] == "Note B"

            rows1 = {r["row_index"]: r for r in tpl1["records"]}
            assert rows1[1]["raw_fields"]["requirement"] == "Enclosure Rating"
            assert rows1[1]["review_status"] == "pending"
            assert rows1[1]["edited_fields"] == {}
            assert rows1[2]["raw_fields"]["requirement"] == "Supply Voltage"
            assert rows1[2]["review_status"] == "approved"
            assert rows1[2]["fields"]["value"] == "24 V DC nominal"
            assert rows1[2]["reviewer_note"] == "Note A"

            # Verify report + reviewed xlsx surface orphaned review
            report_md = (run_dir / "compliance_matrix_report.md").read_text(encoding="utf-8")
            assert "Orphaned Review Decisions" in report_md
            exp1 = client.post(f"/api/runs/{run_id}/templates/compliance_matrix/export-reviewed", json={})
            assert exp1.status_code == 200
            wb1 = openpyxl.load_workbook(run_dir / "compliance_matrix_reviewed.xlsx")
            assert "Orphaned Reviews" in wb1.sheetnames
            orp_ws = wb1["Orphaned Reviews"]
            assert orp_ws.cell(row=2, column=2).value == "rejected"
            assert orp_ws.cell(row=2, column=3).value == "Note B"

            # 3. Re-run 2: [A, B, C] -> B re-binds automatically to row 2, 0 orphaned
            current_phase["idx"] = 2
            assert client.post(f"/api/runs/{run_id}/templates/compliance_matrix", json={}).status_code == 202
            assert _poll_until_done(client, run_id)["job"]["status"] == "done"
            tpl2 = client.get(f"/api/runs/{run_id}/templates/compliance_matrix").json()
            assert tpl2["summary"]["orphaned"] == 0
            assert tpl2["orphaned_reviews"] == []
            rows2 = {r["row_index"]: r for r in tpl2["records"]}
            assert rows2[1]["review_status"] == "approved"
            assert rows2[1]["fields"]["value"] == "24 V DC nominal"
            assert rows2[2]["review_status"] == "rejected"
            assert rows2[2]["reviewer_note"] == "Note B"


def test_p0_2_spreadsheet_formula_injection_escaped(tmp_path: Path) -> None:
    """P0-2: Formula-like cell values never become Excel formulas and are escaped in CSV."""
    import csv

    from ocrtool.review import export_reviewed_spreadsheet, load_review_state, update_record_review
    from ocrtool.schemas import TemplateOutput, ValidatedTemplateRecord
    from ocrtool.spreadsheet import export_template_spreadsheet

    samples = [
        '=HYPERLINK("http://example.com","click")',
        "+1+2",
        "-1+1",
        "@SUM(A1:A2)",
        "\t=cmd|' /C calc'!A0",
        "\r+cmd",
        "-20 °C to +60 °C",
    ]
    records = [
        ValidatedTemplateRecord(
            row_index=i,
            fields={"requirement": f"Req {i}", "value": val, "unit": "", "mandatory": True},
            source_element_ids=["E0001"],
            status="verified",
            pages=[1],
        )
        for i, val in enumerate(samples, start=1)
    ]
    output = TemplateOutput(
        template="compliance_matrix",
        source_elements_file="elements.json",
        source_file="spec.pdf",
        model="qwen3.5:4b",
        think_enabled=False,
        generated_at="2026-12-01T00:00:00Z",
        timings_sec={"llm_total": 0.1, "validation": 0.01, "total": 0.11},
        llm_calls=[],
        summary={"total": len(records), "verified": len(records), "unsupported_or_mismatched": 0, "low_confidence_warnings": 0},
        records=records,
    )
    (tmp_path / "compliance_matrix.json").write_text(output.model_dump_json(indent=2), encoding="utf-8")

    raw_paths = export_template_spreadsheet(output, out_dir=tmp_path, write_xlsx=True, write_csv=True)
    # Also edit row 1 in review with a formula value
    update_record_review(
        tmp_path,
        "compliance_matrix",
        1,
        edited_fields={"value": '=HYPERLINK("http://evil.invalid","bad")'},
    )
    rev_state = load_review_state(tmp_path, "compliance_matrix")
    rev_paths = export_reviewed_spreadsheet(output, rev_state, tmp_path, write_xlsx=True, write_csv=True)

    for label, xlsx_path in (("raw", raw_paths["xlsx"]), ("reviewed", rev_paths["xlsx"])):
        wb = openpyxl.load_workbook(xlsx_path)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            for row in ws.iter_rows():
                for cell in row:
                    assert cell.data_type != "f", f"Live formula in {label} {sheet_name}!{cell.coordinate}: {cell.value!r}"
        ws_ext = wb["Extracted"]
        # Raw xlsx preserves exact strings; reviewed row 1 was edited
        for idx, expected in enumerate(samples, start=2):
            actual = ws_ext.cell(row=idx, column=2).value
            if label == "raw":
                assert actual == expected
            elif idx == 2:
                assert actual == '=HYPERLINK("http://evil.invalid","bad")'
            else:
                assert actual == expected

    # Verify CSV escaping escapes dangerous starts while preserving '-20 °C to +60 °C'
    with raw_paths["csv"].open("r", encoding="utf-8-sig", newline="") as fh:
        csv_rows = list(csv.reader(fh))
    col_vals = [r[1] for r in csv_rows[1:]]
    assert col_vals[0].startswith("'=")
    assert col_vals[1].startswith("'+")
    assert col_vals[2].startswith("'-1+1")
    assert col_vals[3].startswith("'@")
    assert col_vals[4].startswith("'\t")
    assert col_vals[5].startswith("'\r")
    assert col_vals[6] == "-20 °C to +60 °C"


def test_p0_3_reject_non_scalar_edited_fields(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """P0-3: Non-scalar edited_fields (nested dict/list) return 422 and never corrupt export."""
    runs_dir = tmp_path / "runs"
    run_id = "p0_3_scalar_run"
    run_dir = runs_dir / run_id
    extract_document(
        input_path=synthetic_docs["digital_pdf"],
        out_dir=run_dir,
        preprocess=False,
    )
    doc_el = DocumentElements.model_validate_json((run_dir / "elements.json").read_text(encoding="utf-8"))
    el0 = doc_el.elements[0]

    def _fake_ollama(prompt_body: str, spec, **kwargs):
        return (
            [{"requirement": "Voltage", "value": "24 V", "unit": "V", "mandatory": True, "source_element_ids": [el0.id]}],
            {"wall_time_sec": 0.05, "prompt_eval_count": 10, "eval_count": 10, "eval_duration_sec": 0.04, "tokens_per_sec": 250.0},
        )

    app = create_app(runs_dir=runs_dir)
    with patch("ocrtool.llm.call_ollama_template", side_effect=_fake_ollama):
        with TestClient(app) as client:
            assert client.post(f"/api/runs/{run_id}/templates/compliance_matrix", json={}).status_code == 202
            assert _poll_until_done(client, run_id)["job"]["status"] == "done"

            bad_dict = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={"edited_fields": {"value": {"nested": [1, 2]}}},
            )
            assert bad_dict.status_code == 422

            bad_list = client.patch(
                f"/api/runs/{run_id}/templates/compliance_matrix/records/1",
                json={"edited_fields": {"value": [1, 2]}},
            )
            assert bad_list.status_code == 422

            exp = client.post(f"/api/runs/{run_id}/templates/compliance_matrix/export-reviewed", json={})
            assert exp.status_code == 200


def test_p1_4_stale_jobs_marked_failed_on_restart(tmp_path: Path) -> None:
    """P1-4: Active jobs left on disk across server restart are marked failed on JobManager init."""
    import json

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True)
    statuses = ["queued", "preprocessing", "extracting", "running_template", "done"]
    for idx, st in enumerate(statuses):
        rid = f"20261201_00000{idx}_{st}"
        rdir = runs_dir / rid
        rdir.mkdir()
        (rdir / "job.json").write_text(
            json.dumps(
                {
                    "run_id": rid,
                    "source_file": f"{st}.pdf",
                    "created_at": f"2026-12-01T00:00:0{idx}Z",
                    "updated_at": f"2026-12-01T00:00:0{idx}Z",
                    "status": st,
                    "stage_message": f"State {st}",
                }
            ),
            encoding="utf-8",
        )

    mgr = JobManager(runs_dir)
    try:
        by_id = {r["run_id"]: r for r in mgr.list_runs()}
        for idx, st in enumerate(statuses):
            rid = f"20261201_00000{idx}_{st}"
            if st == "done":
                assert by_id[rid]["status"] == "done"
                assert by_id[rid]["error"] is None
            else:
                assert by_id[rid]["status"] == "failed"
                assert "Interrupted" in (by_id[rid]["error"] or "")
    finally:
        mgr.shutdown()


def test_p1_5_exif_orientations_viewer_and_bbox_alignment(tmp_path: Path) -> None:
    """P1-5: EXIF orientations 3, 6, 8 share one upright coordinate frame across OCR and viewer PNG."""
    import numpy as np
    from PIL import ImageDraw, ImageFont

    upright = Image.new("RGB", (800, 400), "white")
    draw = ImageDraw.Draw(upright)
    try:
        font = ImageFont.truetype("arial.ttf", 40)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 70), "ASSET TAG: KL-00451", fill="black", font=font)
    draw.text((40, 180), "Serial No: 5CG1234XYZ", fill="black", font=font)

    # Rotate inversely so EXIF transpose restores upright 800x400
    transforms = {
        3: upright.rotate(180, expand=True),
        6: upright.rotate(90, expand=True),
        8: upright.rotate(-90, expand=True),
    }

    app = create_app(runs_dir=tmp_path / "runs")
    with TestClient(app) as client:
        for ori, stored_img in transforms.items():
            exif = Image.Exif()
            exif[0x0112] = ori
            buf = io.BytesIO()
            stored_img.save(buf, "JPEG", exif=exif.tobytes(), quality=95)
            payload_bytes = buf.getvalue()

            for pre in ("false", "true"):
                up = client.post(
                    "/api/runs",
                    files={"file": (f"phone_{ori}.jpg", payload_bytes, "image/jpeg")},
                    data={"preprocess": pre, "table_mode": "fast"},
                )
                assert up.status_code == 202
                rid = up.json()["run_id"]
                done = _poll_until_done(client, rid)
                assert done["job"]["status"] == "done", f"ori={ori} pre={pre} failed: {done}"

                el_data = client.get(f"/api/runs/{rid}/elements").json()
                page0 = el_data["pages"][0]
                png_resp = client.get(f"/api/runs/{rid}/pages/1.png")
                assert png_resp.status_code == 200
                with Image.open(io.BytesIO(png_resp.content)) as viewer_im:
                    vw, vh = viewer_im.size
                    gray = np.array(viewer_im.convert("L"))

                assert (int(page0["width"]), int(page0["height"])) == (800, 400)
                assert (vw, vh) == (800, 400)
                if pre == "true":
                    assert page0["rotation_deg"] == 0

                # Verify at least one extracted element's normalized bbox lands on ink pixels in the viewer PNG
                assert len(el_data["elements"]) >= 1
                hit_ink = False
                for el in el_data["elements"]:
                    nx0, ny0, nx1, ny1 = el["bbox"]["norm"]
                    x0 = max(0, int(nx0 * vw))
                    y0 = max(0, int(ny0 * vh))
                    x1 = min(vw, max(x0 + 1, int(nx1 * vw)))
                    y1 = min(vh, max(y0 + 1, int(ny1 * vh)))
                    patch = gray[y0:y1, x0:x1]
                    if patch.size > 0 and int(np.sum(patch < 100)) > 20:
                        hit_ink = True
                        break
                assert hit_ink, f"No element bbox landed on dark text pixels for ori={ori}, pre={pre}"


def test_p1_6_and_p1_7_frontend_contracts(tmp_path: Path) -> None:
    """P1-6 & P1-7: Verify non-destructive polling, stale token guards, dropdown sync, and inspector reset."""
    app = create_app(runs_dir=tmp_path / "runs")
    with TestClient(app) as client:
        app_js = client.get("/static/app.js").text
        viewer_js = client.get("/static/viewer.js").text
        review_js = client.get("/static/review.js").text

        assert "pollRunStatus" in app_js
        assert "_syncRunOptionLabel" in app_js
        assert "_loadToken" in app_js
        assert "updateElements" in viewer_js
        assert "_resetInspector" in viewer_js
        assert "this._resetInspector()" in viewer_js.split("setRun(")[1].split("updateElements(")[0]
        assert "setJobStatus" in review_js
        assert "onRunFinished" in review_js
        assert "_loadToken" in review_js


def test_p1_8_concurrent_template_submission_returns_409(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """P1-8: Submitting a template while the run already has an active job returns 409 Conflict."""
    import threading

    runs_dir = tmp_path / "runs"
    run_id = "p1_8_busy_run"
    run_dir = runs_dir / run_id
    extract_document(
        input_path=synthetic_docs["scanned_png"],
        out_dir=run_dir,
        preprocess=False,
    )
    doc_el = DocumentElements.model_validate_json((run_dir / "elements.json").read_text(encoding="utf-8"))
    el0 = doc_el.elements[0]

    started = threading.Event()
    release = threading.Event()

    def _blocking_ollama(prompt_body: str, spec, **kwargs):
        started.set()
        release.wait(timeout=15.0)
        return (
            [{"requirement": "Voltage", "value": "24 V", "unit": "V", "mandatory": True, "source_element_ids": [el0.id]}],
            {"wall_time_sec": 0.05, "prompt_eval_count": 10, "eval_count": 10, "eval_duration_sec": 0.04, "tokens_per_sec": 250.0},
        )

    app = create_app(runs_dir=runs_dir)
    try:
        with patch("ocrtool.llm.call_ollama_template", side_effect=_blocking_ollama):
            with TestClient(app) as client:
                r1 = client.post(f"/api/runs/{run_id}/templates/compliance_matrix", json={})
                assert r1.status_code == 202
                assert started.wait(timeout=10.0)

                r2 = client.post(f"/api/runs/{run_id}/templates/invoice", json={})
                assert r2.status_code == 409

                release.set()
                done = _poll_until_done(client, run_id)
                assert done["job"]["status"] == "done"

                r3 = client.post(f"/api/runs/{run_id}/templates/invoice", json={})
                assert r3.status_code == 202
                assert _poll_until_done(client, run_id)["job"]["status"] == "done"
    finally:
        release.set()


def test_p2_upload_validation_internal_files_external_cache_and_shutdown(
    tmp_path: Path,
    synthetic_docs: dict[str, Path],
) -> None:
    """P2: Upload page validation, 0.80 threshold, job.json 403, --open cache isolation, upload cap, fast shutdown."""
    import threading

    runs_dir = tmp_path / "runs"
    cli_out = tmp_path / "cli_ext"
    extract_document(
        input_path=synthetic_docs["digital_pdf"],
        out_dir=cli_out,
        preprocess=False,
    )

    app = create_app(runs_dir=runs_dir, open_dir=cli_out, max_upload_bytes=1024)
    pdf_bytes = synthetic_docs["digital_pdf"].read_bytes()
    with TestClient(app) as client:
        # 1. Unified low_conf_threshold == 0.80 in /api/health
        health = client.get("/api/health").json()
        assert health["low_conf_threshold"] == 0.80
        open_id = health["default_open_run_id"]

        # 2. Invalid / out-of-range pages rejected synchronously with 400 without creating a run dir
        before_dirs = {p.name for p in runs_dir.iterdir() if not p.name.startswith("_")} if runs_dir.exists() else set()
        r_bad_pages = client.post(
            "/api/runs",
            files={"file": ("small.pdf", pdf_bytes[:900], "application/pdf")},
            data={"pages": "abc"},
        )
        assert r_bad_pages.status_code == 400
        # Use a full valid PDF on an app without tiny cap to test real PDF page bounds
        after_dirs = {p.name for p in runs_dir.iterdir() if not p.name.startswith("_")} if runs_dir.exists() else set()
        assert before_dirs == after_dirs

        # 3. Upload size cap returns 413 and cleans up _tmp_uploads
        r_too_big = client.post(
            "/api/runs",
            files={"file": ("big.pdf", b"%PDF-1.4\n" + b"0" * 2048, "application/pdf")},
        )
        assert r_too_big.status_code == 413
        tmp_up = runs_dir / "_tmp_uploads"
        assert not tmp_up.exists() or list(tmp_up.iterdir()) == []

        # 4. --open page cache stays under runs_dir/_external_cache/<open_id>/ and not in cli_out
        pg = client.get(f"/api/runs/{open_id}/pages/1.png")
        assert pg.status_code == 200
        assert (runs_dir / "_external_cache" / open_id / "page_1.png").exists()
        assert not (cli_out / "_page_cache").exists()

    # 5. Real PDF pages=abc and pages=99 return 400, and /files/job.json returns 403
    runs_dir2 = tmp_path / "runs2"
    app2 = create_app(runs_dir=runs_dir2)
    with TestClient(app2) as client2:
        r_abc = client2.post(
            "/api/runs",
            files={"file": ("spec.pdf", pdf_bytes, "application/pdf")},
            data={"pages": "abc"},
        )
        assert r_abc.status_code == 400

        r_oob = client2.post(
            "/api/runs",
            files={"file": ("spec.pdf", pdf_bytes, "application/pdf")},
            data={"pages": "99"},
        )
        assert r_oob.status_code == 400

        r_ok = client2.post(
            "/api/runs",
            files={"file": ("spec.pdf", pdf_bytes, "application/pdf")},
            data={"preprocess": "false"},
        )
        assert r_ok.status_code == 202
        rid = r_ok.json()["run_id"]
        assert _poll_until_done(client2, rid)["job"]["status"] == "done"
        assert client2.get(f"/api/runs/{rid}/files/job.json").status_code == 403

        # 6. Fast shutdown cancels queued work and marks active job failed quickly
        started = threading.Event()
        release = threading.Event()
        doc_el = DocumentElements.model_validate_json((runs_dir2 / rid / "elements.json").read_text(encoding="utf-8"))
        el0 = doc_el.elements[0]

        def _slow_ollama(prompt_body: str, spec, **kwargs):
            started.set()
            release.wait(timeout=15.0)
            return (
                [{"requirement": "X", "value": "1", "unit": "", "mandatory": True, "source_element_ids": [el0.id]}],
                {"wall_time_sec": 0.05, "prompt_eval_count": 10, "eval_count": 10, "eval_duration_sec": 0.04, "tokens_per_sec": 250.0},
            )

        try:
            with patch("ocrtool.llm.call_ollama_template", side_effect=_slow_ollama):
                assert client2.post(f"/api/runs/{rid}/templates/compliance_matrix", json={}).status_code == 202
                assert started.wait(timeout=10.0)
                t0 = time.monotonic()
                app2.state.manager.shutdown(wait=False)
                elapsed = time.monotonic() - t0
                assert elapsed < 2.0
                job_after = app2.state.manager.get_job(rid)
                assert job_after.status == "failed"
                assert "Interrupted" in (job_after.error or "")
        finally:
            release.set()


def test_followup_corrupt_pdf_page_png_returns_422(tmp_path: Path) -> None:
    """Requesting /pages/{n}.png on a corrupt PDF returns 422 with a clear message instead of 500."""
    app = create_app(runs_dir=tmp_path / "runs")
    with TestClient(app) as client:
        up = client.post(
            "/api/runs",
            files={"file": ("corrupt.pdf", b"%PDF-1.4\nnot-a-valid-pdf", "application/pdf")},
        )
        assert up.status_code == 202
        rid = up.json()["run_id"]
        assert _poll_until_done(client, rid)["job"]["status"] == "failed"

        r1 = client.get(f"/api/runs/{rid}/pages/1.png")
        assert r1.status_code == 422
        assert "corrupt" in r1.json()["detail"].lower()

        r99 = client.get(f"/api/runs/{rid}/pages/99.png")
        assert r99.status_code == 422
        assert "corrupt" in r99.json()["detail"].lower()


def test_followup_escape_csv_cell_widened_negative_measurements() -> None:
    """escape_csv_cell preserves multi-word unit measurements and unitless ranges while escaping formulas."""
    from ocrtool.spreadsheet import escape_csv_cell

    for safe_val in (
        "-5 V DC",
        "-40 to 85",
        "-40 to +85 °C",
        "-12 V DC to +12 V DC",
        "-20 °C to +60 °C",
        "-5",
        "-3.14%",
    ):
        assert escape_csv_cell(safe_val) == safe_val

    for dangerous in (
        "-1+1",
        "-SUM(A1:A2)",
        "-2+3+cmd|' /C calc'!A0",
        '=HYPERLINK("http://example.com","click")',
        "+1+2",
        "@SUM(A1:A2)",
        "\t=1+1",
        "\r+1",
    ):
        assert escape_csv_cell(dangerous) == "'" + dangerous


def test_csv_exports_write_utf8_bom_and_roundtrip_unicode(tmp_path: Path) -> None:
    """Both template CSV and reviewed CSV start with UTF-8 BOM and preserve °C/µ/Ω."""
    import csv

    from ocrtool.review import export_reviewed_spreadsheet, load_review_state, update_record_review
    from ocrtool.schemas import TemplateOutput, ValidatedTemplateRecord
    from ocrtool.spreadsheet import export_template_spreadsheet

    output = TemplateOutput(
        template="compliance_matrix",
        source_elements_file="elements.json",
        source_file="spec.pdf",
        model="qwen3.5:4b",
        think_enabled=False,
        generated_at="2026-12-02T00:00:00Z",
        timings_sec={"llm_total": 0.1, "validation": 0.01, "total": 0.11},
        llm_calls=[],
        summary={"total": 1, "verified": 1, "unsupported_or_mismatched": 0, "low_confidence_warnings": 0},
        records=[
            ValidatedTemplateRecord(
                row_index=1,
                fields={
                    "requirement": "Operating Temp & Capacitance",
                    "value": "25 °C / 10 µF / 50 Ω",
                    "unit": "°C",
                    "mandatory": True,
                },
                source_element_ids=["E0001"],
                status="verified",
                pages=[1],
            )
        ],
    )
    (tmp_path / "compliance_matrix.json").write_text(output.model_dump_json(indent=2), encoding="utf-8")

    raw_paths = export_template_spreadsheet(output, out_dir=tmp_path, write_xlsx=False, write_csv=True)
    update_record_review(tmp_path, "compliance_matrix", 1, review_status="approved")
    rev_state = load_review_state(tmp_path, "compliance_matrix")
    rev_paths = export_reviewed_spreadsheet(output, rev_state, tmp_path, write_xlsx=False, write_csv=True)

    for key, paths in (("raw", raw_paths), ("reviewed", rev_paths)):
        csv_path = paths["csv"]
        raw_bytes = csv_path.read_bytes()
        assert raw_bytes.startswith(b"\xef\xbb\xbf"), f"{key} CSV missing UTF-8 BOM"
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == 1
        assert "Requirement" in rows[0]
        assert rows[0]["Value"] == "25 °C / 10 µF / 50 Ω"
        assert rows[0]["Unit"] == "°C"
