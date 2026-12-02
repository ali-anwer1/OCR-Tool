"""Tests for Commit B: startup model pre-warming and single-converter reuse."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from ocrtool.schemas import DocumentElements
from ocrtool.server import create_app


def _make_png(path: Path) -> bytes:
    img = Image.new("RGB", (200, 100), "white")
    img.save(path, "PNG")
    return path.read_bytes()


def test_prewarm_builds_converter_once_and_reuses_for_concurrent_job(tmp_path: Path) -> None:
    """prewarm=True builds Docling converter once and jobs submitted mid-warmup reuse it."""
    runs_dir = tmp_path / "runs"
    png_bytes = _make_png(tmp_path / "doc.png")

    started_build = threading.Event()
    allow_finish_build = threading.Event()
    sentinel_converter = object()
    build_calls: list[tuple[str, bool]] = []
    seen_converters: list[object] = []
    generate_payloads: list[dict] = []

    def _fake_build_converter(*, table_mode: str = "fast", force_ocr: bool = False, **kwargs):
        build_calls.append((table_mode, force_ocr))
        started_build.set()
        assert allow_finish_build.wait(timeout=10.0)
        return sentinel_converter

    def _fake_extract_document(*args, converter=None, **kwargs):
        seen_converters.append(converter)
        return {
            "doc_elements": DocumentElements(
                source_file="doc.png",
                generated_at="2026-12-02T00:00:00Z",
                engine={"version": "1", "preprocessed": False, "mode": "document"},
                pages=[],
                timings_sec={},
                elements=[],
            ),
            "markdown": "",
            "paths": {},
        }

    class _FakeResp:
        def __init__(self, payload: dict, status_code: int = 200):
            self._payload = payload
            self.status_code = status_code
            self.text = ""

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _FakeHttpxClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str, **kwargs):
            if url.endswith("/api/tags"):
                return _FakeResp({"models": [{"name": "qwen3.5:2b"}]})
            return _FakeResp({})

        def post(self, url: str, json: dict | None = None, **kwargs):
            if url.endswith("/api/generate") and json is not None:
                generate_payloads.append(json)
                return _FakeResp({"done": True})
            return _FakeResp({})

    with (
        patch("ocrtool.jobs.build_converter", side_effect=_fake_build_converter),
        patch("ocrtool.confidence.get_rapidocr_reader", return_value=object()),
        patch("ocrtool.jobs.extract_document", side_effect=_fake_extract_document),
        patch("ocrtool.jobs.httpx.Client", _FakeHttpxClient),
    ):
        app = create_app(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1", prewarm=True)
        with TestClient(app) as client:
            assert started_build.wait(timeout=5.0)
            h_loading = client.get("/api/health").json()
            assert h_loading["warmup"]["ocr"] == "loading"

            # Submit a job while prewarm is actively inside build_converter
            up = client.post(
                "/api/runs",
                files={"file": ("doc.png", png_bytes, "image/png")},
                data={"preprocess": "false", "table_mode": "fast", "force_ocr": "false"},
            )
            assert up.status_code == 202
            run_id = up.json()["run_id"]

            # Give worker thread a moment to reach _get_or_build_converter lock
            time.sleep(0.15)
            allow_finish_build.set()

            deadline = time.monotonic() + 10.0
            final_job = {}
            while time.monotonic() < deadline:
                final_job = client.get(f"/api/runs/{run_id}").json()["job"]
                if final_job["status"] in ("done", "failed"):
                    break
                time.sleep(0.05)
            assert final_job["status"] == "done"

            deadline2 = time.monotonic() + 5.0
            h_ready = {}
            while time.monotonic() < deadline2:
                h_ready = client.get("/api/health").json()
                if h_ready["warmup"]["ocr"] == "ready" and h_ready["warmup"]["vision_model"] == "ready":
                    break
                time.sleep(0.05)

            assert h_ready["warmup"]["ocr"] == "ready"
            assert h_ready["warmup"]["vision_model"] == "ready"

    assert build_calls == [("fast", False)]
    assert seen_converters == [sentinel_converter]
    assert generate_payloads == [{"model": "qwen3.5:2b", "keep_alive": "30m"}]
