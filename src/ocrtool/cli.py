"""CLI entry point for `python -m ocrtool`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import typer
from rich.console import Console
from rich.table import Table

from ocrtool.config import (
    DEFAULT_LOW_CONF_THRESHOLD,
    DEFAULT_MAX_CHARS_PER_CALL,
    DEFAULT_MODEL,
    DEFAULT_NUM_CTX,
    DEFAULT_OLLAMA_URL,
    DEFAULT_TIMEOUT_SEC,
    DEFAULT_VISION_MODEL,
)
from ocrtool.extract import extract_batch, extract_document
from ocrtool.llm import run_requirements_pipeline, run_template_pipeline
from ocrtool.schemas import ExtractionMode

app = typer.Typer(
    name="ocrtool",
    help="Offline OCR extraction & traceability pipeline with local LLM feasibility test.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def extract(
    file: Path = typer.Argument(..., exists=True, readable=True, help="Input PNG, JPG, or PDF."),
    out: Path = typer.Option(..., "--out", "-o", help="Output directory."),
    preprocess: bool = typer.Option(
        True,
        "--preprocess/--no-preprocess",
        help="Enable or disable OpenCV deskew/denoise/contrast preprocessing.",
    ),
    force_ocr: bool = typer.Option(
        False,
        "--force-ocr",
        help="Force full-page OCR even when digital PDF text is present.",
    ),
    table_mode: Literal["fast", "accurate"] = typer.Option(
        "fast",
        "--table-mode",
        help="Docling TableFormer mode: fast (CPU-friendly) or accurate.",
    ),
    models_dir: Optional[Path] = typer.Option(
        None,
        "--models-dir",
        help="Local offline models directory (defaults to ./models or OCRTOOL_MODELS_DIR).",
    ),
    dpi: int = typer.Option(
        250,
        "--dpi",
        min=100,
        max=400,
        help="Rasterization DPI when preprocessing PDFs.",
    ),
    photo: bool = typer.Option(
        False,
        "--photo/--no-photo",
        help="Apply uneven-lighting / shadow illumination normalization before OCR.",
    ),
    mode: Optional[ExtractionMode] = typer.Option(
        None,
        "--mode",
        help="Extraction mode: document, photo, or handwriting.",
    ),
    pages: Optional[str] = typer.Option(
        None,
        "--pages",
        help="1-indexed page range to extract from PDFs (e.g. '1-3,5').",
    ),
    crops: bool = typer.Option(
        False,
        "--crops/--no-crops",
        help="Render verification PNG crops for extracted elements into <out>/crops/.",
    ),
    vision_model: str = typer.Option(
        DEFAULT_VISION_MODEL,
        "--vision-model",
        help="Local Ollama vision model for --mode handwriting.",
    ),
    ollama_url: str = typer.Option(
        DEFAULT_OLLAMA_URL,
        "--ollama-url",
        help="Local Ollama base URL for --mode handwriting.",
    ),
) -> None:
    """Extract structured Markdown, traceable elements.json, and Word document.docx."""
    result = extract_document(
        input_path=file,
        out_dir=out,
        preprocess=preprocess,
        force_ocr=force_ocr,
        table_mode=table_mode,
        models_dir=models_dir,
        dpi=dpi,
        photo=photo,
        mode=mode,
        pages=pages,
        crops=crops,
        vision_model=vision_model,
        ollama_url=ollama_url,
    )
    doc_el = result["doc_elements"]
    paths = result["paths"]

    tbl = Table(title=f"Extraction Summary ({file.name})")
    tbl.add_column("Page", justify="right")
    tbl.add_column("Preprocessed", justify="center")
    tbl.add_column("Rot (deg)", justify="right")
    tbl.add_column("Skew (deg)", justify="right")
    tbl.add_column("Preprocess (s)", justify="right")
    tbl.add_column("Extract est (s)", justify="right")
    tbl.add_column("Page OCR Score", justify="right")
    tbl.add_column("Low Conf", justify="right")
    tbl.add_column("Handwriting", justify="center")
    for p in doc_el.pages:
        tbl.add_row(
            str(p.page),
            "yes" if p.preprocessed else "no",
            str(p.rotation_deg),
            f"{p.skew_angle_deg:+.2f}",
            f"{p.timings_sec.get('preprocess', 0.0):.2f}",
            f"{p.timings_sec.get('extract_est', 0.0):.2f}",
            f"{p.page_ocr_score:.3f}" if p.page_ocr_score is not None else "N/A",
            str(p.low_confidence_count),
            "yes" if p.has_handwriting else "no",
        )
    console.print(tbl)

    t = doc_el.timings_sec
    console.print(
        f"[bold green]Done[/bold green] in {t.get('total', 0.0):.2f}s "
        f"({t.get('sec_per_page', 0.0):.2f}s/page) | "
        f"elements={len(doc_el.elements)} | "
        f"confidence_tier={doc_el.engine.confidence_tier}"
    )
    console.print(f"  - Markdown: {paths['markdown']}")
    console.print(f"  - Elements: {paths['elements']}")
    console.print(f"  - Word:     {paths['docx']}")
    if "crops_dir" in paths:
        console.print(f"  - Crops:    {paths['crops_dir']}")


@app.command()
def batch(
    input_dir: Path = typer.Argument(
        ..., exists=True, file_okay=False, help="Folder of PNG/JPG/PDF files."
    ),
    out: Path = typer.Option(..., "--out", "-o", help="Root output directory."),
    preprocess: bool = typer.Option(
        True,
        "--preprocess/--no-preprocess",
        help="Enable or disable OpenCV preprocessing.",
    ),
    photo: bool = typer.Option(
        False,
        "--photo/--no-photo",
        help="Apply uneven-lighting / shadow illumination normalization.",
    ),
    mode: Optional[ExtractionMode] = typer.Option(
        None,
        "--mode",
        help="Extraction mode: document, photo, or handwriting.",
    ),
    force_ocr: bool = typer.Option(
        False,
        "--force-ocr",
        help="Force full-page OCR even when digital PDF text is present.",
    ),
    table_mode: Literal["fast", "accurate"] = typer.Option(
        "fast",
        "--table-mode",
        help="Docling TableFormer mode: fast or accurate.",
    ),
    recursive: bool = typer.Option(
        False,
        "--recursive/--no-recursive",
        help="Recurse into subdirectories of input_dir.",
    ),
    models_dir: Optional[Path] = typer.Option(
        None,
        "--models-dir",
        help="Local offline models directory (defaults to ./models or OCRTOOL_MODELS_DIR).",
    ),
    dpi: int = typer.Option(
        250,
        "--dpi",
        min=100,
        max=400,
        help="Rasterization DPI when preprocessing PDFs.",
    ),
    vision_model: str = typer.Option(
        DEFAULT_VISION_MODEL,
        "--vision-model",
        help="Local Ollama vision model for --mode handwriting.",
    ),
    ollama_url: str = typer.Option(
        DEFAULT_OLLAMA_URL,
        "--ollama-url",
        help="Local Ollama base URL for --mode handwriting.",
    ),
) -> None:
    """Batch-extract all PNG, JPG, and PDF files in a folder with converter reuse."""
    summary, summary_path = extract_batch(
        input_dir=input_dir,
        out_dir=out,
        preprocess=preprocess,
        photo=photo,
        mode=mode,
        force_ocr=force_ocr,
        table_mode=table_mode,
        recursive=recursive,
        models_dir=models_dir,
        dpi=dpi,
        vision_model=vision_model,
        ollama_url=ollama_url,
    )

    tbl = Table(title=f"Batch Extraction Summary ({input_dir.name})")
    tbl.add_column("File")
    tbl.add_column("Status", justify="center")
    tbl.add_column("Pages", justify="right")
    tbl.add_column("Elements", justify="right")
    tbl.add_column("Elapsed (s)", justify="right")
    tbl.add_column("Error")
    for item in summary.files:
        tbl.add_row(
            item.relative_path,
            item.status,
            str(item.pages),
            str(item.elements),
            f"{item.elapsed_sec:.2f}",
            item.error or "-",
        )
    console.print(tbl)
    console.print(
        f"[bold green]Batch complete[/bold green] in {summary.total_elapsed_sec:.2f}s | "
        f"total={summary.total_files} | ok={summary.succeeded} | failed={summary.failed}"
    )
    console.print(f"  - Summary: {summary_path}")


def _print_llm_summary(output, model: str) -> None:
    tbl = Table(title=f"LLM Call Timings ({model})")
    tbl.add_column("Chunk", justify="right")
    tbl.add_column("Pages")
    tbl.add_column("Chars", justify="right")
    tbl.add_column("Status")
    tbl.add_column("Wall (s)", justify="right")
    tbl.add_column("Out Tokens", justify="right")
    tbl.add_column("tok/s", justify="right")
    for c in output.llm_calls:
        tbl.add_row(
            str(c.chunk_index),
            ",".join(str(p) for p in c.pages),
            str(c.chars_sent),
            c.status,
            f"{c.wall_time_sec:.2f}",
            str(c.eval_count),
            f"{c.tokens_per_sec:.2f}",
        )
    console.print(tbl)

    s = output.summary
    status_label = (
        "[bold yellow]Incomplete[/bold yellow]"
        if output.incomplete
        else "[bold green]Done[/bold green]"
    )
    console.print(
        f"{status_label} in {output.timings_sec.get('total', 0.0):.2f}s | "
        f"total={s['total']} | verified={s['verified']} | "
        f"mismatched/unsupported={s['unsupported_or_mismatched']} | "
        f"low_conf_warnings={s['low_confidence_warnings']}"
    )


@app.command()
def requirements(
    out_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Directory with elements.json."),
    model: str = typer.Option(DEFAULT_MODEL, "--model", help="Local Ollama model name."),
    ollama_url: str = typer.Option(
        DEFAULT_OLLAMA_URL,
        "--ollama-url",
        help="Local Ollama base URL.",
    ),
    think: bool = typer.Option(
        False,
        "--think/--no-think",
        help="Enable Qwen thinking tokens (slower on CPU).",
    ),
    max_chars_per_call: int = typer.Option(
        DEFAULT_MAX_CHARS_PER_CALL,
        "--max-chars-per-call",
        help="Max formatted element characters per Ollama request.",
    ),
    timeout: float = typer.Option(
        DEFAULT_TIMEOUT_SEC,
        "--timeout",
        help="Per-call HTTP timeout in seconds for Ollama.",
    ),
    num_ctx: int = typer.Option(
        DEFAULT_NUM_CTX,
        "--num-ctx",
        help="Context window size passed to Ollama.",
    ),
    low_conf_threshold: float = typer.Option(
        DEFAULT_LOW_CONF_THRESHOLD,
        "--low-conf-threshold",
        help="Flag verified requirements citing OCR elements below this confidence.",
    ),
    xlsx: bool = typer.Option(
        False,
        "--xlsx/--no-xlsx",
        help="Also export requirements.xlsx.",
    ),
    csv: bool = typer.Option(
        False,
        "--csv/--no-csv",
        help="Also export requirements.csv.",
    ),
    crops: bool = typer.Option(
        False,
        "--crops/--no-crops",
        help="Generate verification PNG crops under <out_dir>/crops/.",
    ),
    source: Optional[Path] = typer.Option(
        None,
        "--source",
        help="Original source PDF/image path for --crops (overrides elements.json source_path).",
    ),
) -> None:
    """Run local Ollama Qwen requirements feasibility extraction & validation."""
    output, req_json_path, report_md_path = run_requirements_pipeline(
        out_dir=out_dir,
        model=model,
        ollama_url=ollama_url,
        think=think,
        max_chars_per_call=max_chars_per_call,
        timeout_sec=timeout,
        num_ctx=num_ctx,
        low_conf_threshold=low_conf_threshold,
        write_xlsx=xlsx,
        write_csv=csv,
        crops=crops,
        source_path=source,
    )

    _print_llm_summary(output, model)
    console.print(f"  - Requirements: {req_json_path}")
    console.print(f"  - Report:       {report_md_path}")
    if xlsx:
        console.print(f"  - Excel:        {out_dir / 'requirements.xlsx'}")
    if csv:
        console.print(f"  - CSV:          {out_dir / 'requirements.csv'}")
    if crops:
        console.print(f"  - Crops:        {out_dir / 'crops'}")


@app.command()
def template(
    out_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Directory with elements.json."),
    template_name: Literal["compliance_matrix", "invoice", "asset_label", "form"] = typer.Option(
        "compliance_matrix",
        "--template",
        "-t",
        help="Extraction template to run.",
    ),
    xlsx: bool = typer.Option(
        True,
        "--xlsx/--no-xlsx",
        help="Write <template>.xlsx workbook.",
    ),
    csv: bool = typer.Option(
        True,
        "--csv/--no-csv",
        help="Write <template>.csv table.",
    ),
    crops: bool = typer.Option(
        False,
        "--crops/--no-crops",
        help="Generate verification PNG crops under <out_dir>/crops/.",
    ),
    source: Optional[Path] = typer.Option(
        None,
        "--source",
        help="Original source PDF/image path for --crops (overrides elements.json source_path).",
    ),
    model: str = typer.Option(DEFAULT_MODEL, "--model", help="Local Ollama model name."),
    ollama_url: str = typer.Option(
        DEFAULT_OLLAMA_URL,
        "--ollama-url",
        help="Local Ollama base URL.",
    ),
    think: bool = typer.Option(
        False,
        "--think/--no-think",
        help="Enable Qwen thinking tokens (slower on CPU).",
    ),
    max_chars_per_call: int = typer.Option(
        DEFAULT_MAX_CHARS_PER_CALL,
        "--max-chars-per-call",
        help="Max formatted element characters per Ollama request.",
    ),
    timeout: float = typer.Option(
        DEFAULT_TIMEOUT_SEC,
        "--timeout",
        help="Per-call HTTP timeout in seconds for Ollama.",
    ),
    num_ctx: int = typer.Option(
        DEFAULT_NUM_CTX,
        "--num-ctx",
        help="Context window size passed to Ollama.",
    ),
    low_conf_threshold: float = typer.Option(
        DEFAULT_LOW_CONF_THRESHOLD,
        "--low-conf-threshold",
        help="Flag verified records citing OCR elements below this confidence.",
    ),
) -> None:
    """Run a pluggable extraction template on <out_dir>/elements.json with Excel/CSV/crop outputs."""
    output, paths = run_template_pipeline(
        out_dir=out_dir,
        template_name=template_name,
        model=model,
        ollama_url=ollama_url,
        think=think,
        max_chars_per_call=max_chars_per_call,
        timeout_sec=timeout,
        num_ctx=num_ctx,
        low_conf_threshold=low_conf_threshold,
        write_xlsx=xlsx,
        write_csv=csv,
        crops=crops,
        source_path=source,
    )

    _print_llm_summary(output, model)
    console.print(f"  - JSON:   {paths['json']}")
    console.print(f"  - Report: {paths['report']}")
    if "xlsx" in paths:
        console.print(f"  - Excel:  {paths['xlsx']}")
    if "csv" in paths:
        console.print(f"  - CSV:    {paths['csv']}")
    if "crops_dir" in paths:
        console.print(f"  - Crops:  {paths['crops_dir']}")


@app.command()
def ui(
    port: int = typer.Option(8765, "--port", min=1, max=65535, help="Local HTTP port."),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (default 127.0.0.1)."),
    runs_dir: Path = typer.Option(
        Path("runs"),
        "--runs-dir",
        help="Directory for UI workspace runs.",
    ),
    open_dir: Optional[Path] = typer.Option(
        None,
        "--open",
        exists=True,
        file_okay=False,
        help="Mount an existing CLI output directory into the UI.",
    ),
    models_dir: Optional[Path] = typer.Option(
        None,
        "--models-dir",
        help="Local offline models directory (defaults to ./models or OCRTOOL_MODELS_DIR).",
    ),
    ollama_url: str = typer.Option(
        DEFAULT_OLLAMA_URL,
        "--ollama-url",
        help="Local Ollama base URL.",
    ),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Do not automatically open the browser tab on startup.",
    ),
    phone_port: Optional[int] = typer.Option(
        None,
        "--phone-port",
        min=1,
        max=65535,
        help="Port for the optional LAN phone-upload server (default 8766 or Settings).",
    ),
) -> None:
    """Launch the 100% offline FastAPI local visual workbench."""
    import threading
    import webbrowser

    import uvicorn

    from ocrtool.server import create_app

    web_app = create_app(
        runs_dir=runs_dir,
        models_dir=models_dir,
        ollama_url=ollama_url,
        open_dir=open_dir,
        prewarm=True,
        phone_port=phone_port,
    )
    url = f"http://{host}:{port}"
    console.print(f"[bold green]ocrtool UI[/bold green] listening at {url} (runs_dir={runs_dir.resolve()})")
    if open_dir is not None:
        console.print(f"  - Mounted --open dir: {open_dir.resolve()}")

    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    uvicorn.run(web_app, host=host, port=port, log_level="info")


def main() -> None:
    app()
