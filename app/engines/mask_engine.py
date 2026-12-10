"""Hard binary mask generation, annotated guide drawing, and local fallback inpainting."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.engines.image_io import read_image_cv2, read_image_pil, save_image_cv2, save_image_pil
from app.models import ExtractedObject, TextEdit


def bbox_1000_to_px(
    bbox_1000: Sequence[int | float],
    width: int,
    height: int,
    padding_px: int = 0,
) -> tuple[int, int, int, int]:
    """Convert normalized [ymin, xmin, ymax, xmax] (0..1000) to pixel (x1, y1, x2, y2)."""
    ymin, xmin, ymax, xmax = [float(v) for v in bbox_1000]
    x1 = int(round((xmin / 1000.0) * width)) - padding_px
    y1 = int(round((ymin / 1000.0) * height)) - padding_px
    x2 = int(round((xmax / 1000.0) * width)) + padding_px
    y2 = int(round((ymax / 1000.0) * height)) + padding_px

    x1 = max(0, min(width - 1, x1))
    y1 = max(0, min(height - 1, y1))
    x2 = max(x1 + 1, min(width, x2))
    y2 = max(y1 + 1, min(height, y2))
    return (x1, y1, x2, y2)


def px_to_bbox_1000(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    width: int,
    height: int,
) -> list[int]:
    """Convert pixel (x1, y1, x2, y2) to normalized [ymin, xmin, ymax, xmax] (0..1000)."""
    ymin = int(round(max(0.0, min(1000.0, (y1 / max(height, 1)) * 1000.0))))
    xmin = int(round(max(0.0, min(1000.0, (x1 / max(width, 1)) * 1000.0))))
    ymax = int(round(max(0.0, min(1000.0, (y2 / max(height, 1)) * 1000.0))))
    xmax = int(round(max(0.0, min(1000.0, (x2 / max(width, 1)) * 1000.0))))
    if ymax <= ymin:
        ymax = min(1000, ymin + 1)
    if xmax <= xmin:
        xmax = min(1000, xmin + 1)
    return [ymin, xmin, ymax, xmax]


def generate_hard_mask(
    width: int,
    height: int,
    bboxes_1000: Iterable[Sequence[int | float]],
    out_path: str | Path,
    padding_px: int = 6,
) -> Path:
    """Create a lossless binary hard mask PNG matching exact slide pixel dimensions.

    - Erase/Inpaint regions: pure white (255)
    - Preserve regions: pure black (0)
    Strictly contains ONLY pixel values {0, 255} (no anti-aliased gray edges).
    """
    mask = np.zeros((height, width), dtype=np.uint8)
    for bbox in bboxes_1000:
        x1, y1, x2, y2 = bbox_1000_to_px(bbox, width, height, padding_px=padding_px)
        mask[y1:y2, x1:x2] = 255

    img = Image.fromarray(mask, mode="L")
    return save_image_pil(img, out_path, fmt="PNG")


def _load_label_font(size: int = 34) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for fp in (r"C:\Windows\Fonts\msjhbd.ttc", r"C:\Windows\Fonts\msjh.ttc"):
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def generate_annotated_guide(
    slide_img_path: str | Path,
    text_edits: Sequence[TextEdit],
    extracted_objects: Sequence[ExtractedObject],
    out_path: str | Path,
) -> Path:
    """Render a clean annotated guide image for Zero-API Gemini web collaboration.

    Uses crisp hollow borders (zero interior tint) and compact corner number badges placed
    WITHOUT obscuring adjacent table cells above/below the target region!
    """
    base = read_image_pil(slide_img_path, mode="RGBA")
    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _load_label_font(max(18, int(w * 0.011)))

    def _draw_compact_tag(x1: int, y1: int, x2: int, y2: int, text: str, bg_rgba: tuple[int, int, int, int]) -> None:
        tb = draw.textbbox((0, 0), text, font=font)
        tw = (tb[2] - tb[0]) + 14
        th = (tb[3] - tb[1]) + 8
        # Prefer placing compact tag slightly outside the right edge of the box (never covering the cell above!),
        # falling back to left edge or bottom-right outer corner if near page border.
        if x2 + tw + 6 < w:
            tx, ty = x2 + 4, max(2, y1)
        elif x1 - tw - 6 > 0:
            tx, ty = x1 - tw - 4, max(2, y1)
        else:
            tx, ty = max(2, x2 - tw), min(h - th - 2, y2 + 3)
        draw.rounded_rectangle([tx, ty, tx + tw, ty + th], radius=6, fill=bg_rgba)
        draw.text((tx + 7, ty + 3), text, fill=(255, 255, 255, 255), font=font)

    # Color-coded hollow boxes for text edits (zero interior fill so Gemini sees 100% of original text!)
    for te in text_edits:
        x1, y1, x2, y2 = bbox_1000_to_px(te.bbox_1000, w, h)
        mode = getattr(te, "edit_mode", "erase_only" if te.erase_only else "overlay")
        if mode == "gemini_render":
            line_c, tag_bg = (124, 58, 237, 255), (124, 58, 237, 235)
            tag = f"{te.id.upper()}"
        elif mode == "erase_only" or te.erase_only:
            line_c, tag_bg = (220, 38, 38, 255), (220, 38, 38, 235)
            tag = f"{te.id.upper()}"
        else:
            line_c, tag_bg = (37, 99, 235, 255), (37, 99, 235, 235)
            tag = f"{te.id.upper()}"
        draw.rectangle([x1, y1, x2, y2], outline=line_c, width=4)
        _draw_compact_tag(x1, y1, x2, y2, tag, tag_bg)

    # Emerald hollow boxes for selected objects
    for obj in extracted_objects:
        if not obj.selected:
            continue
        x1, y1, x2, y2 = bbox_1000_to_px(obj.bbox_1000, w, h)
        draw.rectangle([x1, y1, x2, y2], outline=(5, 150, 105, 255), width=5)
        _draw_compact_tag(x1, y1, x2, y2, f"{obj.id.upper()} {obj.label}", (5, 150, 105, 235))

    composed = Image.alpha_composite(base, overlay).convert("RGB")
    return save_image_pil(composed, out_path, fmt="PNG")


def local_inpaint_clean_bg(
    slide_img_path: str | Path,
    mask_path: str | Path,
    out_path: str | Path,
) -> Path:
    """Fast local clean-background synthesis using border-color fill + OpenCV Telea inpainting.

    Useful as a zero-API preview/simulation helper when teachers test layer movement offline.
    """
    bgr = read_image_cv2(slide_img_path, cv2.IMREAD_COLOR)
    mask = read_image_cv2(mask_path, cv2.IMREAD_GRAYSCALE)
    if mask.shape[:2] != bgr.shape[:2]:
        mask = cv2.resize(mask, (bgr.shape[1], bgr.shape[0]), interpolation=cv2.INTER_NEAREST)

    binary = (mask > 127).astype(np.uint8) * 255
    if int(binary.max()) == 0:
        return save_image_cv2(bgr, out_path, ext=".png")

    # For large clean regions on presentation slides (typically flat card backgrounds),
    # sample the immediate surrounding ring median color for crisp artifact-free fill,
    # then blend softly with Telea inpainting.
    result = bgr.copy()
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    for lbl in range(1, num_labels):
        comp = (labels == lbl).astype(np.uint8) * 255
        dilated = cv2.dilate(comp, np.ones((19, 19), np.uint8), iterations=1)
        ring = cv2.bitwise_and(dilated, cv2.bitwise_not(comp))
        ring_pixels = bgr[ring > 0]
        if ring_pixels.size > 0:
            # Check if ring is relatively uniform (typical slide card/canvas background)
            std_val = float(np.std(ring_pixels))
            if std_val < 22.0:
                med_color = np.median(ring_pixels, axis=0).astype(np.uint8)
                result[comp > 0] = med_color
                binary[comp > 0] = 0

    if int(binary.max()) > 0:
        # Downscale for faster & cleaner large-region Telea if high-res, then splice back
        h, w = result.shape[:2]
        scale = 0.5 if w > 1600 else 1.0
        if scale < 1.0:
            small_img = cv2.resize(result, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            small_mask = cv2.resize(binary, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_NEAREST)
            inpainted_small = cv2.inpaint(small_img, small_mask, 7, cv2.INPAINT_TELEA)
            inpainted = cv2.resize(inpainted_small, (w, h), interpolation=cv2.INTER_LINEAR)
            result[binary > 0] = inpainted[binary > 0]
        else:
            result = cv2.inpaint(result, binary, 7, cv2.INPAINT_TELEA)

    return save_image_cv2(result, out_path, ext=".png")
