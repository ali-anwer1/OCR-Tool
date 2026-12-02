"""Excel (.xlsx) and CSV export for extracted templates and requirements."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ocrtool.config import DEFAULT_LOW_CONF_THRESHOLD
from ocrtool.schemas import RequirementsOutput, TemplateOutput, ValidatedTemplateRecord
from ocrtool.templates import TemplateSpec, get_template

_HEADER_FILL = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
_GREEN_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
_AMBER_FILL = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
_RED_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

_HEADER_FONT = Font(bold=True, color="1F2328")
_BOLD_FONT = Font(bold=True)
_WARN_FONT = Font(bold=True, color="9C0006")
_WRAP_TOP = Alignment(wrap_text=True, vertical="top")


_UNIT_WORD = r"(?:(?!to\b)(?:°[CFK]?|[%A-Za-zµμΩ][A-Za-z0-9µμΩ/°²³]*))"
_UNIT_PHRASE = rf"{_UNIT_WORD}(?:\s+{_UNIT_WORD}){{0,3}}"
_SAFE_NEGATIVE_MEASUREMENT_RE = re.compile(
    rf"^-\d+(?:\.\d+)?(?:\s*{_UNIT_PHRASE})?(?:\s+to\s+[+-]?\d+(?:\.\d+)?(?:\s*{_UNIT_PHRASE})?)?$"
)


def escape_csv_cell(val: Any) -> Any:
    """Escape formula-like string prefixes for CSV while preserving plain negative measurements."""
    if not isinstance(val, str) or val == "":
        return val
    if val[0] in ("=", "+", "@", "\t", "\r"):
        return "'" + val
    if val[0] == "-":
        if _SAFE_NEGATIVE_MEASUREMENT_RE.match(val.strip()):
            return val
        return "'" + val
    return val


def _append_safe_xlsx_row(ws: Any, values: list[Any]) -> int:
    """Append a row to an openpyxl worksheet, forcing all strings to data_type='s'."""
    if ws.max_row == 1 and ws.max_column == 1 and ws.cell(1, 1).value is None:
        row_idx = 1
    else:
        row_idx = ws.max_row + 1
    for col_idx, val in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx)
        if isinstance(val, str):
            cell.value = val
            cell.data_type = "s"
        else:
            cell.value = val
    return row_idx


def _format_cell_value(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "yes" if val else "no"
    if isinstance(val, (str, int, float)):
        return val
    return str(val)


def _format_cited_text(cited_texts: dict[str, str]) -> str:
    return " | ".join(f"[{eid}] {txt}" for eid, txt in cited_texts.items())


def requirements_output_to_template_output(
    req_output: RequirementsOutput,
    source_file: str = "",
) -> TemplateOutput:
    """Adapt a legacy RequirementsOutput into TemplateOutput for unified spreadsheet export."""
    records: list[ValidatedTemplateRecord] = []
    for idx, req in enumerate(req_output.requirements, start=1):
        records.append(
            ValidatedTemplateRecord(
                row_index=idx,
                fields={
                    "requirement": req.requirement,
                    "value": req.value,
                    "unit": req.unit,
                    "mandatory": req.mandatory,
                },
                source_element_ids=list(req.source_element_ids),
                status=req.status,
                issues=list(req.issues),
                pages=list(req.pages),
                bboxes=list(req.bboxes),
                min_ocr_confidence=req.min_ocr_confidence,
                low_confidence_warning=req.low_confidence_warning,
                cited_texts=dict(req.cited_texts),
                crop_file=req.crop_file,
            )
        )

    return TemplateOutput(
        schema_version=req_output.schema_version,
        template="compliance_matrix",
        source_elements_file=req_output.source_elements_file,
        source_file=source_file,
        model=req_output.model,
        think_enabled=req_output.think_enabled,
        num_ctx=req_output.num_ctx,
        incomplete=req_output.incomplete,
        generated_at=req_output.generated_at,
        timings_sec=dict(req_output.timings_sec),
        llm_calls=list(req_output.llm_calls),
        summary=dict(req_output.summary),
        records=records,
    )


def export_template_spreadsheet(
    output: TemplateOutput,
    spec: TemplateSpec | None = None,
    out_dir: Path | None = None,
    *,
    write_xlsx: bool = True,
    write_csv: bool = True,
    low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
    file_stem: str | None = None,
    include_crop_col: bool = False,
) -> dict[str, Path]:
    """Write <out_dir>/<stem>.xlsx and/or <out_dir>/<stem>.csv from TemplateOutput."""
    if out_dir is None:
        raise ValueError("out_dir must be provided")
    resolved_spec = spec if spec is not None else get_template(output.template)
    stem = file_stem or output.template
    out_dir.mkdir(parents=True, exist_ok=True)

    has_crops = include_crop_col or any(r.crop_file is not None for r in output.records)

    headers = [hdr for _, hdr in resolved_spec.columns] + [
        "Status",
        "Pages",
        "Source IDs",
        "Min OCR Conf",
        "Issues",
        "Cited Source Text",
    ]
    if has_crops:
        headers.append("Crop File")

    rows: list[list[Any]] = []
    for rec in output.records:
        row: list[Any] = [_format_cell_value(rec.fields.get(key, "")) for key, _ in resolved_spec.columns]
        row.extend(
            [
                rec.status,
                ", ".join(str(p) for p in rec.pages),
                ", ".join(rec.source_element_ids),
                round(rec.min_ocr_confidence, 4) if rec.min_ocr_confidence is not None else "",
                "; ".join(rec.issues),
                _format_cited_text(rec.cited_texts),
            ]
        )
        if has_crops:
            row.append(rec.crop_file or "")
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

        # Sheet 1: Extracted
        ws = wb.active
        ws.title = "Extracted"
        _append_safe_xlsx_row(ws, headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = _HEADER_FONT
            cell.fill = _HEADER_FILL
            cell.alignment = _WRAP_TOP

        status_col_idx = len(resolved_spec.columns) + 1
        conf_col_idx = len(resolved_spec.columns) + 4

        for r_idx, (rec, row_vals) in enumerate(zip(output.records, rows), start=2):
            _append_safe_xlsx_row(ws, row_vals)
            for c_idx in range(1, len(headers) + 1):
                ws.cell(row=r_idx, column=c_idx).alignment = _WRAP_TOP

            if rec.status != "verified":
                fill = _RED_FILL
            elif rec.low_confidence_warning or (
                rec.min_ocr_confidence is not None and rec.min_ocr_confidence < low_conf_threshold
            ):
                fill = _AMBER_FILL
            else:
                fill = _GREEN_FILL

            ws.cell(row=r_idx, column=status_col_idx).fill = fill
            if rec.low_confidence_warning or rec.status != "verified":
                ws.cell(row=r_idx, column=conf_col_idx).fill = fill

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

        for col_idx in range(1, len(headers) + 1):
            col_letter = get_column_letter(col_idx)
            max_len = max(
                (len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(1, len(rows) + 2)),
                default=10,
            )
            ws.column_dimensions[col_letter].width = min(48, max(12, max_len + 3))

        # Sheet 2: Run Metadata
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

        meta_rows = [
            ("Source File", output.source_file or output.source_elements_file),
            ("Source Elements File", output.source_elements_file),
            ("Template", output.template),
            ("Model", output.model),
            ("Schema Version", output.schema_version),
            ("Think Enabled", "yes" if output.think_enabled else "no"),
            ("Num Ctx", output.num_ctx),
            ("Generated At", output.generated_at),
            ("Incomplete", "yes" if output.incomplete else "no"),
            ("Total Records", output.summary.get("total", len(output.records))),
            ("Verified", output.summary.get("verified", 0)),
            ("Unsupported or Mismatched", output.summary.get("unsupported_or_mismatched", 0)),
            ("Low-Confidence Warnings", output.summary.get("low_confidence_warnings", 0)),
            ("LLM Total (s)", output.timings_sec.get("llm_total", 0.0)),
            ("Validation (s)", output.timings_sec.get("validation", 0.0)),
            ("Total (s)", output.timings_sec.get("total", 0.0)),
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

        wb.save(str(xlsx_path))
        written["xlsx"] = xlsx_path

    return written
