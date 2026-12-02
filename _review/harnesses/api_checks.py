"""Edge-case checks for the ocrtool web API (in-process TestClient)."""
import io, json, shutil, sys, time, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from fastapi.testclient import TestClient
from PIL import Image
from ocrtool.server import create_app
from ocrtool.jobs import JobManager

WORK = ROOT / "_review" / "scratch" / "api_checks"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True)
SAMPLES = ROOT / "samples"

def hdr(t): print("\n" + "=" * 60 + "\n" + t + "\n" + "=" * 60, flush=True)
def check(name, fn):
    hdr(name)
    try: fn()
    except Exception: traceback.print_exc()

def wait(c, rid, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/runs/{rid}").json()["job"]
        if j["status"] in ("done", "failed"): return j
        time.sleep(1)
    return j

app = create_app(WORK)
with TestClient(app) as c:
    print("health:", {k: v for k, v in c.get("/api/health").json().items() if k in ("models_ok", "ollama_ok", "default_model")})

    def t_bad_uploads():
        r = c.post("/api/runs", files={"file": ("x.txt", b"hi", "text/plain")}); print("txt upload ->", r.status_code, r.json().get("detail"))
        r = c.post("/api/runs", files={"file": ("x.pdf", b"", "application/pdf")}); print("empty pdf ->", r.status_code, r.json().get("detail"))
        r = c.post("/api/runs", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
        print("corrupt pdf ->", r.status_code); j = wait(c, r.json()["run_id"]); print("   job:", j["status"], (j["error"] or "")[:150])
        r = c.post("/api/runs", files={"file": ("s.pdf", (SAMPLES/"synthetic_spec_digital.pdf").read_bytes(), "application/pdf")}, data={"pages": "abc"})
        print("pages=abc ->", r.status_code, r.json().get("detail") if r.status_code != 202 else "")
        if r.status_code == 202:
            j = wait(c, r.json()["run_id"]); print("   job:", j["status"], (j["error"] or "")[:150])
        r = c.post("/api/runs", files={"file": ("s.pdf", (SAMPLES/"synthetic_spec_digital.pdf").read_bytes(), "application/pdf")}, data={"pages": "5"}); print("pages=5 on 2-page pdf ->", r.status_code, r.json().get("detail"))
        r = c.post("/api/runs", files={"file": ("s.pdf", b"%PDF", "application/pdf")}, data={"template": "nope"}); print("bad template ->", r.status_code, r.json().get("detail"))
        r = c.post("/api/runs", files={"file": ("s.pdf", b"%PDF", "application/pdf")}, data={"dpi": "abc"}); print("dpi=abc ->", r.status_code)
    check("A. bad uploads / options", t_bad_uploads)

    def t_traversal():
        rid = c.get("/api/runs").json()["runs"][0]["run_id"]
        for p in [f"/api/runs/{rid}/files/..%2f..%2fpyproject.toml", f"/api/runs/{rid}/files/..%5c..%5cpyproject.toml",
                  f"/api/runs/{rid}/files/job.json", f"/api/runs/{rid}/files/_page_cache/page_1.png",
                  "/api/runs/..%2f..%2f/elements", "/api/runs/%2e%2e/elements", f"/api/runs/{rid}/pages/0.png", f"/api/runs/{rid}/pages/99.png"]:
            r = c.get(p); print(f"{r.status_code}  {p}")
    check("B. path traversal / internal files", t_traversal)

    def t_exif():
        from PIL import ImageDraw, ImageFont
        base = Image.new("RGB", (800, 400), "white"); d = ImageDraw.Draw(base)
        try: f = ImageFont.truetype("arial.ttf", 40)
        except Exception: f = None
        d.text((40, 60), "ASSET TAG: KL-00451", fill="black", font=f); d.text((40, 160), "Serial No: 5CG1234XYZ", fill="black", font=f)
        # stored pixels = upright image transformed by inverse of the EXIF op
        inv = {3: Image.Transpose.ROTATE_180, 6: Image.Transpose.ROTATE_90, 8: Image.Transpose.ROTATE_270}
        for orient, tr in inv.items():
            stored = base.transpose(tr); exif = Image.Exif(); exif[0x0112] = orient
            buf = io.BytesIO(); stored.save(buf, "JPEG", exif=exif.tobytes())
            from PIL import ImageOps
            assert ImageOps.exif_transpose(Image.open(io.BytesIO(buf.getvalue()))).size == (800, 400)
            for pre in ("true", "false"):
                r = c.post("/api/runs", files={"file": (f"phone_o{orient}.jpg", buf.getvalue(), "image/jpeg")}, data={"preprocess": pre})
                rid = r.json()["run_id"]; j = wait(c, rid)
                el = c.get(f"/api/runs/{rid}/elements").json() if j["status"] == "done" else None
                png = c.get(f"/api/runs/{rid}/pages/1.png")
                pw, ph = Image.open(io.BytesIO(png.content)).size if png.status_code == 200 else (None, None)
                if not el: print(f"o{orient} pre={pre}: {j['status']} {j['error']}"); continue
                p = el["pages"][0]
                tag = next((e for e in el["elements"] if "KL-00451" in e["text"]), None)
                print(f"o{orient} pre={pre}: page {p['width']:.0f}x{p['height']:.0f} rot={p.get('rotation_deg')} | viewer {pw}x{ph} | tag norm bbox {tag['bbox']['norm'] if tag else None} (expected ~[0.05,0.15,0.5,0.3])")
                print("     texts:", [e["text"] for e in el["elements"]][:3])
    check("C. EXIF-rotated phone JPEG: viewer image vs extraction frame", t_exif)

    def t_review_export():
        r = c.post("/api/runs", files={"file": ("spec.pdf", (SAMPLES/"synthetic_spec_scanned.pdf").read_bytes(), "application/pdf")}, data={"template": "compliance_matrix"})
        rid = r.json()["run_id"]; t0 = time.time(); j = wait(c, rid, 900); print("template run:", j["status"], f"{time.time()-t0:.0f}s", j["error"])
        if j["status"] != "done": return
        tpl = c.get(f"/api/runs/{rid}/templates/compliance_matrix").json()
        print("records:", len(tpl["records"]), "summary:", tpl["summary"])
        first = tpl["records"][0]["row_index"]
        r = c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{first}", json={"edited_fields": {"value": "=HYPERLINK(\"http://example.com\",\"click\")"}})
        print("patch formula ->", r.status_code)
        r = c.post(f"/api/runs/{rid}/templates/compliance_matrix/export-reviewed"); print("export ->", r.status_code, r.json())
        from openpyxl import load_workbook
        ws = load_workbook(WORK / rid / "compliance_matrix_reviewed.xlsx").active
        cells = [(cell.coordinate, cell.data_type, cell.value) for row in ws.iter_rows(min_row=2, max_row=3) for cell in row if isinstance(cell.value, str) and cell.value[:1] in "=+-@"]
        print("formula-like cells in reviewed xlsx (data_type 'f' = live formula):", cells)
        ws2 = load_workbook(WORK / rid / "compliance_matrix.xlsx").active
        print("raw xlsx formula-like:", [(cl.coordinate, cl.data_type, cl.value) for row in ws2.iter_rows(min_row=2) for cl in row if isinstance(cl.value, str) and cl.value[:1] in "=+-@"][:5])
        print("csv first data row:", (WORK / rid / "compliance_matrix_reviewed.csv").read_text(encoding="utf-8").splitlines()[1][:120])
        print("raw xlsx row for -20 degC:", [(cl.coordinate, cl.data_type, cl.value) for row in ws2.iter_rows(min_row=2) for cl in row if isinstance(cl.value, str) and "60" in cl.value][:3])
        r = c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{first}", json={"edited_fields": {"value": {"nested": [1, 2]}}})
        print("patch dict value ->", r.status_code)
        r = c.post(f"/api/runs/{rid}/templates/compliance_matrix/export-reviewed"); print("export after dict edit ->", r.status_code, str(r.json())[:200])
        r = c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/9999", json={"review_status": "approved"}); print("patch bad row ->", r.status_code)
        r = c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{first}", json={"review_status": "bogus"}); print("patch bad status ->", r.status_code)
        r = c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{first}", json={"edited_fields": {"nonexistent": "x"}}); print("patch unknown field ->", r.status_code)
        print("RUN_ID_FOR_UI", rid)
        # --- P0-1 rebinding: approve row 3, edit row 2, then reorder + alter template output as a re-run would
        tpl = c.get(f"/api/runs/{rid}/templates/compliance_matrix").json()
        recs = tpl["records"]; r2, r3, r4 = recs[1], recs[2], recs[3]
        c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{r2['row_index']}", json={"edited_fields": {"value": "EDITED-VALUE"}})
        c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{r3['row_index']}", json={"review_status": "approved"})
        c.patch(f"/api/runs/{rid}/templates/compliance_matrix/records/{r4['row_index']}", json={"review_status": "rejected"})
        jp = WORK / rid / "compliance_matrix.json"; data = json.loads(jp.read_text(encoding="utf-8"))
        data["records"] = list(reversed(data["records"]))
        for i, rr in enumerate(data["records"], 1): rr["row_index"] = i
        # alter the rejected record's content so it should orphan
        for rr in data["records"]:
            if rr["fields"].get("requirement") == r4["raw_fields"]["requirement"]: rr["fields"]["value"] = rr["fields"]["value"] + " CHANGED"
        jp.write_text(json.dumps(data), encoding="utf-8")
        tpl2 = c.get(f"/api/runs/{rid}/templates/compliance_matrix").json()
        for rr in tpl2["records"]:
            if rr["review_status"] != "pending" or rr["edited_fields"]:
                print(f"  after reorder: row {rr['row_index']} req={rr['raw_fields'].get('requirement')!r} review={rr['review_status']} edits={rr['edited_fields']}")
        print(f"  expected: {r2['raw_fields']['requirement']!r}=edited, {r3['raw_fields']['requirement']!r}=approved, {r4['raw_fields']['requirement']!r} orphaned")
        print("  orphaned:", [(o.get('row_index'), o.get('review_status')) for o in tpl2.get("orphaned_reviews", [])], "summary.orphaned=", tpl2["summary"].get("orphaned"))
        r = c.post(f"/api/runs/{rid}/templates/compliance_matrix/export-reviewed"); print("  export after reorder ->", r.status_code)
        # --- P1-8 busy guard
        r1 = c.post(f"/api/runs/{rid}/templates/invoice", json={}); r2b = c.post(f"/api/runs/{rid}/templates/form", json={})
        print("  two template submits back-to-back ->", r1.status_code, r2b.status_code, r2b.json().get("detail") if r2b.status_code != 202 else "")
        wait(c, rid, 600)
    check("D. template run + review + reviewed export", t_review_export)

def t_stale():
    rid = "20990101_000000_stale_abcdef"; d = WORK / rid; d.mkdir()
    (d / "job.json").write_text(json.dumps({"run_id": rid, "source_file": "x.pdf", "created_at": "2099-01-01T00:00:00Z",
        "updated_at": "2099-01-01T00:00:00Z", "status": "extracting", "stage_message": "Extracting..."}), encoding="utf-8")
    m = JobManager(WORK); print("after restart, stale run status:", [r["status"] for r in m.list_runs() if r["run_id"] == rid]); m.shutdown()
check("E. job interrupted by server restart", t_stale)
print("\nALL DONE", flush=True)
