"""Probes for the two uncommitted follow-ups (SourceRenderError, escape_csv_cell)."""
import io, shutil, sys, time, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from fastapi.testclient import TestClient
from ocrtool.server import create_app
from ocrtool.spreadsheet import escape_csv_cell, _SAFE_NEGATIVE_MEASUREMENT_RE

WORK = ROOT / "_review" / "scratch" / "followup_probe"
shutil.rmtree(WORK, ignore_errors=True); WORK.mkdir(parents=True)
SAMPLES = ROOT / "samples"

def wait(c, rid, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/runs/{rid}").json()["job"]
        if j["status"] in ("done", "failed"): return j
        time.sleep(1)
    return j

print("=== A. page render on bad sources ===", flush=True)
good = (SAMPLES / "synthetic_spec_digital.pdf").read_bytes()
cases = {
    "garbage.pdf": b"%PDF-1.4\nnot-a-valid-pdf",
    "truncated_half.pdf": good[: len(good) // 2],
    "truncated_tail.pdf": good[:-200],
    "corrupt.jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 64,
    "corrupt.png": b"\x89PNG\r\n\x1a\n" + b"junk" * 20,
}
app = create_app(WORK)
with TestClient(app, raise_server_exceptions=False) as c:
    for name, data in cases.items():
        try:
            mime = "application/pdf" if name.endswith(".pdf") else "image/" + name.rsplit(".", 1)[1]
            r = c.post("/api/runs", files={"file": (name, data, mime)})
            if r.status_code != 202:
                print(f"{name}: upload -> {r.status_code} {r.json().get('detail')}"); continue
            rid = r.json()["run_id"]; j = wait(c, rid)
            out = []
            for n in (1, 2, 99):
                p = c.get(f"/api/runs/{rid}/pages/{n}.png")
                d = p.json().get("detail") if p.headers.get("content-type", "").startswith("application/json") else p.headers.get("content-type")
                out.append(f"p{n}={p.status_code}")
                if p.status_code >= 500 or n == 1: out.append(f"[{str(d)[:110]}]")
            print(f"{name}: job={j['status']} | " + " ".join(out), flush=True)
        except Exception:
            print(name, "EXCEPTION"); traceback.print_exc()

print("\n=== B. escape_csv_cell ===", flush=True)
safe_expected = ["-5 V DC", "-40 to 85", "-40 to +85 °C", "-20 °C to +60 °C", "-12 V DC to +12 V DC",
                 "-5", "-3.14%", "-0.5 mm", "-90 dBm", "-10 kV/m", "-40°C to 85°C", "-48 V DC nominal"]
for v in safe_expected:
    print(f"{'OK  ' if escape_csv_cell(v) == v else 'FAIL'} keep    {v!r} -> {escape_csv_cell(v)!r}")
dangerous = ["-1+1", "-SUM(A1:A2)", "-2+3+cmd|' /C calc'!A0", "-5 V DC\n=1+1", "-5 V\r\n+cmd|'/c calc'!A0",
             "-1 A1", "-5 to A1", "-5 V DC to", "-5 V DC -1", "-5 V&\"x\"", "-5 V DC,=1+1", "-5 HYPERLINK",
             "-5 to 6 to 7", "- 5", "-5 V DC V DC V DC V DC V DC"]
for v in dangerous:
    e = escape_csv_cell(v)
    print(f"{'esc ' if e != v else 'KEPT'} {v!r} -> {e!r}")
print("\nregex:", _SAFE_NEGATIVE_MEASUREMENT_RE.pattern)
