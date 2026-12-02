"""Shared filesystem, timestamp, and path-safety helpers."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_run_id(run_id: str) -> str:
    """Validate run_id against safe path-segment characters."""
    if not run_id or ".." in run_id or not RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return run_id


def safe_resolve_under(base_dir: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside base_dir, rejecting any traversal or escape."""
    if not rel_path or "\x00" in rel_path:
        raise ValueError("Empty or invalid relative path")

    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise PermissionError(f"Absolute paths are not allowed: {rel_path!r}")

    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise PermissionError(f"Path traversal is not allowed: {rel_path!r}")

    base_resolved = base_dir.resolve()
    candidate = base_resolved.joinpath(*parts)
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise PermissionError(f"Path escapes run directory: {rel_path!r}") from exc
    return resolved


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically to path via a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(str(tmp_path), str(path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
