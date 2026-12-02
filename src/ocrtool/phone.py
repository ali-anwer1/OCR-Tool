"""LAN phone-upload server, single-session token manager, QR SVG, and mobile web page."""

from __future__ import annotations

import html
import io
import ipaddress
import logging
import os
import secrets
import socket
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import psutil
import segno
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ocrtool.config import (
    ALLOWED_PHONE_SESSION_MINUTES,
    DEFAULT_PHONE_PORT,
    DEFAULT_PHONE_SESSION_MINUTES,
    MAX_PHONE_UPLOADS_PER_SESSION,
)
from ocrtool.handwriting import resolve_mode
from ocrtool.jobs import UploadTooLargeError
from ocrtool.run_store import _sanitize_upload_filename
from ocrtool.schemas import ExtractionMode

if TYPE_CHECKING:
    from ocrtool.jobs import JobManager

logger = logging.getLogger(__name__)

HEIC_FRIENDLY_MESSAGE = (
    "This photo is in HEIC format. On iPhone: Settings \u2192 Camera \u2192 Formats \u2192 "
    "Most Compatible, then try again."
)

_HEIC_EXTS = frozenset({".heic", ".heif"})
_HEIC_MIMES = frozenset({"image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"})
_HEIC_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heif"})

_VIRTUAL_IFACE_TOKENS = (
    "vethernet",
    "wsl",
    "hyper-v",
    "vmware",
    "vmnet",
    "virtualbox",
    "vbox",
    "docker",
    "tailscale",
    "zerotier",
    "wireguard",
    "utun",
    "tun",
    "tap",
    "bridge",
    "loopback",
    "bluetooth",
    "pseudo",
)
_PREFERRED_LAN_TOKENS = ("wi-fi", "wifi", "wlan", "ethernet", "eth", "en0", "en1")


class PhoneSessionNotFoundError(LookupError):
    """Raised when a phone session token is missing, invalid, or expired."""


class PhoneUploadLimitError(RuntimeError):
    """Raised when the maximum upload count for the phone session is reached."""


class PhoneUploadBusyError(RuntimeError):
    """Raised when a phone upload is already in progress for the session."""


def token_prefix(token: str) -> str:
    """Return a redacted token prefix (first 4 chars) safe for logs."""
    return f"{token[:4]}..." if token else ""


def is_heic_upload(filename: str, content_type: str | None, head_bytes: bytes = b"") -> bool:
    """Detect HEIC/HEIF uploads by filename suffix, Content-Type, or ISO BMFF ftyp header."""
    ext = Path((filename or "").replace("\\", "/")).suffix.lower()
    if ext in _HEIC_EXTS:
        return True
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime in _HEIC_MIMES:
        return True
    if len(head_bytes) >= 12 and head_bytes[4:8] == b"ftyp" and head_bytes[8:12] in _HEIC_BRANDS:
        return True
    return False


def render_qr_svg(url: str) -> str:
    """Render an inline SVG QR code for the phone upload session URL."""
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, scale=6, border=2, title=url)
    return buf.getvalue().decode("utf-8")


def _ip_subnet_rank(addr: ipaddress.IPv4Address) -> int:
    if addr in ipaddress.IPv4Network("192.168.0.0/16"):
        return 0
    if addr in ipaddress.IPv4Network("10.0.0.0/8"):
        return 1
    if addr in ipaddress.IPv4Network("172.16.0.0/12"):
        return 2
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return 4
    return 3


def enumerate_lan_ipv4(
    interfaces_provider: Callable[[], dict[str, list[Any]]] | None = None,
    stats_provider: Callable[[], dict[str, Any]] | None = None,
) -> list[str]:
    """Enumerate candidate LAN IPv4 addresses preferring physical private adapters."""
    ifaces = interfaces_provider() if interfaces_provider is not None else psutil.net_if_addrs()
    stats = stats_provider() if stats_provider is not None else psutil.net_if_stats()

    candidates: list[tuple[tuple[int, int, int, str], str]] = []
    for if_name, addr_list in ifaces.items():
        if_stat = stats.get(if_name)
        if if_stat is not None and not getattr(if_stat, "isup", True):
            continue
        lower_name = if_name.lower()
        is_virtual = 1 if any(tok in lower_name for tok in _VIRTUAL_IFACE_TOKENS) else 0
        name_rank = 0 if any(tok in lower_name for tok in _PREFERRED_LAN_TOKENS) else 1

        for addr_obj in addr_list:
            family = getattr(addr_obj, "family", None)
            if family is not None and family != socket.AF_INET:
                continue
            raw_ip = str(getattr(addr_obj, "address", "") or "").split("%", 1)[0].strip()
            if not raw_ip:
                continue
            try:
                ip = ipaddress.IPv4Address(raw_ip)
            except ValueError:
                continue
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                continue
            subnet_rank = _ip_subnet_rank(ip)
            candidates.append(((is_virtual, subnet_rank, name_rank, raw_ip), raw_ip))

    candidates.sort(key=lambda item: item[0])
    unique_ips: list[str] = []
    for _, ip_str in candidates:
        if ip_str not in unique_ips:
            unique_ips.append(ip_str)
    return unique_ips or ["127.0.0.1"]


class UvicornPhoneServerRunner:
    """Runs the dedicated phone FastAPI app in a background thread via uvicorn.Server."""

    def __init__(self, app: FastAPI, host: str, port: int) -> None:
        self.app = app
        self.host = host
        self.port = port
        config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._server.run,
            name="ocrtool-phone-server",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)


@dataclass
class PhoneUploadRecord:
    run_id: str
    filename: str
    uploaded_at: float


@dataclass
class PhoneSession:
    token: str
    port: int
    mode: ExtractionMode
    minutes: int
    created_at: float
    expires_at: float
    selected_ip: str
    max_uploads: int = MAX_PHONE_UPLOADS_PER_SESSION
    uploads: list[PhoneUploadRecord] = field(default_factory=list)
    upload_in_progress: bool = False


class PhoneSessionManager:
    """Single-session LAN phone upload coordinator with token expiry and server lifecycle."""

    def __init__(
        self,
        job_manager: JobManager,
        *,
        default_port: int | None = None,
        clock: Callable[[], float] = time.time,
        server_factory: Callable[[FastAPI, str, int], Any] | None = None,
        interfaces_provider: Callable[[], dict[str, list[Any]]] | None = None,
        stats_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.job_manager = job_manager
        self._cli_port = default_port
        self._clock = clock
        self._server_factory = server_factory or (
            lambda app, host, port: UvicornPhoneServerRunner(app, host, port)
        )
        self._interfaces_provider = interfaces_provider
        self._stats_provider = stats_provider

        self._lock = threading.Lock()
        self._session: PhoneSession | None = None
        self._runner: Any | None = None
        self._running_port: int | None = None
        self._expiry_timer: threading.Timer | None = None
        self._phone_app = create_phone_app(job_manager, self)

    def _effective_port(self, requested_port: int | None = None) -> int:
        if requested_port is not None:
            return int(requested_port)
        if self._cli_port is not None:
            return int(self._cli_port)
        return int(self.job_manager.settings_store.load().phone_port or DEFAULT_PHONE_PORT)

    def _lan_ips(self) -> list[str]:
        return enumerate_lan_ipv4(self._interfaces_provider, self._stats_provider)

    def _cancel_timer_unlocked(self) -> None:
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None

    def _stop_server_unlocked(self) -> None:
        self._cancel_timer_unlocked()
        runner = self._runner
        self._runner = None
        self._running_port = None
        if runner is not None:
            try:
                runner.stop()
            except Exception as exc:
                logger.warning("Failed stopping phone server cleanly: %s", exc)

    def _expire_if_needed_unlocked(self) -> None:
        if self._session is not None and self._clock() >= self._session.expires_at:
            logger.info("Phone session %s expired", token_prefix(self._session.token))
            self._session = None
            self._stop_server_unlocked()

    def _on_expiry_timer(self, token: str) -> None:
        with self._lock:
            if self._session is not None and secrets.compare_digest(self._session.token, token):
                logger.info("Phone session %s timer expired", token_prefix(token))
                self._session = None
                self._stop_server_unlocked()

    def _ensure_server_unlocked(self, port: int) -> None:
        if self._runner is not None and self._running_port == port:
            return
        self._stop_server_unlocked()
        runner = self._server_factory(self._phone_app, "0.0.0.0", port)
        runner.start()
        self._runner = runner
        self._running_port = port

    @staticmethod
    def _iso_utc(ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _serialize_session_unlocked(
        self,
        session: PhoneSession,
        lan_ips: list[str],
        override_ip: str | None = None,
    ) -> dict[str, Any]:
        selected_ip = (
            override_ip if override_ip and override_ip in lan_ips else session.selected_ip
        )
        if selected_ip not in lan_ips:
            selected_ip = lan_ips[0]
        session.selected_ip = selected_ip
        url = f"http://{selected_ip}:{session.port}/m/{session.token}"
        remaining_sec = max(0, int(session.expires_at - self._clock()))

        uploads_out: list[dict[str, Any]] = []
        for rec in session.uploads:
            job_status = "queued"
            stage_msg = ""
            try:
                job = self.job_manager.get_job(rec.run_id)
                job_status = job.status
                stage_msg = job.stage_message
            except Exception:
                pass
            uploads_out.append(
                {
                    "run_id": rec.run_id,
                    "filename": rec.filename,
                    "status": job_status,
                    "stage_message": stage_msg,
                    "uploaded_at": self._iso_utc(rec.uploaded_at),
                }
            )

        return {
            "active": True,
            "url": url,
            "qr_svg": render_qr_svg(url),
            "expires_at": self._iso_utc(session.expires_at),
            "remaining_sec": remaining_sec,
            "lan_ips": lan_ips,
            "selected_ip": selected_ip,
            "port": session.port,
            "mode": session.mode,
            "minutes": session.minutes,
            "max_uploads": session.max_uploads,
            "uploads_used": len(session.uploads),
            "uploads": uploads_out,
        }

    def start_session(
        self,
        *,
        minutes: int | None = None,
        mode: str | None = "photo",
        port: int | None = None,
        preferred_ip: str | None = None,
    ) -> dict[str, Any]:
        eff_minutes = (
            int(minutes)
            if minutes is not None
            else int(
                self.job_manager.settings_store.load().phone_session_minutes
                or DEFAULT_PHONE_SESSION_MINUTES
            )
        )
        if eff_minutes not in ALLOWED_PHONE_SESSION_MINUTES:
            raise ValueError(
                f"Session duration must be one of {ALLOWED_PHONE_SESSION_MINUTES} minutes."
            )
        eff_mode = resolve_mode(mode or "photo", photo=False)
        eff_port = self._effective_port(port)
        lan_ips = self._lan_ips()
        selected_ip = preferred_ip if preferred_ip and preferred_ip in lan_ips else lan_ips[0]

        now = self._clock()
        token = secrets.token_urlsafe(24)
        session = PhoneSession(
            token=token,
            port=eff_port,
            mode=eff_mode,
            minutes=eff_minutes,
            created_at=now,
            expires_at=now + (eff_minutes * 60),
            selected_ip=selected_ip,
        )

        with self._lock:
            self._cancel_timer_unlocked()
            self._session = session
            self._ensure_server_unlocked(eff_port)
            timer = threading.Timer(
                max(0.1, eff_minutes * 60.0),
                self._on_expiry_timer,
                args=(token,),
            )
            timer.daemon = True
            timer.start()
            self._expiry_timer = timer
            logger.info(
                "Started phone session %s on 0.0.0.0:%d (mode=%s, minutes=%d)",
                token_prefix(token),
                eff_port,
                eff_mode,
                eff_minutes,
            )
            return self._serialize_session_unlocked(session, lan_ips)

    def get_status(self, *, selected_ip: str | None = None) -> dict[str, Any]:
        lan_ips = self._lan_ips()
        with self._lock:
            self._expire_if_needed_unlocked()
            if self._session is None:
                return {
                    "active": False,
                    "url": None,
                    "qr_svg": None,
                    "expires_at": None,
                    "remaining_sec": 0,
                    "lan_ips": lan_ips,
                    "selected_ip": lan_ips[0],
                    "port": self._effective_port(),
                    "mode": "photo",
                    "minutes": int(
                        self.job_manager.settings_store.load().phone_session_minutes
                        or DEFAULT_PHONE_SESSION_MINUTES
                    ),
                    "max_uploads": MAX_PHONE_UPLOADS_PER_SESSION,
                    "uploads_used": 0,
                    "uploads": [],
                }
            return self._serialize_session_unlocked(
                self._session, lan_ips, override_ip=selected_ip
            )

    def stop_session(self) -> dict[str, Any]:
        with self._lock:
            if self._session is not None:
                logger.info("Stopped phone session %s", token_prefix(self._session.token))
            self._session = None
            self._stop_server_unlocked()
        return self.get_status()

    def shutdown(self) -> None:
        self.stop_session()

    def _validate_token_unlocked(self, token: str) -> PhoneSession:
        self._expire_if_needed_unlocked()
        if self._session is None or not secrets.compare_digest(token or "", self._session.token):
            raise PhoneSessionNotFoundError("Invalid or expired phone upload token")
        return self._session

    def get_session_for_token(self, token: str) -> PhoneSession:
        with self._lock:
            return self._validate_token_unlocked(token)

    def try_acquire_upload(self, token: str) -> PhoneSession:
        with self._lock:
            session = self._validate_token_unlocked(token)
            if len(session.uploads) >= session.max_uploads:
                raise PhoneUploadLimitError(
                    f"Session upload limit ({session.max_uploads}) reached. "
                    "Generate a new QR code on the computer."
                )
            if session.upload_in_progress:
                raise PhoneUploadBusyError("Another phone upload is currently in progress. Wait a moment.")
            session.upload_in_progress = True
            return session

    def release_upload(self, token: str) -> None:
        with self._lock:
            if self._session is not None and secrets.compare_digest(token or "", self._session.token):
                self._session.upload_in_progress = False

    def record_upload(self, token: str, run_id: str, filename: str) -> None:
        with self._lock:
            if self._session is not None and secrets.compare_digest(token or "", self._session.token):
                self._session.uploads.append(
                    PhoneUploadRecord(
                        run_id=run_id,
                        filename=filename,
                        uploaded_at=self._clock(),
                    )
                )

    def get_token_status(self, token: str) -> dict[str, Any]:
        with self._lock:
            session = self._validate_token_unlocked(token)
            remaining_sec = max(0, int(session.expires_at - self._clock()))
            uploads_out: list[dict[str, Any]] = []
            for rec in session.uploads:
                job_status = "queued"
                try:
                    job_status = self.job_manager.get_job(rec.run_id).status
                except Exception:
                    pass
                uploads_out.append(
                    {
                        "run_id": rec.run_id,
                        "filename": rec.filename,
                        "status": job_status,
                        "uploaded_at": self._iso_utc(rec.uploaded_at),
                    }
                )
            return {
                "active": True,
                "expires_at": self._iso_utc(session.expires_at),
                "remaining_sec": remaining_sec,
                "mode": session.mode,
                "uploads_used": len(session.uploads),
                "max_uploads": session.max_uploads,
                "uploads": uploads_out,
            }


def _render_mobile_html(
    *,
    token: str,
    nonce: str,
    host_name: str,
    default_mode: ExtractionMode,
    remaining_sec: int,
) -> str:
    safe_token = html.escape(token, quote=True)
    safe_host = html.escape(host_name, quote=True)
    safe_nonce = html.escape(nonce, quote=True)

    def _btn_cls(m: str) -> str:
        return "mode-btn is-selected" if m == default_mode else "mode-btn"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
  <title>Send to OCR Plus</title>
  <style nonce="{safe_nonce}">
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 16px;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
      background: #f5f6f8; color: #1f2328; font-size: 16px; line-height: 1.4;
    }}
    main {{ max-width: 480px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }}
    .card {{
      background: #ffffff; border: 1px solid #d0d7de; border-radius: 12px; padding: 14px;
    }}
    h1 {{ margin: 0 0 4px; font-size: 20px; }}
    .sub {{ margin: 0; color: #57606a; font-size: 14px; }}
    .modes {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }}
    .mode-btn {{
      min-height: 48px; padding: 10px 6px; border: 2px solid #d0d7de;
      border-radius: 10px; background: #ffffff; color: #1f2328;
      font-size: 14px; font-weight: 600; cursor: pointer;
    }}
    .mode-btn.is-selected {{ border-color: #0969da; background: #ddf4ff; color: #0969da; }}
    .action-btn {{
      display: flex; align-items: center; justify-content: center;
      width: 100%; min-height: 54px; padding: 12px 16px;
      border-radius: 10px; border: 1px solid #d0d7de;
      font-size: 16px; font-weight: 600; cursor: pointer; text-align: center;
    }}
    .action-primary {{ background: #0969da; border-color: #0969da; color: #ffffff; }}
    .action-secondary {{ background: #ffffff; color: #1f2328; }}
    .action-btn[disabled] {{ opacity: 0.55; cursor: not-allowed; }}
    .hidden {{ display: none !important; }}
    .progress-track {{ width: 100%; height: 10px; background: #e6ebf1; border-radius: 999px; overflow: hidden; }}
    .progress-fill {{ width: 0%; height: 100%; background: #0969da; transition: width 0.15s ease; }}
    .banner {{ padding: 12px; border-radius: 10px; font-size: 15px; font-weight: 500; }}
    .banner-ok {{ background: #dafbe1; color: #116329; border: 1px solid #82e596; }}
    .banner-err {{ background: #ffebe9; color: #82071e; border: 1px solid #ff8182; }}
    .upload-list {{ list-style: none; margin: 8px 0 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }}
    .upload-item {{
      display: flex; justify-content: space-between; gap: 8px; align-items: center;
      padding: 8px 10px; background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 8px;
      font-size: 14px;
    }}
    .status-tag {{
      padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
      background: #eaeef2; color: #1f2328; white-space: nowrap;
    }}
    .countdown {{ text-align: center; font-size: 13px; color: #57606a; }}
  </style>
</head>
<body>
  <main>
    <div class="card">
      <h1>Send to OCR Plus</h1>
      <p class="sub">Sending directly to <strong>{safe_host}</strong> over your local Wi-Fi</p>
    </div>

    <div class="card">
      <div class="modes" role="group" aria-label="Document mode">
        <button type="button" class="{_btn_cls("document")}" data-mode="document">Document</button>
        <button type="button" class="{_btn_cls("photo")}" data-mode="photo">Photo</button>
        <button type="button" class="{_btn_cls("handwriting")}" data-mode="handwriting">Handwriting</button>
      </div>
    </div>

    <div class="card" style="display:flex; flex-direction:column; gap:10px;">
      <input type="file" id="camera-input" class="hidden" accept="image/*" capture="environment">
      <button type="button" id="btn-camera" class="action-btn action-primary">Take photo</button>

      <input type="file" id="gallery-input" class="hidden" accept="image/jpeg,image/png,application/pdf">
      <button type="button" id="btn-gallery" class="action-btn action-secondary">Choose from gallery / files</button>

      <div id="progress-wrap" class="hidden" style="display:flex; flex-direction:column; gap:6px;">
        <div id="progress-label" class="sub">Uploading…</div>
        <div class="progress-track"><div id="progress-fill" class="progress-fill"></div></div>
      </div>

      <div id="success-box" class="hidden" style="display:flex; flex-direction:column; gap:8px;">
        <div class="banner banner-ok">Sent ✓ — it's on your computer now</div>
        <button type="button" id="btn-another" class="action-btn action-secondary">Take another</button>
      </div>

      <div id="error-box" class="banner banner-err hidden"></div>
    </div>

    <div class="card">
      <strong>This session's uploads</strong>
      <ul id="uploads-list" class="upload-list">
        <li class="sub">No files sent yet.</li>
      </ul>
    </div>

    <div id="countdown" class="countdown"></div>
  </main>

  <script nonce="{safe_nonce}">
    (function () {{
      var token = "{safe_token}";
      var mode = "{html.escape(default_mode, quote=True)}";
      var remaining = {int(remaining_sec)};
      var expired = false;

      var modeBtns = document.querySelectorAll(".mode-btn");
      var cameraInput = document.getElementById("camera-input");
      var galleryInput = document.getElementById("gallery-input");
      var btnCamera = document.getElementById("btn-camera");
      var btnGallery = document.getElementById("btn-gallery");
      var btnAnother = document.getElementById("btn-another");
      var progressWrap = document.getElementById("progress-wrap");
      var progressFill = document.getElementById("progress-fill");
      var progressLabel = document.getElementById("progress-label");
      var successBox = document.getElementById("success-box");
      var errorBox = document.getElementById("error-box");
      var uploadsList = document.getElementById("uploads-list");
      var countdownEl = document.getElementById("countdown");

      for (var i = 0; i < modeBtns.length; i++) {{
        modeBtns[i].addEventListener("click", function (ev) {{
          mode = ev.currentTarget.getAttribute("data-mode");
          for (var j = 0; j < modeBtns.length; j++) {{
            modeBtns[j].classList.toggle("is-selected", modeBtns[j] === ev.currentTarget);
          }}
        }});
      }}

      function setExpiredState() {{
        expired = true;
        btnCamera.disabled = true;
        btnGallery.disabled = true;
        errorBox.textContent = "This link has expired — scan a new QR code on the computer.";
        errorBox.classList.remove("hidden");
        countdownEl.textContent = "Link expired";
      }}

      function formatRemaining(sec) {{
        var m = Math.floor(sec / 60);
        var s = sec % 60;
        return "Link expires in " + m + "m " + (s < 10 ? "0" : "") + s + "s";
      }}

      function updateCountdown() {{
        if (expired) return;
        if (remaining <= 0) {{
          setExpiredState();
          return;
        }}
        countdownEl.textContent = formatRemaining(remaining);
        remaining -= 1;
      }}
      updateCountdown();
      setInterval(updateCountdown, 1000);

      btnCamera.addEventListener("click", function () {{
        if (!expired) cameraInput.click();
      }});
      btnGallery.addEventListener("click", function () {{
        if (!expired) galleryInput.click();
      }});
      btnAnother.addEventListener("click", function () {{
        successBox.classList.add("hidden");
        errorBox.classList.add("hidden");
        if (!expired) cameraInput.click();
      }});

      function sendFile(file) {{
        if (!file || expired) return;
        errorBox.classList.add("hidden");
        successBox.classList.add("hidden");
        progressWrap.classList.remove("hidden");
        progressFill.style.width = "0%";
        progressLabel.textContent = "Uploading " + file.name + "...";
        btnCamera.disabled = true;
        btnGallery.disabled = true;

        var fd = new FormData();
        fd.append("file", file);
        fd.append("mode", mode);

        var xhr = new XMLHttpRequest();
        xhr.open("POST", "/m/" + encodeURIComponent(token) + "/upload");
        xhr.upload.onprogress = function (ev) {{
          if (ev.lengthComputable && ev.total > 0) {{
            var pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
            progressFill.style.width = pct + "%";
            progressLabel.textContent = "Uploading... " + pct + "%";
          }}
        }};
        xhr.onload = function () {{
          progressWrap.classList.add("hidden");
          btnCamera.disabled = expired;
          btnGallery.disabled = expired;
          if (xhr.status >= 200 && xhr.status < 300) {{
            successBox.classList.remove("hidden");
            pollStatus();
          }} else if (xhr.status === 404) {{
            setExpiredState();
          }} else {{
            var msg = "Upload failed (" + xhr.status + ")";
            try {{
              var parsed = JSON.parse(xhr.responseText);
              if (parsed && parsed.detail) msg = parsed.detail;
            }} catch (e) {{}}
            errorBox.textContent = msg;
            errorBox.classList.remove("hidden");
          }}
        }};
        xhr.onerror = function () {{
          progressWrap.classList.add("hidden");
          btnCamera.disabled = expired;
          btnGallery.disabled = expired;
          errorBox.textContent = "Network error while sending file.";
          errorBox.classList.remove("hidden");
        }};
        xhr.send(fd);
      }}

      cameraInput.addEventListener("change", function () {{
        var f = cameraInput.files && cameraInput.files[0];
        cameraInput.value = "";
        sendFile(f);
      }});
      galleryInput.addEventListener("change", function () {{
        var f = galleryInput.files && galleryInput.files[0];
        galleryInput.value = "";
        sendFile(f);
      }});

      function renderUploads(items) {{
        uploadsList.innerHTML = "";
        if (!items || !items.length) {{
          var empty = document.createElement("li");
          empty.className = "sub";
          empty.textContent = "No files sent yet.";
          uploadsList.appendChild(empty);
          return;
        }}
        for (var i = 0; i < items.length; i++) {{
          var it = items[i];
          var li = document.createElement("li");
          li.className = "upload-item";
          var nameSpan = document.createElement("span");
          nameSpan.textContent = it.filename;
          var stSpan = document.createElement("span");
          stSpan.className = "status-tag";
          stSpan.textContent = it.status;
          li.appendChild(nameSpan);
          li.appendChild(stSpan);
          uploadsList.appendChild(li);
        }}
      }}

      function pollStatus() {{
        if (expired) return;
        fetch("/m/" + encodeURIComponent(token) + "/status")
          .then(function (resp) {{
            if (resp.status === 404) {{
              setExpiredState();
              return null;
            }}
            return resp.ok ? resp.json() : null;
          }})
          .then(function (data) {{
            if (!data) return;
            if (typeof data.remaining_sec === "number") {{
              remaining = data.remaining_sec;
            }}
            renderUploads(data.uploads || []);
          }})
          .catch(function () {{}});
      }}
      pollStatus();
      setInterval(pollStatus, 3000);
    }})();
  </script>
</body>
</html>"""


def create_phone_app(
    job_manager: JobManager,
    session_manager: PhoneSessionManager,
) -> FastAPI:
    """Create the isolated minimal FastAPI app exposed on 0.0.0.0 during active phone sessions."""
    app = FastAPI(
        title="ocrtool-phone",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
            )
        return response

    @app.get("/m/{token}")
    def phone_page(token: str) -> HTMLResponse:
        try:
            session = session_manager.get_session_for_token(token)
        except PhoneSessionNotFoundError:
            return HTMLResponse(
                content=(
                    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<title>Link Expired</title></head><body>"
                    "<p>This link has expired \u2014 scan a new QR code on the computer.</p>"
                    "</body></html>"
                ),
                status_code=404,
                headers={"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"},
            )

        nonce = secrets.token_urlsafe(16)
        remaining_sec = max(0, int(session.expires_at - session_manager._clock()))
        body = _render_mobile_html(
            token=token,
            nonce=nonce,
            host_name=socket.gethostname() or "this computer",
            default_mode=session.mode,
            remaining_sec=remaining_sec,
        )
        csp = (
            f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'self' 'nonce-{nonce}'; img-src 'self' data: blob:; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return HTMLResponse(content=body, status_code=200, headers={"Content-Security-Policy": csp})

    @app.post("/m/{token}/upload", status_code=202)
    async def phone_upload(
        token: str,
        file: UploadFile = File(...),
        mode: str | None = Form(None),
    ) -> JSONResponse:
        try:
            session = session_manager.try_acquire_upload(token)
        except PhoneSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (PhoneUploadBusyError, PhoneUploadLimitError) as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

        orig_filename = file.filename or "phone_upload.jpg"
        staged_path: Path | None = None
        try:
            first_chunk = await file.read(1024 * 1024)
            if not first_chunk:
                raise HTTPException(status_code=400, detail="Uploaded file is empty")
            if is_heic_upload(orig_filename, file.content_type, first_chunk[:64]):
                raise HTTPException(status_code=415, detail=HEIC_FRIENDLY_MESSAGE)

            try:
                _sanitize_upload_filename(orig_filename)
                chosen_mode = resolve_mode(mode or session.mode, photo=False)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            tmp_dir = job_manager.runs_dir / "_tmp_uploads"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".phone_", suffix=".tmp", dir=str(tmp_dir))
            staged_path = Path(tmp_name)

            total_bytes = len(first_chunk)
            if total_bytes > job_manager.max_upload_bytes:
                raise UploadTooLargeError(
                    f"Uploaded file exceeds maximum allowed size ({job_manager.max_upload_bytes} bytes)"
                )

            with os.fdopen(fd, "wb") as fh:
                fh.write(first_chunk)
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > job_manager.max_upload_bytes:
                        raise UploadTooLargeError(
                            f"Uploaded file exceeds maximum allowed size ({job_manager.max_upload_bytes} bytes)"
                        )
                    fh.write(chunk)

            job = await run_in_threadpool(
                job_manager.submit_upload_path,
                orig_filename,
                staged_path,
                mode=chosen_mode,
            )
            staged_path = None  # moved into run dir by JobManager
            session_manager.record_upload(token, job.run_id, job.source_file)
            logger.info(
                "Phone session %s queued upload run_id=%s",
                token_prefix(token),
                job.run_id,
            )
            return JSONResponse(
                status_code=202,
                content={
                    "run_id": job.run_id,
                    "filename": job.source_file,
                    "status": job.status,
                },
            )
        except UploadTooLargeError as exc:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except HTTPException:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            raise
        except ValueError as exc:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            raise
        finally:
            session_manager.release_upload(token)

    @app.get("/m/{token}/status")
    def phone_status(token: str) -> dict[str, Any]:
        try:
            return session_manager.get_token_status(token)
        except PhoneSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return app
