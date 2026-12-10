"""Comprehensive tests for multi-format upload (PPTX/Image/A4), automatic font detection (標楷體/正黑體),
format-aware multi-line auto-splitting, seamless scanned PDF export, merged PNG export, and Scanned PDF -> Word (.docx)."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pymupdf as fitz
import numpy as np
import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches, Pt

from app.engines.ocr_engine import detect_font_family_from_image
from app.engines.pdf_engine import _add_subtle_scan_paper_grain, _load_tc_font
from app.engines.pptx_engine import build_pptx
from app.main import create_app
from app.models import ProjectState, SlideData, TextEdit

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def multi_tmp_dir() -> Path:
    d = PROJECT_ROOT / "workspace" / "_pytest_a4_word_多格式測試"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_auto_font_detection_dfkai_vs_jhenghei_with_scan_grain() -> None:
    """Verify calibrated offline classifier distinguishes 標楷體 (DFKai-SB) vs 微軟正黑體 even with scan grain."""
    sample_text = "國小五年級自然科學期中評量試卷"

    # 標楷體 (kaiu.ttf) with scanned paper grain
    img_kai = Image.new("RGB", (920, 120), (251, 250, 246))
    ImageDraw.Draw(img_kai).text((24, 24), sample_text, fill=(20, 24, 30), font=_load_tc_font(44, font_family="DFKai-SB"))
    img_kai = _add_subtle_scan_paper_grain(img_kai)
    assert detect_font_family_from_image(img_kai) == "DFKai-SB"

    # 微軟正黑體 regular & bold
    for is_bold in (False, True):
        img_msjh = Image.new("RGB", (920, 120), (251, 250, 246))
        ImageDraw.Draw(img_msjh).text(
            (24, 24),
            sample_text,
            fill=(20, 24, 30),
            font=_load_tc_font(44, bold=is_bold, font_family="Microsoft JhengHei"),
        )
        img_msjh = _add_subtle_scan_paper_grain(img_msjh)
        assert detect_font_family_from_image(img_msjh) == "Microsoft JhengHei"


def test_upload_pptx_single_image_and_a4_landscape_pdf(multi_tmp_dir: Path) -> None:
    """Verify universal upload accepts PPTX, single PNG image, and A4 landscape PDF."""
    app = create_app(base_dir=multi_tmp_dir)
    client = TestClient(app)

    # 1. Upload PPTX with DFKai-SB text box
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1.5))
    run = tb.text_frame.paragraphs[0].add_run()
    run.text = "國語文教學簡報"
    run.font.name = "DFKai-SB"
    run.font.size = Pt(36)
    pptx_buf = io.BytesIO()
    prs.save(pptx_buf)

    r_pptx = client.post(
        "/api/project/upload",
        files={"file": ("國語教學.pptx", pptx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert r_pptx.status_code == 200
    proj_pptx = r_pptx.json()["project"]
    assert proj_pptx["source_format"] == "pptx"
    assert len(proj_pptx["slides"]) == 1

    # 2. Upload single portrait image
    img = Image.new("RGB", (1200, 1696), (255, 255, 255))
    ImageDraw.Draw(img).text((120, 140), "單張圖片測試", fill=(15, 23, 42), font=_load_tc_font(48))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    r_img = client.post(
        "/api/project/upload",
        files={"file": ("講義掃描圖.png", img_buf.getvalue(), "image/png")},
    )
    assert r_img.status_code == 200
    proj_img = r_img.json()["project"]
    assert proj_img["source_format"] == "image"
    assert proj_img["doc_type"] == "a4_portrait"

    # 3. Upload A4 Landscape PDF (841.89 x 595.28 pt)
    doc = fitz.open()
    page = doc.new_page(width=841.89, height=595.28)
    page.insert_text((72, 100), "A4 Landscape Worksheet", fontsize=24)
    pdf_bytes = doc.tobytes()
    doc.close()

    r_a4l = client.post(
        "/api/project/upload",
        files={"file": ("橫式學習單.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_a4l.status_code == 200
    proj_a4l = r_a4l.json()["project"]
    assert proj_a4l["doc_type"] == "a4_landscape"
    assert proj_a4l["slides"][0]["has_native_text"] is True


def test_a4_scanned_exam_autosplit_seamless_pdf_merged_png_and_word_docx(multi_tmp_dir: Path) -> None:
    """Full A4 Scanned Exam E2E:
    Demo A4 -> Auto-split 標楷體 title + 微軟正黑體 red notice -> Edit & Erase-to-blank ->
    Seamless Scan-Blended PDF (exact A4) + Merged PNG + Layout-Faithful Word (.docx with real Table)!"""
    app = create_app(base_dir=multi_tmp_dir)
    client = TestClient(app)

    # 1. Load built-in A4 Portrait Scanned Exam PDF
    r_a4 = client.post("/api/project/demo-a4")
    assert r_a4.status_code == 200
    proj = r_a4.json()["project"]
    assert proj["doc_type"] == "a4_portrait"
    s1 = proj["slides"][0]
    assert s1["height_px"] > s1["width_px"]
    assert s1["has_native_text"] is False

    # 1b. Verify AI Smart Scan populates ACTUAL detected Traditional Chinese text into old_text & new_text!
    r_scan = client.post("/api/slides/1/scan", json={"mode": "zero_api"})
    assert r_scan.status_code == 200
    scanned_edits = r_scan.json()["slide"]["text_edits"]
    assert len(scanned_edits) >= 3
    assert any(
        "自然科學評量" in te["old_text"] and te["new_text"] == te["old_text"] and te["font_family"] == "DFKai-SB"
        for te in scanned_edits
    )
    assert not any("請點擊輸入新文字" in te["old_text"] for te in scanned_edits)

    # 2. Draw ONE box covering BOTH the 標楷體 dark title AND the 微軟正黑體 red notice!
    r_split = client.post(
        "/api/slides/1/extract-region-text",
        json={"bbox_1000": [40, 120, 118, 890], "mode": "zero_api", "auto_split": True},
    )
    assert r_split.status_code == 200
    split_data = r_split.json()
    assert split_data["split_count"] == 2
    seg_title, seg_notice = split_data["segments"][0], split_data["segments"][1]
    assert "自然科學評量" in seg_title["text"]
    assert seg_title["font_family"] == "DFKai-SB"
    assert "注意事項" in seg_notice["text"]
    assert seg_notice["font_family"] == "Microsoft JhengHei"

    # 3. Apply edits: modify title (keeping 標楷體!) AND mark bottom footer as erase_only (delete to blank!)
    s1["text_edits"] = [
        {
            "id": "t1",
            "bbox_1000": seg_title["bbox_1000"],
            "old_text": seg_title["text"],
            "new_text": "陽光國民小學六年級自然科學期末評量",
            "erase_only": False,
            "font_family": "DFKai-SB",
            "font_pt": seg_title["font_pt"],
            "bold": False,
            "color_hex": seg_title["color_hex"],
            "align": "center",
        },
        {
            "id": "t_erase",
            "bbox_1000": [915, 70, 955, 860],
            "old_text": "（試卷編號：115-NAT-05-A 僅供校內評量使用，請勿外流）",
            "new_text": "",
            "erase_only": True,
            "font_family": "Microsoft JhengHei",
            "font_pt": 12,
            "bold": False,
            "color_hex": "#64748B",
            "align": "left",
        },
    ]
    assert client.put("/api/slides/1", json=s1).status_code == 200

    # 4. Verify Zero-API prompts automatically prioritize Seamless Scanned Text Edit for A4 documents!
    r_prompts = client.get("/api/slides/1/prompts")
    assert r_prompts.status_code == 200
    hero = r_prompts.json()["primary_step"]
    assert hero["step_id"] == "seamless_text_edit"
    assert "標楷體" in hero["prompt"]
    assert "空白" in hero["prompt"]

    # 5. Export Merged PNG (with scan_blend=true)
    r_png = client.get("/api/export/merged-image?page=1&scan_blend=true")
    assert r_png.status_code == 200
    merged_im = Image.open(io.BytesIO(r_png.content))
    assert merged_im.height > merged_im.width

    # 6. Export Modified PDF and verify exact A4 portrait dimensions (595.28 x 841.89 pt)
    r_pdf = client.get("/api/export/pdf?scan_blend=true")
    assert r_pdf.status_code == 200
    out_doc = fitz.open(stream=r_pdf.content, filetype="pdf")
    try:
        assert len(out_doc) == 1
        assert abs(out_doc[0].rect.width - 595.28) < 2.0
        assert abs(out_doc[0].rect.height - 841.89) < 2.0
    finally:
        out_doc.close()

    # 7. Export PPTX and verify DFKai-SB font is written into OOXML
    r_pptx = client.get("/api/export/pptx")
    assert r_pptx.status_code == 200
    prs = Presentation(io.BytesIO(r_pptx.content))
    tx_shapes = [sh for sh in prs.slides[0].shapes if sh.has_text_frame]
    assert len(tx_shapes) == 1  # erase_only skipped!
    run = tx_shapes[0].text_frame.paragraphs[0].runs[0]
    assert run.font.name == "DFKai-SB"
    assert 'typeface="DFKai-SB"' in run._r.xml

    # 8a. Export Scanned A4 PDF -> High-Fidelity Exact-Layout Word (.docx)!
    r_docx_exact = client.get("/api/export/docx?layout_mode=exact")
    assert r_docx_exact.status_code == 200
    word_exact = Document(io.BytesIO(r_docx_exact.content))
    assert abs(word_exact.sections[0].page_width.inches - 8.27) < 0.15
    assert abs(word_exact.sections[0].page_height.inches - 11.69) < 0.15
    exact_xml = word_exact.element.xml
    assert 'behindDoc="1"' in exact_xml  # clean background anchored behind text!
    assert "wps:wsp" in exact_xml        # exact-coordinate floating TextBoxes!
    assert "六年級自然科學期末評量" in exact_xml
    assert "115-NAT-05-A" not in exact_xml
    assert "葉綠體" in exact_xml and "二氧化碳" in exact_xml
    assert "<w:tbl>" in exact_xml        # real Word table preserved inside exact layout!

    # 8b. Export Flow-Mode Word (.docx) with top-level flowing paragraphs & real Word table!
    r_docx = client.get("/api/export/docx?layout_mode=flow")
    assert r_docx.status_code == 200
    word_doc = Document(io.BytesIO(r_docx.content))
    assert abs(word_doc.sections[0].page_width.inches - 8.27) < 0.15
    assert abs(word_doc.sections[0].page_height.inches - 11.69) < 0.15

    all_para_text = "\n".join(p.text for p in word_doc.paragraphs)
    assert "六年級自然科學期末評量" in all_para_text
    assert "115-NAT-05-A" not in all_para_text

    assert len(word_doc.tables) >= 1
    tbl = word_doc.tables[0]
    assert len(tbl.rows) == 4
    assert len(tbl.columns) == 3
    tbl_flat = " ".join(c.text for row in tbl.rows for c in row.cells)
    assert "葉綠體" in tbl_flat
    assert "二氧化碳" in tbl_flat


def test_certificate_multicolumn_pdf_exact_word_fidelity(multi_tmp_dir: Path) -> None:
    """Replicate a designed landscape certificate PDF (purple sidebar, circular watermark, 2-col & 4-col rows,
    hidden TCPDF credit) and verify Exact-Layout Word preserves background behind text, 4 distinct horizontal X columns,
    single page (zero page breaks), and filters hidden TCPDF credit!"""
    app = create_app(base_dir=multi_tmp_dir)
    client = TestClient(app)

    doc = fitz.open()
    page = doc.new_page(width=841.89, height=595.28)  # A4 Landscape
    # Purple left sidebar + circular watermark + divider line
    page.draw_rect(fitz.Rect(0, 0, 100, 595.28), color=(0.35, 0.25, 0.65), fill=(0.35, 0.25, 0.65))
    page.draw_circle((460, 300), 150, color=(0.8, 0.9, 0.95), fill=(0.9, 0.96, 0.98))
    page.draw_line((140, 375), (780, 375), color=(0.4, 0.4, 0.4), width=1)
    # Multi-column text using built-in Helvetica (fast & clean)
    page.insert_text((450, 95), "CERTIFICATE", fontsize=28, color=(0.44, 0.68, 0.28))
    page.insert_text((140, 355), "Year: 114", fontsize=13, color=(0.2, 0.2, 0.2))
    page.insert_text((390, 355), "Org: NCHU", fontsize=13, color=(0.2, 0.2, 0.2))
    # 4 bottom columns on the SAME horizontal row!
    page.insert_text((140, 455), "Period", fontsize=12)
    page.insert_text((370, 455), "Hours", fontsize=12)
    page.insert_text((540, 455), "PassDate", fontsize=12)
    page.insert_text((710, 455), "IssueDate", fontsize=12)
    page.insert_text((140, 585), "Powered by TCPDF (www.tcpdf.org)", fontsize=6)
    pdf_bytes = doc.tobytes()
    doc.close()

    r_up = client.post("/api/project/upload", files={"file": ("證書測試.pdf", pdf_bytes, "application/pdf")})
    assert r_up.status_code == 200

    r_docx = client.get("/api/export/docx?layout_mode=exact")
    assert r_docx.status_code == 200
    wdoc = Document(io.BytesIO(r_docx.content))
    xml = wdoc.element.xml

    # Single exact landscape page, background behind text, hidden TCPDF filtered out!
    assert len(wdoc.paragraphs) == 1
    assert 'behindDoc="1"' in xml
    assert "Powered by TCPDF" not in xml
    # All 4 horizontal columns preserved as separate positioned TextBoxes!
    for label in ("CERTIFICATE", "Year: 114", "Org: NCHU", "Period", "Hours", "PassDate", "IssueDate"):
        assert label in xml
    # Verify distinct horizontal posOffset coordinates exist (Period left vs IssueDate right!)
    import re
    h_offsets = [int(x) for x in re.findall(r'<wp:positionH relativeFrom="page">\s*<wp:posOffset>(\d+)</wp:posOffset>', xml)]
    assert len(h_offsets) >= 7
    assert max(h_offsets) > 5_000_000  # IssueDate sits on far right (> 5.5 inches)!
    assert 'w:eastAsia="zh-TW"' in xml

    # Regression check: even when clean_bg_img exists (e.g. from Gemini rewriting one headline),
    # untouched text regions MUST be cleared from the Word background image so zero double-text occurs!
    proj_cur = client.get("/api/project").json()["project"]
    s1 = proj_cur["slides"][0]
    s1["clean_bg_img"] = s1["original_img"]  # simulate clean_bg that still contains original untouched text
    assert client.put("/api/slides/1", json=s1).status_code == 200
    r_docx2 = client.get("/api/export/docx?layout_mode=exact")
    assert r_docx2.status_code == 200
    import zipfile
    with zipfile.ZipFile(io.BytesIO(r_docx2.content), "r") as zf:
        media_files = [n for n in zf.namelist() if n.startswith("word/media/")]
        assert len(media_files) == 1
        bg_im = Image.open(io.BytesIO(zf.read(media_files[0]))).convert("RGB")
        # Check region where "Period" text sat at (140/841.89, 455/595.28) -> must be pure white paper, zero black ink!
        bx, by = int(bg_im.width * (155 / 841.89)), int(bg_im.height * (450 / 595.28))
        patch = np.array(bg_im.crop((bx - 20, by - 10, bx + 40, by + 10)))
        assert float(np.mean(patch)) > 248.0



def test_giant_bright_green_headline_ocr_regression(multi_tmp_dir: Path) -> None:
    """Regression test for bright-green giant headline ('自學完課證書') that WinRT alone drops."""
    from app.engines.image_io import save_image_pil
    from app.engines.ocr_engine import extract_region_text

    img = Image.new("RGB", (1920, 1080), (255, 255, 255))
    ImageDraw.Draw(img).text(
        (260, 220),
        "自學完課證書",
        fill=(112, 173, 71),
        font=_load_tc_font(140, bold=True),
    )
    slide_p = multi_tmp_dir / "green_headline.png"
    save_image_pil(img, slide_p)

    res = extract_region_text(None, slide_p, 1, [180, 120, 380, 680], page_height_in=7.5)
    assert res["text"] == "自學完課證書"
    assert res["split_count"] == 1


def test_mixed_gemini_render_overlay_and_erase_only_no_double_text(multi_tmp_dir: Path) -> None:
    """Verify mixed 3-way edit_mode on one slide:
    - gemini_render: emits purple-box seamless rewrite prompt AND skips duplicate PPTX textbox once clean_bg_img exists
    - overlay: still emits native editable PPTX textbox
    - erase_only: emits red-box blank erase prompt AND emits no PPTX textbox
    """
    from app.engines.gemini_engine import generate_zero_api_prompts
    from app.engines.image_io import save_image_pil

    bg_p = multi_tmp_dir / "clean_bg.png"
    save_image_pil(Image.new("RGB", (1920, 1080), (255, 255, 255)), bg_p)

    slide = SlideData(
        page=1,
        original_img=str(bg_p),
        clean_bg_img=str(bg_p),
        text_edits=[
            TextEdit(
                id="t_art",
                bbox_1000=[100, 100, 240, 700],
                old_text="自學完課證書",
                new_text="進階研習結業證書",
                edit_mode="gemini_render",
            ),
            TextEdit(
                id="t_name",
                bbox_1000=[350, 100, 450, 600],
                old_text="王小明",
                new_text="陳大華",
                edit_mode="overlay",
                font_family="DFKai-SB",
                font_pt=28,
            ),
            TextEdit(
                id="t_del",
                bbox_1000=[820, 100, 880, 500],
                old_text="舊編號",
                new_text="",
                edit_mode="erase_only",
            ),
        ],
    )

    prompts = generate_zero_api_prompts(slide)
    hero_prompt = prompts["primary_step"]["prompt"]
    assert "紫框" in hero_prompt and "進階研習結業證書" in hero_prompt
    assert "紅框" in hero_prompt

    proj = ProjectState(project_id="mix_test", title="混搭模式測試", slides=[slide])
    out_pptx = multi_tmp_dir / "mixed_modes.pptx"
    build_pptx(proj, multi_tmp_dir, out_pptx)

    prs = Presentation(io.BytesIO(out_pptx.read_bytes()))
    tx_texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    # Only t_name ('陳大華') should be an overlaid native textbox; t_art is rendered in clean_bg_img & t_del is erased!
    assert tx_texts == ["陳大華"]


def test_table_border_protection_and_gemini_edited_page_zero_overlap(multi_tmp_dir: Path) -> None:
    """Regression test for user screenshots:
    1. Editing text inside a tight table cell ('起迄地點' -> '起迄哈哈哈') must NOT eat the top/bottom black borders!
    2. Uploading a Gemini-rewritten page via target_type='gemini_edited_page' automatically sets edits to gemini_render
       so exported PDF/PNG NEVER double-draws text on top of Gemini's result!"""
    from app.engines.compose_engine import compose_slide_image
    from app.engines.image_io import save_image_pil

    # Draw a tight table cell with 3px black borders top & bottom (y=200 & y=270)
    im = Image.new("RGB", (1000, 500), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([100, 200, 420, 270], outline=(10, 10, 10), width=3)
    d.text((170, 218), "起迄地點", fill=(15, 15, 15), font=_load_tc_font(34, font_family="DFKai-SB"))
    orig_p = multi_tmp_dir / "table_cell.png"
    save_image_pil(im, orig_p)

    # Sloppy user box touching BOTH top (y=200 -> 400/1000) and bottom (y=270 -> 540/1000) table borders!
    slide = SlideData(
        page=1,
        original_img=str(orig_p),
        width_px=1000,
        height_px=500,
        width_in=8.27,
        height_in=4.135,
        text_edits=[
            TextEdit(
                id="t1",
                bbox_1000=[396, 100, 544, 420],
                old_text="起迄地點",
                new_text="起迄哈哈哈",
                edit_mode="overlay",
                font_family="DFKai-SB",
                font_pt=24,
                align="center",
            )
        ],
    )
    composed = compose_slide_image(slide, multi_tmp_dir, scan_blend=True)
    arr = np.array(composed)
    # Top black border at y=201 and bottom black border at y=269 must remain unbroken dark lines!
    assert float(np.mean(arr[201, 140:380])) < 65.0
    assert float(np.mean(arr[269, 140:380])) < 65.0

    # Test target_type='gemini_edited_page' via FastAPI
    app = create_app(base_dir=multi_tmp_dir)
    client = TestClient(app)
    r_demo = client.post("/api/project/demo-a4")
    assert r_demo.status_code == 200
    proj = r_demo.json()["project"]
    s1 = proj["slides"][0]
    s1["text_edits"] = [
        {
            "id": "t1",
            "bbox_1000": [100, 100, 160, 500],
            "old_text": "舊字",
            "new_text": "新字",
            "edit_mode": "overlay",
        }
    ]
    assert client.put("/api/slides/1", json=s1).status_code == 200

    buf = io.BytesIO()
    im.save(buf, format="PNG")
    r_up = client.post(
        "/api/slides/1/upload-layer",
        data={"target_type": "gemini_edited_page"},
        files={"file": ("gemini_rewritten.png", buf.getvalue(), "image/png")},
    )
    assert r_up.status_code == 200
    updated_te = r_up.json()["project"]["slides"][0]["text_edits"][0]
    assert updated_te["edit_mode"] == "gemini_render"



