# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for 圖文拆剪師 (onedir build). Run via packaging\build_release.ps1,
# which keeps all build output on the local disk (never inside the Google Drive project folder).
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

PROJECT = Path(SPECPATH).resolve().parent

datas = [(str(PROJECT / "app" / "static"), "app/static")]
binaries = []
hiddenimports = []

for pkg in ("rapidocr_onnxruntime", "onnxruntime", "vtracer", "pymupdf", "fitz", "pptx", "docx"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("google.genai")
hiddenimports += collect_submodules("app")
hiddenimports += ["multipart", "python_multipart", "start_app"]

a = Analysis(
    [str(PROJECT / "packaging" / "desktop_launcher.py")],
    pathex=[str(PROJECT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "pytest", "IPython", "pymupdf4llm", "pymupdf_layout"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SlideCutStudio",
    console=True,
    icon=str(PROJECT / "packaging" / "app.ico") if (PROJECT / "packaging" / "app.ico").exists() else None,
    version=str(PROJECT / "packaging" / "version_info.txt") if (PROJECT / "packaging" / "version_info.txt").exists() else None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="SlideCutStudio")
