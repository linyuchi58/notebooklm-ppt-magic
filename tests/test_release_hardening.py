"""v1.0.0 release hardening: local-only API access, workspace path confinement, size-normalized
clean backgrounds, and page-aware Nano Banana 3 aspect ratios."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.engines.gemini_engine import (
    assert_no_banned_params,
    build_hard_mask_inpaint_payload,
    closest_aspect_ratio,
)
from app.engines.image_io import save_image_pil
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def hard_tmp_dir() -> Path:
    tmp = PROJECT_ROOT / "workspace" / "_pytest_發布強化測試"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    yield tmp
    shutil.rmtree(tmp, ignore_errors=True)


def _png_bytes(size: tuple[int, int], color=(240, 240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_cors_only_allows_local_pages_and_rejects_foreign_hosts(hard_tmp_dir: Path) -> None:
    client = TestClient(create_app(base_dir=hard_tmp_dir))

    ok = client.get("/api/health", headers={"Origin": "http://localhost:8000"})
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:8000"
    assert ok.json()["version"]

    evil = client.get("/api/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in evil.headers

    # DNS-rebinding style request with a foreign Host header is refused
    rebound = client.get("/api/health", headers={"Host": "evil.example.com"})
    assert rebound.status_code == 400


def test_put_slide_cannot_point_at_files_outside_workspace(hard_tmp_dir: Path) -> None:
    client = TestClient(create_app(base_dir=hard_tmp_dir))
    r = client.post("/api/project/upload", files={"file": ("測試頁.png", _png_bytes((1600, 900)), "image/png")})
    assert r.status_code == 200
    slide = r.json()["project"]["slides"][0]
    original = slide["original_img"]

    secret = hard_tmp_dir / "secret.txt"  # outside workspace/
    secret.write_text("TOP SECRET", encoding="utf-8")

    slide["original_img"] = str(secret)
    slide["clean_bg_img"] = str(secret)
    slide["extracted_objects"] = [
        {"id": "../../evil", "label": "x", "bbox_1000": [0, 0, 500, 500], "alpha_png": str(secret)}
    ]
    saved = client.put("/api/slides/1", json=slide).json()["slide"]
    assert saved["original_img"] == original
    assert saved["clean_bg_img"] is None
    assert saved["extracted_objects"][0]["alpha_png"] is None
    assert "/" not in saved["extracted_objects"][0]["id"] and ".." not in saved["extracted_objects"][0]["id"]

    body = client.get("/api/slides/1/original-image").content
    assert b"TOP SECRET" not in body


def test_returned_clean_bg_is_resized_to_exact_page_size(hard_tmp_dir: Path) -> None:
    client = TestClient(create_app(base_dir=hard_tmp_dir))
    r = client.post("/api/project/upload", files={"file": ("頁.png", _png_bytes((1600, 900)), "image/png")})
    slide = r.json()["project"]["slides"][0]
    w, h = slide["width_px"], slide["height_px"]

    # Gemini-style 2K return with a slightly different size
    up = client.post(
        "/api/slides/1/upload-layer",
        data={"target_type": "clean_bg"},
        files={"file": ("bg.png", _png_bytes((2048, 1152)), "image/png")},
    )
    assert up.status_code == 200
    bg_rel = up.json()["result"]["clean_bg_img"]
    with Image.open(hard_tmp_dir / bg_rel) as im:
        assert im.size == (w, h)


def test_aspect_ratio_follows_page_shape(hard_tmp_dir: Path) -> None:
    assert closest_aspect_ratio(13.333, 7.5) == "16:9"
    assert closest_aspect_ratio(8.27, 11.69) == "3:4"
    assert closest_aspect_ratio(11.69, 8.27) == "4:3"

    a4 = hard_tmp_dir / "A4直式.png"
    save_image_pil(Image.new("RGB", (1811, 2560), "white"), a4)
    mask = hard_tmp_dir / "遮罩.png"
    save_image_pil(Image.new("L", (1811, 2560), 0), mask)
    payload = build_hard_mask_inpaint_payload(a4, mask)
    assert payload["response_format"]["aspect_ratio"] == "3:4"
    assert_no_banned_params(payload)
