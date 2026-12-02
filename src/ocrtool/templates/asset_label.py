"""Asset label template definition and deterministic validator."""

from __future__ import annotations

from typing import Any

from ocrtool.schemas import DocumentElements, ValidatedTemplateRecord, ValidationStatus
from ocrtool.templates.base import TemplateSpec
from ocrtool.templates.matching import (
    _append_low_conf_issue,
    _build_validation_context,
    _make_record,
    _resolve_citation,
    _value_matches_cited,
    normalize_for_match,
)

_ASSET_FIELDS = (
    "manufacturer",
    "model",
    "serial_number",
    "part_number",
    "ratings",
    "asset_tag",
)

ASSET_LABEL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "assets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{k: {"type": "string"} for k in _ASSET_FIELDS},
                    "source_element_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": [*_ASSET_FIELDS, "source_element_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["assets"],
    "additionalProperties": False,
}

_ASSET_SYSTEM_PROMPT = (
    "You are a precision hardware asset nameplate analyst. "
    "Extract structured equipment label details (manufacturer, model, serial_number, "
    "part_number, ratings, asset_tag) from the indexed elements.\n"
    "Rules:\n"
    "1. Copy every non-empty field verbatim from the cited elements; use \"\" if absent.\n"
    "2. Cite exact element IDs in source_element_ids. Never invent values or IDs."
)


def _parse_asset_label(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    raw = parsed.get("assets", [])
    if not isinstance(raw, list):
        raise ValueError("Response JSON 'assets' field is not a list.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Asset item must be an object.")
        rec = {k: str(item.get(k, "")) for k in _ASSET_FIELDS}
        rec["source_element_ids"] = [str(x) for x in item.get("source_element_ids", [])]
        out.append(rec)
    return out


def _dedup_asset_label(item: dict[str, Any]) -> tuple:
    return (
        *(normalize_for_match(item.get(k, "")) for k in _ASSET_FIELDS),
        tuple(sorted(str(e).strip() for e in item.get("source_element_ids", []) if str(e).strip())),
    )


def _validate_asset_label_records(
    raw_items: list[dict[str, Any]],
    doc_elements: DocumentElements,
    low_conf_threshold: float,
) -> tuple[list[ValidatedTemplateRecord], dict[str, Any] | None]:
    element_map, preceding_heading_by_id = _build_validation_context(doc_elements)
    records: list[ValidatedTemplateRecord] = []

    for idx, item in enumerate(raw_items, start=1):
        fields = {k: str(item.get(k, "")) for k in _ASSET_FIELDS}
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
        non_empty = [(k, v) for k, v in fields.items() if v.strip()]
        value_ok = bool(non_empty)
        if not non_empty:
            issues.append("All asset label fields are empty.")
        else:
            for k, v in non_empty:
                ok, v_issues = _value_matches_cited(v, cit["combined_text"])
                if not ok:
                    value_ok = False
                    issues.extend(f"{k}: {m}" for m in v_issues)

        status: ValidationStatus = "verified" if value_ok else "value_mismatch"
        _append_low_conf_issue(issues, cit, low_conf_threshold)
        records.append(_make_record(idx, fields, cit, status, issues))

    return records, None


ASSET_LABEL_SPEC = TemplateSpec(
    name="asset_label",
    display_name="Asset Label",
    system_prompt=_ASSET_SYSTEM_PROMPT,
    user_prompt_prefix="Extract equipment asset label fields from the following document elements:",
    json_schema=ASSET_LABEL_SCHEMA,
    columns=[
        ("manufacturer", "Manufacturer"),
        ("model", "Model"),
        ("serial_number", "Serial Number"),
        ("part_number", "Part Number"),
        ("ratings", "Ratings"),
        ("asset_tag", "Asset Tag"),
    ],
    parse_response=_parse_asset_label,
    dedup_key=_dedup_asset_label,
    validate_records=_validate_asset_label_records,
    summary_label=lambda r: (
        str(
            r.fields.get("model")
            or r.fields.get("serial_number")
            or r.fields.get("asset_tag")
            or "asset"
        )
    ),
)
