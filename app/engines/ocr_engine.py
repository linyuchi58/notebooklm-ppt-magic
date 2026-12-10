"""Region & full-page OCR engine with automatic font classification (微軟正黑體 vs 標楷體)
and format-aware multi-line auto-splitting.

Multi-tier cascade (100% Windows Unicode path safe):
1. PyMuPDF native PDF text layer (`get_text("dict")`) — exact spans, fonts, sizes, colors, bboxes.
2. Gemini 3.8 Flash structured OCR when in API mode with an API key.
3. Windows built-in WinRT OCR (zh-Hant-TW) returning per-line bounding rects + calibrated
   calligraphy vs sans-serif visual font classifier for scanned PDFs / NotebookLM images!
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal, Sequence

import cv2
import numpy as np
from PIL import Image, ImageOps

try:
    import pymupdf as fitz
except ImportError:
    import fitz  # type: ignore

from app.engines.image_io import read_image_pil
from app.engines.mask_engine import bbox_1000_to_px, px_to_bbox_1000

FontFamily = Literal["Microsoft JhengHei", "DFKai-SB"]

_RAPID_OCR_INSTANCE = None


def _get_rapid_ocr():
    global _RAPID_OCR_INSTANCE
    if _RAPID_OCR_INSTANCE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _RAPID_OCR_INSTANCE = RapidOCR()
        except Exception:
            _RAPID_OCR_INSTANCE = False
    return _RAPID_OCR_INSTANCE if _RAPID_OCR_INSTANCE is not False else None


def _run_rapid_ocr_lines_on_image(img_rgb: Image.Image) -> list[dict[str, Any]]:
    """Run offline neural RapidOCR (PP-OCRv4 ONNX) — excels on giant/colored headlines & light-on-dark text."""
    engine = _get_rapid_ocr()
    if engine is None:
        return []
    try:
        w, h = img_rgb.size
        pad = 28
        arr = np.array(img_rgb.convert("RGB"), dtype=np.uint8)
        edge_col = tuple(int(v) for v in np.median(arr[0, :, :], axis=0))
        padded = ImageOps.expand(img_rgb.convert("RGB"), border=pad, fill=edge_col)
        res, _ = engine(np.array(padded, dtype=np.uint8))
        if not res:
            return []

        raw_items: list[dict[str, Any]] = []
        for poly, txt, score in res:
            cleaned = _clean_cjk_ocr_spaces(str(txt or ""))
            if not cleaned or float(score) < 0.45:
                continue
            xs = [float(pt[0]) - pad for pt in poly]
            ys = [float(pt[1]) - pad for pt in poly]
            raw_items.append(
                {
                    "text": cleaned,
                    "x1": int(round(max(0.0, min(xs)))),
                    "y1": int(round(max(0.0, min(ys)))),
                    "x2": int(round(min(w, max(xs)))),
                    "y2": int(round(min(h, max(ys)))),
                    "words": [],
                }
            )

        # Merge horizontally adjacent boxes on the same visual row (e.g. '自' + '學完課證書')
        raw_items.sort(key=lambda r: (r["y1"], r["x1"]))
        merged: list[dict[str, Any]] = []
        for it in raw_items:
            placed = False
            for m in merged:
                overlap_y = min(m["y2"], it["y2"]) - max(m["y1"], it["y1"])
                min_h = max(1, min(m["y2"] - m["y1"], it["y2"] - it["y1"]))
                if overlap_y >= min_h * 0.45:
                    # Same horizontal line -> sort left-to-right and join
                    if it["x1"] >= m["x1"]:
                        m["text"] = _clean_cjk_ocr_spaces(m["text"] + " " + it["text"])
                    else:
                        m["text"] = _clean_cjk_ocr_spaces(it["text"] + " " + m["text"])
                    m["x1"] = min(m["x1"], it["x1"])
                    m["y1"] = min(m["y1"], it["y1"])
                    m["x2"] = max(m["x2"], it["x2"])
                    m["y2"] = max(m["y2"], it["y2"])
                    placed = True
                    break
            if not placed:
                merged.append(it)
        merged.sort(key=lambda r: (r["y1"], r["x1"]))
        return merged
    except Exception:
        return []


def _measure_ink_span_width(crop_rgb: Image.Image) -> int:
    """Measure horizontal pixel span of actual non-background ink inside crop_rgb."""
    arr = np.array(crop_rgb.convert("RGB"), dtype=np.float32)
    h, w = arr.shape[:2]
    if h < 4 or w < 4:
        return 0
    border = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
    bg = np.median(border, axis=0)
    dist = np.linalg.norm(arr - bg.reshape(1, 1, 3), axis=2)
    p95 = float(np.percentile(dist, 95))
    if p95 < 25.0:
        return 0
    ys, xs = np.where(dist > max(28.0, p95 * 0.40))
    if xs.size < 16:
        return 0
    return int(xs.max() - xs.min() + 1)

_WINRT_OCR_JSON_PS1 = r"""
param([string]$ImgPath)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$engine = $null
try {
    $lang = [Windows.Globalization.Language]::new('zh-Hant-TW')
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    }
} catch {}
if (-not $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if (-not $engine) {
    Write-Output '[]'
    exit 0
}

$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$out = @()
foreach ($ln in $res.Lines) {
    $minX = 1e9; $minY = 1e9; $maxX = 0.0; $maxY = 0.0
    $wds = @()
    foreach ($wd in $ln.Words) {
        $r = $wd.BoundingRect
        if ($r.X -lt $minX) { $minX = $r.X }
        if ($r.Y -lt $minY) { $minY = $r.Y }
        if (($r.X + $r.Width) -gt $maxX) { $maxX = ($r.X + $r.Width) }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = ($r.Y + $r.Height) }
        $wds += [PSCustomObject]@{
            t = $wd.Text
            x = [math]::Round($r.X, 1)
            y = [math]::Round($r.Y, 1)
            w = [math]::Round($r.Width, 1)
            h = [math]::Round($r.Height, 1)
        }
    }
    if ($maxX -gt $minX -and $maxY -gt $minY) {
        $out += [PSCustomObject]@{
            text = $ln.Text
            x = [math]::Round($minX, 1)
            y = [math]::Round($minY, 1)
            w = [math]::Round(($maxX - $minX), 1)
            h = [math]::Round(($maxY - $minY), 1)
            words = $wds
        }
    }
}
if ($out.Count -eq 0) {
    Write-Output '[]'
} else {
    Write-Output (ConvertTo-Json -InputObject @($out) -Depth 5 -Compress)
}
""".strip()


def classify_pdf_font_name(font_name: str) -> FontFamily:
    """Map a PDF font identifier to DFKai-SB (標楷體) if Kai-style, else Microsoft JhengHei."""
    low = (font_name or "").lower()
    kai_tokens = ("kai", "dfkai", "biaukai", "標楷", "楷體", "楷書", "stkaiti", "kaiti", "tw-kai", "cwtexqkai")
    if any(tok in low for tok in kai_tokens):
        return "DFKai-SB"
    return "Microsoft JhengHei"


def detect_font_family_from_image(crop_rgb: Image.Image) -> FontFamily:
    """Calibrated visual classifier distinguishing 標楷體 (DFKai-SB) vs 微軟正黑體 (Microsoft JhengHei).

    Calibrated on Windows msjh.ttc / msjhbd.ttc vs kaiu.ttf across sizes 20..72pt:
    - Sans-serif JhengHei has strong axis-aligned geometric strokes (axis - slant ~ 0.28..0.46)
    - Calligraphic KaiTi (DFKai-SB) has slanted brush strokes & flared serifs (axis - slant ~ 0.04..0.12)
    """
    arr = np.array(crop_rgb.convert("RGB"), dtype=np.float32)
    h, w = arr.shape[:2]
    if h < 12 or w < 16:
        return "Microsoft JhengHei"

    # Upscale tiny text lines so Sobel angles are crisp
    if h < 42:
        scale = max(2, int(round(48 / max(h, 1))))
        arr = cv2.resize(arr, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC)
        h, w = arr.shape[:2]

    border = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
    bg_col = np.median(border, axis=0)
    dist_bg = np.linalg.norm(arr - bg_col.reshape(1, 1, 3), axis=2)

    # Adaptive foreground ink threshold
    p95 = float(np.percentile(dist_bg, 95))
    thresh = max(35.0, p95 * 0.42)
    ink = (dist_bg > thresh).astype(np.uint8)
    ink_pixels = int(np.sum(ink))
    if ink_pixels < 60:
        return "Microsoft JhengHei"

    # Mild denoise for scanned paper grain
    ink_f = cv2.GaussianBlur(ink.astype(np.float32), (3, 3), 0.5)
    gx = cv2.Sobel(ink_f, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(ink_f, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    strong = mag > max(0.35, float(np.percentile(mag, 88)) * 0.5)
    if int(np.sum(strong)) < 40:
        return "Microsoft JhengHei"

    ang = np.degrees(np.arctan2(np.abs(gy[strong]), np.abs(gx[strong])))
    axis_aligned = float(np.mean((ang < 7.0) | (ang > 83.0)))
    slanted = float(np.mean(((ang >= 9.0) & (ang <= 33.0)) | ((ang >= 57.0) & (ang <= 81.0))))
    score = axis_aligned - slanted

    return "DFKai-SB" if score < 0.19 else "Microsoft JhengHei"


def _clean_cjk_ocr_spaces(text: str) -> str:
    """Strip spurious spaces WinRT inserts between CJK characters while keeping English word spaces."""
    cjk_class = r"\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef"
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(rf"(?<=[{cjk_class}])\s+(?=[{cjk_class}])", "", line)
        line = re.sub(rf"(?<=[{cjk_class}])\s+(?=[，。、：；！？（）「」『』•·])", "", line)
        line = re.sub(rf"(?<=[，。、：；！？（）「」『』•·])\s+(?=[{cjk_class}])", "", line)
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    s = (hex_str or "#0F172A").strip().lstrip("#")
    if len(s) != 6:
        return (15, 23, 42)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _color_distance(hex_a: str, hex_b: str) -> float:
    ra, ga, ba = _hex_to_rgb(hex_a)
    rb, gb, bb = _hex_to_rgb(hex_b)
    return float(((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5)


def _estimate_line_style(
    crop_rgb: Image.Image,
    page_height_px: int,
    page_height_in: float = 7.5,
) -> dict[str, Any]:
    """Estimate dominant ink color_hex, bold heuristic, font_pt, and font_family from a single text line crop."""
    arr = np.array(crop_rgb.convert("RGB"), dtype=np.float32)
    h, w = arr.shape[:2]
    if h < 4 or w < 4:
        return {
            "color_hex": "#0F172A",
            "font_pt": 18,
            "bold": False,
            "font_family": "Microsoft JhengHei",
        }

    border = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
    bg_col = np.median(border, axis=0)
    dist = np.linalg.norm(arr - bg_col.reshape(1, 1, 3), axis=2)
    p95 = float(np.percentile(dist, 95))
    thresh = max(40.0, p95 * 0.45)
    fg_mask = dist > thresh
    fg_pixels = arr[fg_mask]

    if fg_pixels.size > 0:
        # Use darkest/most saturated core pixels to avoid anti-aliased pale edge bias
        core_mask = dist > max(thresh, p95 * 0.70)
        sample = arr[core_mask] if int(np.sum(core_mask)) >= 12 else fg_pixels
        fg_col = np.median(sample, axis=0)
        r, g, b = [int(np.clip(round(v), 0, 255)) for v in fg_col]
        color_hex = f"#{r:02X}{g:02X}{b:02X}"
    else:
        color_hex = "#0F172A"

    # Estimate font_pt using physical page height in points (height_in * 72)
    page_h_pt = max(100.0, page_height_in * 72.0)
    line_h_pt = (h / max(page_height_px, 1)) * page_h_pt
    est_pt = int(round(max(9.0, min(68.0, line_h_pt * 0.96))))

    # Rough bold estimate from ink density inside tight ink bounding box
    ink_ratio = float(np.mean(fg_mask))
    is_bold = bool(ink_ratio >= 0.29 and est_pt >= 16)

    font_family = detect_font_family_from_image(crop_rgb)
    return {
        "color_hex": color_hex,
        "font_pt": est_pt,
        "bold": is_bold,
        "font_family": font_family,
    }


def _run_winrt_ocr_lines_on_image(img_rgb: Image.Image) -> list[dict[str, Any]]:
    """Run Windows WinRT zh-Hant-TW OCR returning per-line dicts in img_rgb pixel coordinates."""
    if os.name != "nt":
        return []
    try:
        w, h = img_rgb.size
        scale = 1.0
        work = img_rgb
        if h < 110:
            scale = float(max(2, int(round(130 / max(h, 1)))))
            work = img_rgb.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)

        pad = 24
        arr = np.array(work, dtype=np.uint8)
        edge_col = tuple(int(v) for v in np.median(arr[0, :, :], axis=0))
        padded = ImageOps.expand(work, border=pad, fill=edge_col)

        tmp_dir = Path(tempfile.gettempdir()) / "nb_ppt_magic_ocr"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        ps_path = tmp_dir / "winrt_ocr_json.ps1"
        if not ps_path.exists() or ps_path.read_text(encoding="utf-8") != _WINRT_OCR_JSON_PS1:
            ps_path.write_text(_WINRT_OCR_JSON_PS1, encoding="utf-8")

        with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=".png", delete=False) as tf:
            tmp_img_path = Path(tf.name)
        try:
            padded.save(tmp_img_path, format="PNG")
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps_path),
                    str(tmp_img_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=18,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return []
            raw_json = proc.stdout.strip()
            items = json.loads(raw_json)
            if isinstance(items, dict):
                items = [items]
            parsed: list[dict[str, Any]] = []
            for it in items:
                txt = _clean_cjk_ocr_spaces(str(it.get("text", "")))
                if not txt:
                    continue
                lx = max(0.0, (float(it["x"]) - pad) / scale)
                ly = max(0.0, (float(it["y"]) - pad) / scale)
                lw = max(1.0, float(it["w"]) / scale)
                lh = max(1.0, float(it["h"]) / scale)
                words_norm: list[dict[str, Any]] = []
                raw_wds = it.get("words") or []
                if isinstance(raw_wds, dict):
                    raw_wds = [raw_wds]
                for wd in raw_wds:
                    wx = max(0.0, (float(wd.get("x", 0)) - pad) / scale)
                    wy = max(0.0, (float(wd.get("y", 0)) - pad) / scale)
                    ww = max(1.0, float(wd.get("w", 1)) / scale)
                    wh = max(1.0, float(wd.get("h", 1)) / scale)
                    words_norm.append(
                        {
                            "t": str(wd.get("t", "")),
                            "x1": int(round(max(0.0, wx))),
                            "y1": int(round(max(0.0, wy))),
                            "x2": int(round(min(w, wx + ww))),
                            "y2": int(round(min(h, wy + wh))),
                        }
                    )
                parsed.append(
                    {
                        "text": txt,
                        "x1": int(round(max(0.0, lx))),
                        "y1": int(round(max(0.0, ly))),
                        "x2": int(round(min(w, lx + lw))),
                        "y2": int(round(min(h, ly + lh))),
                        "words": words_norm,
                    }
                )
            parsed.sort(key=lambda r: (r["y1"], r["x1"]))
            return parsed
        finally:
            tmp_img_path.unlink(missing_ok=True)
    except Exception:
        return []


def _merge_consistent_lines(
    line_records: list[dict[str, Any]],
    auto_split: bool = True,
) -> list[dict[str, Any]]:
    """Group consecutive lines with consistent size, color, and font_family; split whenever format differs clearly."""
    if not line_records:
        return []

    if not auto_split:
        y1 = min(r["bbox_1000"][0] for r in line_records)
        x1 = min(r["bbox_1000"][1] for r in line_records)
        y2 = max(r["bbox_1000"][2] for r in line_records)
        x2 = max(r["bbox_1000"][3] for r in line_records)
        first = line_records[0]
        return [
            {
                "bbox_1000": [y1, x1, y2, x2],
                "text": "\n".join(r["text"] for r in line_records),
                "font_pt": first["font_pt"],
                "color_hex": first["color_hex"],
                "bold": first["bold"],
                "font_family": first["font_family"],
                "align": first.get("align", "left"),
                "source": first.get("source", "windows_winrt_ocr"),
                "is_native_pdf_text": first.get("is_native_pdf_text", False),
            }
        ]

    groups: list[list[dict[str, Any]]] = [[line_records[0]]]
    for rec in line_records[1:]:
        prev = groups[-1][-1]
        size_diff = abs(rec["font_pt"] - prev["font_pt"]) / max(rec["font_pt"], prev["font_pt"], 1)
        col_diff = _color_distance(rec["color_hex"], prev["color_hex"])
        font_diff = rec["font_family"] != prev["font_family"]
        bold_diff = bool(rec["bold"]) != bool(prev["bold"]) and size_diff >= 0.12

        if size_diff >= 0.22 or col_diff >= 55.0 or font_diff or bold_diff:
            groups.append([rec])
        else:
            groups[-1].append(rec)

    segments: list[dict[str, Any]] = []
    for grp in groups:
        y1 = min(r["bbox_1000"][0] for r in grp)
        x1 = min(r["bbox_1000"][1] for r in grp)
        y2 = max(r["bbox_1000"][2] for r in grp)
        x2 = max(r["bbox_1000"][3] for r in grp)
        avg_pt = int(round(sum(r["font_pt"] for r in grp) / len(grp)))
        # Majority vote for font_family
        kai_votes = sum(1 for r in grp if r["font_family"] == "DFKai-SB")
        fam: FontFamily = "DFKai-SB" if kai_votes > len(grp) / 2 else "Microsoft JhengHei"
        segments.append(
            {
                "bbox_1000": [y1, x1, y2, x2],
                "text": "\n".join(r["text"] for r in grp),
                "font_pt": avg_pt,
                "color_hex": grp[0]["color_hex"],
                "bold": bool(grp[0]["bold"]),
                "font_family": fam,
                "align": grp[0].get("align", "left"),
                "source": grp[0].get("source", "windows_winrt_ocr"),
                "is_native_pdf_text": grp[0].get("is_native_pdf_text", False),
            }
        )
    return segments


def _extract_native_pdf_lines(
    pdf_path: Path,
    page_num: int,
    bbox_1000: Sequence[int],
) -> list[dict[str, Any]]:
    """Extract per-line text, exact bbox_1000, font_family, pt size, color_hex, bold from native PDF text."""
    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf":
        return []
    try:
        doc = fitz.open(stream=pdf_path.read_bytes(), filetype="pdf")
        try:
            if page_num < 1 or page_num > len(doc):
                return []
            page = doc[page_num - 1]
            rect = page.rect
            ymin, xmin, ymax, xmax = [float(v) / 1000.0 for v in bbox_1000]
            clip = fitz.Rect(
                xmin * rect.width,
                ymin * rect.height,
                xmax * rect.width,
                ymax * rect.height,
            )
            text_dict = page.get_text("dict", clip=clip)
            lines_out: list[dict[str, Any]] = []
            for block in text_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = [s for s in line.get("spans", []) if (s.get("text") or "").strip()]
                    if not spans:
                        continue
                    # Split horizontally distant spans on the same PDF line into separate column clusters
                    # (e.g. '課程製作年度：114年' on left vs '開課單位：國立中興大學' on right!)
                    spans.sort(key=lambda s: float(s.get("bbox", [0, 0, 0, 0])[0]))
                    span_groups: list[list[dict[str, Any]]] = [[spans[0]]]
                    for sp in spans[1:]:
                        prev_sp = span_groups[-1][-1]
                        prev_x2 = float(prev_sp.get("bbox", [0, 0, 0, 0])[2])
                        cur_x1 = float(sp.get("bbox", [0, 0, 0, 0])[0])
                        ref_sz = max(8.0, float(prev_sp.get("size", 12.0)))
                        if (cur_x1 - prev_x2) > max(24.0, ref_sz * 2.2):
                            span_groups.append([sp])
                        else:
                            span_groups[-1].append(sp)

                    for grp in span_groups:
                        line_text = "".join(s.get("text", "") for s in grp).strip()
                        if not line_text:
                            continue
                        # Filter hidden generator credits like invisible TCPDF watermarks
                        if "powered by tcpdf" in line_text.lower():
                            continue
                        dom = max(grp, key=lambda s: len(s.get("text", "")))
                        size_raw = float(dom.get("size", 14.0))
                        if size_raw < 4.5:
                            continue
                        bx1 = min(float(s.get("bbox", [0, 0, 0, 0])[0]) for s in grp)
                        by1 = min(float(s.get("bbox", [0, 0, 0, 0])[1]) for s in grp)
                        bx2 = max(float(s.get("bbox", [0, 0, 0, 0])[2]) for s in grp)
                        by2 = max(float(s.get("bbox", [0, 0, 0, 0])[3]) for s in grp)
                        # Skip clipped/off-page hidden spans
                        if bx2 <= 0 or by2 <= 0 or bx1 >= rect.width or by1 >= rect.height:
                            continue

                        c_int = int(dom.get("color", 0))
                        r = (c_int >> 16) & 255
                        g = (c_int >> 8) & 255
                        b = c_int & 255
                        color_hex = f"#{r:02X}{g:02X}{b:02X}"
                        font_name = str(dom.get("font", ""))
                        flags = int(dom.get("flags", 0))
                        is_bold = bool(flags & 16) or ("bold" in font_name.lower()) or ("bd" in font_name.lower())
                        font_family = classify_pdf_font_name(font_name)
                        size_pt = int(round(max(8.0, min(72.0, size_raw))))

                        line_bbox = [
                            int(round(max(0, min(1000, (by1 / max(rect.height, 1)) * 1000)))),
                            int(round(max(0, min(1000, (bx1 / max(rect.width, 1)) * 1000)))),
                            int(round(max(0, min(1000, (by2 / max(rect.height, 1)) * 1000)))),
                            int(round(max(0, min(1000, (bx2 / max(rect.width, 1)) * 1000)))),
                        ]
                        lines_out.append(
                            {
                                "bbox_1000": line_bbox,
                                "text": line_text,
                                "font_pt": size_pt,
                                "color_hex": color_hex,
                                "bold": is_bold,
                                "font_family": font_family,
                                "align": "left",
                                "source": "pdf_text_layer",
                                "is_native_pdf_text": True,
                            }
                        )
            lines_out.sort(key=lambda r: (r["bbox_1000"][0], r["bbox_1000"][1]))
            return lines_out
        finally:
            doc.close()
    except Exception:
        return []


def _extract_via_gemini_flash_segments(
    crop_rgb: Image.Image,
    parent_bbox_1000: Sequence[int],
    api_key: str,
) -> list[dict[str, Any]]:
    from google.genai import types
    from app.engines.gemini_engine import VISION_MODEL_ID, _extract_json_from_text, create_genai_client

    client = create_genai_client(api_key)
    buf = io.BytesIO()
    crop_rgb.save(buf, format="PNG")
    prompt = (
        "請辨識這張截圖內的文字。若不同列具有明顯不同的字體（標楷體 DFKai-SB vs 微軟正黑體 Microsoft JhengHei）、字級大小或顏色，請分成多個物件回傳。"
        "請只回傳純 JSON："
        '{"segments": [{"text": "文字內容", "rel_ymin": 0, "rel_ymax": 1000, "font_family": "Microsoft JhengHei 或 DFKai-SB", "font_pt": 24, "bold": false, "color_hex": "#0F172A"}]}'
    )
    resp = client.models.generate_content(
        model=VISION_MODEL_ID,
        contents=[prompt, types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")],
    )
    parsed = _extract_json_from_text(getattr(resp, "text", "") or "")
    py1, px1, py2, px2 = [int(v) for v in parent_bbox_1000]
    ph = max(1, py2 - py1)
    segs: list[dict[str, Any]] = []
    for s in parsed.get("segments", []):
        txt = str(s.get("text", "")).strip()
        if not txt:
            continue
        ry1 = max(0, min(1000, int(s.get("rel_ymin", 0))))
        ry2 = max(ry1 + 1, min(1000, int(s.get("rel_ymax", 1000))))
        fam = "DFKai-SB" if "kai" in str(s.get("font_family", "")).lower() or "標楷" in str(s.get("font_family", "")) else "Microsoft JhengHei"
        segs.append(
            {
                "bbox_1000": [
                    int(round(py1 + (ry1 / 1000.0) * ph)),
                    px1,
                    int(round(py1 + (ry2 / 1000.0) * ph)),
                    px2,
                ],
                "text": txt,
                "font_pt": int(s.get("font_pt", 24)),
                "color_hex": str(s.get("color_hex", "#0F172A")),
                "bold": bool(s.get("bold", False)),
                "font_family": fam,
                "align": "left",
                "source": VISION_MODEL_ID,
                "is_native_pdf_text": False,
            }
        )
    return segs


def extract_region_text(
    pdf_path: Path | None,
    slide_img_path: Path,
    page_num: int,
    bbox_1000: Sequence[int],
    api_key: str | None = None,
    mode: str = "zero_api",
    page_height_in: float = 7.5,
    auto_split: bool = True,
) -> dict[str, Any]:
    """Detect text, font family (微軟正黑體 / 標楷體), color, size inside bbox_1000,
    and automatically split into multiple segments when lines clearly differ in format!"""
    slide_img = read_image_pil(slide_img_path, mode="RGB")
    w, h = slide_img.size
    x1, y1, x2, y2 = bbox_1000_to_px(bbox_1000, w, h, padding_px=4)
    crop = slide_img.crop((x1, y1, x2, y2))

    segments: list[dict[str, Any]] = []

    # Tier 1: Native PDF text layer
    if pdf_path is not None:
        pdf_lines = _extract_native_pdf_lines(pdf_path, page_num, bbox_1000)
        if pdf_lines:
            segments = _merge_consistent_lines(pdf_lines, auto_split=auto_split)

    # Tier 2: Gemini 3.8 Flash if API mode + key
    if not segments and mode == "api" and (api_key or "").strip():
        try:
            g_segs = _extract_via_gemini_flash_segments(crop, bbox_1000, api_key or "")
            if g_segs:
                segments = g_segs if auto_split else _merge_consistent_lines(g_segs, auto_split=False)
        except Exception:
            pass

    # Tier 3: Hybrid WinRT (pure zh-Hant-TW) + RapidOCR (high-coverage neural OCR for colored/giant headlines!)
    if not segments:
        winrt_lines = _run_winrt_ocr_lines_on_image(crop)
        ink_w = _measure_ink_span_width(crop)
        winrt_span_w = (
            (max(ln["x2"] for ln in winrt_lines) - min(ln["x1"] for ln in winrt_lines))
            if winrt_lines
            else 0
        )
        winrt_chars = sum(len(ln["text"].strip()) for ln in winrt_lines)

        ocr_lines = winrt_lines
        # Trigger RapidOCR whenever WinRT found nothing OR missed >35% of the visible ink width (e.g. bright green headlines!)
        if not winrt_lines or (ink_w >= 40 and winrt_span_w < ink_w * 0.65):
            rapid_lines = _run_rapid_ocr_lines_on_image(crop)
            if rapid_lines:
                rapid_span_w = max(ln["x2"] for ln in rapid_lines) - min(ln["x1"] for ln in rapid_lines)
                rapid_chars = sum(len(ln["text"].strip()) for ln in rapid_lines)
                if not winrt_lines or rapid_span_w > winrt_span_w * 1.25 or rapid_chars >= max(winrt_chars + 2, int(winrt_chars * 1.4)):
                    ocr_lines = rapid_lines

        if ocr_lines:
            cw, ch = crop.size
            line_records: list[dict[str, Any]] = []
            for ln in ocr_lines:
                # Pad line crop slightly inside `crop` for clean background estimation
                lx1 = max(0, ln["x1"] - 4)
                ly1 = max(0, ln["y1"] - 3)
                lx2 = min(cw, ln["x2"] + 4)
                ly2 = min(ch, ln["y2"] + 3)
                line_crop = crop.crop((lx1, ly1, lx2, ly2))
                style = _estimate_line_style(line_crop, page_height_px=h, page_height_in=page_height_in)
                # Map line bbox back to full-page 0..1000 coordinates
                abs_x1 = max(0, x1 + lx1)
                abs_y1 = max(0, y1 + ly1)
                abs_x2 = min(w, x1 + lx2)
                abs_y2 = min(h, y1 + ly2)
                line_records.append(
                    {
                        "bbox_1000": px_to_bbox_1000(abs_x1, abs_y1, abs_x2, abs_y2, w, h),
                        "text": ln["text"],
                        "font_pt": style["font_pt"],
                        "color_hex": style["color_hex"],
                        "bold": style["bold"],
                        "font_family": style["font_family"],
                        "align": "left",
                        "source": "windows_winrt_ocr",
                        "is_native_pdf_text": False,
                    }
                )
            segments = _merge_consistent_lines(line_records, auto_split=auto_split)

    if not segments:
        fallback_style = _estimate_line_style(crop, page_height_px=h, page_height_in=page_height_in)
        return {
            "text": "",
            "source": "none",
            "font_pt": fallback_style["font_pt"],
            "color_hex": fallback_style["color_hex"],
            "bold": fallback_style["bold"],
            "font_family": fallback_style["font_family"],
            "is_native_pdf_text": False,
            "split_count": 0,
            "segments": [],
        }

    first = segments[0]
    return {
        "text": "\n".join(s["text"] for s in segments),
        "source": first["source"],
        "font_pt": first["font_pt"],
        "color_hex": first["color_hex"],
        "bold": first["bold"],
        "font_family": first["font_family"],
        "is_native_pdf_text": first.get("is_native_pdf_text", False),
        "split_count": len(segments),
        "segments": segments,
    }


def extract_full_page_ocr_lines(
    slide_img_path: Path,
    page_height_in: float = 11.69,
) -> list[dict[str, Any]]:
    """Run full-page hybrid OCR (WinRT zh-Hant-TW + RapidOCR rescue for colored/giant headlines missed by WinRT)."""
    img = read_image_pil(slide_img_path, mode="RGB")
    w, h = img.size
    lines = _run_winrt_ocr_lines_on_image(img)

    # Supplement any colored/giant headlines missed by WinRT using RapidOCR
    rapid_lines = _run_rapid_ocr_lines_on_image(img)
    for rl in rapid_lines:
        rx1, ry1, rx2, ry2 = rl["x1"], rl["y1"], rl["x2"], rl["y2"]
        r_area = max(1, (rx2 - rx1) * (ry2 - ry1))
        overlaps_existing = False
        for wl in lines:
            ix1, iy1 = max(rx1, wl["x1"]), max(ry1, wl["y1"])
            ix2, iy2 = min(rx2, wl["x2"]), min(ry2, wl["y2"])
            inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
            if inter / float(r_area) > 0.35:
                # If RapidOCR covered much wider span than a partial WinRT hit on same line, upgrade it!
                if (rx2 - rx1) > (wl["x2"] - wl["x1"]) * 1.45 and len(rl["text"]) >= len(wl["text"]) + 2:
                    wl["text"] = rl["text"]
                    wl["x1"] = min(wl["x1"], rx1)
                    wl["y1"] = min(wl["y1"], ry1)
                    wl["x2"] = max(wl["x2"], rx2)
                    wl["y2"] = max(wl["y2"], ry2)
                overlaps_existing = True
                break
        if not overlaps_existing:
            lines.append(rl)

    lines.sort(key=lambda r: (r["y1"], r["x1"]))
    out: list[dict[str, Any]] = []
    for ln in lines:
        lx1 = max(0, ln["x1"] - 4)
        ly1 = max(0, ln["y1"] - 3)
        lx2 = min(w, ln["x2"] + 4)
        ly2 = min(h, ln["y2"] + 3)
        line_crop = img.crop((lx1, ly1, lx2, ly2))
        style = _estimate_line_style(line_crop, page_height_px=h, page_height_in=page_height_in)
        bbox = px_to_bbox_1000(lx1, ly1, lx2, ly2, w, h)
        # Estimate alignment from horizontal center vs margins
        xmin, xmax = bbox[1], bbox[3]
        center_x = (xmin + xmax) / 2.0
        width_span = xmax - xmin
        if width_span < 720 and abs(center_x - 500.0) <= 55.0 and xmin > 150:
            align = "center"
        elif xmin > 580 and xmax > 840:
            align = "right"
        else:
            align = "left"
        out.append(
            {
                "bbox_1000": bbox,
                "px_box": [lx1, ly1, lx2, ly2],
                "words": ln.get("words", []),
                "text": ln["text"],
                "font_pt": style["font_pt"],
                "color_hex": style["color_hex"],
                "bold": style["bold"],
                "font_family": style["font_family"],
                "align": align,
            }
        )
    return out
