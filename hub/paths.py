"""Resolução centralizada de caminhos (modo desenvolvimento e executável congelado via PyInstaller)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import platform_os


def is_frozen() -> bool:
    """True quando rodando a partir de um executável empacotado (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Raiz dos assets somente-leitura (web/, catálogos, etc.)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def exe_dir() -> Path:
    """Pasta do executável em produção ou raiz do projeto em desenvolvimento."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def web_dir() -> Path:
    for candidate in (bundle_root() / "web", exe_dir() / "web"):
        if candidate.is_dir():
            return candidate
    return bundle_root() / "web"


def bin_dir() -> Path:
    """Pasta com binários embutidos (ffmpeg.exe, aria2c.exe)."""
    for candidate in (exe_dir() / "bin", bundle_root() / "bin"):
        if candidate.is_dir():
            return candidate
    return exe_dir() / "bin"


def user_bin_dir() -> Path:
    """Pasta gravável para binários baixados sob demanda (compatível com dev e sidecar Tauri)."""
    return user_data_dir() / "bin"


def user_data_dir() -> Path:
    """Pasta gravável de dados do usuário (AIYORI_HUB_DATA > pasta do SO se congelado > ./data)."""
    env = (os.environ.get("AIYORI_HUB_DATA") or "").strip()
    if env:
        d = Path(env)
    elif is_frozen():
        if platform_os.is_windows():
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
            d = base / "AiyoriHub" / "data"
        elif platform_os.is_macos():
            d = Path.home() / "Library" / "Application Support" / "AiyoriHub" / "data"
        elif platform_os.is_linux():
            xdg = (os.environ.get("XDG_DATA_HOME") or "").strip()
            base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
            d = base / "aiyori-hub"
        else:
            d = Path.home() / ".aiyori-hub" / "data"
    else:
        d = Path(__file__).resolve().parent.parent / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d
