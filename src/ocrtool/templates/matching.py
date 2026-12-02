"""Shared normalization, grounding, and citation-matching helpers for templates."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any

from ocrtool.schemas import (
    DocumentElement,
    DocumentElements,
    ValidatedTemplateRecord,
    ValidationStatus,
)

_UNICODE_REPLACEMENTS = {
    "\u2212": "-",  # minus sign
    "\u2013": "-",  # en dash
    "\u2014": "-",  # em dash
    "\u2010": "-",  # hyphen
    "\u00a0": " ",  # nbsp
    "\u00b1": "+/-",
    "\u00b0": "deg",
    "\u2103": "degc",
    "\u2109": "degf",
}

_NUMBER_RE = re.compile(r"(?<![a-z0-9.])[-+]?\d+(?:\.\d+)?")
_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "its",
        "must",
        "not",
        "of",
        "on",
        "or",
        "shall",
        "should",
        "that",
        "the",
        "their",
        "this",
        "to",
        "with",
    }
)

_GENERIC_REQ_WORDS = frozenset(
    {
        "compliance",
        "criteria",
        "duration",
        "general",
        "level",
        "limit",
        "limits",
        "mandatory",
        "matrix",
        "max",
        "maximum",
        "min",
        "minimum",
        "parameter",
        "parameters",
        "range",
        "rating",
        "ratings",
        "requirement",
        "requirements",
        "schedule",
        "section",
        "spec",
        "specification",
        "specifications",
        "specs",
        "standard",
        "table",
        "target",
        "targets",
        "technical",
        "type",
        "value",
        "values",
    }
)

_UNIT_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"v", "volt", "volts"}),
    frozenset({"v dc", "vdc", "dc v", "volts dc"}),
    frozenset({"v ac", "vac", "ac v", "volts ac"}),
    frozenset({"degc", "deg c"}),
    frozenset({"degf", "deg f"}),
    frozenset({"kg", "kilogram", "kilograms"}),
    frozenset({"g", "gram", "grams"}),
    frozenset({"lb", "lbs", "pound", "pounds"}),
    frozenset({"mm", "millimeter", "millimeters", "millimetre", "millimetres"}),
    frozenset({"cm", "centimeter", "centimeters", "centimetre", "centimetres"}),
    frozenset({"m", "meter", "meters", "metre", "metres"}),
    frozenset({"dba", "db(a)", "db a"}),
    frozenset({"db", "decibel", "decibels"}),
    frozenset({"%", "percent", "pct"}),
    frozenset({"hr", "hrs", "hour", "hours", "h"}),
    frozenset({"wk", "wks", "week", "weeks"}),
    frozenset({"mo", "mos", "month", "months"}),
    frozenset({"yr", "yrs", "year", "years"}),
    frozenset({"unit", "units"}),
    frozenset({"hz", "hertz"}),
    frozenset({"a", "amp", "amps", "ampere", "amperes"}),
    frozenset({"w", "watt", "watts"}),
)

_UNIT_TO_ALIASES: dict[str, frozenset[str]] = {}
for _group in _UNIT_ALIAS_GROUPS:
    for _alias in _group:
        _UNIT_TO_ALIASES[_alias] = _group


def normalize_for_match(text: str) -> str:
    """Normalize whitespace, case, and common OCR/Unicode symbols for value matching."""
    norm = unicodedata.normalize("NFKC", text)
    for src, dst in _UNICODE_REPLACEMENTS.items():
        norm = norm.replace(src, dst)
    norm = re.sub(r"(?<=\d),(?=\d{3}\b)", "", norm)
    norm = norm.lower()
    norm = re.sub(r"\bdeg\s+([cf])\b", r"deg\1", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm


def _extract_numeric_tokens(text: str) -> list[Decimal]:
    norm = normalize_for_match(text)
    out: list[Decimal] = []
    for raw in _NUMBER_RE.findall(norm):
        try:
            out.append(Decimal(raw))
        except InvalidOperation:
            continue
    return out


def _parse_single_decimal(text: str) -> Decimal | None:
    nums = _extract_numeric_tokens(text)
    if len(nums) == 1:
        return nums[0]
    return None


def _value_matches_cited(value: str, combined_text: str) -> tuple[bool, list[str]]:
    """Verify stated value against cited element text using Decimal + normalized checks."""
    norm_value = normalize_for_match(value)
    if not norm_value:
        return False, ["Empty value."]

    norm_cited = normalize_for_match(combined_text)
    val_nums = _extract_numeric_tokens(value)
    cited_nums = _extract_numeric_tokens(combined_text)

    if not val_nums:
        if norm_value in norm_cited:
            return True, []
        return False, [f"Stated value '{value}' not found in cited element text."]

    missing_nums = [str(n) for n in val_nums if not any(n == cn for cn in cited_nums)]
    if missing_nums:
        return False, [
            f"Stated value '{value}' not found in cited element text.",
            f"Numeric token(s) {missing_nums} missing from cited element text.",
        ]

    if norm_value in norm_cited:
        return True, []

    non_num_words = [
        tok for tok in re.findall(r"[a-z]+", norm_value)
        if tok not in {"degc", "degf"}
    ]
    deg_tokens = [tok for tok in ("degc", "degf") if tok in norm_value]
    for tok in non_num_words:
        if not re.search(rf"(?<![a-z]){re.escape(tok)}(?![a-z])", norm_cited):
            return False, [
                f"Stated value '{value}' non-numeric token '{tok}' not found in cited element text."
            ]
    for deg in deg_tokens:
        if deg not in norm_cited:
            return False, [
                f"Stated value '{value}' temperature unit '{deg}' not found in cited element text."
            ]

    return True, []


def _unit_matches_context(unit: str, context_text: str) -> bool:
    """Check whether normalized unit (or explicit alias) appears in cited text/headers."""
    norm_unit = normalize_for_match(unit)
    if not norm_unit:
        return True
    norm_ctx = normalize_for_match(context_text)
    candidates = _UNIT_TO_ALIASES.get(norm_unit, frozenset({norm_unit}))

    for cand in candidates:
        if cand == "%":
            if "%" in norm_ctx:
                return True
            continue
        pattern = rf"(?<![a-z]){re.escape(cand)}(?![a-z0-9])"
        if re.search(pattern, norm_ctx):
            return True
    return False


def _meaningful_tokens(text: str, drop_generic: bool) -> set[str]:
    norm = normalize_for_match(text)
    raw_tokens = _WORD_TOKEN_RE.findall(norm)
    out: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2:
            continue
        if tok in _STOPWORDS:
            continue
        if drop_generic and tok in _GENERIC_REQ_WORDS:
            continue
        out.add(tok)
    return out


def _label_grounded(label: str, context_text: str) -> bool:
    """Require meaningful token overlap between a field/requirement label and cited context."""
    req_tokens = _meaningful_tokens(label, drop_generic=True)
    if not req_tokens:
        req_tokens = _meaningful_tokens(label, drop_generic=False)
    if not req_tokens:
        return False
    ctx_tokens = _meaningful_tokens(context_text, drop_generic=False)
    return bool(req_tokens & ctx_tokens)


def _build_validation_context(
    doc_elements: DocumentElements,
) -> tuple[dict[str, DocumentElement], dict[str, str]]:
    element_map: dict[str, DocumentElement] = {}
    preceding_heading_by_id: dict[str, str] = {}
    last_heading_per_page: dict[int, str] = {}

    for el in doc_elements.elements:
        element_map[el.id] = el
        if el.page in last_heading_per_page:
            preceding_heading_by_id[el.id] = last_heading_per_page[el.page]
        if el.type == "heading" and el.text.strip():
            last_heading_per_page[el.page] = el.text.strip()

    return element_map, preceding_heading_by_id


def _resolve_citation(
    raw_ids: Any,
    element_map: dict[str, DocumentElement],
    preceding_heading_by_id: dict[str, str],
    low_conf_threshold: float,
) -> dict[str, Any]:
    cited_ids = [str(eid).strip() for eid in (raw_ids or []) if str(eid).strip()]
    if not cited_ids:
        return {
            "early_status": "empty_citation",
            "issues": ["No source_element_ids provided."],
            "cited_ids": [],
            "pages": [],
            "bboxes": [],
            "min_conf": None,
            "low_conf_warn": False,
            "cited_texts": {},
            "combined_text": "",
            "unit_context": "",
            "label_context": "",
        }

    missing_ids = [eid for eid in cited_ids if eid not in element_map]
    found_elements = [element_map[eid] for eid in cited_ids if eid in element_map]

    cited_texts = {el.id: el.text for el in found_elements}
    pages = sorted({el.page for el in found_elements})
    bboxes = [
        {
            "element_id": el.id,
            "page": el.page,
            "bbox": el.bbox.model_dump(),
        }
        for el in found_elements
    ]
    confs = [el.ocr_confidence for el in found_elements if el.ocr_confidence is not None]
    min_conf = round(min(confs), 4) if confs else None
    low_conf_warn = min_conf is not None and min_conf < low_conf_threshold

    if missing_ids:
        return {
            "early_status": "missing_id",
            "issues": [f"Non-existent element ID(s): {', '.join(missing_ids)}"],
            "cited_ids": cited_ids,
            "pages": pages,
            "bboxes": bboxes,
            "min_conf": min_conf,
            "low_conf_warn": low_conf_warn,
            "cited_texts": cited_texts,
            "combined_text": "",
            "unit_context": "",
            "label_context": "",
        }

    combined_text = " ".join(el.text for el in found_elements)
    header_parts: list[str] = []
    heading_parts: list[str] = []
    for el in found_elements:
        if el.table is not None:
            if el.table.row_header:
                header_parts.append(el.table.row_header)
            if el.table.column_header:
                header_parts.append(el.table.column_header)
        if el.id in preceding_heading_by_id:
            heading_parts.append(preceding_heading_by_id[el.id])

    return {
        "early_status": None,
        "issues": [],
        "cited_ids": cited_ids,
        "pages": pages,
        "bboxes": bboxes,
        "min_conf": min_conf,
        "low_conf_warn": low_conf_warn,
        "cited_texts": cited_texts,
        "combined_text": combined_text,
        "unit_context": " ".join([combined_text, *header_parts]),
        "label_context": " ".join([combined_text, *header_parts, *heading_parts]),
    }


def _append_low_conf_issue(
    issues: list[str],
    cit: dict[str, Any],
    low_conf_threshold: float,
) -> None:
    if cit["low_conf_warn"] and cit["min_conf"] is not None:
        issues.append(
            f"Low OCR confidence ({cit['min_conf']:.3f} < {low_conf_threshold:.2f}); "
            "verify manually against source scan."
        )


def _make_record(
    row_index: int,
    fields: dict[str, Any],
    cit: dict[str, Any],
    status: ValidationStatus,
    issues: list[str],
) -> ValidatedTemplateRecord:
    return ValidatedTemplateRecord(
        row_index=row_index,
        fields=fields,
        source_element_ids=cit["cited_ids"],
        status=status,
        issues=issues,
        pages=cit["pages"],
        bboxes=cit["bboxes"],
        min_ocr_confidence=cit["min_conf"],
        low_confidence_warning=cit["low_conf_warn"],
        cited_texts=cit["cited_texts"],
    )
