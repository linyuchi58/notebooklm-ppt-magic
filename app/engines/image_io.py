"""Safe file I/O utilities for Windows Traditional Chinese paths and Google Drive.

CRITICAL RULES:
- Never call cv2.imread() or cv2.imwrite() directly on paths containing Traditional Chinese.
- Always use pathlib.Path, Pillow, np.fromfile/cv2.imdecode, cv2.imencode + Path.write_bytes.
- Always specify encoding="utf-8" for text, JSON, and SVG files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


def ensure_parent(path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def read_image_pil(path: str | Path, mode: str | None = None) -> Image.Image:
    """Read an image safely from any Windows Unicode path using Pillow."""
    p = Path(path)
    with Image.open(p) as img:
        img.load()
        if mode is not None and img.mode != mode:
            return img.convert(mode)
        return img.copy()


def save_image_pil(img: Image.Image, path: str | Path, fmt: str = "PNG") -> Path:
    """Save a Pillow Image safely to any Windows Unicode path."""
    p = ensure_parent(path)
    img.save(p, format=fmt)
    return p


def read_image_cv2(path: str | Path, flags: int = cv2.IMREAD_UNCHANGED) -> np.ndarray:
    """Read an image into an OpenCV ndarray safely from Unicode paths."""
    p = Path(path)
    data = np.fromfile(str(p), dtype=np.uint8)
    if data.size == 0:
        raise FileNotFoundError(f"Cannot read image bytes from: {p}")
    arr = cv2.imdecode(data, flags)
    if arr is None:
        raise ValueError(f"Failed to decode image: {p}")
    return arr


def save_image_cv2(arr: np.ndarray, path: str | Path, ext: str = ".png") -> Path:
    """Encode and write an OpenCV ndarray safely to Unicode paths."""
    p = ensure_parent(path)
    ok, buf = cv2.imencode(ext, arr)
    if not ok:
        raise ValueError(f"Failed to encode image as {ext} for {p}")
    p.write_bytes(buf.tobytes())
    return p


def read_text_utf8(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def write_text_utf8(path: str | Path, content: str) -> Path:
    p = ensure_parent(path)
    p.write_text(content, encoding="utf-8")
    return p


def read_json_utf8(path: str | Path) -> Any:
    return json.loads(read_text_utf8(path))


def write_json_utf8(path: str | Path, data: Any) -> Path:
    return write_text_utf8(path, json.dumps(data, ensure_ascii=False, indent=2))
