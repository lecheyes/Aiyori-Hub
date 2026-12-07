# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec do Aiyori Hub (--onedir + upx=False para evitar falsos-positivos)."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(ROOT / "web"), "web"),
    (str(ROOT / "hub" / "providers" / "catalog.json"), "hub/providers"),
    (str(ROOT / "licenses"), "licenses"),
]
binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "edge_tts",
    "aiohttp",
    "pysubs2",
    "hub.launcher",
]

for pkg in ("kokoro_onnx", "onnxruntime", "espeakng_loader", "phonemizer", "edge_tts"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as exc:
        raise SystemExit(f"[aiyori.spec] falha ao coletar '{pkg}': {exc}") from exc
    datas += d
    binaries += b
    hiddenimports += h

for exe_name in ("aria2c.exe", "ffmpeg.exe"):
    p = ROOT / "bin" / exe_name
    if not p.is_file():
        raise SystemExit(f"[aiyori.spec] binário obrigatório ausente: {p} (rode 1_Instalar.bat / tools\\instalar_aria2.py)")
    binaries.append((str(p), "bin"))

a = Analysis(
    [str(ROOT / "hub" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AiyoriHub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "web" / "favicon.ico"),
    version=str(ROOT / "build" / "version_info.txt"),
    manifest=str(ROOT / "build" / "aiyori.manifest"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="AiyoriHub",
)
