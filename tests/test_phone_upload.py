"""Tests for LAN QR phone upload server, session lifecycle, security, and IP selection."""

from __future__ import annotations

import logging
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from ocrtool.cli import app as cli_app
from ocrtool.jobs import JobManager
from ocrtool.phone import HEIC_FRIENDLY_MESSAGE, PhoneSessionManager, enumerate_lan_ipv4
from ocrtool.schemas import DocumentElements
from ocrtool.server import create_app


class _FakeRunner:
    def __init__(self, app, host: str, port: int) -> None:
        self.app = app
        self.host = host
        self.port = port
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True


def _make_png_bytes(tmp_path: Path, name: str = "photo.png") -> bytes:
    p = tmp_path / name
    Image.new("RGB", (180, 90), "white").save(p, "PNG")
    return p.read_bytes()


def _fake_extract(input_path: Path, out_dir: Path, **kwargs):
    de = DocumentElements(
        source_file=input_path.name,
        generated_at="2026-12-02T00:00:00Z",
        engine={"version": "1", "preprocessed": False, "mode": kwargs.get("mode") or "photo"},
        pages=[],
        timings_sec={},
        elements=[],
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    ep = out_dir / "elements.json"
    ep.write_text(de.model_dump_json(), encoding="utf-8")
    return {"doc_elements": de, "markdown": "", "paths": {"elements": ep}}


def _assert_security_headers(resp, *, expect_html: bool = False) -> None:
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get("referrer-policy") == "no-referrer"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    csp = resp.headers.get("content-security-policy", "")
    assert "frame-ancestors 'none'" in csp
    if expect_html:
        assert "script-src 'self' 'nonce-" in csp
    else:
        assert "default-src 'none'" in csp


def test_enumerate_lan_ipv4_prefers_physical_private_adapters() -> None:
    """Physical private LANs sort ahead of virtual/VPN adapters; loopback & APIPA are excluded."""
    fake_ifaces = {
        "Loopback Pseudo-Interface 1": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
        "Local Area Connection* 9": [SimpleNamespace(family=socket.AF_INET, address="169.254.155.116")],
        "vEthernet (WSL)": [SimpleNamespace(family=socket.AF_INET, address="172.24.0.1")],
        "VMware Network Adapter VMnet1": [SimpleNamespace(family=socket.AF_INET, address="192.168.73.1")],
        "Tailscale": [SimpleNamespace(family=socket.AF_INET, address="100.80.214.35")],
        "Ethernet Down": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.99")],
        "Ethernet": [SimpleNamespace(family=socket.AF_INET, address="10.0.1.5")],
        "WiFi": [SimpleNamespace(family=socket.AF_INET, address="192.168.0.10")],
    }
    fake_stats = {name: SimpleNamespace(isup=(name != "Ethernet Down")) for name in fake_ifaces}

    ips = enumerate_lan_ipv4(lambda: fake_ifaces, lambda: fake_stats)
    assert ips[0] == "192.168.0.10"
    assert ips[1] == "10.0.1.5"
    assert "127.0.0.1" not in ips
    assert "169.254.155.116" not in ips
    assert "192.168.1.99" not in ips
    assert ips.index("192.168.0.10") < ips.index("192.168.73.1")
    assert ips.index("10.0.1.5") < ips.index("100.80.214.35")

    assert enumerate_lan_ipv4(lambda: {"Loop": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")]}, lambda: {}) == ["127.0.0.1"]


def test_phone_app_upload_limits_heic_404_and_security_headers(tmp_path: Path, caplog) -> None:
    """Validate phone app isolation, token checks, HEIC 415, concurrency 429, 20-upload cap, headers."""
    caplog.set_level(logging.INFO, logger="ocrtool.phone")
    runs_dir = tmp_path / "runs"
    png_bytes = _make_png_bytes(tmp_path)
    runners: list[_FakeRunner] = []

    jm = JobManager(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1")
    pm = PhoneSessionManager(
        jm,
        server_factory=lambda app, host, port: runners.append(_FakeRunner(app, host, port)) or runners[-1],
        interfaces_provider=lambda: {"WiFi": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.50")]},
        stats_provider=lambda: {"WiFi": SimpleNamespace(isup=True)},
    )

    try:
        sess = pm.start_session(minutes=15, mode="photo")
        token = sess["url"].rsplit("/m/", 1)[1]
        assert len(runners) == 1 and runners[0].started is True

        with (
            patch("ocrtool.jobs.build_converter", return_value=object()),
            patch("ocrtool.jobs.extract_document", side_effect=_fake_extract),
            TestClient(pm._phone_app) as pclient,
        ):
            # Invalid token -> 404 + security headers
            r_bad = pclient.get("/m/wrong-token")
            assert r_bad.status_code == 404
            assert "default-src 'self'" in r_bad.headers.get("content-security-policy", "")
            assert r_bad.headers.get("cache-control") == "no-store"
            assert r_bad.headers.get("referrer-policy") == "no-referrer"
            assert r_bad.headers.get("x-content-type-options") == "nosniff"

            # Main-app / unknown routes are unreachable on phone app
            for route in ("/", "/api/runs", "/api/runs/run_1/files/job.json", "/static/app.js"):
                r_priv = pclient.get(route)
                assert r_priv.status_code == 404
                _assert_security_headers(r_priv)

            # Valid mobile page
            r_page = pclient.get(f"/m/{token}")
            assert r_page.status_code == 200
            assert "Send to OCR Plus" in r_page.text
            assert 'capture="environment"' in r_page.text
            _assert_security_headers(r_page, expect_html=True)

            # HEIC rejections: extension, MIME, and ftyp magic bytes disguised as .jpg
            r_heic_ext = pclient.post(
                f"/m/{token}/upload",
                files={"file": ("IMG_001.heic", b"not-even-used", "application/octet-stream")},
            )
            assert r_heic_ext.status_code == 415
            assert r_heic_ext.json()["detail"] == HEIC_FRIENDLY_MESSAGE
            _assert_security_headers(r_heic_ext)

            r_heic_mime = pclient.post(
                f"/m/{token}/upload",
                files={"file": ("IMG_001.bin", b"1234", "image/heic")},
            )
            assert r_heic_mime.status_code == 415

            r_heic_magic = pclient.post(
                f"/m/{token}/upload",
                files={"file": ("IMG_001.jpg", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00", "image/jpeg")},
            )
            assert r_heic_magic.status_code == 415

            # Concurrent upload returns 429
            entered = threading.Event()
            release = threading.Event()
            orig_submit = jm.submit_upload_path

            def _slow_submit(*args, **kwargs):
                entered.set()
                assert release.wait(timeout=5.0)
                return orig_submit(*args, **kwargs)

            with patch.object(jm, "submit_upload_path", side_effect=_slow_submit):
                first_res: list[int] = []

                def _first():
                    resp = pclient.post(
                        f"/m/{token}/upload",
                        files={"file": ("first.png", png_bytes, "image/png")},
                    )
                    first_res.append(resp.status_code)

                t = threading.Thread(target=_first)
                t.start()
                assert entered.wait(timeout=5.0)
                r_busy = pclient.post(
                    f"/m/{token}/upload",
                    files={"file": ("second.png", png_bytes, "image/png")},
                )
                assert r_busy.status_code == 429
                release.set()
                t.join(timeout=5.0)
                assert first_res == [202]

            # Fill remaining 19 uploads (total 20) -> 21st gets 429
            for idx in range(19):
                r_ok = pclient.post(
                    f"/m/{token}/upload",
                    files={"file": (f"p_{idx}.png", png_bytes, "image/png")},
                )
                assert r_ok.status_code == 202
                _assert_security_headers(r_ok)

            r_21 = pclient.post(
                f"/m/{token}/upload",
                files={"file": ("p_21.png", png_bytes, "image/png")},
            )
            assert r_21.status_code == 429

            r_stat = pclient.get(f"/m/{token}/status")
            assert r_stat.status_code == 200
            assert r_stat.json()["uploads_used"] == 20

        # Ensure full token was never logged
        all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
        assert token not in all_logs
        assert token[:4] in all_logs
    finally:
        pm.shutdown()
        jm.shutdown(wait=True)


def test_main_app_phone_session_lifecycle_expiry_ip_switch_and_settings(tmp_path: Path) -> None:
    """Verify session create/get/delete, token rotation, IP switch, clock expiry, lifespan stop, settings."""
    runs_dir = tmp_path / "runs"
    now = [1_700_000_000.0]
    runners: list[_FakeRunner] = []

    jm = JobManager(runs_dir=runs_dir, ollama_url="http://127.0.0.1:1")
    pm = PhoneSessionManager(
        jm,
        clock=lambda: now[0],
        server_factory=lambda app, host, port: runners.append(_FakeRunner(app, host, port)) or runners[-1],
        interfaces_provider=lambda: {
            "WiFi": [SimpleNamespace(family=socket.AF_INET, address="192.168.0.10")],
            "Ethernet": [SimpleNamespace(family=socket.AF_INET, address="10.0.0.5")],
        },
        stats_provider=lambda: {
            "WiFi": SimpleNamespace(isup=True),
            "Ethernet": SimpleNamespace(isup=True),
        },
    )

    app = create_app(
        runs_dir=runs_dir,
        manager=jm,
        ollama_url="http://127.0.0.1:1",
        phone_session_manager=pm,
    )
    try:
        with TestClient(app) as client:
            # Update phone settings via PUT /api/settings
            r_set = client.put(
                "/api/settings",
                json={"phone_port": 8770, "phone_session_minutes": 30},
            )
            assert r_set.status_code == 200
            assert r_set.json()["phone_port"] == 8770
            assert r_set.json()["phone_session_minutes"] == 30

            # Start session -> uses settings defaults (port 8770, minutes 30)
            r1 = client.post("/api/phone/session", json={"mode": "handwriting"})
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["active"] is True
            assert d1["port"] == 8770
            assert d1["minutes"] == 30
            assert d1["selected_ip"] == "192.168.0.10"
            assert d1["lan_ips"] == ["192.168.0.10", "10.0.0.5"]
            assert d1["url"] in d1["qr_svg"]
            tok1 = d1["url"].rsplit("/m/", 1)[1]
            assert runners[-1].port == 8770 and runners[-1].started is True

            # Switch LAN IP without invalidating token
            r_ip = client.get("/api/phone/session?ip=10.0.0.5")
            assert r_ip.status_code == 200
            d_ip = r_ip.json()
            assert d_ip["selected_ip"] == "10.0.0.5"
            assert f"http://10.0.0.5:8770/m/{tok1}" == d_ip["url"]
            assert d_ip["url"] in d_ip["qr_svg"]

            # Starting a new session invalidates old token
            r2 = client.post("/api/phone/session", json={"minutes": 5, "mode": "photo"})
            assert r2.status_code == 200
            tok2 = r2.json()["url"].rsplit("/m/", 1)[1]
            assert tok2 != tok1
            with TestClient(pm._phone_app) as pclient:
                assert pclient.get(f"/m/{tok1}").status_code == 404
                assert pclient.get(f"/m/{tok2}").status_code == 200

            # Advancing clock past 5 minutes expires session and stops server
            now[0] += 301.0
            r_exp = client.get("/api/phone/session")
            assert r_exp.status_code == 200
            assert r_exp.json()["active"] is False
            assert runners[-1].stopped is True

            # Start another session, then verify lifespan shutdown stops it automatically
            r3 = client.post("/api/phone/session", json={"minutes": 15})
            assert r3.status_code == 200
            last_runner = runners[-1]
            assert last_runner.started is True and last_runner.stopped is False

        # TestClient exited -> lifespan stopped phone server
        assert last_runner.stopped is True
    finally:
        jm.shutdown(wait=True)

    # CLI --phone-port passes through to create_app
    runner = CliRunner()
    with (
        patch("ocrtool.server.create_app", return_value=object()) as mock_create,
        patch("uvicorn.run"),
    ):
        res = runner.invoke(cli_app, ["ui", "--no-browser", "--phone-port", "8799"])
        assert res.exit_code == 0, res.output
        assert mock_create.call_args.kwargs["phone_port"] == 8799
