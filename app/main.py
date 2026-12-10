"""All-in-One FastAPI Server for NotebookLM 簡報拆解與物件動畫微調工作台 (Port 8000)."""

from __future__ import annotations

import io
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image

from app import __version__
from app.engines.alpha_engine import process_object_layer
from app.engines.compose_engine import (
    build_merged_images_zip,
    build_merged_pdf,
    compose_slide_image,
)
from app.engines.docx_engine import build_docx
from app.engines.gemini_engine import (
    generate_zero_api_prompts,
    run_api_hard_mask_inpaint,
    run_api_multi_layer,
    run_api_seamless_text_edit,
    run_api_single_object_cutout,
    run_api_svg_layering,
    scan_slide_local_heuristic,
    scan_slide_with_gemini,
)
from app.engines.image_io import read_image_pil
from app.engines.mask_engine import (
    bbox_1000_to_px,
    generate_annotated_guide,
    generate_hard_mask,
    local_inpaint_clean_bg,
)
from app.engines.ocr_engine import extract_region_text
from app.engines.pdf_engine import (
    classify_doc_type,
    convert_pptx_to_slides,
    create_demo_a4_scanned_exam_pdf,
    create_demo_photosynthesis_pdf,
    get_demo_slide_presets,
    ingest_single_image_to_slide,
    render_pdf_to_pngs,
)
from app.engines.pptx_engine import build_assets_zip, build_pptx
from app.engines.svg_engine import convert_png_to_svg
from app.models import (
    AutoProcessRequest,
    ExtractedObject,
    ProjectState,
    RegionTextRequest,
    ScanRequest,
    SimulateReturnRequest,
    SlideData,
    TextEdit,
)
from app.storage import WorkspaceManager

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"

# Only same-machine pages may call this local API. A wildcard origin would let ANY website the
# teacher happens to visit read/modify local projects through http://127.0.0.1:8000.
LOCAL_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"
_SAFE_ID_RE = re.compile(r"[^0-9A-Za-z_\-一-鿿]+")


def default_data_root() -> Path:
    """Where workspace/ lives. Installed builds set NBPPT_DATA_DIR to a user-writable folder
    (e.g. %LOCALAPPDATA%\\SlideCutStudio); source checkouts keep using the project folder."""
    env_dir = (os.environ.get("NBPPT_DATA_DIR") or "").strip()
    return Path(env_dir) if env_dir else BASE_DIR


def create_app(base_dir: str | Path | None = None) -> FastAPI:
    root = Path(base_dir) if base_dir is not None else default_data_root()
    store = WorkspaceManager(root)

    app = FastAPI(
        title="圖文拆剪師：簡報 × PDF 秒改工坊",
        version=__version__,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Block DNS-rebinding attacks: only accept requests addressed to this machine.
    extra_hosts = [h.strip() for h in (os.environ.get("NBPPT_ALLOWED_HOSTS") or "").split(",") if h.strip()]
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "[::1]", "::1", "testserver", *extra_hosts],
    )
    app.state.store = store
    app.state.base_dir = root

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _require_project() -> ProjectState:
        proj = store.load_current_project()
        if proj is None:
            raise HTTPException(status_code=404, detail="尚未載入簡報專案，請先上傳 PDF 或載入範例簡報。")
        return proj

    def _inside_workspace(path_str: str | None) -> bool:
        if not path_str:
            return False
        try:
            store.resolve(path_str).resolve().relative_to(store.workspace_dir.resolve())
            return True
        except Exception:
            return False

    def _sanitize_slide_paths(new: SlideData, old: SlideData) -> None:
        """Browser-sent slides may only reference files inside workspace/ (never arbitrary disk paths)."""
        new.original_img = old.original_img  # immutable: always the server-rendered page
        if new.clean_bg_img and not _inside_workspace(new.clean_bg_img):
            new.clean_bg_img = old.clean_bg_img
        if new.svg_master and not _inside_workspace(new.svg_master):
            new.svg_master = old.svg_master
        for obj in new.extracted_objects:
            obj.id = _SAFE_ID_RE.sub("_", obj.id).strip("_") or "obj"
            for attr in ("raw_cutout_img", "alpha_png", "vector_svg"):
                val = getattr(obj, attr)
                if val and not _inside_workspace(val):
                    setattr(obj, attr, None)
        for te in new.text_edits:
            te.id = _SAFE_ID_RE.sub("_", te.id).strip("_") or "t"

    def _collect_erase_bboxes(slide: SlideData) -> list[list[int]]:
        bboxes: list[list[int]] = [te.bbox_1000 for te in slide.text_edits]
        for obj in slide.extracted_objects:
            if obj.selected:
                bboxes.append(obj.bbox_1000)
        return bboxes

    @app.get("/")
    def serve_index() -> FileResponse:
        index_html = STATIC_DIR / "index.html"
        if not index_html.exists():
            raise HTTPException(status_code=500, detail="找不到前端介面檔案 index.html。")
        return FileResponse(str(index_html), media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": "圖文拆剪師：簡報 × PDF 秒改工坊",
            "version": __version__,
            "workspace": str(store.workspace_dir),
            "watch_in": str(store.watch_in_dir),
        }

    @app.get("/api/project")
    def get_project() -> dict[str, Any]:
        proj = store.load_current_project()
        return {"project": proj.model_dump() if proj else None}

    @app.post("/api/project/demo")
    def load_demo_project() -> dict[str, Any]:
        """Create and load the built-in 3-page Photosynthesis teaching demo PDF."""
        project_id = "demo_photosynthesis"
        pdf_path = store.workspace_dir / "光合作用教學範例_3頁.pdf"
        create_demo_photosynthesis_pdf(pdf_path)

        pages_subdir = store.pages_dir / project_id
        rendered = render_pdf_to_pngs(pdf_path, pages_subdir, target_width=2560)
        presets = get_demo_slide_presets()

        slides: list[SlideData] = []
        for item in rendered:
            p_num = item["page"]
            preset = presets.get(p_num, {"text_edits": [], "extracted_objects": []})
            slides.append(
                SlideData(
                    page=p_num,
                    original_img=store.to_rel_posix(item["path"]),
                    width_px=item["width"],
                    height_px=item["height"],
                    width_in=item.get("width_in", 13.333),
                    height_in=item.get("height_in", 7.5),
                    has_native_text=item.get("has_native_text", False),
                    text_edits=[TextEdit.model_validate(t) for t in preset["text_edits"]],
                    extracted_objects=[ExtractedObject.model_validate(o) for o in preset["extracted_objects"]],
                    scanned=True,
                )
            )

        proj = ProjectState(
            project_id=project_id,
            title="光合作用教學簡報（3 頁內建範例）",
            pdf_path=store.to_rel_posix(pdf_path),
            source_format="pdf",
            doc_type="slides_16_9",
            slide_size_inches=[13.333, 7.5],
            slides=slides,
        )
        store.save_project(proj)
        return {"project": proj.model_dump(), "message": "已成功載入 3 頁光合作用教學範例簡報！"}

    @app.post("/api/project/demo-a4")
    def load_demo_a4_project() -> dict[str, Any]:
        """Create and load the built-in A4 Portrait scanned exam PDF (標楷體 + 微軟正黑體 + 格線表格)."""
        project_id = "demo_a4_exam"
        pdf_path = store.workspace_dir / "A4掃描自然科評量範例.pdf"
        create_demo_a4_scanned_exam_pdf(pdf_path)

        pages_subdir = store.pages_dir / project_id
        rendered = render_pdf_to_pngs(pdf_path, pages_subdir, target_width=2560)
        first = rendered[0]
        w_in = first.get("width_in", 8.27)
        h_in = first.get("height_in", 11.69)

        slides = [
            SlideData(
                page=item["page"],
                original_img=store.to_rel_posix(item["path"]),
                width_px=item["width"],
                height_px=item["height"],
                width_in=item.get("width_in", w_in),
                height_in=item.get("height_in", h_in),
                has_native_text=item.get("has_native_text", False),
                scanned=False,
            )
            for item in rendered
        ]
        proj = ProjectState(
            project_id=project_id,
            title="A4 掃描考卷範例（標楷體＋表格）",
            pdf_path=store.to_rel_posix(pdf_path),
            source_format="pdf",
            doc_type="a4_portrait",
            slide_size_inches=[w_in, h_in],
            slides=slides,
        )
        store.save_project(proj)
        return {
            "project": proj.model_dump(),
            "message": "已載入 A4 直式掃描考卷範例！可試用「手動框選改字」（自動辨識標楷體／自動分割多格式列），再匯出修改後 PDF 或合併圖片！",
        }

    @app.post("/api/project/upload")
    @app.post("/api/project/upload-pdf")
    async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
        """Universal file upload: supports PDF (16:9 / A4 portrait / A4 landscape), PPTX/PPT, and single images (PNG/JPG/WebP)."""
        filename = file.filename or "uploaded_file.pdf"
        ext = Path(filename).suffix.lower()
        supported_imgs = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        if ext not in ({".pdf", ".pptx", ".ppt"} | supported_imgs):
            raise HTTPException(
                status_code=400,
                detail="支援上傳格式：PDF (.pdf)、簡報 (.pptx / .ppt)、或單張圖片 (.png / .jpg / .webp)。",
            )

        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="上傳的檔案是空的。")

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", Path(filename).stem).strip() or "document"
        project_id = f"proj_{ts}"
        dup = 2
        while (store.pages_dir / project_id).exists() or (store.projects_dir / f"{project_id}.json").exists():
            project_id = f"proj_{ts}_{dup}"  # two uploads in the same second must not overwrite each other
            dup += 1
        saved_src = store.workspace_dir / f"{safe_stem}_{ts}{ext}"
        saved_src.write_bytes(raw_bytes)
        pages_subdir = store.pages_dir / project_id

        pdf_rel = ""
        extracted_text_map: dict[int, list[dict[str, Any]]] = {}
        source_format = "pdf"

        try:
            if ext == ".pdf":
                rendered = render_pdf_to_pngs(saved_src, pages_subdir, target_width=2560)
                pdf_rel = store.to_rel_posix(saved_src)
                source_format = "pdf"
            elif ext in (".pptx", ".ppt"):
                conv = convert_pptx_to_slides(saved_src, pages_subdir, target_width=2560)
                rendered = conv["pages"]
                if conv.get("pdf_path"):
                    pdf_rel = store.to_rel_posix(conv["pdf_path"])
                extracted_text_map = conv.get("extracted_text_map", {})
                source_format = "pptx"
            else:
                rendered = [ingest_single_image_to_slide(raw_bytes, pages_subdir)]
                source_format = "image"
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"檔案解析失敗：{exc}") from exc

        if not rendered:
            raise HTTPException(status_code=400, detail="檔案沒有包含任何頁面。")

        first = rendered[0]
        w_in = float(first.get("width_in", 13.333))
        h_in = float(first.get("height_in", 7.5))
        doc_type = classify_doc_type(w_in, h_in)

        slides = [
            SlideData(
                page=item["page"],
                original_img=store.to_rel_posix(item["path"]),
                width_px=item["width"],
                height_px=item["height"],
                width_in=float(item.get("width_in", w_in)),
                height_in=float(item.get("height_in", h_in)),
                has_native_text=bool(item.get("has_native_text", False)),
                text_edits=[TextEdit.model_validate(t) for t in extracted_text_map.get(item["page"], [])],
            )
            for item in rendered
        ]

        doc_type_label = {
            "slides_16_9": "16:9 簡報",
            "a4_portrait": "A4 直式文件",
            "a4_landscape": "A4 橫式文件",
            "custom": "自訂比例",
        }.get(doc_type, doc_type)

        proj = ProjectState(
            project_id=project_id,
            title=safe_stem,
            pdf_path=pdf_rel,
            source_format=source_format,
            doc_type=doc_type,
            slide_size_inches=[w_in, h_in],
            slides=slides,
        )
        store.save_project(proj)
        return {
            "project": proj.model_dump(),
            "message": f"成功匯入「{safe_stem}」（{doc_type_label}，共 {len(slides)} 頁）！",
        }

    @app.put("/api/slides/{page}")
    def update_slide(page: int, slide_payload: SlideData) -> dict[str, Any]:
        proj = _require_project()
        replaced = False
        for i, s in enumerate(proj.slides):
            if s.page == page:
                slide_payload.page = page
                _sanitize_slide_paths(slide_payload, s)
                # Page geometry is owned by the server render, not the browser
                slide_payload.width_px, slide_payload.height_px = s.width_px, s.height_px
                slide_payload.width_in, slide_payload.height_in = s.width_in, s.height_in
                slide_payload.has_native_text = s.has_native_text
                proj.slides[i] = slide_payload
                replaced = True
                break
        if not replaced:
            raise HTTPException(status_code=404, detail=f"找不到第 {page} 頁。")
        store.save_project(proj)
        return {"project": proj.model_dump(), "slide": slide_payload.model_dump()}

    @app.post("/api/slides/{page}/scan")
    def scan_slide(page: int, req: ScanRequest) -> dict[str, Any]:
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        slide_img_path = store.resolve(slide.original_img)
        if not slide_img_path.exists():
            raise HTTPException(status_code=404, detail="找不到該頁原圖 PNG。")

        use_api = req.mode == "api" and bool((req.api_key or "").strip())
        if use_api:
            try:
                result = scan_slide_with_gemini(slide_img_path, req.api_key or "")
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Gemini 3.8 Flash 掃描失敗：{exc}") from exc
        else:
            is_demo = proj.project_id == "demo_photosynthesis"
            pdf_p = store.resolve(proj.pdf_path) if proj.pdf_path else None
            result = scan_slide_local_heuristic(
                slide_img_path,
                page,
                is_demo_project=is_demo,
                pdf_path=pdf_p,
                has_native_text=slide.has_native_text,
                page_height_in=slide.height_in,
            )

        # Preserve already extracted PNG/SVG references if IDs match
        existing_objs = {o.id: o for o in slide.extracted_objects}
        new_objs: list[ExtractedObject] = []
        for raw_o in result["extracted_objects"]:
            obj = ExtractedObject.model_validate(raw_o)
            if obj.id in existing_objs and existing_objs[obj.id].alpha_png:
                obj.alpha_png = existing_objs[obj.id].alpha_png
                obj.vector_svg = existing_objs[obj.id].vector_svg
                obj.raw_cutout_img = existing_objs[obj.id].raw_cutout_img
                obj.alpha_status = existing_objs[obj.id].alpha_status
            new_objs.append(obj)

        slide.text_edits = [TextEdit.model_validate(t) for t in result["text_edits"]]
        slide.extracted_objects = new_objs
        slide.scanned = True
        store.save_project(proj)
        return {
            "source": result["source"],
            "slide": slide.model_dump(),
            "project": proj.model_dump(),
        }

    @app.get("/api/slides/{page}/prompts")
    def get_zero_api_prompts(page: int) -> dict[str, Any]:
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return generate_zero_api_prompts(slide)

    @app.get("/api/slides/{page}/original-image")
    def download_original_image(page: int) -> Response:
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        orig_path = store.resolve(slide.original_img)
        if not orig_path.exists():
            raise HTTPException(status_code=404, detail="找不到該頁原圖 PNG。")
        fname = quote(f"第{page}頁_原圖.png")
        return Response(
            content=orig_path.read_bytes(),
            media_type="image/png",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.post("/api/slides/{page}/extract-region-text")
    def api_extract_region_text(page: int, req: RegionTextRequest) -> dict[str, Any]:
        """Auto-detect existing text & style inside a manually drawn text-edit box."""
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        orig_path = store.resolve(slide.original_img)
        if not orig_path.exists():
            raise HTTPException(status_code=404, detail="找不到該頁原圖 PNG。")
        pdf_path = store.resolve(proj.pdf_path) if proj.pdf_path else None

        return extract_region_text(
            pdf_path=pdf_path,
            slide_img_path=orig_path,
            page_num=page,
            bbox_1000=req.bbox_1000,
            api_key=req.api_key,
            mode=req.mode,
            page_height_in=slide.height_in,
            auto_split=req.auto_split,
        )

    @app.get("/api/slides/{page}/hard-mask")
    def download_hard_mask(page: int) -> Response:
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        orig_img = read_image_pil(store.resolve(slide.original_img))
        mask_path = store.out_dir / f"{proj.project_id}_page_{page:02d}_mask.png"
        generate_hard_mask(orig_img.width, orig_img.height, _collect_erase_bboxes(slide), mask_path)
        fname = quote(f"第{page}頁_黑白硬遮罩.png")
        return Response(
            content=mask_path.read_bytes(),
            media_type="image/png",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/slides/{page}/annotated-guide")
    def download_annotated_guide(page: int) -> Response:
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        guide_path = store.out_dir / f"{proj.project_id}_page_{page:02d}_guide.png"
        generate_annotated_guide(
            store.resolve(slide.original_img),
            slide.text_edits,
            slide.extracted_objects,
            guide_path,
        )
        fname = quote(f"第{page}頁_標註輔助圖.png")
        return Response(
            content=guide_path.read_bytes(),
            media_type="image/png",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.post("/api/slides/{page}/upload-layer")
    async def upload_layer(
        page: int,
        target_type: str = Form(...),  # "clean_bg" or "object"
        object_id: str | None = Form(default=None),
        is_full_canvas_layer: str | None = Form(default=None),
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        """Mode B Dropzone: ingest a clean background or raw object cutout from Gemini Web."""
        proj = _require_project()
        img_bytes = await file.read()
        if not img_bytes:
            raise HTTPException(status_code=400, detail="上傳的圖片檔為空。")

        if target_type == "gemini_edited_page":
            res = store.ingest_clean_bg(proj, page, img_bytes)
            slide = store.get_slide(proj, page)
            # Mark all non-erase text edits on this page as gemini_render so neither preview nor PDF/PPTX double-draws text!
            for te in slide.text_edits:
                if not te.erase_only and te.edit_mode != "erase_only":
                    te.edit_mode = "gemini_render"
            store.save_project(proj)
            return {
                "message": f"第 {page} 頁 Gemini 無縫改字成品已套用（已自動關閉重複疊字，可直接匯出 PDF／圖片／PPT）！",
                "result": res,
                "project": proj.model_dump(),
            }

        if target_type == "clean_bg":
            res = store.ingest_clean_bg(proj, page, img_bytes)
            return {
                "message": f"第 {page} 頁乾淨底圖已就定位！",
                "result": res,
                "project": proj.model_dump(),
            }

        if target_type == "object":
            if not object_id:
                raise HTTPException(status_code=400, detail="請指定對應的物件 ID。")
            full_flag: bool | None = None
            if is_full_canvas_layer is not None and is_full_canvas_layer != "":
                full_flag = is_full_canvas_layer.lower() in ("true", "1", "yes")
            try:
                res = store.ingest_object_image(proj, page, object_id, img_bytes, is_full_canvas_layer=full_flag)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            return {
                "message": f"物件已完成去背救援 ({res['alpha_status']})、緊密裁切與 SVG 向量化！",
                "result": res,
                "project": proj.model_dump(),
            }

        raise HTTPException(status_code=400, detail=f"不支援的 target_type: {target_type}")

    @app.post("/api/slides/{page}/upload-layers-batch")
    async def upload_layers_batch(
        page: int,
        files: list[UploadFile] = File(...),
    ) -> dict[str, Any]:
        """Nano Banana 3.0 One-Shot Multi-File Dropzone:
        Drop all returned PNGs at once; backend automatically distinguishes Layer 0 clean background
        from isolated foreground objects, runs alpha rescue + tight crop + SVG, and spatially aligns every layer!"""
        proj = _require_project()
        loaded: list[tuple[str, bytes]] = []
        for idx, f in enumerate(files, start=1):
            raw = await f.read()
            if raw:
                loaded.append((f.filename or f"layer_{idx}.png", raw))
        if not loaded:
            raise HTTPException(status_code=400, detail="請至少上傳一張有效的圖片檔案。")

        try:
            batch_res = store.ingest_layers_batch(proj, page, loaded)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        details = "；".join(item["detail"] for item in batch_res["items"])
        return {
            "message": f"已完成 {batch_res['count']} 張圖層智慧對位：{details}",
            "batch": batch_res,
            "project": proj.model_dump(),
        }

    @app.post("/api/slides/{page}/simulate-return")
    def simulate_layer_return(page: int, req: SimulateReturnRequest) -> dict[str, Any]:
        """Zero-API offline simulation / classroom preview:
        Synthesizes clean background (local inpainting) and extracts selected objects from the slide
        (optionally on a fake checkerboard background) and runs them through the EXACT real ingestion pipeline
        (alpha rescue -> tight bbox -> SVG vectorization)."""
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        orig_path = store.resolve(slide.original_img)
        orig_img = read_image_pil(orig_path, mode="RGB")
        w, h = orig_img.size
        summary: list[str] = []

        if req.target in ("clean_bg", "all"):
            mask_path = store.out_dir / f"{proj.project_id}_page_{page:02d}_sim_mask.png"
            generate_hard_mask(w, h, _collect_erase_bboxes(slide), mask_path, padding_px=8)
            tmp_bg = store.out_dir / f"{proj.project_id}_page_{page:02d}_sim_bg.png"
            local_inpaint_clean_bg(orig_path, mask_path, tmp_bg)
            store.ingest_clean_bg(proj, page, tmp_bg.read_bytes())
            summary.append("已合成乾淨底圖並補齊擦除區")

        if req.target in ("object", "all"):
            targets = [
                o
                for o in slide.extracted_objects
                if (req.object_id and o.id == req.object_id) or (not req.object_id and o.selected)
            ]
            for obj in targets:
                x1, y1, x2, y2 = bbox_1000_to_px(obj.bbox_1000, w, h)
                crop_rgb = orig_img.crop((x1, y1, x2, y2))

                if req.simulate_fake_checkerboard:
                    # First rescue border background to alpha, then composite onto fake gray/white checkerboard
                    # to prove our fake-checkerboard alpha rescue works live!
                    from app.engines.alpha_engine import inspect_and_rescue_alpha

                    rescued_rgba, _ = inspect_and_rescue_alpha(crop_rgb)
                    cw, ch = rescued_rgba.size
                    yy, xx = np.indices((ch, cw))
                    checker = (((xx // 16) + (yy // 16)) % 2 == 0)
                    bg_arr = np.where(checker[:, :, None], 255, 204).astype(np.uint8)
                    bg_arr = np.repeat(bg_arr, 3, axis=2)
                    bg_img = Image.fromarray(bg_arr, mode="RGB").convert("RGBA")
                    composed = Image.alpha_composite(bg_img, rescued_rgba).convert("RGB")
                    buf = io.BytesIO()
                    composed.save(buf, format="PNG")
                    raw_bytes = buf.getvalue()
                else:
                    # Place cropped object onto a full-canvas white/uniform canvas at its true position
                    # so tight-crop reverse bbox_1000 is exercised end-to-end!
                    border_px = np.array(crop_rgb)
                    edge_col = tuple(int(v) for v in np.median(border_px[0, :, :], axis=0))
                    full_canvas = Image.new("RGB", (w, h), edge_col)
                    full_canvas.paste(crop_rgb, (x1, y1))
                    buf = io.BytesIO()
                    full_canvas.save(buf, format="PNG")
                    raw_bytes = buf.getvalue()

                res = store.ingest_object_image(
                    proj,
                    page,
                    obj.id,
                    raw_bytes,
                    is_full_canvas_layer=(not req.simulate_fake_checkerboard),
                )
                summary.append(f"物件「{obj.label}」({res['alpha_status']}, SVG={res['svg_engine']})")

        return {
            "message": "；".join(summary) if summary else "沒有可模擬處理的項目。",
            "project": proj.model_dump(),
        }

    @app.post("/api/slides/{page}/auto-process")
    def api_auto_process(page: int, req: AutoProcessRequest) -> dict[str, Any]:
        """Mode A: Full-Auto execution via gemini-nano-banana-3 (v1beta, timeout=360_000, zero banned params)."""
        proj = _require_project()
        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        orig_path = store.resolve(slide.original_img)
        orig_img = read_image_pil(orig_path)
        logs: list[str] = []

        try:
            if req.strategy == "multi_layer":
                selected_names = "、".join(o.label for o in slide.extracted_objects if o.selected)
                ml_res = run_api_multi_layer(
                    orig_path,
                    store.out_dir,
                    page=page,
                    api_key=req.api_key,
                    extra_notes=selected_names,
                )
                batch_inputs: list[tuple[str, bytes]] = [
                    (f"p{page}_bg_layer0.png", Path(ml_res["clean_bg_path"]).read_bytes())
                ]
                for idx, fg_p in enumerate(ml_res["foreground_raw_paths"], start=1):
                    batch_inputs.append((f"p{page}_layer{idx}.png", Path(fg_p).read_bytes()))
                batch_res = store.ingest_layers_batch(proj, page, batch_inputs)
                logs.append(f"Nano Banana 3 多圖層一次拆解完成（共 {batch_res['count']} 層）")
                logs.extend(item["detail"] for item in batch_res["items"])

            elif req.strategy == "seamless_text_edit":
                guide_p = store.out_dir / f"{proj.project_id}_page_{page:02d}_guide.png"
                generate_annotated_guide(orig_path, slide.text_edits, [], guide_p)
                out_bg_p = store.out_dir / f"{proj.project_id}_page_{page:02d}_bg.png"
                run_api_seamless_text_edit(orig_path, guide_p, slide, out_bg_p, api_key=req.api_key)
                store.ingest_clean_bg(proj, page, out_bg_p.read_bytes())
                # Gemini already drew the new text into the page: never overlay a second copy (iron rule 6)
                for te in slide.text_edits:
                    if not te.erase_only and te.edit_mode != "erase_only":
                        te.edit_mode = "gemini_render"
                logs.append("Nano Banana 3 掃描文件無縫改字融合完成（已自動關閉重複疊字）")

            else:
                if req.strategy in ("mask_and_cutout", "inpaint_only"):
                    mask_p = store.out_dir / f"{proj.project_id}_page_{page:02d}_mask.png"
                    generate_hard_mask(orig_img.width, orig_img.height, _collect_erase_bboxes(slide), mask_p)
                    bg_p = store.out_dir / f"{proj.project_id}_page_{page:02d}_bg.png"
                    run_api_hard_mask_inpaint(orig_path, mask_p, bg_p, api_key=req.api_key)
                    store.ingest_clean_bg(proj, page, bg_p.read_bytes())
                    logs.append("黑白硬遮罩擦除補背景完成")

                if req.strategy in ("mask_and_cutout", "cutout_only"):
                    for obj in slide.extracted_objects:
                        if not obj.selected:
                            continue
                        raw_p = store.out_dir / f"{proj.project_id}_p{page}_{obj.id}_raw.png"
                        run_api_single_object_cutout(orig_path, obj.label, obj.bbox_1000, raw_p, api_key=req.api_key)
                        store.ingest_object_image(proj, page, obj.id, raw_p.read_bytes(), is_full_canvas_layer=True)
                        logs.append(f"物件「{obj.label}」透明去背、緊密裁切與 SVG 轉檔完成")

            if req.include_svg_layering:
                svg_master_p = store.out_dir / f"{proj.project_id}_page_{page:02d}_master.svg"
                run_api_svg_layering(orig_path, svg_master_p, api_key=req.api_key)
                slide.svg_master = store.to_rel_posix(svg_master_p)
                logs.append("已額外產出分層總圖 SVG (SVG_LAYERING)")

        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Nano Banana 3 API 執行失敗：{exc}") from exc

        store.save_project(proj)
        return {"message": "；".join(logs), "project": proj.model_dump()}

    @app.post("/api/watch-in/scan")
    def scan_watch_in(page: int = 1) -> dict[str, Any]:
        proj = _require_project()
        ingested = store.scan_watch_in(proj, default_page=page)
        return {
            "count": len(ingested),
            "ingested": ingested,
            "project": proj.model_dump(),
        }

    @app.get("/api/export/pptx")
    def export_pptx() -> Response:
        proj = _require_project()
        out_pptx = store.out_dir / f"{proj.project_id}_分層動畫簡報.pptx"
        build_pptx(proj, root, out_pptx)
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", proj.title).strip() or proj.project_id
        fname = quote(f"{safe_title}_分層動畫可編輯.pptx")
        return Response(
            content=out_pptx.read_bytes(),
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/export/assets-zip")
    def export_assets_zip() -> Response:
        proj = _require_project()
        out_zip = store.out_dir / f"{proj.project_id}_PNG_SVG素材包.zip"
        build_assets_zip(proj, root, out_zip)
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", proj.title).strip() or proj.project_id
        fname = quote(f"{safe_title}_PNG_SVG素材包.zip")
        return Response(
            content=out_zip.read_bytes(),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/export/merged-image")
    def export_merged_image(
        page: int = 1,
        scan_blend: bool = False,
        all_pages: bool = False,
    ) -> Response:
        """Export flattened merged high-res PNG for current page (or ZIP of all merged pages)."""
        proj = _require_project()
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", proj.title).strip() or proj.project_id

        if all_pages and len(proj.slides) > 1:
            out_zip = store.out_dir / f"{proj.project_id}_合併圖檔.zip"
            build_merged_images_zip(proj, root, out_zip, scan_blend=scan_blend)
            fname = quote(f"{safe_title}_全部合併圖檔.zip")
            return Response(
                content=out_zip.read_bytes(),
                media_type="application/zip",
                headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
            )

        try:
            slide = store.get_slide(proj, page)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        composed = compose_slide_image(slide, root, scan_blend=scan_blend)
        buf = io.BytesIO()
        composed.save(buf, format="PNG")
        fname = quote(f"{safe_title}_第{page}頁_合併輸出.png")
        return Response(
            content=buf.getvalue(),
            media_type="image/png",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/export/pdf")
    def export_merged_pdf(scan_blend: bool = True) -> Response:
        """Export modified document (A4 portrait/landscape or 16:9) back to print-ready PDF."""
        proj = _require_project()
        out_pdf = store.out_dir / f"{proj.project_id}_無縫修改版.pdf"
        build_merged_pdf(proj, root, out_pdf, scan_blend=scan_blend)
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", proj.title).strip() or proj.project_id
        fname = quote(f"{safe_title}_無縫修改版.pdf")
        return Response(
            content=out_pdf.read_bytes(),
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/export/docx")
    def export_docx(layout_mode: str = "exact") -> Response:
        """Convert PDF / scanned document into editable Word (.docx).

        - layout_mode='exact' (default): 99% visual fidelity (clean background behind text + exact-position floating TextBoxes & Tables)
        - layout_mode='flow': plain flowing paragraphs & tables in reading order
        """
        proj = _require_project()
        mode = "flow" if (layout_mode or "").lower() == "flow" else "exact"
        suffix = "純文書流動" if mode == "flow" else "高還原版面"
        out_docx = store.out_dir / f"{proj.project_id}_{suffix}.docx"
        build_docx(proj, root, out_docx, layout_mode=mode)
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", proj.title).strip() or proj.project_id
        fname = quote(f"{safe_title}_{suffix}.docx")
        return Response(
            content=out_docx.read_bytes(),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )

    @app.get("/api/files/{rel_path:path}")
    def serve_workspace_file(rel_path: str) -> Response:
        """Serve PNG/SVG files strictly within workspace/ safely across Windows Unicode paths."""
        target = (root / rel_path).resolve()
        ws_root = store.workspace_dir.resolve()
        try:
            target.relative_to(ws_root)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="禁止存取 workspace 以外的檔案。") from exc

        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="檔案不存在。")

        suffix = target.suffix.lower()
        media_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".svg": "image/svg+xml; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".pdf": "application/pdf",
        }
        return Response(
            content=target.read_bytes(),
            media_type=media_map.get(suffix, "application/octet-stream"),
            headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app()
