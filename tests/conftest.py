"""Synthetic multi-page PDF and skewed/noisy PNG test fixtures (no real client docs)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from fpdf import FPDF
from PIL import Image


def build_synthetic_spec_pdf(out_pdf: Path) -> Path:
    """Create a 2-page synthetic engineering specification PDF via fpdf2."""
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)

    # Page 1: Title, Overview, Bullet list, and Technical Spec Table
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "1. Industrial Sensor Controller Specification", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    pdf.set_font("Helvetica", "", 11)
    pdf.multi_cell(
        0,
        6,
        "This specification defines the mandatory electrical, mechanical, and environmental "
        "requirements for the Field Monitoring Unit (FMU-400). All supplied hardware must "
        "comply with the parameters listed below.",
    )
    pdf.ln(3)

    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, "1.1 General Compliance Criteria", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    bullets = [
        "- Enclosure shall be powder-coated aluminum alloy.",
        "- Firmware must operate offline without external network access.",
        "- Maximum continuous noise level shall not exceed 42 dBA at 1 m.",
    ]
    for b in bullets:
        pdf.cell(0, 6, b, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, "1.2 Technical Specification Matrix", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    headers = ["Parameter", "Specified Value", "Verification Method"]
    rows = [
        ["Supply Voltage", "24 V DC ± 10%", "Bench multimeter test"],
        ["Ingress Protection", "IP66", "IEC 60529 dust/water test"],
        ["Operating Temperature", "-20 °C to +60 °C", "Thermal chamber soak"],
        ["Maximum Weight", "4.5 kg", "Calibrated scale check"],
    ]
    col_widths = [58, 52, 65]

    pdf.set_font("Helvetica", "B", 10.5)
    for w, h_txt in zip(col_widths, headers):
        pdf.cell(w, 9, h_txt, border=1, align="L")
    pdf.ln()

    pdf.set_font("Helvetica", "", 10.5)
    for row in rows:
        for w, val in zip(col_widths, row):
            pdf.cell(w, 9, val, border=1, align="L")
        pdf.ln()

    # Page 2: Commercial & Delivery Terms
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 10, "2. Delivery and Warranty Requirements", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    pdf.set_font("Helvetica", "", 11)
    pdf.multi_cell(
        0,
        6,
        "The vendor shall deliver all production units within 8 weeks of purchase order "
        "issuance. Standard hardware warranty coverage shall be 36 months from site "
        "acceptance.",
    )
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "2.1 Commercial Schedule Table", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    sched_headers = ["Deliverable", "Target", "Notes"]
    sched_rows = [
        ["Delivery Lead Time", "8 weeks", "DAP warehouse"],
        ["Hardware Warranty", "36 months", "Parts and labor"],
        ["Response Time", "24 hours", "On-site support"],
    ]
    pdf.set_font("Helvetica", "B", 10.5)
    for w, h_txt in zip(col_widths, sched_headers):
        pdf.cell(w, 9, h_txt, border=1, align="L")
    pdf.ln()

    pdf.set_font("Helvetica", "", 10.5)
    for row in sched_rows:
        for w, val in zip(col_widths, row):
            pdf.cell(w, 9, val, border=1, align="L")
        pdf.ln()

    pdf.output(str(out_pdf))
    return out_pdf


def simulate_scanned_pages(
    source_pdf: Path,
    out_scanned_pdf: Path,
    out_png_page1: Path,
    skew_deg: float = 2.2,
    dpi: int = 200,
    alternate_sign: bool = True,
) -> tuple[Path, Path]:
    """Rasterize source_pdf, apply skew + mild noise + low contrast, save PDF & PNG."""
    rng = np.random.default_rng(42)
    pdf = pdfium.PdfDocument(str(source_pdf))
    scanned_pil_pages: list[Image.Image] = []

    try:
        scale = dpi / 72.0
        for idx in range(len(pdf)):
            page = pdf[idx]
            pil_rgb = page.render(scale=scale).to_pil().convert("RGB")
            page.close()

            bgr = cv2.cvtColor(np.array(pil_rgb), cv2.COLOR_RGB2BGR)
            h, w = bgr.shape[:2]

            # Apply skew
            if alternate_sign:
                angle = skew_deg if idx % 2 == 0 else -skew_deg * 0.8
            else:
                angle = skew_deg
            mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
            skewed = cv2.warpAffine(
                bgr,
                mat,
                (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=(245, 245, 245),
            )

            # Reduce contrast slightly & add mild scan noise
            low_contrast = np.clip(skewed.astype(np.float32) * 0.82 + 32.0, 0, 255)
            noise = rng.normal(0.0, 4.5, size=low_contrast.shape).astype(np.float32)
            noisy = np.clip(low_contrast + noise, 0, 255).astype(np.uint8)

            rgb_out = cv2.cvtColor(noisy, cv2.COLOR_BGR2RGB)
            pil_out = Image.fromarray(rgb_out)
            scanned_pil_pages.append(pil_out)

            if idx == 0:
                out_png_page1.parent.mkdir(parents=True, exist_ok=True)
                pil_out.save(str(out_png_page1), "PNG")
    finally:
        pdf.close()

    out_scanned_pdf.parent.mkdir(parents=True, exist_ok=True)
    scanned_pil_pages[0].save(
        str(out_scanned_pdf),
        "PDF",
        resolution=float(dpi),
        save_all=True,
        append_images=scanned_pil_pages[1:],
    )
    return out_scanned_pdf, out_png_page1


def build_mixed_pdf(digital_pdf: Path, scanned_pdf: Path, out_mixed_pdf: Path) -> Path:
    """Create a 2-page mixed PDF: page 1 digital text layer, page 2 scanned image."""
    dig = pdfium.PdfDocument(str(digital_pdf))
    scn = pdfium.PdfDocument(str(scanned_pdf))
    dest = pdfium.PdfDocument.new()
    try:
        dest.import_pages(dig, pages=[0])
        dest.import_pages(scn, pages=[1])
        out_mixed_pdf.parent.mkdir(parents=True, exist_ok=True)
        dest.save(str(out_mixed_pdf))
    finally:
        dest.close()
        dig.close()
        scn.close()
    return out_mixed_pdf


@pytest.fixture(scope="session")
def synthetic_docs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Session-scoped synthetic digital, scanned, mixed PDFs, and PNG."""
    base = tmp_path_factory.mktemp("synthetic_docs")
    digital_pdf = build_synthetic_spec_pdf(base / "synthetic_digital.pdf")
    scanned_pdf, scanned_png = simulate_scanned_pages(
        digital_pdf,
        out_scanned_pdf=base / "synthetic_scanned.pdf",
        out_png_page1=base / "synthetic_page1.png",
    )
    scanned_neg_pdf, _ = simulate_scanned_pages(
        digital_pdf,
        out_scanned_pdf=base / "synthetic_scanned_neg.pdf",
        out_png_page1=base / "synthetic_neg_page1.png",
        skew_deg=-1.8,
        alternate_sign=False,
    )
    mixed_pdf = build_mixed_pdf(
        digital_pdf,
        scanned_pdf,
        out_mixed_pdf=base / "synthetic_mixed.pdf",
    )
    return {
        "digital_pdf": digital_pdf,
        "scanned_pdf": scanned_pdf,
        "scanned_neg_pdf": scanned_neg_pdf,
        "scanned_png": scanned_png,
        "mixed_pdf": mixed_pdf,
    }
