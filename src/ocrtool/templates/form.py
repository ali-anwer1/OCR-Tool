"""Form fields template definition and deterministic validator."""

from __future__ import annotations

from typing import Any

from ocrtool.schemas import DocumentElements, ValidatedTemplateRecord, ValidationStatus
from ocrtool.templates.base import TemplateSpec
from ocrtool.templates.matching import (
    _append_low_conf_issue,
    _build_validation_context,
    _label_grounded,
    _make_record,
    _resolve_citation,
    _value_matches_cited,
    normalize_for_match,
)

FORM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field_name": {"type": "string"},
                    "field_value": {"type": "string"},
                    "checked_state": {
                        "type": "string",
                        "enum": ["", "checked", "unchecked", "unknown"],
                    },
                    "source_element_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["field_name", "field_value", "checked_state", "source_element_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["fields"],
    "additionalProperties": False,
}

_FORM_SYSTEM_PROMPT = (
    "You are a precision form extraction analyst. "
    "Extract all filled or labeled form fields (field_name, field_value, checked_state) "
    "from the indexed document elements.\n"
    "Rules:\n"
    "1. Copy field_value verbatim from the cited elements (or \"\" for checkbox-only items).\n"
    "2. Set checked_state to 'checked', 'unchecked', 'unknown', or '' when not a checkbox.\n"
    "3. Cite exact element IDs in source_element_ids. Never invent values or IDs."
)


def _parse_form(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    raw = parsed.get("fields", [])
    if not isinstance(raw, list):
        raise ValueError("Response JSON 'fields' field is not a list.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Form field item must be an object.")
        out.append(
            {
                "field_name": str(item.get("field_name", "")),
                "field_value": str(item.get("field_value", "")),
                "checked_state": str(item.get("checked_state", "")),
                "source_element_ids": [str(x) for x in item.get("source_element_ids", [])],
            }
        )
    return out


def _dedup_form(item: dict[str, Any]) -> tuple:
    return (
        normalize_for_match(item.get("field_name", "")),
        normalize_for_match(item.get("field_value", "")),
        normalize_for_match(item.get("checked_state", "")),
        tuple(sorted(str(e).strip() for e in item.get("source_element_ids", []) if str(e).strip())),
    )


def _validate_form_records(
    raw_items: list[dict[str, Any]],
    doc_elements: DocumentElements,
    low_conf_threshold: float,
) -> tuple[list[ValidatedTemplateRecord], dict[str, Any] | None]:
    element_map, preceding_heading_by_id = _build_validation_context(doc_elements)
    records: list[ValidatedTemplateRecord] = []

    for idx, item in enumerate(raw_items, start=1):
        fname = str(item.get("field_name", ""))
        fval = str(item.get("field_value", ""))
        chk = str(item.get("checked_state", ""))
        fields = {
            "field_name": fname,
            "field_value": fval,
            "checked_state": chk,
        }

        cit = _resolve_citation(
            item.get("source_element_ids", []),
            element_map,
            preceding_heading_by_id,
            low_conf_threshold,
        )
        if cit["early_status"] is not None:
            records.append(_make_record(idx, fields, cit, cit["early_status"], cit["issues"]))
            continue

        issues: list[str] = []
        value_ok = True
        if fval.strip():
            value_ok, v_issues = _value_matches_cited(fval, cit["combined_text"])
            if not value_ok:
                issues.extend(v_issues)
        elif not chk.strip():
            value_ok = False
            issues.append("Both field_value and checked_state are empty.")

        label_ok = _label_grounded(fname, cit["label_context"])
        if not label_ok:
            issues.append(
                f"Form field '{fname}' has no meaningful token overlap with cited elements."
            )

        if not value_ok:
            status: ValidationStatus = "value_mismatch"
        elif not label_ok:
            status = "label_unverified"
        else:
            status = "verified"

        _append_low_conf_issue(issues, cit, low_conf_threshold)
        records.append(_make_record(idx, fields, cit, status, issues))

    return records, None


FORM_SPEC = TemplateSpec(
    name="form",
    display_name="Form Fields",
    system_prompt=_FORM_SYSTEM_PROMPT,
    user_prompt_prefix="Extract all form fields and checkbox states from the following document elements:",
    json_schema=FORM_SCHEMA,
    columns=[
        ("field_name", "Field Name"),
        ("field_value", "Field Value"),
        ("checked_state", "Checked State"),
    ],
    parse_response=_parse_form,
    dedup_key=_dedup_form,
    validate_records=_validate_form_records,
    summary_label=lambda r: str(r.fields.get("field_name", "")),
)
