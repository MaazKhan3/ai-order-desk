"""Realistic scan degradation pipeline for eval/dev and eval/po30 scanned PDFs (PLAN.md §8a)."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import numpy as np
from fpdf import FPDF
from PIL import Image, ImageFilter

from orderdesk.ingest.pdf_digital import render_pdf_pages_png


def degrade_pdf_to_scan(
    digital_pdf_bytes: bytes,
    seed: int = 42,
    dpi: int = 180,
    angle_deg: float = 1.4,
    blur_radius: float = 0.45,
    jpeg_quality: int = 68,
    noise_sigma: float = 4.5,
    fax_1bit: bool = False,
) -> bytes:
    """Rasterize a digital PDF and apply rotation, blur, noise, JPEG/1-bit fax degradation,
    then re-embed as an image-only PDF (0 embedded text chars -> triggers scanned_pdf path).
    """
    rng = np.random.default_rng(seed)
    png_pages = render_pdf_pages_png(digital_pdf_bytes, dpi=dpi)

    pdf = FPDF(unit="pt", format="letter")
    pdf.set_auto_page_break(False)

    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, png_bytes in enumerate(png_pages):
            img = Image.open(io.BytesIO(png_bytes)).convert("RGB")

            # 1. Slight deskew / scanner tilt (±1–2 deg)
            if abs(angle_deg) > 0.01:
                img = img.rotate(angle_deg, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))

            # 2. Optical blur
            if blur_radius > 0:
                img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))

            # 3. Scanner grain / noise
            if noise_sigma > 0:
                arr = np.asarray(img, dtype=np.float32)
                noise = rng.normal(0.0, noise_sigma, size=arr.shape)
                arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
                img = Image.fromarray(arr, mode="RGB")

            # 4. Fax 1-bit monochrome OR JPEG compression artifacts
            img_path = Path(tmpdir) / f"page_{idx}.jpg"
            if fax_1bit:
                gray = img.convert("L")
                # Clean threshold for 1-bit fax look while keeping text readable by OCR
                bw = gray.point(lambda p: 255 if p > 185 else 0, mode="1")
                img_path = Path(tmpdir) / f"page_{idx}.png"
                bw.save(img_path, format="PNG")
            else:
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=jpeg_quality)
                buf.seek(0)
                img_path.write_bytes(buf.getvalue())

            pdf.add_page()
            pdf.image(str(img_path), x=0, y=0, w=612, h=792)

    out = pdf.output()
    return bytes(out)
