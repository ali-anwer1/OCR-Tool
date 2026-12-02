"""Tests for Commit A: extraction modes, handwriting pipeline, fallback, and schema 1.3."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from typer.testing import CliRunner

from ocrtool.cli import app as cli_app
from ocrtool.extract import extract_document
from ocrtool.handwriting import compute_vision_agreement, norm_for_agreement, resolve_mode
from ocrtool.llm.client import OllamaOutOfMemoryError
from ocrtool.schemas import DocumentElements
from ocrtool.server import create_app


def _make_two_line_png(path: Path) -> Path:
    img = Image.new("RGB", (900, 320), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 40)
    except Exception:
        font = ImageFont.load_default()
    draw.text((60, 55), "VOLTAGE 24 V DC", fill="black", font=font)
    draw.text((60, 185), "CURRENT 2.5 A MAX", fill="black", font=font)
    img.save(path, "PNG")
    return path


def _fake_reader_factory(lines: list[tuple[list[list[float]], str, float]]):
    class _FakeReader:
        def __call__(self, _img):
            return SimpleNamespace(
                boxes=[item[0] for item in lines],
                txts=[item[1] for item in lines],
                scores=[item[2] for item in lines],
            )

    return _FakeReader()


def test_handwriting_line_reading_agreement_and_bbox(tmp_path: Path) -> None:
    """Vision replies become element texts with agreement scoring and source bbox mapping."""
    img_path = _make_two_line_png(tmp_path / "notes.png")
    out_dir = tmp_path / "out_hw"
    fake_reader = _fake_reader_factory(
        [
            ([[60, 50], [420, 50], [420, 105], [60, 105]], "opcode -> instr", 0.91),
            ([[60, 180], [440, 180], [440, 235], [60, 235]], "decode <- fids", 0.88),
        ]
    )
    replies = ["opcode → instruction", "decode ← fields"]
    calls: list[dict] = []

    def _mock_vision(image_b64: str, **kwargs):
        calls.append({"len": len(image_b64), **kwargs})
        idx = len(calls) - 1
        return replies[idx], {"wall_time_sec": 0.1, "eval_count": 5}

    assert norm_for_agreement("opcode → instruction!") == "opcodeinstruction"
    assert compute_vision_agreement("???", "→ ←") == 1.0

    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=fake_reader),
        patch("ocrtool.handwriting.call_ollama_vision", side_effect=_mock_vision),
    ):
        res = extract_document(
            img_path,
            out_dir,
            preprocess=False,
            mode="handwriting",
            vision_model="qwen3.5:2b",
        )

    doc_el: DocumentElements = res["doc_elements"]
    assert doc_el.schema_version == "1.3"
    assert doc_el.engine.mode == "handwriting"
    assert doc_el.engine.confidence_tier == "vision_agreement"
    assert doc_el.engine.notes == []
    assert len(doc_el.pages) == 1
    assert doc_el.pages[0].has_handwriting is True
    assert len(doc_el.elements) == 2

    el0, el1 = doc_el.elements
    assert el0.text == "opcode → instruction"
    assert el0.ocr_text == "opcode -> instr"
    assert el0.text_source == "vision_llm"
    assert el0.confidence_source == "vision_agreement"
    assert el0.is_handwritten is True
    assert el0.vlm_rejected is False
    assert el0.ocr_confidence == compute_vision_agreement("opcode -> instr", "opcode → instruction")
    assert el0.bbox_working is not None
    assert el0.bbox.x0 == pytest.approx(60.0, abs=1.0)
    assert el0.bbox.y0 == pytest.approx(50.0, abs=1.0)

    assert el1.text == "decode ← fields"
    assert "opcode → instruction\ndecode ← fields" == res["markdown"]
    assert (out_dir / "elements.json").exists()
    assert (out_dir / "document.md").exists()
    assert (out_dir / "document.docx").exists()


def test_handwriting_hallucination_guard_rejects_long_and_empty_replies(tmp_path: Path) -> None:
    """Overlong or empty vision replies fall back to OCR text with vlm_rejected=True."""
    img_path = _make_two_line_png(tmp_path / "notes.png")
    out_dir = tmp_path / "out_guard"
    fake_reader = _fake_reader_factory(
        [
            ([[60, 50], [420, 50], [420, 105], [60, 105]], "ok", 0.90),
            ([[60, 180], [440, 180], [440, 235], [60, 235]], "line two", 0.85),
        ]
    )
    replies = iter(["this is a completely hallucinated long sentence with extra words", "   "])

    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=fake_reader),
        patch("ocrtool.handwriting.call_ollama_vision", side_effect=lambda *a, **kw: (next(replies), {})),
    ):
        res = extract_document(img_path, out_dir, preprocess=False, mode="handwriting")

    el0, el1 = res["doc_elements"].elements
    assert el0.text == "ok"
    assert el0.ocr_text == "ok"
    assert el0.vlm_rejected is True
    assert el0.text_source == "vision_llm"
    assert el0.confidence_source == "vision_agreement"

    assert el1.text == "line two"
    assert el1.vlm_rejected is True


def test_handwriting_ollama_down_falls_back_to_rapidocr(tmp_path: Path) -> None:
    """When Ollama is unreachable, handwriting mode finishes cleanly with RapidOCR fallback."""
    img_path = _make_two_line_png(tmp_path / "notes.png")
    out_dir = tmp_path / "out_down"
    fake_reader = _fake_reader_factory(
        [([[60, 50], [420, 50], [420, 105], [60, 105]], "fallback text", 0.77)]
    )

    class _DownClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            raise httpx.ConnectError("Connection refused")

    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=fake_reader),
        patch("ocrtool.llm.client.httpx.Client", _DownClient),
    ):
        res = extract_document(img_path, out_dir, preprocess=False, mode="handwriting")

    doc_el: DocumentElements = res["doc_elements"]
    assert doc_el.engine.confidence_tier == "rapidocr_fallback"
    assert len(doc_el.engine.notes) == 1
    assert "Handwriting model unavailable" in doc_el.engine.notes[0]
    assert len(doc_el.elements) == 1
    el = doc_el.elements[0]
    assert el.text == "fallback text"
    assert el.text_source == "ocr"
    assert el.confidence_source == "rapidocr_fallback"
    assert el.ocr_confidence == pytest.approx(0.77, abs=0.001)


def test_handwriting_oom_stops_calling_vision_model_for_job(tmp_path: Path) -> None:
    """An out-of-memory error disables further vision calls for the remainder of the job."""
    img_path = _make_two_line_png(tmp_path / "notes.png")
    out_dir = tmp_path / "out_oom"
    fake_reader = _fake_reader_factory(
        [
            ([[60, 50], [420, 50], [420, 105], [60, 105]], "line one", 0.81),
            ([[60, 180], [440, 180], [440, 235], [60, 235]], "line two", 0.82),
            ([[60, 250], [440, 250], [440, 290], [60, 290]], "line three", 0.83),
        ]
    )
    call_count = {"n": 0}

    def _oom_vision(*args, **kwargs):
        call_count["n"] += 1
        raise OllamaOutOfMemoryError("unable to allocate Vulkan0 buffer")

    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=fake_reader),
        patch("ocrtool.handwriting.call_ollama_vision", side_effect=_oom_vision),
    ):
        res = extract_document(img_path, out_dir, preprocess=False, mode="handwriting")

    assert call_count["n"] == 1
    doc_el: DocumentElements = res["doc_elements"]
    assert doc_el.engine.confidence_tier == "rapidocr_fallback"
    assert any("out of memory" in n.lower() for n in doc_el.engine.notes)
    assert [el.confidence_source for el in doc_el.elements] == [
        "rapidocr_fallback",
        "rapidocr_fallback",
        "rapidocr_fallback",
    ]


def test_mode_resolution_api_and_cli(tmp_path: Path) -> None:
    """Verify legacy photo->mode derivation, API mode uploads, and CLI --mode forwarding."""
    assert resolve_mode(None, photo=False) == "document"
    assert resolve_mode(None, photo=True) == "photo"
    assert resolve_mode("handwriting", photo=True) == "handwriting"
    assert resolve_mode("document", photo=True) == "document"
    with pytest.raises(ValueError):
        resolve_mode("invalid_mode", photo=False)

    img_path = _make_two_line_png(tmp_path / "sample.png")
    fake_reader = _fake_reader_factory(
        [([[60, 50], [420, 50], [420, 105], [60, 105]], "hello", 0.90)]
    )

    runs_dir = tmp_path / "runs"
    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=fake_reader),
        patch("ocrtool.handwriting.call_ollama_vision", return_value=("hello", {})),
    ):
        app = create_app(runs_dir=runs_dir)
        with TestClient(app) as client:
            r_hw = client.post(
                "/api/runs",
                files={"file": ("hw.png", img_path.read_bytes(), "image/png")},
                data={"mode": "handwriting", "preprocess": "false"},
            )
            assert r_hw.status_code == 202
            rid = r_hw.json()["run_id"]
            assert r_hw.json()["options"]["mode"] == "handwriting"

            deadline = time.monotonic() + 15.0
            payload = {}
            while time.monotonic() < deadline:
                payload = client.get(f"/api/runs/{rid}").json()
                if payload["job"]["status"] in ("done", "failed"):
                    break
                time.sleep(0.05)
            assert payload["job"]["status"] == "done"
            assert payload["engine"]["mode"] == "handwriting"

            with (
                patch("ocrtool.jobs.build_converter", return_value=object()),
                patch("ocrtool.jobs.extract_document") as mock_ext,
            ):
                mock_ext.return_value = {
                    "doc_elements": DocumentElements(
                        source_file="p.png",
                        generated_at="2026-12-02T00:00:00Z",
                        engine={"version": "1", "preprocessed": False, "mode": "photo"},
                        pages=[],
                        timings_sec={},
                        elements=[],
                    ),
                    "markdown": "",
                    "paths": {},
                }
                r_photo = client.post(
                    "/api/runs",
                    files={"file": ("p.png", img_path.read_bytes(), "image/png")},
                    data={"photo": "true", "preprocess": "false"},
                )
                assert r_photo.status_code == 202
                assert r_photo.json()["options"]["mode"] == "photo"
                # Wait briefly so background thread doesn't race with patch exit
                d2 = time.monotonic() + 10.0
                while time.monotonic() < d2:
                    if client.get(f"/api/runs/{r_photo.json()['run_id']}").json()["job"]["status"] in ("done", "failed"):
                        break
                    time.sleep(0.05)

    # CLI --mode check
    runner = CliRunner()
    fake_out = tmp_path / "cli_out"
    fake_doc_el = DocumentElements(
        source_file="sample.png",
        generated_at="2026-12-02T00:00:00Z",
        engine={"version": "1", "preprocessed": False, "mode": "handwriting"},
        pages=[],
        timings_sec={},
        elements=[],
    )
    with patch(
        "ocrtool.cli.extract_document",
        return_value={
            "doc_elements": fake_doc_el,
            "markdown": "",
            "paths": {
                "markdown": fake_out / "document.md",
                "elements": fake_out / "elements.json",
                "docx": fake_out / "document.docx",
            },
        },
    ) as mock_cli_ext:
        res = runner.invoke(
            cli_app,
            ["extract", str(img_path), "--out", str(fake_out), "--mode", "handwriting"],
        )
        assert res.exit_code == 0, res.output
        assert mock_cli_ext.call_args.kwargs["mode"] == "handwriting"


def test_schema_v12_backward_compatible() -> None:
    """Existing 1.2 elements.json payloads load without errors under schema 1.3."""
    legacy_payload = {
        "schema_version": "1.2",
        "source_file": "legacy.pdf",
        "generated_at": "2026-12-01T00:00:00Z",
        "engine": {
            "name": "docling",
            "version": "2.0.0",
            "ocr_engine": "rapidocr-onnxruntime",
            "preprocessed": True,
            "photo_mode": False,
            "table_mode": "fast",
            "confidence_tier": "docling_cells",
        },
        "pages": [
            {
                "page": 1,
                "width": 600.0,
                "height": 800.0,
                "preprocessed": True,
                "rotation_deg": 0,
                "skew_angle_deg": 0.0,
            }
        ],
        "timings_sec": {"total": 1.2},
        "elements": [
            {
                "id": "E0001",
                "type": "paragraph",
                "text": "Sample text",
                "page": 1,
                "bbox": {"x0": 10.0, "y0": 10.0, "x1": 100.0, "y1": 30.0, "norm": [0.1, 0.1, 0.2, 0.2]},
                "ocr_confidence": 0.95,
                "text_source": "ocr",
                "confidence_source": "cell_match",
            }
        ],
    }
    loaded = DocumentElements.model_validate_json(json.dumps(legacy_payload))
    assert loaded.schema_version == "1.2"
    assert loaded.engine.mode == "document"
    assert loaded.engine.notes == []
    assert loaded.elements[0].ocr_text is None
    assert loaded.elements[0].vlm_rejected is False
