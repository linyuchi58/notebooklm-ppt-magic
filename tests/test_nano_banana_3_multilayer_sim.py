"""Stress-test simulation of Nano Banana 3.0 One-Shot Multi-Layer Output & Round-Trip Ingestion.

Tests realistic Nano Banana 3.0 behaviors & edge cases:
1. Pure-white minimalist NotebookLM slide (Layer 0 opaque white BG + true RGBA objects)
2. Stray 1px AI alpha dust at corners of a 16:9 transparent layer (must NOT ruin tight bbox!)
3. Gemini cropping one object tightly (non-16:9) with random filename -> color-histogram visual matching!
4. Mixed fake-checkerboard + white-bg + true-alpha layers dropped all at once in scrambled order!
5. Multi-layer API response walker handling steps/parts/inline_data/outputs structures!
6. One-shot prompt audit: must explicitly request N separate aligned 16:9 PNGs, opaque Layer 0,
   true transparent foregrounds, no collage/grid, no checkerboard/white-bg mention, and no human-only UI notes!
"""

from __future__ import annotations

import base64
import io
import shutil
import types
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation

from app.engines.gemini_engine import (
    _extract_images_from_interaction_result,
    assert_no_banned_params,
    build_multi_layer_payload,
    generate_zero_api_prompts,
)
from app.engines.image_io import save_image_pil
from app.engines.pptx_engine import build_pptx
from app.models import ExtractedObject, ProjectState, SlideData, TextEdit
from app.storage import WorkspaceManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def sim_dir() -> Path:
    d = PROJECT_ROOT / "workspace" / "_pytest_nb3_多圖層模擬實測"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_nb3_pure_white_slide_stray_dust_and_tight_crop_matching(sim_dir: Path) -> None:
    """Scenario 1: Minimalist white NotebookLM slide + stray corner alpha dust + cropped non-16:9 object."""
    store = WorkspaceManager(sim_dir)

    # Pure-white slide with subtle gray frame, title block, yellow Sun, green Leaf
    orig = Image.new("RGB", (1920, 1080), (255, 255, 255))
    d = ImageDraw.Draw(orig)
    d.rectangle([60, 60, 1860, 1020], outline=(226, 232, 240), width=4)
    d.rectangle([100, 120, 900, 220], fill=(15, 23, 42))
    d.ellipse([1200, 180, 1600, 580], fill=(251, 191, 36))
    d.polygon([(1150, 650), (1750, 620), (1680, 960), (1180, 930)], fill=(34, 197, 94))
    orig_p = store.pages_dir / "page_01.png"
    save_image_pil(orig, orig_p)

    proj = ProjectState(
        project_id="sim_white",
        title="極簡白底簡報測試",
        pdf_path="dummy.pdf",
        slides=[
            SlideData(
                page=1,
                original_img=store.to_rel_posix(orig_p),
                width_px=1920,
                height_px=1080,
                text_edits=[
                    TextEdit(
                        id="t1",
                        bbox_1000=[100, 45, 215, 480],
                        old_text="標題",
                        new_text="修改後的新標題",
                        font_pt=36,
                        bold=True,
                    )
                ],
                extracted_objects=[
                    ExtractedObject(id="obj1", label="太陽圖示", selected=True, bbox_1000=[160, 620, 545, 840]),
                    ExtractedObject(id="obj2", label="葉片插圖", selected=True, bbox_1000=[570, 595, 895, 915]),
                ],
            )
        ],
    )
    store.save_project(proj)

    # Layer 0: Clean pure-white background (text + sun + leaf cleanly removed!)
    bg = Image.new("RGB", (1920, 1080), (255, 255, 255))
    ImageDraw.Draw(bg).rectangle([60, 60, 1860, 1020], outline=(226, 232, 240), width=4)

    # Layer 1: Full-canvas 16:9 transparent Sun WITH stray 1px corner dust at (2, 2)
    sun = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    ImageDraw.Draw(sun).ellipse([1200, 180, 1600, 580], fill=(251, 191, 36, 255))
    sun.putpixel((2, 2), (251, 191, 36, 22))  # stray corner dust!
    sun.putpixel((1915, 1075), (251, 191, 36, 20))  # stray bottom-right dust!

    # Layer 2: Tightly-cropped non-16:9 transparent Leaf with generic random Gemini filename
    leaf_crop = Image.new("RGBA", (620, 360), (0, 0, 0, 0))
    ImageDraw.Draw(leaf_crop).polygon([(20, 30), (600, 10), (540, 340), (40, 310)], fill=(34, 197, 94, 255))

    res = store.ingest_layers_batch(
        proj,
        1,
        [
            ("Gemini_Generated_Image_01.png", _to_png_bytes(bg)),
            ("Gemini_Generated_Image_02.png", _to_png_bytes(sun)),
            ("Gemini_Generated_Image_03.png", _to_png_bytes(leaf_crop)),
        ],
    )

    assigned = {it["filename"]: it for it in res["items"]}
    # 1. Pure-white BG must still be classified as clean_bg!
    assert assigned["Gemini_Generated_Image_01.png"]["assigned_to"] == "clean_bg"

    # 2. Full-canvas Sun must match obj1 AND ignore stray corner dust!
    sun_item = assigned["Gemini_Generated_Image_02.png"]
    assert sun_item["assigned_to"] == "object:obj1"
    ymin, xmin, ymax, xmax = sun_item["bbox_1000"]
    assert abs(ymin - 167) <= 5
    assert abs(xmin - 625) <= 5
    assert abs(ymax - 538) <= 5
    assert abs(xmax - 834) <= 5

    # 3. Cropped non-16:9 Leaf must visually match obj2 (green leaf), NOT create duplicate obj3!
    leaf_item = assigned["Gemini_Generated_Image_03.png"]
    assert leaf_item["assigned_to"] == "object:obj2"
    assert len(proj.slides[0].extracted_objects) == 2


def test_nb3_mixed_alpha_checkerboard_white_and_pptx_roundtrip(sim_dir: Path) -> None:
    """Scenario 2: Scrambled 4-layer return (1 BG + 1 true alpha + 1 fake checkerboard + 1 white bg) -> PPTX."""
    store = WorkspaceManager(sim_dir)

    orig = Image.new("RGB", (1920, 1080), (240, 249, 255))
    d = ImageDraw.Draw(orig)
    d.rounded_rectangle([60, 60, 1860, 1020], radius=30, fill=(255, 255, 255), outline=(147, 197, 253), width=6)
    d.ellipse([200, 360, 520, 680], fill=(59, 130, 246))      # Water
    d.ellipse([780, 340, 1280, 740], fill=(22, 163, 74))      # Chloroplast
    d.ellipse([1420, 220, 1740, 540], fill=(245, 158, 11))    # Sun
    orig_p = store.pages_dir / "page_01.png"
    save_image_pil(orig, orig_p)

    proj = ProjectState(
        project_id="sim_mixed",
        title="混合透明圖層測試",
        pdf_path="dummy.pdf",
        slides=[
            SlideData(
                page=1,
                original_img=store.to_rel_posix(orig_p),
                width_px=1920,
                height_px=1080,
                text_edits=[
                    TextEdit(
                        id="t1",
                        bbox_1000=[80, 80, 170, 600],
                        old_text="光合作用",
                        new_text="光合作用（三物件動畫版）",
                        font_pt=38,
                        bold=True,
                        color_hex="#1E3A8A",
                    )
                ],
                extracted_objects=[
                    ExtractedObject(id="obj1", label="水分子", selected=True, bbox_1000=[325, 100, 635, 275]),
                    ExtractedObject(id="obj2", label="葉綠體", selected=True, bbox_1000=[310, 400, 690, 670]),
                    ExtractedObject(id="obj3", label="太陽能", selected=True, bbox_1000=[200, 735, 505, 910]),
                ],
            )
        ],
    )
    store.save_project(proj)

    # Layer 0: Clean background
    bg = Image.new("RGB", (1920, 1080), (240, 249, 255))
    ImageDraw.Draw(bg).rounded_rectangle([60, 60, 1860, 1020], radius=30, fill=(255, 255, 255), outline=(147, 197, 253), width=6)

    # Layer 1: True transparent RGBA Water (full canvas)
    water = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    ImageDraw.Draw(water).ellipse([200, 360, 520, 680], fill=(59, 130, 246, 255))

    # Layer 2: Fake gray-white checkerboard Chloroplast (full canvas)
    yy, xx = np.indices((1080, 1920))
    checker = (((xx // 24) + (yy // 24)) % 2 == 0)
    chk_arr = np.repeat(np.where(checker[:, :, None], 255, 204).astype(np.uint8), 3, axis=2)
    chloro = Image.fromarray(chk_arr, mode="RGB")
    ImageDraw.Draw(chloro).ellipse([780, 340, 1280, 740], fill=(22, 163, 74))

    # Layer 3: Opaque white-background Sun (full canvas)
    sun_white = Image.new("RGB", (1920, 1080), (255, 255, 255))
    ImageDraw.Draw(sun_white).ellipse([1420, 220, 1740, 540], fill=(245, 158, 11))

    res = store.ingest_layers_batch(
        proj,
        1,
        [
            ("out_1.png", _to_png_bytes(chloro)),
            ("out_2.png", _to_png_bytes(sun_white)),
            ("out_3.png", _to_png_bytes(bg)),
            ("out_4.png", _to_png_bytes(water)),
        ],
    )
    assigned = {it["filename"]: it for it in res["items"]}
    assert assigned["out_3.png"]["assigned_to"] == "clean_bg"
    assert assigned["out_4.png"]["assigned_to"] == "object:obj1"
    assert assigned["out_4.png"]["alpha_status"] == "true_alpha"
    assert assigned["out_1.png"]["assigned_to"] == "object:obj2"
    assert assigned["out_1.png"]["alpha_status"] == "rescued_checkerboard"
    assert assigned["out_2.png"]["assigned_to"] == "object:obj3"
    assert assigned["out_2.png"]["alpha_status"] == "rescued_white"

    # Build PPTX and confirm all 3 named objects + clean bg + native textbox exist!
    out_pptx = sim_dir / "nb3_multilayer_out.pptx"
    build_pptx(proj, sim_dir, out_pptx)
    prs = Presentation(io.BytesIO(out_pptx.read_bytes()))
    names = [sh.name for sh in prs.slides[0].shapes]
    assert "水分子" in names
    assert "葉綠體" in names
    assert "太陽能" in names
    assert any(sh.has_text_frame and "三物件動畫版" in sh.text_frame.text for sh in prs.slides[0].shapes)


def test_nb3_prompt_quality_and_api_step_formats(sim_dir: Path) -> None:
    """Audit both Zero-API One-Shot prompt and API Multi-Layer payload + step parser."""
    slide_png = sim_dir / "slide.png"
    save_image_pil(Image.new("RGB", (64, 36), (255, 255, 255)), slide_png)

    slide = SlideData(
        page=1,
        original_img=str(slide_png),
        text_edits=[TextEdit(id="t1", bbox_1000=[80, 60, 180, 520], old_text="植物的光合作用", new_text="新標題")],
        extracted_objects=[
            ExtractedObject(id="obj1", label="太陽能量圖示", selected=True, bbox_1000=[125, 695, 415, 860]),
            ExtractedObject(id="obj2", label="綠色葉片插圖", selected=True, bbox_1000=[438, 605, 875, 920]),
        ],
    )
    prompt_bundle = generate_zero_api_prompts(slide)
    hero = prompt_bundle["primary_step"]["prompt"]

    # Prompt engineering quality checks for Nano Banana 3.0 multi-layer output:
    assert "不要拼在同一張圖" in hero or "嚴禁" in hero
    assert "透明" in hero
    assert "不透明" in hero  # Layer 0 must stay opaque!
    assert "16:9" in hero
    assert "棋盤" not in hero and "白底" not in hero  # Never mention checkerboard or white bg!
    assert "※" not in hero and "watch_in" not in hero

    # API multi-layer payload compliance check
    payload = build_multi_layer_payload(slide_png, extra_notes="太陽能量圖示、綠色葉片插圖")
    assert_no_banned_params(payload)
    assert "background" not in payload["response_format"]

    # Verify _extract_images_from_interaction_result handles nested inline_data parts & outputs too
    b0 = base64.b64encode(b"IMG_BG").decode("ascii")
    b1 = base64.b64encode(b"IMG_FG1").decode("ascii")
    b2 = base64.b64encode(b"IMG_FG2").decode("ascii")
    nested_result = types.SimpleNamespace(
        steps=[
            types.SimpleNamespace(
                type="model_output",
                parts=[
                    types.SimpleNamespace(inline_data=types.SimpleNamespace(data=b0)),
                    types.SimpleNamespace(inline_data=types.SimpleNamespace(data=b1)),
                ],
            ),
            types.SimpleNamespace(
                type="model_output",
                outputs=[types.SimpleNamespace(data=b2)],
            ),
        ]
    )
    imgs = _extract_images_from_interaction_result(nested_result)
    assert imgs == [b"IMG_BG", b"IMG_FG1", b"IMG_FG2"]
