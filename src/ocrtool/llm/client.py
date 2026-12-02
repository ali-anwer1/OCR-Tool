"""Ollama HTTP client and response parsing for structured extraction."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
from pydantic import ValidationError

from ocrtool.config import (
    DEFAULT_MODEL,
    DEFAULT_NUM_CTX,
    DEFAULT_OLLAMA_URL,
    DEFAULT_TIMEOUT_SEC,
    DEFAULT_VISION_MODEL,
)
from ocrtool.schemas import ExtractedRequirement
from ocrtool.templates import TemplateSpec, get_template

HANDWRITING_VISION_PROMPT = (
    "Transcribe the handwritten text in this image exactly. "
    "Keep arrows as \u2192 \u2190 \u2191 \u2193. Output only the text, nothing else."
)

_OOM_MARKERS = (
    "out of memory",
    "oom",
    "failed to allocate",
    "unable to allocate",
    "not enough memory",
    "requires more system memory",
    "vulkan",
    "insufficient memory",
    "memory layout",
)


class OllamaTimeoutError(RuntimeError):
    """Raised when an Ollama HTTP request exceeds timeout_sec."""


class OllamaRequestError(RuntimeError):
    """Raised on non-2xx HTTP status from Ollama."""


class OllamaOutOfMemoryError(OllamaRequestError):
    """Raised when Ollama fails due to memory / Vulkan buffer allocation errors."""


class OllamaResponseError(RuntimeError):
    """Raised on invalid JSON/schema output or silent context truncation."""


def is_oom_error_message(text: str) -> bool:
    """Return True if an Ollama error message indicates out-of-memory or buffer allocation failure."""
    lower = (text or "").lower()
    return any(marker in lower for marker in _OOM_MARKERS)


def call_ollama_template(
    prompt_body: str,
    spec: TemplateSpec,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    think: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    num_ctx: int = DEFAULT_NUM_CTX,
) -> tuple[list[dict[str, Any]], dict]:
    """Send indexed elements to local Ollama /api/chat and parse structured template JSON."""
    payload = {
        "model": model,
        "stream": False,
        "think": think,
        "format": spec.json_schema,
        "options": {
            "temperature": 0.0,
            "num_ctx": num_ctx,
        },
        "messages": [
            {"role": "system", "content": spec.system_prompt},
            {
                "role": "user",
                "content": f"{spec.user_prompt_prefix}\n\n{prompt_body}",
            },
        ],
    }

    url = f"{ollama_url.rstrip('/')}/api/chat"
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"Could not connect to local Ollama at {ollama_url}. "
            "Ensure Ollama is running (e.g. `ollama serve`)."
        ) from exc
    except httpx.TimeoutException as exc:
        raise OllamaTimeoutError(
            f"Ollama request timed out after {timeout_sec:.1f}s ({type(exc).__name__})."
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise OllamaRequestError(
            f"Ollama HTTP {exc.response.status_code}: {exc.response.text[:300]}"
        ) from exc
    wall_sec = round(time.perf_counter() - t0, 4)

    try:
        data = resp.json()
        prompt_eval_count = int(data.get("prompt_eval_count") or 0)
        if prompt_eval_count >= max(1, num_ctx - 256):
            raise OllamaResponseError(
                f"Prompt likely truncated by context limit "
                f"(prompt_eval_count={prompt_eval_count} >= num_ctx-256={num_ctx - 256})."
            )
        content = data.get("message", {}).get("content", "")
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("Response JSON root is not an object.")
        items = spec.parse_response(parsed)
    except OllamaResponseError:
        raise
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError, KeyError) as exc:
        raise OllamaResponseError(f"Malformed Ollama JSON/schema response: {exc}") from exc

    eval_count = int(data.get("eval_count") or 0)
    eval_ns = int(data.get("eval_duration") or 0)
    eval_sec = round(eval_ns / 1e9, 4) if eval_ns > 0 else wall_sec
    tok_s = round(eval_count / eval_sec, 2) if eval_count > 0 and eval_sec > 0 else 0.0

    telemetry = {
        "wall_time_sec": wall_sec,
        "prompt_eval_count": prompt_eval_count,
        "eval_count": eval_count,
        "eval_duration_sec": eval_sec,
        "tokens_per_sec": tok_s,
    }
    return items, telemetry


def call_ollama_requirements(
    prompt_body: str,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    think: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    num_ctx: int = DEFAULT_NUM_CTX,
) -> tuple[list[ExtractedRequirement], dict]:
    """Send indexed elements to local Ollama /api/chat and parse compliance requirements."""
    spec = get_template("compliance_matrix")
    items, telemetry = call_ollama_template(
        prompt_body=prompt_body,
        spec=spec,
        model=model,
        ollama_url=ollama_url,
        think=think,
        timeout_sec=timeout_sec,
        num_ctx=num_ctx,
    )
    reqs = [ExtractedRequirement.model_validate(item) for item in items]
    return reqs, telemetry


def _clean_vision_reply(text: str) -> str:
    """Strip surrounding quotes/backticks and collapse whitespace in a vision reply."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        inner = cleaned[3:-3].strip()
        if "\n" in inner and inner.split("\n", 1)[0].strip().isalpha():
            inner = inner.split("\n", 1)[1].strip()
        cleaned = inner
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"', "`"):
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.strip("`\"'")
    return re.sub(r"\s+", " ", cleaned).strip()


def preflight_vision_model(
    model: str = DEFAULT_VISION_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout_sec: float = 5.0,
) -> str | None:
    """Return None if model is installed and vision-capable, else a plain-English reason."""
    base = ollama_url.rstrip("/")
    try:
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(f"{base}/api/show", json={"model": model})
            if resp.status_code == 404:
                return f"model '{model}' is not installed"
            resp.raise_for_status()
            info = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException):
        return f"Ollama is unreachable at {ollama_url}"
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:250]
        if is_oom_error_message(body):
            return f"out of memory: {body}"
        return f"Ollama HTTP {exc.response.status_code}"
    except Exception as exc:
        return str(exc)

    caps = info.get("capabilities")
    if isinstance(caps, list) and caps and "vision" not in [str(c).lower() for c in caps]:
        return f"model '{model}' has no vision capability"
    return None


def call_ollama_vision(
    image_b64: str,
    *,
    model: str = DEFAULT_VISION_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    prompt: str = HANDWRITING_VISION_PROMPT,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    num_predict: int = 64,
    keep_alive: str = "30m",
) -> tuple[str, dict[str, Any]]:
    """Send a base64 PNG line crop to local Ollama /api/chat and return cleaned text."""
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "keep_alive": keep_alive,
        "options": {
            "temperature": 0,
            "num_predict": num_predict,
        },
        "messages": [
            {
                "role": "user",
                "content": prompt,
                "images": [image_b64],
            }
        ],
    }

    url = f"{ollama_url.rstrip('/')}/api/chat"
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                body = resp.text[:400]
                if is_oom_error_message(body):
                    raise OllamaOutOfMemoryError(
                        f"Ollama out of memory ({resp.status_code}): {body}"
                    )
                resp.raise_for_status()
    except OllamaOutOfMemoryError:
        raise
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"Could not connect to local Ollama at {ollama_url}. "
            "Ensure Ollama is running (e.g. `ollama serve`)."
        ) from exc
    except httpx.TimeoutException as exc:
        raise OllamaTimeoutError(
            f"Ollama vision request timed out after {timeout_sec:.1f}s ({type(exc).__name__})."
        ) from exc
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:300]
        if is_oom_error_message(body):
            raise OllamaOutOfMemoryError(f"Ollama out of memory: {body}") from exc
        raise OllamaRequestError(f"Ollama HTTP {exc.response.status_code}: {body}") from exc
    wall_sec = round(time.perf_counter() - t0, 4)

    try:
        data = resp.json()
    except json.JSONDecodeError as exc:
        raise OllamaResponseError(f"Malformed Ollama vision JSON response: {exc}") from exc

    if isinstance(data, dict) and data.get("error"):
        err_msg = str(data["error"])
        if is_oom_error_message(err_msg):
            raise OllamaOutOfMemoryError(err_msg)
        raise OllamaRequestError(err_msg)

    raw_content = str(data.get("message", {}).get("content", "") or "")
    cleaned = _clean_vision_reply(raw_content)

    eval_count = int(data.get("eval_count") or 0)
    prompt_eval_count = int(data.get("prompt_eval_count") or 0)
    eval_ns = int(data.get("eval_duration") or 0)
    eval_sec = round(eval_ns / 1e9, 4) if eval_ns > 0 else wall_sec
    tok_s = round(eval_count / eval_sec, 2) if eval_count > 0 and eval_sec > 0 else 0.0

    telemetry = {
        "wall_time_sec": wall_sec,
        "prompt_eval_count": prompt_eval_count,
        "eval_count": eval_count,
        "eval_duration_sec": eval_sec,
        "tokens_per_sec": tok_s,
    }
    return cleaned, telemetry
