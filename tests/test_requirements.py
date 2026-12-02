"""Unit tests for validator, resilient Ollama chunking/retry, and live feasibility test."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from ocrtool.extract import extract_document
from ocrtool.llm import (
    DEFAULT_OLLAMA_URL,
    render_validation_report,
    run_requirements_pipeline,
    validate_requirements,
)
from ocrtool.schemas import (
    BBox,
    DocumentElement,
    DocumentElements,
    EngineInfo,
    ExtractedRequirement,
    LlmCallTiming,
    PageInfo,
    RequirementsOutput,
    TableCellMeta,
)


def _ollama_has_qwen_4b() -> bool:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{DEFAULT_OLLAMA_URL}/api/tags")
            resp.raise_for_status()
            models = resp.json().get("models", [])
            return any(m.get("name", "").startswith("qwen3.5:4b") for m in models)
    except Exception:
        return False


def _sample_doc_elements() -> DocumentElements:
    return DocumentElements(
        source_file="synthetic.pdf",
        generated_at="2026-11-26T00:00:00Z",
        engine=EngineInfo(version="2.153.0", preprocessed=True, confidence_tier="docling_cells"),
        pages=[PageInfo(page=1, width=595.0, height=842.0, skew_angle_deg=0.0)],
        timings_sec={"total": 1.0, "sec_per_page": 1.0},
        elements=[
            DocumentElement(
                id="E0001",
                type="heading",
                level=2,
                text="1.2 Technical Specification Matrix",
                page=1,
                bbox=BBox(x0=10, y0=5, x1=200, y1=20, norm=[0.01, 0.01, 0.3, 0.03]),
                ocr_confidence=0.98,
                ocr_confidence_min=0.98,
                text_source="ocr",
                confidence_source="cell_match",
            ),
            DocumentElement(
                id="E0002",
                type="table_cell",
                text="24 V DC ± 10%",
                page=1,
                bbox=BBox(x0=10, y0=25, x1=100, y1=45, norm=[0.01, 0.03, 0.2, 0.05]),
                ocr_confidence=0.95,
                ocr_confidence_min=0.95,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(
                    table_id="T001",
                    row=1,
                    col=1,
                    column_header="Specified Value",
                    row_header="Supply Voltage",
                ),
            ),
            DocumentElement(
                id="E0003",
                type="table_cell",
                text="-20 °C to +60 °C",
                page=1,
                bbox=BBox(x0=10, y0=50, x1=100, y1=70, norm=[0.01, 0.06, 0.2, 0.08]),
                ocr_confidence=0.68,
                ocr_confidence_min=0.68,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(
                    table_id="T001",
                    row=2,
                    col=1,
                    column_header="Specified Value",
                    row_header="Operating Temperature",
                ),
            ),
            DocumentElement(
                id="E0004",
                type="table_cell",
                text="4.5 kg",
                page=1,
                bbox=BBox(x0=10, y0=75, x1=100, y1=95, norm=[0.01, 0.09, 0.2, 0.11]),
                ocr_confidence=0.99,
                ocr_confidence_min=0.99,
                text_source="ocr",
                confidence_source="cell_match",
                table=TableCellMeta(
                    table_id="T001",
                    row=3,
                    col=1,
                    column_header="Specified Value",
                    row_header="Maximum Weight",
                ),
            ),
        ],
    )


def test_validator_statuses_and_decimal_matching() -> None:
    """Cover verified, Decimal equivalence, label_unverified, unit_mismatch, missing_id, value_mismatch, empty_citation."""
    doc_el = _sample_doc_elements()
    raw = [
        ExtractedRequirement(
            requirement="Supply Voltage",
            value="24 V DC +/- 10%",
            unit="V DC",
            source_element_ids=["E0002"],
        ),
        ExtractedRequirement(
            requirement="Operating Temperature",
            value="-20 to 60",
            unit="°C",
            source_element_ids=["E0003"],
        ),
        ExtractedRequirement(
            requirement="Maximum Weight",
            value="4.50 kg",
            unit="kg",
            source_element_ids=["E0004"],
        ),
        ExtractedRequirement(
            requirement="Operating Temperature",
            value="4.5 kg",
            unit="kg",
            source_element_ids=["E0004"],
        ),
        ExtractedRequirement(
            requirement="Maximum Weight",
            value="4.5",
            unit="lb",
            source_element_ids=["E0004"],
        ),
        ExtractedRequirement(
            requirement="Maximum Weight",
            value="4",
            unit="kg",
            source_element_ids=["E0004"],
        ),
        ExtractedRequirement(
            requirement="Operating Temperature",
            value="20 °C",
            unit="°C",
            source_element_ids=["E0003"],
        ),
        ExtractedRequirement(
            requirement="Warranty",
            value="36 months",
            unit="months",
            source_element_ids=["E9999"],
        ),
        ExtractedRequirement(
            requirement="Uncited",
            value="IP66",
            unit="",
            source_element_ids=[],
        ),
    ]

    validated = validate_requirements(raw, doc_el, low_conf_threshold=0.80)
    statuses = [r.status for r in validated]
    assert statuses == [
        "verified",
        "verified",
        "verified",
        "label_unverified",
        "unit_mismatch",
        "value_mismatch",
        "value_mismatch",
        "missing_id",
        "empty_citation",
    ]
    assert validated[0].low_confidence_warning is False
    assert validated[1].low_confidence_warning is True

    report = render_validation_report(
        RequirementsOutput(
            source_elements_file="elements.json",
            model="qwen3.5:4b",
            think_enabled=False,
            generated_at="2026-11-26T00:00:00Z",
            timings_sec={"llm_total": 1.2, "validation": 0.01, "total": 1.21},
            llm_calls=[
                LlmCallTiming(
                    chunk_index=1,
                    pages=[1],
                    chars_sent=120,
                    wall_time_sec=1.2,
                    prompt_eval_count=80,
                    eval_count=40,
                    eval_duration_sec=1.0,
                    tokens_per_sec=40.0,
                    status="ok",
                )
            ],
            summary={
                "total": len(validated),
                "verified": 3,
                "unsupported_or_mismatched": 6,
                "low_confidence_warnings": 1,
                "value_mismatch": 2,
                "unit_mismatch": 1,
                "label_unverified": 1,
                "missing_id": 1,
                "empty_citation": 1,
            },
            requirements=validated,
        ),
        low_conf_threshold=0.80,
    )
    assert "Unsupported or Mismatched Values" in report
    assert "label_unverified" in report
    assert "unit_mismatch" in report
    assert "E9999" in report


def test_resilient_chunking_timeout_split_bad_json_and_connect_error(tmp_path: Path) -> None:
    """Mock httpx to test timeout->split-and-retry, bad JSON->incomplete save, and ConnectError."""
    doc_el = _sample_doc_elements()
    out_dir = tmp_path / "mock_llm"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "elements.json").write_text(doc_el.model_dump_json(indent=2), encoding="utf-8")

    # 1. Timeout on first call -> splits chunk into 2 halves, first half succeeds, second half returns bad JSON twice
    call_counter = {"n": 0}

    class FakeClientTimeoutSplit:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            call_counter["n"] += 1
            n = call_counter["n"]
            req = httpx.Request("POST", url)
            if n == 1:
                raise httpx.ReadTimeout("simulated timeout", request=req)
            if n == 2:
                body = {
                    "message": {
                        "content": (
                            '{"requirements": [{"requirement": "Supply Voltage", '
                            '"value": "24 V DC ± 10%", "unit": "V DC", '
                            '"source_element_ids": ["E0002"]}]}'
                        )
                    },
                    "prompt_eval_count": 200,
                    "eval_count": 40,
                    "eval_duration": 1_000_000_000,
                }
                return httpx.Response(200, json=body, request=req)
            # Calls 3 & 4 return malformed JSON -> retry once then mark failed
            return httpx.Response(
                200,
                json={"message": {"content": "{not-valid-json"}, "prompt_eval_count": 100},
                request=req,
            )

    with patch("ocrtool.llm.httpx.Client", FakeClientTimeoutSplit):
        output, req_path, rep_path = run_requirements_pipeline(out_dir=out_dir)

    assert req_path.exists()
    assert rep_path.exists()
    assert output.incomplete is True
    assert output.summary["verified"] == 1
    assert any(c.status == "failed" for c in output.llm_calls)
    assert any(c.status == "ok" for c in output.llm_calls)
    assert "INCOMPLETE RUN" in rep_path.read_text(encoding="utf-8")

    # 2. Context truncation check + deduplication across chunks
    class FakeClientTruncatedAndDup:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            req = httpx.Request("POST", url)
            # First call reports prompt_eval_count >= num_ctx - 256 -> triggers split
            user_msg = json["messages"][1]["content"]
            if "E0002" in user_msg and "E0004" in user_msg:
                return httpx.Response(
                    200,
                    json={"message": {"content": '{"requirements": []}'}, "prompt_eval_count": 8000},
                    request=req,
                )
            # Both halves return the same duplicate requirement to verify dedup
            dup_content = {
                "requirements": [
                    {
                        "requirement": "Supply Voltage",
                        "value": "24 V DC ± 10%",
                        "unit": "V DC",
                        "source_element_ids": ["E0002"],
                    }
                ]
            }
            return httpx.Response(
                200,
                json={
                    "message": {"content": _json_dumps(dup_content)},
                    "prompt_eval_count": 150,
                    "eval_count": 30,
                    "eval_duration": 1_000_000_000,
                },
                request=req,
            )

    with patch("ocrtool.llm.httpx.Client", FakeClientTruncatedAndDup):
        out_dedup, _, _ = run_requirements_pipeline(out_dir=out_dir, num_ctx=8192)
    assert out_dedup.incomplete is False
    assert out_dedup.summary["total"] == 1

    # 3. ConnectError raises clear RuntimeError
    class FakeClientDown:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            raise httpx.ConnectError("connection refused", request=httpx.Request("POST", url))

    with patch("ocrtool.llm.httpx.Client", FakeClientDown):
        with pytest.raises(RuntimeError, match="Could not connect to local Ollama"):
            run_requirements_pipeline(out_dir=out_dir)


def _json_dumps(obj: dict) -> str:
    return json.dumps(obj)


@pytest.mark.skipif(
    not _ollama_has_qwen_4b(),
    reason="Local Ollama at 127.0.0.1:11434 with qwen3.5:4b is not available",
)
def test_live_ollama_requirements_feasibility(
    synthetic_docs: dict[str, Path],
    tmp_path: Path,
) -> None:
    """End-to-end feasibility test: extract synthetic PDF -> local Ollama qwen3.5:4b -> validate."""
    out_dir = tmp_path / "e2e"
    extract_document(
        input_path=synthetic_docs["scanned_pdf"],
        out_dir=out_dir,
        preprocess=True,
    )

    output, req_path, report_path = run_requirements_pipeline(
        out_dir=out_dir,
        model="qwen3.5:4b",
        think=False,
    )
    assert req_path.exists()
    assert report_path.exists()
    assert output.summary["total"] >= 3
    assert output.summary["verified"] >= 1
    assert len(output.llm_calls) >= 1
    assert output.llm_calls[0].wall_time_sec > 0
