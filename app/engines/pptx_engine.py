"""PowerPoint (.pptx) native layered assembler & PNG+SVG asset ZIP packager."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Sequence

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

from app.models import ProjectState

DEFAULT_FONT_NAME = "Microsoft JhengHei"  # 微軟正黑體


def _resolve_path(base_dir: Path, rel_or_abs: str | None) -> Path | None:
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    if p.is_absolute():
        return p if p.exists() else None
    candidate = base_dir / p
    return candidate if candidate.exists() else None


def _parse_hex_color(hex_str: str) -> RGBColor:
    cleaned = (hex_str or "#1E293B").strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(c * 2 for c in cleaned)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        cleaned = "1E293B"
    return RGBColor(int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _bbox_to_inches(
    bbox_1000: Sequence[int | float],
    slide_w_in: float,
    slide_h_in: float,
) -> tuple[float, float, float, float]:
    ymin, xmin, ymax, xmax = [float(v) for v in bbox_1000]
    left = (xmin / 1000.0) * slide_w_in
    top = (ymin / 1000.0) * slide_h_in
    width = max(0.05, ((xmax - xmin) / 1000.0) * slide_w_in)
    height = max(0.05, ((ymax - ymin) / 1000.0) * slide_h_in)
    return left, top, width, height


def _set_east_asian_font(run, font_name: str) -> None:
    """Explicitly set <a:ea typeface="..."/> so PowerPoint renders Traditional Chinese in 微軟正黑體."""
    rPr = run._r.get_or_add_rPr()
    for child in list(rPr):
        if child.tag.endswith("}ea"):
            rPr.remove(child)
    ea = OxmlElement("a:ea")
    ea.set("typeface", font_name)
    rPr.append(ea)


def _align_enum(align: str) -> PP_ALIGN:
    mapping = {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
    }
    return mapping.get((align or "left").lower(), PP_ALIGN.LEFT)


def build_pptx(
    project: ProjectState,
    base_dir: str | Path,
    out_pptx_path: str | Path,
) -> Path:
    """Assemble a 16:9 layered PowerPoint presentation.

    Layer order per slide (bottom -> top):
    1. Clean background image (clean_bg_img if available, else original_img), full bleed.
    2. Extracted transparent PNG objects placed at exact bbox_1000 with shape.name = obj.label.
    3. Genuine native editable PowerPoint TextBoxes for text_edits (erase_only=False)
       with Microsoft JhengHei font, exact size/color/bold/align, and zero excess margins.
    """
    root = Path(base_dir)
    out_p = Path(out_pptx_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    slide_w_in = float(project.slide_size_inches[0]) if len(project.slide_size_inches) >= 2 else 13.333
    slide_h_in = float(project.slide_size_inches[1]) if len(project.slide_size_inches) >= 2 else 7.5

    prs = Presentation()
    prs.slide_width = Inches(slide_w_in)
    prs.slide_height = Inches(slide_h_in)
    blank_layout = prs.slide_layouts[6]

    for slide_data in project.slides:
        slide = prs.slides.add_slide(blank_layout)

        clean_bg_path = _resolve_path(root, slide_data.clean_bg_img)
        orig_path = _resolve_path(root, slide_data.original_img)
        has_clean_bg = clean_bg_path is not None

        # Decide which text_edits should actually be emitted as native PPT TextBoxes (ZERO double-text guarantee!):
        # - If clean_bg_img exists: emit all overlay edits (skip erase_only & gemini_render).
        # - If clean_bg_img does NOT exist: ONLY emit edits the teacher actually modified (new_text != old_text),
        #   and automatically erase those modified / erase_only regions from original_img so they NEVER double-overlap!
        active_text_edits = []
        boxes_to_auto_erase: list[list[int]] = []

        for edit in slide_data.text_edits:
            is_erase = bool(edit.erase_only or edit.edit_mode == "erase_only")
            new_t = (edit.new_text or "").strip()
            old_t = (edit.old_text or "").strip()

            if has_clean_bg:
                if is_erase or edit.edit_mode == "gemini_render":
                    continue
                if new_t:
                    active_text_edits.append(edit)
            else:
                if is_erase:
                    boxes_to_auto_erase.append(edit.bbox_1000)
                    continue
                if new_t and new_t != old_t:
                    boxes_to_auto_erase.append(edit.bbox_1000)
                    active_text_edits.append(edit)

        # Layer 0: Clean background (or original slide with only modified/erased regions cleanly erased)
        bg_stream: io.BytesIO | None = None
        if clean_bg_path is not None:
            bg_stream = io.BytesIO(clean_bg_path.read_bytes())
        elif orig_path is not None:
            if boxes_to_auto_erase:
                from app.engines.compose_engine import _erase_regions_with_paper_grain
                from app.engines.image_io import read_image_pil

                orig_rgb = read_image_pil(orig_path, mode="RGB")
                erased_rgb = _erase_regions_with_paper_grain(orig_rgb, boxes_to_auto_erase, preserve_grain=False)
                bg_stream = io.BytesIO()
                erased_rgb.save(bg_stream, format="PNG")
                bg_stream.seek(0)
            else:
                bg_stream = io.BytesIO(orig_path.read_bytes())

        if bg_stream is not None:
            bg_pic = slide.shapes.add_picture(
                bg_stream,
                Inches(0),
                Inches(0),
                width=Inches(slide_w_in),
                height=Inches(slide_h_in),
            )
            bg_pic.name = f"背景底圖_第{slide_data.page}頁"

        # Layer 1: Independent movable transparent PNG object layers (only objects that are selected AND actually extracted!)
        for obj in slide_data.extracted_objects:
            if not obj.selected:
                continue
            obj_path = _resolve_path(root, obj.alpha_png)
            if obj_path is None:
                continue
            left, top, width, height = _bbox_to_inches(obj.bbox_1000, slide_w_in, slide_h_in)
            obj_stream = io.BytesIO(obj_path.read_bytes())
            pic = slide.shapes.add_picture(
                obj_stream,
                Inches(left),
                Inches(top),
                width=Inches(width),
                height=Inches(height),
            )
            pic.name = (obj.label or obj.id).strip() or obj.id

        # Layer 2: Genuine PowerPoint native editable TextBoxes (guaranteed zero overlap!)
        for edit in active_text_edits:
            text_val = (edit.new_text or "").strip()
            if not text_val:
                continue

            left, top, width, height = _bbox_to_inches(edit.bbox_1000, slide_w_in, slide_h_in)
            tx_box = slide.shapes.add_textbox(
                Inches(left),
                Inches(top),
                Inches(width),
                Inches(height),
            )
            tx_box.name = f"可編輯文字_{edit.id}"
            tf = tx_box.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.TOP
            tf.margin_left = 0
            tf.margin_right = 0
            tf.margin_top = 0
            tf.margin_bottom = 0

            lines = text_val.split("\n")
            rgb = _parse_hex_color(edit.color_hex)
            align = _align_enum(edit.align)
            font_name = edit.font_family or DEFAULT_FONT_NAME

            for idx, line in enumerate(lines):
                p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
                p.alignment = align
                p.space_before = Pt(0)
                p.space_after = Pt(2)
                run = p.add_run()
                run.text = line
                run.font.name = font_name
                run.font.size = Pt(max(8, int(edit.font_pt)))
                run.font.bold = bool(edit.bold)
                run.font.color.rgb = rgb
                _set_east_asian_font(run, font_name)

    buf = io.BytesIO()
    prs.save(buf)
    out_p.write_bytes(buf.getvalue())
    return out_p


def _safe_zip_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (name or "object").strip())
    return cleaned or "object"


def build_assets_zip(
    project: ProjectState,
    base_dir: str | Path,
    out_zip_path: str | Path,
) -> Path:
    """Package all clean backgrounds, transparent object PNGs, and SVG vector files into a ZIP."""
    root = Path(base_dir)
    out_p = Path(out_zip_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Include schema JSON
        zf.writestr(
            "project_schema.json",
            project.model_dump_json(indent=2).encode("utf-8"),
        )
        for slide in project.slides:
            folder = f"page_{slide.page:02d}"
            orig = _resolve_path(root, slide.original_img)
            if orig:
                zf.writestr(f"{folder}/00_原圖_page_{slide.page:02d}.png", orig.read_bytes())

            bg = _resolve_path(root, slide.clean_bg_img)
            if bg:
                zf.writestr(f"{folder}/01_乾淨底圖_page_{slide.page:02d}.png", bg.read_bytes())

            svg_master = _resolve_path(root, slide.svg_master)
            if svg_master:
                zf.writestr(f"{folder}/02_分層總圖_page_{slide.page:02d}.svg", svg_master.read_bytes())

            for obj in slide.extracted_objects:
                safe_lbl = _safe_zip_name(obj.label or obj.id)
                alpha_p = _resolve_path(root, obj.alpha_png)
                if alpha_p:
                    zf.writestr(f"{folder}/png/{obj.id}_{safe_lbl}.png", alpha_p.read_bytes())
                vec_p = _resolve_path(root, obj.vector_svg)
                if vec_p:
                    zf.writestr(f"{folder}/svg/{obj.id}_{safe_lbl}.svg", vec_p.read_bytes())

    out_p.write_bytes(buf.getvalue())
    return out_p
