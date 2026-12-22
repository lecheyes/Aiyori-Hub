"""Instalador seguro em 1 clique do aria2c oficial (release win-64bit do GitHub).

Reutilizado pelas rotas HTTP do Hub (incluindo o sidecar PyInstaller/Tauri) e pelo
utilitário CLI ``tools/instalar_aria2.py``. Nada é executado: o .zip é lido e
validado em memória (anti-Zip-Slip, anti-zip-bomb, sem symlinks e checagem PE ``MZ``)
antes da gravação atômica em ``paths.user_bin_dir()``.
"""
from __future__ import annotations

import io
import os
import re
import threading
import zipfile
from pathlib import Path, PurePosixPath

import httpx

from .. import paths, platform_os

ARIA2_API_URL = "https://api.github.com/repos/aria2/aria2/releases/latest"
ASSET_RX = re.compile(r"^aria2-[\d.]+-win-64bit-build\d+\.zip$")
ALLOWED_URL_PREFIX = "https://github.com/aria2/aria2/releases/download/"
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_EXE_BYTES = 30 * 1024 * 1024
MAX_RATIO = 100


class Aria2InstallError(RuntimeError):
    """Erro estruturado da instalação do aria2c (código estável para tradução na UI)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def _is_unsafe_zip_name(name: str) -> bool:
    if not name or "\x00" in name:
        return True
    if name.startswith(("/", "\\")) or ":" in name:
        return True
    parts = re.split(r"[/\\]", name)
    return any(part == ".." for part in parts)


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def safe_extract_aria2_exe(raw_zip: bytes) -> bytes:
    """Valida o .zip em memória e devolve os bytes do ``aria2c.exe`` (sem gravar em disco)."""
    if not raw_zip or len(raw_zip) > MAX_ZIP_BYTES:
        raise Aria2InstallError("bad_zip", "Archive is empty or exceeds size limit.")
    if not zipfile.is_zipfile(io.BytesIO(raw_zip)):
        raise Aria2InstallError("bad_zip", "Downloaded file is not a valid ZIP archive.")

    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as z:
            target: zipfile.ZipInfo | None = None
            for info in z.infolist():
                if _is_unsafe_zip_name(info.filename):
                    raise Aria2InstallError("zip_slip", "Archive contains an unsafe path.")
                if _is_zip_symlink(info):
                    raise Aria2InstallError("zip_slip", "Archive contains a symlink entry.")
                if info.file_size > MAX_EXE_BYTES or (
                    info.compress_size
                    and info.file_size / info.compress_size > MAX_RATIO
                    and info.file_size > 1 << 20
                ):
                    raise Aria2InstallError("zip_bomb", "Archive entry exceeds safe extraction limits.")
                if info.is_dir():
                    continue
                leaf = PurePosixPath(info.filename.replace("\\", "/")).name.lower()
                if leaf == "aria2c.exe":
                    target = info
            if target is None:
                raise Aria2InstallError("binary_missing", "aria2c.exe was not found in the archive.")
            with z.open(target) as fh:
                data = fh.read(MAX_EXE_BYTES + 1)
    except Aria2InstallError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise Aria2InstallError("bad_zip", f"Failed to read archive ({exc.__class__.__name__}).") from exc

    if not data or len(data) > MAX_EXE_BYTES:
        raise Aria2InstallError("invalid_binary", "Extracted binary size is invalid.")
    if data[:2] != b"MZ":
        raise Aria2InstallError("invalid_binary", "Extracted aria2c.exe is not a valid PE executable.")
    return data


class Aria2Installer:
    """Gerencia download em background, progresso e status do ``aria2c`` gerenciado pelo app."""

    def __init__(
        self,
        dest_dir: Path | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        find_fn=None,
    ) -> None:
        self._dest_dir = Path(dest_dir) if dest_dir is not None else None
        self._transport = transport
        self._find_fn = find_fn
        self._lock = threading.Lock()
        self._cancel = False
        self._state: dict = {"state": "idle", "stage": "", "percent": 0, "error": "", "error_code": ""}

    def _target_dir(self) -> Path:
        return self._dest_dir if self._dest_dir is not None else paths.user_bin_dir()

    def _target_exe(self) -> Path:
        name = "aria2c.exe" if platform_os.is_windows() else "aria2c"
        return self._target_dir() / name

    def _find(self) -> Path | None:
        if self._find_fn is not None:
            return self._find_fn()
        from .aria2 import find_aria2
        return find_aria2()

    def _set_state(self, **fields) -> None:
        with self._lock:
            self._state.update(fields)

    def status(self, *, running: bool = False, available_override: bool = False) -> dict:
        exe = self._find()
        dest_exe = self._target_exe()
        available = bool(available_override or exe is not None)
        size = 0
        if exe and exe.is_file():
            try:
                size = int(exe.stat().st_size)
            except OSError:
                size = 0
        with self._lock:
            st = dict(self._state)
        if available and st["state"] == "idle":
            st["state"] = "ready"
            st["stage"] = "ready"
            st["percent"] = 100
        elif not available and st["state"] == "ready":
            st["state"] = "idle"
            st["stage"] = ""
            st["percent"] = 0
        return {
            "available": available,
            "running": bool(running),
            "managed": dest_exe.is_file(),
            "bytes": size,
            "supported": platform_os.is_windows(),
            "code": "" if available else "aria2_missing",
            "hint": "",
            **st,
        }

    def start_install(self) -> dict:
        if not platform_os.is_windows():
            with self._lock:
                self._state = {
                    "state": "error",
                    "stage": "",
                    "percent": 0,
                    "error": "Automatic installation is only available on Windows.",
                    "error_code": "unsupported_platform",
                }
            return self.status()
        with self._lock:
            if self._state["state"] in ("downloading", "extracting"):
                busy = True
            else:
                busy = False
        if busy:
            return self.status()
        if self._find() is not None:
            with self._lock:
                self._state = {"state": "ready", "stage": "ready", "percent": 100, "error": "", "error_code": ""}
            return self.status()
        with self._lock:
            if self._state["state"] in ("downloading", "extracting"):
                spawn = False
            else:
                spawn = True
                self._cancel = False
                self._state = {"state": "downloading", "stage": "release", "percent": 0, "error": "", "error_code": ""}
        if spawn:
            threading.Thread(target=self._worker, name="aiyori-aria2-install", daemon=True).start()
        return self.status()

    def _worker(self) -> None:
        dest_exe = self._target_exe()
        part = dest_exe.with_name(dest_exe.name + ".part")
        try:
            self._set_state(state="downloading", stage="release", percent=5, error="", error_code="")
            with httpx.Client(
                timeout=60.0,
                follow_redirects=True,
                max_redirects=5,
                headers={"User-Agent": "AiyoriHub-installer"},
                transport=self._transport,
            ) as cli:
                rel = cli.get(ARIA2_API_URL)
                rel.raise_for_status()
                assets = [a for a in (rel.json().get("assets") or []) if ASSET_RX.match(str(a.get("name") or ""))]
                if not assets:
                    raise Aria2InstallError("asset_missing", "No compatible aria2c Windows package found.")
                url = str(assets[0].get("browser_download_url") or "")
                if not url.startswith(ALLOWED_URL_PREFIX):
                    raise Aria2InstallError("unexpected_url", "Unexpected download URL.")
                if self._cancel:
                    raise Aria2InstallError("canceled", "Installation canceled.")

                self._set_state(state="downloading", stage="download", percent=10)
                buf = bytearray()
                with cli.stream("GET", url) as resp:
                    resp.raise_for_status()
                    raw_len = resp.headers.get("content-length") or ""
                    total = int(raw_len) if raw_len.isdigit() else 0
                    if total > MAX_ZIP_BYTES:
                        raise Aria2InstallError("zip_bomb", "Download exceeds maximum allowed size.")
                    for chunk in resp.iter_bytes(65536):
                        if self._cancel:
                            raise Aria2InstallError("canceled", "Installation canceled.")
                        buf.extend(chunk)
                        if len(buf) > MAX_ZIP_BYTES:
                            raise Aria2InstallError("zip_bomb", "Download exceeds maximum allowed size.")
                        if total > 0:
                            pct = 10 + int((len(buf) / total) * 78)
                            self._set_state(percent=min(88, pct))

            self._set_state(state="extracting", stage="extract", percent=90)
            exe_bytes = safe_extract_aria2_exe(bytes(buf))
            if self._cancel:
                raise Aria2InstallError("canceled", "Installation canceled.")
            dest_exe.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(exe_bytes)
            os.replace(part, dest_exe)
            self._set_state(state="ready", stage="ready", percent=100, error="", error_code="")
        except Exception as exc:  # noqa: BLE001 — estado estruturado entregue à UI
            part.unlink(missing_ok=True)
            code = exc.code if isinstance(exc, Aria2InstallError) else type(exc).__name__
            self._set_state(state="error", stage="", percent=0, error=str(exc)[:240], error_code=code)

    def close(self) -> None:
        self._cancel = True
