"""Compliance matrix template definition and deterministic validator."""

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
    _unit_matches_context,
    _value_matches_cited,
    normalize_for_match,
)

COMPLIANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "requirement": {"type": "string"},
                    "value": {"type": "string"},
                    "unit": {"type": "string"},
                    "mandatory": {"type": "boolean"},
                    "source_element_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["requirement", "value", "unit", "source_element_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["requirements"],
    "additionalProperties": False,
}

_COMPLIANCE_SYSTEM_PROMPT = (
    "You are a precision technical document analyst. "
    "Extract all measurable technical, compliance, schedule, and commercial requirements "
    "from the indexed document elements provided.\n"
    "Rules:\n"
    "1. Only extract requirements explicitly present in the provided elements.\n"
    "2. Each requirement must have: requirement (clear name/description grounded in the "
    "source wording), value (exact literal value or specification substring copied from the "
    "cited element), unit (unit string explicitly stated in the cited text/headers, or \"\"), "
    "mandatory (true/false), and source_element_ids (list of exact element IDs like [\"E0011\", \"E0012\"]).\n"
    "3. CRITICAL: Copy `value` verbatim from the cited element text so automated verification "
    "succeeds. Do not paraphrase numbers, units, or signs.\n"
    "4. For table rows, cite BOTH the label/parameter cell ID AND the value cell ID when both "
    "are present (e.g. [\"E0011\", \"E0012\"]). Never invent element IDs or units."
)


def _parse_compliance(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    raw = parsed.get("requirements", [])
    if not isinstance(raw, list):
        raise ValueError("Response JSON 'requirements' field is not a list.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Compliance requirement item must be an object.")
        out.append(
            {
                "requirement": str(item["requirement"]),
                "value": str(item["value"]),
                "unit": str(item.get("unit", "")),
                "mandatory": item.get("mandatory"),
                "source_element_ids": [str(x) for x in item.get("source_element_ids", [])],
            }
        )
    return out


def _dedup_compliance(item: dict[str, Any]) -> tuple:
    return (
        normalize_for_match(item.get("requirement", "")),
        normalize_for_match(item.get("value", "")),
        tuple(sorted(str(e).strip() for e in item.get("source_element_ids", []) if str(e).strip())),
    )


def _validate_compliance_records(
    raw_items: list[dict[str, Any]],
    doc_elements: DocumentElements,
    low_conf_threshold: float,
) -> tuple[list[ValidatedTemplateRecord], dict[str, Any] | None]:
    element_map, preceding_heading_by_id = _build_validation_context(doc_elements)
    records: list[ValidatedTemplateRecord] = []

    for idx, item in enumerate(raw_items, start=1):
        req_label = str(item.get("requirement", ""))
        val = str(item.get("value", ""))
        unit = str(item.get("unit", ""))
        mandatory = item.get("mandatory")
        fields = {
            "requirement": req_label,
            "value": val,
            "unit": unit,
            "mandatory": mandatory,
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
        value_ok, value_issues = _value_matches_cited(val, cit["combined_text"])
        unit_ok = _unit_matches_context(unit, cit["unit_context"])
        label_ok = _label_grounded(req_label, cit["label_context"])

        if not value_ok:
            issues.extend(value_issues)
        if not unit_ok:
            issues.append(f"Unit '{unit}' not found in cited text or table headers.")
        if not label_ok:
            issues.append(
                f"Requirement label '{req_label}' has no meaningful token overlap "
                "with cited text, table headers, or preceding heading."
            )

        status: ValidationStatus
        if not value_ok:
            status = "value_mismatch"
        elif not unit_ok:
            status = "unit_mismatch"
        elif not label_ok:
            status = "label_unverified"
        else:
            status = "verified"

        _append_low_conf_issue(issues, cit, low_conf_threshold)
        records.append(_make_record(idx, fields, cit, status, issues))

    return records, None


COMPLIANCE_SPEC = TemplateSpec(
    name="compliance_matrix",
    display_name="Compliance Matrix",
    system_prompt=_COMPLIANCE_SYSTEM_PROMPT,
    user_prompt_prefix="Extract all requirements from the following document elements:",
    json_schema=COMPLIANCE_SCHEMA,
    columns=[
        ("requirement", "Requirement"),
        ("value", "Value"),
        ("unit", "Unit"),
        ("mandatory", "Mandatory"),
    ],
    parse_response=_parse_compliance,
    dedup_key=_dedup_compliance,
    validate_records=_validate_compliance_records,
    summary_label=lambda r: str(r.fields.get("requirement", "")),
)
