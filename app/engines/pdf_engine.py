"""PDF rendering engine (PyMuPDF -> 2560px 16:9 PNGs) and built-in Photosynthesis 3-page Demo PDF."""

from __future__ import annotations

import io
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:
    import fitz  # type: ignore
from PIL import Image, ImageDraw, ImageFont

from app.engines.image_io import ensure_parent, save_image_pil

DEMO_SLIDE_WIDTH = 1920
DEMO_SLIDE_HEIGHT = 1080


def classify_doc_type(w_in: float, h_in: float) -> str:
    """Classify page dimensions into slides_16_9, a4_portrait, a4_landscape, or custom."""
    ratio = w_in / max(h_in, 0.01)
    if abs(ratio - (16.0 / 9.0)) < 0.12:
        return "slides_16_9"
    if h_in > w_in and abs(ratio - (8.27 / 11.69)) < 0.12:
        return "a4_portrait"
    if w_in > h_in and abs(ratio - (11.69 / 8.27)) < 0.12:
        return "a4_landscape"
    return "custom"


def _load_tc_font(
    size: int,
    bold: bool = False,
    font_family: str = "Microsoft JhengHei",
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load Traditional Chinese font on Windows (微軟正黑體 or 標楷體) with safe fallbacks."""
    is_kai = "kai" in (font_family or "").lower() or "標楷" in (font_family or "")
    if is_kai:
        candidates = [
            r"C:\Windows\Fonts\kaiu.ttf",
            r"C:\Windows\Fonts\msjh.ttc",
        ]
    elif bold:
        candidates = [
            r"C:\Windows\Fonts\msjhbd.ttc",
            r"C:\Windows\Fonts\msjh.ttc",
            r"C:\Windows\Fonts\mingliub.ttc",
            r"C:\Windows\Fonts\kaiu.ttf",
        ]
    else:
        candidates = [
            r"C:\Windows\Fonts\msjh.ttc",
            r"C:\Windows\Fonts\msjhbd.ttc",
            r"C:\Windows\Fonts\mingliu.ttc",
            r"C:\Windows\Fonts\kaiu.ttf",
        ]
    for fp in candidates:
        p = Path(fp)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=max(10, int(size)))
            except Exception:
                continue
    return ImageFont.load_default()


def render_pdf_to_pngs(
    pdf_path: str | Path,
    out_dir: str | Path,
    target_width: int = 2560,
) -> list[dict[str, Any]]:
    """Render each page of a PDF to high-resolution PNG (long edge = target_width, e.g. 2560px).

    Supports 16:9 slides (2560x1440), A4 Portrait (~1810x2560), A4 Landscape (~2560x1810), and custom sizes.
    Also detects physical page inches (width_in, height_in) and native PDF text layer presence.
    """
    pdf_p = Path(pdf_path)
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    pdf_bytes = pdf_p.read_bytes()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    rendered: list[dict[str, Any]] = []
    try:
        for idx, page in enumerate(doc, start=1):
            rect = page.rect
            w_in = round(float(rect.width) / 72.0, 3)
            h_in = round(float(rect.height) / 72.0, 3)
            long_edge = max(rect.width, rect.height, 1.0)
            scale = target_width / long_edge
            mat = fitz.Matrix(scale, scale)
            pix = page.get_pixmap(matrix=mat, alpha=False)

            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            # Snap very close 16:9 rounding to exact 2560x1440
            if rect.width >= rect.height and abs(img.width - target_width) <= 2:
                expected_h = int(round(target_width * rect.height / max(rect.width, 1.0)))
                if abs(expected_h - int(round(target_width * 9 / 16))) <= 4:
                    expected_h = int(round(target_width * 9 / 16))
                if (img.width, img.height) != (target_width, expected_h):
                    img = img.resize((target_width, expected_h), Image.Resampling.LANCZOS)

            has_native_text = len((page.get_text("text") or "").strip()) >= 6

            out_file = out_p / f"page_{idx:02d}.png"
            save_image_pil(img, out_file, fmt="PNG")
            rendered.append(
                {
                    "page": idx,
                    "path": out_file,
                    "width": img.width,
                    "height": img.height,
                    "width_in": w_in,
                    "height_in": h_in,
                    "has_native_text": has_native_text,
                }
            )
    finally:
        doc.close()

    return rendered


def ingest_single_image_to_slide(
    image_bytes: bytes,
    out_dir: str | Path,
) -> dict[str, Any]:
    """Convert an uploaded single image (PNG/JPG/WebP) into a normalized page PNG with inferred inches."""
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(image_bytes)) as im:
        im.load()
        rgb = im.convert("RGB")
        # Upscale small images moderately or keep high-res intact (cap extreme > 3840px)
        w, h = rgb.size
        long_edge = max(w, h)
        if long_edge > 3200:
            scale = 2560.0 / long_edge
            rgb = rgb.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)
            w, h = rgb.size

    ratio = w / max(h, 1.0)
    if abs(ratio - (16.0 / 9.0)) < 0.12:
        w_in, h_in = 13.333, 7.5
    elif h > w and abs(ratio - (8.27 / 11.69)) < 0.15:
        w_in, h_in = 8.27, 11.69
    elif w > h and abs(ratio - (11.69 / 8.27)) < 0.15:
        w_in, h_in = 11.69, 8.27
    elif w >= h:
        w_in = 13.333
        h_in = round(13.333 / ratio, 3)
    else:
        h_in = 11.69
        w_in = round(11.69 * ratio, 3)

    out_file = out_p / "page_01.png"
    save_image_pil(rgb, out_file, fmt="PNG")
    return {
        "page": 1,
        "path": out_file,
        "width": w,
        "height": h,
        "width_in": w_in,
        "height_in": h_in,
        "has_native_text": False,
    }


def _try_convert_ppt_to_pdf_external(ppt_path: Path, pdf_out: Path) -> bool:
    """Try LibreOffice headless or Windows PowerPoint COM to convert .ppt/.pptx -> .pdf."""
    # 1. Try LibreOffice (soffice)
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp_in = Path(td) / f"input{ppt_path.suffix.lower()}"
                tmp_in.write_bytes(ppt_path.read_bytes())
                subprocess.run(
                    [soffice, "--headless", "--convert-to", "pdf", "--outdir", td, str(tmp_in)],
                    capture_output=True,
                    timeout=60,
                    check=True,
                )
                gen_pdf = Path(td) / "input.pdf"
                if gen_pdf.exists():
                    pdf_out.write_bytes(gen_pdf.read_bytes())
                    return True
        except Exception:
            pass

    # 2. Try Windows PowerPoint COM automation (via PowerShell on ASCII temp path)
    if os.name == "nt":
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp_in = Path(td) / f"input{ppt_path.suffix.lower()}"
                tmp_pdf = Path(td) / "output.pdf"
                tmp_in.write_bytes(ppt_path.read_bytes())
                ps_script = (
                    f"$ppt = New-Object -ComObject PowerPoint.Application; "
                    f"$pres = $ppt.Presentations.Open('{tmp_in}', $true, $false, $false); "
                    f"$pres.SaveAs('{tmp_pdf}', 32); $pres.Close(); $ppt.Quit()"
                )
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    capture_output=True,
                    timeout=45,
                )
                if proc.returncode == 0 and tmp_pdf.exists():
                    pdf_out.write_bytes(tmp_pdf.read_bytes())
                    return True
        except Exception:
            pass
    return False


def convert_pptx_to_slides(
    ppt_path: str | Path,
    out_dir: str | Path,
    target_width: int = 2560,
) -> dict[str, Any]:
    """Convert .pptx/.ppt into high-res PNG slides + pre-extracted editable text boxes.

    Uses LibreOffice or PowerPoint COM when available; falls back to pure-Python python-pptx + Pillow rendering
    for .pptx so uploading PowerPoint works on EVERY teacher laptop even without Office/LibreOffice!
    """
    src = Path(ppt_path)
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    # First try external conversion to PDF (gives highest fidelity for complex .ppt / .pptx themes)
    converted_pdf = out_p / "_converted_from_ppt.pdf"
    if _try_convert_ppt_to_pdf_external(src, converted_pdf):
        pages = render_pdf_to_pngs(converted_pdf, out_p, target_width=target_width)
        return {"pages": pages, "pdf_path": converted_pdf, "extracted_text_map": {}}

    if src.suffix.lower() == ".ppt":
        raise RuntimeError(
            "此電腦未安裝 PowerPoint 或 LibreOffice，無法直接解析舊版 .ppt 二進位檔；請先存成 .pptx 或 .pdf 後再上傳。"
        )

    # Pure-Python fallback renderer for .pptx using python-pptx + Pillow
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from app.engines.ocr_engine import classify_pdf_font_name

    prs = Presentation(io.BytesIO(src.read_bytes()))
    w_in = round(float(prs.slide_width.inches), 3)
    h_in = round(float(prs.slide_height.inches), 3)
    long_edge = max(w_in, h_in, 1.0)
    px_per_in = target_width / long_edge
    w_px = int(round(w_in * px_per_in))
    h_px = int(round(h_in * px_per_in))

    pages: list[dict[str, Any]] = []
    extracted_text_map: dict[int, list[dict[str, Any]]] = {}

    for idx, slide in enumerate(prs.slides, start=1):
        canvas = Image.new("RGB", (w_px, h_px), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        slide_texts: list[dict[str, Any]] = []
        t_counter = 1

        for shape in slide.shapes:
            left_px = int(round((shape.left.inches / max(w_in, 0.01)) * w_px))
            top_px = int(round((shape.top.inches / max(h_in, 0.01)) * h_px))
            sw_px = max(1, int(round((shape.width.inches / max(w_in, 0.01)) * w_px)))
            sh_px = max(1, int(round((shape.height.inches / max(h_in, 0.01)) * h_px)))

            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    pic_im = Image.open(io.BytesIO(shape.image.blob)).convert("RGBA")
                    pic_im = pic_im.resize((sw_px, sh_px), Image.Resampling.LANCZOS)
                    canvas.paste(pic_im, (left_px, top_px), pic_im)
                except Exception:
                    pass
                continue

            if shape.has_text_frame:
                txt = (shape.text_frame.text or "").strip()
                if not txt:
                    continue
                # Inspect first non-empty run for font style
                font_pt = 22
                bold = False
                color_hex = "#0F172A"
                font_family = "Microsoft JhengHei"
                for p in shape.text_frame.paragraphs:
                    for r in p.runs:
                        if r.text.strip():
                            if r.font.size:
                                font_pt = int(round(r.font.size.pt))
                            if r.font.bold is not None:
                                bold = bool(r.font.bold)
                            if r.font.name:
                                font_family = classify_pdf_font_name(r.font.name)
                            try:
                                if r.font.color and r.font.color.rgb:
                                    color_hex = f"#{r.font.color.rgb}"
                            except Exception:
                                pass
                            break

                font_px = max(12, int(round(font_pt * (h_px / max(h_in * 72.0, 1.0)))))
                pil_font = _load_tc_font(font_px, bold=bold, font_family=font_family)
                rgb = (
                    int(color_hex[1:3], 16),
                    int(color_hex[3:5], 16),
                    int(color_hex[5:7], 16),
                )
                cur_y = top_px
                for line in txt.split("\n"):
                    draw.text((left_px, cur_y), line, fill=rgb, font=pil_font)
                    cur_y += int(round(font_px * 1.25))

                ymin = int(round(max(0, min(1000, (top_px / h_px) * 1000))))
                xmin = int(round(max(0, min(1000, (left_px / w_px) * 1000))))
                ymax = int(round(max(ymin + 1, min(1000, ((top_px + sh_px) / h_px) * 1000))))
                xmax = int(round(max(xmin + 1, min(1000, ((left_px + sw_px) / w_px) * 1000))))
                slide_texts.append(
                    {
                        "id": f"t{t_counter}",
                        "bbox_1000": [ymin, xmin, ymax, xmax],
                        "old_text": txt,
                        "new_text": txt,
                        "erase_only": False,
                        "font_family": font_family,
                        "font_pt": font_pt,
                        "bold": bold,
                        "color_hex": color_hex,
                        "align": "left",
                    }
                )
                t_counter += 1

        out_file = out_p / f"page_{idx:02d}.png"
        save_image_pil(canvas, out_file, fmt="PNG")
        pages.append(
            {
                "page": idx,
                "path": out_file,
                "width": w_px,
                "height": h_px,
                "width_in": w_in,
                "height_in": h_in,
                "has_native_text": False,
            }
        )
        extracted_text_map[idx] = slide_texts

    return {"pages": pages, "pdf_path": None, "extracted_text_map": extracted_text_map}


def _draw_sun_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int) -> None:
    """Draw a vibrant vector-like Sun illustration."""
    # Rays
    for i in range(12):
        angle = math.radians(i * 30)
        x1 = cx + int((r + 14) * math.cos(angle))
        y1 = cy + int((r + 14) * math.sin(angle))
        x2 = cx + int((r + 48) * math.cos(angle))
        y2 = cy + int((r + 48) * math.sin(angle))
        draw.line([(x1, y1), (x2, y2)], fill=(245, 158, 11), width=14)
    # Outer glow circle
    draw.ellipse([cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6], fill=(254, 215, 102))
    # Core circle
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(251, 191, 36), outline=(217, 119, 6), width=6)
    # Smile / friendly classroom accent
    draw.ellipse([cx - 26, cy - 18, cx - 12, cy - 4], fill=(146, 64, 14))
    draw.ellipse([cx + 12, cy - 18, cx + 26, cy - 4], fill=(146, 64, 14))
    draw.arc([cx - 26, cy - 4, cx + 26, cy + 28], start=15, end=165, fill=(146, 64, 14), width=5)


def _draw_leaf_icon(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    """Draw a crisp botanical leaf illustration."""
    w = x1 - x0
    h = y1 - y0
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    # Leaf body polygon
    pts = [
        (x0 + int(w * 0.12), y1 - int(h * 0.18)),
        (x0 + int(w * 0.16), y0 + int(h * 0.34)),
        (x0 + int(w * 0.48), y0 + int(h * 0.08)),
        (x1 - int(w * 0.08), y0 + int(h * 0.10)),
        (x1 - int(w * 0.12), y0 + int(h * 0.56)),
        (x0 + int(w * 0.52), y1 - int(h * 0.12)),
    ]
    draw.polygon(pts, fill=(34, 197, 94), outline=(21, 128, 61))
    # Stem & main vein
    draw.line(
        [(x0 + int(w * 0.05), y1 - int(h * 0.06)), (x1 - int(w * 0.14), y0 + int(h * 0.16))],
        fill=(20, 83, 45),
        width=9,
    )
    # Side veins
    draw.line([(cx - 40, cy + 30), (cx - 10, cy - 55)], fill=(187, 247, 208), width=5)
    draw.line([(cx + 10, cy - 10), (cx + 85, cy - 10)], fill=(187, 247, 208), width=5)
    draw.line([(cx - 10, cy + 10), (cx + 55, cy + 45)], fill=(187, 247, 208), width=5)


def _draw_chloroplast_icon(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    """Draw a biology textbook chloroplast diagram with thylakoid stacks."""
    draw.ellipse([x0 + 10, y0 + 20, x1 - 10, y1 - 20], fill=(22, 163, 74), outline=(20, 83, 45), width=8)
    draw.ellipse([x0 + 30, y0 + 40, x1 - 30, y1 - 40], fill=(134, 239, 172), outline=(21, 128, 61), width=5)
    # Grana stacks
    stack_xs = [x0 + 105, (x0 + x1) // 2, x1 - 105]
    cy = (y0 + y1) // 2
    for sx in stack_xs:
        for dy in (-44, -22, 0, 22, 44):
            draw.rounded_rectangle(
                [sx - 44, cy + dy - 8, sx + 44, cy + dy + 8],
                radius=8,
                fill=(21, 128, 61),
                outline=(20, 83, 45),
                width=2,
            )
    # Stroma lamellae connectors
    draw.line([(stack_xs[0] + 42, cy - 16), (stack_xs[1] - 42, cy + 10)], fill=(21, 128, 61), width=7)
    draw.line([(stack_xs[1] + 42, cy - 10), (stack_xs[2] - 42, cy + 16)], fill=(21, 128, 61), width=7)


def _draw_water_drop_icon(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    """Draw a water molecule / droplet illustration."""
    cx = (x0 + x1) // 2
    cy = int(y0 + (y1 - y0) * 0.62)
    r = int(min(x1 - x0, y1 - y0) * 0.34)
    # Teardrop top triangle + bottom circle
    draw.polygon([(cx, y0 + 18), (cx - r + 4, cy - 8), (cx + r - 4, cy - 8)], fill=(59, 130, 246))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(59, 130, 246), outline=(29, 78, 216), width=6)
    # Highlight crescent
    draw.ellipse([cx - r + 24, cy - 20, cx - r + 52, cy + 28], fill=(191, 219, 254))


def _draw_microscope_icon(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    """Draw a classroom microscope illustration."""
    w = x1 - x0
    h = y1 - y0
    # Base
    draw.rounded_rectangle([x0 + int(w * 0.16), y1 - 54, x1 - int(w * 0.12), y1 - 14], radius=14, fill=(51, 65, 85))
    # Pillar & Arm
    draw.rounded_rectangle([x1 - int(w * 0.36), y0 + int(h * 0.34), x1 - int(w * 0.22), y1 - 44], radius=12, fill=(71, 85, 105))
    draw.line([(x1 - int(w * 0.28), y0 + int(h * 0.38)), (x0 + int(w * 0.44), y0 + int(h * 0.26))], fill=(71, 85, 105), width=26)
    # Stage
    draw.rounded_rectangle([x0 + int(w * 0.18), y0 + int(h * 0.64), x0 + int(w * 0.72), y0 + int(h * 0.70)], radius=6, fill=(15, 23, 42))
    # Eyepiece & Optical Tube
    draw.polygon(
        [
            (x0 + int(w * 0.30), y0 + int(h * 0.10)),
            (x0 + int(w * 0.44), y0 + int(h * 0.06)),
            (x0 + int(w * 0.56), y0 + int(h * 0.52)),
            (x0 + int(w * 0.40), y0 + int(h * 0.56)),
        ],
        fill=(14, 165, 233),
        outline=(3, 105, 161),
    )
    # Focus knob
    cx, cy = x1 - int(w * 0.29), y0 + int(h * 0.52)
    draw.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], fill=(245, 158, 11), outline=(180, 83, 9), width=5)


def _draw_potted_plant_icon(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    """Draw a classroom potted plant experiment icon."""
    cx = (x0 + x1) // 2
    # Terracotta pot
    draw.polygon(
        [(cx - 72, y1 - 120), (cx + 72, y1 - 120), (cx + 54, y1 - 16), (cx - 54, y1 - 16)],
        fill=(217, 119, 6),
        outline=(146, 64, 14),
    )
    draw.rounded_rectangle([cx - 82, y1 - 146, cx + 82, y1 - 114], radius=10, fill=(234, 88, 12), outline=(154, 52, 18), width=4)
    # Stem
    draw.line([(cx, y1 - 146), (cx, y0 + 75)], fill=(21, 128, 61), width=12)
    # Leaves
    draw.ellipse([cx - 118, y0 + 82, cx - 4, y0 + 162], fill=(34, 197, 94), outline=(21, 128, 61), width=5)
    draw.ellipse([cx + 4, y0 + 52, cx + 118, y0 + 132], fill=(22, 163, 74), outline=(20, 83, 45), width=5)
    draw.ellipse([cx - 48, y0 + 16, cx + 48, y0 + 96], fill=(74, 222, 128), outline=(21, 128, 61), width=5)


def _render_demo_slide_1() -> Image.Image:
    img = Image.new("RGB", (DEMO_SLIDE_WIDTH, DEMO_SLIDE_HEIGHT), (247, 251, 246))
    draw = ImageDraw.Draw(img)
    # Subtle soft pastel classroom banner & decorative corner shapes
    draw.rounded_rectangle([54, 48, DEMO_SLIDE_WIDTH - 54, DEMO_SLIDE_HEIGHT - 48], radius=36, fill=(255, 255, 255), outline=(209, 250, 229), width=6)
    draw.rounded_rectangle([96, 86, 460, 142], radius=24, fill=(220, 252, 231))

    f_badge = _load_tc_font(28, bold=True)
    f_title = _load_tc_font(68, bold=True)
    f_sub = _load_tc_font(36, bold=False)
    f_body = _load_tc_font(32, bold=False)

    draw.text((126, 98), "國小自然科學｜五年級上學期", fill=(21, 128, 61), font=f_badge)
    draw.text((98, 192), "植物的光合作用", fill=(15, 23, 42), font=f_title)
    draw.text((98, 286), "大自然的綠色太陽能工廠", fill=(5, 150, 105), font=f_sub)

    draw.rounded_rectangle([98, 396, 1010, 880], radius=24, fill=(248, 250, 252), outline=(226, 232, 240), width=3)
    draw.text((134, 438), "• 葉片吸收陽光作為能量來源", fill=(30, 41, 59), font=f_body)
    draw.text((134, 532), "• 根部吸收水分，氣孔吸入二氧化碳", fill=(30, 41, 59), font=f_body)
    draw.text((134, 626), "• 製造養分（葡萄糖）並釋放氧氣", fill=(30, 41, 59), font=f_body)
    draw.text((134, 720), "• 課堂互動：試著拖動右側太陽與葉片動畫！", fill=(3, 105, 161), font=f_body)

    # Illustrations on right half (cleanly spaced for easy extraction!)
    _draw_sun_icon(draw, 1490, 290, 92)
    _draw_leaf_icon(draw, 1170, 480, 1750, 930)
    return img


def _render_demo_slide_2() -> Image.Image:
    img = Image.new("RGB", (DEMO_SLIDE_WIDTH, DEMO_SLIDE_HEIGHT), (244, 249, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([54, 48, DEMO_SLIDE_WIDTH - 54, DEMO_SLIDE_HEIGHT - 48], radius=36, fill=(255, 255, 255), outline=(191, 219, 254), width=6)

    f_title = _load_tc_font(60, bold=True)
    f_sub = _load_tc_font(34, bold=True)
    f_body = _load_tc_font(30, bold=False)

    draw.text((104, 96), "光合作用的原料與產物", fill=(15, 23, 42), font=f_title)
    draw.text((104, 186), "水 + 二氧化碳  →（陽光／葉綠體）→  葡萄糖 + 氧氣", fill=(29, 78, 216), font=f_sub)

    # Left card with Water Droplet
    draw.rounded_rectangle([104, 290, 620, 920], radius=24, fill=(239, 246, 255), outline=(147, 197, 253), width=3)
    draw.text((150, 326), "1. 吸收水分 (H2O)", fill=(30, 64, 175), font=f_sub)
    draw.text((150, 386), "由植物根部從土壤吸收，", fill=(51, 65, 85), font=f_body)
    draw.text((150, 434), "經由莖內導管送至葉片。", fill=(51, 65, 85), font=f_body)
    _draw_water_drop_icon(draw, 220, 520, 500, 860)

    # Right card with Chloroplast
    draw.rounded_rectangle([690, 290, 1810, 920], radius=24, fill=(240, 253, 244), outline=(134, 239, 172), width=3)
    draw.text((740, 326), "2. 葉綠體進行能量轉換", fill=(21, 128, 61), font=f_sub)
    draw.text((740, 386), "葉肉細胞中的葉綠體含有葉綠素，能捕捉太陽光能。", fill=(51, 65, 85), font=f_body)
    _draw_chloroplast_icon(draw, 870, 480, 1630, 870)
    return img


def _render_demo_slide_3() -> Image.Image:
    img = Image.new("RGB", (DEMO_SLIDE_WIDTH, DEMO_SLIDE_HEIGHT), (255, 251, 242))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([54, 48, DEMO_SLIDE_WIDTH - 54, DEMO_SLIDE_HEIGHT - 48], radius=36, fill=(255, 255, 255), outline=(253, 230, 138), width=6)

    f_title = _load_tc_font(60, bold=True)
    f_sub = _load_tc_font(34, bold=True)
    f_body = _load_tc_font(30, bold=False)

    draw.text((104, 96), "課堂觀察與澱粉檢驗實驗", fill=(15, 23, 42), font=f_title)
    draw.text((104, 184), "如何證明葉片照光後產生了養分？", fill=(180, 83, 9), font=f_sub)

    draw.rounded_rectangle([104, 286, 1020, 910], radius=24, fill=(255, 251, 235), outline=(252, 211, 77), width=3)
    draw.text((146, 336), "步驟 1：將盆栽部分葉片以鋁箔紙遮光 2 天", fill=(30, 41, 59), font=f_body)
    draw.text((146, 434), "步驟 2：摘下葉片以熱水軟化並隔水酒精脫色", fill=(30, 41, 59), font=f_body)
    draw.text((146, 532), "步驟 3：滴加碘液觀察顏色變化", fill=(30, 41, 59), font=f_body)
    draw.text((146, 650), "實驗結果：", fill=(180, 83, 9), font=f_sub)
    draw.text((146, 714), "照光區呈藍黑色（含澱粉），遮光區呈黃褐色。", fill=(30, 41, 59), font=f_body)

    _draw_microscope_icon(draw, 1080, 290, 1430, 880)
    _draw_potted_plant_icon(draw, 1460, 360, 1790, 880)
    return img


def get_demo_slide_presets() -> dict[int, dict[str, Any]]:
    """Pre-mapped 0-1000 bboxes for the built-in Photosynthesis 3-page demo PDF."""
    return {
        1: {
            "text_edits": [
                {
                    "id": "t1",
                    "bbox_1000": [165, 48, 258, 495],
                    "old_text": "植物的光合作用",
                    "new_text": "植物的光合作用",
                    "erase_only": False,
                    "font_pt": 44,
                    "bold": True,
                    "color_hex": "#0F172A",
                    "align": "left",
                },
                {
                    "id": "t2",
                    "bbox_1000": [256, 48, 326, 470],
                    "old_text": "大自然的綠色太陽能工廠",
                    "new_text": "大自然的綠色太陽能工廠",
                    "erase_only": False,
                    "font_pt": 24,
                    "bold": False,
                    "color_hex": "#059669",
                    "align": "left",
                },
                {
                    "id": "t3",
                    "bbox_1000": [395, 64, 725, 515],
                    "old_text": "• 葉片吸收陽光作為能量來源\n• 根部吸收水分，氣孔吸入二氧化碳\n• 製造養分（葡萄糖）並釋放氧氣",
                    "new_text": "• 葉片吸收陽光作為能量來源\n• 根部吸收水分，氣孔吸入二氧化碳\n• 製造養分（葡萄糖）並釋放氧氣",
                    "erase_only": False,
                    "font_pt": 21,
                    "bold": False,
                    "color_hex": "#1E293B",
                    "align": "left",
                },
            ],
            "extracted_objects": [
                {
                    "id": "obj1",
                    "label": "太陽能量圖示",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [125, 695, 415, 860],
                },
                {
                    "id": "obj2",
                    "label": "綠色葉片插圖",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [438, 605, 875, 920],
                },
            ],
        },
        2: {
            "text_edits": [
                {
                    "id": "t1",
                    "bbox_1000": [78, 48, 164, 560],
                    "old_text": "光合作用的原料與產物",
                    "new_text": "光合作用的原料與產物",
                    "erase_only": False,
                    "font_pt": 40,
                    "bold": True,
                    "color_hex": "#0F172A",
                    "align": "left",
                },
                {
                    "id": "t2",
                    "bbox_1000": [166, 48, 228, 760],
                    "old_text": "水 + 二氧化碳  →（陽光／葉綠體）→  葡萄糖 + 氧氣",
                    "new_text": "水 + 二氧化碳  →（陽光／葉綠體）→  葡萄糖 + 氧氣",
                    "erase_only": False,
                    "font_pt": 22,
                    "bold": True,
                    "color_hex": "#1D4ED8",
                    "align": "left",
                },
            ],
            "extracted_objects": [
                {
                    "id": "obj1",
                    "label": "水分子水滴圖示",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [475, 108, 808, 270],
                },
                {
                    "id": "obj2",
                    "label": "葉綠體構造插圖",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [438, 448, 818, 858],
                },
            ],
        },
        3: {
            "text_edits": [
                {
                    "id": "t1",
                    "bbox_1000": [78, 48, 164, 560],
                    "old_text": "課堂觀察與澱粉檢驗實驗",
                    "new_text": "課堂觀察與澱粉檢驗實驗",
                    "erase_only": False,
                    "font_pt": 40,
                    "bold": True,
                    "color_hex": "#0F172A",
                    "align": "left",
                },
                {
                    "id": "t2",
                    "bbox_1000": [645, 70, 745, 510],
                    "old_text": "照光區呈藍黑色（含澱粉），遮光區呈黃褐色。",
                    "new_text": "照光區呈藍黑色（含澱粉），遮光區呈黃褐色。",
                    "erase_only": False,
                    "font_pt": 20,
                    "bold": False,
                    "color_hex": "#1E293B",
                    "align": "left",
                },
            ],
            "extracted_objects": [
                {
                    "id": "obj1",
                    "label": "實驗顯微鏡插圖",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [262, 558, 825, 750],
                },
                {
                    "id": "obj2",
                    "label": "盆栽植物插圖",
                    "selected": True,
                    "is_full_canvas_layer": False,
                    "bbox_1000": [325, 756, 825, 938],
                },
            ],
        },
    }


def create_demo_photosynthesis_pdf(pdf_path: str | Path) -> Path:
    """Create the built-in 3-page 16:9 Photosynthesis teaching PDF safely on Windows Unicode paths."""
    p = ensure_parent(pdf_path)
    slides = [_render_demo_slide_1(), _render_demo_slide_2(), _render_demo_slide_3()]

    doc = fitz.open()
    try:
        # 16:9 slide in points: 960 x 540 pt (13.333 x 7.5 in)
        page_w_pt, page_h_pt = 960.0, 540.0
        for slide_img in slides:
            buf = io.BytesIO()
            slide_img.save(buf, format="PNG")
            page = doc.new_page(width=page_w_pt, height=page_h_pt)
            page.insert_image(fitz.Rect(0, 0, page_w_pt, page_h_pt), stream=buf.getvalue())
        pdf_bytes = doc.tobytes(deflate=True)
    finally:
        doc.close()

    p.write_bytes(pdf_bytes)
    return p


def _add_subtle_scan_paper_grain(img: Image.Image) -> Image.Image:
    """Add authentic warm paper tint & subtle scanner grain so demo A4 PDF looks truly scanned."""
    arr = np.array(img.convert("RGB"), dtype=np.float32)
    rng = np.random.default_rng(2026)
    grain = rng.normal(0.0, 2.4, size=(arr.shape[0], arr.shape[1], 1)).astype(np.float32)
    arr = np.clip(arr + grain, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def create_demo_a4_scanned_exam_pdf(pdf_path: str | Path) -> Path:
    """Create a realistic 2-page A4 Portrait scanned exam PDF (8.27 x 11.69 in) with
    標楷體 (DFKai-SB) title & questions, 微軟正黑體 colored notices, and a 3x4 ruled table!"""
    p = ensure_parent(pdf_path)
    w, h = 1654, 2339  # 200 DPI A4 Portrait

    # Page 1: Scanned Exam Sheet with 標楷體 + 微軟正黑體 + Ruled Table
    p1 = Image.new("RGB", (w, h), (251, 250, 246))
    d1 = ImageDraw.Draw(p1)

    f_kai_title = _load_tc_font(56, font_family="DFKai-SB")
    f_kai_body = _load_tc_font(36, font_family="DFKai-SB")
    f_msjh_notice = _load_tc_font(32, bold=True, font_family="Microsoft JhengHei")
    f_kai_tbl = _load_tc_font(32, font_family="DFKai-SB")

    # Header title (標楷體) + colored notice (微軟正黑體) — ideal for testing auto-split & auto font detection!
    d1.text((270, 120), "陽光國民小學五年級自然科學評量", fill=(18, 22, 28), font=f_kai_title)
    d1.text((310, 205), "【注意事項】請用黑色或藍色原子筆作答，考試時間 40 分鐘", fill=(185, 28, 28), font=f_msjh_notice)
    d1.line([(130, 275), (w - 130, 275)], fill=(51, 65, 85), width=4)
    d1.text((140, 305), "班級：五年 ___ 班   座號：___   姓名：__________   分數：______", fill=(20, 24, 30), font=f_kai_body)

    # Section 1: Numbered Questions in 標楷體
    d1.text((140, 415), "一、是非題（每題 10 分，共 30 分）", fill=(15, 23, 42), font=_load_tc_font(40, font_family="DFKai-SB"))
    d1.text((160, 495), "(   ) 1. 植物進行光合作用時，主要需要陽光、水分與二氧化碳。", fill=(22, 26, 32), font=f_kai_body)
    d1.text((160, 575), "(   ) 2. 葉片上的氣孔只負責排出水分，無法讓氣體進出。", fill=(22, 26, 32), font=f_kai_body)
    d1.text((160, 655), "(   ) 3. 滴加碘液檢驗照光葉片時，含有澱粉的部位會呈現藍黑色。", fill=(22, 26, 32), font=f_kai_body)

    # Section 2: Ruled 4x3 Comparison Table (for testing Scanned PDF -> Word Table reconstruction!)
    d1.text((140, 790), "二、光合作用原料與產物整理表（請填入正確名稱）", fill=(15, 23, 42), font=_load_tc_font(40, font_family="DFKai-SB"))
    tx1, ty1, tx2, ty2 = 140, 875, w - 140, 1315
    col_xs = [tx1, tx1 + 360, tx1 + 880, tx2]
    row_ys = [ty1, ty1 + 110, ty1 + 220, ty1 + 330, ty2]
    for rx in col_xs:
        d1.line([(rx, ty1), (rx, ty2)], fill=(30, 41, 59), width=4)
    for ry in row_ys:
        d1.line([(tx1, ry), (tx2, ry)], fill=(30, 41, 59), width=4)

    tbl_content = [
        ["項目分類", "主要物質名稱", "進出部位"],
        ["吸收原料", "水分與二氧化碳", "根部與氣孔"],
        ["能量來源", "太陽光能", "葉綠體"],
        ["產生產物", "葡萄糖與氧氣", "韌皮部與氣孔"],
    ]
    for r_i, row in enumerate(tbl_content):
        for c_i, cell_txt in enumerate(row):
            d1.text((col_xs[c_i] + 24, row_ys[r_i] + 34), cell_txt, fill=(18, 22, 28), font=f_kai_tbl)

    d1.text((140, 1410), "三、簡答題：請簡述為什麼森林被稱為「地球之肺」？", fill=(15, 23, 42), font=_load_tc_font(40, font_family="DFKai-SB"))
    d1.text((160, 1500), "答：_________________________________________________________", fill=(45, 55, 72), font=f_kai_body)
    d1.text((160, 1595), "    _________________________________________________________", fill=(45, 55, 72), font=f_kai_body)

    # Bottom footer note (ideal for testing delete-to-blank!)
    d1.text((140, 2160), "（試卷編號：115-NAT-05-A 僅供校內評量使用，請勿外流）", fill=(100, 116, 139), font=_load_tc_font(28, font_family="Microsoft JhengHei"))

    p1_scanned = _add_subtle_scan_paper_grain(p1)

    doc = fitz.open()
    try:
        # Exact A4 Portrait in points: 595.28 x 841.89 pt (8.27 x 11.69 in)
        page = doc.new_page(width=595.28, height=841.89)
        buf = io.BytesIO()
        p1_scanned.save(buf, format="PNG")
        page.insert_image(fitz.Rect(0, 0, 595.28, 841.89), stream=buf.getvalue())
        pdf_bytes = doc.tobytes(deflate=True)
    finally:
        doc.close()

    p.write_bytes(pdf_bytes)
    return p
