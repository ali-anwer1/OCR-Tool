"""Handwriting photo: cold vs warm extraction timing, raw RapidOCR, Ollama vision check."""
import base64, json, sys, time, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
IMG = ROOT / "_review" / "fixtures" / "handwriting_note.jpeg"
OUT_ROOT = ROOT / "_review" / "scratch" / "hw_probe"
OUT_ROOT.mkdir(parents=True, exist_ok=True)
def t(): return time.perf_counter()

from ocrtool.extract import build_converter, extract_document, resolve_models_dir
md = resolve_models_dir(None) / "docling"

def texts(out):
    e = json.loads((out / "elements.json").read_text(encoding="utf-8"))
    return [(el["text"], el.get("ocr_confidence")) for el in e["elements"]], e["timings_sec"]["total"]

print("=== A. Docling pipeline ===", flush=True)
s = t(); conv = build_converter(table_mode="fast", force_ocr=False, docling_models_dir=md); print(f"build_converter: {t()-s:.1f}s", flush=True)
for label, kw in [("cold(1st)", {}), ("warm", {}), ("warm photo", {"photo": True}), ("warm no-preprocess", {"preprocess": False})]:
    out = OUT_ROOT / ("out_" + label.replace(" ", "_").replace("(", "").replace(")", ""))
    s = t(); extract_document(IMG, out, converter=conv, **kw); wall = t() - s
    tx, tot = texts(out); print(f"{label:20s} wall={wall:.1f}s reported={tot:.1f}s -> {tx}", flush=True)

print("\n=== B. RapidOCR only (no layout model) ===", flush=True)
from rapidocr import RapidOCR
from rapidocr.utils.typings import EngineType
import cv2
r = md / "RapidOcr"
params = {"Global.log_level": "warning", "EngineConfig.onnxruntime.intra_op_num_threads": 8,
          "Det.engine_type": EngineType.ONNXRUNTIME, "Cls.engine_type": EngineType.ONNXRUNTIME, "Rec.engine_type": EngineType.ONNXRUNTIME,
          "Det.model_path": str(r / "PP-OCRv6_det_small.onnx"), "Cls.model_path": str(r / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
          "Rec.model_path": str(r / "PP-OCRv6_rec_small.onnx")}
s = t(); reader = RapidOCR(params=params); print(f"init: {t()-s:.2f}s")
img = cv2.imread(str(IMG))
for i in range(2):
    s = t(); res = reader(img); el = t() - s
    print(f"run{i+1}: {el:.2f}s ->", [(x, round(float(c), 3)) for x, c in zip(res.txts or [], res.scores or [])], flush=True)

print("\n=== C. Ollama ===", flush=True)
import httpx
try:
    tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=10).json()
    names = [m["name"] for m in tags.get("models", [])]; print("installed:", names)
    vision = []
    for n in names:
        info = httpx.post("http://127.0.0.1:11434/api/show", json={"model": n}, timeout=30).json()
        caps = info.get("capabilities"); print(f"  {n}: caps={caps} size={info.get('details',{}).get('parameter_size')}")
        if caps and "vision" in caps: vision.append(n)
    b64 = base64.b64encode(IMG.read_bytes()).decode()
    for n in vision[:2]:
        s = t()
        rr = httpx.post("http://127.0.0.1:11434/api/chat", timeout=400, json={"model": n, "stream": False, "think": False,
             "options": {"num_predict": 120, "temperature": 0},
             "messages": [{"role": "user", "content": "Transcribe all handwritten text in this image exactly, line by line. Use arrows like -> or ↓ where drawn. Output only the text.", "images": [b64]}]}).json()
        print(f"VISION {n}: {t()-s:.1f}s ->", repr(rr.get("message", {}).get("content", rr)), flush=True)
except Exception as ex:
    print("ollama error:", ex)
