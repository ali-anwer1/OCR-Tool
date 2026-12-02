"""Page-aware prompt formatting and output-safe chunking for Ollama calls."""

from __future__ import annotations

from ocrtool.config import DEFAULT_MAX_CHARS_PER_CALL, DEFAULT_MAX_UNITS_PER_CALL
from ocrtool.schemas import DocumentElement


def _format_single_element(el: DocumentElement) -> str | None:
    text = el.text.strip()
    if not text:
        return None
    if el.type == "table_cell" and el.table is not None:
        ctx_parts = []
        if el.table.row_header:
            ctx_parts.append(f"row={el.table.row_header}")
        if el.table.column_header:
            ctx_parts.append(f"col={el.table.column_header}")
        ctx = ", ".join(ctx_parts) if ctx_parts else f"r{el.table.row}c{el.table.col}"
        return f"[{el.id}] (p.{el.page}, table_cell, {ctx}): {text}"
    return f"[{el.id}] (p.{el.page}, {el.type}): {text}"


def format_elements_for_prompt(elements: list[DocumentElement]) -> str:
    """Format elements into compact indexed lines with table header context."""
    lines = [_format_single_element(el) for el in elements]
    return "\n".join(line for line in lines if line is not None)


def _group_page_units(elements: list[DocumentElement]) -> list[list[str]]:
    """Group elements on a page into atomic units (keeping table rows intact)."""
    units: list[list[str]] = []
    row_to_unit_idx: dict[tuple[str, int], int] = {}

    for el in elements:
        line = _format_single_element(el)
        if line is None:
            continue
        if el.type == "table_cell" and el.table is not None:
            key = (el.table.table_id, el.table.row)
            if key in row_to_unit_idx:
                units[row_to_unit_idx[key]].append(line)
            else:
                row_to_unit_idx[key] = len(units)
                units.append([line])
        else:
            units.append([line])
    return units


def chunk_elements_by_page(
    elements: list[DocumentElement],
    max_chars_per_call: int = DEFAULT_MAX_CHARS_PER_CALL,
    max_units_per_call: int = DEFAULT_MAX_UNITS_PER_CALL,
) -> list[tuple[list[int], str]]:
    """Group elements into output-safe chunks respecting char and row/unit limits."""
    by_page: dict[int, list[DocumentElement]] = {}
    for el in elements:
        by_page.setdefault(el.page, []).append(el)

    chunks: list[tuple[list[int], str]] = []
    cur_pages: list[int] = []
    cur_lines: list[str] = []
    cur_chars = 0
    cur_units = 0

    def flush() -> None:
        nonlocal cur_pages, cur_lines, cur_chars, cur_units
        if cur_lines:
            chunks.append((cur_pages, "\n".join(cur_lines)))
            cur_pages = []
            cur_lines = []
            cur_chars = 0
            cur_units = 0

    for page_no in sorted(by_page):
        units = _group_page_units(by_page[page_no])
        for unit_lines in units:
            unit_text = "\n".join(unit_lines)
            unit_chars = len(unit_text)
            would_exceed_chars = cur_lines and (cur_chars + unit_chars + 1 > max_chars_per_call)
            would_exceed_units = cur_lines and (cur_units + 1 > max_units_per_call)
            if would_exceed_chars or would_exceed_units:
                flush()

            if page_no not in cur_pages:
                cur_pages.append(page_no)
            cur_lines.extend(unit_lines)
            cur_chars += unit_chars + (1 if cur_chars > 0 else 0)
            cur_units += 1

    flush()
    return chunks


def _split_chunk_prompt(prompt_body: str) -> tuple[str, str] | None:
    """Split a prompt body roughly in half by lines."""
    lines = [ln for ln in prompt_body.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    mid = len(lines) // 2
    first = "\n".join(lines[:mid])
    second = "\n".join(lines[mid:])
    if not first.strip() or not second.strip():
        return None
    return first, second
