"""Targeted review checks for ocrtool. Usage: python review_checks.py [quick|dense]"""
import json, sys, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "_review" / "scratch" / "review_checks"
SAMPLES = ROOT / "samples"

def hdr(t): print("\n" + "=" * 70 + "\n" + t + "\n" + "=" * 70, flush=True)

def check(name, fn):
    hdr(name)
    t0 = time.perf_counter()
    try:
        fn()
    except Exception:
        traceback.print_exc()
    print(f"[{name}] took {time.perf_counter()-t0:.1f}s", flush=True)

def load(d):
    from ocrtool.schemas import DocumentElements
    return DocumentElements.model_validate_json((d / "elements.json").read_text(encoding="utf-8"))

# ---------- 1. native PDF with default preprocessing ----------
def c1_native_pdf():
    from ocrtool.extract import extract_document
    from collections import Counter
    for pre in (True, False):
        d = OUT / f"digital_pre{int(pre)}"
        r = extract_document(SAMPLES / "synthetic_spec_digital.pdf", d, preprocess=pre)
        de = r["doc_elements"]
        print(f"preprocess={pre}: elements={len(de.elements)} sec/page={de.timings_sec['sec_per_page']:.2f} "
              f"tier={de.engine.confidence_tier} text_source={dict(Counter(e.text_source for e in de.elements))}")

# ---------- 2. validator does not check requirement label / unit ----------
def c2_validator():
    from ocrtool.llm import validate_requirements
    from ocrtool.schemas import ExtractedRequirement
    de = load(SAMPLES / "out_pre")
    by_text = {e.text: e.id for e in de.elements}
    w, t = by_text["4.5 kg"], by_text["-20 °C to +60 °C"]
    cases = [
        ("wrong label, right value cell", ExtractedRequirement(requirement="Operating Temperature", value="4.5 kg", unit="kg", source_element_ids=[w])),
        ("hallucinated unit", ExtractedRequirement(requirement="Maximum Weight", value="4.5", unit="lb", source_element_ids=[w])),
        ("value '4' citing '4.5 kg'", ExtractedRequirement(requirement="Maximum Weight", value="4", unit="kg", source_element_ids=[w])),
        ("reasonable paraphrase '-20 to 60'", ExtractedRequirement(requirement="Operating Temperature", value="-20 to 60", unit="°C", source_element_ids=[t])),
        ("trailing zero '4.50 kg'", ExtractedRequirement(requirement="Maximum Weight", value="4.50 kg", unit="kg", source_element_ids=[w])),
    ]
    res = validate_requirements([c for _, c in cases], de)
    for (label, _), v in zip(cases, res):
        print(f"{label:38s} -> {v.status:15s} {v.issues}")

# ---------- 3. bbox drift after deskew ----------
def c3_bbox_drift():
    pre, raw = load(SAMPLES / "out_pre"), load(SAMPLES / "out_raw")
    raw_by_text = {e.text: e for e in raw.elements}
    print("Same text, page, bbox from preprocessed run vs raw run (raw = position in the actual scanned file). Units: PDF points")
    for e in pre.elements:
        r = raw_by_text.get(e.text)
        if r is None or r.page != e.page:
            continue
        dx = max(abs(e.bbox.x0 - r.bbox.x0), abs(e.bbox.x1 - r.bbox.x1))
        dy = max(abs(e.bbox.y0 - r.bbox.y0), abs(e.bbox.y1 - r.bbox.y1))
        print(f"p{e.page} {e.text[:40]:40s} dx={dx:6.1f} dy={dy:6.1f}  (line height ~{e.bbox.y1-e.bbox.y0:.1f})")
    for p in pre.pages:
        print(f"page {p.page}: skew corrected {p.skew_angle_deg:+.2f} deg, size {p.width}x{p.height}")

# ---------- 4. confidence rounding: mean > min ----------
def c4_rounding():
    for d in ("out_pre", "out_raw"):
        bad = [(e.id, e.ocr_confidence, e.ocr_confidence_min) for e in load(SAMPLES / d).elements
               if e.ocr_confidence is not None and e.ocr_confidence_min is not None and e.ocr_confidence < e.ocr_confidence_min]
        print(d, "mean<min cases:", bad)

# ---------- 5. Ollama timeout handling ----------
def c5_timeout():
    from ocrtool.llm import call_ollama_requirements
    try:
        call_ollama_requirements("[E0001] (p.1, paragraph): Voltage shall be 24 V.", timeout_sec=0.05)
        print("no exception (call finished in <0.05s?)")
    except RuntimeError as e:
        print("RuntimeError (handled path):", e)
    except Exception as e:
        print(f"UNHANDLED {type(e).__module__}.{type(e).__name__}: {e}")

# ---------- 6. dense spec: chunking, timeout, crash behaviour ----------
def c6_dense():
    from fpdf import FPDF
    from ocrtool.extract import extract_document
    from ocrtool.llm import run_requirements_pipeline, chunk_elements_by_page
    pdf_path = OUT / "dense_spec.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(unit="mm", format="A4"); pdf.set_auto_page_break(True, 12); pdf.add_page()
    pdf.set_font("Helvetica", "B", 13); pdf.cell(0, 8, "3. Detailed Hardware Requirements", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.5)
    widths = [62, 48, 70]
    for h in ("Parameter", "Requirement", "Verification"):
        pdf.cell(widths[["Parameter","Requirement","Verification"].index(h)], 6, h, border=1)
    pdf.ln()
    for i in range(1, 46):
        row = [f"Parameter {i:02d} rating", f"{10+i*1.5:.1f} units min", f"Test procedure TP-{100+i}"]
        for w, v in zip(widths, row): pdf.cell(w, 5.6, v, border=1)
        pdf.ln()
    pdf.output(str(pdf_path))
    d = OUT / "dense"
    r = extract_document(pdf_path, d, preprocess=True)
    de = r["doc_elements"]
    chunks = chunk_elements_by_page(de.elements)
    print(f"elements={len(de.elements)} chunks={len(chunks)} chars={[len(c[1]) for c in chunks]} (45 real requirements on page)")
    t0 = time.perf_counter()
    try:
        out, *_ = run_requirements_pipeline(d)
        print("summary:", out.summary, "calls:", [(c.wall_time_sec, c.prompt_eval_count, c.eval_count) for c in out.llm_calls])
    except Exception as e:
        print(f"PIPELINE FAILED after {time.perf_counter()-t0:.1f}s: {type(e).__module__}.{type(e).__name__}: {e}")
        print("requirements.json written?", (d / "requirements.json").exists())

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "quick"
    if mode == "quick":
        check("2. validator label/unit/number checks", c2_validator)
        check("3. bbox drift after deskew", c3_bbox_drift)
        check("4. confidence rounding", c4_rounding)
        check("5. Ollama timeout handling", c5_timeout)
        check("1. digital PDF with/without preprocessing", c1_native_pdf)
    else:
        check("6. dense spec end-to-end", c6_dense)
