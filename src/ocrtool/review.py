"""Human-in-the-loop review state persistence and audited spreadsheet export."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import deque
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from ocrtool.config import DEFAULT_LOW_CONF_THRESHOLD
from ocrtool.schemas import (
    DocumentElements,
    RecordReview,
    RequirementsOutput,
    ReviewStatus,
    ScalarFieldValue,
    TemplateOutput,
    TemplateReviewState,
    ValidatedTemplateRecord,
)
from ocrtool.spreadsheet import (
    _AMBER_FILL,
    _BOLD_FONT,
    _GREEN_FILL,
    _HEADER_FILL,
    _HEADER_FONT,
    _RED_FILL,
    _WARN_FONT,
    _WRAP_TOP,
    _append_safe_xlsx_row,
    _format_cell_value,
    _format_cited_text,
    escape_csv_cell,
    requirements_output_to_template_output,
)
from ocrtool.templates import TemplateSpec, get_template
from ocrtool.utils import _atomic_write_text, _utc_now_iso


def review_state_path(run_dir: Path, template: str) -> Path:
    """Return path to per-template human review override file."""
    get_template(template)
    return run_dir / f"{template}_review.json"


def load_review_state(run_dir: Path, template: str) -> TemplateReviewState:
    """Load <template>_review.json if present, else return an empty review state."""
    path = review_state_path(run_dir, template)
    if not path.exists():
        return TemplateReviewState(template=template)
    return TemplateReviewState.model_validate_json(path.read_text(encoding="utf-8"))


def save_review_state(run_dir: Path, state: TemplateReviewState) -> Path:
    """Atomically persist <template>_review.json."""
    path = review_state_path(run_dir, state.template)
    state.updated_at = _utc_now_iso()
    _atomic_write_text(path, state.model_dump_json(indent=2))
    return path


def load_template_output(run_dir: Path, template: str) -> TemplateOutput:
    """Load <template>.json (or adapt legacy requirements.json for compliance_matrix)."""
    get_template(template)
    tpl_path = run_dir / f"{template}.json"
    if tpl_path.exists():
        return TemplateOutput.model_validate_json(tpl_path.read_text(encoding="utf-8"))

    if template == "compliance_matrix":
        req_path = run_dir / "requirements.json"
        if req_path.exists():
            req_out = RequirementsOutput.model_validate_json(req_path.read_text(encoding="utf-8"))
            source_file = ""
            el_path = run_dir / "elements.json"
            if el_path.exists():
                doc_el = DocumentElements.model_validate_json(el_path.read_text(encoding="utf-8"))
                source_file = doc_el.source_file
            return requirements_output_to_template_output(req_out, source_file=source_file)

    raise FileNotFoundError(f"Template output not found for '{template}' in {run_dir}")


def _normalize_fingerprint_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    return " ".join(str(val).strip().lower().split())


def record_fingerprint(rec: ValidatedTemplateRecord) -> str:
    """Compute a deterministic content+provenance SHA-256 fingerprint for a template record."""
    norm_fields = {
        str(k): _normalize_fingerprint_value(v)
        for k, v in sorted(rec.fields.items(), key=lambda kv: str(kv[0]))
    }
    source_ids = sorted({str(eid).strip() for eid in rec.source_element_ids if str(eid).strip()})
    payload = json.dumps(
        {"fields": norm_fields, "source_element_ids": source_ids},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_meaningful_review(rev: RecordReview) -> bool:
    return rev.review_status != "pending" or bool(rev.edited_fields) or bool(rev.reviewer_note.strip())


def reconcile_review_state(
    output: TemplateOutput,
    review: TemplateReviewState,
) -> tuple[TemplateReviewState, bool]:
    """Re-bind persisted review decisions to new output rows by fingerprint; isolate unmatched ones."""
    fp_to_rows: dict[str, deque[int]] = {}
    for rec in sorted(output.records, key=lambda r: r.row_index):
        fp = record_fingerprint(rec)
        fp_to_rows.setdefault(fp, deque()).append(rec.row_index)

    candidates: list[RecordReview] = [
        rev for _, rev in sorted(review.records.items(), key=lambda kv: kv[0]) if _is_meaningful_review(rev)
    ] + [rev for rev in review.orphaned if _is_meaningful_review(rev)]

    new_records: dict[int, RecordReview] = {}
    new_orphaned: list[RecordReview] = []

    for rev in candidates:
        fp = rev.fingerprint.strip()
        row_queue = fp_to_rows.get(fp) if fp else None
        if row_queue:
            new_row = row_queue.popleft()
            new_records[new_row] = rev.model_copy(update={"row_index": new_row})
        else:
            new_orphaned.append(rev.model_copy())

    changed = (new_records != review.records) or (new_orphaned != review.orphaned)
    reconciled = TemplateReviewState(
        schema_version=review.schema_version,
        template=review.template,
        updated_at=review.updated_at,
        records=new_records,
        orphaned=new_orphaned,
    )
    return reconciled, changed


def _append_orphans_to_report(run_dir: Path, template: str, orphaned: list[RecordReview]) -> None:
    if not orphaned:
        return
    report_path = run_dir / f"{template}_report.md"
    if not report_path.exists():
        return
    raw = report_path.read_text(encoding="utf-8")
    if "## Orphaned Review Decisions" in raw:
        return
    n = len(orphaned)
    noun = "decision" if n == 1 else "decisions"
    verb = "matches" if n == 1 else "match"
    lines = [
        "",
        "## Orphaned Review Decisions",
        "",
        f"> **Warning:** {n} earlier review {noun} no longer {verb} any row after template re-run.",
        "",
        "| Previous Row | Review Status | Reviewer Note | Original Fields | Edited Fields |",
        "| --- | --- | --- | --- | --- |",
    ]
    for rev in orphaned:
        orig = "; ".join(f"{k}={_format_cell_value(v)}" for k, v in rev.original_fields.items()) or "-"
        edits = "; ".join(f"{k}={_format_cell_value(v)}" for k, v in rev.edited_fields.items()) or "-"
        note = rev.reviewer_note or "-"
        lines.append(
            f"| {rev.row_index} | {rev.review_status} | {note.replace('|', '\\|')} | {orig.replace('|', '\\|')} | {edits.replace('|', '\\|')} |"
        )
    report_path.write_text(raw.rstrip() + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def reconcile_and_save_review_state(
    run_dir: Path,
    template: str,
    output: TemplateOutput | None = None,
) -> TemplateReviewState:
    """Load, reconcile, and persist review state when a review file exists for template."""
    if not review_state_path(run_dir, template).exists():
        return TemplateReviewState(template=template)
    resolved_output = output if output is not None else load_template_output(run_dir, template)
    state = load_review_state(run_dir, template)
    reconciled, changed = reconcile_review_state(resolved_output, state)
    if changed:
        save_review_state(run_dir, reconciled)
    if reconciled.orphaned:
        _append_orphans_to_report(run_dir, template, reconciled.orphaned)
    return reconciled


def update_record_review(
    run_dir: Path,
    template: str,
    row_index: int,
    *,
    review_status: ReviewStatus | None = None,
    edited_fields: dict[str, ScalarFieldValue] | None = None,
    reviewer_note: str | None = None,
    reset: bool = False,
) -> tuple[TemplateReviewState, RecordReview]:
    """Validate and persist a human review update for a single record row."""
    spec = get_template(template)
    output = load_template_output(run_dir, template)
    valid_row_indices = {r.row_index for r in output.records}
    if row_index not in valid_row_indices:
        raise KeyError(f"Row index {row_index} not found in template '{template}'")

    valid_keys = {k for k, _ in spec.columns}
    if edited_fields is not None:
        unknown_keys = sorted(set(edited_fields.keys()) - valid_keys)
        if unknown_keys:
            raise ValueError(f"Unknown field(s) for template '{template}': {', '.join(unknown_keys)}")
        for k, v in edited_fields.items():
            if v is not None and not isinstance(v, (str, int, float, bool)):
                raise ValueError(
                    f"Invalid non-scalar value for field '{k}': expected str, int, float, bool, or null"
                )

    state, _ = reconcile_review_state(output, load_review_state(run_dir, template))
    now_iso = _utc_now_iso()

    if reset:
        state.records.pop(row_index, None)
        save_review_state(run_dir, state)
        return state, RecordReview(row_index=row_index, review_status="pending", updated_at=now_iso)

    existing = state.records.get(row_index)
    merged_edits = dict(existing.edited_fields) if existing else {}
    raw_rec = next(r for r in output.records if r.row_index == row_index)

    if edited_fields is not None:
        for key, val in edited_fields.items():
            if val == raw_rec.fields.get(key):
                merged_edits.pop(key, None)
            else:
                merged_edits[key] = val

    next_note = reviewer_note if reviewer_note is not None else (existing.reviewer_note if existing else "")

    if review_status is not None:
        next_status: ReviewStatus = review_status
    elif merged_edits:
        if existing and existing.review_status in ("approved", "rejected"):
            next_status = existing.review_status
        else:
            next_status = "edited"
    elif existing is not None:
        next_status = "pending" if existing.review_status == "edited" else existing.review_status
    else:
        next_status = "pending"

    updated = RecordReview(
        row_index=row_index,
        review_status=next_status,
        edited_fields=merged_edits,
        reviewer_note=next_note,
        updated_at=now_iso,
        fingerprint=record_fingerprint(raw_rec),
        original_fields=dict(raw_rec.fields),
        original_source_element_ids=list(raw_rec.source_element_ids),
    )
    if not _is_meaningful_review(updated):
        state.records.pop(row_index, None)
    else:
        state.records[row_index] = updated
    save_review_state(run_dir, state)
    return state, updated


def merge_template_with_review(
    output: TemplateOutput,
    review: TemplateReviewState,
    spec: TemplateSpec | None = None,
) -> dict[str, Any]:
    """Merge immutable TemplateOutput with persisted review overrides for UI display."""
    resolved_spec = spec if spec is not None else get_template(output.template)
    reconciled, _ = reconcile_review_state(output, review)
    merged_records: list[dict[str, Any]] = []
    counts: dict[str, int] = {
        "approved": 0,
        "edited": 0,
        "rejected": 0,
        "pending": 0,
        "needs_review": 0,
        "orphaned": len(reconciled.orphaned),
    }

    for rec in output.records:
        fp = record_fingerprint(rec)
        rev = reconciled.records.get(rec.row_index)
        r_status: ReviewStatus = rev.review_status if rev else "pending"
        edits = dict(rev.edited_fields) if rev else {}
        note = rev.reviewer_note if rev else ""
        updated_at = rev.updated_at if rev else ""

        effective_fields = dict(rec.fields)
        effective_fields.update(edits)

        counts[r_status] = counts.get(r_status, 0) + 1
        if r_status == "pending" and (rec.status != "verified" or rec.low_confidence_warning):
            counts["needs_review"] += 1

        merged_records.append(
            {
                "row_index": rec.row_index,
                "fingerprint": fp,
                "fields": effective_fields,
                "raw_fields": dict(rec.fields),
                "effective_fields": effective_fields,
                "edited_fields": edits,
                "review_status": r_status,
                "reviewer_note": note,
                "updated_at": updated_at,
                "source_element_ids": list(rec.source_element_ids),
                "status": rec.status,
                "issues": list(rec.issues),
                "pages": list(rec.pages),
                "bboxes": list(rec.bboxes),
                "min_ocr_confidence": rec.min_ocr_confidence,
                "low_confidence_warning": rec.low_confidence_warning,
                "cited_texts": dict(rec.cited_texts),
                "crop_file": rec.crop_file,
            }
        )

    summary = dict(output.summary)
    summary.update(counts)

    return {
        "schema_version": output.schema_version,
        "template": output.template,
        "display_name": resolved_spec.display_name,
        "columns": [{"key": k, "label": lbl} for k, lbl in resolved_spec.columns],
        "source_elements_file": output.source_elements_file,
        "source_file": output.source_file,
        "model": output.model,
        "think_enabled": output.think_enabled,
        "num_ctx": output.num_ctx,
        "incomplete": output.incomplete,
        "generated_at": output.generated_at,
        "review_updated_at": reconciled.updated_at,
        "timings_sec": dict(output.timings_sec),
        "header": output.header,
        "summary": summary,
        "records": merged_records,
        "orphaned_reviews": [r.model_dump() for r in reconciled.orphaned],
    }


def _format_original_changes(raw_fields: dict[str, Any], edited_fields: dict[str, Any]) -> str:
    if not edited_fields:
        return ""
    parts: list[str] = []
    for key, new_val in edited_fields.items():
        old_val = _format_cell_value(raw_fields.get(key, ""))
        parts.append(f"{key}: {old_val} -> {_format_cell_value(new_val)}")
    return "; ".join(parts)


def export_reviewed_spreadsheet(
    output: TemplateOutput,
    review: TemplateReviewState,
    out_dir: Path,
    *,
    spec: TemplateSpec | None = None,
    write_xlsx: bool = True,
    write_csv: bool = True,
    low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
) -> dict[str, Path]:
    """Write <template>_reviewed.xlsx and/or <template>_reviewed.csv with audit columns."""
    resolved_spec = spec if spec is not None else get_template(output.template)
    merged = merge_template_with_review(output, review, spec=resolved_spec)
    stem = f"{output.template}_reviewed"
    out_dir.mkdir(parents=True, exist_ok=True)

    has_crops = any(r.get("crop_file") is not None for r in merged["records"])
    headers = [hdr for _, hdr in resolved_spec.columns] + [
        "Review Status",
        "Reviewer Note",
        "Original Value",
        "Validation Status",
        "Pages",
        "Source IDs",
        "Min OCR Conf",
        "Issues",
        "Cited Source Text",
    ]
    if has_crops:
        headers.append("Crop File")

    rows: list[list[Any]] = []
    for rec in merged["records"]:
        eff = rec["effective_fields"]
        row: list[Any] = [_format_cell_value(eff.get(key, "")) for key, _ in resolved_spec.columns]
        row.extend(
            [
                rec["review_status"],
                rec["reviewer_note"],
                _format_original_changes(rec["raw_fields"], rec["edited_fields"]),
                rec["status"],
                ", ".join(str(p) for p in rec["pages"]),
                ", ".join(rec["source_element_ids"]),
                round(rec["min_ocr_confidence"], 4) if rec["min_ocr_confidence"] is not None else "",
                "; ".join(rec["issues"]),
                _format_cited_text(rec["cited_texts"]),
            ]
        )
        if has_crops:
            row.append(rec.get("crop_file") or "")
        rows.append(row)

    written: dict[str, Path] = {}

    if write_csv:
        csv_path = out_dir / f"{stem}.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow([escape_csv_cell(h) for h in headers])
            for row in rows:
                writer.writerow([escape_csv_cell(v) for v in row])
        written["csv"] = csv_path

    if write_xlsx:
        xlsx_path = out_dir / f"{stem}.xlsx"
        wb = Workbook()

        ws = wb.active
        ws.title = "Extracted"
        _append_safe_xlsx_row(ws, headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL
            cell.alignment = _WRAP_TOP

        base_cols = len(resolved_spec.columns)
        review_col_idx = base_cols + 1
        val_status_col_idx = base_cols + 4
        conf_col_idx = base_cols + 7

        for r_idx, (rec, row_vals) in enumerate(zip(merged["records"], rows), start=2):
            _append_safe_xlsx_row(ws, row_vals)
            for c_idx in range(1, len(headers) + 1):
                ws.cell(row=r_idx, column=c_idx).alignment = _WRAP_TOP

            r_status = rec["review_status"]
            if r_status in ("approved", "edited"):
                ws.cell(row=r_idx, column=review_col_idx).fill = _GREEN_FILL
            elif r_status == "rejected":
                ws.cell(row=r_idx, column=review_col_idx).fill = _RED_FILL
            else:
                ws.cell(row=r_idx, column=review_col_idx).fill = _AMBER_FILL

            min_conf = rec["min_ocr_confidence"]
            if rec["status"] != "verified":
                v_fill = _RED_FILL
            elif rec["low_confidence_warning"] or (min_conf is not None and min_conf < low_conf_threshold):
                v_fill = _AMBER_FILL
            else:
                v_fill = _GREEN_FILL

            ws.cell(row=r_idx, column=val_status_col_idx).fill = v_fill
            if rec["low_confidence_warning"] or rec["status"] != "verified":
                ws.cell(row=r_idx, column=conf_col_idx).fill = v_fill

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

        for col_idx in range(1, len(headers) + 1):
            col_letter = get_column_letter(col_idx)
            max_len = max(
                (len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(1, len(rows) + 2)),
                default=10,
            )
            ws.column_dimensions[col_letter].width = min(48, max(12, max_len + 3))

        meta_ws = wb.create_sheet(title="Run Metadata")
        if output.incomplete:
            _append_safe_xlsx_row(
                meta_ws,
                [
                    "INCOMPLETE RUN",
                    "One or more LLM chunks failed; results reflect partial extraction.",
                ],
            )
            for c_idx in (1, 2):
                c = meta_ws.cell(row=1, column=c_idx)
                c.fill = _RED_FILL
                c.font = _WARN_FONT

        summary = merged["summary"]
        meta_rows = [
            ("Source File", output.source_file or output.source_elements_file),
            ("Source Elements File", output.source_elements_file),
            ("Template", output.template),
            ("Model", output.model),
            ("Schema Version", output.schema_version),
            ("Generated At", output.generated_at),
            ("Review Updated At", merged.get("review_updated_at") or "-"),
            ("Incomplete", "yes" if output.incomplete else "no"),
            ("Total Records", summary.get("total", len(output.records))),
            ("Verified", summary.get("verified", 0)),
            ("Approved", summary.get("approved", 0)),
            ("Edited", summary.get("edited", 0)),
            ("Rejected", summary.get("rejected", 0)),
            ("Pending", summary.get("pending", 0)),
            ("Orphaned Reviews", summary.get("orphaned", 0)),
        ]
        for k, v in meta_rows:
            _append_safe_xlsx_row(meta_ws, [k, v])
            meta_ws.cell(row=meta_ws.max_row, column=1).font = _BOLD_FONT

        _append_safe_xlsx_row(meta_ws, [])
        _append_safe_xlsx_row(
            meta_ws,
            [
                "Chunk",
                "Pages",
                "Chars Sent",
                "Status",
                "Wall Time (s)",
                "Prompt Tokens",
                "Output Tokens",
                "Tokens/s",
                "Error",
            ],
        )
        hdr_row = meta_ws.max_row
        for c_idx in range(1, 10):
            cell = meta_ws.cell(row=hdr_row, column=c_idx)
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL

        for call in output.llm_calls:
            _append_safe_xlsx_row(
                meta_ws,
                [
                    call.chunk_index,
                    ", ".join(str(p) for p in call.pages),
                    call.chars_sent,
                    call.status,
                    call.wall_time_sec,
                    call.prompt_eval_count,
                    call.eval_count,
                    call.tokens_per_sec,
                    call.error or "-",
                ],
            )
            if call.status != "ok":
                meta_ws.cell(row=meta_ws.max_row, column=4).fill = _RED_FILL

        for col_idx in range(1, 10):
            col_letter = get_column_letter(col_idx)
            max_len = max(
                (
                    len(str(meta_ws.cell(row=r, column=col_idx).value or ""))
                    for r in range(1, meta_ws.max_row + 1)
                ),
                default=10,
            )
            meta_ws.column_dimensions[col_letter].width = min(56, max(12, max_len + 3))

        orphaned_reviews = merged.get("orphaned_reviews") or []
        if orphaned_reviews:
            orp_ws = wb.create_sheet(title="Orphaned Reviews")
            orp_headers = [
                "Previous Row #",
                "Review Status",
                "Reviewer Note",
                "Original Fields",
                "Edited Fields",
                "Original Source IDs",
                "Fingerprint",
                "Updated At",
            ]
            _append_safe_xlsx_row(orp_ws, orp_headers)
            for col_idx in range(1, len(orp_headers) + 1):
                c = orp_ws.cell(row=1, column=col_idx)
                c.font = _HEADER_FONT
                c.fill = _HEADER_FILL
                c.alignment = _WRAP_TOP

            for rev in orphaned_reviews:
                orig_str = "; ".join(
                    f"{k}: {_format_cell_value(v)}" for k, v in (rev.get("original_fields") or {}).items()
                )
                edit_str = "; ".join(
                    f"{k}: {_format_cell_value(v)}" for k, v in (rev.get("edited_fields") or {}).items()
                )
                row_num = _append_safe_xlsx_row(
                    orp_ws,
                    [
                        rev.get("row_index", ""),
                        rev.get("review_status", ""),
                        rev.get("reviewer_note", ""),
                        orig_str,
                        edit_str,
                        ", ".join(rev.get("original_source_element_ids") or []),
                        rev.get("fingerprint", ""),
                        rev.get("updated_at", ""),
                    ],
                )
                for col_idx in range(1, len(orp_headers) + 1):
                    orp_ws.cell(row=row_num, column=col_idx).alignment = _WRAP_TOP

            for col_idx in range(1, len(orp_headers) + 1):
                col_letter = get_column_letter(col_idx)
                max_len = max(
                    (
                        len(str(orp_ws.cell(row=r, column=col_idx).value or ""))
                        for r in range(1, orp_ws.max_row + 1)
                    ),
                    default=10,
                )
                orp_ws.column_dimensions[col_letter].width = min(56, max(12, max_len + 3))

        wb.save(str(xlsx_path))
        written["xlsx"] = xlsx_path

    return written
