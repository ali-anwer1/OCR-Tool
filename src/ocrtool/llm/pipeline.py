"""Chunked Ollama extraction and validation pipelines."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ocrtool.crops import generate_record_crops, resolve_source_file
from ocrtool.config import (
    DEFAULT_LOW_CONF_THRESHOLD,
    DEFAULT_MAX_CHARS_PER_CALL,
    DEFAULT_MAX_UNITS_PER_CALL,
    DEFAULT_MODEL,
    DEFAULT_NUM_CTX,
    DEFAULT_OLLAMA_URL,
    DEFAULT_TIMEOUT_SEC,
)
from ocrtool.llm.chunking import _split_chunk_prompt, chunk_elements_by_page
from ocrtool.llm.client import OllamaRequestError, OllamaResponseError, OllamaTimeoutError
from ocrtool.llm.reports import render_template_report, render_validation_report
from ocrtool.schemas import (
    DocumentElements,
    ExtractedRequirement,
    LlmCallTiming,
    RequirementsOutput,
    TemplateOutput,
    ValidatedRequirement,
)
from ocrtool.spreadsheet import (
    export_template_spreadsheet,
    requirements_output_to_template_output,
)
from ocrtool.templates import COMPLIANCE_SCHEMA, TemplateSpec, get_template

REQUIREMENTS_JSON_SCHEMA = COMPLIANCE_SCHEMA


def validate_requirements(
    raw_reqs: list[ExtractedRequirement],
    doc_elements: DocumentElements,
    low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
) -> list[ValidatedRequirement]:
    """Deterministically verify cited IDs, value presence, unit match, and label grounding."""
    spec = get_template("compliance_matrix")
    raw_dicts = [req.model_dump() for req in raw_reqs]
    records, _ = spec.validate_records(raw_dicts, doc_elements, low_conf_threshold)

    validated: list[ValidatedRequirement] = []
    for rec in records:
        validated.append(
            ValidatedRequirement(
                requirement=str(rec.fields.get("requirement", "")),
                value=str(rec.fields.get("value", "")),
                unit=str(rec.fields.get("unit", "")),
                mandatory=rec.fields.get("mandatory"),
                source_element_ids=list(rec.source_element_ids),
                status=rec.status,
                issues=list(rec.issues),
                pages=list(rec.pages),
                bboxes=list(rec.bboxes),
                min_ocr_confidence=rec.min_ocr_confidence,
                low_confidence_warning=rec.low_confidence_warning,
                cited_texts=dict(rec.cited_texts),
                crop_file=rec.crop_file,
            )
        )
    return validated


def _dedup_raw_items(raw_items: list[dict[str, Any]], spec: TemplateSpec) -> list[dict[str, Any]]:
    seen: set[tuple] = set()
    deduped: list[dict[str, Any]] = []
    for item in raw_items:
        key = spec.dedup_key(item)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _run_chunked_ollama_extraction(
    doc_elements: DocumentElements,
    spec: TemplateSpec,
    *,
    model: str,
    ollama_url: str,
    think: bool,
    max_chars_per_call: int,
    max_units_per_call: int,
    timeout_sec: float,
    num_ctx: int,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[dict[str, Any]], list[LlmCallTiming], float, bool]:
    """Run resilient chunked Ollama extraction with split-and-retry and deduplication."""
    import ocrtool.llm as _llm_pkg

    initial_chunks = chunk_elements_by_page(
        doc_elements.elements,
        max_chars_per_call=max_chars_per_call,
        max_units_per_call=max_units_per_call,
    )
    queue: deque[tuple[list[int], str, bool]] = deque(
        (pages, body, True) for pages, body in initial_chunks
    )

    raw_items: list[dict[str, Any]] = []
    llm_calls: list[LlmCallTiming] = []
    llm_total = 0.0
    incomplete = False
    call_idx = 0
    completed_calls = 0

    while queue:
        pages, prompt_body, can_retry = queue.popleft()
        call_idx += 1
        if on_progress is not None:
            on_progress(
                completed_calls,
                completed_calls + len(queue) + 1,
                f"Chunk {call_idx} (pages {pages})",
            )
        t_call_start = time.perf_counter()
        try:
            chunk_items, telemetry = _llm_pkg.call_ollama_template(
                prompt_body=prompt_body,
                spec=spec,
                model=model,
                ollama_url=ollama_url,
                think=think,
                timeout_sec=timeout_sec,
                num_ctx=num_ctx,
            )
            raw_items.extend(chunk_items)
            llm_total += telemetry["wall_time_sec"]
            llm_calls.append(
                LlmCallTiming(
                    chunk_index=call_idx,
                    pages=pages,
                    chars_sent=len(prompt_body),
                    status="ok",
                    **telemetry,
                )
            )
            completed_calls += 1
            if on_progress is not None:
                on_progress(
                    completed_calls,
                    completed_calls + len(queue),
                    f"Completed chunk {call_idx} (pages {pages})",
                )
        except OllamaTimeoutError as exc:
            elapsed = round(time.perf_counter() - t_call_start, 4)
            llm_total += elapsed
            llm_calls.append(
                LlmCallTiming(
                    chunk_index=call_idx,
                    pages=pages,
                    chars_sent=len(prompt_body),
                    wall_time_sec=elapsed,
                    status="failed",
                    error=str(exc),
                )
            )
            if can_retry:
                split = _split_chunk_prompt(prompt_body)
                if split is not None:
                    queue.appendleft((pages, split[1], False))
                    queue.appendleft((pages, split[0], False))
                else:
                    queue.appendleft((pages, prompt_body, False))
            else:
                incomplete = True
        except (OllamaRequestError, OllamaResponseError) as exc:
            elapsed = round(time.perf_counter() - t_call_start, 4)
            llm_total += elapsed
            llm_calls.append(
                LlmCallTiming(
                    chunk_index=call_idx,
                    pages=pages,
                    chars_sent=len(prompt_body),
                    wall_time_sec=elapsed,
                    status="failed",
                    error=str(exc),
                )
            )
            if can_retry:
                if "truncated" in str(exc).lower():
                    split = _split_chunk_prompt(prompt_body)
                    if split is not None:
                        queue.appendleft((pages, split[1], False))
                        queue.appendleft((pages, split[0], False))
                        continue
                queue.appendleft((pages, prompt_body, False))
            else:
                incomplete = True

    return _dedup_raw_items(raw_items, spec), llm_calls, llm_total, incomplete


def _compute_status_summary(records: list[Any]) -> dict[str, int]:
    status_counts = {
        s: sum(1 for r in records if r.status == s)
        for s in (
            "verified",
            "missing_id",
            "empty_citation",
            "value_mismatch",
            "unit_mismatch",
            "label_unverified",
        )
    }
    verified_count = status_counts["verified"]
    unsupported_count = len(records) - verified_count
    low_conf_count = sum(1 for r in records if r.low_confidence_warning)
    return {
        "total": len(records),
        "verified": verified_count,
        "unsupported_or_mismatched": unsupported_count,
        "low_confidence_warnings": low_conf_count,
        **status_counts,
    }


def run_template_pipeline(
    out_dir: Path,
    template_name: str = "compliance_matrix",
    *,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    think: bool = False,
    max_chars_per_call: int = DEFAULT_MAX_CHARS_PER_CALL,
    max_units_per_call: int = DEFAULT_MAX_UNITS_PER_CALL,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    num_ctx: int = DEFAULT_NUM_CTX,
    low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
    write_xlsx: bool = True,
    write_csv: bool = True,
    crops: bool = False,
    source_path: Path | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[TemplateOutput, dict[str, Path]]:
    """Run pluggable template LLM extraction, validation, crops, and Excel/CSV export."""
    spec = get_template(template_name)
    t_total_start = time.perf_counter()
    elements_path = out_dir / "elements.json"
    if not elements_path.exists():
        raise FileNotFoundError(f"Missing elements.json at: {elements_path}")

    doc_elements = DocumentElements.model_validate_json(
        elements_path.read_text(encoding="utf-8")
    )

    deduped_items, llm_calls, llm_total, incomplete = _run_chunked_ollama_extraction(
        doc_elements,
        spec,
        model=model,
        ollama_url=ollama_url,
        think=think,
        max_chars_per_call=max_chars_per_call,
        max_units_per_call=max_units_per_call,
        timeout_sec=timeout_sec,
        num_ctx=num_ctx,
        on_progress=on_progress,
    )

    t_val_start = time.perf_counter()
    records, header_summary = spec.validate_records(
        deduped_items,
        doc_elements,
        low_conf_threshold,
    )
    val_sec = round(time.perf_counter() - t_val_start, 4)

    if crops:
        resolved_src = resolve_source_file(out_dir, doc_elements, explicit_source=source_path)
        generate_record_crops(
            resolved_src,
            doc_elements,
            records,
            out_dir,
            prefix=spec.name,
        )

    total_sec = round(time.perf_counter() - t_total_start, 4)
    output = TemplateOutput(
        template=spec.name,
        source_elements_file=elements_path.name,
        source_file=doc_elements.source_file,
        model=model,
        think_enabled=think,
        num_ctx=num_ctx,
        incomplete=incomplete,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        timings_sec={
            "llm_total": round(llm_total, 4),
            "validation": val_sec,
            "total": total_sec,
        },
        llm_calls=llm_calls,
        summary=_compute_status_summary(records),
        header=header_summary,
        records=records,
    )

    json_path = out_dir / f"{spec.name}.json"
    report_path = out_dir / f"{spec.name}_report.md"
    json_path.write_text(output.model_dump_json(indent=2), encoding="utf-8")
    report_path.write_text(
        render_template_report(output, spec=spec, low_conf_threshold=low_conf_threshold),
        encoding="utf-8",
    )

    paths: dict[str, Path] = {"json": json_path, "report": report_path}
    if write_xlsx or write_csv:
        sheet_paths = export_template_spreadsheet(
            output,
            spec=spec,
            out_dir=out_dir,
            write_xlsx=write_xlsx,
            write_csv=write_csv,
            low_conf_threshold=low_conf_threshold,
            include_crop_col=crops,
        )
        paths.update(sheet_paths)
    if crops:
        paths["crops_dir"] = out_dir / "crops"

    return output, paths


def run_requirements_pipeline(
    out_dir: Path,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    think: bool = False,
    max_chars_per_call: int = DEFAULT_MAX_CHARS_PER_CALL,
    max_units_per_call: int = DEFAULT_MAX_UNITS_PER_CALL,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    num_ctx: int = DEFAULT_NUM_CTX,
    low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
    *,
    write_xlsx: bool = False,
    write_csv: bool = False,
    crops: bool = False,
    source_path: Path | None = None,
) -> tuple[RequirementsOutput, Path, Path]:
    """Run LLM extraction + deterministic validation on <out_dir>/elements.json."""
    spec = get_template("compliance_matrix")
    t_total_start = time.perf_counter()
    elements_path = out_dir / "elements.json"
    if not elements_path.exists():
        raise FileNotFoundError(f"Missing elements.json at: {elements_path}")

    doc_elements = DocumentElements.model_validate_json(
        elements_path.read_text(encoding="utf-8")
    )

    deduped_items, llm_calls, llm_total, incomplete = _run_chunked_ollama_extraction(
        doc_elements,
        spec,
        model=model,
        ollama_url=ollama_url,
        think=think,
        max_chars_per_call=max_chars_per_call,
        max_units_per_call=max_units_per_call,
        timeout_sec=timeout_sec,
        num_ctx=num_ctx,
    )

    deduped_reqs = [ExtractedRequirement.model_validate(item) for item in deduped_items]

    t_val_start = time.perf_counter()
    validated = validate_requirements(
        raw_reqs=deduped_reqs,
        doc_elements=doc_elements,
        low_conf_threshold=low_conf_threshold,
    )
    val_sec = round(time.perf_counter() - t_val_start, 4)

    if crops:
        resolved_src = resolve_source_file(out_dir, doc_elements, explicit_source=source_path)
        generate_record_crops(
            resolved_src,
            doc_elements,
            validated,
            out_dir,
            prefix="req",
        )

    total_sec = round(time.perf_counter() - t_total_start, 4)
    output = RequirementsOutput(
        source_elements_file=str(elements_path.name),
        model=model,
        think_enabled=think,
        num_ctx=num_ctx,
        incomplete=incomplete,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        timings_sec={
            "llm_total": round(llm_total, 4),
            "validation": val_sec,
            "total": total_sec,
        },
        llm_calls=llm_calls,
        summary=_compute_status_summary(validated),
        requirements=validated,
    )

    req_json_path = out_dir / "requirements.json"
    report_md_path = out_dir / "validation_report.md"
    req_json_path.write_text(output.model_dump_json(indent=2), encoding="utf-8")
    report_md_path.write_text(
        render_validation_report(output, low_conf_threshold=low_conf_threshold),
        encoding="utf-8",
    )

    if write_xlsx or write_csv:
        tpl_out = requirements_output_to_template_output(output, source_file=doc_elements.source_file)
        export_template_spreadsheet(
            tpl_out,
            spec=spec,
            out_dir=out_dir,
            write_xlsx=write_xlsx,
            write_csv=write_csv,
            low_conf_threshold=low_conf_threshold,
            file_stem="requirements",
            include_crop_col=crops,
        )

    return output, req_json_path, report_md_path
