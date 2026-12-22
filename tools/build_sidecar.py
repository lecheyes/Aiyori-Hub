"""Empacota o backend Python (hub.sidecar) em modo --onedir via PyInstaller.

Gera a pasta limpa ``src-tauri/resources/sidecar/`` contendo
``aiyori-sidecar.exe`` (ou ``aiyori-sidecar`` fora do Windows) e os assets
somente-leitura necessários (``web/`` e ``hub/providers/catalog.json``),
garantindo que ``data/``, ``hub.db``, logs e segredos nunca entrem no bundle.

Uso:
    python tools/build_sidecar.py [--include-bin] [--clean]
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "hub" / "sidecar.py"
WORK_DIR = ROOT / "build" / "pyinstaller"
BOOTSTRAP = WORK_DIR / "_sidecar_entry.py"
DIST_DIR = ROOT / "dist" / "sidecar"
TARGET_DIR = ROOT / "src-tauri" / "resources" / "sidecar"
SPEC_DIR = ROOT / "build" / "pyinstaller"
APP_NAME = "aiyori-sidecar"

HIDDEN_IMPORTS: list[str] = [
    # Servidor ASGI / web
    "uvicorn",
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
    "uvicorn.protocols.websockets.websockets_sansio_impl",
    "uvicorn.protocols.websockets.websockets_impl",
    "websockets",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "fastapi",
    "starlette",
    "starlette.staticfiles",
    "starlette.responses",
    "starlette.middleware",
    "starlette.middleware.trustedhost",
    "starlette.concurrency",
    "anyio",
    "anyio._backends._asyncio",
    "h11",
    "httpx",
    "httpcore",
    "certifi",
    # Mídia, legendas, imagem e TTS opcionais
    "pysubs2",
    "PIL",
    "PIL.Image",
    "edge_tts",
    "imageio_ffmpeg",
    # Módulos internos importados dinamicamente ou tardiamente
    "hub.server",
    "hub.remote_routes",
    "hub.tray",
    "hub.config",
    "hub.paths",
    "hub.platform_os",
    "hub.network",
    "hub.media",
    "hub.tts",
    "hub.tts_voices",
    "hub.downloaders.aria2_installer",
    "hub.providers.registry",
    "hub.providers.drivers",
    "hub.providers.matcher",
    "hub.providers.media_matcher",
    "hub.providers.search",
    "hub.providers.base",
    "sqlite3",
    "multipart",
]

EXCLUDES: list[str] = [
    "pytest",
    "_pytest",
    "tkinter",
    "matplotlib",
    "scipy",
    "IPython",
    "jupyter",
    "notebook",
    "pandas",
    "pystray",
    "tests",
]

FORBIDDEN_TOP_NAMES = {"data", "cache", "logs", ".env", "hub.db", "lan_pairing.json"}


def _data_arg(src: Path, dest: str) -> str:
    return f"{src}{os.pathsep}{dest}"


def _build_command(*, include_bin: bool = False) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--noconsole",
        "--name",
        APP_NAME,
        "--paths",
        str(ROOT),
        "--workpath",
        str(WORK_DIR),
        "--distpath",
        str(DIST_DIR),
        "--specpath",
        str(SPEC_DIR),
        "--add-data",
        _data_arg(ROOT / "web", "web"),
        "--add-data",
        _data_arg(ROOT / "hub" / "providers" / "catalog.json", "hub/providers"),
    ]

    if include_bin and (ROOT / "bin").is_dir():
        cmd.extend(["--add-data", _data_arg(ROOT / "bin", "bin")])

    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])

    for exc in EXCLUDES:
        cmd.extend(["--exclude-module", exc])

    # Coleta certificados/metadados necessários para HTTPS (httpx/certifi) e imageio_ffmpeg
    cmd.extend(["--collect-data", "certifi"])
    cmd.extend(["--collect-data", "imageio_ffmpeg"])
    cmd.extend(["--collect-submodules", "hub"])
    cmd.extend(["--collect-submodules", "websockets"])

    cmd.append(str(BOOTSTRAP))
    return cmd


def _verify_clean_output(out_dir: Path) -> None:
    exe_name = f"{APP_NAME}.exe" if sys.platform == "win32" else APP_NAME
    exe_path = out_dir / exe_name
    if not exe_path.is_file():
        raise FileNotFoundError(f"Executável esperado não encontrado: {exe_path}")

    for child in out_dir.iterdir():
        if child.name.lower() in FORBIDDEN_TOP_NAMES:
            raise RuntimeError(f"Item proibido detectado no bundle: {child}")

    # Garante que web/index.html e catalog.json estão no bundle
    has_web = (out_dir / "_internal" / "web" / "index.html").is_file() or (out_dir / "web" / "index.html").is_file()
    if not has_web:
        raise RuntimeError("Assets web/index.html não encontrados no bundle empacotado.")

    has_catalog = (
        (out_dir / "_internal" / "hub" / "providers" / "catalog.json").is_file()
        or (out_dir / "hub" / "providers" / "catalog.json").is_file()
    )
    if not has_catalog:
        raise RuntimeError("hub/providers/catalog.json não encontrado no bundle empacotado.")


def _dir_size_mb(path: Path) -> float:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total / (1024 * 1024)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Empacota hub.sidecar em --onedir para o Tauri v2.")
    ap.add_argument("--include-bin", action="store_true", help="Inclui bin/ (ffmpeg/aria2c) no bundle.")
    ap.add_argument("--clean-only", action="store_true", help="Apenas remove artefatos gerados.")
    args = ap.parse_args(argv)

    if args.clean_only:
        for d in (WORK_DIR, DIST_DIR, TARGET_DIR):
            if d.exists():
                shutil.rmtree(d)
        print("Artefatos de build do sidecar removidos.")
        return 0

    if not ENTRY.is_file():
        print(f"Erro: entrypoint não encontrado: {ENTRY}", file=sys.stderr)
        return 1

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    BOOTSTRAP.write_text(
        "from hub.sidecar import main\n\nif __name__ == '__main__':\n    raise SystemExit(main())\n",
        encoding="utf-8",
    )

    cmd = _build_command(include_bin=bool(args.include_bin))
    print(f"[build_sidecar] Executando PyInstaller (--onedir) em {ENTRY.relative_to(ROOT)}...")
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, cwd=str(ROOT), **kwargs)
    if proc.returncode != 0:
        print(f"[build_sidecar] PyInstaller falhou (código {proc.returncode}).", file=sys.stderr)
        return proc.returncode

    built_dir = DIST_DIR / APP_NAME
    if not built_dir.is_dir():
        print(f"[build_sidecar] Diretório de saída não encontrado: {built_dir}", file=sys.stderr)
        return 1

    _verify_clean_output(built_dir)

    if TARGET_DIR.exists():
        shutil.rmtree(TARGET_DIR)
    TARGET_DIR.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(built_dir, TARGET_DIR)
    _verify_clean_output(TARGET_DIR)

    size_mb = _dir_size_mb(TARGET_DIR)
    exe_name = f"{APP_NAME}.exe" if sys.platform == "win32" else APP_NAME
    print(f"[build_sidecar] OK: {TARGET_DIR / exe_name} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
