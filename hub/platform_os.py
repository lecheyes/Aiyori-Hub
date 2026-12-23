"""Camada multiplataforma isolada para helpers de SO (Windows, macOS e Linux).

Sem dependências externas: usa exclusivamente a stdlib para flags de subprocesso,
abertura de pastas, área de transferência, descoberta de navegador Chromium e
verificação de PID vivo (watchdog do sidecar).
"""
from __future__ import annotations

import ctypes
import logging
import ntpath
import os
import posixpath
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

_log = logging.getLogger("aiyori.platform_os")

_CREATE_NO_WINDOW = 0x08000000
_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_NORMAL_PRIORITY_CLASS = 0x00000020
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5


def is_windows() -> bool:
    """Retorna ``True`` quando executando no Windows."""
    return sys.platform == "win32"


def is_macos() -> bool:
    """Retorna ``True`` quando executando no macOS."""
    return sys.platform == "darwin"


def is_linux() -> bool:
    """Retorna ``True`` quando executando no Linux."""
    return sys.platform.startswith("linux")


def is_headless(env: Mapping[str, str] | None = None) -> bool:
    """Retorna ``True`` quando ``AIYORI_HEADLESS`` está habilitado (ex.: Docker/NAS)."""
    environ = env if env is not None else os.environ
    return str(environ.get("AIYORI_HEADLESS") or "").strip().lower() in {"1", "true", "yes", "on"}


def find_binary(
    name: str,
    extra_dirs: Sequence[Path | str] = (),
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
    is_file_fn: Callable[[str], bool] = os.path.isfile,
) -> str | None:
    """Resolve um binário multiplataforma em ``extra_dirs``, ``PATH`` e diretórios padrão do SO."""
    base_name = str(name or "").strip()
    if not base_name:
        return None
    if is_windows():
        names = (base_name,) if base_name.lower().endswith(".exe") else (f"{base_name}.exe", base_name)
    else:
        names = (base_name,)

    for d in extra_dirs:
        if not d:
            continue
        dir_path = Path(d)
        for cand_name in names:
            cand = str(dir_path / cand_name)
            if is_file_fn(cand):
                return cand

    for cand_name in names:
        found = which_fn(cand_name)
        if found and is_file_fn(found):
            return str(found)

    fallback_dirs: tuple[str, ...] = ()
    if is_macos():
        fallback_dirs = ("/opt/homebrew/bin", "/usr/local/bin")
    elif is_linux():
        fallback_dirs = ("/usr/bin", "/usr/local/bin")

    for d in fallback_dirs:
        for cand_name in names:
            cand = posixpath.join(d, cand_name)
            if is_file_fn(cand):
                return cand
    return None


def subprocess_kwargs(hide_window: bool = True, *, low_priority: bool = False) -> dict[str, int]:
    """Retorna ``creationflags`` apropriados no Windows e ``{}`` em sistemas POSIX."""
    if not is_windows():
        return {}
    flags = 0
    if hide_window:
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW)
    if low_priority:
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", _BELOW_NORMAL_PRIORITY_CLASS)
    return {"creationflags": flags} if flags else {}


def set_normal_priority(proc: subprocess.Popen) -> None:
    """Restaura a prioridade normal de um subprocesso no Windows (no-op em POSIX)."""
    if not is_windows():
        return
    handle = getattr(proc, "_handle", None)
    if not handle:
        return
    try:
        ctypes.windll.kernel32.SetPriorityClass(
            int(handle),
            getattr(subprocess, "NORMAL_PRIORITY_CLASS", _NORMAL_PRIORITY_CLASS),
        )
    except (AttributeError, OSError, ValueError):
        pass


def open_folder(path: Path | str) -> bool:
    """Abre ``path`` no gerenciador de arquivos do sistema sem lançar exceção não tratada."""
    if is_headless():
        return False
    target = Path(path)
    if not target.is_dir():
        return False
    try:
        if is_windows():
            if hasattr(os, "startfile"):
                os.startfile(str(target))
            else:
                subprocess.Popen(
                    ["explorer", str(target)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **subprocess_kwargs(),
                )
        elif is_macos():
            subprocess.Popen(
                ["open", str(target)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                ["xdg-open", str(target)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        _log.warning("Falha ao abrir pasta %s: %s", target, exc)
        return False


def _copy_clipboard_win32(text: str) -> bool:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    cf_unicodetext = 13
    gmem_moveable = 0x0002
    encoded = (text + "\0").encode("utf-16-le")

    if not user32.OpenClipboard(None):
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        handle = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(cf_unicodetext, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def copy_to_clipboard(text: str) -> bool:
    """Copia ``text`` para a área de transferência do SO atual."""
    if is_headless():
        return False
    if is_windows():
        try:
            if _copy_clipboard_win32(text):
                return True
        except Exception as exc:  # noqa: BLE001
            _log.warning("Falha no clipboard Win32: %s", exc)
        try:
            subprocess.run(
                ["clip"],
                input=text.encode("utf-16"),
                check=True,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **subprocess_kwargs(),
            )
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            _log.warning("Falha no fallback clip.exe: %s", exc)
            return False

    if is_macos():
        try:
            subprocess.run(
                ["pbcopy"],
                input=text.encode("utf-8"),
                check=True,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            _log.warning("Falha no pbcopy: %s", exc)
            return False

    payload = text.encode("utf-8")
    for cmd in (
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ):
        try:
            subprocess.run(
                cmd,
                input=payload,
                check=True,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def find_chromium_browser(
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    exists_fn: Callable[[str], bool] = os.path.isfile,
) -> str | None:
    """Localiza navegador Chromium instalado (prioridade: Brave -> Edge -> Chrome -> Chromium)."""
    environ = env if env is not None else os.environ

    if is_windows():
        pf = str(environ.get("ProgramFiles") or "").strip()
        pf86 = str(environ.get("ProgramFiles(x86)") or "").strip()
        la = str(environ.get("LOCALAPPDATA") or "").strip()

        win_specs = (
            (
                [pf, pf86, la],
                ntpath.join("BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
                ("brave.exe", "brave"),
            ),
            (
                [pf86, pf, la],
                ntpath.join("Microsoft", "Edge", "Application", "msedge.exe"),
                ("msedge.exe", "msedge"),
            ),
            (
                [pf, pf86, la],
                ntpath.join("Google", "Chrome", "Application", "chrome.exe"),
                ("chrome.exe", "chrome"),
            ),
            (
                [pf, pf86, la],
                ntpath.join("Chromium", "Application", "chrome.exe"),
                ("chromium.exe", "chromium"),
            ),
        )
        for roots, rel_path, which_names in win_specs:
            for base in roots:
                if not base:
                    continue
                candidate = ntpath.join(base, rel_path)
                if exists_fn(candidate):
                    return candidate
            for name in which_names:
                found = which_fn(name)
                if found:
                    return found
        return None

    if is_macos():
        home = str(environ.get("HOME") or Path.home()).strip()
        mac_specs = (
            (
                (
                    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                    posixpath.join(home, "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
                ),
                ("brave-browser", "brave"),
            ),
            (
                (
                    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                    posixpath.join(home, "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                ),
                ("microsoft-edge", "msedge"),
            ),
            (
                (
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    posixpath.join(home, "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                ),
                ("google-chrome", "chrome"),
            ),
            (
                (
                    "/Applications/Chromium.app/Contents/MacOS/Chromium",
                    posixpath.join(home, "Applications/Chromium.app/Contents/MacOS/Chromium"),
                ),
                ("chromium",),
            ),
        )
        for paths, which_names in mac_specs:
            for candidate in paths:
                if candidate and exists_fn(candidate):
                    return candidate
            for name in which_names:
                found = which_fn(name)
                if found:
                    return found
        return None

    for name in (
        "brave-browser",
        "brave-browser-stable",
        "brave",
        "microsoft-edge",
        "microsoft-edge-stable",
        "microsoft-edge-beta",
        "msedge",
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
    ):
        found = which_fn(name)
        if found:
            return found
    return None


def is_pid_alive(pid: int) -> bool:
    """Verifica de forma portátil se o processo ``pid`` ainda está em execução."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False

    if is_windows():
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            exit_code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok) and int(exit_code.value) == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
