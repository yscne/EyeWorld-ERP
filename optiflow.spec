# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("optiflow/templates", "optiflow/templates"),
    ("optiflow/static", "optiflow/static"),
    ("config.yaml", "."),
    ("config-shop.yaml", "."),
]
binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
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
    "email.mime.text",
    "email.mime.multipart",
    "sqlite3",
]

hiddenimports += collect_submodules("optiflow")

for pkg in ("argon2", "cffi", "reportlab", "openpyxl", "docx", "lxml"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

a = Analysis(
    ["run_optiflow.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "numpy", "pandas", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

if sys.platform == "darwin":
    icon_file = "build/silvan-logo.icns" if os.path.exists("build/silvan-logo.icns") else None
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="OptiFlow",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name="OptiFlow",
    )
    app = BUNDLE(
        coll,
        name="OptiFlow.app",
        icon=icon_file,
        bundle_identifier="com.silvaneyeworld.erp",
        info_plist={
            "CFBundleDisplayName": "Silvan Eye World",
            "CFBundleShortVersionString": "2.16.2",
            "NSHighResolutionCapable": True,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="OptiFlow",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,          # runs in the background; people use SilvanEyeWorld.exe (windows/app)
        icon="optiflow/static/silvan-logo.ico",
    )
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="OptiFlow")
