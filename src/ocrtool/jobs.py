"""Local run store, cached page rasterization, and sequential background job queue."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx

import ocrtool.confidence as _confidence_mod
from ocrtool.config import (
    DEFAULT_LOW_CONF_THRESHOLD,
    DEFAULT_MAX_UPLOAD_BYTES,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    DEFAULT_VISION_MODEL,
)
from ocrtool.extract import (
    _enforce_offline_env,
    build_converter,
    extract_document,
    resolve_models_dir,
)
from ocrtool.handwriting import resolve_mode
from ocrtool.llm import OllamaRequestError, is_oom_error_message, run_template_pipeline
from ocrtool.render import SourceRenderError, render_source_page_to_png
from ocrtool.review import reconcile_and_save_review_state
from ocrtool.run_store import (
    _RESERVED_FILENAMES,
    SUPPORTED_UPLOAD_EXTS,
    _discover_templates_run,
    _sanitize_upload_filename,
    _validate_upload_pages,
    collect_run_summaries,
    list_run_artifacts,
    resolve_source_for_run,
    synthesize_job_from_dir,
)
from ocrtool.schemas import DocumentElements, ExtractionMode, JobProgress, JobState
from ocrtool.settings import SettingsStore
from ocrtool.templates import get_template
from ocrtool.utils import (
    RUN_ID_RE,
    _atomic_write_text,
    _utc_now_iso,
    safe_resolve_under,
    validate_run_id,
)

ACTIVE_JOB_STATUSES = frozenset({"queued", "preprocessing", "extracting", "running_template"})
INTERRUPTED_JOB_ERROR = "Interrupted: server stopped before this job finished"


class RunBusyError(RuntimeError):
    """Raised when a template job is submitted for a run that already has an active job."""


class UploadTooLargeError(ValueError):
    """Raised when an uploaded document exceeds the configured maximum size."""


class JobManager:
    """Manages local runs, sequential extraction/LLM workers, and converter reuse."""

    def __init__(
        self,
        runs_dir: Path,
        *,
        models_dir: Path | None = None,
        ollama_url: str = DEFAULT_OLLAMA_URL,
        open_dir: Path | None = None,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    ) -> None:
        self.runs_dir = runs_dir.resolve()
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir = models_dir
        self.ollama_url = ollama_url
        self.max_upload_bytes = max(1, int(max_upload_bytes))

        self._lock = threading.Lock()
        self._converter_lock = threading.Lock()
        self._warmup_lock = threading.Lock()
        self._shutting_down = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocrtool-worker")
        self._converter_cache: dict[tuple[str, bool], Any] = {}
        self._warmup_state: dict[str, Any] = {
            "ocr": "ready",
            "vision_model": "skipped",
            "detail": None,
        }
        self._prewarm_thread: threading.Thread | None = None
        self._external_runs: dict[str, Path] = {}
        self.default_open_run_id: str | None = None
        self.settings_store = SettingsStore(self.runs_dir)

        if open_dir is not None:
            resolved_open = open_dir.resolve()
            if not resolved_open.exists() or not resolved_open.is_dir():
                raise FileNotFoundError(f"--open directory not found: {open_dir}")
            slug = re.sub(r"[^A-Za-z0-9._-]+", "_", resolved_open.name).strip("._") or "dir"
            ext_id = f"open_{slug[:48]}"
            self._external_runs[ext_id] = resolved_open
            self.default_open_run_id = ext_id

        self._mark_active_jobs_interrupted()

    def _write_job_unlocked(self, run_dir: Path, job: JobState) -> None:
        job.updated_at = _utc_now_iso()
        _atomic_write_text(self._job_path(run_dir), job.model_dump_json(indent=2))

    def _read_job_unlocked(self, run_id: str, run_dir: Path) -> JobState:
        is_ext = run_id in self._external_runs
        jpath = self._job_path(run_dir)
        if jpath.exists():
            job = JobState.model_validate_json(jpath.read_text(encoding="utf-8"))
            job.run_id = run_id
            job.is_external = is_ext
            discovered = _discover_templates_run(run_dir)
            if discovered != job.templates_run:
                job.templates_run = discovered
            return job
        return synthesize_job_from_dir(run_id, run_dir, is_external=is_ext)

    def _mark_active_jobs_interrupted(self) -> None:
        if not self.runs_dir.exists():
            return
        with self._lock:
            for child in self.runs_dir.iterdir():
                if not child.is_dir():
                    continue
                if child.name.startswith((".", "_")) or not RUN_ID_RE.match(child.name):
                    continue
                jpath = self._job_path(child)
                if not jpath.exists():
                    continue
                try:
                    job = JobState.model_validate_json(jpath.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if job.status in ACTIVE_JOB_STATUSES:
                    job.status = "failed"
                    job.error = INTERRUPTED_JOB_ERROR
                    job.stage_message = f"Failed: {INTERRUPTED_JOB_ERROR}"
                    self._write_job_unlocked(child, job)

    def shutdown(self, wait: bool = False) -> None:
        self._shutting_down = True
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._mark_active_jobs_interrupted()

    def get_run_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        if run_id in self._external_runs:
            return self._external_runs[run_id]
        run_dir = safe_resolve_under(self.runs_dir, run_id)
        if not run_dir.exists() or not run_dir.is_dir():
            raise FileNotFoundError(f"Run '{run_id}' not found")
        return run_dir

    def _job_path(self, run_dir: Path) -> Path:
        return run_dir / "job.json"

    def _save_job(self, run_dir: Path, job: JobState) -> None:
        with self._lock:
            self._write_job_unlocked(run_dir, job)

    def get_job(self, run_id: str) -> JobState:
        run_dir = self.get_run_dir(run_id)
        is_ext = run_id in self._external_runs
        jpath = self._job_path(run_dir)
        if jpath.exists():
            with self._lock:
                job = JobState.model_validate_json(jpath.read_text(encoding="utf-8"))
            job.run_id = run_id
            job.is_external = is_ext
            discovered = _discover_templates_run(run_dir)
            if discovered != job.templates_run:
                job.templates_run = discovered
            return job
        return synthesize_job_from_dir(run_id, run_dir, is_external=is_ext)

    def get_elements(self, run_id: str) -> DocumentElements:
        run_dir = self.get_run_dir(run_id)
        el_path = run_dir / "elements.json"
        if not el_path.exists():
            raise FileNotFoundError(f"elements.json not yet generated for run '{run_id}'")
        return DocumentElements.model_validate_json(el_path.read_text(encoding="utf-8"))

    def list_runs(self) -> list[dict[str, Any]]:
        return collect_run_summaries(self.runs_dir, self._external_runs, self.get_job)

    def _resolve_source_for_run(self, run_dir: Path, job: JobState) -> Path | None:
        return resolve_source_for_run(run_dir, job)

    def list_artifacts(self, run_id: str) -> dict[str, Any]:
        run_dir = self.get_run_dir(run_id)
        job = self.get_job(run_id)
        return list_run_artifacts(run_dir, job)

    def _get_or_build_converter(
        self,
        table_mode: Literal["fast", "accurate"],
        force_ocr: bool,
    ) -> Any:
        key = (table_mode, force_ocr)
        with self._converter_lock:
            with self._lock:
                cached = self._converter_cache.get(key)
            if cached is not None:
                return cached

            resolved_models = resolve_models_dir(self.models_dir)
            _enforce_offline_env(resolved_models)
            conv = build_converter(
                table_mode=table_mode,
                force_ocr=force_ocr,
                docling_models_dir=resolved_models / "docling",
            )
            with self._lock:
                self._converter_cache.setdefault(key, conv)
                return self._converter_cache[key]

    def get_warmup_state(self) -> dict[str, Any]:
        """Return current startup warm-up status for /api/health."""
        with self._warmup_lock:
            return dict(self._warmup_state)

    def _set_warmup_state(self, **updates: Any) -> None:
        with self._warmup_lock:
            self._warmup_state.update(updates)

    def _record_model_failure(self, model_name: str, error: str) -> None:
        self.settings_store.record_failed_model(model_name, error)

    def start_prewarm(self, vision_model: str | None = None) -> None:
        """Start background pre-warming of Docling, RapidOCR, and optional vision model."""
        target_vision = (
            (vision_model or "").strip()
            or self.settings_store.load().vision_model
            or DEFAULT_VISION_MODEL
        )
        with self._warmup_lock:
            if self._prewarm_thread is not None and self._prewarm_thread.is_alive():
                return
            self._warmup_state = {
                "ocr": "loading",
                "vision_model": "skipped",
                "detail": "Preparing models (first run only)\u2026",
            }
            thread = threading.Thread(
                target=self._prewarm_worker,
                args=(target_vision,),
                name="ocrtool-prewarm",
                daemon=True,
            )
            self._prewarm_thread = thread
        thread.start()

    def _prewarm_worker(self, vision_model: str) -> None:
        try:
            self._get_or_build_converter(table_mode="fast", force_ocr=False)
            if self._shutting_down:
                return
            resolved_models = resolve_models_dir(self.models_dir)
            _confidence_mod.get_rapidocr_reader(resolved_models / "docling" / "RapidOcr")
            self._set_warmup_state(ocr="ready", detail=None)
        except Exception as exc:
            self._set_warmup_state(ocr="failed", detail=f"{type(exc).__name__}: {exc}")
            return

        if self._shutting_down:
            return

        base_url = self.ollama_url.rstrip("/")
        try:
            with httpx.Client(timeout=2.0) as client:
                tags_resp = client.get(f"{base_url}/api/tags")
                tags_resp.raise_for_status()
                payload = tags_resp.json()
        except Exception:
            self._set_warmup_state(vision_model="skipped")
            return

        installed = {
            str(m.get("name"))
            for m in payload.get("models", [])
            if isinstance(m, dict) and m.get("name")
        }
        if not vision_model or vision_model not in installed:
            self._set_warmup_state(vision_model="skipped")
            return

        self._set_warmup_state(vision_model="loading")
        try:
            with httpx.Client(timeout=120.0) as client:
                gen_resp = client.post(
                    f"{base_url}/api/generate",
                    json={"model": vision_model, "keep_alive": "30m"},
                )
                if gen_resp.status_code >= 400:
                    err = gen_resp.text[:300]
                    self._set_warmup_state(vision_model="failed", detail=err)
                    if is_oom_error_message(err):
                        self._record_model_failure(vision_model, err)
                    return
                gen_data = gen_resp.json()
                if isinstance(gen_data, dict) and gen_data.get("error"):
                    err = str(gen_data["error"])
                    self._set_warmup_state(vision_model="failed", detail=err)
                    if is_oom_error_message(err):
                        self._record_model_failure(vision_model, err)
                    return
            self._set_warmup_state(vision_model="ready")
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            self._set_warmup_state(vision_model="failed", detail=err)
            if is_oom_error_message(err):
                self._record_model_failure(vision_model, err)

    def submit_upload_path(
        self,
        filename: str,
        staged_path: Path,
        *,
        preprocess: bool = True,
        photo: bool = False,
        mode: ExtractionMode | None = None,
        force_ocr: bool = False,
        table_mode: Literal["fast", "accurate"] = "fast",
        pages: str | None = None,
        crops: bool = False,
        dpi: int = 250,
        template: str | None = None,
        model: str | None = None,
        vision_model: str | None = None,
        think: bool = False,
    ) -> JobState:
        settings = self.settings_store.load()
        effective_model = (model or "").strip() or settings.text_model or DEFAULT_MODEL
        effective_vision_model = (
            (vision_model or "").strip() or settings.vision_model or DEFAULT_VISION_MODEL
        )
        effective_mode = resolve_mode(mode, photo=photo)
        effective_photo = effective_mode == "photo"
        try:
            orig_name, safe_disk_name = _sanitize_upload_filename(filename)
            if template:
                get_template(template)
            if not staged_path.exists():
                raise ValueError("Uploaded file is missing")
            size_bytes = staged_path.stat().st_size
            if size_bytes <= 0:
                raise ValueError("Uploaded file is empty")
            if size_bytes > self.max_upload_bytes:
                raise UploadTooLargeError(
                    f"Uploaded file exceeds maximum allowed size ({self.max_upload_bytes} bytes)"
                )
            ext = Path(safe_disk_name).suffix.lower()
            _validate_upload_pages(staged_path, ext, pages)

            local_now = datetime.now().astimezone()
            utc_now = local_now.astimezone(timezone.utc)
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(orig_name).stem).strip("_-")[:24] or "doc"
            run_id = f"{local_now.strftime('%Y%m%d_%H%M%S')}_{slug}_{uuid.uuid4().hex[:6]}"
            run_dir = safe_resolve_under(self.runs_dir, run_id)
            run_dir.mkdir(parents=True, exist_ok=True)

            src_path = safe_resolve_under(run_dir, safe_disk_name)
            os.replace(str(staged_path), str(src_path))
        except Exception:
            staged_path.unlink(missing_ok=True)
            raise

        now_iso = utc_now.strftime("%Y-%m-%dT%H:%M:%SZ")
        job = JobState(
            run_id=run_id,
            source_file=orig_name,
            source_relpath=safe_disk_name,
            created_at=now_iso,
            updated_at=now_iso,
            status="queued",
            stage_message="Queued for OCR extraction",
            options={
                "preprocess": preprocess,
                "photo": effective_photo,
                "mode": effective_mode,
                "force_ocr": force_ocr,
                "table_mode": table_mode,
                "pages": pages,
                "crops": crops,
                "dpi": dpi,
                "template": template,
                "model": effective_model,
                "vision_model": effective_vision_model,
                "think": think,
            },
        )
        self._save_job(run_dir, job)
        self._executor.submit(
            self._run_extraction_job,
            run_id,
            src_path,
            preprocess=preprocess,
            photo=effective_photo,
            mode=effective_mode,
            force_ocr=force_ocr,
            table_mode=table_mode,
            pages=pages,
            crops=crops,
            dpi=dpi,
            template=template,
            model=effective_model,
            vision_model=effective_vision_model,
            think=think,
        )
        return job

    def submit_upload(
        self,
        filename: str,
        content: bytes,
        *,
        preprocess: bool = True,
        photo: bool = False,
        mode: ExtractionMode | None = None,
        force_ocr: bool = False,
        table_mode: Literal["fast", "accurate"] = "fast",
        pages: str | None = None,
        crops: bool = False,
        dpi: int = 250,
        template: str | None = None,
        model: str | None = None,
        vision_model: str | None = None,
        think: bool = False,
    ) -> JobState:
        if not content:
            raise ValueError("Uploaded file is empty")
        if len(content) > self.max_upload_bytes:
            raise UploadTooLargeError(
                f"Uploaded file exceeds maximum allowed size ({self.max_upload_bytes} bytes)"
            )
        _sanitize_upload_filename(filename)
        if template:
            get_template(template)

        tmp_dir = self.runs_dir / "_tmp_uploads"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".upload_", suffix=".tmp", dir=str(tmp_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(content)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        return self.submit_upload_path(
            filename,
            tmp_path,
            preprocess=preprocess,
            photo=photo,
            mode=mode,
            force_ocr=force_ocr,
            table_mode=table_mode,
            pages=pages,
            crops=crops,
            dpi=dpi,
            template=template,
            model=model,
            vision_model=vision_model,
            think=think,
        )

    def _run_extraction_job(
        self,
        run_id: str,
        src_path: Path,
        *,
        preprocess: bool,
        photo: bool,
        mode: ExtractionMode = "document",
        force_ocr: bool,
        table_mode: Literal["fast", "accurate"],
        pages: str | None,
        crops: bool,
        dpi: int,
        template: str | None,
        model: str,
        vision_model: str = DEFAULT_VISION_MODEL,
        think: bool,
    ) -> None:
        run_dir = self.get_run_dir(run_id)
        job = self.get_job(run_id)
        if self._shutting_down:
            return
        try:
            job.status = "preprocessing" if preprocess else "extracting"
            job.stage_message = (
                "Preprocessing pages and loading OCR models..."
                if preprocess
                else "Running Docling layout & OCR extraction..."
            )
            self._save_job(run_dir, job)

            conv = (
                None
                if mode == "handwriting"
                else self._get_or_build_converter(table_mode=table_mode, force_ocr=force_ocr)
            )
            if self._shutting_down:
                return
            job.status = "extracting"
            job.stage_message = (
                "Reading handwritten lines with vision model..."
                if mode == "handwriting"
                else "Extracting layout, tables, and OCR confidence..."
            )
            self._save_job(run_dir, job)

            res = extract_document(
                input_path=src_path,
                out_dir=run_dir,
                preprocess=preprocess,
                force_ocr=force_ocr,
                table_mode=table_mode,
                models_dir=self.models_dir,
                dpi=dpi,
                photo=photo,
                mode=mode,
                pages=pages or None,
                converter=conv,
                crops=crops,
                vision_model=vision_model,
                ollama_url=self.ollama_url,
                on_model_error=self._record_model_failure,
            )
            if self._shutting_down:
                return
            doc_el: DocumentElements = res["doc_elements"]
            job.source_file = doc_el.source_file

            if template:
                self._execute_template_step(
                    run_id,
                    run_dir,
                    job,
                    template=template,
                    model=model,
                    think=think,
                    crops=crops,
                    source_path=src_path,
                )
            if self._shutting_down:
                return

            job.status = "done"
            job.error = None
            job.templates_run = _discover_templates_run(run_dir)
            job.progress = JobProgress(current=1, total=1, detail="Completed")
            job.stage_message = (
                f"Done: {len(doc_el.pages)} page(s), {len(doc_el.elements)} elements"
            )
            self._save_job(run_dir, job)
        except Exception as exc:
            if self._shutting_down:
                return
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage_message = f"Failed: {job.error}"
            self._save_job(run_dir, job)

    def _execute_template_step(
        self,
        run_id: str,
        run_dir: Path,
        job: JobState,
        *,
        template: str,
        model: str,
        think: bool,
        crops: bool,
        low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
        source_path: Path | None = None,
    ) -> None:
        job.status = "running_template"
        job.stage_message = f"Running template '{template}' via {model}..."
        job.progress = JobProgress(current=0, total=0, detail="Preparing chunks")
        self._save_job(run_dir, job)

        def _on_progress(current: int, total: int, detail: str) -> None:
            job.progress = JobProgress(current=current, total=total, detail=detail)
            job.stage_message = f"Running '{template}': {detail}"
            self._save_job(run_dir, job)

        try:
            output, _ = run_template_pipeline(
                out_dir=run_dir,
                template_name=template,
                model=model,
                ollama_url=self.ollama_url,
                think=think,
                low_conf_threshold=low_conf_threshold,
                write_xlsx=True,
                write_csv=True,
                crops=crops,
                source_path=source_path,
                on_progress=_on_progress,
            )
        except Exception as exc:
            err = str(exc)
            if is_oom_error_message(err) or isinstance(exc, OllamaRequestError):
                self._record_model_failure(model, err)
            raise

        for call_info in output.llm_calls:
            if call_info.status == "failed" and call_info.error:
                if is_oom_error_message(call_info.error):
                    self._record_model_failure(model, call_info.error)
                    break

        reconcile_and_save_review_state(run_dir, template, output=output)

    def submit_template(
        self,
        run_id: str,
        template: str,
        *,
        model: str | None = None,
        think: bool = False,
        crops: bool = False,
        low_conf_threshold: float = DEFAULT_LOW_CONF_THRESHOLD,
    ) -> JobState:
        get_template(template)
        run_dir = self.get_run_dir(run_id)
        if not (run_dir / "elements.json").exists():
            raise FileNotFoundError(f"elements.json not found for run '{run_id}'")
        effective_model = (
            (model or "").strip()
            or self.settings_store.load().text_model
            or DEFAULT_MODEL
        )

        with self._lock:
            job = self._read_job_unlocked(run_id, run_dir)
            if job.status in ACTIVE_JOB_STATUSES:
                raise RunBusyError(
                    f"Run '{run_id}' already has an active job (status='{job.status}')"
                )
            job.status = "queued"
            job.error = None
            job.stage_message = f"Queued template '{template}'"
            job.progress = JobProgress(current=0, total=0, detail="Queued")
            self._write_job_unlocked(run_dir, job)

        self._executor.submit(
            self._run_template_job,
            run_id,
            template=template,
            model=effective_model,
            think=think,
            crops=crops,
            low_conf_threshold=low_conf_threshold,
        )
        return job

    def _run_template_job(
        self,
        run_id: str,
        *,
        template: str,
        model: str,
        think: bool,
        crops: bool,
        low_conf_threshold: float,
    ) -> None:
        run_dir = self.get_run_dir(run_id)
        job = self.get_job(run_id)
        if self._shutting_down:
            return
        src_path = self._resolve_source_for_run(run_dir, job)
        try:
            self._execute_template_step(
                run_id,
                run_dir,
                job,
                template=template,
                model=model,
                think=think,
                crops=crops,
                low_conf_threshold=low_conf_threshold,
                source_path=src_path,
            )
            if self._shutting_down:
                return
            job.status = "done"
            job.error = None
            job.templates_run = _discover_templates_run(run_dir)
            job.progress = JobProgress(current=1, total=1, detail="Completed")
            job.stage_message = f"Template '{template}' complete"
            self._save_job(run_dir, job)
        except Exception as exc:
            if self._shutting_down:
                return
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage_message = f"Template '{template}' failed: {job.error}"
            self._save_job(run_dir, job)

    def render_page_png(self, run_id: str, page_no: int, dpi: int = 180) -> Path:
        if page_no < 1:
            raise ValueError("Page number must be >= 1")
        run_dir = self.get_run_dir(run_id)
        if run_id in self._external_runs:
            cache_dir = safe_resolve_under(self.runs_dir, f"_external_cache/{run_id}")
        else:
            cache_dir = run_dir / "_page_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = cache_dir / f"page_{page_no}.png"
        if cache_path.exists():
            return cache_path

        job = self.get_job(run_id)
        src_path = self._resolve_source_for_run(run_dir, job)
        if src_path is None or not src_path.exists():
            raise FileNotFoundError(f"Original source file not found for run '{run_id}'")

        fd, tmp_name = tempfile.mkstemp(prefix=f".page_{page_no}.", suffix=".png", dir=str(cache_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)

        try:
            render_source_page_to_png(src_path, page_no, tmp_path, dpi=dpi)
            os.replace(str(tmp_path), str(cache_path))
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        return cache_path
