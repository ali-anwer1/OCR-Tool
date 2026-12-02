"""Tests for Commit C: settings store, Ollama validation & cache, precedence, failed_models."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from ocrtool.cli import app as cli_app
from ocrtool.config import DEFAULT_MODEL, DEFAULT_VISION_MODEL
from ocrtool.llm.client import OllamaOutOfMemoryError
from ocrtool.schemas import BatchSummary, DocumentElements, TemplateOutput
from ocrtool.server import create_app


def _make_png(path: Path) -> bytes:
    img = Image.new("RGB", (200, 100), "white")
    img.save(path, "PNG")
    return path.read_bytes()


class _FakeHttpResp:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


def test_settings_get_put_validation_and_health_cache(tmp_path: Path) -> None:
    """GET/PUT /api/settings validates capabilities and /api/health caches /api/tags & /api/show."""
    runs_dir = tmp_path / "runs"
    tags_calls = {"count": 0}
    show_calls: list[str] = []

    models_catalog = {
        "qwen3.5:4b": {"details": {"parameter_size": "4.3B"}, "capabilities": ["completion", "vision"]},
        "qwen3.5:2b": {"details": {"parameter_size": "2.2B"}, "capabilities": ["completion", "vision"]},
        "llama3:8b": {"details": {"parameter_size": "8.0B"}, "capabilities": ["completion"]},
        "nomic-embed-text": {"details": {"parameter_size": "137M"}, "capabilities": ["embedding"]},
    }

    class _MockClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str, **kwargs):
            tags_calls["count"] += 1
            return _FakeHttpResp(
                {
                    "models": [
                        {"name": name, "details": info["details"]}
                        for name, info in models_catalog.items()
                    ]
                }
            )

        def post(self, url: str, json: dict | None = None, **kwargs):
            m = (json or {}).get("model", "")
            show_calls.append(m)
            info = models_catalog.get(m, {})
            return _FakeHttpResp(info, status_code=200 if m in models_catalog else 404)

    with patch("ocrtool.settings.httpx.Client", _MockClient):
        app = create_app(runs_dir=runs_dir, health_cache_ttl_sec=300.0)
        with TestClient(app) as client:
            s0 = client.get("/api/settings")
            assert s0.status_code == 200
            assert s0.json() == {
                "text_model": DEFAULT_MODEL,
                "vision_model": DEFAULT_VISION_MODEL,
                "default_mode": "document",
                "phone_port": 8766,
                "phone_session_minutes": 15,
                "failed_models": {},
            }

            # Health called twice should hit Ollama only once (5-min cache)
            h1 = client.get("/api/health").json()
            h2 = client.get("/api/health").json()
            assert tags_calls["count"] == 1
            assert len(show_calls) == len(models_catalog)
            assert h1["ollama_ok"] is True
            assert len(h1["ollama_model_info"]) == len(models_catalog)
            assert h1["default_model"] == DEFAULT_MODEL
            assert h2["default_vision_model"] == DEFAULT_VISION_MODEL

            # Reject missing model
            r_missing = client.put(
                "/api/settings",
                json={"text_model": "nonexistent:1b", "vision_model": "qwen3.5:2b"},
            )
            assert r_missing.status_code == 400

            # Reject non-vision model as vision_model
            r_novis = client.put(
                "/api/settings",
                json={"text_model": "llama3:8b", "vision_model": "llama3:8b"},
            )
            assert r_novis.status_code == 400

            # Accept valid models and persist to settings.json
            r_ok = client.put(
                "/api/settings",
                json={
                    "text_model": "llama3:8b",
                    "vision_model": "qwen3.5:4b",
                    "default_mode": "handwriting",
                },
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["warning"] is None
            assert (runs_dir / "settings.json").exists()

            s1 = client.get("/api/settings").json()
            assert s1["text_model"] == "llama3:8b"
            assert s1["vision_model"] == "qwen3.5:4b"
            assert s1["default_mode"] == "handwriting"

    # When Ollama is unreachable, PUT still saves and returns a warning
    app_offline = create_app(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1")
    with TestClient(app_offline) as client_off:
        r_warn = client_off.put(
            "/api/settings",
            json={"text_model": "custom:latest", "vision_model": "custom-vis:latest"},
        )
        assert r_warn.status_code == 200
        assert r_warn.json()["warning"]
        assert r_warn.json()["text_model"] == "custom:latest"


def test_model_precedence_request_over_settings_over_default(tmp_path: Path) -> None:
    """Uploads, template runs, and re-runs apply request > settings.json > config default."""
    runs_dir = tmp_path / "runs"
    png_bytes = _make_png(tmp_path / "doc.png")
    seen_vision_models: list[str] = []
    seen_template_models: list[str] = []

    def _fake_extract(input_path: Path, out_dir: Path, **kwargs):
        seen_vision_models.append(kwargs.get("vision_model", ""))
        de = DocumentElements(
            source_file=input_path.name,
            generated_at="2026-12-02T00:00:00Z",
            engine={"version": "1", "preprocessed": False, "mode": kwargs.get("mode") or "document"},
            pages=[],
            timings_sec={},
            elements=[],
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "elements.json").write_text(de.model_dump_json(), encoding="utf-8")
        return {"doc_elements": de, "markdown": "", "paths": {"elements": out_dir / "elements.json"}}

    def _fake_tpl_pipeline(*, out_dir: Path, template_name: str, model: str, **kwargs):
        seen_template_models.append(model)
        out = TemplateOutput(
            template=template_name,
            source_elements_file="elements.json",
            source_file="doc.png",
            model=model,
            think_enabled=False,
            generated_at="2026-12-02T00:00:00Z",
            timings_sec={"total": 0.1},
            llm_calls=[],
            summary={"total": 0, "verified": 0, "mismatched": 0, "low_confidence": 0},
            records=[],
        )
        jp = out_dir / f"{template_name}.json"
        jp.write_text(out.model_dump_json(), encoding="utf-8")
        return out, {"json": jp}

    def _wait_done(client: TestClient, rid: str) -> dict:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            j = client.get(f"/api/runs/{rid}").json()["job"]
            if j["status"] in ("done", "failed"):
                return j
            time.sleep(0.05)
        raise TimeoutError(rid)

    with (
        patch("ocrtool.jobs.build_converter", return_value=object()),
        patch("ocrtool.jobs.extract_document", side_effect=_fake_extract),
        patch("ocrtool.jobs.run_template_pipeline", side_effect=_fake_tpl_pipeline),
    ):
        app = create_app(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1")
        with TestClient(app) as client:
            # 1. Default upload & template run with no settings.json -> config.py defaults
            r1 = client.post(
                "/api/runs",
                files={"file": ("doc.png", png_bytes, "image/png")},
                data={"mode": "handwriting", "preprocess": "false"},
            )
            assert r1.status_code == 202
            rid = r1.json()["run_id"]
            assert r1.json()["options"]["model"] == DEFAULT_MODEL
            assert r1.json()["options"]["vision_model"] == DEFAULT_VISION_MODEL
            assert _wait_done(client, rid)["status"] == "done"

            t1 = client.post(f"/api/runs/{rid}/templates/compliance_matrix", json={})
            assert t1.status_code == 202
            assert _wait_done(client, rid)["status"] == "done"

            # 2. Update settings.json -> subsequent upload & template re-run pick up settings.json
            client.put(
                "/api/settings",
                json={"text_model": "llama3:8b", "vision_model": "qwen3.5:0.8b"},
            )
            r2 = client.post(
                "/api/runs",
                files={"file": ("doc2.png", png_bytes, "image/png")},
                data={"mode": "handwriting", "preprocess": "false"},
            )
            assert r2.status_code == 202
            assert r2.json()["options"]["model"] == "llama3:8b"
            assert r2.json()["options"]["vision_model"] == "qwen3.5:0.8b"
            assert _wait_done(client, r2.json()["run_id"])["status"] == "done"

            # Re-run on first run with {} uses settings.json
            t2 = client.post(f"/api/runs/{rid}/templates/compliance_matrix", json={})
            assert t2.status_code == 202
            assert _wait_done(client, rid)["status"] == "done"

            # 3. Explicit request model overrides settings.json
            r3 = client.post(
                "/api/runs",
                files={"file": ("doc3.png", png_bytes, "image/png")},
                data={
                    "mode": "handwriting",
                    "preprocess": "false",
                    "model": "explicit-text",
                    "vision_model": "explicit-vis",
                },
            )
            assert r3.status_code == 202
            assert r3.json()["options"]["model"] == "explicit-text"
            assert r3.json()["options"]["vision_model"] == "explicit-vis"
            assert _wait_done(client, r3.json()["run_id"])["status"] == "done"

            t3 = client.post(
                f"/api/runs/{rid}/templates/compliance_matrix",
                json={"model": "explicit-rerun-text"},
            )
            assert t3.status_code == 202
            assert _wait_done(client, rid)["status"] == "done"

    assert seen_vision_models == [DEFAULT_VISION_MODEL, "qwen3.5:0.8b", "explicit-vis"]
    assert seen_template_models == [DEFAULT_MODEL, "llama3:8b", "explicit-rerun-text"]


def test_failed_models_persisted_on_oom_during_job(tmp_path: Path) -> None:
    """OOM failures during handwriting or template jobs are recorded in settings.json & /api/health."""
    runs_dir = tmp_path / "runs"
    img_path = tmp_path / "note.png"
    img_bytes = _make_png(img_path)

    fake_reader = SimpleNamespace(
        __call__=lambda _self, _img: SimpleNamespace(
            boxes=[[[10, 10], [100, 10], [100, 40], [10, 40]]],
            txts=["hello"],
            scores=[0.9],
        )
    )

    def _oom_vision(*args, **kwargs):
        raise OllamaOutOfMemoryError("model requires more system memory than available")

    app = create_app(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1")
    with (
        patch("ocrtool.handwriting.get_rapidocr_reader", return_value=lambda img: fake_reader.__call__(fake_reader, img)),
        patch("ocrtool.handwriting.call_ollama_vision", side_effect=_oom_vision),
    ):
        with TestClient(app) as client:
            up = client.post(
                "/api/runs",
                files={"file": ("note.png", img_bytes, "image/png")},
                data={"mode": "handwriting", "preprocess": "false", "vision_model": "gemma4:e2b"},
            )
            assert up.status_code == 202
            rid = up.json()["run_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                j = client.get(f"/api/runs/{rid}").json()["job"]
                if j["status"] in ("done", "failed"):
                    break
                time.sleep(0.05)
            assert j["status"] == "done"

            s = client.get("/api/settings").json()
            assert "gemma4:e2b" in s["failed_models"]
            assert "memory" in s["failed_models"]["gemma4:e2b"].lower()

            h = client.get("/api/health").json()
            assert "gemma4:e2b" in h["failed_models"]

    # Also check CLI --vision-model ignores settings.json
    runner = CliRunner()
    in_dir = tmp_path / "cli_in"
    in_dir.mkdir()
    _make_png(in_dir / "a.png")
    out_dir = tmp_path / "cli_out"
    fake_de = DocumentElements(
        source_file="a.png",
        generated_at="2026-12-02T00:00:00Z",
        engine={"version": "1", "preprocessed": False, "mode": "handwriting"},
        pages=[],
        timings_sec={},
        elements=[],
    )
    with patch(
        "ocrtool.cli.extract_document",
        return_value={
            "doc_elements": fake_de,
            "markdown": "",
            "paths": {
                "markdown": out_dir / "document.md",
                "elements": out_dir / "elements.json",
                "docx": out_dir / "document.docx",
            },
        },
    ) as mock_cli:
        res = runner.invoke(
            cli_app,
            [
                "extract",
                str(img_path),
                "--out",
                str(out_dir),
                "--mode",
                "handwriting",
                "--vision-model",
                "qwen3.5:0.8b",
            ],
        )
        assert res.exit_code == 0, res.output
        assert mock_cli.call_args.kwargs["vision_model"] == "qwen3.5:0.8b"

    fake_batch = BatchSummary(
        input_dir=str(in_dir),
        generated_at="2026-12-02T00:00:00Z",
        total_files=1,
        succeeded=1,
        failed=0,
        total_elapsed_sec=0.1,
        files=[],
    )
    with patch(
        "ocrtool.cli.extract_batch",
        return_value=(fake_batch, out_dir / "batch_summary.json"),
    ) as mock_batch:
        res_b = runner.invoke(
            cli_app,
            [
                "batch",
                str(in_dir),
                "--out",
                str(out_dir),
                "--mode",
                "handwriting",
                "--vision-model",
                "qwen3.5:0.8b",
            ],
        )
        assert res_b.exit_code == 0, res_b.output
        assert mock_batch.call_args.kwargs["vision_model"] == "qwen3.5:0.8b"
