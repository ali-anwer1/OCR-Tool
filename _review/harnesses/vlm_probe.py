"""Transcribe the handwriting photo with each local vision model; 2 runs each (cold, warm)."""
import base64, time, httpx
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
IMG = ROOT / "_review" / "fixtures" / "handwriting_note.jpeg"
b64 = base64.b64encode(IMG.read_bytes()).decode()
PROMPT = ("Transcribe all handwritten and printed text in this image exactly, line by line, top to bottom. "
          "Keep arrows as -> <- or the arrow characters. Output only the text.")
for m in ["qwen3.5:0.8b", "qwen3.5:2b", "qwen3.5:4b", "gemma4:e2b", "gemma3:4b"]:
    for run in ("cold", "warm"):
        s = time.perf_counter()
        try:
            r = httpx.post("http://127.0.0.1:11434/api/chat", timeout=400, json={
                "model": m, "stream": False, "think": False, "keep_alive": "2m",
                "options": {"num_predict": 120, "temperature": 0},
                "messages": [{"role": "user", "content": PROMPT, "images": [b64]}]}).json()
            out = r.get("message", {}).get("content") or r.get("error")
            ev = r.get("eval_count"); pe = r.get("prompt_eval_count")
        except Exception as ex:
            out, ev, pe = f"EXC {ex}", None, None
        print(f"{m:14s} {run}: {time.perf_counter()-s:6.1f}s prompt_tok={pe} out_tok={ev} -> {out!r}", flush=True)
    httpx.post("http://127.0.0.1:11434/api/generate", json={"model": m, "keep_alive": 0}, timeout=60)
