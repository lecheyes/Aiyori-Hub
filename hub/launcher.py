"""Entry point Desktop/Congelado do Aiyori Hub: sobe Uvicorn local e abre janela app ou navegador."""
from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from hub import config as cfgmod
from hub import network as netmod
from hub import paths as pathmod
from hub.server import _launch_browser, create_app


def _setup_logging() -> None:
    log_dir = pathmod.user_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "hub.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def _find_browser_app() -> str:
    if sys.platform != "win32":
        return ""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    la = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(pf) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(pf86) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(la) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(la) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return ""


def _hub_already_running(port: int) -> bool:
    """Evita duas instâncias concorrendo pelo mesmo hub.db e aria2c quando a porta já é do Hub."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=0.6) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _pick_port(preferred: int, host: str) -> int:
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((host, port))
                return s.getsockname()[1]
        except OSError:
            continue
    return preferred


def main() -> None:
    import uvicorn

    _setup_logging()
    cfg = cfgmod.load_config()
    ap = argparse.ArgumentParser(description="Aiyori Hub")
    ap.add_argument("--port", type=int, default=int(cfg.get("port") or cfgmod.HUB_PORT))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser-app", default="")
    args = ap.parse_args()

    host = "0.0.0.0" if cfg.get("lan_enabled") else "127.0.0.1"
    browser_exe = args.browser_app or _find_browser_app()
    if _hub_already_running(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        if not args.no_browser:
            if browser_exe:
                _launch_browser(url, browser_exe)
            else:
                webbrowser.open(url)
        return
    port = _pick_port(args.port, host)
    url = f"http://127.0.0.1:{port}/"

    if not args.no_browser:
        def _open():
            if browser_exe:
                _launch_browser(url, browser_exe)
            else:
                webbrowser.open(url)
        threading.Timer(1.2, _open).start()

    app = create_app()
    app.state.bind_host = host
    app.state.port = port
    if host == "0.0.0.0":
        logging.getLogger("aiyori").info("LAN ativa em %s:%s", netmod.lan_ips(), port)
    uvicorn.run(app, host=host, port=port, log_level="warning", log_config=None)


if __name__ == "__main__":
    main()
