"""Export helpers for document.md, elements.json, and Markdown -> document.docx."""

from __future__ import annotations

import re
import time
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt, RGBColor

from ocrtool.schemas import DocumentElements

_INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)")
_ORDERED_LIST_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_BULLET_LIST_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")


def _add_formatted_runs(paragraph, text: str) -> None:
    """Parse basic inline Markdown (**bold**, *italic*, `code`) into docx runs."""
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            paragraph.add_run(text[pos : match.start()])
        token = match.group(0)
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            run.bold = True
        elif token.startswith("*") and token.endswith("*"):
            run = paragraph.add_run(token[1:-1])
            run.italic = True
        elif token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
        pos = match.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _set_cell_shading(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _render_table(doc: Document, table_lines: list[str]) -> None:
    rows_raw = [_split_table_row(line) for line in table_lines]
    has_header = len(rows_raw) >= 2 and bool(_TABLE_SEP_RE.match(table_lines[1]))
    if has_header:
        data_rows = [rows_raw[0]] + rows_raw[2:]
    else:
        data_rows = rows_raw

    if not data_rows:
        return

    num_cols = max(len(r) for r in data_rows)
    table = doc.add_table(rows=len(data_rows), cols=num_cols)
    table.style = "Table Grid"

    for r_idx, row_vals in enumerate(data_rows):
        row = table.rows[r_idx]
        is_hdr = has_header and r_idx == 0
        for c_idx in range(num_cols):
            val = row_vals[c_idx] if c_idx < len(row_vals) else ""
            cell = row.cells[c_idx]
            _set_cell_margins(cell)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            _add_formatted_runs(p, val)
            if is_hdr:
                _set_cell_shading(cell, "E8EEF5")
                for run in p.runs:
                    run.bold = True

    doc.add_paragraph()


def markdown_to_docx(md_text: str, out_path: Path) -> Path:
    """Convert Markdown text (headings, lists, code blocks, pipe tables) into a .docx file."""
    doc = Document()

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10.5)
    normal_style.font.color.rgb = RGBColor(0x1F, 0x23, 0x28)

    lines = md_text.splitlines()
    i = 0
    in_code = False
    code_lines: list[str] = []
    para_buf: list[str] = []

    def flush_paragraph() -> None:
        if not para_buf:
            return
        text = " ".join(s.strip() for s in para_buf if s.strip())
        para_buf.clear()
        if text:
            p = doc.add_paragraph()
            _add_formatted_runs(p, text)

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            flush_paragraph()
            if in_code:
                code_p = doc.add_paragraph()
                code_run = code_p.add_run("\n".join(code_lines))
                code_run.font.name = "Consolas"
                code_run.font.size = Pt(9)
                code_lines.clear()
                in_code = False
            else:
                in_code = True
            i += 1
            continue

        if in_code:
            code_lines.append(line)
            i += 1
            continue

        if not stripped:
            flush_paragraph()
            i += 1
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            flush_paragraph()
            level = min(len(heading_match.group(1)), 4)
            heading_text = heading_match.group(2).strip()
            h_p = doc.add_heading(level=level)
            _add_formatted_runs(h_p, heading_text)
            i += 1
            continue

        # Markdown pipe table detection
        if "|" in stripped and (
            (i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]))
            or stripped.startswith("|")
        ):
            flush_paragraph()
            table_lines: list[str] = []
            while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                table_lines.append(lines[i])
                i += 1
            _render_table(doc, table_lines)
            continue

        bullet_match = _BULLET_LIST_RE.match(line)
        if bullet_match:
            flush_paragraph()
            p = doc.add_paragraph(style="List Bullet")
            _add_formatted_runs(p, bullet_match.group(1).strip())
            i += 1
            continue

        ordered_match = _ORDERED_LIST_RE.match(line)
        if ordered_match:
            flush_paragraph()
            p = doc.add_paragraph(style="List Number")
            _add_formatted_runs(p, ordered_match.group(1).strip())
            i += 1
            continue

        para_buf.append(line)
        i += 1

    flush_paragraph()
    if code_lines:
        code_p = doc.add_paragraph()
        code_run = code_p.add_run("\n".join(code_lines))
        code_run.font.name = "Consolas"
        code_run.font.size = Pt(9)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def write_markdown(md_text: str, out_path: Path) -> Path:
    """Write document.md as UTF-8."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md_text, encoding="utf-8")
    return out_path


def write_elements_json(doc_elements: DocumentElements, out_path: Path) -> Path:
    """Write validated DocumentElements to elements.json."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc_elements.model_dump_json(indent=2), encoding="utf-8")
    return out_path


def export_all(
    doc_elements: DocumentElements,
    markdown_text: str,
    out_dir: Path,
) -> tuple[dict[str, Path], float]:
    """Write document.md, elements.json, and document.docx into out_dir."""
    t0 = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)

    md_path = write_markdown(markdown_text, out_dir / "document.md")
    docx_path = markdown_to_docx(markdown_text, out_dir / "document.docx")

    elapsed = round(time.perf_counter() - t0, 4)
    doc_elements.timings_sec["export_total"] = elapsed
    json_path = write_elements_json(doc_elements, out_dir / "elements.json")

    return {
        "markdown": md_path,
        "elements": json_path,
        "docx": docx_path,
    }, elapsed
