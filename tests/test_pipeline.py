"""Comprehensive pytest verification suite running directly under Windows G:\\ Traditional Chinese path."""

from __future__ import annotations

import base64
import io
import shutil
import types
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Pt

from app.engines.alpha_engine import inspect_and_rescue_alpha, process_object_layer
from app.engines.gemini_engine import (
    BANNED_NANO_BANANA_PARAMS,
    NANO_BANANA_MODEL_ID,
    VISION_MODEL_ID,
    _extract_images_from_interaction_result,
    assert_no_banned_params,
    build_hard_mask_inpaint_payload,
    build_multi_layer_payload,
    build_single_object_cutout_payload,
    build_svg_layering_payload,
)
from app.engines.image_io import (
    read_image_cv2,
    read_image_pil,
    read_json_utf8,
    read_text_utf8,
    save_image_cv2,
    save_image_pil,
    write_json_utf8,
    write_text_utf8,
)
from app.engines.mask_engine import generate_hard_mask
from app.engines.pdf_engine import create_demo_photosynthesis_pdf, render_pdf_to_pngs
from app.engines.pptx_engine import DEFAULT_FONT_NAME, build_assets_zip, build_pptx
from app.engines.svg_engine import convert_png_to_svg
from app.main import create_app
from app.models import ExtractedObject, ProjectState, SlideData, TextEdit

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def chinese_tmp_dir() -> Path:
    """Create a temporary workspace with Traditional Chinese characters inside the actual G:\\ project."""
    tmp = PROJECT_ROOT / "workspace" / "_pytest_繁體中文測試暫存"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    yield tmp
    shutil.rmtree(tmp, ignore_errors=True)


def test_traditional_chinese_path_io(chinese_tmp_dir: Path) -> None:
    """Verify safe PNG (PIL + OpenCV imdecode/imencode), JSON, and SVG I/O on Windows Chinese paths."""
    img = Image.new("RGBA", (120, 80), (34, 197, 94, 255))
    pil_path = chinese_tmp_dir / "圖片資料夾_中文" / "葉綠體_測試.png"
    save_image_pil(img, pil_path)
    loaded_pil = read_image_pil(pil_path, mode="RGBA")
    assert loaded_pil.size == (120, 80)

    cv_arr = read_image_cv2(pil_path)
    assert cv_arr.shape == (80, 120, 4)
    cv_out = chinese_tmp_dir / "圖片資料夾_中文" / "編碼輸出_繁體.png"
    save_image_cv2(cv_arr, cv_out)
    assert cv_out.exists() and cv_out.stat().st_size > 100

    json_path = chinese_tmp_dir / "設定_繁體.json"
    write_json_utf8(json_path, {"標題": "植物的光合作用", "頁數": 3})
    assert read_json_utf8(json_path)["標題"] == "植物的光合作用"

    svg_path = chinese_tmp_dir / "向量_中文.svg"
    write_text_utf8(svg_path, '<svg xmlns="http://www.w3.org/2000/svg"><title>光合作用</title></svg>')
    assert "光合作用" in read_text_utf8(svg_path)


def test_pdf_render_2560_and_binary_hard_mask(chinese_tmp_dir: Path) -> None:
    """Verify PyMuPDF renders 3-page demo PDF to 2560x1440 PNGs and exact lossless {0, 255} hard mask."""
    pdf_path = chinese_tmp_dir / "光合作用_測試.pdf"
    create_demo_photosynthesis_pdf(pdf_path)
    assert pdf_path.exists() and pdf_path.stat().st_size > 5000

    pages = render_pdf_to_pngs(pdf_path, chinese_tmp_dir / "頁面輸出", target_width=2560)
    assert len(pages) == 3
    for p in pages:
        assert p["width"] == 2560
        assert p["height"] == 1440
        assert p["path"].exists()

    mask_path = chinese_tmp_dir / "黑白硬遮罩_第1頁.png"
    generate_hard_mask(2560, 1440, [[100, 100, 300, 500]], mask_path, padding_px=0)
    mask_img = read_image_pil(mask_path, mode="L")
    assert mask_img.size == (2560, 1440)
    arr = np.array(mask_img)
    unique_vals = set(np.unique(arr).tolist())
    assert unique_vals == {0, 255}
    # Inside [100,100,300,500] -> center pixel (x=768, y=288) must be 255
    assert int(arr[288, 768]) == 255
    # Outside -> top-left corner (0, 0) must be 0
    assert int(arr[0, 0]) == 0


def test_fake_transparency_rescue_white_and_checkerboard(chinese_tmp_dir: Path) -> None:
    """Verify automatic alpha rescue for both opaque white background and gray/white fake checkerboard."""
    # Case 1: Opaque white background with vibrant red circle
    white_img = Image.new("RGB", (300, 300), (255, 255, 255))
    d1 = ImageDraw.Draw(white_img)
    d1.ellipse([80, 80, 220, 220], fill=(220, 38, 38), outline=(153, 27, 27), width=4)
    rescued_w, status_w = inspect_and_rescue_alpha(white_img)
    assert status_w == "rescued_white"
    arr_w = np.array(rescued_w)
    assert int(arr_w[5, 5, 3]) == 0       # corner transparent
    assert int(arr_w[150, 150, 3]) == 255  # object center opaque

    # Case 2: Opaque fake gray-white checkerboard (255 & 204) with green leaf-like diamond
    yy, xx = np.indices((320, 320))
    checker = (((xx // 16) + (yy // 16)) % 2 == 0)
    bg_arr = np.repeat(np.where(checker[:, :, None], 255, 204).astype(np.uint8), 3, axis=2)
    checker_img = Image.fromarray(bg_arr, mode="RGB")
    d2 = ImageDraw.Draw(checker_img)
    d2.polygon([(160, 60), (250, 160), (160, 260), (70, 160)], fill=(22, 163, 74), outline=(20, 83, 45))
    rescued_c, status_c = inspect_and_rescue_alpha(checker_img)
    assert status_c == "rescued_checkerboard"
    arr_c = np.array(rescued_c)
    assert int(arr_c[4, 4, 3]) == 0
    assert int(arr_c[4, 24, 3]) == 0      # second checkerboard shade also removed
    assert int(arr_c[160, 160, 3]) == 255  # green foreground intact


def test_tight_bbox_crop_and_exact_reverse_coordinates(chinese_tmp_dir: Path) -> None:
    """Verify full-canvas transparent layer is tightly cropped and bbox_1000 maps back accurately."""
    canvas = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    # Exact rectangle: x1=960 (500/1000), y1=270 (250/1000), x2=1440 (750/1000), y2=810 (750/1000)
    draw.rectangle([960, 270, 1439, 809], fill=(59, 130, 246, 255))

    raw_path = chinese_tmp_dir / "全畫布透明層.png"
    alpha_out = chinese_tmp_dir / "緊密裁切輸出.png"
    save_image_pil(canvas, raw_path)

    res = process_object_layer(raw_path, alpha_out, is_full_canvas_layer=True)
    assert res["alpha_status"] == "true_alpha"
    assert res["cropped_size"] == [480, 540]
    ymin, xmin, ymax, xmax = res["bbox_1000"]
    assert abs(ymin - 250) <= 1
    assert abs(xmin - 500) <= 1
    assert abs(ymax - 750) <= 1
    assert abs(xmax - 750) <= 1


def test_svg_vectorization_primary_and_fallback(chinese_tmp_dir: Path) -> None:
    """Verify colored SVG generation using vtracer primary AND OpenCV polygon fallback."""
    rgba = Image.new("RGBA", (220, 220), (0, 0, 0, 0))
    draw = ImageDraw.Draw(rgba)
    draw.ellipse([30, 30, 190, 190], fill=(251, 191, 36, 255), outline=(217, 119, 6, 255), width=6)
    draw.ellipse([70, 70, 150, 150], fill=(34, 197, 94, 255))
    png_path = chinese_tmp_dir / "物件_向量化測試.png"
    save_image_pil(rgba, png_path)

    svg_primary = chinese_tmp_dir / "物件_vtracer.svg"
    res1 = convert_png_to_svg(png_path, svg_primary, prefer_vtracer=True)
    content1 = read_text_utf8(svg_primary)
    assert "<svg" in content1.lower() and "<path" in content1.lower()
    assert res1["engine"] == "vtracer"

    svg_fallback = chinese_tmp_dir / "物件_opencv.svg"
    res2 = convert_png_to_svg(png_path, svg_fallback, prefer_vtracer=False)
    content2 = read_text_utf8(svg_fallback)
    assert res2["engine"] == "opencv_fallback"
    assert "<svg" in content2.lower() and "<path" in content2.lower()


def test_pptx_native_layers_and_assets_zip(chinese_tmp_dir: Path) -> None:
    """Verify 16:9 PPTX layered assembly: clean bg, named transparent shape, native JhengHei TextBox, no erase_only box."""
    bg_path = chinese_tmp_dir / "底圖_第1頁.png"
    save_image_pil(Image.new("RGB", (1920, 1080), (245, 250, 246)), bg_path)

    obj_png = chinese_tmp_dir / "顯微鏡_透明.png"
    obj_img = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
    ImageDraw.Draw(obj_img).rectangle([10, 10, 190, 290], fill=(14, 165, 233, 255))
    save_image_pil(obj_img, obj_png)

    obj_svg = chinese_tmp_dir / "顯微鏡_向量.svg"
    convert_png_to_svg(obj_png, obj_svg)

    project = ProjectState(
        project_id="test_pptx",
        title="自然科測試簡報",
        pdf_path="dummy.pdf",
        slide_size_inches=[13.333, 7.5],
        slides=[
            SlideData(
                page=1,
                original_img=str(bg_path),
                clean_bg_img=str(bg_path),
                text_edits=[
                    TextEdit(
                        id="t1",
                        bbox_1000=[100, 100, 200, 800],
                        old_text="舊標題",
                        new_text="更新後的繁體標題",
                        erase_only=False,
                        font_pt=32,
                        bold=True,
                        color_hex="#DC2626",
                        align="center",
                    ),
                    TextEdit(
                        id="t2",
                        bbox_1000=[250, 100, 320, 600],
                        old_text="要被純擦除的字",
                        new_text="不應該產生文字框",
                        erase_only=True,
                        font_pt=20,
                    ),
                ],
                extracted_objects=[
                    ExtractedObject(
                        id="obj1",
                        label="顯微鏡插圖",
                        selected=True,
                        is_full_canvas_layer=True,
                        bbox_1000=[300, 600, 800, 900],
                        alpha_png=str(obj_png),
                        vector_svg=str(obj_svg),
                    )
                ],
            )
        ],
    )

    out_pptx = chinese_tmp_dir / "輸出簡報_繁體.pptx"
    build_pptx(project, chinese_tmp_dir, out_pptx)
    assert out_pptx.exists() and out_pptx.stat().st_size > 1000

    prs = Presentation(io.BytesIO(out_pptx.read_bytes()))
    assert abs(prs.slide_width.inches - 13.333) < 0.01
    assert abs(prs.slide_height.inches - 7.5) < 0.01
    assert len(prs.slides) == 1

    shapes = list(prs.slides[0].shapes)
    # 1 background + 1 named object + 1 native textbox (erase_only skipped!) = 3 shapes
    assert len(shapes) == 3
    assert shapes[0].name == "背景底圖_第1頁"
    assert shapes[1].name == "顯微鏡插圖"
    assert abs(shapes[1].left.inches - (0.6 * 13.333)) < 0.05
    assert abs(shapes[1].top.inches - (0.3 * 7.5)) < 0.05

    tb = shapes[2]
    assert tb.has_text_frame
    assert tb.text_frame.text == "更新後的繁體標題"
    assert tb.text_frame.margin_left == 0
    assert tb.text_frame.margin_top == 0
    run = tb.text_frame.paragraphs[0].runs[0]
    assert run.font.name == DEFAULT_FONT_NAME
    assert run.font.size == Pt(32)
    assert run.font.bold is True
    assert 'typeface="Microsoft JhengHei"' in run._r.xml

    # Verify ZIP assets export
    out_zip = chinese_tmp_dir / "素材包_繁體.zip"
    build_assets_zip(project, chinese_tmp_dir, out_zip)
    with zipfile.ZipFile(io.BytesIO(out_zip.read_bytes()), "r") as zf:
        names = zf.namelist()
        assert "project_schema.json" in names
        assert any("顯微鏡插圖.png" in n for n in names)
        assert any("顯微鏡插圖.svg" in n for n in names)


def test_nano_banana_3_api_compliance(chinese_tmp_dir: Path) -> None:
    """Strictly verify NANO_BANANA_3_API_GUIDE.md model IDs, no banned params, and multi-step extraction."""
    assert VISION_MODEL_ID == "gemini-3.8-flash"
    assert NANO_BANANA_MODEL_ID == "gemini-nano-banana-3"

    dummy_png = chinese_tmp_dir / "slide.png"
    dummy_mask = chinese_tmp_dir / "mask.png"
    save_image_pil(Image.new("RGB", (64, 36), (255, 255, 255)), dummy_png)
    save_image_pil(Image.new("L", (64, 36), 0), dummy_mask)

    p_multi = build_multi_layer_payload(dummy_png)
    assert p_multi["model"] == "gemini-nano-banana-3"
    assert "background" not in p_multi["response_format"]

    p_obj = build_single_object_cutout_payload(dummy_png, "葉綠體", [100, 200, 500, 600])
    assert p_obj["response_format"]["background"] == "transparent"
    assert "checkerboard" not in p_obj["input"][0]["text"].lower()

    p_mask = build_hard_mask_inpaint_payload(dummy_png, dummy_mask)
    assert len(p_mask["input"]) == 3

    p_svg = build_svg_layering_payload(dummy_png)
    assert p_svg["config"]["image_config"]["task"] == "SVG_LAYERING"

    # Guard must reject any banned parameter
    for banned in BANNED_NANO_BANANA_PARAMS:
        with pytest.raises(ValueError):
            assert_no_banned_params({"model": NANO_BANANA_MODEL_ID, banned: 0.5})

    # Verify result.steps walker collects ALL model_output images
    fake_result = types.SimpleNamespace(
        steps=[
            types.SimpleNamespace(type="thought", data="ignored"),
            types.SimpleNamespace(type="model_output", data=base64.b64encode(b"layer0_bg").decode("ascii")),
            types.SimpleNamespace(type="model_output", data=base64.b64encode(b"layer1_fg").decode("ascii")),
            types.SimpleNamespace(type="model_output", data=base64.b64encode(b"layer2_fg").decode("ascii")),
        ]
    )
    extracted = _extract_images_from_interaction_result(fake_result)
    assert extracted == [b"layer0_bg", b"layer1_fg", b"layer2_fg"]


def test_fastapi_end_to_end_workflow(chinese_tmp_dir: Path) -> None:
    """Full HTTP integration test: Demo -> Edit -> Prompts -> Simulate Return -> watch_in -> PPTX & ZIP."""
    app = create_app(base_dir=chinese_tmp_dir)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200

    # 1. Load built-in Photosynthesis 3-page demo
    r_demo = client.post("/api/project/demo")
    assert r_demo.status_code == 200
    proj = r_demo.json()["project"]
    assert len(proj["slides"]) == 3
    assert proj["slides"][0]["width_px"] == 2560

    # 2. Edit slide 1 text
    slide1 = proj["slides"][0]
    slide1["text_edits"][0]["new_text"] = "五年級自然：植物的光合作用（已修改）"
    r_put = client.put("/api/slides/1", json=slide1)
    assert r_put.status_code == 200

    # 3. Get Zero-API prompts + original image + hard mask + annotated guide + region OCR
    r_prompts = client.get("/api/slides/1/prompts")
    assert r_prompts.status_code == 200
    steps = r_prompts.json()["steps"]
    assert len(steps) >= 2
    assert steps[0]["primary"] is True
    assert "一次產出" in steps[0]["title"]
    # Verify copied prompts are pure Gemini instructions (no human-only UI notes)
    for st in steps:
        assert "watch_in" not in st["prompt"]
        assert "拖曳至下方回傳區" not in st["prompt"]
        assert "※" not in st["prompt"]
        assert "upload_hint" in st and "return_hint" in st

    # Verify Nano Banana 3.0 one-shot multi-file batch upload & spatial auto-matching
    bg_buf = io.BytesIO()
    bg_canvas = Image.new("RGB", (1280, 720), (247, 251, 246))
    ImageDraw.Draw(bg_canvas).rounded_rectangle([40, 40, 1240, 680], radius=24, fill=(255, 255, 255), outline=(209, 250, 229), width=6)
    bg_canvas.save(bg_buf, format="PNG")

    # Unnamed full-canvas layer 1 at Sun's coordinates ([125, 695, 415, 860])
    sun_buf = io.BytesIO()
    sun_layer = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    ImageDraw.Draw(sun_layer).ellipse([900, 100, 1090, 290], fill=(251, 191, 36, 255))
    sun_layer.save(sun_buf, format="PNG")

    # Unnamed full-canvas layer 2 at Leaf's coordinates ([438, 605, 875, 920])
    leaf_buf = io.BytesIO()
    leaf_layer = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    ImageDraw.Draw(leaf_layer).rectangle([790, 340, 1160, 610], fill=(34, 197, 94, 255))
    leaf_layer.save(leaf_buf, format="PNG")

    # Extra discovered layer 3 (bottom-left badge) NOT in original list -> should auto-create obj3!
    extra_buf = io.BytesIO()
    extra_layer = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    ImageDraw.Draw(extra_layer).ellipse([80, 560, 200, 660], fill=(59, 130, 246, 255))
    extra_layer.save(extra_buf, format="PNG")

    r_batch = client.post(
        "/api/slides/1/upload-layers-batch",
        files=[
            ("files", ("gemini_out_a.png", leaf_buf.getvalue(), "image/png")),
            ("files", ("gemini_out_b.png", bg_buf.getvalue(), "image/png")),
            ("files", ("gemini_out_c.png", extra_buf.getvalue(), "image/png")),
            ("files", ("gemini_out_d.png", sun_buf.getvalue(), "image/png")),
        ],
    )
    assert r_batch.status_code == 200
    batch_items = r_batch.json()["batch"]["items"]
    assert len(batch_items) == 4
    assigned_map = {it["filename"]: it["assigned_to"] for it in batch_items}
    assert assigned_map["gemini_out_b.png"] == "clean_bg"
    assert assigned_map["gemini_out_d.png"] == "object:obj1"  # matched Sun spatially!
    assert assigned_map["gemini_out_a.png"] == "object:obj2"  # matched Leaf spatially!
    assert assigned_map["gemini_out_c.png"].startswith("object:obj3")  # auto-created extra layer!

    assert client.get("/api/slides/1/original-image").status_code == 200
    assert client.get("/api/slides/1/hard-mask").status_code == 200
    assert client.get("/api/slides/1/annotated-guide").status_code == 200

    # Verify manual box region text auto-extraction (WinRT zh-Hant OCR offline)
    r_ocr = client.post(
        "/api/slides/1/extract-region-text",
        json={"bbox_1000": [165, 45, 265, 500], "mode": "zero_api"},
    )
    assert r_ocr.status_code == 200
    assert "光合作用" in r_ocr.json()["text"]

    # 4. Simulate return with fake checkerboard rescue
    r_sim = client.post(
        "/api/slides/1/simulate-return",
        json={"target": "all", "simulate_fake_checkerboard": True},
    )
    assert r_sim.status_code == 200
    updated_s1 = r_sim.json()["project"]["slides"][0]
    assert updated_s1["clean_bg_img"] is not None
    assert updated_s1["extracted_objects"][0]["alpha_status"] == "rescued_checkerboard"
    assert updated_s1["extracted_objects"][0]["vector_svg"] is not None

    # 5. Test workspace/watch_in auto-ingestion
    watch_file = chinese_tmp_dir / "workspace" / "watch_in" / "p2_bg.png"
    save_image_pil(Image.new("RGB", (640, 360), (240, 248, 255)), watch_file)
    r_watch = client.post("/api/watch-in/scan")
    assert r_watch.status_code == 200
    assert r_watch.json()["count"] == 1
    assert r_watch.json()["project"]["slides"][1]["clean_bg_img"] is not None

    # 6. Export PPTX and verify native content
    r_pptx = client.get("/api/export/pptx")
    assert r_pptx.status_code == 200
    prs = Presentation(io.BytesIO(r_pptx.content))
    assert len(prs.slides) == 3
    all_texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    assert any("植物的光合作用（已修改）" in t for t in all_texts)
    shape_names = [sh.name for sh in prs.slides[0].shapes]
    assert "太陽能量圖示" in shape_names

    # 7. Export ZIP package
    r_zip = client.get("/api/export/assets-zip")
    assert r_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        assert "project_schema.json" in zf.namelist()


def test_pptx_untouched_scanned_edits_never_overlap_original(chinese_tmp_dir: Path) -> None:
    """Verify untouched scanned text_edits (new_text == old_text, no clean_bg_img) emit ZERO duplicate TextBoxes,
    while actually-modified text_edits auto-erase their old pixels and emit ONLY the modified TextBox!"""
    orig_p = chinese_tmp_dir / "orig_slide.png"
    im = Image.new("RGB", (1920, 1080), (255, 255, 255))
    ImageDraw.Draw(im).rectangle([100, 100, 700, 220], fill=(15, 23, 42))
    save_image_pil(im, orig_p)

    project = ProjectState(
        project_id="no_overlap_test",
        title="未處理掃描頁防重疊測試",
        pdf_path="dummy.pdf",
        slides=[
            SlideData(
                page=1,
                original_img=str(orig_p),
                clean_bg_img=None,
                text_edits=[
                    TextEdit(
                        id="t1_untouched",
                        bbox_1000=[100, 50, 210, 400],
                        old_text="Let's SEL, 幸福實小",
                        new_text="Let's SEL, 幸福實小",
                    ),
                    TextEdit(
                        id="t2_modified",
                        bbox_1000=[300, 50, 400, 400],
                        old_text="舊副標題",
                        new_text="老師剛改好的新副標題",
                    ),
                ],
            )
        ],
    )
    out_pptx = chinese_tmp_dir / "no_overlap.pptx"
    build_pptx(project, chinese_tmp_dir, out_pptx)

    prs = Presentation(io.BytesIO(out_pptx.read_bytes()))
    tx_texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    # Untouched scanned box t1 MUST NOT be emitted on top of original_img!
    assert tx_texts == ["老師剛改好的新副標題"]

