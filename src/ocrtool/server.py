"""FastAPI offline local web server and REST API for ocrtool."""

from __future__ import annotations

import mimetypes
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from markdown_it import MarkdownIt
from pydantic import BaseModel, Field

from ocrtool.config import ALLOWED_PHONE_SESSION_MINUTES
from ocrtool.extract import resolve_models_dir
from ocrtool.jobs import (
    DEFAULT_MAX_UPLOAD_BYTES,
    JobManager,
    RunBusyError,
    SourceRenderError,
    UploadTooLargeError,
    _sanitize_upload_filename,
    safe_resolve_under,
    validate_run_id,
)
from ocrtool.llm import DEFAULT_MODEL, DEFAULT_OLLAMA_URL
from ocrtool.phone import PhoneSessionManager
from ocrtool.review import (
    export_reviewed_spreadsheet,
    load_review_state,
    load_template_output,
    merge_template_with_review,
    update_record_review,
)
from ocrtool.schemas import (
    DEFAULT_LOW_CONF_THRESHOLD,
    ExtractionMode,
    ReviewStatus,
    ScalarFieldValue,
)
from ocrtool.settings import OllamaHealthCache
from ocrtool.templates import TEMPLATES, get_template, list_templates

_WEB_DIR = Path(__file__).resolve().parent / "web"
_STATIC_DIR = _WEB_DIR / "static"
_MD_RENDERER = MarkdownIt("commonmark", {"html": False}).enable("table")


class TemplateRunRequest(BaseModel):
    """Request payload for running a template on an existing run."""

    model: str | None = None
    think: bool = False
    crops: bool = False
    low_conf_threshold: float = Field(default=DEFAULT_LOW_CONF_THRESHOLD, ge=0.0, le=1.0)


class SettingsUpdateRequest(BaseModel):
    """Request payload for updating persisted UI model and mode defaults."""

    text_model: str | None = None
    vision_model: str | None = None
    default_mode: ExtractionMode | None = None
    phone_port: int | None = Field(default=None, ge=1, le=65535)
    phone_session_minutes: int | None = None


class PhoneSessionCreateRequest(BaseModel):
    """Request payload for starting or rotating a LAN phone-upload session."""

    minutes: int | None = None
    mode: ExtractionMode | None = "photo"
    ip: str | None = None


class ReviewPatchRequest(BaseModel):
    """Request payload for updating human review overrides on a record row."""

    review_status: ReviewStatus | None = None
    edited_fields: dict[str, ScalarFieldValue] | None = None
    reviewer_note: str | None = None
    reset: bool = False


class ExportReviewedRequest(BaseModel):
    """Optional options for generating reviewed Excel/CSV exports."""

    low_conf_threshold: float = Field(default=DEFAULT_LOW_CONF_THRESHOLD, ge=0.0, le=1.0)


def _get_manager(request: Request) -> JobManager:
    return request.app.state.manager


def _resolve_run_dir_or_http(manager: JobManager, run_id: str) -> Path:
    try:
        return manager.get_run_dir(run_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def create_app(
    runs_dir: Path,
    *,
    models_dir: Path | None = None,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    open_dir: Path | None = None,
    manager: JobManager | None = None,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    prewarm: bool = False,
    health_cache_ttl_sec: float = 300.0,
    phone_port: int | None = None,
    phone_session_manager: PhoneSessionManager | None = None,
) -> FastAPI:
    """Create the 100% offline FastAPI workbench application."""
    owns_manager = manager is None
    job_manager = (
        manager
        if manager is not None
        else JobManager(
            runs_dir=runs_dir,
            models_dir=models_dir,
            ollama_url=ollama_url,
            open_dir=open_dir,
            max_upload_bytes=max_upload_bytes,
        )
    )
    phone_mgr = (
        phone_session_manager
        if phone_session_manager is not None
        else PhoneSessionManager(job_manager, default_port=phone_port)
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if prewarm:
            job_manager.start_prewarm()
        try:
            yield
        finally:
            phone_mgr.shutdown()
            if owns_manager:
                job_manager.shutdown(wait=False)

    app = FastAPI(
        title="ocrtool",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.manager = job_manager
    app.state.phone_manager = phone_mgr
    app.state.ollama_url = ollama_url
    app.state.models_dir = models_dir
    app.state.ollama_cache = OllamaHealthCache(
        ollama_url=ollama_url,
        ttl_sec=health_cache_ttl_sec,
    )

    _STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        index_path = _WEB_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="UI index.html not found")
        return FileResponse(
            str(index_path),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/health")
    def api_health(request: Request) -> dict[str, Any]:
        mgr = _get_manager(request)
        models_ok = True
        models_path_str = ""
        models_error: str | None = None
        try:
            resolved_models = resolve_models_dir(request.app.state.models_dir)
            models_path_str = str(resolved_models / "docling")
        except FileNotFoundError as exc:
            models_ok = False
            models_error = str(exc)

        base_url = str(request.app.state.ollama_url).rstrip("/")
        ollama_status = request.app.state.ollama_cache.get()
        settings = mgr.settings_store.load()

        templates_meta = [
            {
                "name": spec.name,
                "display_name": spec.display_name,
                "columns": [{"key": k, "label": lbl} for k, lbl in spec.columns],
            }
            for spec in TEMPLATES.values()
        ]
        return {
            "status": "ok",
            "offline": True,
            "models_ok": models_ok,
            "models_dir": models_path_str,
            "models_error": models_error,
            "ollama_ok": ollama_status["ollama_ok"],
            "ollama_url": base_url,
            "ollama_models": ollama_status["ollama_models"],
            "ollama_model_info": ollama_status["ollama_model_info"],
            "ollama_error": ollama_status["ollama_error"],
            "failed_models": settings.failed_models,
            "default_model": settings.text_model,
            "default_vision_model": settings.vision_model,
            "default_mode": settings.default_mode,
            "low_conf_threshold": DEFAULT_LOW_CONF_THRESHOLD,
            "default_open_run_id": mgr.default_open_run_id,
            "templates": templates_meta,
            "warmup": mgr.get_warmup_state(),
        }

    @app.get("/api/settings")
    def api_get_settings(request: Request) -> dict[str, Any]:
        mgr = _get_manager(request)
        return mgr.settings_store.load().model_dump()

    @app.put("/api/settings")
    def api_put_settings(request: Request, body: SettingsUpdateRequest) -> dict[str, Any]:
        mgr = _get_manager(request)
        current = mgr.settings_store.load()
        if body.text_model is not None and not body.text_model.strip():
            raise HTTPException(status_code=400, detail="Text model cannot be empty")
        if body.vision_model is not None and not body.vision_model.strip():
            raise HTTPException(status_code=400, detail="Handwriting model cannot be empty")
        if (
            body.phone_session_minutes is not None
            and body.phone_session_minutes not in ALLOWED_PHONE_SESSION_MINUTES
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Phone session duration must be one of {ALLOWED_PHONE_SESSION_MINUTES} minutes",
            )

        target_text = body.text_model.strip() if body.text_model is not None else current.text_model
        target_vision = (
            body.vision_model.strip() if body.vision_model is not None else current.vision_model
        )

        warning: str | None = None
        if body.text_model is not None or body.vision_model is not None:
            ollama_status = request.app.state.ollama_cache.get(force_refresh=True)
            if ollama_status["ollama_ok"]:
                by_name = {m["name"]: m for m in ollama_status["ollama_model_info"]}
                if target_text not in by_name:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Text model '{target_text}' is not installed in Ollama",
                    )
                if target_vision not in by_name:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Handwriting model '{target_vision}' is not installed in Ollama",
                    )
                vision_caps = [str(c).lower() for c in by_name[target_vision].get("capabilities", [])]
                if "vision" not in vision_caps:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Model '{target_vision}' does not support vision capability",
                    )
            else:
                warning = "Ollama is unreachable; saved settings without verifying installed models."

        updated = mgr.settings_store.update(
            text_model=target_text if body.text_model is not None else None,
            vision_model=target_vision if body.vision_model is not None else None,
            default_mode=body.default_mode,
            phone_port=body.phone_port,
            phone_session_minutes=body.phone_session_minutes,
        )
        return {**updated.model_dump(), "warning": warning}

    @app.post("/api/phone/session")
    def api_start_phone_session(
        request: Request,
        body: PhoneSessionCreateRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        req = body or PhoneSessionCreateRequest()
        pmgr: PhoneSessionManager = request.app.state.phone_manager
        try:
            return pmgr.start_session(
                minutes=req.minutes,
                mode=req.mode,
                preferred_ip=req.ip,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Could not start phone upload server on port {pmgr._effective_port()}: {exc}",
            ) from exc

    @app.get("/api/phone/session")
    def api_get_phone_session(request: Request, ip: str | None = None) -> dict[str, Any]:
        pmgr: PhoneSessionManager = request.app.state.phone_manager
        return pmgr.get_status(selected_ip=ip)

    @app.delete("/api/phone/session")
    def api_stop_phone_session(request: Request) -> dict[str, Any]:
        pmgr: PhoneSessionManager = request.app.state.phone_manager
        return pmgr.stop_session()

    @app.get("/api/runs")
    def api_list_runs(request: Request) -> dict[str, Any]:
        mgr = _get_manager(request)
        return {
            "runs": mgr.list_runs(),
            "default_run_id": mgr.default_open_run_id,
        }

    @app.post("/api/runs", status_code=202)
    async def api_create_run(
        request: Request,
        file: UploadFile = File(...),
        preprocess: bool = Form(True),
        photo: bool = Form(False),
        mode: ExtractionMode | None = Form(None),
        force_ocr: bool = Form(False),
        table_mode: Literal["fast", "accurate"] = Form("fast"),
        pages: str | None = Form(None),
        crops: bool = Form(False),
        dpi: int = Form(250),
        template: str | None = Form(None),
        model: str | None = Form(None),
        vision_model: str | None = Form(None),
        think: bool = Form(False),
    ) -> JSONResponse:
        mgr = _get_manager(request)
        clean_pages = (pages or "").strip() or None
        clean_template = (template or "").strip() or None
        clean_model = (model or "").strip() or None
        clean_vision_model = (vision_model or "").strip() or None
        orig_filename = file.filename or "upload.pdf"

        try:
            _sanitize_upload_filename(orig_filename)
            if clean_template:
                get_template(clean_template)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        tmp_dir = mgr.runs_dir / "_tmp_uploads"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".upload_", suffix=".tmp", dir=str(tmp_dir))
        staged_path = Path(tmp_name)
        total_bytes = 0
        chunk_size = 1024 * 1024
        try:
            with os.fdopen(fd, "wb") as fh:
                while True:
                    chunk = await file.read(chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > mgr.max_upload_bytes:
                        raise UploadTooLargeError(
                            f"Uploaded file exceeds maximum allowed size ({mgr.max_upload_bytes} bytes)"
                        )
                    fh.write(chunk)
            if total_bytes == 0:
                raise ValueError("Uploaded file is empty")

            job = mgr.submit_upload_path(
                orig_filename,
                staged_path,
                preprocess=preprocess,
                photo=photo,
                mode=mode,
                force_ocr=force_ocr,
                table_mode=table_mode,
                pages=clean_pages,
                crops=crops,
                dpi=max(100, min(400, int(dpi))),
                template=clean_template,
                model=clean_model,
                vision_model=clean_vision_model,
                think=think,
            )
        except UploadTooLargeError as exc:
            staged_path.unlink(missing_ok=True)
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            staged_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            staged_path.unlink(missing_ok=True)
            raise
        return JSONResponse(status_code=202, content=job.model_dump())

    @app.get("/api/runs/{run_id}")
    def api_get_run(request: Request, run_id: str) -> dict[str, Any]:
        mgr = _get_manager(request)
        _resolve_run_dir_or_http(mgr, run_id)
        try:
            job = mgr.get_job(run_id)
            artifacts = mgr.list_artifacts(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        pages_summary: list[dict[str, Any]] = []
        engine_info: dict[str, Any] | None = None
        try:
            doc_el = mgr.get_elements(run_id)
            pages_summary = [p.model_dump() for p in doc_el.pages]
            engine_info = doc_el.engine.model_dump()
        except FileNotFoundError:
            pass

        return {
            "job": job.model_dump(),
            "artifacts": artifacts,
            "pages_summary": pages_summary,
            "engine": engine_info,
        }

    @app.get("/api/runs/{run_id}/pages/{page_no}.png")
    def api_get_page_png(request: Request, run_id: str, page_no: int) -> FileResponse:
        mgr = _get_manager(request)
        _resolve_run_dir_or_http(mgr, run_id)
        try:
            png_path = mgr.render_page_png(run_id, page_no)
        except SourceRenderError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(str(png_path), media_type="image/png")

    @app.get("/api/runs/{run_id}/elements")
    def api_get_elements(request: Request, run_id: str) -> dict[str, Any]:
        mgr = _get_manager(request)
        _resolve_run_dir_or_http(mgr, run_id)
        try:
            doc_el = mgr.get_elements(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return doc_el.model_dump()

    @app.post("/api/runs/{run_id}/templates/{template}", status_code=202)
    def api_run_template(
        request: Request,
        run_id: str,
        template: str,
        body: TemplateRunRequest | None = Body(default=None),
    ) -> JSONResponse:
        mgr = _get_manager(request)
        _resolve_run_dir_or_http(mgr, run_id)
        req = body or TemplateRunRequest()
        try:
            get_template(template)
            job = mgr.submit_template(
                run_id,
                template,
                model=(req.model or "").strip() or None,
                think=req.think,
                crops=req.crops,
                low_conf_threshold=req.low_conf_threshold,
            )
        except RunBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(status_code=202, content=job.model_dump())

    @app.get("/api/runs/{run_id}/templates/{template}")
    def api_get_template(request: Request, run_id: str, template: str) -> dict[str, Any]:
        mgr = _get_manager(request)
        run_dir = _resolve_run_dir_or_http(mgr, run_id)
        try:
            spec = get_template(template)
            output = load_template_output(run_dir, template)
            review = load_review_state(run_dir, template)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return merge_template_with_review(output, review, spec=spec)

    @app.patch("/api/runs/{run_id}/templates/{template}/records/{row_index}")
    def api_patch_record_review(
        request: Request,
        run_id: str,
        template: str,
        row_index: int,
        body: ReviewPatchRequest,
    ) -> dict[str, Any]:
        mgr = _get_manager(request)
        run_dir = _resolve_run_dir_or_http(mgr, run_id)
        try:
            spec = get_template(template)
            state, updated_rec = update_record_review(
                run_dir,
                template,
                row_index,
                review_status=body.review_status,
                edited_fields=body.edited_fields,
                reviewer_note=body.reviewer_note,
                reset=body.reset,
            )
            output = load_template_output(run_dir, template)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        merged = merge_template_with_review(output, state, spec=spec)
        merged["updated_record"] = updated_rec.model_dump()
        return merged

    @app.post("/api/runs/{run_id}/templates/{template}/export-reviewed")
    def api_export_reviewed(
        request: Request,
        run_id: str,
        template: str,
        body: ExportReviewedRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        mgr = _get_manager(request)
        run_dir = _resolve_run_dir_or_http(mgr, run_id)
        req = body or ExportReviewedRequest()
        try:
            spec = get_template(template)
            output = load_template_output(run_dir, template)
            review = load_review_state(run_dir, template)
            written = export_reviewed_spreadsheet(
                output,
                review,
                run_dir,
                spec=spec,
                write_xlsx=True,
                write_csv=True,
                low_conf_threshold=req.low_conf_threshold,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        return {
            "template": template,
            "files": {k: p.name for k, p in written.items()},
            "download_urls": {
                k: f"/api/runs/{validate_run_id(run_id)}/files/{p.name}"
                for k, p in written.items()
            },
        }

    @app.get("/api/runs/{run_id}/markdown/{doc_name}")
    def api_get_markdown(request: Request, run_id: str, doc_name: str) -> dict[str, Any]:
        mgr = _get_manager(request)
        run_dir = _resolve_run_dir_or_http(mgr, run_id)

        allowed = {"document", "validation_report"} | {f"{t}_report" for t in list_templates()}
        if doc_name not in allowed:
            raise HTTPException(status_code=400, detail=f"Unsupported markdown target: {doc_name}")

        md_path = run_dir / f"{doc_name}.md"
        if not md_path.exists() and doc_name == "compliance_matrix_report":
            fallback = run_dir / "validation_report.md"
            if fallback.exists():
                md_path = fallback
        if not md_path.exists():
            raise HTTPException(status_code=404, detail=f"Markdown file not found: {doc_name}.md")

        raw = md_path.read_text(encoding="utf-8")
        incomplete = "INCOMPLETE RUN" in raw
        html = _MD_RENDERER.render(raw)
        return {
            "name": md_path.name,
            "raw": raw,
            "html": html,
            "incomplete": incomplete,
        }

    @app.get("/api/runs/{run_id}/files/{rel_path:path}")
    def api_download_file(request: Request, run_id: str, rel_path: str) -> FileResponse:
        mgr = _get_manager(request)
        run_dir = _resolve_run_dir_or_http(mgr, run_id)
        try:
            target = safe_resolve_under(run_dir, rel_path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        rel_parts = target.relative_to(run_dir.resolve()).parts
        if any(part.startswith((".", "_")) for part in rel_parts) or (
            len(rel_parts) == 1 and rel_parts[0].lower() == "job.json"
        ):
            raise HTTPException(status_code=403, detail="Access to internal files is forbidden")
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {rel_path}")

        media_type, _ = mimetypes.guess_type(str(target))
        is_crop_image = len(rel_parts) >= 2 and rel_parts[0] == "crops" and target.suffix.lower() == ".png"
        if is_crop_image:
            return FileResponse(str(target), media_type="image/png")

        return FileResponse(
            str(target),
            media_type=media_type or "application/octet-stream",
            filename=target.name,
        )

    return app
