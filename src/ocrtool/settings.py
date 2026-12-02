"""Persisted UI model/mode settings store and cached Ollama model capability lookup."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ocrtool.config import (
    DEFAULT_MODE,
    DEFAULT_MODEL,
    DEFAULT_PHONE_PORT,
    DEFAULT_PHONE_SESSION_MINUTES,
    DEFAULT_VISION_MODEL,
)
from ocrtool.schemas import ExtractionMode
from ocrtool.utils import _atomic_write_text


class AppSettings(BaseModel):
    """Persisted model and extraction mode preferences (runs_dir/settings.json)."""

    text_model: str = DEFAULT_MODEL
    vision_model: str = DEFAULT_VISION_MODEL
    default_mode: ExtractionMode = DEFAULT_MODE  # type: ignore[assignment]
    phone_port: int = Field(default=DEFAULT_PHONE_PORT, ge=1, le=65535)
    phone_session_minutes: int = DEFAULT_PHONE_SESSION_MINUTES
    failed_models: dict[str, str] = Field(default_factory=dict)


class SettingsStore:
    """Thread-safe reader/writer for <runs_dir>/settings.json."""

    def __init__(self, runs_dir: Path) -> None:
        self.runs_dir = runs_dir.resolve()
        self.path = self.runs_dir / "settings.json"
        self._lock = threading.Lock()

    def load(self) -> AppSettings:
        with self._lock:
            return self._load_unlocked()

    def _load_unlocked(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            return AppSettings.model_validate_json(self.path.read_text(encoding="utf-8"))
        except Exception:
            return AppSettings()

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            self._save_unlocked(settings)
            return settings

    def _save_unlocked(self, settings: AppSettings) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self.path, settings.model_dump_json(indent=2))

    def update(
        self,
        *,
        text_model: str | None = None,
        vision_model: str | None = None,
        default_mode: ExtractionMode | None = None,
        phone_port: int | None = None,
        phone_session_minutes: int | None = None,
    ) -> AppSettings:
        with self._lock:
            current = self._load_unlocked()
            if text_model is not None and text_model.strip():
                current.text_model = text_model.strip()
            if vision_model is not None and vision_model.strip():
                current.vision_model = vision_model.strip()
            if default_mode is not None:
                current.default_mode = default_mode
            if phone_port is not None:
                current.phone_port = int(phone_port)
            if phone_session_minutes is not None:
                current.phone_session_minutes = int(phone_session_minutes)
            self._save_unlocked(current)
            return current

    def record_failed_model(self, model_name: str, error: str) -> AppSettings:
        clean_name = (model_name or "").strip()
        with self._lock:
            current = self._load_unlocked()
            if clean_name:
                current.failed_models[clean_name] = (error or "Failed to load model")[:400]
                self._save_unlocked(current)
            return current

    def clear_failed_model(self, model_name: str) -> AppSettings:
        clean_name = (model_name or "").strip()
        with self._lock:
            current = self._load_unlocked()
            if clean_name in current.failed_models:
                del current.failed_models[clean_name]
                self._save_unlocked(current)
            return current


class OllamaHealthCache:
    """Thread-safe 5-minute TTL cache for Ollama /api/tags + /api/show metadata."""

    def __init__(self, ollama_url: str, ttl_sec: float = 300.0) -> None:
        self.ollama_url = ollama_url.rstrip("/")
        self.ttl_sec = float(ttl_sec)
        self._lock = threading.Lock()
        self._cached_at: float | None = None
        self._cached_payload: dict[str, Any] | None = None

    def invalidate(self) -> None:
        with self._lock:
            self._cached_at = None
            self._cached_payload = None

    def get(self, *, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._cached_payload is not None
                and self._cached_at is not None
                and (now - self._cached_at) < self.ttl_sec
            ):
                return self._copy_payload(self._cached_payload)

            fresh = self._fetch_fresh()
            self._cached_payload = fresh
            self._cached_at = time.monotonic()
            return self._copy_payload(fresh)

    @staticmethod
    def _copy_payload(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "ollama_ok": bool(payload.get("ollama_ok")),
            "ollama_models": list(payload.get("ollama_models", [])),
            "ollama_model_info": [dict(m) for m in payload.get("ollama_model_info", [])],
            "ollama_error": payload.get("ollama_error"),
        }

    def _fetch_fresh(self) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=2.0) as client:
                tags_resp = client.get(f"{self.ollama_url}/api/tags")
                tags_resp.raise_for_status()
                tags_data = tags_resp.json()
        except Exception as exc:
            return {
                "ollama_ok": False,
                "ollama_models": [],
                "ollama_model_info": [],
                "ollama_error": f"{type(exc).__name__}: {exc}",
            }

        raw_models = [
            m for m in tags_data.get("models", []) if isinstance(m, dict) and m.get("name")
        ]
        names: list[str] = [str(m["name"]) for m in raw_models]
        model_info: list[dict[str, Any]] = []

        try:
            with httpx.Client(timeout=5.0) as show_client:
                for m in raw_models:
                    name = str(m["name"])
                    param_size = str((m.get("details") or {}).get("parameter_size") or "")
                    caps: list[str] = []
                    try:
                        show_resp = show_client.post(
                            f"{self.ollama_url}/api/show",
                            json={"model": name},
                        )
                        if show_resp.status_code == 200:
                            show_data = show_resp.json()
                            if isinstance(show_data, dict):
                                raw_caps = show_data.get("capabilities")
                                if isinstance(raw_caps, list):
                                    caps = [str(c).lower() for c in raw_caps]
                                details = show_data.get("details") or {}
                                if not param_size and isinstance(details, dict):
                                    param_size = str(details.get("parameter_size") or "")
                    except Exception:
                        pass
                    model_info.append(
                        {
                            "name": name,
                            "parameter_size": param_size,
                            "capabilities": caps,
                        }
                    )
        except Exception:
            for name in names:
                model_info.append({"name": name, "parameter_size": "", "capabilities": []})

        return {
            "ollama_ok": True,
            "ollama_models": names,
            "ollama_model_info": model_info,
            "ollama_error": None,
        }
