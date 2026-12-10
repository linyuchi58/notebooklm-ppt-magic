"""Color SVG vectorization engine (vtracer primary + OpenCV color-contour polygon fallback)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.engines.image_io import read_image_pil, write_text_utf8


def _opencv_color_contour_svg(png_path: str | Path, max_colors: int = 10) -> str:
    """Pure Python/OpenCV fallback color vectorizer producing scalable SVG polygons."""
    rgba = read_image_pil(png_path, mode="RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    alpha = arr[:, :, 3]
    fg_mask = alpha > 24

    if not np.any(fg_mask):
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}"></svg>\n'

    fg_rgb = arr[fg_mask, :3].astype(np.float32)
    unique_count = min(max_colors, max(1, int(fg_rgb.shape[0] // 25)))
    k = max(1, min(max_colors, unique_count))

    # Subsample for fast K-Means if large
    if fg_rgb.shape[0] > 12000:
        idx = np.linspace(0, fg_rgb.shape[0] - 1, 12000, dtype=np.int32)
        sample = fg_rgb[idx]
    else:
        sample = fg_rgb

    if k == 1 or sample.shape[0] < k:
        centers = np.mean(sample, axis=0, keepdims=True)
    else:
        criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
        _, _, centers = cv2.kmeans(sample, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)

    # Assign each foreground pixel to nearest color center
    dists = np.linalg.norm(fg_rgb[:, None, :] - centers[None, :, :], axis=2)
    nearest = np.argmin(dists, axis=1)

    label_map = np.full((h, w), -1, dtype=np.int32)
    label_map[fg_mask] = nearest

    # Sort layers from largest area to smallest so smaller details render on top
    layer_areas = [(int(np.sum(label_map == i)), i) for i in range(centers.shape[0])]
    layer_areas.sort(reverse=True)

    paths: list[str] = []
    min_contour_area = max(4.0, (w * h) * 0.00015)

    for area, ci in layer_areas:
        if area < 4:
            continue
        r, g, b = [int(np.clip(round(v), 0, 255)) for v in centers[ci]]
        hex_col = f"#{r:02x}{g:02x}{b:02x}"
        layer_mask = (label_map == ci).astype(np.uint8) * 255
        contours, hierarchy = cv2.findContours(layer_mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue

        d_parts: list[str] = []
        for cnt in contours:
            if cv2.contourArea(cnt) < min_contour_area:
                continue
            eps = max(1.0, 0.004 * cv2.arcLength(cnt, True))
            approx = cv2.approxPolyDP(cnt, eps, True)
            pts = approx.reshape(-1, 2)
            if pts.shape[0] < 3:
                continue
            cmd = f"M{pts[0, 0]},{pts[0, 1]} " + " ".join(f"L{p[0]},{p[1]}" for p in pts[1:]) + " Z"
            d_parts.append(cmd)

        if d_parts:
            d_str = " ".join(d_parts)
            paths.append(f'  <path d="{d_str}" fill="{hex_col}" fill-rule="evenodd" />')

    body = "\n".join(paths)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">\n'
        f"{body}\n"
        f"</svg>\n"
    )


def convert_png_to_svg(
    png_path: str | Path,
    svg_out_path: str | Path,
    prefer_vtracer: bool = True,
) -> dict[str, Any]:
    """Vectorize a transparent RGBA PNG into a colored scalable SVG file.

    Uses vtracer in-memory bytes API (100% safe on Windows Traditional Chinese paths) when available,
    falling back automatically to OpenCV color-contour polygon vectorization.
    """
    src = Path(png_path)
    dst = Path(svg_out_path)
    engine_used = "opencv_fallback"
    svg_str: str | None = None

    if prefer_vtracer:
        try:
            import vtracer  # type: ignore

            png_bytes = src.read_bytes()
            if hasattr(vtracer, "convert_bytes"):
                # vtracer >= 1.0 API (in-memory bytes, 100% safe on Windows Unicode paths)
                cfg = vtracer.Config(
                    hierarchical="stacked",
                    mode="spline",
                    filter_speckle=4,
                    color_precision=6,
                    layer_difference=16,
                    corner_threshold=60,
                    length_threshold=4.0,
                    max_iterations=10,
                    splice_threshold=45,
                    path_precision=3,
                )
                svg_str = vtracer.convert_bytes(png_bytes, config=cfg, format="png")
                engine_used = "vtracer"
            elif hasattr(vtracer, "convert_raw_image_to_svg"):
                # vtracer 0.6.x API
                svg_str = vtracer.convert_raw_image_to_svg(
                    png_bytes,
                    img_format="png",
                    colormode="color",
                    hierarchical="stacked",
                    mode="spline",
                    filter_speckle=4,
                    color_precision=6,
                    layer_difference=16,
                    corner_threshold=60,
                    length_threshold=4.0,
                    max_iterations=10,
                    splice_threshold=45,
                    path_precision=3,
                )
                engine_used = "vtracer"
        except Exception:
            svg_str = None

    if not svg_str or "<svg" not in svg_str.lower():
        svg_str = _opencv_color_contour_svg(src)
        engine_used = "opencv_fallback"

    write_text_utf8(dst, svg_str)
    return {
        "svg_path": dst,
        "engine": engine_used,
        "bytes": len(svg_str.encode("utf-8")),
    }
