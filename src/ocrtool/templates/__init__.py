"""Pluggable extraction templates and deterministic verification engine."""

from __future__ import annotations

from ocrtool.templates.asset_label import (
    ASSET_LABEL_SCHEMA,
    ASSET_LABEL_SPEC,
    _ASSET_FIELDS,
    _ASSET_SYSTEM_PROMPT,
    _dedup_asset_label,
    _parse_asset_label,
    _validate_asset_label_records,
)
from ocrtool.templates.base import TEMPLATES, TemplateSpec, get_template, list_templates
from ocrtool.templates.compliance_matrix import (
    COMPLIANCE_SCHEMA,
    COMPLIANCE_SPEC,
    _COMPLIANCE_SYSTEM_PROMPT,
    _dedup_compliance,
    _parse_compliance,
    _validate_compliance_records,
)
from ocrtool.templates.form import (
    FORM_SCHEMA,
    FORM_SPEC,
    _FORM_SYSTEM_PROMPT,
    _dedup_form,
    _parse_form,
    _validate_form_records,
)
from ocrtool.templates.invoice import (
    INVOICE_SCHEMA,
    INVOICE_SPEC,
    _INVOICE_HEADER_KEYS,
    _INVOICE_SYSTEM_PROMPT,
    _dedup_invoice,
    _parse_invoice,
    _validate_invoice_records,
)
from ocrtool.templates.matching import (
    _GENERIC_REQ_WORDS,
    _NUMBER_RE,
    _STOPWORDS,
    _UNICODE_REPLACEMENTS,
    _UNIT_ALIAS_GROUPS,
    _UNIT_TO_ALIASES,
    _WORD_TOKEN_RE,
    _append_low_conf_issue,
    _build_validation_context,
    _extract_numeric_tokens,
    _label_grounded,
    _make_record,
    _meaningful_tokens,
    _parse_single_decimal,
    _resolve_citation,
    _unit_matches_context,
    _value_matches_cited,
    normalize_for_match,
)

# Register templates in exact canonical order
TEMPLATES.update(
    {
        "compliance_matrix": COMPLIANCE_SPEC,
        "invoice": INVOICE_SPEC,
        "asset_label": ASSET_LABEL_SPEC,
        "form": FORM_SPEC,
    }
)

__all__ = [
    "ASSET_LABEL_SCHEMA",
    "ASSET_LABEL_SPEC",
    "COMPLIANCE_SCHEMA",
    "COMPLIANCE_SPEC",
    "FORM_SCHEMA",
    "FORM_SPEC",
    "INVOICE_SCHEMA",
    "INVOICE_SPEC",
    "TEMPLATES",
    "TemplateSpec",
    "_ASSET_FIELDS",
    "_ASSET_SYSTEM_PROMPT",
    "_COMPLIANCE_SYSTEM_PROMPT",
    "_FORM_SYSTEM_PROMPT",
    "_GENERIC_REQ_WORDS",
    "_INVOICE_HEADER_KEYS",
    "_INVOICE_SYSTEM_PROMPT",
    "_NUMBER_RE",
    "_STOPWORDS",
    "_UNICODE_REPLACEMENTS",
    "_UNIT_ALIAS_GROUPS",
    "_UNIT_TO_ALIASES",
    "_WORD_TOKEN_RE",
    "_append_low_conf_issue",
    "_build_validation_context",
    "_dedup_asset_label",
    "_dedup_compliance",
    "_dedup_form",
    "_dedup_invoice",
    "_extract_numeric_tokens",
    "_label_grounded",
    "_make_record",
    "_meaningful_tokens",
    "_parse_asset_label",
    "_parse_compliance",
    "_parse_form",
    "_parse_invoice",
    "_parse_single_decimal",
    "_resolve_citation",
    "_unit_matches_context",
    "_validate_asset_label_records",
    "_validate_compliance_records",
    "_validate_form_records",
    "_validate_invoice_records",
    "_value_matches_cited",
    "get_template",
    "list_templates",
    "normalize_for_match",
]
