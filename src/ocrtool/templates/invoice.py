"""Invoice template definition and deterministic arithmetic/grounding validator."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ocrtool.schemas import DocumentElements, ValidatedTemplateRecord, ValidationStatus
from ocrtool.templates.base import TemplateSpec
from ocrtool.templates.matching import (
    _append_low_conf_issue,
    _build_validation_context,
    _label_grounded,
    _make_record,
    _parse_single_decimal,
    _resolve_citation,
    _value_matches_cited,
    normalize_for_match,
)

_INVOICE_HEADER_KEYS = ("vendor", "invoice_no", "invoice_date", "currency", "grand_total")

INVOICE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "header": {
            "type": "object",
            "properties": {
                k: {
                    "type": "object",
                    "properties": {
                        "value": {"type": "string"},
                        "source_element_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["value", "source_element_ids"],
                    "additionalProperties": False,
                }
                for k in _INVOICE_HEADER_KEYS
            },
            "required": list(_INVOICE_HEADER_KEYS),
            "additionalProperties": False,
        },
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "quantity": {"type": "string"},
                    "unit_price": {"type": "string"},
                    "line_total": {"type": "string"},
                    "source_element_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "description",
                    "quantity",
                    "unit_price",
                    "line_total",
                    "source_element_ids",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["header", "line_items"],
    "additionalProperties": False,
}

_INVOICE_SYSTEM_PROMPT = (
    "You are a precision financial document analyst. "
    "Extract invoice header metadata (vendor, invoice_no, invoice_date, currency, grand_total) "
    "and all line_items (description, quantity, unit_price, line_total) from the indexed elements.\n"
    "Rules:\n"
    "1. Copy every value verbatim from the cited element text. Leave a field \"\" if not present in this chunk.\n"
    "2. Cite exact element IDs in source_element_ids (e.g. [\"E0004\", \"E0005\"]). Never invent IDs.\n"
    "3. For line_items, cite all cells of the line item row (description, qty, price, total)."
)


def _parse_invoice(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    header = parsed.get("header")
    line_items = parsed.get("line_items")
    if not isinstance(header, dict) or not isinstance(line_items, list):
        raise ValueError("Invoice JSON must contain 'header' object and 'line_items' list.")

    out: list[dict[str, Any]] = []
    for k in _INVOICE_HEADER_KEYS:
        h_obj = header.get(k) or {}
        if not isinstance(h_obj, dict):
            raise ValueError(f"Invoice header.{k} must be an object.")
        val = str(h_obj.get("value", "")).strip()
        ids = [str(x) for x in h_obj.get("source_element_ids", [])]
        if val or ids:
            out.append(
                {
                    "_kind": "header",
                    "field_key": k,
                    "value": val,
                    "source_element_ids": ids,
                }
            )

    for item in line_items:
        if not isinstance(item, dict):
            raise ValueError("Invoice line_item must be an object.")
        out.append(
            {
                "_kind": "line_item",
                "description": str(item.get("description", "")),
                "quantity": str(item.get("quantity", "")),
                "unit_price": str(item.get("unit_price", "")),
                "line_total": str(item.get("line_total", "")),
                "source_element_ids": [str(x) for x in item.get("source_element_ids", [])],
            }
        )
    return out


def _dedup_invoice(item: dict[str, Any]) -> tuple:
    ids = tuple(sorted(str(e).strip() for e in item.get("source_element_ids", []) if str(e).strip()))
    if item.get("_kind") == "header":
        return ("header", item.get("field_key", ""), normalize_for_match(item.get("value", "")), ids)
    return (
        "line_item",
        normalize_for_match(item.get("description", "")),
        normalize_for_match(item.get("quantity", "")),
        normalize_for_match(item.get("unit_price", "")),
        normalize_for_match(item.get("line_total", "")),
        ids,
    )


def _validate_invoice_records(
    raw_items: list[dict[str, Any]],
    doc_elements: DocumentElements,
    low_conf_threshold: float,
) -> tuple[list[ValidatedTemplateRecord], dict[str, Any] | None]:
    element_map, preceding_heading_by_id = _build_validation_context(doc_elements)
    records: list[ValidatedTemplateRecord] = []
    header_summary: dict[str, Any] = {}

    for idx, item in enumerate(raw_items, start=1):
        cit = _resolve_citation(
            item.get("source_element_ids", []),
            element_map,
            preceding_heading_by_id,
            low_conf_threshold,
        )

        if item.get("_kind") == "header":
            fkey = str(item.get("field_key", ""))
            val = str(item.get("value", ""))
            fields: dict[str, Any] = {
                "row_type": f"header:{fkey}",
                "vendor": val if fkey == "vendor" else "",
                "invoice_no": val if fkey == "invoice_no" else "",
                "invoice_date": val if fkey == "invoice_date" else "",
                "currency": val if fkey == "currency" else "",
                "grand_total": val if fkey == "grand_total" else "",
                "description": "",
                "quantity": "",
                "unit_price": "",
                "line_total": "",
            }
            if cit["early_status"] is not None:
                header_summary[fkey] = {
                    "value": val,
                    "status": cit["early_status"],
                    "source_element_ids": cit["cited_ids"],
                }
                records.append(_make_record(idx, fields, cit, cit["early_status"], cit["issues"]))
                continue

            issues: list[str] = []
            val_ok, val_issues = _value_matches_cited(val, cit["combined_text"])
            status: ValidationStatus = "verified" if val_ok else "value_mismatch"
            if not val_ok:
                issues.extend(val_issues)
            _append_low_conf_issue(issues, cit, low_conf_threshold)

            header_summary[fkey] = {
                "value": val,
                "status": status,
                "source_element_ids": cit["cited_ids"],
            }
            records.append(_make_record(idx, fields, cit, status, issues))
            continue

        desc = str(item.get("description", ""))
        qty = str(item.get("quantity", ""))
        unit_price = str(item.get("unit_price", ""))
        line_total = str(item.get("line_total", ""))
        fields = {
            "row_type": "line_item",
            "vendor": "",
            "invoice_no": "",
            "invoice_date": "",
            "currency": "",
            "grand_total": "",
            "description": desc,
            "quantity": qty,
            "unit_price": unit_price,
            "line_total": line_total,
        }

        if cit["early_status"] is not None:
            records.append(_make_record(idx, fields, cit, cit["early_status"], cit["issues"]))
            continue

        issues = []
        value_ok = True
        for col_name, col_val in (
            ("quantity", qty),
            ("unit_price", unit_price),
            ("line_total", line_total),
        ):
            if col_val.strip():
                ok, v_issues = _value_matches_cited(col_val, cit["combined_text"])
                if not ok:
                    value_ok = False
                    issues.extend(f"{col_name}: {m}" for m in v_issues)

        d_qty = _parse_single_decimal(qty) if qty.strip() else None
        d_price = _parse_single_decimal(unit_price) if unit_price.strip() else None
        d_total = _parse_single_decimal(line_total) if line_total.strip() else None
        if d_qty is not None and d_price is not None and d_total is not None:
            expected = d_qty * d_price
            if abs(expected - d_total) > Decimal("0.02"):
                value_ok = False
                issues.append(
                    f"Line arithmetic mismatch: {d_qty} * {d_price} = {expected} != {d_total}."
                )

        desc_ok = _label_grounded(desc, cit["label_context"]) if desc.strip() else False
        if not desc_ok:
            issues.append(
                f"Line item description '{desc}' has no meaningful token overlap with cited elements."
            )

        if not value_ok:
            status = "value_mismatch"
        elif not desc_ok:
            status = "label_unverified"
        else:
            status = "verified"

        _append_low_conf_issue(issues, cit, low_conf_threshold)
        records.append(_make_record(idx, fields, cit, status, issues))

    return records, (header_summary or None)


INVOICE_SPEC = TemplateSpec(
    name="invoice",
    display_name="Invoice",
    system_prompt=_INVOICE_SYSTEM_PROMPT,
    user_prompt_prefix="Extract invoice header metadata and line items from the following document elements:",
    json_schema=INVOICE_SCHEMA,
    columns=[
        ("row_type", "Row Type"),
        ("vendor", "Vendor"),
        ("invoice_no", "Invoice No"),
        ("invoice_date", "Invoice Date"),
        ("currency", "Currency"),
        ("grand_total", "Grand Total"),
        ("description", "Description"),
        ("quantity", "Quantity"),
        ("unit_price", "Unit Price"),
        ("line_total", "Line Total"),
    ],
    parse_response=_parse_invoice,
    dedup_key=_dedup_invoice,
    validate_records=_validate_invoice_records,
    summary_label=lambda r: (
        str(r.fields.get("description") or r.fields.get("row_type") or "invoice")
    ),
)
