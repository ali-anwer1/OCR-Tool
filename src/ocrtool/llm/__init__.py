"""Local Ollama Qwen chunked extraction and deterministic validation pipelines."""

from __future__ import annotations

import httpx  # noqa: F401 (kept for unittest.mock.patch("ocrtool.llm.httpx.Client", ...))

from ocrtool.config import (
    DEFAULT_MAX_CHARS_PER_CALL,
    DEFAULT_MAX_UNITS_PER_CALL,
    DEFAULT_MODEL,
    DEFAULT_NUM_CTX,
    DEFAULT_OLLAMA_URL,
    DEFAULT_TIMEOUT_SEC,
    DEFAULT_VISION_MODEL,
)
from ocrtool.llm.chunking import (
    _format_single_element,
    _group_page_units,
    _split_chunk_prompt,
    chunk_elements_by_page,
    format_elements_for_prompt,
)
from ocrtool.llm.client import (
    HANDWRITING_VISION_PROMPT,
    OllamaOutOfMemoryError,
    OllamaRequestError,
    OllamaResponseError,
    OllamaTimeoutError,
    call_ollama_requirements,
    call_ollama_template,
    call_ollama_vision,
    is_oom_error_message,
    preflight_vision_model,
)
from ocrtool.llm.pipeline import (
    REQUIREMENTS_JSON_SCHEMA,
    _compute_status_summary,
    _run_chunked_ollama_extraction,
    run_requirements_pipeline,
    run_template_pipeline,
    validate_requirements,
)
from ocrtool.llm.reports import render_template_report, render_validation_report
from ocrtool.templates import (
    _extract_numeric_tokens,
    _label_grounded,
    _unit_matches_context,
    _value_matches_cited,
    normalize_for_match,
)

__all__ = [
    "DEFAULT_MAX_CHARS_PER_CALL",
    "DEFAULT_MAX_UNITS_PER_CALL",
    "DEFAULT_MODEL",
    "DEFAULT_NUM_CTX",
    "DEFAULT_OLLAMA_URL",
    "DEFAULT_TIMEOUT_SEC",
    "DEFAULT_VISION_MODEL",
    "HANDWRITING_VISION_PROMPT",
    "OllamaOutOfMemoryError",
    "OllamaRequestError",
    "OllamaResponseError",
    "OllamaTimeoutError",
    "REQUIREMENTS_JSON_SCHEMA",
    "_compute_status_summary",
    "_extract_numeric_tokens",
    "_format_single_element",
    "_group_page_units",
    "_label_grounded",
    "_run_chunked_ollama_extraction",
    "_split_chunk_prompt",
    "_unit_matches_context",
    "_value_matches_cited",
    "call_ollama_requirements",
    "call_ollama_template",
    "call_ollama_vision",
    "chunk_elements_by_page",
    "format_elements_for_prompt",
    "is_oom_error_message",
    "normalize_for_match",
    "preflight_vision_model",
    "render_template_report",
    "render_validation_report",
    "run_requirements_pipeline",
    "run_template_pipeline",
    "validate_requirements",
]
