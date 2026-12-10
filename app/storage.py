"""Workspace storage, project state persistence, and workspace/watch_in auto-ingestion."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from app.engines.alpha_engine import process_object_layer
from app.engines.image_io import read_json_utf8, write_json_utf8
from app.engines.svg_engine import convert_png_to_svg
from app.models import ExtractedObject, ProjectState, SlideData


def _safe_file_token(value: str) -> str:
    """Make an object id safe to embed in a filename (no path separators / traversal)."""
    return re.sub(r"[^0-9A-Za-z_\-一-鿿]+", "_", str(value)).strip("_") or "obj"


def _unique_object_id(slide: SlideData) -> str:
    idx = len(slide.extracted_objects) + 1
    existing = {o.id for o in slide.extracted_objects}
    while f"obj{idx}" in existing:
        idx += 1
    return f"obj{idx}"


class WorkspaceManager:
    """Manages project JSON state and workspace subdirectories safely on Windows Unicode paths."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)
        self.workspace_dir = self.base_dir / "workspace"
        self.pages_dir = self.workspace_dir / "pages"
        self.out_dir = self.workspace_dir / "out"
        self.watch_in_dir = self.workspace_dir / "watch_in"
        self.watch_processed_dir = self.watch_in_dir / "processed"
        self.projects_dir = self.workspace_dir / "projects"
        self.current_state_file = self.workspace_dir / "current_project.json"

        for d in (
            self.workspace_dir,
            self.pages_dir,
            self.out_dir,
            self.watch_in_dir,
            self.watch_processed_dir,
            self.projects_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def to_rel_posix(self, path: str | Path) -> str:
        """Convert an absolute path inside base_dir to clean POSIX relative path (e.g. workspace/out/a.png)."""
        p = Path(path)
        try:
            return p.resolve().relative_to(self.base_dir.resolve()).as_posix()
        except Exception:
            return p.as_posix()

    def resolve(self, rel_or_abs: str | Path) -> Path:
        p = Path(rel_or_abs)
        if p.is_absolute():
            return p
        return self.base_dir / p

    def save_project(self, project: ProjectState) -> ProjectState:
        data = project.model_dump()
        write_json_utf8(self.current_state_file, data)
        write_json_utf8(self.projects_dir / f"{project.project_id}.json", data)
        return project

    def load_current_project(self) -> ProjectState | None:
        if not self.current_state_file.exists():
            return None
        try:
            data = read_json_utf8(self.current_state_file)
            return ProjectState.model_validate(data)
        except Exception:
            return None

    def get_slide(self, project: ProjectState, page: int) -> SlideData:
        for s in project.slides:
            if s.page == page:
                return s
        raise KeyError(f"找不到第 {page} 頁簡報。")

    def ingest_object_image(
        self,
        project: ProjectState,
        page: int,
        object_id: str,
        raw_image_bytes: bytes,
        is_full_canvas_layer: bool | None = None,
    ) -> dict[str, Any]:
        """Save raw cutout -> run true-alpha rescue & tight bbox crop -> vectorize SVG -> update schema."""
        slide = self.get_slide(project, page)
        target_obj: ExtractedObject | None = None
        for obj in slide.extracted_objects:
            if obj.id == object_id:
                target_obj = obj
                break
        if target_obj is None:
            raise KeyError(f"第 {page} 頁找不到物件 {object_id}。")

        file_id = _safe_file_token(object_id)
        raw_path = self.out_dir / f"{project.project_id}_p{page}_{file_id}_raw.png"
        alpha_path = self.out_dir / f"{project.project_id}_p{page}_{file_id}_alpha.png"
        svg_path = self.out_dir / f"{project.project_id}_p{page}_{file_id}.svg"
        raw_path.write_bytes(raw_image_bytes)

        # Auto-determine full canvas if caller didn't explicitly specify
        if is_full_canvas_layer is None:
            from app.engines.image_io import read_image_pil

            im = read_image_pil(raw_path)
            ratio = im.width / max(im.height, 1)
            is_full = im.width >= 960 and abs(ratio - (16.0 / 9.0)) < 0.12
        else:
            is_full = is_full_canvas_layer

        proc = process_object_layer(
            raw_img_path=raw_path,
            out_alpha_png_path=alpha_path,
            is_full_canvas_layer=is_full,
            fallback_bbox_1000=target_obj.bbox_1000,
        )
        svg_info = convert_png_to_svg(alpha_path, svg_path, prefer_vtracer=True)

        target_obj.is_full_canvas_layer = is_full
        target_obj.raw_cutout_img = self.to_rel_posix(raw_path)
        target_obj.alpha_png = self.to_rel_posix(alpha_path)
        target_obj.vector_svg = self.to_rel_posix(svg_path)
        target_obj.bbox_1000 = proc["bbox_1000"]
        target_obj.alpha_status = proc["alpha_status"]
        target_obj.selected = True

        self.save_project(project)
        return {
            "object": target_obj.model_dump(),
            "alpha_status": proc["alpha_status"],
            "bbox_1000": proc["bbox_1000"],
            "cropped_size": proc["cropped_size"],
            "svg_engine": svg_info["engine"],
        }

    def ingest_clean_bg(
        self,
        project: ProjectState,
        page: int,
        image_bytes: bytes,
    ) -> dict[str, Any]:
        """Save clean background PNG for a page and update project state."""
        slide = self.get_slide(project, page)
        bg_path = self.out_dir / f"{project.project_id}_page_{page:02d}_bg.png"
        # Re-save normalized via Pillow so JPEG/WebP drops also become clean PNG
        import io
        from PIL import Image
        from app.engines.image_io import save_image_pil

        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
        # Gemini usually returns 2K images (e.g. 2048x1152, or 3:4 for A4) that differ from the 2560px page.
        # Normalize to the page's exact pixel size so bbox_1000 coordinates, previews and PDF/PPTX
        # exports stay perfectly aligned with the original page.
        target_w, target_h = int(slide.width_px or 0), int(slide.height_px or 0)
        if target_w > 0 and target_h > 0 and rgb.size != (target_w, target_h):
            rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        save_image_pil(rgb, bg_path, fmt="PNG")

        slide.clean_bg_img = self.to_rel_posix(bg_path)
        self.save_project(project)
        return {"page": page, "clean_bg_img": slide.clean_bg_img}

    @staticmethod
    def _bbox_iou_and_dist(a: list[int], b: list[int]) -> tuple[float, float]:
        ay1, ax1, ay2, ax2 = a
        by1, bx1, by2, bx2 = b
        iy1, ix1 = max(ay1, by1), max(ax1, bx1)
        iy2, ix2 = min(ay2, by2), min(ax2, bx2)
        inter = max(0, iy2 - iy1) * max(0, ix2 - ix1)
        area_a = max(1, (ay2 - ay1) * (ax2 - ax1))
        area_b = max(1, (by2 - by1) * (bx2 - bx1))
        iou = inter / float(area_a + area_b - inter)
        acx, acy = (ax1 + ax2) * 0.5, (ay1 + ay2) * 0.5
        bcx, bcy = (bx1 + bx2) * 0.5, (by1 + by2) * 0.5
        dist = ((acx - bcx) ** 2 + (acy - bcy) ** 2) ** 0.5
        return iou, dist

    def ingest_layers_batch(
        self,
        project: ProjectState,
        page: int,
        files: list[tuple[str, bytes]],
    ) -> dict[str, Any]:
        """Nano Banana 3.0 One-Shot Batch Ingestion:
        Accepts multiple PNGs dropped together (e.g., Layer 0 clean BG + Layers 1..N objects),
        automatically distinguishes the clean background from isolated foreground objects,
        runs alpha rescue + tight bbox crop + SVG vectorization on every foreground layer,
        and spatially matches each layer to existing checked objects (or auto-creates new ones!).
        """
        import io
        import cv2
        import numpy as np
        from PIL import Image
        from app.engines.alpha_engine import compute_tight_bbox, inspect_and_rescue_alpha
        from app.engines.image_io import read_image_pil
        from app.engines.mask_engine import bbox_1000_to_px, px_to_bbox_1000

        slide = self.get_slide(project, page)
        if not files:
            return {"count": 0, "items": []}

        # Load downscaled original slide + preserved-region mask for ultra-reliable Layer 0 identification
        # AND color-histogram matching for tightly-cropped non-16:9 object layers!
        orig_path = self.resolve(slide.original_img)
        orig_full_rgb: Image.Image | None = None
        orig_small: np.ndarray | None = None
        preserve_mask_small: np.ndarray | None = None
        eval_w, eval_h = 320, 180
        if orig_path.exists():
            orig_full_rgb = read_image_pil(orig_path, mode="RGB")
            orig_small = np.array(orig_full_rgb.resize((eval_w, eval_h), Image.Resampling.BOX), dtype=np.float32)
            pm = np.ones((eval_h, eval_w), dtype=bool)
            for te in slide.text_edits:
                x1, y1, x2, y2 = bbox_1000_to_px(te.bbox_1000, eval_w, eval_h)
                pm[y1:y2, x1:x2] = False
            for o in slide.extracted_objects:
                if o.selected:
                    x1, y1, x2, y2 = bbox_1000_to_px(o.bbox_1000, eval_w, eval_h)
                    pm[y1:y2, x1:x2] = False
            if int(np.sum(pm)) >= 200:
                preserve_mask_small = pm

        def _fg_hsv_hist(rgba_im: Image.Image) -> np.ndarray | None:
            a = np.array(rgba_im.convert("RGBA"), dtype=np.uint8)
            fg = a[:, :, 3] > 30
            if int(np.sum(fg)) < 16:
                return None
            bgr = cv2.cvtColor(a[:, :, :3], cv2.COLOR_RGB2BGR)
            hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], fg.astype(np.uint8) * 255, [24, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist)
            return hist

        # Pre-analyze each uploaded image
        analyzed: list[dict[str, Any]] = []
        for idx, (fname, raw_bytes) in enumerate(files):
            with Image.open(io.BytesIO(raw_bytes)) as im:
                im.load()
                rgba = im.convert("RGBA")
                w, h = rgba.size

            arr = np.array(rgba, dtype=np.uint8)
            alpha = arr[:, :, 3]
            border_alpha = np.concatenate([alpha[0, :], alpha[-1, :], alpha[:, 0], alpha[:, -1]])
            has_real_alpha_border = float(np.mean(border_alpha < 25)) >= 0.15

            rescued, alpha_status = inspect_and_rescue_alpha(rgba)
            rescued_arr = np.array(rescued, dtype=np.uint8)
            fg_ratio = float(np.mean(rescued_arr[:, :, 3] > 20))
            x1, y1, x2, y2 = compute_tight_bbox(rescued, alpha_threshold=12)
            bbox_1000 = px_to_bbox_1000(x1, y1, x2, y2, w, h)
            bbox_area_ratio = ((x2 - x1) * (y2 - y1)) / float(max(1, w * h))

            stem_low = Path(fname).stem.lower()
            name_hint_bg = any(tok in stem_low for tok in ("_bg", "bg_", "clean", "layer0", "layer_0", "底圖", "背景"))
            name_hint_obj = any(tok in stem_low for tok in ("obj", "layer1", "layer2", "layer3", "物件", "圖層"))

            # Original-slide preserved-region similarity (works even on pure-white minimalist slides!)
            orig_preserved_mae = 999.0
            if orig_small is not None and preserve_mask_small is not None and not has_real_alpha_border:
                cand_small = np.array(
                    rgba.convert("RGB").resize((eval_w, eval_h), Image.Resampling.BOX),
                    dtype=np.float32,
                )
                diff = np.abs(cand_small - orig_small)[preserve_mask_small]
                orig_preserved_mae = float(np.mean(diff))

            # Score how likely this image is the full-bleed clean background (Layer 0)
            bg_score = 0.0
            if name_hint_bg:
                bg_score += 10.0
            if not has_real_alpha_border and alpha_status != "rescued_checkerboard":
                bg_score += 2.0
                if orig_preserved_mae < 18.0:
                    bg_score += 6.0  # Strong visual match to original slide's preserved background!
                elif orig_preserved_mae < 32.0:
                    bg_score += 3.0
            if fg_ratio > 0.68:
                bg_score += 3.0
            if bbox_area_ratio > 0.72:
                bg_score += 2.5
            if has_real_alpha_border or alpha_status == "rescued_checkerboard":
                bg_score -= 8.0
            if name_hint_obj and not name_hint_bg:
                bg_score -= 3.0

            analyzed.append(
                {
                    "idx": idx,
                    "filename": fname,
                    "raw_bytes": raw_bytes,
                    "rescued_crop": rescued.crop((x1, y1, x2, y2)),
                    "w": w,
                    "h": h,
                    "has_real_alpha_border": has_real_alpha_border,
                    "alpha_status": alpha_status,
                    "fg_ratio": fg_ratio,
                    "bbox_area_ratio": bbox_area_ratio,
                    "bbox_1000": bbox_1000,
                    "orig_preserved_mae": orig_preserved_mae,
                    "bg_score": bg_score,
                }
            )

        # Pick at most ONE clean background candidate (if clearly opaque / matches preserved slide / bg-named)
        bg_candidate: dict[str, Any] | None = None
        if len(analyzed) == 1:
            if analyzed[0]["bg_score"] >= 4.0:
                bg_candidate = analyzed[0]
        else:
            best = max(analyzed, key=lambda x: (x["bg_score"], -x["orig_preserved_mae"], x["fg_ratio"]))
            if best["bg_score"] >= 3.5:
                bg_candidate = best

        results: list[dict[str, Any]] = []
        if bg_candidate is not None:
            bg_res = self.ingest_clean_bg(project, page, bg_candidate["raw_bytes"])
            results.append(
                {
                    "filename": bg_candidate["filename"],
                    "assigned_to": "clean_bg",
                    "label": f"第 {page} 頁乾淨底圖",
                    "detail": f"「{bg_candidate['filename']}」→ 自動辨識為乾淨底圖 (Layer 0)",
                    "result": bg_res,
                }
            )

        fg_items = [a for a in analyzed if a is not bg_candidate]

        # Pre-compute reference HSV histograms for existing slide objects (for tightly-cropped non-16:9 fallback matching!)
        obj_ref_hists: dict[str, np.ndarray] = {}
        if orig_full_rgb is not None:
            ow, oh = orig_full_rgb.size
            for obj in slide.extracted_objects:
                ox1, oy1, ox2, oy2 = bbox_1000_to_px(obj.bbox_1000, ow, oh)
                ref_crop = orig_full_rgb.crop((ox1, oy1, ox2, oy2))
                ref_rgba, _ = inspect_and_rescue_alpha(ref_crop)
                h_ref = _fg_hsv_hist(ref_rgba)
                if h_ref is not None:
                    obj_ref_hists[obj.id] = h_ref

        # Spatially & visually match each foreground layer against existing slide objects
        available_objs = list(slide.extracted_objects)
        used_obj_ids: set[str] = set()

        for fg in fg_items:
            ratio = fg["w"] / max(fg["h"], 1)
            is_full = fg["w"] >= 800 and abs(ratio - (16.0 / 9.0)) < 0.14
            stem_low = Path(fg["filename"]).stem.lower()

            matched_obj: ExtractedObject | None = None

            # 1) Direct filename match (e.g., p1_obj2.png or label in filename)
            for obj in available_objs:
                if obj.id in used_obj_ids:
                    continue
                if obj.id.lower() in stem_low or (obj.label and obj.label in fg["filename"]):
                    matched_obj = obj
                    break

            # 2) Spatial overlap / proximity match on full-canvas layers (Nano Banana 3 native!)
            if matched_obj is None and is_full and available_objs:
                best_obj: ExtractedObject | None = None
                best_score = -1e9
                for obj in available_objs:
                    if obj.id in used_obj_ids:
                        continue
                    iou, dist = self._bbox_iou_and_dist(fg["bbox_1000"], obj.bbox_1000)
                    if iou > 0.05 or dist < 280.0:
                        score = iou * 1000.0 - dist + (50.0 if obj.selected else 0.0)
                        if score > best_score:
                            best_score = score
                            best_obj = obj
                matched_obj = best_obj

            # 3) Visual HSV color-histogram match for tightly-cropped non-16:9 object images!
            if matched_obj is None and not is_full and obj_ref_hists:
                fg_hist = _fg_hsv_hist(fg["rescued_crop"])
                if fg_hist is not None:
                    best_obj = None
                    best_corr = 0.25
                    for obj in available_objs:
                        if obj.id in used_obj_ids or obj.id not in obj_ref_hists:
                            continue
                        corr = float(cv2.compareHist(fg_hist, obj_ref_hists[obj.id], cv2.HISTCMP_CORREL))
                        if corr > best_corr:
                            best_corr = corr
                            best_obj = obj
                    matched_obj = best_obj

            # 4) If still unmatched, auto-create a new movable transparent object at exact coordinates!
            if matched_obj is None:
                next_idx = len(slide.extracted_objects) + 1
                new_id = f"obj{next_idx}"
                while any(o.id == new_id for o in slide.extracted_objects):
                    next_idx += 1
                    new_id = f"obj{next_idx}"
                clean_stem = re.sub(r"^(?:page[_-]?\d+|p\d+|layer[_-]?\d+)[_-]*", "", Path(fg["filename"]).stem, flags=re.IGNORECASE).strip()
                label = clean_stem if (clean_stem and len(clean_stem) <= 16 and not clean_stem.isdigit()) else f"拆解圖層物件 {next_idx}"
                matched_obj = ExtractedObject(
                    id=new_id,
                    label=label,
                    selected=True,
                    is_full_canvas_layer=is_full,
                    bbox_1000=fg["bbox_1000"],
                )
                slide.extracted_objects.append(matched_obj)

            used_obj_ids.add(matched_obj.id)
            obj_res = self.ingest_object_image(
                project,
                page,
                matched_obj.id,
                fg["raw_bytes"],
                is_full_canvas_layer=is_full,
            )
            results.append(
                {
                    "filename": fg["filename"],
                    "assigned_to": f"object:{matched_obj.id}",
                    "object_id": matched_obj.id,
                    "label": matched_obj.label,
                    "alpha_status": obj_res["alpha_status"],
                    "bbox_1000": obj_res["bbox_1000"],
                    "detail": f"「{fg['filename']}」→ 自動對位「{matched_obj.label}」({obj_res['alpha_status']})",
                    "result": obj_res,
                }
            )

        self.save_project(project)
        return {"count": len(results), "items": results}

    def scan_watch_in(self, project: ProjectState, default_page: int = 1) -> list[dict[str, Any]]:
        """Auto-ingest any PNG/JPG/WebP files placed in ./workspace/watch_in.

        Supports BOTH:
        1. Explicit page-numbered filenames (e.g. p1_bg.png, page_02_obj1.png, 第1頁_底圖.png)
        2. Unrenamed Nano Banana 3.0 batch downloads (e.g. Gemini_Generated_Image_xxx.png) ->
           automatically batch-classified & spatially matched onto `default_page`!
        """
        ingested: list[dict[str, Any]] = []
        valid_exts = {".png", ".jpg", ".jpeg", ".webp"}
        unmatched_batch_files: list[tuple[Path, bytes]] = []

        for file_path in sorted(self.watch_in_dir.iterdir()):
            if not file_path.is_file() or file_path.suffix.lower() not in valid_exts:
                continue

            stem = file_path.stem
            m_page = re.search(r"(?:page[_-]?|p|第)(\d+)", stem, flags=re.IGNORECASE)
            if not m_page:
                unmatched_batch_files.append((file_path, file_path.read_bytes()))
                continue

            page_num = int(m_page.group(1))
            try:
                slide = self.get_slide(project, page_num)
            except KeyError:
                unmatched_batch_files.append((file_path, file_path.read_bytes()))
                continue

            raw_bytes = file_path.read_bytes()
            stem_lower = stem.lower()

            if any(tok in stem_lower for tok in ("_bg", "bg_", "clean", "底圖", "背景")):
                res = self.ingest_clean_bg(project, page_num, raw_bytes)
                ingested.append(
                    {
                        "file": file_path.name,
                        "type": "clean_bg",
                        "page": page_num,
                        "detail": f"第 {page_num} 頁乾淨底圖已自動對號入座",
                        "result": res,
                    }
                )
            else:
                matched_obj: ExtractedObject | None = None
                for obj in slide.extracted_objects:
                    if obj.id.lower() in stem_lower or (obj.label and obj.label in stem):
                        matched_obj = obj
                        break

                if matched_obj is None:
                    new_id = _unique_object_id(slide)
                    label = re.sub(r"^(?:page[_-]?\d+|p\d+|第\d+頁)[_-]*", "", stem, flags=re.IGNORECASE) or new_id
                    matched_obj = ExtractedObject(
                        id=new_id,
                        label=label,
                        selected=True,
                        is_full_canvas_layer=True,
                        bbox_1000=[250, 250, 750, 750],
                    )
                    slide.extracted_objects.append(matched_obj)

                res = self.ingest_object_image(project, page_num, matched_obj.id, raw_bytes)
                ingested.append(
                    {
                        "file": file_path.name,
                        "type": "object",
                        "page": page_num,
                        "object_id": matched_obj.id,
                        "label": matched_obj.label,
                        "alpha_status": res["alpha_status"],
                        "detail": f"第 {page_num} 頁物件「{matched_obj.label}」已完成去背裁切與 SVG 轉檔",
                        "result": res,
                    }
                )

            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            dest = self.watch_processed_dir / f"{ts}_{file_path.name}"
            try:
                shutil.move(str(file_path), str(dest))
            except Exception:
                file_path.unlink(missing_ok=True)

        # Smart Nano Banana 3.0 batch ingestion for unrenamed files (e.g. Gemini_Generated_Image_*.png)
        if unmatched_batch_files and project.slides:
            target_page = default_page
            try:
                self.get_slide(project, target_page)
            except KeyError:
                target_page = project.slides[0].page

            batch_res = self.ingest_layers_batch(
                project,
                target_page,
                [(fp.name, raw) for fp, raw in unmatched_batch_files],
            )
            for item in batch_res["items"]:
                ingested.append(
                    {
                        "file": item["filename"],
                        "type": "clean_bg" if item["assigned_to"] == "clean_bg" else "object",
                        "page": target_page,
                        "detail": item["detail"],
                        "result": item["result"],
                    }
                )
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            for fp, _ in unmatched_batch_files:
                dest = self.watch_processed_dir / f"{ts}_{fp.name}"
                try:
                    shutil.move(str(fp), str(dest))
                except Exception:
                    fp.unlink(missing_ok=True)

        return ingested
