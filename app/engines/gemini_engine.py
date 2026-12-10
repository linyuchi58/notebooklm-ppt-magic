"""Dual-mode execution engine strictly adhering to NANO_BANANA_3_API_GUIDE.md.

- Mode A (API Full-Auto):
  * Client initialized with api_version="v1beta", timeout=360_000
  * Vision OCR & BBox model: gemini-3.8-flash
  * Image editing / Multi-layer / Cutout / SVG model: gemini-nano-banana-3
  * Strictly bans temperature, top_p, top_k, seed, logprobs, response_logprobs on gemini-nano-banana-3
- Mode B (Zero-API Web Collaboration):
  * Step-by-step Traditional Chinese prompt generation + local heuristic/demo scanner
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.engines.image_io import read_image_cv2, write_text_utf8
from app.engines.mask_engine import px_to_bbox_1000
from app.engines.pdf_engine import get_demo_slide_presets
from app.models import ExtractedObject, SlideData, TextEdit

VISION_MODEL_ID = "gemini-3.8-flash"
NANO_BANANA_MODEL_ID = "gemini-nano-banana-3"

BANNED_NANO_BANANA_PARAMS = frozenset(
    {"temperature", "top_p", "top_k", "seed", "logprobs", "response_logprobs"}
)


def assert_no_banned_params(payload: Any, path: str = "payload") -> None:
    """Recursively verify that no forbidden parameter is sent to gemini-nano-banana-3."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k in BANNED_NANO_BANANA_PARAMS:
                raise ValueError(
                    f"Forbidden parameter '{k}' detected at {path}.{k} for {NANO_BANANA_MODEL_ID}"
                )
            assert_no_banned_params(v, f"{path}.{k}")
    elif isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            assert_no_banned_params(item, f"{path}[{i}]")


def create_genai_client(api_key: str):
    """Initialize google-genai Client with mandatory v1beta & 360_000 ms timeout."""
    from google import genai

    key = (api_key or "").strip()
    if not key:
        raise ValueError("請先輸入有效的 Gemini API Key。")
    return genai.Client(
        api_key=key,
        http_options={"api_version": "v1beta", "timeout": 360_000},
    )


_SUPPORTED_ASPECTS = {"16:9": 16 / 9, "4:3": 4 / 3, "1:1": 1.0, "3:4": 3 / 4, "9:16": 9 / 16}


def closest_aspect_ratio(width: float, height: float) -> str:
    """Pick the supported output aspect ratio closest to the page (A4 portrait -> 3:4, 16:9 slide -> 16:9)."""
    if width <= 0 or height <= 0:
        return "16:9"
    import math

    r = math.log(width / height)
    return min(_SUPPORTED_ASPECTS, key=lambda k: abs(math.log(_SUPPORTED_ASPECTS[k]) - r))


def _image_aspect(path: str | Path) -> str:
    try:
        from PIL import Image

        with Image.open(Path(path)) as im:
            return closest_aspect_ratio(im.width, im.height)
    except Exception:
        return "16:9"


def _encode_file_b64(path: str | Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def _extract_json_from_text(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1)
    else:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start : brace_end + 1]
    return json.loads(cleaned)


def build_multi_layer_payload(slide_png_path: str | Path, extra_notes: str = "") -> dict[str, Any]:
    """Build Workflow A payload (Multi-Layer Decomposition) for gemini-nano-banana-3.

    Omit background (never set background='transparent' here so Layer 0 keeps opaque fill).
    """
    prompt = (
        "Split this 16:9 presentation slide into separate clean layers: "
        "Layer 0 clean inpainted background with text and movable illustrations removed, "
        "and separate full-canvas transparent foreground layers aligned to original coordinates."
    )
    if extra_notes.strip():
        prompt += f" Focus on separating: {extra_notes.strip()}"

    payload = {
        "model": NANO_BANANA_MODEL_ID,
        "input": [
            {"type": "text", "text": prompt},
            {
                "type": "image",
                "data": _encode_file_b64(slide_png_path),
                "mime_type": "image/png",
            },
        ],
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": _image_aspect(slide_png_path),
            "image_size": "2K",
        },
    }
    assert_no_banned_params(payload)
    return payload


def build_single_object_cutout_payload(
    slide_png_path: str | Path,
    object_label: str,
    bbox_1000: list[int] | None = None,
) -> dict[str, Any]:
    """Build Workflow B payload (Single Object Transparent Cutout) for gemini-nano-banana-3."""
    loc_hint = ""
    if bbox_1000 and len(bbox_1000) == 4:
        loc_hint = f" located around normalized coordinates [ymin={bbox_1000[0]}, xmin={bbox_1000[1]}, ymax={bbox_1000[2]}, xmax={bbox_1000[3]}]"
    prompt = (
        f"Extract ONLY the '{object_label}'{loc_hint} isolated on a transparent background, "
        "preserving original 16:9 canvas position."
    )
    payload = {
        "model": NANO_BANANA_MODEL_ID,
        "input": [
            {"type": "text", "text": prompt},
            {
                "type": "image",
                "data": _encode_file_b64(slide_png_path),
                "mime_type": "image/png",
            },
        ],
        "response_format": {
            "type": "image",
            "background": "transparent",
            "mime_type": "image/png",
            "image_size": "2K",
        },
    }
    assert_no_banned_params(payload)
    return payload


def build_hard_mask_inpaint_payload(
    slide_png_path: str | Path,
    mask_png_path: str | Path,
) -> dict[str, Any]:
    """Build Workflow C payload (Binary Hard Mask Inpainting) for gemini-nano-banana-3."""
    prompt = (
        "Using the provided binary hard mask (white=255 regions to erase, black=0 regions to preserve 100% untouched), "
        "cleanly remove all masked text and illustrations and seamlessly reconstruct the underlying slide background texture and colors."
    )
    payload = {
        "model": NANO_BANANA_MODEL_ID,
        "input": [
            {"type": "text", "text": prompt},
            {
                "type": "image",
                "data": _encode_file_b64(slide_png_path),
                "mime_type": "image/png",
            },
            {
                "type": "image",
                "data": _encode_file_b64(mask_png_path),
                "mime_type": "image/png",
            },
        ],
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": _image_aspect(slide_png_path),
            "image_size": "2K",
        },
    }
    assert_no_banned_params(payload)
    return payload


def build_svg_layering_payload(slide_png_path: str | Path) -> dict[str, Any]:
    """Build Workflow D payload (Editable Layered SVG) for gemini-nano-banana-3 (no masks)."""
    payload = {
        "model": NANO_BANANA_MODEL_ID,
        "contents": [
            "Convert this 16:9 presentation slide into a clean, editable layered SVG preserving layout and illustrations.",
            {
                "inline_data": {
                    "mime_type": "image/png",
                    "data": _encode_file_b64(slide_png_path),
                }
            },
        ],
        "config": {"image_config": {"task": "SVG_LAYERING"}},
    }
    assert_no_banned_params(payload)
    return payload


def _extract_images_from_interaction_result(result: Any) -> list[bytes]:
    """Extract ALL model_output images from result.steps (supports direct data, parts, inline_data, outputs)."""
    images: list[bytes] = []

    def _append_raw(raw: Any) -> None:
        if not raw:
            return
        if isinstance(raw, bytes):
            images.append(raw)
        elif isinstance(raw, str):
            images.append(base64.b64decode(raw))

    steps = getattr(result, "steps", None)
    if steps:
        for step in steps:
            step_type = getattr(step, "type", None) or (step.get("type") if isinstance(step, dict) else None)
            if step_type != "model_output":
                continue

            found_in_step = False
            for attr in ("data", "image_bytes", "bytes", "content"):
                val = getattr(step, attr, None) if not isinstance(step, dict) else step.get(attr)
                if val:
                    _append_raw(val)
                    found_in_step = True
                    break
            if found_in_step:
                continue

            # Check nested parts / outputs / inline_data
            for container_name in ("parts", "outputs"):
                items = (
                    getattr(step, container_name, None)
                    if not isinstance(step, dict)
                    else step.get(container_name)
                ) or []
                for item in items:
                    inline = getattr(item, "inline_data", None) if not isinstance(item, dict) else item.get("inline_data")
                    if inline is not None:
                        idata = getattr(inline, "data", None) if not isinstance(inline, dict) else inline.get("data")
                        _append_raw(idata)
                        continue
                    pdata = getattr(item, "data", None) if not isinstance(item, dict) else item.get("data")
                    _append_raw(pdata)

    # Fallback if single-output endpoint populated result.output_image
    if not images:
        out_img = getattr(result, "output_image", None)
        if out_img:
            if isinstance(out_img, (bytes, str)):
                _append_raw(out_img)
            elif hasattr(out_img, "data"):
                _append_raw(out_img.data)

    return images


def scan_slide_with_gemini(slide_png_path: str | Path, api_key: str) -> dict[str, Any]:
    """Use gemini-3.8-flash to detect text blocks and movable illustration objects with 0-1000 bboxes."""
    from google.genai import types

    client = create_genai_client(api_key)
    img_bytes = Path(slide_png_path).read_bytes()

    instruction = (
        "你是專為台灣老師設計的簡報與文件版面結構分析師。請分析這張圖片，找出：\n"
        "1. 所有主要的「文字區塊」(text_edits)：包含標題、副標題、內文重點，回傳 0~1000 正規化座標 [ymin, xmin, ymax, xmax]、"
        "原始繁體中文文字 old_text（同時填入 new_text）、字體風格 font_family（偏向楷書/標楷體請填 \"DFKai-SB\"，其餘一律填 \"Microsoft JhengHei\"）、"
        "預估字級 font_pt (10~54)、是否粗體 bold、主要文字色碼 color_hex (如 #0F172A)、對齊方式 align (left/center/right)。\n"
        "2. 所有適合抽離成獨立動畫圖層的「插圖或圖示物件」(extracted_objects)：給予清楚的繁體中文名稱 label (例如「葉綠體插圖」「太陽圖示」) 與精準 0~1000 座標 [ymin, xmin, ymax, xmax]。\n"
        "請只回傳純 JSON，格式嚴格如下：\n"
        '{"text_edits": [{"id": "t1", "bbox_1000": [100, 80, 190, 600], "old_text": "...", "new_text": "...", "erase_only": false, "font_family": "Microsoft JhengHei", "font_pt": 36, "bold": true, "color_hex": "#0F172A", "align": "left"}], '
        '"extracted_objects": [{"id": "obj1", "label": "插圖名稱", "selected": true, "is_full_canvas_layer": true, "bbox_1000": [300, 600, 800, 920]}]}'
    )

    resp = client.models.generate_content(
        model=VISION_MODEL_ID,
        contents=[
            instruction,
            types.Part.from_bytes(data=img_bytes, mime_type="image/png"),
        ],
    )
    raw_text = getattr(resp, "text", "") or ""
    parsed = _extract_json_from_text(raw_text)

    text_edits: list[TextEdit] = []
    for i, te in enumerate(parsed.get("text_edits", []), start=1):
        old_t = str(te.get("old_text", ""))
        raw_fam = str(te.get("font_family", "Microsoft JhengHei"))
        fam = "DFKai-SB" if ("kai" in raw_fam.lower() or "標楷" in raw_fam) else "Microsoft JhengHei"
        text_edits.append(
            TextEdit(
                id=str(te.get("id") or f"t{i}"),
                bbox_1000=te.get("bbox_1000", [100, 100, 200, 500]),
                old_text=old_t,
                new_text=str(te.get("new_text") or old_t),
                erase_only=bool(te.get("erase_only", False)),
                font_family=fam,
                font_pt=int(te.get("font_pt", 24)),
                bold=bool(te.get("bold", False)),
                color_hex=str(te.get("color_hex", "#1E293B")),
                align=str(te.get("align", "left")) if te.get("align") in ("left", "center", "right") else "left",
            )
        )

    extracted_objects: list[ExtractedObject] = []
    for i, obj in enumerate(parsed.get("extracted_objects", []), start=1):
        extracted_objects.append(
            ExtractedObject(
                id=str(obj.get("id") or f"obj{i}"),
                label=str(obj.get("label") or f"插圖物件 {i}"),
                selected=bool(obj.get("selected", True)),
                is_full_canvas_layer=True,
                bbox_1000=obj.get("bbox_1000", [300, 550, 800, 900]),
            )
        )

    return {
        "source": VISION_MODEL_ID,
        "text_edits": [t.model_dump() for t in text_edits],
        "extracted_objects": [o.model_dump() for o in extracted_objects],
    }


def _group_ocr_lines_into_blocks(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group adjacent lines that share format (font_family, similar size & color) and are close vertically."""
    if not lines:
        return []
    from app.engines.ocr_engine import _color_distance

    sorted_lines = sorted(lines, key=lambda r: (r["bbox_1000"][0], r["bbox_1000"][1]))
    groups: list[list[dict[str, Any]]] = []

    for ln in sorted_lines:
        placed = False
        ly1, lx1, ly2, lx2 = ln["bbox_1000"]
        lh = max(1, ly2 - ly1)

        for grp in reversed(groups):
            prev = grp[-1]
            py1, px1, py2, px2 = prev["bbox_1000"]
            ph = max(1, py2 - py1)
            v_gap = ly1 - py2
            same_col_x = abs(lx1 - px1) <= 65 and not (lx2 < px1 or lx1 > px2)
            close_vert = -6 <= v_gap <= max(ph, lh) * 1.15
            size_diff = abs(ln["font_pt"] - prev["font_pt"]) / max(ln["font_pt"], prev["font_pt"], 1)
            col_diff = _color_distance(ln["color_hex"], prev["color_hex"])
            same_font = ln["font_family"] == prev["font_family"]

            if same_col_x and close_vert and size_diff < 0.22 and col_diff < 55.0 and same_font:
                grp.append(ln)
                placed = True
                break
        if not placed:
            groups.append([ln])

    blocks: list[dict[str, Any]] = []
    for grp in groups:
        y1 = min(r["bbox_1000"][0] for r in grp)
        x1 = min(r["bbox_1000"][1] for r in grp)
        y2 = max(r["bbox_1000"][2] for r in grp)
        x2 = max(r["bbox_1000"][3] for r in grp)
        avg_pt = int(round(sum(r["font_pt"] for r in grp) / len(grp)))
        kai_votes = sum(1 for r in grp if r["font_family"] == "DFKai-SB")
        fam = "DFKai-SB" if kai_votes > len(grp) / 2 else "Microsoft JhengHei"
        blocks.append(
            {
                "bbox_1000": [y1, x1, y2, x2],
                "text": "\n".join(r["text"] for r in grp),
                "font_family": fam,
                "font_pt": avg_pt,
                "bold": bool(grp[0].get("bold", False)),
                "color_hex": grp[0].get("color_hex", "#0F172A"),
                "align": grp[0].get("align", "left"),
            }
        )
    return blocks


def scan_slide_local_heuristic(
    slide_png_path: str | Path,
    page: int,
    is_demo_project: bool = False,
    pdf_path: Path | None = None,
    has_native_text: bool = False,
    page_height_in: float = 7.5,
) -> dict[str, Any]:
    """Zero-API local slide analyzer:
    - Uses demo preset metadata for built-in Photosynthesis demo slides
    - For all other PDFs/PPTX/images/A4 scans: runs REAL native PDF text extraction or Windows WinRT
      zh-Hant-TW OCR so every detected text block is pre-filled with actual detected text, font family
      (微軟正黑體 / 標楷體), color, and font size — plus masks text out before illustration detection!"""
    if is_demo_project:
        presets = get_demo_slide_presets()
        if page in presets:
            return {
                "source": "local_demo_preset",
                "text_edits": presets[page]["text_edits"],
                "extracted_objects": presets[page]["extracted_objects"],
            }

    from app.engines.mask_engine import bbox_1000_to_px
    from app.engines.ocr_engine import _extract_native_pdf_lines, extract_full_page_ocr_lines

    slide_p = Path(slide_png_path)
    bgr = read_image_cv2(slide_p, cv2.IMREAD_COLOR)
    h, w = bgr.shape[:2]

    # 1. Extract REAL text blocks with detected text & styles
    raw_lines: list[dict[str, Any]] = []
    source_name = "local_winrt_ocr"
    if pdf_path is not None and has_native_text:
        raw_lines = _extract_native_pdf_lines(pdf_path, page, [0, 0, 1000, 1000])
        if raw_lines:
            source_name = "pdf_text_layer"

    if not raw_lines:
        raw_lines = extract_full_page_ocr_lines(slide_p, page_height_in=page_height_in)

    grouped_blocks = _group_ocr_lines_into_blocks(raw_lines)
    texts: list[dict[str, Any]] = []
    for t_idx, blk in enumerate(grouped_blocks[:24], start=1):
        txt_val = (blk.get("text") or "").strip()
        if not txt_val:
            continue
        texts.append(
            TextEdit(
                id=f"t{t_idx}",
                bbox_1000=blk["bbox_1000"],
                old_text=txt_val,
                new_text=txt_val,
                erase_only=False,
                font_family=blk.get("font_family", "Microsoft JhengHei"),
                font_pt=int(blk.get("font_pt", 20)),
                bold=bool(blk.get("bold", False)),
                color_hex=str(blk.get("color_hex", "#0F172A")),
                align=blk.get("align", "left") if blk.get("align") in ("left", "center", "right") else "left",
            ).model_dump()
        )

    # 2. Detect colorful illustration objects while masking out detected text regions so colored titles aren't misflagged
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    sat_mask = (hsv[:, :, 1] > 65).astype(np.uint8) * 255
    for te in texts:
        tx1, ty1, tx2, ty2 = bbox_1000_to_px(te["bbox_1000"], w, h, padding_px=6)
        sat_mask[ty1:ty2, tx1:tx2] = 0

    sat_mask = cv2.morphologyEx(sat_mask, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    contours, _ = cv2.findContours(sat_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    objects: list[dict[str, Any]] = []
    idx = 1
    for cnt in sorted(contours, key=cv2.contourArea, reverse=True):
        x, y, bw, bh = cv2.boundingRect(cnt)
        area_ratio = (bw * bh) / float(w * h)
        if area_ratio < 0.015 or area_ratio > 0.45:
            continue
        objects.append(
            ExtractedObject(
                id=f"obj{idx}",
                label=f"偵測插圖 {idx}",
                selected=True,
                is_full_canvas_layer=False,
                bbox_1000=px_to_bbox_1000(x, y, x + bw, y + bh, w, h),
            ).model_dump()
        )
        idx += 1
        if idx > 5:
            break

    return {
        "source": source_name,
        "text_edits": texts,
        "extracted_objects": objects,
    }


def run_api_multi_layer(
    slide_png_path: str | Path,
    out_dir: str | Path,
    page: int,
    api_key: str,
    extra_notes: str = "",
) -> dict[str, Any]:
    """Execute Workflow A (Multi-Layer Decomposition) via gemini-nano-banana-3."""
    client = create_genai_client(api_key)
    payload = build_multi_layer_payload(slide_png_path, extra_notes=extra_notes)
    result = client.interactions.create(**payload)
    images = _extract_images_from_interaction_result(result)
    if not images:
        raise RuntimeError("gemini-nano-banana-3 未回傳任何圖層影像，請檢查配額或圖片格式。")

    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)

    bg_path = out_p / f"page_{page:02d}_bg.png"
    bg_path.write_bytes(images[0])

    fg_paths: list[Path] = []
    for idx, img_bytes in enumerate(images[1:], start=1):
        fg_p = out_p / f"p{page}_layer{idx}_raw.png"
        fg_p.write_bytes(img_bytes)
        fg_paths.append(fg_p)

    return {"clean_bg_path": bg_path, "foreground_raw_paths": fg_paths}


def run_api_hard_mask_inpaint(
    slide_png_path: str | Path,
    mask_png_path: str | Path,
    out_bg_path: str | Path,
    api_key: str,
) -> Path:
    """Execute Workflow C (Binary Hard Mask Inpainting) via gemini-nano-banana-3."""
    client = create_genai_client(api_key)
    payload = build_hard_mask_inpaint_payload(slide_png_path, mask_png_path)
    result = client.interactions.create(**payload)
    images = _extract_images_from_interaction_result(result)
    if not images:
        raise RuntimeError("硬遮罩擦除補背景未回傳影像。")
    out_p = Path(out_bg_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(images[0])
    return out_p


def run_api_single_object_cutout(
    slide_png_path: str | Path,
    object_label: str,
    bbox_1000: list[int],
    out_raw_path: str | Path,
    api_key: str,
) -> Path:
    """Execute Workflow B (Single Object Transparent Cutout) via gemini-nano-banana-3."""
    client = create_genai_client(api_key)
    payload = build_single_object_cutout_payload(slide_png_path, object_label, bbox_1000)
    result = client.interactions.create(**payload)
    images = _extract_images_from_interaction_result(result)
    if not images:
        raise RuntimeError(f"物件「{object_label}」去背抽離未回傳影像。")
    out_p = Path(out_raw_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(images[0])
    return out_p


def _describe_text_edit_instruction_for_gemini(te: TextEdit) -> str:
    """Build precision Nano Banana 3.0 prompt clause according to edit_mode (gemini_render / overlay / erase_only)."""
    pos_zh = _describe_position_zh(te.bbox_1000)
    mode = getattr(te, "edit_mode", "erase_only" if te.erase_only else "overlay")
    font_zh = "標楷體（楷書筆觸）" if te.font_family == "DFKai-SB" else "微軟正黑體（無襯線黑體）"
    if mode == "gemini_render":
        return (
            f"- 紫框「AI改字 {te.id.upper()}」（位於{pos_zh}）：請直接辨識第一張原圖中該紫框內的原始文字與字體效果，"
            f"在完全相同的位置無縫改寫為「{te.new_text}」；必須 100% 沿用原本文字的字型風格（參考原字或{font_zh}）、"
            f"筆畫粗細、文字顏色、外框／陰影／漸層質感、字距與基線對齊，使其與前後未改動文字及原本紙張／背景質感渾然一體！"
        )
    if mode == "erase_only" or te.erase_only:
        return (
            f"- 紅框「刪字留白 {te.id.upper()}」（位於{pos_zh}）：將原本文字完全移除，無縫還原周圍原本的紙張底色、卡片色塊與掃描顆粒，保持空白。"
        )
    return (
        f"- 藍框「擦除 {te.id.upper()}」（位於{pos_zh}）：將原本文字移除並補齊乾淨背景（後續將疊加可編輯文字框）。"
    )


def build_seamless_text_edit_payload(
    slide_png_path: str | Path,
    guide_png_path: str | Path,
    slide: SlideData,
) -> dict[str, Any]:
    """Build Nano Banana 3.0 seamless scanned-document / stylized-text replacement payload (zero banned params)."""
    edit_lines: list[str] = []
    for te in slide.text_edits:
        pos_zh = _describe_position_zh(te.bbox_1000)
        mode = getattr(te, "edit_mode", "erase_only" if te.erase_only else "overlay")
        font_zh = "標楷體（DFKai-SB 楷書筆觸）" if te.font_family == "DFKai-SB" else "微軟正黑體（無襯線黑體）"
        if mode == "erase_only" or te.erase_only:
            edit_lines.append(
                f"- 紅框 {te.id.upper()}（位於{pos_zh}）：將原文字完全刪除，無縫還原周圍原本的紙張底色與掃描顆粒，保持空白。"
            )
        else:
            edit_lines.append(
                f"- 框選 {te.id.upper()}（位於{pos_zh}）：直接辨識第一張原圖中該框內的原本文字與字型視覺效果，無縫改寫為「{te.new_text}」，"
                f"務必 100% 融合原本的字體風格（含{font_zh}或原藝術字筆觸）、字級比例、墨色／漸層／陰影、前後文基線對齊與掃描柔邊質感。"
            )

    prompt = (
        "請參考我上傳的兩張圖片：第一張是「原始圖片／掃描文件」，第二張是「標註輔助圖」。\n"
        "所有輸出像素與畫質必須 100% 來自第一張原始圖片，第二張標註輔助圖僅供定位區域，嚴禁在輸出保留任何彩色框線或編號標籤。\n"
        "請保持原圖所有未框選區域（包含背景底色、紙張掃描噪點、表格線、邊框與前後未改動的文字）100% 原封不動，僅對以下標示區域進行無縫重繪改字或空白擦除，讓改完的文字與原本前後效果完全融為一體：\n"
        + "\n".join(edit_lines)
    )
    aspect = closest_aspect_ratio(float(slide.width_in or 16), float(slide.height_in or 9))
    payload = {
        "model": NANO_BANANA_MODEL_ID,
        "input": [
            {"type": "text", "text": prompt},
            {"type": "image", "data": _encode_file_b64(slide_png_path), "mime_type": "image/png"},
            {"type": "image", "data": _encode_file_b64(guide_png_path), "mime_type": "image/png"},
        ],
        "response_format": {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": aspect,
            "image_size": "2K",
        },
    }
    assert_no_banned_params(payload)
    return payload


def run_api_seamless_text_edit(
    slide_png_path: str | Path,
    guide_png_path: str | Path,
    slide: SlideData,
    out_img_path: str | Path,
    api_key: str,
) -> Path:
    """Execute Nano Banana 3.0 seamless scanned-document text replacement."""
    client = create_genai_client(api_key)
    payload = build_seamless_text_edit_payload(slide_png_path, guide_png_path, slide)
    result = client.interactions.create(**payload)
    images = _extract_images_from_interaction_result(result)
    if not images:
        raise RuntimeError("Nano Banana 3 無縫改字未回傳影像。")
    out_p = Path(out_img_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(images[0])
    return out_p


def run_api_svg_layering(
    slide_png_path: str | Path,
    out_svg_path: str | Path,
    api_key: str,
) -> Path:
    """Execute Workflow D (Editable Layered SVG) via gemini-nano-banana-3."""
    client = create_genai_client(api_key)
    payload = build_svg_layering_payload(slide_png_path)
    resp = client.models.generate_content(
        model=payload["model"],
        contents=payload["contents"],
        config=payload["config"],
    )
    svg_text = getattr(resp, "text", "") or ""
    if "<svg" not in svg_text.lower():
        raise RuntimeError("SVG_LAYERING 未回傳有效 SVG 內容。")
    m = re.search(r"(<svg[\s\S]*?</svg>)", svg_text, flags=re.IGNORECASE)
    if m:
        svg_text = m.group(1)
    return write_text_utf8(out_svg_path, svg_text)


def _describe_position_zh(bbox_1000: list[int]) -> str:
    """Convert normalized [ymin, xmin, ymax, xmax] into natural Traditional Chinese spatial phrasing."""
    ymin, xmin, ymax, xmax = bbox_1000
    cy = (ymin + ymax) / 2.0
    cx = (xmin + xmax) / 2.0

    v_pos = "上方" if cy < 360 else ("下方" if cy > 640 else "中央")
    h_pos = "左側" if cx < 360 else ("右側" if cx > 640 else "中央")

    if v_pos == "中央" and h_pos == "中央":
        return "畫面正中央"
    if v_pos == "中央":
        return f"畫面{h_pos}中央"
    if h_pos == "中央":
        return f"畫面正{v_pos}"
    return f"畫面{h_pos[0]}{v_pos}"


def generate_zero_api_prompts(slide: SlideData) -> dict[str, Any]:
    """Mode B: Nano Banana 3.0 One-Shot Multi-Layer Prompt FIRST, plus optional single-item fallback prompts."""
    selected_objs = [o for o in slide.extracted_objects if o.selected]

    gemini_render_edits = [te for te in slide.text_edits if te.edit_mode == "gemini_render"]
    overlay_or_erase_edits = [te for te in slide.text_edits if te.edit_mode != "gemini_render"]

    text_desc_parts: list[str] = []
    for te in overlay_or_erase_edits:
        pos_zh = _describe_position_zh(te.bbox_1000)
        box_color = "紅框" if te.erase_only else "藍框"
        snippet = (te.old_text or "").replace("\n", " ").strip()
        if len(snippet) > 18:
            snippet = snippet[:18] + "…"
        if snippet and snippet != "手動框選文字區":
            text_desc_parts.append(f"{box_color} {te.id.upper()}（{pos_zh}文字「{snippet}」）")
        else:
            text_desc_parts.append(f"{box_color} {te.id.upper()}（{pos_zh}文字區域）")

    obj_desc_parts: list[str] = []
    for o in selected_objs:
        pos_zh = _describe_position_zh(o.bbox_1000)
        obj_desc_parts.append(f"綠框 {o.id.upper()}（{pos_zh}的「{o.label}」）")

    # 1. PRIMARY HERO PROMPT: Nano Banana 3.0 One-Shot Multi-Layer Decomposition!
    layer_lines: list[str] = []
    erase_targets = text_desc_parts + obj_desc_parts
    if erase_targets:
        erase_clause = "，徹底移除以下擦除與抽離區域（" + "、".join(erase_targets) + "）並自然補齊背景底色與紋理"
    else:
        erase_clause = "，保持背景與未標記區域 100% 原貌" if gemini_render_edits else "，徹底移除畫面上需要替換的文字與主要前景插圖並補齊背景"

    rewrite_clause = ""
    if gemini_render_edits:
        rw_parts = [
            f"紫框「AI改字 {te.id.upper()}」（{_describe_position_zh(te.bbox_1000)}）直接依原圖字型筆觸、顏色、質感與前後文基線無縫改寫為「{te.new_text}」"
            for te in gemini_render_edits
        ]
        rewrite_clause = "；同時針對紫框直接無縫改字：" + "；".join(rw_parts)

    layer_lines.append(
        f"1. 第 1 張圖（不透明乾淨底圖 Layer 0）：必須維持完全不透明（opaque）背景，以第一張原始圖片為基礎{erase_clause}{rewrite_clause}；"
        "未標記區域 100% 保持原貌，嚴禁殘留任何彩色標註框線或編號標籤。"
    )

    if selected_objs:
        for idx, obj in enumerate(selected_objs, start=2):
            pos_zh = _describe_position_zh(obj.bbox_1000)
            layer_lines.append(
                f"{idx}. 第 {idx} 張圖（透明背景前景物件：{obj.label}）：只單獨擷取標註輔助圖中綠框「{obj.id.upper()}」、位於{pos_zh}的「{obj.label}」，"
                "輸出為完全透明背景（true transparent alpha PNG）的 16:9 圖層；"
                "務必鎖定該物件原本在 16:9 畫布中的精準座標與大小（不可放大、不可移到畫面中央、不可裁切畫布），物件以外區域皆為完全透明，並徹底去除標註框線與無關文字。"
            )
    else:
        layer_lines.append(
            "2. 第 2 張圖起（各個獨立透明背景前景物件）：請自動將畫面中每個主要插圖／圖示各自獨立輸出一張完全透明背景（true transparent alpha PNG）的 16:9 圖層，"
            "每張圖只包含單一物件，且務必鎖定該物件在原圖中的精準座標與大小（不可放大、不可移到中央、不可裁切畫布），方便直接匯入簡報製作動畫。"
        )

    has_marks = bool(slide.text_edits or selected_objs)
    ref_opening = (
        "請參考我上傳的兩張圖片：第一張是「原始簡報圖」，第二張是「標註輔助圖」。"
        "所有輸出圖層的畫質與像素內容必須 100% 來自第一張原始簡報圖，第二張標註輔助圖僅用來定位區域，嚴禁將任何藍色／綠色框線或文字標籤畫入輸出圖片中。"
        if has_marks
        else "請針對我上傳的這張 16:9 簡報圖片進行多圖層拆解。"
    )
    total_layers = 1 + max(1, len(selected_objs))
    one_shot_prompt = (
        f"{ref_opening}\n"
        f"請在本次回覆中，依序分別生成 {total_layers if selected_objs else '多'} 張互相對齊、相同 16:9 解析度的獨立 PNG 圖層（嚴禁將多個物件拼貼在同一張圖上）：\n"
        + "\n".join(layer_lines)
    )

    primary_step = {
        "step_id": "one_shot_multi_layer",
        "primary": True,
        "title": f"✨ 一段提示詞，一次產出第 {slide.page} 頁全部圖層（Nano Banana 3.0 推薦）",
        "target_type": "batch",
        "suggested_filename": f"全部圖層一起拖曳回傳即可",
        "upload_hint": (
            f"上傳至 Gemini：第 {slide.page} 頁原圖 ＋ 標註輔助圖（貼一次提示詞即可連續生出底圖＋所有物件！）"
            if has_marks
            else f"上傳至 Gemini：第 {slide.page} 頁原圖（貼一次提示詞，讓 Gemini 自動拆出底圖與所有物件！）"
        ),
        "return_hint": "下載 Gemini 產出的全部 PNG 後，直接「全選一次拖曳」到下方回傳區，系統會自動辨識哪張是底圖、哪張是哪個物件並精準對位！",
        "prompt": one_shot_prompt,
    }

    # 2. SEAMLESS TEXT EDIT PROMPT (for stylized art text, certificates, & scanned A4 PDFs!)
    seamless_step: dict[str, Any] | None = None
    if slide.text_edits:
        edit_bullets: list[str] = []
        for te in slide.text_edits:
            if te.edit_mode == "gemini_render":
                edit_bullets.append(_describe_text_edit_instruction_for_gemini(te))
            elif te.erase_only or te.edit_mode == "erase_only":
                edit_bullets.append(_describe_text_edit_instruction_for_gemini(te))
            else:
                # In seamless single-image rewrite mode, also rewrite overlay boxes seamlessly!
                pos_zh = _describe_position_zh(te.bbox_1000)
                font_zh = "標楷體" if te.font_family == "DFKai-SB" else "微軟正黑體"
                edit_bullets.append(
                    f"- 藍框 {te.id.upper()}（位於{pos_zh}）：直接辨識第一張原圖中框內的原始文字與字體效果，無縫改寫為「{te.new_text}」，"
                    f"完美融合原圖的字型風格（{font_zh}或原藝術字筆觸）、字色、字級、前後文基線對齊與背景／掃描質感。"
                )
        seamless_prompt = (
            "請參考我上傳的兩張圖片：第一張是「原始圖片／掃描文件」，第二張是「標註輔助圖」。\n"
            "所有畫質與像素細節必須 100% 來自第一張原始圖片，第二張標註輔助圖僅用來定位修改區域，嚴禁在輸出圖片中保留任何彩色框線或編號標籤。\n"
            "請 100% 保留原圖所有未框選區域（含底色、紙張質感、表格線與前後未改動文字），僅對以下標示區域進行無縫改字或空白擦除，讓新文字與原本前後視覺效果完全融合：\n"
            + "\n".join(edit_bullets)
        )
        seamless_step = {
            "step_id": "seamless_text_edit",
            "primary": False,
            "title": f"🎨 Gemini Banana 無縫改字融合（完美銜接原藝術字／掃描質感與前後文）",
            "target_type": "clean_bg",
            "suggested_filename": f"p{slide.page}_bg.png",
            "upload_hint": f"上傳至 Gemini：第 {slide.page} 頁原圖 ＋ 標註輔助圖（即使本機 OCR 辨識不完美的藝術字／亮色大字，Gemini 也能直接看原圖精準改寫！）",
            "return_hint": "把 Gemini 改好字的新圖拖回下方回傳區（標記「🎨 Gemini 無縫改字」的框不會重複疊字），再下載 PDF、PPT 或合併圖片！",
            "prompt": seamless_prompt,
        }

    # Prioritize seamless_text_edit whenever this is an A4/doc page OR user explicitly chose gemini_render with no selected objects!
    is_doc_text_mode = (
        slide.height_in > slide.width_in
        or (bool(gemini_render_edits) and not selected_objs)
        or (bool(slide.text_edits) and not selected_objs)
    )
    if seamless_step is not None and is_doc_text_mode:
        seamless_step["primary"] = True
        primary_step["primary"] = False
        hero_step = seamless_step
        extra_fallback = [primary_step]
    else:
        hero_step = primary_step
        extra_fallback = [seamless_step] if seamless_step is not None else []

    # 3. OPTIONAL SINGLE-ITEM FALLBACK PROMPTS (collapsed by default in UI for re-rolling a single layer)
    fallback_steps: list[dict[str, Any]] = list(extra_fallback)

    if erase_targets:
        bg_prompt = (
            f"請以我上傳的第一張「原始簡報圖」為基礎，對照第二張「標註輔助圖」中畫出方框標示的區域（{'、'.join(erase_targets)}）。\n"
            "請將上述被框選區域內的文字與插圖完全移除，無縫補齊原本的簡報背景底色與紋理，其餘未標記區域 100% 保持原貌，不要殘留框線或編號，輸出 16:9 高畫質 PNG。"
        )
    else:
        bg_prompt = (
            "請以我上傳的「原始簡報圖」為基礎，移除畫面中的文字與主要前景插圖，無縫補齊原本的簡報背景色塊與紋理，輸出 16:9 高畫質 PNG。"
        )

    fallback_steps.append(
        {
            "step_id": "clean_bg",
            "primary": False,
            "title": f"單獨重抽：第 {slide.page} 頁乾淨底圖",
            "target_type": "clean_bg",
            "suggested_filename": f"p{slide.page}_bg.png",
            "upload_hint": f"上傳至 Gemini：第 {slide.page} 頁原圖 ＋ 標註輔助圖",
            "return_hint": f"拖曳回傳至「乾淨底圖」或存成 p{slide.page}_bg.png 放入 watch_in",
            "prompt": bg_prompt,
        }
    )

    for idx, obj in enumerate(selected_objs, start=1):
        pos_zh = _describe_position_zh(obj.bbox_1000)
        obj_prompt = (
            f"請對照我上傳的「原始簡報圖」與「標註輔助圖」，只單獨擷取標註輔助圖中綠框「{obj.id.upper()}」、位於{pos_zh}的「{obj.label}」。\n"
            "請將該物件獨立輸出在完全透明背景（transparent background）的 16:9 高畫質 PNG 畫布上，"
            "完整保留物件原本在畫面中的相對位置、輪廓與色彩細節，並徹底去除背景、標註框線、文字與其他無關元素。"
        )
        fallback_steps.append(
            {
                "step_id": obj.id,
                "primary": False,
                "title": f"單獨重抽物件 {idx}：「{obj.label}」",
                "target_type": "object",
                "object_id": obj.id,
                "object_label": obj.label,
                "suggested_filename": f"p{slide.page}_{obj.id}.png",
                "upload_hint": f"上傳至 Gemini：第 {slide.page} 頁原圖 ＋ 標註輔助圖",
                "return_hint": f"拖曳回傳至物件「{obj.label}」或直接丟入批次區自動對位",
                "prompt": obj_prompt,
            }
        )

    return {
        "page": slide.page,
        "text_edit_count": len(slide.text_edits),
        "selected_object_count": len(selected_objs),
        "primary_step": hero_step,
        "steps": [hero_step, *fallback_steps],
    }
