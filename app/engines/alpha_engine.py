"""True-transparency inspection, fake-transparency (white/checkerboard) rescue, and tight bbox cropping."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from PIL import Image

from app.engines.image_io import read_image_pil, save_image_pil
from app.engines.mask_engine import px_to_bbox_1000


def _collect_border_pixels(rgb: np.ndarray, strip: int = 6) -> np.ndarray:
    """Collect RGB pixels along the four edges of the image."""
    h, w = rgb.shape[:2]
    s = max(1, min(strip, h // 4, w // 4))
    top = rgb[:s, :, :].reshape(-1, 3)
    bottom = rgb[h - s :, :, :].reshape(-1, 3)
    left = rgb[:, :s, :].reshape(-1, 3)
    right = rgb[:, w - s :, :].reshape(-1, 3)
    return np.concatenate([top, bottom, left, right], axis=0)


def _detect_checkerboard_palette(border_rgb: np.ndarray) -> tuple[bool, list[np.ndarray]]:
    """Detect whether border pixels represent a neutral-gray fake transparency checkerboard.

    Common fake checkerboards from AI image tools / screenshots use two neutral (low-chroma)
    shades such as (255,255,255) & (204,204,204) or (240,240,240) & (192,192,192) or dark gray pairs.
    """
    if border_rgb.shape[0] < 32:
        return False, []

    # Check saturation/chroma: max(R,G,B) - min(R,G,B)
    chroma = np.max(border_rgb, axis=1) - np.min(border_rgb, axis=1)
    neutral_mask = chroma <= 22
    neutral_ratio = float(np.mean(neutral_mask))
    if neutral_ratio < 0.70:
        return False, []

    neutral_pixels = border_rgb[neutral_mask].astype(np.float32)
    luma = np.mean(neutral_pixels, axis=1)

    # Split around midpoint of 10th and 90th percentiles so >50% of one shade never collapses the split
    p10 = float(np.percentile(luma, 10))
    p90 = float(np.percentile(luma, 90))
    if (p90 - p10) < 15.0:
        return False, []

    split_val = 0.5 * (p10 + p90)
    low = neutral_pixels[luma <= split_val]
    high = neutral_pixels[luma > split_val]
    if low.shape[0] < 10 or high.shape[0] < 10:
        return False, []

    c1 = np.median(low, axis=0)
    c2 = np.median(high, axis=0)
    diff = float(np.linalg.norm(c2 - c1))
    # Checkerboard squares typically differ by 20..120 in Euclidean RGB distance
    if diff < 18.0:
        return False, []

    # Verify both clusters account for significant portions of border pixels (>= 18% each)
    d1 = np.linalg.norm(neutral_pixels - c1, axis=1)
    d2 = np.linalg.norm(neutral_pixels - c2, axis=1)
    near_c1 = float(np.mean(d1 <= 24.0))
    near_c2 = float(np.mean(d2 <= 24.0))
    if near_c1 >= 0.18 and near_c2 >= 0.18 and (near_c1 + near_c2) >= 0.72:
        return True, [c1.astype(np.float32), c2.astype(np.float32)]

    return False, []


def _flood_fill_background_mask(
    rgb: np.ndarray,
    bg_colors: list[np.ndarray],
    tolerance: float = 34.0,
) -> np.ndarray:
    """Return boolean mask (H, W) of edge-connected pixels matching any background palette color."""
    h, w = rgb.shape[:2]
    rgb_f = rgb.astype(np.float32)

    # Pixel is a candidate background pixel if close to ANY sampled bg_color
    candidate = np.zeros((h, w), dtype=bool)
    for col in bg_colors:
        dist = np.linalg.norm(rgb_f - col.reshape(1, 1, 3), axis=2)
        candidate |= dist <= tolerance

    # Also handle anti-aliased transition pixels between two checkerboard colors
    if len(bg_colors) == 2:
        mid = 0.5 * (bg_colors[0] + bg_colors[1])
        dist_mid = np.linalg.norm(rgb_f - mid.reshape(1, 1, 3), axis=2)
        chroma = np.max(rgb, axis=2) - np.min(rgb, axis=2)
        candidate |= (dist_mid <= tolerance * 0.9) & (chroma <= 22)

    # Fast OpenCV connectedComponents on candidate mask, keeping components touching any border
    cand_u8 = candidate.astype(np.uint8)
    num_labels, labels = cv2.connectedComponents(cand_u8, connectivity=4)
    if num_labels <= 1:
        return np.zeros((h, w), dtype=bool)

    border_labels = set()
    border_labels.update(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[h - 1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, w - 1]).tolist())
    border_labels.discard(0)

    if not border_labels:
        return np.zeros((h, w), dtype=bool)

    bg_mask = np.isin(labels, list(border_labels))

    # For checkerboard backgrounds, also remove small enclosed checkerboard holes inside
    # the silhouette (e.g., loops inside handles/leaves) if an interior neutral component
    # strictly alternates between the two checkerboard shades.
    if len(bg_colors) == 2:
        for lbl in range(1, num_labels):
            if lbl in border_labels:
                continue
            comp = labels == lbl
            area = int(np.sum(comp))
            if area < 64:
                continue
            comp_px = rgb_f[comp]
            d1 = np.linalg.norm(comp_px - bg_colors[0], axis=1)
            d2 = np.linalg.norm(comp_px - bg_colors[1], axis=1)
            if float(np.mean(d1 <= tolerance)) > 0.25 and float(np.mean(d2 <= tolerance)) > 0.25:
                bg_mask |= comp

    return bg_mask


def inspect_and_rescue_alpha(img: Image.Image) -> tuple[Image.Image, str]:
    """Inspect alpha channel and rescue fake-transparent (white/solid/checkerboard) backgrounds.

    Returns:
        (rgba_image, status) where status is one of:
        - "true_alpha"
        - "rescued_checkerboard"
        - "rescued_white"
        - "rescued_solid_bg"
    """
    rgba = img.convert("RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    alpha = arr[:, :, 3]

    # Check if image already has genuine transparency along its borders and non-empty foreground
    border_alpha = np.concatenate(
        [
            alpha[0, :],
            alpha[h - 1, :],
            alpha[:, 0],
            alpha[:, w - 1],
        ]
    )
    transparent_border_ratio = float(np.mean(border_alpha < 25))
    opaque_ratio = float(np.mean(alpha > 200))
    if transparent_border_ratio >= 0.15 and opaque_ratio > 0.002:
        return rgba, "true_alpha"

    rgb = arr[:, :, :3]
    border_rgb = _collect_border_pixels(rgb, strip=6)

    is_checker, checker_colors = _detect_checkerboard_palette(border_rgb)
    if is_checker:
        bg_mask = _flood_fill_background_mask(rgb, checker_colors, tolerance=36.0)
        status = "rescued_checkerboard"
    else:
        # Unimodal or dominant edge color sampling (handles pure white, off-white, or colored slide bg)
        median_color = np.median(border_rgb, axis=0).astype(np.float32)
        bg_colors = [median_color]
        # Also include corners in case of subtle gradient border
        corners = np.array(
            [
                rgb[0, 0],
                rgb[0, w - 1],
                rgb[h - 1, 0],
                rgb[h - 1, w - 1],
            ],
            dtype=np.float32,
        )
        for c in corners:
            if float(np.linalg.norm(c - median_color)) > 12.0 and float(np.linalg.norm(c - median_color)) < 60.0:
                bg_colors.append(c)

        bg_mask = _flood_fill_background_mask(rgb, bg_colors, tolerance=34.0)
        is_white = bool(np.all(median_color >= 232.0))
        status = "rescued_white" if is_white else "rescued_solid_bg"

    # Build crisp alpha matte with slight 1px anti-aliased edge smoothing
    fg_mask = (~bg_mask).astype(np.uint8) * 255
    # Remove tiny isolated 1-2px background dust speckles
    if np.any(fg_mask):
        num_l, lbls, stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
        min_area = max(8, int(w * h * 0.00003))
        for i in range(1, num_l):
            if stats[i, cv2.CC_STAT_AREA] < min_area:
                fg_mask[lbls == i] = 0

    # Soften 1-pixel boundary slightly without blurring interior
    eroded = cv2.erode(fg_mask, np.ones((3, 3), np.uint8), iterations=1)
    edge_band = cv2.subtract(fg_mask, eroded)
    blurred = cv2.GaussianBlur(fg_mask, (3, 3), 0.7)
    final_alpha = fg_mask.copy()
    final_alpha[edge_band > 0] = blurred[edge_band > 0]

    # Safety: if flood-fill accidentally erased almost everything (>99.5%), fall back safely
    if float(np.mean(final_alpha > 20)) < 0.002:
        return rgba, "true_alpha"

    out_arr = arr.copy()
    out_arr[:, :, 3] = final_alpha
    # Zero out RGB in fully transparent pixels for cleaner compression & SVG tracing
    out_arr[final_alpha == 0, :3] = 0
    return Image.fromarray(out_arr, mode="RGBA"), status


def compute_tight_bbox(
    rgba_img: Image.Image,
    alpha_threshold: int = 12,
    pad_px: int = 0,
) -> tuple[int, int, int, int]:
    """Compute tight pixel bounding box (x1, y1, x2, y2) of non-transparent pixels.

    Automatically filters out tiny isolated 1-4px AI alpha dust speckles on large canvases
    so stray corner pixels never blow up the tight bounding box.
    """
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    h, w = arr.shape[:2]
    alpha = arr[:, :, 3]
    mask = (alpha > alpha_threshold).astype(np.uint8)
    if not np.any(mask):
        return (0, 0, w, h)

    # Filter isolated dust speckles on larger canvases while keeping all real object strokes
    if w * h >= 40_000:
        num_l, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if num_l > 2:
            areas = stats[1:, cv2.CC_STAT_AREA]
            max_area = int(areas.max())
            # Drop tiny specks (< 16px AND < 0.08% of largest foreground component)
            min_keep = min(16, max(4, int(max_area * 0.0008)))
            cleaned = np.zeros_like(mask)
            for lbl in range(1, num_l):
                if int(stats[lbl, cv2.CC_STAT_AREA]) >= min_keep:
                    cleaned[labels == lbl] = 1
            if np.any(cleaned):
                mask = cleaned

    ys, xs = np.where(mask > 0)
    if xs.size == 0 or ys.size == 0:
        return (0, 0, w, h)

    x1 = max(0, int(xs.min()) - pad_px)
    y1 = max(0, int(ys.min()) - pad_px)
    x2 = min(w, int(xs.max()) + 1 + pad_px)
    y2 = min(h, int(ys.max()) + 1 + pad_px)
    return (x1, y1, x2, y2)


def process_object_layer(
    raw_img_path: str | Path,
    out_alpha_png_path: str | Path,
    is_full_canvas_layer: bool = True,
    fallback_bbox_1000: Sequence[int] | None = None,
    alpha_threshold: int = 12,
) -> dict[str, Any]:
    """Full object cutout processing pipeline:

    1. Load raw image safely from Unicode path.
    2. Inspect alpha & rescue white / solid / checkerboard fake-transparent backgrounds.
    3. Compute tight non-transparent bounding box and crop tightly.
    4. Reverse-calculate exact bbox_1000:
       - If full-canvas layer: bbox_1000 is exact position on the full 16:9 canvas.
       - If cropped patch with fallback_bbox_1000: tighten bbox_1000 proportionally inside fallback.
    5. Save tightly-cropped true-alpha RGBA PNG.
    """
    raw_img = read_image_pil(raw_img_path, mode="RGBA")
    orig_w, orig_h = raw_img.size

    rgba_clean, alpha_status = inspect_and_rescue_alpha(raw_img)
    x1, y1, x2, y2 = compute_tight_bbox(rgba_clean, alpha_threshold=alpha_threshold, pad_px=0)
    cropped = rgba_clean.crop((x1, y1, x2, y2))
    save_image_pil(cropped, out_alpha_png_path, fmt="PNG")

    if is_full_canvas_layer or fallback_bbox_1000 is None:
        bbox_1000 = px_to_bbox_1000(x1, y1, x2, y2, orig_w, orig_h)
    else:
        fy1, fx1, fy2, fx2 = [float(v) for v in fallback_bbox_1000]
        fw = max(1.0, fx2 - fx1)
        fh = max(1.0, fy2 - fy1)
        nx1 = fx1 + (x1 / max(orig_w, 1)) * fw
        ny1 = fy1 + (y1 / max(orig_h, 1)) * fh
        nx2 = fx1 + (x2 / max(orig_w, 1)) * fw
        ny2 = fy1 + (y2 / max(orig_h, 1)) * fh
        bbox_1000 = [
            int(round(max(0, min(1000, ny1)))),
            int(round(max(0, min(1000, nx1)))),
            int(round(max(0, min(1000, ny2)))),
            int(round(max(0, min(1000, nx2)))),
        ]

    return {
        "alpha_png": Path(out_alpha_png_path),
        "bbox_1000": bbox_1000,
        "alpha_status": alpha_status,
        "orig_size": [orig_w, orig_h],
        "tight_px": [x1, y1, x2, y2],
        "cropped_size": [cropped.width, cropped.height],
    }
