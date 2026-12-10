"""Merged image compositor & seamless scanned-document PDF export engine.

Supports:
- Exact font rendering in 微軟正黑體 (Microsoft JhengHei) and 標楷體 (DFKai-SB / kaiu.ttf)
- Paper-grain-aware background erasing so deleted/edited areas match original scanned paper
- Optional optical scan-blend mode (slight ink soften + multiply blend onto paper texture)
- Multi-page PDF export preserving exact physical page dimensions (A4 Portrait, A4 Landscape, 16:9)
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    import pymupdf as fitz
except ImportError:
    import fitz  # type: ignore

from app.engines.image_io import ensure_parent, read_image_pil
from app.engines.mask_engine import bbox_1000_to_px
from app.models import ProjectState, SlideData


def load_font_for_family(
    font_family: str,
    size_px: int,
    bold: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load exact Windows TrueType font for Microsoft JhengHei or DFKai-SB."""
    px = max(10, int(round(size_px)))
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
            r"C:\Windows\Fonts\kaiu.ttf",
        ]
    else:
        candidates = [
            r"C:\Windows\Fonts\msjh.ttc",
            r"C:\Windows\Fonts\msjhbd.ttc",
            r"C:\Windows\Fonts\kaiu.ttf",
        ]

    for fp in candidates:
        p = Path(fp)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=px)
            except Exception:
                continue
    return ImageFont.load_default()


def _parse_rgb_tuple(hex_str: str) -> tuple[int, int, int]:
    cleaned = (hex_str or "#0F172A").strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(c * 2 for c in cleaned)
    if len(cleaned) != 6:
        return (15, 23, 42)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (15, 23, 42)


def _shrink_inside_table_lines(
    gray: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
) -> tuple[int, int, int, int]:
    """Detect continuous dark horizontal/vertical table border lines near the edges of (x1, y1, x2, y2)
    and shrink the erase rectangle slightly inside them so table borders are NEVER eaten!"""
    h, w = gray.shape[:2]
    bw, bh = x2 - x1, y2 - y1
    if bw < 16 or bh < 12:
        return x1, y1, x2, y2

    # Check outer 14% top/bottom strips for continuous horizontal dark lines (spanning >78% of box width)
    band_y = max(4, min(14, bh // 4))
    new_y1, new_y2 = y1, y2
    for row in range(y1, min(y2 - 2, y1 + band_y)):
        if float(np.mean(gray[row, x1:x2] < 130)) >= 0.78:
            new_y1 = max(new_y1, row + 2)
    for row in range(y2 - 1, max(new_y1 + 2, y2 - band_y), -1):
        if float(np.mean(gray[row, x1:x2] < 130)) >= 0.78:
            new_y2 = min(new_y2, row - 1)

    # Check outer 14% left/right strips for continuous vertical dark lines (spanning >78% of box height)
    band_x = max(4, min(14, bw // 4))
    new_x1, new_x2 = x1, x2
    for col in range(x1, min(x2 - 2, x1 + band_x)):
        if float(np.mean(gray[new_y1:new_y2, col] < 130)) >= 0.78:
            new_x1 = max(new_x1, col + 2)
    for col in range(x2 - 1, max(new_x1 + 2, x2 - band_x), -1):
        if float(np.mean(gray[new_y1:new_y2, col] < 130)) >= 0.78:
            new_x2 = min(new_x2, col - 1)

    if new_x2 <= new_x1 + 4 or new_y2 <= new_y1 + 4:
        return x1, y1, x2, y2
    return new_x1, new_y1, new_x2, new_y2


def _erase_regions_with_paper_grain(
    base_rgb: Image.Image,
    bboxes_1000: Sequence[Sequence[int]],
    preserve_grain: bool = True,
) -> Image.Image:
    """Seamlessly erase marked regions while preserving local paper color, scan grain, AND table borders!"""
    if not bboxes_1000:
        return base_rgb.copy()

    arr = np.array(base_rgb.convert("RGB"), dtype=np.uint8)
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    h, w = arr.shape[:2]
    rng = np.random.default_rng(42)

    complex_mask = np.zeros((h, w), dtype=np.uint8)
    for bbox in bboxes_1000:
        # Never pad outside the user's drawn box (padding_px=0), AND shrink inside any detected table lines!
        raw_x1, raw_y1, raw_x2, raw_y2 = bbox_1000_to_px(bbox, w, h, padding_px=0)
        x1, y1, x2, y2 = _shrink_inside_table_lines(gray, raw_x1, raw_y1, raw_x2, raw_y2)

        rx1, ry1 = max(0, x1 - 12), max(0, y1 - 12)
        rx2, ry2 = min(w, x2 + 12), min(h, y2 + 12)

        ring_mask = np.ones((ry2 - ry1, rx2 - rx1), dtype=bool)
        ring_mask[(y1 - ry1) : (y2 - ry1), (x1 - rx1) : (x2 - rx1)] = False
        ring_px = arr[ry1:ry2, rx1:rx2][ring_mask]

        if ring_px.size > 0:
            # Exclude dark ink/border pixels in the ring by taking the brightest 60% paper pixels on light pages
            luma = np.mean(ring_px, axis=1)
            med_luma = float(np.median(luma))
            if med_luma > 150.0:
                paper_px = ring_px[luma >= np.percentile(luma, 40)]
            else:
                paper_px = ring_px

            std_val = float(np.std(paper_px)) if paper_px.size else 99.0
            if std_val < 26.0 and paper_px.size > 0:
                med_col = np.median(paper_px, axis=0).astype(np.float32)
                patch = np.tile(med_col.reshape(1, 1, 3), (y2 - y1, x2 - x1, 1))
                if preserve_grain and std_val > 1.2:
                    noise_std = min(std_val * 0.65, 6.5)
                    grain = rng.normal(0.0, noise_std, size=(y2 - y1, x2 - x1, 1)).astype(np.float32)
                    patch = patch + grain
                arr[y1:y2, x1:x2] = np.clip(np.round(patch), 0, 255).astype(np.uint8)
                continue

        complex_mask[y1:y2, x1:x2] = 255

    if int(complex_mask.max()) > 0:
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        scale = 0.5 if w > 1600 else 1.0
        if scale < 1.0:
            small_bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            small_m = cv2.resize(complex_mask, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_NEAREST)
            inp_s = cv2.inpaint(small_bgr, small_m, 7, cv2.INPAINT_TELEA)
            inp = cv2.resize(inp_s, (w, h), interpolation=cv2.INTER_LINEAR)
            bgr[complex_mask > 0] = inp[complex_mask > 0]
        else:
            bgr = cv2.inpaint(bgr, complex_mask, 7, cv2.INPAINT_TELEA)
        arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    return Image.fromarray(arr, mode="RGB")


def _wrap_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width_px: int,
) -> list[str]:
    """Word/character wrap Traditional Chinese & English lines to fit within max_width_px."""
    out: list[str] = []
    limit = max(24, max_width_px)
    for para in text.split("\n"):
        if not para:
            out.append("")
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            box = draw.textbbox((0, 0), cand, font=font)
            if (box[2] - box[0]) <= limit or not cur:
                cur = cand
            else:
                out.append(cur)
                cur = ch
        if cur:
            out.append(cur)
    return out


def _resolve(base_dir: Path, rel_or_abs: str | None) -> Path | None:
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    if p.is_absolute():
        return p if p.exists() else None
    c = base_dir / p
    return c if c.exists() else None


def compose_slide_image(
    slide: SlideData,
    base_dir: str | Path,
    scan_blend: bool = False,
) -> Image.Image:
    """Compose a complete flattened high-res image for a slide/page:
    clean/inpainted background + extracted transparent objects + formatted text (微軟正黑體 / 標楷體).
    When `scan_blend=True`, applies optical ink softening + multiply blend onto paper texture
    so edited text blends seamlessly like an original scanned document!
    """
    root = Path(base_dir)
    bg_path = _resolve(root, slide.clean_bg_img)
    orig_path = _resolve(root, slide.original_img)

    if bg_path is not None:
        base = read_image_pil(bg_path, mode="RGB")
    elif orig_path is not None:
        orig = read_image_pil(orig_path, mode="RGB")
        # Erase regions that were modified, marked erase_only, or extracted as ready objects
        erase_boxes: list[list[int]] = []
        for te in slide.text_edits:
            if te.erase_only or (te.new_text or "").strip() != (te.old_text or "").strip():
                erase_boxes.append(te.bbox_1000)
        for obj in slide.extracted_objects:
            if obj.selected and obj.alpha_png:
                erase_boxes.append(obj.bbox_1000)
        base = _erase_regions_with_paper_grain(orig, erase_boxes, preserve_grain=scan_blend)
    else:
        base = Image.new("RGB", (slide.width_px or 1920, slide.height_px or 1080), (255, 255, 255))

    w, h = base.size
    canvas = base.convert("RGBA")

    # Layer 1: Extracted transparent PNG objects
    for obj in slide.extracted_objects:
        if not obj.selected or not obj.alpha_png:
            continue
        obj_p = _resolve(root, obj.alpha_png)
        if obj_p is None:
            continue
        x1, y1, x2, y2 = bbox_1000_to_px(obj.bbox_1000, w, h)
        obj_img = read_image_pil(obj_p, mode="RGBA").resize(
            (max(1, x2 - x1), max(1, y2 - y1)),
            Image.Resampling.LANCZOS,
        )
        canvas.alpha_composite(obj_img, (x1, y1))

    # Layer 2: Text Edits (in 微軟正黑體 or 標楷體)
    page_h_pt = max(100.0, float(slide.height_in or 7.5) * 72.0)
    px_per_pt = h / page_h_pt

    text_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(text_layer)
    base_gray: np.ndarray | None = None

    for te in slide.text_edits:
        if te.erase_only or te.edit_mode == "erase_only":
            continue
        # If Gemini already seamlessly rendered this text onto clean_bg_img, do NOT double-draw over it!
        if te.edit_mode == "gemini_render" and bg_path is not None:
            continue
        txt = (te.new_text or "").strip()
        if not txt:
            continue
        # If no clean_bg and text wasn't modified from old_text, avoid double-drawing over original pixels
        if bg_path is None and txt == (te.old_text or "").strip():
            continue

        x1, y1, x2, y2 = bbox_1000_to_px(te.bbox_1000, w, h)
        # Shrink slightly inside any detected table borders so new text never collides with cell lines
        if base_gray is None:  # computed once per page, only if some text is actually drawn
            base_gray = cv2.cvtColor(np.array(base, dtype=np.uint8), cv2.COLOR_RGB2GRAY)
        x1, y1, x2, y2 = _shrink_inside_table_lines(base_gray, x1, y1, x2, y2)
        box_w = max(20, x2 - x1)
        box_h = max(14, y2 - y1)

        font_px = max(12, int(round(max(8, int(te.font_pt)) * px_per_pt)))
        # Auto-fit single-line text cleanly inside box width & height so it doesn't awkwardly wrap 1 orphan char!
        if "\n" not in txt:
            while font_px > 12:
                f_try = load_font_for_family(te.font_family, font_px, bold=bool(te.bold))
                tb_try = draw.textbbox((0, 0), txt, font=f_try)
                if (tb_try[2] - tb_try[0]) <= box_w and (tb_try[3] - tb_try[1]) <= box_h * 0.96:
                    break
                font_px = max(12, int(font_px * 0.92))

        font = load_font_for_family(te.font_family, font_px, bold=bool(te.bold))
        lines = _wrap_text_lines(draw, txt, font, box_w)

        r, g, b = _parse_rgb_tuple(te.color_hex)
        is_kai_bold = bool(te.bold) and ("kai" in (te.font_family or "").lower())
        stroke_w = max(1, int(round(font_px * 0.028))) if is_kai_bold else 0

        line_step = int(round(font_px * 1.22))
        total_h = len(lines) * line_step
        # Vertically center nicely when text is shorter than the box (great for table cells!)
        cur_y = y1 + max(0, (box_h - total_h) // 2) if len(lines) == 1 and total_h < box_h else y1
        for line in lines:
            if line:
                tb = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_w)
                tw = tb[2] - tb[0]
                if te.align == "center":
                    tx = x1 + max(0, (box_w - tw) // 2)
                elif te.align == "right":
                    tx = max(x1, x2 - tw)
                else:
                    tx = x1
                draw.text(
                    (tx, cur_y),
                    line,
                    fill=(r, g, b, 245 if scan_blend else 255),
                    font=font,
                    stroke_width=stroke_w,
                    stroke_fill=(r, g, b, 245 if scan_blend else 255) if stroke_w else None,
                )
            cur_y += line_step

    if scan_blend:
        # Subtle optical scan softness + multiply blend onto paper texture for authentic scanned feel!
        soft_text = text_layer.filter(ImageFilter.GaussianBlur(radius=0.45))
        base_arr = np.array(canvas.convert("RGB"), dtype=np.float32) / 255.0
        txt_arr = np.array(soft_text, dtype=np.float32) / 255.0
        alpha_t = txt_arr[:, :, 3:4]
        rgb_t = txt_arr[:, :, :3]
        # Multiply blend ink onto underlying paper texture (preserves paper grain through ink!)
        multiplied = base_arr * (1.0 - alpha_t * (1.0 - rgb_t))
        blended_u8 = np.clip(np.round(multiplied * 255.0), 0, 255).astype(np.uint8)
        return Image.fromarray(blended_u8, mode="RGB")

    return Image.alpha_composite(canvas, text_layer).convert("RGB")


def build_merged_pdf(
    project: ProjectState,
    base_dir: str | Path,
    out_pdf_path: str | Path,
    scan_blend: bool = True,
) -> Path:
    """Export all modified pages back into a print-ready PDF matching exact physical page sizes."""
    out_p = ensure_parent(out_pdf_path)
    doc = fitz.open()
    try:
        for slide in project.slides:
            w_pt = float(slide.width_in or (project.slide_size_inches[0] if project.slide_size_inches else 13.333)) * 72.0
            h_pt = float(slide.height_in or (project.slide_size_inches[1] if len(project.slide_size_inches) > 1 else 7.5)) * 72.0
            composed = compose_slide_image(slide, base_dir, scan_blend=scan_blend)
            buf = io.BytesIO()
            composed.save(buf, format="PNG", optimize=True)

            page = doc.new_page(width=w_pt, height=h_pt)
            page.insert_image(fitz.Rect(0, 0, w_pt, h_pt), stream=buf.getvalue())
        pdf_bytes = doc.tobytes(deflate=True)
    finally:
        doc.close()

    out_p.write_bytes(pdf_bytes)
    return out_p


def build_merged_images_zip(
    project: ProjectState,
    base_dir: str | Path,
    out_zip_path: str | Path,
    scan_blend: bool = False,
) -> Path:
    """Export all pages as merged high-resolution PNG images inside a ZIP archive."""
    out_p = ensure_parent(out_zip_path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for slide in project.slides:
            composed = compose_slide_image(slide, base_dir, scan_blend=scan_blend)
            img_buf = io.BytesIO()
            composed.save(img_buf, format="PNG")
            zf.writestr(f"第{slide.page:02d}頁_合併輸出.png", img_buf.getvalue())
    out_p.write_bytes(buf.getvalue())
    return out_p
