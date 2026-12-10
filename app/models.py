"""Pydantic data models strictly compatible with shared_schema.json (extended for A4, fonts & multi-format)."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator


def _clamp_bbox(v: list[int | float]) -> list[int]:
    if len(v) != 4:
        raise ValueError("bbox_1000 must contain exactly 4 integers: [ymin, xmin, ymax, xmax]")
    ymin, xmin, ymax, xmax = [int(round(max(0, min(1000, float(x))))) for x in v]
    if ymax <= ymin:
        ymax = min(1000, ymin + 1)
    if xmax <= xmin:
        xmax = min(1000, xmin + 1)
    return [ymin, xmin, ymax, xmax]


FontFamily = Literal["Microsoft JhengHei", "DFKai-SB"]
TextEditMode = Literal["overlay", "gemini_render", "erase_only"]


class TextEdit(BaseModel):
    id: str
    bbox_1000: list[int] = Field(description="[ymin, xmin, ymax, xmax] in 0..1000")
    old_text: str = ""
    new_text: str = ""
    erase_only: bool = False
    edit_mode: TextEditMode = "overlay"
    font_family: FontFamily = "Microsoft JhengHei"
    font_pt: int = 24
    bold: bool = False
    color_hex: str = "#1E293B"
    align: Literal["left", "center", "right"] = "left"

    @field_validator("bbox_1000", mode="before")
    @classmethod
    def validate_bbox(cls, v: list[int | float]) -> list[int]:
        return _clamp_bbox(v)

    @model_validator(mode="after")
    def sync_erase_and_mode(self) -> "TextEdit":
        if self.edit_mode == "erase_only":
            self.erase_only = True
        elif self.erase_only and self.edit_mode == "overlay":
            self.edit_mode = "erase_only"
        return self


class ExtractedObject(BaseModel):
    id: str
    label: str = "插圖物件"
    selected: bool = True
    is_full_canvas_layer: bool = True
    bbox_1000: list[int] = Field(description="[ymin, xmin, ymax, xmax] in 0..1000")
    raw_cutout_img: str | None = None
    alpha_png: str | None = None
    vector_svg: str | None = None
    alpha_status: str | None = None

    @field_validator("bbox_1000", mode="before")
    @classmethod
    def validate_bbox(cls, v: list[int | float]) -> list[int]:
        return _clamp_bbox(v)


class SlideData(BaseModel):
    page: int
    original_img: str
    clean_bg_img: str | None = None
    svg_master: str | None = None
    width_px: int = 2560
    height_px: int = 1440
    width_in: float = 13.333
    height_in: float = 7.5
    has_native_text: bool = False
    text_edits: list[TextEdit] = Field(default_factory=list)
    extracted_objects: list[ExtractedObject] = Field(default_factory=list)
    scanned: bool = False
    notes: str = ""


class ProjectState(BaseModel):
    project_id: str
    title: str = "未命名簡報專案"
    pdf_path: str = ""
    source_format: str = "pdf"  # pdf | pptx | image
    doc_type: str = "slides_16_9"  # slides_16_9 | a4_portrait | a4_landscape | custom
    slide_size_inches: list[float] = Field(default_factory=lambda: [13.333, 7.5])
    slides: list[SlideData] = Field(default_factory=list)


class ScanRequest(BaseModel):
    api_key: str | None = None
    mode: Literal["zero_api", "api"] = "zero_api"


class AutoProcessRequest(BaseModel):
    api_key: str
    strategy: Literal[
        "multi_layer",
        "mask_and_cutout",
        "inpaint_only",
        "cutout_only",
        "seamless_text_edit",
    ] = "multi_layer"
    include_svg_layering: bool = False


class SimulateReturnRequest(BaseModel):
    target: Literal["clean_bg", "object", "all"] = "all"
    object_id: str | None = None
    simulate_fake_checkerboard: bool = False


class RegionTextRequest(BaseModel):
    bbox_1000: list[int]
    mode: Literal["zero_api", "api"] = "zero_api"
    api_key: str | None = None
    auto_split: bool = True

    @field_validator("bbox_1000", mode="before")
    @classmethod
    def validate_bbox(cls, v: list[int | float]) -> list[int]:
        return _clamp_bbox(v)
