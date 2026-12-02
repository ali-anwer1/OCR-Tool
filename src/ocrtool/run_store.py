"""Local run directory discovery, upload validation, and artifact listing."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

import pypdfium2 as pdfium

from ocrtool.crops import resolve_source_file
from ocrtool.preprocess import SUPPORTED_IMAGE_EXTS, SUPPORTED_PDF_EXTS, parse_page_range
from ocrtool.schemas import DocumentElements, JobState
from ocrtool.templates import list_templates
from ocrtool.utils import RUN_ID_RE, _utc_now_iso, safe_resolve_under

SUPPORTED_UPLOAD_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS

_RESERVED_FILENAMES = frozenset(
    {
        "job.json",
        "elements.json",
        "document.md",
        "document.docx",
        "requirements.json",
        "validation_report.md",
    }
)


def _sanitize_upload_filename(filename: str) -> tuple[str, str]:
    """Return (original_display_name, safe_disk_filename) for an uploaded file."""
    raw_name = Path(filename.replace("\\", "/")).name or "upload.pdf"
    ext = Path(raw_name).suffix.lower()
    if ext not in SUPPORTED_UPLOAD_EXTS:
        raise ValueError(
            f"Unsupported file format '{ext or '<none>'}'. Supported: {', '.join(sorted(SUPPORTED_UPLOAD_EXTS))}"
        )
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name).stem).strip("._") or "source"
    safe_name = f"{stem[:64]}{ext}"
    if safe_name.lower() in _RESERVED_FILENAMES:
        safe_name = f"src_{safe_name}"
    return raw_name, safe_name


def _discover_templates_run(run_dir: Path) -> list[str]:
    found: list[str] = []
    for tpl in list_templates():
        if (run_dir / f"{tpl}.json").exists():
            found.append(tpl)
        elif tpl == "compliance_matrix" and (run_dir / "requirements.json").exists():
            found.append(tpl)
    return found


def _validate_upload_pages(file_path: Path, ext: str, pages: str | None) -> None:
    if pages is None:
        return
    clean = pages.strip()
    if not clean:
        return
    if ext in SUPPORTED_IMAGE_EXTS:
        parse_page_range(clean, 1)
        return
    if ext in SUPPORTED_PDF_EXTS:
        try:
            pdf = pdfium.PdfDocument(str(file_path))
        except Exception as exc:
            raise ValueError(
                f"Cannot read PDF page count to validate pages '{clean}': {exc}"
            ) from exc
        try:
            total = len(pdf)
        finally:
            pdf.close()
        parse_page_range(clean, total)
        return
    raise ValueError(f"Unsupported file format '{ext}' for page selection")


def synthesize_job_from_dir(run_id: str, run_dir: Path, *, is_external: bool) -> JobState:
    """Synthesize a JobState for CLI output directories lacking job.json."""
    el_path = run_dir / "elements.json"
    source_file = run_dir.name
    created_at = _utc_now_iso()
    if el_path.exists():
        doc_el = DocumentElements.model_validate_json(el_path.read_text(encoding="utf-8"))
        source_file = doc_el.source_file
        created_at = doc_el.generated_at or created_at
        status = "done"
        stage_msg = f"Loaded existing extraction ({len(doc_el.pages)} page(s), {len(doc_el.elements)} elements)"
    else:
        status = "failed"
        stage_msg = "Missing elements.json"

    return JobState(
        run_id=run_id,
        source_file=source_file,
        created_at=created_at,
        updated_at=created_at,
        status=status,  # type: ignore[arg-type]
        stage_message=stage_msg,
        templates_run=_discover_templates_run(run_dir),
        is_external=is_external,
    )


def resolve_source_for_run(run_dir: Path, job: JobState) -> Path | None:
    """Locate the original source PDF/image for a workspace or --open run."""
    if job.source_relpath:
        try:
            cand = safe_resolve_under(run_dir, job.source_relpath)
            if cand.exists():
                return cand
        except (ValueError, PermissionError):
            pass
    el_path = run_dir / "elements.json"
    if el_path.exists():
        try:
            doc_el = DocumentElements.model_validate_json(el_path.read_text(encoding="utf-8"))
            return resolve_source_file(run_dir, doc_el)
        except Exception:
            return None
    return None


def list_run_artifacts(run_dir: Path, job: JobState) -> dict[str, Any]:
    """Enumerate extraction, template, review, and crop artifacts in run_dir."""
    artifacts: dict[str, Any] = {
        "elements": "elements.json" if (run_dir / "elements.json").exists() else None,
        "markdown": "document.md" if (run_dir / "document.md").exists() else None,
        "docx": "document.docx" if (run_dir / "document.docx").exists() else None,
        "templates": {},
        "crops_count": 0,
        "has_source_pages": resolve_source_for_run(run_dir, job) is not None,
    }
    crops_dir = run_dir / "crops"
    if crops_dir.exists() and crops_dir.is_dir():
        artifacts["crops_count"] = sum(1 for p in crops_dir.glob("*.png") if p.is_file())

    for tpl in list_templates():
        tpl_files: dict[str, str] = {}
        candidates = {
            "json": f"{tpl}.json",
            "report": f"{tpl}_report.md",
            "xlsx": f"{tpl}.xlsx",
            "csv": f"{tpl}.csv",
            "review_json": f"{tpl}_review.json",
            "reviewed_xlsx": f"{tpl}_reviewed.xlsx",
            "reviewed_csv": f"{tpl}_reviewed.csv",
        }
        for key, fname in candidates.items():
            if (run_dir / fname).exists():
                tpl_files[key] = fname
        if tpl == "compliance_matrix" and "json" not in tpl_files and (run_dir / "requirements.json").exists():
            tpl_files["json"] = "requirements.json"
            if (run_dir / "validation_report.md").exists():
                tpl_files["report"] = "validation_report.md"
            if (run_dir / "requirements.xlsx").exists():
                tpl_files["xlsx"] = "requirements.xlsx"
            if (run_dir / "requirements.csv").exists():
                tpl_files["csv"] = "requirements.csv"
        if tpl_files:
            artifacts["templates"][tpl] = tpl_files
    return artifacts


def collect_run_summaries(
    runs_dir: Path,
    external_runs: dict[str, Path],
    get_job: Callable[[str], JobState],
) -> list[dict[str, Any]]:
    """Collect and sort run summaries (external runs first, then newest first)."""
    entries: list[tuple[str, Path, bool]] = []
    for ext_id, ext_path in external_runs.items():
        entries.append((ext_id, ext_path, True))

    if runs_dir.exists():
        for child in runs_dir.iterdir():
            if not child.is_dir():
                continue
            if child.name.startswith((".", "_")) or not RUN_ID_RE.match(child.name):
                continue
            if (child / "job.json").exists() or (child / "elements.json").exists():
                entries.append((child.name, child, False))

    items: list[dict[str, Any]] = []
    for run_id, rdir, _ in entries:
        try:
            job = get_job(run_id)
        except Exception:
            continue
        page_count = 0
        element_count = 0
        el_path = rdir / "elements.json"
        if el_path.exists():
            try:
                doc_el = DocumentElements.model_validate_json(el_path.read_text(encoding="utf-8"))
                page_count = len(doc_el.pages)
                element_count = len(doc_el.elements)
            except Exception:
                pass
        items.append(
            {
                "run_id": job.run_id,
                "source_file": job.source_file,
                "created_at": job.created_at,
                "updated_at": job.updated_at,
                "status": job.status,
                "stage_message": job.stage_message,
                "progress": job.progress.model_dump(),
                "page_count": page_count,
                "element_count": element_count,
                "templates_run": job.templates_run,
                "is_external": job.is_external,
                "error": job.error,
            }
        )

    ext_items = [x for x in items if x["is_external"]]
    norm_items = sorted(
        (x for x in items if not x["is_external"]),
        key=lambda x: x["created_at"],
        reverse=True,
    )
    return ext_items + norm_items
