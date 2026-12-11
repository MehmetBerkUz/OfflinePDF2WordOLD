# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller (--onedir) taşınabilir Windows paketleme reçetesi."""

from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

PROJECT_ROOT = Path(SPECPATH).resolve()

datas = [
    (str(PROJECT_ROOT / "frontend"), "frontend"),
]
datas += collect_data_files("docx")
datas += collect_data_files("rapidocr_onnxruntime")
datas += collect_data_files("img2table")

icon_path = PROJECT_ROOT / "assets" / "app.ico"
if icon_path.is_file():
    datas.append((str(icon_path), "assets"))

portable_tess = PROJECT_ROOT / "tesseract"
if portable_tess.is_dir() and (portable_tess / "tesseract.exe").is_file():
    datas.append((str(portable_tess), "tesseract"))

binaries = []
binaries += collect_dynamic_libs("onnxruntime")
binaries += collect_dynamic_libs("pymupdf")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "multipart",
    "python_multipart",
    "pystray._win32",
    "PIL._webp",
    "cv2",
    "pytesseract",
    "rapidocr_onnxruntime",
    "img2table",
    "docx",
    "lxml.etree",
    "lxml._elementpath",
]
hiddenimports += collect_submodules("fitz")
hiddenimports += collect_submodules("pymupdf")
hiddenimports += collect_submodules("pdf2docx")
hiddenimports += collect_submodules("backend")

excludes = [
    "tkinter",
    "_tkinter",
    "matplotlib",
    "scipy",
    "pytest",
    "IPython",
    "jupyter",
    "notebook",
    "PyQt5",
    "PyQt6",
    "PySide6",
]

block_cipher = None

a = Analysis(
    [str(PROJECT_ROOT / "launcher.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OfflinePDF2Word",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_path) if icon_path.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OfflinePDF2Word",
)
