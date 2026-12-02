"""Template specification dataclass and built-in registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ocrtool.schemas import DocumentElements, ValidatedTemplateRecord


@dataclass(frozen=True)
class TemplateSpec:
    """Definition of a pluggable extraction template, schema, and deterministic validator."""

    name: str
    display_name: str
    system_prompt: str
    user_prompt_prefix: str
    json_schema: dict[str, Any]
    columns: list[tuple[str, str]]
    parse_response: Callable[[dict[str, Any]], list[dict[str, Any]]]
    dedup_key: Callable[[dict[str, Any]], tuple]
    validate_records: Callable[
        [list[dict[str, Any]], DocumentElements, float],
        tuple[list[ValidatedTemplateRecord], dict[str, Any] | None],
    ]
    summary_label: Callable[[ValidatedTemplateRecord], str]


TEMPLATES: dict[str, TemplateSpec] = {}


def list_templates() -> list[str]:
    """Return sorted list of built-in template names."""
    return list(TEMPLATES.keys())


def get_template(name: str) -> TemplateSpec:
    """Look up a built-in template by name."""
    if name not in TEMPLATES:
        available = ", ".join(TEMPLATES.keys())
        raise ValueError(f"Unknown template '{name}'. Available templates: {available}")
    return TEMPLATES[name]
