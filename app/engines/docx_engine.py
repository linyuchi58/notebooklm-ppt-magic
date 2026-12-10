"""High-Fidelity PDF / Scanned Document -> Editable Word (.docx) Reconstruction Engine.

Supports TWO layout modes:
1. `layout_mode="exact"` (DEFAULT — Adobe Acrobat / FineReader style 99% visual fidelity!):
   - Layer 0: Full-page clean background image anchored behind text (`behindDoc="1"`):
     * For native PDFs (e.g., certificates, designed docs): uses PyMuPDF text-only redaction
       (`PDF_REDACT_IMAGE_NONE` + `PDF_REDACT_LINE_ART_NONE`) so sidebars, logos, watermarks,
       and horizontal lines stay 100% crisp with ZERO text ghosting!
     * For scanned image PDFs: erases detected text with paper-grain-aware local inpainting,
       keeping stamps, borders, logos, and paper texture intact!
   - Layer 1: Extracted transparent PNG objects placed as movable floating Word images.
   - Layer 2: Every text block placed in an exact-coordinate, borderless, transparent
     DrawingML floating TextBox (`<wps:wsp>`) with exact font (微軟正黑體 / 標楷體), pt size,
     color, bold, alignment — preserving multi-column layouts & exact 1-to-1 page count!
   - Ruled tables (e.g., scanned exam sheets) are reconstructed as real editable `<w:tbl>` tables
     positioned cleanly at their exact coordinates!
2. `layout_mode="flow"`:
   - Classic flowing Word document (paragraphs + real Word tables in reading order without background graphics).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

import cv2
import numpy as np
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

try:
    import pymupdf as fitz
except ImportError:
    import fitz  # type: ignore

from app.engines.compose_engine import _erase_regions_with_paper_grain
from app.engines.image_io import ensure_parent, read_image_pil
from app.engines.mask_engine import px_to_bbox_1000
from app.engines.ocr_engine import (
    _clean_cjk_ocr_spaces,
    _extract_native_pdf_lines,
    _run_winrt_ocr_lines_on_image,
    extract_full_page_ocr_lines,
)
from app.models import ProjectState, SlideData, TextEdit

EMU_PER_INCH = 914400

NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"


def _set_run_font_tc(run, font_family: str, size_pt: int, bold: bool, color_hex: str) -> None:
    """Set both Latin and East Asian (w:eastAsia) font on a Word run so Windows Word renders TC cleanly."""
    fam = font_family or "Microsoft JhengHei"
    run.font.name = fam
    run.font.size = Pt(max(8, min(68, int(size_pt))))
    run.font.bold = bool(bold)

    cleaned = (color_hex or "#0F172A").strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            run.font.color.rgb = RGBColor(int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
        except ValueError:
            pass

    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:ascii"), fam)
    rFonts.set(qn("w:hAnsi"), fam)
    rFonts.set(qn("w:eastAsia"), fam)
    rFonts.set(qn("w:cs"), fam)


def _set_table_borders(table) -> None:
    """Apply crisp thin table borders matching traditional exam/worksheet tables."""
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        '<w:left w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        '<w:right w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="64748B"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="64748B"/>'
        "</w:tblBorders>"
    )
    tblPr.append(borders)


def _align_map(align: str) -> WD_ALIGN_PARAGRAPH:
    return {
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "left": WD_ALIGN_PARAGRAPH.LEFT,
    }.get((align or "left").lower(), WD_ALIGN_PARAGRAPH.LEFT)


def _clean_hex(hex_str: str) -> str:
    s = (hex_str or "#0F172A").strip().lstrip("#").upper()
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    return s if len(s) == 6 and all(c in "0123456789ABCDEF" for c in s) else "0F172A"


def _boxes_overlap_ratio(a: list[int], b: list[int]) -> float:
    ay1, ax1, ay2, ax2 = a
    by1, bx1, by2, bx2 = b
    iy1, ix1 = max(ay1, by1), max(ax1, bx1)
    iy2, ix2 = min(ay2, by2), min(ax2, bx2)
    inter = max(0, iy2 - iy1) * max(0, ix2 - ix1)
    area_a = max(1, (ay2 - ay1) * (ax2 - ax1))
    return inter / float(area_a)


def _cluster_1d(vals: list[int], tol: int = 18) -> list[int]:
    if not vals:
        return []
    vals = sorted(vals)
    clusters: list[list[int]] = [[vals[0]]]
    for v in vals[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [int(round(sum(c) / len(c))) for c in clusters]


def _detect_ruled_tables(
    img_rgb: Image.Image,
    page_ocr_lines: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Detect ruled rectangular tables in a page using OpenCV H/V line morphology."""
    gray = cv2.cvtColor(np.array(img_rgb, dtype=np.uint8), cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    bin_inv = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)

    horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, w // 22), 1))
    vert_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, h // 28)))

    horiz = cv2.morphologyEx(bin_inv, cv2.MORPH_OPEN, horiz_k, iterations=1)
    vert = cv2.morphologyEx(bin_inv, cv2.MORPH_OPEN, vert_k, iterations=1)
    grid = cv2.add(horiz, vert)
    grid = cv2.dilate(grid, np.ones((5, 5), np.uint8), iterations=1)

    all_words: list[dict[str, Any]] = []
    for ln in page_ocr_lines or []:
        for wd in ln.get("words") or []:
            all_words.append(wd)

    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tables: list[dict[str, Any]] = []

    for cnt in contours:
        tx, ty, tw, th = cv2.boundingRect(cnt)
        if tw < w * 0.25 or th < h * 0.06:
            continue
        if tw > w * 0.96 and th > h * 0.92:
            continue

        roi_h = horiz[ty : ty + th, tx : tx + tw]
        roi_v = vert[ty : ty + th, tx : tx + tw]

        row_proj = np.mean(roi_h > 0, axis=1)
        col_proj = np.mean(roi_v > 0, axis=0)

        row_ys = _cluster_1d(np.where(row_proj > 0.35)[0].tolist(), tol=max(10, th // 40))
        col_xs = _cluster_1d(np.where(col_proj > 0.35)[0].tolist(), tol=max(10, tw // 40))

        if len(row_ys) < 3 or len(col_xs) < 3:
            continue

        rows_data: list[list[dict[str, Any]]] = []
        for r_idx in range(len(row_ys) - 1):
            ry1, ry2 = ty + row_ys[r_idx], ty + row_ys[r_idx + 1]
            if ry2 - ry1 < 14:
                continue
            row_cells: list[dict[str, Any]] = []
            for c_idx in range(len(col_xs) - 1):
                cx1, cx2 = tx + col_xs[c_idx], tx + col_xs[c_idx + 1]
                if cx2 - cx1 < 14:
                    continue

                cell_wds = [
                    wd
                    for wd in all_words
                    if cx1 <= (wd["x1"] + wd["x2"]) * 0.5 <= cx2
                    and ry1 <= (wd["y1"] + wd["y2"]) * 0.5 <= ry2
                ]
                cell_wds.sort(key=lambda wd: (round(wd["y1"] / 20.0), wd["x1"]))
                cell_text = _clean_cjk_ocr_spaces(" ".join(wd["t"] for wd in cell_wds)).strip()

                if not cell_text:
                    pad = 8
                    if (cx2 - pad) > (cx1 + pad + 4) and (ry2 - pad) > (ry1 + pad + 4):
                        inner_gray = gray[ry1 + pad : ry2 - pad, cx1 + pad : cx2 - pad]
                        if float(np.mean(inner_gray < 170)) > 0.008:
                            cell_crop = img_rgb.crop((cx1 + pad, ry1 + pad, cx2 - pad, ry2 - pad))
                            cell_lines = _run_winrt_ocr_lines_on_image(cell_crop)
                            cell_text = "\n".join(ln["text"] for ln in cell_lines).strip()

                row_cells.append(
                    {
                        "text": cell_text,
                        "bbox_1000": px_to_bbox_1000(cx1, ry1, cx2, ry2, w, h),
                    }
                )
            if row_cells:
                rows_data.append(row_cells)

        if len(rows_data) >= 2 and len(rows_data[0]) >= 2:
            tables.append(
                {
                    "type": "table",
                    "bbox_1000": px_to_bbox_1000(tx, ty, tx + tw, ty + th, w, h),
                    "rows": rows_data,
                }
            )

    tables.sort(key=lambda t: t["bbox_1000"][0])
    return tables


def _apply_edits_to_text_items(
    items: list[dict[str, Any]],
    text_edits: list[TextEdit],
    has_clean_bg: bool = False,
) -> list[dict[str, Any]]:
    """Apply teacher's manual text_edits (replacements, gemini_render, & erase_only deletions) onto extracted items."""
    if not text_edits:
        return items

    used_edit_ids: set[str] = set()
    updated: list[dict[str, Any]] = []

    for item in items:
        if item["type"] == "table":
            for row in item["rows"]:
                for cell in row:
                    for te in text_edits:
                        if _boxes_overlap_ratio(cell["bbox_1000"], te.bbox_1000) > 0.45:
                            cell["text"] = "" if (te.erase_only or te.edit_mode == "erase_only") else (te.new_text or "")
                            cell["font_family"] = te.font_family
                            cell["font_pt"] = te.font_pt
                            cell["color_hex"] = te.color_hex
                            cell["bold"] = te.bold
                            used_edit_ids.add(te.id)
                            break
            updated.append(item)
            continue

        matched_te: TextEdit | None = None
        for te in text_edits:
            if (
                _boxes_overlap_ratio(item["bbox_1000"], te.bbox_1000) > 0.40
                or _boxes_overlap_ratio(te.bbox_1000, item["bbox_1000"]) > 0.45
            ):
                matched_te = te
                break

        if matched_te is not None:
            if matched_te.id in used_edit_ids:
                continue
            used_edit_ids.add(matched_te.id)
            if matched_te.erase_only or matched_te.edit_mode == "erase_only":
                continue
            # If Gemini already seamlessly rendered this text onto clean_bg_img, omit duplicate overlay textbox!
            if matched_te.edit_mode == "gemini_render" and has_clean_bg:
                continue
            updated.append(
                {
                    "type": "paragraph",
                    "bbox_1000": matched_te.bbox_1000,
                    "text": matched_te.new_text,
                    "font_pt": matched_te.font_pt,
                    "color_hex": matched_te.color_hex,
                    "bold": matched_te.bold,
                    "font_family": matched_te.font_family,
                    "align": matched_te.align,
                }
            )
        else:
            updated.append(item)

    for te in text_edits:
        if te.id not in used_edit_ids and not (te.erase_only or te.edit_mode == "erase_only"):
            if te.edit_mode == "gemini_render" and has_clean_bg:
                continue
            if (te.new_text or "").strip():
                updated.append(
                    {
                        "type": "paragraph",
                        "bbox_1000": te.bbox_1000,
                        "text": te.new_text,
                        "font_pt": te.font_pt,
                        "color_hex": te.color_hex,
                        "bold": te.bold,
                        "font_family": te.font_family,
                        "align": te.align,
                    }
                )

    updated.sort(key=lambda x: (x["bbox_1000"][0], x["bbox_1000"][1]))
    return updated


def _render_vector_textless_pdf_page(pdf_path: Path, page_num: int, target_long_edge: int = 2000) -> Image.Image | None:
    """Render a native PDF page with ALL text cleanly stripped while preserving 100% of
    vector sidebars, logos, watermarks, and lines!"""
    if not pdf_path.exists() or pdf_path.suffix.lower() != ".pdf":
        return None
    try:
        doc = fitz.open(stream=pdf_path.read_bytes(), filetype="pdf")
        try:
            if page_num < 1 or page_num > len(doc):
                return None
            page = doc[page_num - 1]
            page.add_redact_annot(page.rect, fill=False)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            )
            scale = target_long_edge / max(page.rect.width, page.rect.height, 1.0)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        finally:
            doc.close()
    except Exception:
        return None


def _add_anchored_picture(
    doc: Document,
    paragraph,
    img_bytes: bytes,
    left_emu: int,
    top_emu: int,
    width_emu: int,
    height_emu: int,
    doc_pr_id: int,
    name: str,
    behind_doc: bool = False,
    rel_height: int = 251658240,
) -> None:
    """Insert an exact-coordinate DrawingML anchored image into a Word paragraph."""
    rId, _image = doc.part.get_or_add_image(io.BytesIO(img_bytes))
    safe_name = xml_escape(name)
    behind_flag = "1" if behind_doc else "0"

    drawing_xml = f"""
    <w:drawing xmlns:w="{NS_W}" xmlns:wp="{NS_WP}" xmlns:a="{NS_A}" xmlns:pic="{NS_PIC}" xmlns:r="{NS_R}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{rel_height}" behindDoc="{behind_flag}" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{left_emu}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{top_emu}</wp:posOffset></wp:positionV>
        <wp:extent cx="{max(9144, width_emu)}" cy="{max(9144, height_emu)}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{doc_pr_id}" name="{safe_name}"/>
        <wp:cNvGraphicFramePr>
          <a:graphicFrameLocks noChangeAspect="0"/>
        </wp:cNvGraphicFramePr>
        <a:graphic>
          <a:graphicData uri="{NS_PIC}">
            <pic:pic>
              <pic:nvPicPr>
                <pic:cNvPr id="{doc_pr_id}" name="{safe_name}"/>
                <pic:cNvPicPr/>
              </pic:nvPicPr>
              <pic:blipFill>
                <a:blip r:embed="{rId}"/>
                <a:stretch><a:fillRect/></a:stretch>
              </pic:blipFill>
              <pic:spPr>
                <a:xfrm>
                  <a:off x="0" y="0"/>
                  <a:ext cx="{max(9144, width_emu)}" cy="{max(9144, height_emu)}"/>
                </a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
              </pic:spPr>
            </pic:pic>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """.strip()

    run = paragraph.add_run()
    run._r.append(parse_xml(drawing_xml))


def _add_floating_textbox(
    paragraph,
    left_emu: int,
    top_emu: int,
    width_emu: int,
    height_emu: int,
    doc_pr_id: int,
    name: str,
    inner_txbx_xml: str,
    rel_height: int = 251660288,
) -> None:
    """Insert an exact-coordinate, borderless, transparent DrawingML floating TextBox (`<wps:wsp>`)."""
    safe_name = xml_escape(name)
    w_emu = max(91440, width_emu)
    h_emu = max(45720, height_emu)

    drawing_xml = f"""
    <w:drawing xmlns:w="{NS_W}" xmlns:wp="{NS_WP}" xmlns:a="{NS_A}" xmlns:wps="{NS_WPS}">
      <wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{rel_height}" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
        <wp:simplePos x="0" y="0"/>
        <wp:positionH relativeFrom="page"><wp:posOffset>{max(0, left_emu)}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="page"><wp:posOffset>{max(0, top_emu)}</wp:posOffset></wp:positionV>
        <wp:extent cx="{w_emu}" cy="{h_emu}"/>
        <wp:effectExtent l="0" t="0" r="0" b="0"/>
        <wp:wrapNone/>
        <wp:docPr id="{doc_pr_id}" name="{safe_name}"/>
        <wp:cNvGraphicFramePr/>
        <a:graphic>
          <a:graphicData uri="{NS_WPS}">
            <wps:wsp>
              <wps:cNvSpPr txBox="1"/>
              <wps:spPr>
                <a:xfrm>
                  <a:off x="0" y="0"/>
                  <a:ext cx="{w_emu}" cy="{h_emu}"/>
                </a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
                <a:noFill/>
                <a:ln><a:noFill/></a:ln>
              </wps:spPr>
              <wps:txbx>
                <w:txbxContent>
                  {inner_txbx_xml}
                </w:txbxContent>
              </wps:txbx>
              <wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t" anchorCtr="0">
                <a:spAutoFit/>
              </wps:bodyPr>
            </wps:wsp>
          </a:graphicData>
        </a:graphic>
      </wp:anchor>
    </w:drawing>
    """.strip()

    run = paragraph.add_run()
    run._r.append(parse_xml(drawing_xml))


def _build_paragraph_xml(
    text: str,
    font_family: str,
    font_pt: int,
    bold: bool,
    color_hex: str,
    align: str = "left",
) -> str:
    fam = xml_escape(font_family or "Microsoft JhengHei")
    sz_half_pt = max(16, min(144, int(round(font_pt)) * 2))
    col = _clean_hex(color_hex)
    jc = align if align in ("left", "center", "right") else "left"
    bold_xml = "<w:b/><w:bCs/>" if bold else ""

    p_parts: list[str] = []
    for line in (text or "").split("\n"):
        escaped_line = xml_escape(line)
        p_parts.append(
            f'<w:p>'
            f'<w:pPr><w:spacing w:before="0" w:after="0" w:line="264" w:lineRule="auto"/><w:jc w:val="{jc}"/></w:pPr>'
            f'<w:r>'
            f'<w:rPr>'
            f'<w:rFonts w:ascii="{fam}" w:hAnsi="{fam}" w:eastAsia="{fam}" w:cs="{fam}"/>'
            f'{bold_xml}'
            f'<w:color w:val="{col}"/>'
            f'<w:sz w:val="{sz_half_pt}"/><w:szCs w:val="{sz_half_pt}"/>'
            f'<w:lang w:val="en-US" w:eastAsia="zh-TW"/>'
            f'</w:rPr>'
            f'<w:t xml:space="preserve">{escaped_line}</w:t>'
            f'</w:r>'
            f'</w:p>'
        )
    return "\n".join(p_parts)


def _build_table_xml(
    rows: list[list[dict[str, Any]]],
    table_width_twips: int,
    default_font_family: str = "DFKai-SB",
) -> str:
    num_cols = max(1, max(len(r) for r in rows))
    col_w = max(400, table_width_twips // num_cols)
    grid_cols = "".join(f'<w:gridCol w:w="{col_w}"/>' for _ in range(num_cols))

    tr_xmls: list[str] = []
    for r_i, row_cells in enumerate(rows):
        tc_xmls: list[str] = []
        for c_i in range(num_cols):
            cell_data = row_cells[c_i] if c_i < len(row_cells) else {"text": ""}
            p_xml = _build_paragraph_xml(
                text=cell_data.get("text", ""),
                font_family=cell_data.get("font_family", default_font_family),
                font_pt=int(cell_data.get("font_pt", 11)),
                bold=bool(cell_data.get("bold", r_i == 0)),
                color_hex=cell_data.get("color_hex", "#0F172A"),
                align="center" if r_i == 0 else "left",
            )
            tc_xmls.append(
                f'<w:tc>'
                f'<w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/>'
                f'<w:tcMar><w:top w:w="60" w:type="dxa"/><w:bottom w:w="60" w:type="dxa"/>'
                f'<w:left w:w="90" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tcMar></w:tcPr>'
                f'{p_xml}'
                f'</w:tc>'
            )
        tr_xmls.append(f'<w:tr>{"".join(tc_xmls)}</w:tr>')

    return (
        f'<w:tbl>'
        f'<w:tblPr>'
        f'<w:tblW w:w="{table_width_twips}" w:type="dxa"/>'
        f'<w:tblBorders>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        f'<w:left w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        f'<w:right w:val="single" w:sz="6" w:space="0" w:color="334155"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="64748B"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="64748B"/>'
        f'</w:tblBorders>'
        f'</w:tblPr>'
        f'<w:tblGrid>{grid_cols}</w:tblGrid>'
        f'{"".join(tr_xmls)}'
        f'</w:tbl>'
    )


def _extract_page_items(
    slide: SlideData,
    img_path: Path,
    img_rgb: Image.Image,
    pdf_path: Path | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Return (tables, text_items_before_edits, used_native_pdf_text)."""
    native_lines: list[dict[str, Any]] = []
    if pdf_path is not None and slide.has_native_text:
        native_lines = _extract_native_pdf_lines(pdf_path, slide.page, [0, 0, 1000, 1000])

    if native_lines:
        tables = _detect_ruled_tables(img_rgb, page_ocr_lines=None)
        items: list[dict[str, Any]] = list(tables)
        for ln in native_lines:
            if any(_boxes_overlap_ratio(ln["bbox_1000"], t["bbox_1000"]) > 0.50 for t in tables):
                continue
            items.append({"type": "paragraph", **ln})
        return tables, items, True

    ocr_lines = extract_full_page_ocr_lines(img_path, page_height_in=slide.height_in)
    tables = _detect_ruled_tables(img_rgb, page_ocr_lines=ocr_lines)
    items = list(tables)
    for ln in ocr_lines:
        if any(_boxes_overlap_ratio(ln["bbox_1000"], t["bbox_1000"]) > 0.45 for t in tables):
            continue
        items.append(
            {
                "type": "paragraph",
                "bbox_1000": ln["bbox_1000"],
                "text": ln["text"],
                "font_pt": ln["font_pt"],
                "color_hex": ln["color_hex"],
                "bold": ln["bold"],
                "font_family": ln["font_family"],
                "align": ln["align"],
            }
        )
    return tables, items, False


def build_docx(
    project: ProjectState,
    base_dir: str | Path,
    out_docx_path: str | Path,
    layout_mode: Literal["exact", "flow"] = "exact",
) -> Path:
    """Reconstruct an editable Word (.docx) document from PDF / scanned pages.

    - layout_mode="exact" (default): 99% visual fidelity — full-bleed clean background behind text
      (preserving purple sidebars, logos, watermarks, lines!) + exact-coordinate transparent floating
      editable TextBoxes & Tables so 1 PDF page = 1 exact Word page!
    - layout_mode="flow": Plain flowing paragraphs & tables in reading order without background image.
    """
    root = Path(base_dir)
    out_p = ensure_parent(out_docx_path)
    doc = Document()

    first_slide = project.slides[0] if project.slides else None
    w_in = float(first_slide.width_in if first_slide else project.slide_size_inches[0])
    h_in = float(first_slide.height_in if first_slide else project.slide_size_inches[1])

    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if w_in > h_in else WD_ORIENT.PORTRAIT
    section.page_width = Inches(w_in)
    section.page_height = Inches(h_in)

    if layout_mode == "exact":
        section.top_margin = Inches(0)
        section.bottom_margin = Inches(0)
        section.left_margin = Inches(0)
        section.right_margin = Inches(0)
        section.header_distance = Inches(0)
        section.footer_distance = Inches(0)
    else:
        margin = Inches(0.65 if w_in <= 9.0 else 0.75)
        section.top_margin = margin
        section.bottom_margin = margin
        section.left_margin = margin
        section.right_margin = margin

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Microsoft JhengHei"
    normal_style.font.size = Pt(12)

    pdf_path = (root / project.pdf_path) if project.pdf_path else None
    if pdf_path is not None and not pdf_path.exists():
        pdf_path = None

    next_doc_pr_id = 10

    for s_idx, slide in enumerate(project.slides):
        img_path = root / slide.original_img
        if not img_path.exists():
            continue
        img_rgb = read_image_pil(img_path, mode="RGB")

        clean_bg_path = (root / slide.clean_bg_img) if slide.clean_bg_img else None
        has_clean_bg = clean_bg_path is not None and clean_bg_path.exists()

        tables, raw_items, used_native_pdf = _extract_page_items(slide, img_path, img_rgb, pdf_path)
        final_items = _apply_edits_to_text_items(raw_items, slide.text_edits, has_clean_bg=has_clean_bg)

        if layout_mode == "exact":
            # Anchor paragraph for this exact page (zero height/spacing so it never pushes to page 2!)
            anchor_p = doc.paragraphs[0] if (s_idx == 0 and len(doc.paragraphs) > 0) else doc.add_paragraph()
            anchor_p.paragraph_format.space_before = Pt(0)
            anchor_p.paragraph_format.space_after = Pt(0)
            anchor_p.paragraph_format.line_spacing = Pt(1)
            if s_idx > 0:
                anchor_p.paragraph_format.page_break_before = True

            page_w_emu = int(round(w_in * EMU_PER_INCH))
            page_h_emu = int(round(h_in * EMU_PER_INCH))

            # 1. Build clean background image with ZERO overlapping text behind editable Word TextBoxes!
            has_ready_objects = any(o.selected and o.alpha_png for o in slide.extracted_objects)
            gemini_render_boxes = [
                te.bbox_1000
                for te in slide.text_edits
                if te.edit_mode == "gemini_render" and not te.erase_only
            ]
            # Every box that will receive an editable Word TextBox / Table MUST be cleared from bg_img!
            overlay_boxes_to_clear = [it["bbox_1000"] for it in final_items] + [
                te.bbox_1000 for te in slide.text_edits if (te.erase_only or te.edit_mode == "erase_only")
            ]

            if used_native_pdf and pdf_path is not None and not has_ready_objects:
                # Best case: PyMuPDF strips 100% of native PDF text at vector level (preserving watermarks/logos/lines!)
                vector_bg = _render_vector_textless_pdf_page(pdf_path, slide.page, target_long_edge=2000)
                if vector_bg is not None:
                    bg_img = vector_bg
                    # If user has clean_bg_img with Gemini-rendered stylized text (purple boxes), splice ONLY those patches!
                    if has_clean_bg and clean_bg_path is not None and gemini_render_boxes:
                        from app.engines.mask_engine import bbox_1000_to_px

                        cbg = read_image_pil(clean_bg_path, mode="RGB").resize(bg_img.size, Image.Resampling.LANCZOS)
                        bw, bh = bg_img.size
                        for gbox in gemini_render_boxes:
                            gx1, gy1, gx2, gy2 = bbox_1000_to_px(gbox, bw, bh, padding_px=4)
                            bg_img.paste(cbg.crop((gx1, gy1, gx2, gy2)), (gx1, gy1))
                else:
                    src_im = read_image_pil(clean_bg_path, mode="RGB") if (has_clean_bg and clean_bg_path) else img_rgb
                    bg_img = _erase_regions_with_paper_grain(src_im, overlay_boxes_to_clear, preserve_grain=True)
            elif has_clean_bg and clean_bg_path is not None:
                # clean_bg_img may still contain untouched original text where Word TextBoxes will sit -> erase those boxes!
                cbg = read_image_pil(clean_bg_path, mode="RGB")
                bg_img = _erase_regions_with_paper_grain(cbg, overlay_boxes_to_clear, preserve_grain=True)
            else:
                # Scanned page without clean_bg: erase all extracted text, tables, and ready objects
                erase_boxes = list(overlay_boxes_to_clear) + [it["bbox_1000"] for it in raw_items]
                for obj in slide.extracted_objects:
                    if obj.selected and obj.alpha_png:
                        erase_boxes.append(obj.bbox_1000)
                bg_img = _erase_regions_with_paper_grain(img_rgb, erase_boxes, preserve_grain=True)

            bg_buf = io.BytesIO()
            bg_img.save(bg_buf, format="PNG", optimize=True)
            _add_anchored_picture(
                doc,
                anchor_p,
                bg_buf.getvalue(),
                left_emu=0,
                top_emu=0,
                width_emu=page_w_emu,
                height_emu=page_h_emu,
                doc_pr_id=next_doc_pr_id,
                name=f"背景底圖_第{slide.page}頁",
                behind_doc=True,
                rel_height=0,
            )
            next_doc_pr_id += 1

            # 2. Floating extracted transparent PNG objects (movable in Word!)
            for obj in slide.extracted_objects:
                if not obj.selected or not obj.alpha_png:
                    continue
                obj_p = root / obj.alpha_png
                if not obj_p.exists():
                    continue
                ymin, xmin, ymax, xmax = obj.bbox_1000
                _add_anchored_picture(
                    doc,
                    anchor_p,
                    obj_p.read_bytes(),
                    left_emu=int(round((xmin / 1000.0) * page_w_emu)),
                    top_emu=int(round((ymin / 1000.0) * page_h_emu)),
                    width_emu=int(round(((xmax - xmin) / 1000.0) * page_w_emu)),
                    height_emu=int(round(((ymax - ymin) / 1000.0) * page_h_emu)),
                    doc_pr_id=next_doc_pr_id,
                    name=obj.label or obj.id,
                    behind_doc=False,
                    rel_height=251659264 + next_doc_pr_id,
                )
                next_doc_pr_id += 1

            # 3. Exact-coordinate borderless transparent floating TextBoxes & Tables!
            default_tbl_font = "DFKai-SB" if project.doc_type.startswith("a4") else "Microsoft JhengHei"
            for item in final_items:
                ymin, xmin, ymax, xmax = item["bbox_1000"]
                left_emu = int(round((xmin / 1000.0) * page_w_emu))
                top_emu = int(round((ymin / 1000.0) * page_h_emu))
                raw_w_emu = int(round(((xmax - xmin) / 1000.0) * page_w_emu))
                raw_h_emu = int(round(((ymax - ymin) / 1000.0) * page_h_emu))

                if item["type"] == "table":
                    tbl_w_twips = max(1440, int(round(((xmax - xmin) / 1000.0) * w_in * 1440)))
                    tbl_xml = _build_table_xml(item["rows"], tbl_w_twips, default_font_family=default_tbl_font)
                    _add_floating_textbox(
                        anchor_p,
                        left_emu=left_emu,
                        top_emu=top_emu,
                        width_emu=raw_w_emu + int(0.08 * EMU_PER_INCH),
                        height_emu=raw_h_emu + int(0.10 * EMU_PER_INCH),
                        doc_pr_id=next_doc_pr_id,
                        name=f"表格_{next_doc_pr_id}",
                        inner_txbx_xml=tbl_xml,
                        rel_height=251660288 + next_doc_pr_id,
                    )
                    next_doc_pr_id += 1
                elif item["type"] == "paragraph":
                    txt_val = (item.get("text") or "").strip()
                    if not txt_val:
                        continue
                    # Give +14% width headroom (capped at page right edge) so Word kerning never wraps early!
                    extra_w = max(int(0.22 * EMU_PER_INCH), int(raw_w_emu * 0.14))
                    box_w_emu = min(page_w_emu - left_emu - 20000, raw_w_emu + extra_w)
                    box_w_emu = max(raw_w_emu, box_w_emu)
                    p_xml = _build_paragraph_xml(
                        text=txt_val,
                        font_family=item.get("font_family", "Microsoft JhengHei"),
                        font_pt=int(item.get("font_pt", 14)),
                        bold=bool(item.get("bold", False)),
                        color_hex=item.get("color_hex", "#0F172A"),
                        align=item.get("align", "left"),
                    )
                    _add_floating_textbox(
                        anchor_p,
                        left_emu=left_emu,
                        top_emu=max(0, top_emu - int(0.02 * EMU_PER_INCH)),
                        width_emu=box_w_emu,
                        height_emu=raw_h_emu + int(0.08 * EMU_PER_INCH),
                        doc_pr_id=next_doc_pr_id,
                        name=f"文字框_{next_doc_pr_id}",
                        inner_txbx_xml=p_xml,
                        rel_height=251660288 + next_doc_pr_id,
                    )
                    next_doc_pr_id += 1
            continue

        # === FLOW MODE (Plain flowing paragraphs + Word tables) ===
        if s_idx > 0:
            doc.add_page_break()

        for obj in slide.extracted_objects:
            if obj.selected and obj.alpha_png:
                obj_p = root / obj.alpha_png
                if obj_p.exists():
                    final_items.append(
                        {"type": "image", "bbox_1000": obj.bbox_1000, "path": obj_p, "label": obj.label}
                    )
        final_items.sort(key=lambda x: (x["bbox_1000"][0], x["bbox_1000"][1]))

        content_width_in = max(2.0, w_in - 1.5)
        for elem in final_items:
            if elem["type"] == "table":
                rows = elem["rows"]
                num_rows = len(rows)
                num_cols = max(len(r) for r in rows)
                tbl = doc.add_table(rows=num_rows, cols=num_cols)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                _set_table_borders(tbl)
                for r_i, row_cells in enumerate(rows):
                    for c_i, cell_data in enumerate(row_cells):
                        if c_i >= num_cols:
                            continue
                        cell = tbl.cell(r_i, c_i)
                        p = cell.paragraphs[0]
                        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if r_i == 0 else WD_ALIGN_PARAGRAPH.LEFT
                        p.paragraph_format.space_before = Pt(3)
                        p.paragraph_format.space_after = Pt(3)
                        run = p.add_run(cell_data.get("text", ""))
                        _set_run_font_tc(
                            run,
                            font_family=cell_data.get(
                                "font_family",
                                "DFKai-SB" if project.doc_type.startswith("a4") else "Microsoft JhengHei",
                            ),
                            size_pt=cell_data.get("font_pt", 11),
                            bold=bool(cell_data.get("bold", r_i == 0)),
                            color_hex=cell_data.get("color_hex", "#0F172A"),
                        )
                spacer = doc.add_paragraph()
                spacer.paragraph_format.space_before = Pt(2)
                spacer.paragraph_format.space_after = Pt(4)
            elif elem["type"] == "image":
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                ymin, xmin, ymax, xmax = elem["bbox_1000"]
                pic_w = max(1.0, min(content_width_in * 0.85, ((xmax - xmin) / 1000.0) * w_in))
                run = p.add_run()
                run.add_picture(io.BytesIO(Path(elem["path"]).read_bytes()), width=Inches(pic_w))
            elif elem["type"] == "paragraph":
                text_val = (elem.get("text") or "").strip()
                if not text_val:
                    continue
                p = doc.add_paragraph()
                p.alignment = _align_map(elem.get("align", "left"))
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.18
                run = p.add_run(text_val)
                _set_run_font_tc(
                    run,
                    font_family=elem.get("font_family", "Microsoft JhengHei"),
                    size_pt=max(9, min(36, int(elem.get("font_pt", 12)))),
                    bold=bool(elem.get("bold", False)),
                    color_hex=elem.get("color_hex", "#0F172A"),
                )

    buf = io.BytesIO()
    doc.save(buf)
    out_p.write_bytes(buf.getvalue())
    return out_p
