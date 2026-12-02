"""Pydantic schemas for elements.json and requirements.json."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ocrtool.config import DEFAULT_LOW_CONF_THRESHOLD  # noqa: F401 (re-export)

ExtractionMode = Literal["document", "photo", "handwriting"]

ElementType = Literal[
    "heading",
    "paragraph",
    "list_item",
    "table_cell",
    "caption",
    "footnote",
    "page_header",
    "page_footer",
    "handwritten_text",
    "other",
]

TextSource = Literal["ocr", "native_pdf", "hybrid", "vision_llm", "unknown"]

ConfidenceSource = Literal[
    "cell_match",
    "rapidocr_fallback",
    "page_score",
    "native_pdf",
    "vision_agreement",
    "none",
]

ValidationStatus = Literal[
    "verified",
    "missing_id",
    "empty_citation",
    "value_mismatch",
    "unit_mismatch",
    "label_unverified",
]

ScalarFieldValue = str | int | float | bool | None


class BBox(BaseModel):
    """Axis-aligned bounding box normalized to top-left origin."""

    x0: float
    y0: float
    x1: float
    y1: float
    origin: Literal["top_left"] = "top_left"
    norm: list[float] = Field(
        ...,
        min_length=4,
        max_length=4,
        description="[x0/width, y0/height, x1/width, y1/height] clamped to [0.0, 1.0]",
    )


class TableCellMeta(BaseModel):
    """Structural metadata for table_cell elements."""

    table_id: str
    row: int
    col: int
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    column_header: str | None = None
    row_header: str | None = None


class DocumentElement(BaseModel):
    """Single traceable structural element extracted from a document."""

    id: str
    type: ElementType
    level: int | None = None
    text: str
    page: int = Field(..., ge=1)
    bbox: BBox
    bbox_working: BBox | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    ocr_confidence_min: float | None = Field(default=None, ge=0.0, le=1.0)
    text_source: TextSource = "unknown"
    confidence_source: ConfidenceSource = "none"
    is_handwritten: bool = False
    ocr_text: str | None = None
    vlm_rejected: bool = False
    table: TableCellMeta | None = None


class PageInfo(BaseModel):
    """Per-page dimensions, preprocessing flag, rotation, skew, aggregate OCR score, and timings."""

    page: int = Field(..., ge=1)
    width: float
    height: float
    preprocessed: bool = False
    rotation_deg: Literal[0, 90, 180, 270] = 0
    skew_angle_deg: float = 0.0
    page_ocr_score: float | None = Field(default=None, ge=0.0, le=1.0)
    low_confidence_count: int = 0
    has_handwriting: bool = False
    timings_sec: dict[str, float] = Field(default_factory=dict)


class EngineInfo(BaseModel):
    """Extraction engine configuration and confidence provenance metadata."""

    name: str = "docling"
    version: str
    ocr_engine: str = "rapidocr-onnxruntime"
    preprocessed: bool
    photo_mode: bool = False
    mode: ExtractionMode = "document"
    table_mode: Literal["fast", "accurate"] = "fast"
    confidence_tier: Literal[
        "docling_cells", "rapidocr_fallback", "mixed", "vision_agreement", "none"
    ] = "none"
    notes: list[str] = Field(default_factory=list)


class DocumentElements(BaseModel):
    """Top-level schema for elements.json."""

    schema_version: str = "1.3"
    source_file: str
    source_path: str | None = None
    generated_at: str
    engine: EngineInfo
    pages: list[PageInfo]
    timings_sec: dict[str, float]
    elements: list[DocumentElement]


class ExtractedRequirement(BaseModel):
    """Raw requirement object returned by the local LLM."""

    requirement: str
    value: str
    unit: str = ""
    mandatory: bool | None = None
    source_element_ids: list[str] = Field(default_factory=list)


class ValidatedRequirement(BaseModel):
    """Requirement entry enriched with deterministic grounding validation & provenance."""

    requirement: str
    value: str
    unit: str = ""
    mandatory: bool | None = None
    source_element_ids: list[str]
    status: ValidationStatus
    issues: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    bboxes: list[dict] = Field(default_factory=list)
    min_ocr_confidence: float | None = None
    low_confidence_warning: bool = False
    cited_texts: dict[str, str] = Field(default_factory=dict)
    crop_file: str | None = None


class LlmCallTiming(BaseModel):
    """Latency, throughput, and outcome telemetry for a single Ollama chat call."""

    chunk_index: int
    pages: list[int]
    chars_sent: int
    wall_time_sec: float
    prompt_eval_count: int = 0
    eval_count: int = 0
    eval_duration_sec: float = 0.0
    tokens_per_sec: float = 0.0
    status: Literal["ok", "failed"] = "ok"
    error: str | None = None


class RequirementsOutput(BaseModel):
    """Top-level schema for requirements.json."""

    schema_version: str = "1.2"
    source_elements_file: str
    model: str
    think_enabled: bool
    num_ctx: int = 8192
    incomplete: bool = False
    generated_at: str
    timings_sec: dict[str, float]
    llm_calls: list[LlmCallTiming]
    summary: dict[str, int]
    requirements: list[ValidatedRequirement]


class BatchFileResult(BaseModel):
    """Per-file outcome entry for batch folder extraction."""

    file: str
    relative_path: str
    out_dir: str
    status: Literal["ok", "failed"]
    pages: int = 0
    elements: int = 0
    elapsed_sec: float = 0.0
    error: str | None = None


class BatchSummary(BaseModel):
    """Top-level schema for batch_summary.json."""

    schema_version: str = "1.2"
    input_dir: str
    generated_at: str
    total_files: int
    succeeded: int
    failed: int
    total_elapsed_sec: float
    files: list[BatchFileResult]


class ValidatedTemplateRecord(BaseModel):
    """Single validated record emitted by a pluggable extraction template."""

    row_index: int
    fields: dict[str, Any] = Field(default_factory=dict)
    source_element_ids: list[str] = Field(default_factory=list)
    status: ValidationStatus
    issues: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    bboxes: list[dict] = Field(default_factory=list)
    min_ocr_confidence: float | None = None
    low_confidence_warning: bool = False
    cited_texts: dict[str, str] = Field(default_factory=dict)
    crop_file: str | None = None


class TemplateOutput(BaseModel):
    """Top-level schema for <template>.json."""

    schema_version: str = "1.2"
    template: str
    source_elements_file: str
    source_file: str = ""
    model: str
    think_enabled: bool
    num_ctx: int = 8192
    incomplete: bool = False
    generated_at: str
    timings_sec: dict[str, float]
    llm_calls: list[LlmCallTiming]
    summary: dict[str, int]
    header: dict[str, Any] | None = None
    records: list[ValidatedTemplateRecord]


JobStatus = Literal[
    "queued",
    "preprocessing",
    "extracting",
    "running_template",
    "done",
    "failed",
]

ReviewStatus = Literal["pending", "approved", "edited", "rejected"]


class JobProgress(BaseModel):
    """Progress counter for background extraction and template jobs."""

    current: int = 0
    total: int = 0
    detail: str = ""


class JobState(BaseModel):
    """Persisted metadata and lifecycle state for a UI workspace run (job.json)."""

    schema_version: str = "1.2"
    run_id: str
    source_file: str
    source_relpath: str | None = None
    created_at: str
    updated_at: str
    status: JobStatus = "queued"
    stage_message: str = ""
    progress: JobProgress = Field(default_factory=JobProgress)
    options: dict[str, Any] = Field(default_factory=dict)
    templates_run: list[str] = Field(default_factory=list)
    error: str | None = None
    is_external: bool = False


class RecordReview(BaseModel):
    """Human review override for a single template record row."""

    row_index: int = Field(..., ge=1)
    review_status: ReviewStatus = "pending"
    edited_fields: dict[str, ScalarFieldValue] = Field(default_factory=dict)
    reviewer_note: str = ""
    updated_at: str = ""
    fingerprint: str = ""
    original_fields: dict[str, Any] = Field(default_factory=dict)
    original_source_element_ids: list[str] = Field(default_factory=list)


class TemplateReviewState(BaseModel):
    """Persisted human review overrides for a single template (<template>_review.json)."""

    schema_version: str = "1.2"
    template: str
    updated_at: str = ""
    records: dict[int, RecordReview] = Field(default_factory=dict)
    orphaned: list[RecordReview] = Field(default_factory=list)
