"""Launcher silencioso na Bandeja do Windows (System Tray) para o Aiyori Hub.

- Redireciona ``sys.stdout`` / ``sys.stderr`` ausentes (``pythonw.exe``) para log rotativo em ``data/logs/hub.log``.
- Garante instância única via ``GET /api/status``.
- Abre o Hub em janela dedicada modo App (Brave -> Edge -> Chrome, com fallback para o navegador padrão).
- Sobe o ``uvicorn.Server`` em thread dedicada e encerra o ``lifespan`` de forma limpa (``should_exit = True``).
"""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path

from . import config as cfgmod
from . import network as netmod
from . import paths as pathmod
from . import platform_os

ICO_SIZES: list[tuple[int, int]] = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
_HANDLER_ATTR = "_aiyori_tray_handler"

TRAY_STRINGS: dict[str, dict[str, str]] = {
    "pt-BR": {
        "tooltip": "Aiyori Hub",
        "open_app": "Abrir Aiyori Hub",
        "open_browser": "Abrir no navegador",
        "copy_lan": "Copiar link LAN (Celular)",
        "open_logs": "Abrir pasta de logs",
        "quit": "Sair",
    },
    "en": {
        "tooltip": "Aiyori Hub",
        "open_app": "Open Aiyori Hub",
        "open_browser": "Open in browser",
        "copy_lan": "Copy LAN link (Mobile)",
        "open_logs": "Open logs folder",
        "quit": "Quit",
    },
    "es": {
        "tooltip": "Aiyori Hub",
        "open_app": "Abrir Aiyori Hub",
        "open_browser": "Abrir en el navegador",
        "copy_lan": "Copiar enlace LAN (Móvil)",
        "open_logs": "Abrir carpeta de registros",
        "quit": "Salir",
    },
    "ja": {
        "tooltip": "Aiyori Hub",
        "open_app": "Aiyori Hub を開く",
        "open_browser": "ブラウザーで開く",
        "copy_lan": "LANリンクをコピー（スマホ）",
        "open_logs": "ログフォルダーを開く",
        "quit": "終了",
    },
}

_log = logging.getLogger("aiyori.tray")


def _normalize_lang(lang: str | None) -> str:
    code = str(lang or "").strip().lower().replace("_", "-")
    if code.startswith("en"):
        return "en"
    if code.startswith("es"):
        return "es"
    if code.startswith("ja"):
        return "ja"
    return "pt-BR"


def get_tray_strings(lang: str | None = None) -> dict[str, str]:
    """Retorna as strings localizadas do menu da bandeja (fallback ``pt-BR``)."""
    if lang is None:
        try:
            lang = str(cfgmod.load_config().get("ui_language") or "pt-BR")
        except Exception:  # noqa: BLE001
            lang = "pt-BR"
    return dict(TRAY_STRINGS[_normalize_lang(lang)])


class _LogStream:
    """Stream seguro para ``pythonw.exe``: evita ``None`` e responde ``isatty() == False``."""

    encoding = "utf-8"

    def __init__(self, logger: logging.Logger, level: int) -> None:
        self._logger = logger
        self._level = level

    def write(self, msg: str) -> int:
        if not msg:
            return 0
        for raw_line in str(msg).splitlines():
            line = raw_line.strip()
            if line:
                self._logger.log(self._level, line)
        return len(msg)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False


def configure_logging(
    log_dir: Path | None = None,
    *,
    log_file: Path | None = None,
    redirect_stdio: bool | None = None,
) -> Path:
    """Configura log rotativo em ``data/logs/hub.log`` e redireciona stdio nulo no ``pythonw.exe``."""
    if log_file is not None:
        target_file = Path(log_file)
        target_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = Path(log_dir) if log_dir is not None else (pathmod.user_data_dir() / "logs")
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / "hub.log"

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _HANDLER_ATTR, False):
            root.removeHandler(existing)
            try:
                existing.close()
            except OSError:
                pass

    handler = RotatingFileHandler(
        target_file,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    setattr(handler, _HANDLER_ATTR, True)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)

    stdio_logger = logging.getLogger("aiyori.stdio")
    if redirect_stdio is True or (redirect_stdio is None and sys.stdout is None):
        sys.stdout = _LogStream(stdio_logger, logging.INFO)  # type: ignore[assignment]
    if redirect_stdio is True or (redirect_stdio is None and sys.stderr is None):
        sys.stderr = _LogStream(stdio_logger, logging.ERROR)  # type: ignore[assignment]
    return target_file


def is_hub_running(port: int, host: str = "127.0.0.1", timeout: float = 0.8) -> bool:
    """Retorna ``True`` se o Aiyori Hub já estiver respondendo em ``http://{host}:{port}/api/status``."""
    url = f"http://{host}:{port}/api/status"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            body = resp.read()
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return False
    if not body:
        return True
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return True
    if isinstance(data, dict) and "app" in data:
        return "aiyori" in str(data["app"]).lower()
    return True


def wait_for_server(
    port: int,
    *,
    server: object | None = None,
    thread: threading.Thread | None = None,
    timeout: float = 20.0,
    interval: float = 0.2,
) -> bool:
    """Aguarda a porta responder ``/api/status`` até ``timeout`` ou encerramento antecipado."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if thread is not None and not thread.is_alive():
            return False
        if server is not None and getattr(server, "should_exit", False):
            return False
        if is_hub_running(port, timeout=0.4):
            return True
        time.sleep(interval)
    return False


def find_chromium_browser(
    env: Mapping[str, str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    exists_fn: Callable[[str], bool] = os.path.isfile,
) -> str | None:
    """Localiza navegador Chromium instalado (prioridade: Brave -> Edge -> Chrome -> Chromium)."""
    return platform_os.find_chromium_browser(env=env, which_fn=which_fn, exists_fn=exists_fn)


def open_app_window(url: str, browser_exe: str | None = None) -> bool:
    """Abre ``url`` em janela dedicada ``--app=`` (retorna ``True``) ou faz fallback para ``webbrowser.open``."""
    exe = browser_exe if browser_exe is not None else find_chromium_browser()
    if exe:
        try:
            subprocess.Popen(
                [exe, f"--app={url}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                **platform_os.subprocess_kwargs(),
            )
            return True
        except OSError as exc:
            _log.warning("Falha ao abrir modo App em %s: %s", exe, exc)
    webbrowser.open(url)
    return False


def open_in_browser(url: str) -> None:
    """Abre ``url`` em uma aba normal no navegador padrão."""
    webbrowser.open(url)


def resolve_lan_url(cfg: Mapping[str, object] | None = None, port: int | None = None) -> str:
    """Resolve URL LAN/HTTPS para compartilhar com o celular (``lan_https_url`` > IP LAN > loopback)."""
    data = cfg if cfg is not None else cfgmod.load_config()
    https_url = str(data.get("lan_https_url") or "").strip().rstrip("/")
    if https_url:
        return https_url
    effective_port = int(port or data.get("port") or cfgmod.HUB_PORT)
    ips = netmod.lan_ips()
    if ips:
        return f"http://{ips[0]}:{effective_port}/"
    return f"http://127.0.0.1:{effective_port}/"


def copy_to_clipboard(text: str) -> bool:
    """Copia ``text`` para a área de transferência do SO atual."""
    return platform_os.copy_to_clipboard(text)


def _fallback_tray_image(size: int):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (14, 17, 27, 255))
    draw = ImageDraw.Draw(img)
    pad = max(2, size // 10)
    draw.ellipse((pad, pad, size - pad, size - pad), fill=(4, 116, 196, 255))
    inner = max(4, size // 4)
    draw.polygon(
        [(size // 2, inner), (size - inner, size - inner), (inner, size - inner)],
        fill=(168, 196, 236, 255),
    )
    return img


def load_tray_image(web_dir: Path | None = None, size: int = 64):
    """Carrega o ícone oficial do Aiyori em ``web/`` como imagem RGBA redimensionada."""
    from PIL import Image

    wdir = Path(web_dir) if web_dir is not None else pathmod.web_dir()
    for name in ("logo.png", "icon-192.png", "icon-512.png", "favicon.ico"):
        candidate = wdir / name
        if not candidate.is_file():
            continue
        try:
            with Image.open(candidate) as im:
                rgba = im.convert("RGBA").copy()
            if rgba.size != (size, size):
                rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
            return rgba
        except OSError:
            continue
    return _fallback_tray_image(size)


def ensure_ico(dest: Path | None = None, web_dir: Path | None = None, *, force: bool = False) -> Path:
    """Garante um arquivo ``.ico`` multi-resolução válido a partir da identidade visual em ``web/``."""
    from PIL import Image

    wdir = Path(web_dir) if web_dir is not None else pathmod.web_dir()
    target = Path(dest) if dest is not None else (wdir / "favicon.ico")

    if not force and target.is_file() and target.stat().st_size > 0:
        try:
            with Image.open(target) as im:
                im.verify()
            return target
        except OSError:
            pass

    source: Image.Image | None = None
    for name in ("icon-512.png", "logo.png", "icon-192.png"):
        candidate = wdir / name
        if not candidate.is_file():
            continue
        try:
            with Image.open(candidate) as im:
                source = im.convert("RGBA").copy()
            break
        except OSError:
            continue
    if source is None:
        source = load_tray_image(wdir, size=256)

    target.parent.mkdir(parents=True, exist_ok=True)
    source.save(target, format="ICO", sizes=ICO_SIZES)
    return target


def open_logs_folder(log_dir: Path | None = None) -> Path:
    """Abre a pasta de logs no gerenciador de arquivos do sistema."""
    target = Path(log_dir) if log_dir is not None else (pathmod.user_data_dir() / "logs")
    target.mkdir(parents=True, exist_ok=True)
    platform_os.open_folder(target)
    return target


class TrayController:
    """Coordena o thread do Uvicorn/FastAPI e o ícone/menu ``pystray`` com desligamento limpo."""

    def __init__(
        self,
        *,
        port: int,
        host: str = "127.0.0.1",
        browser_exe: str | None = None,
        open_in_tab: bool = False,
        no_browser: bool = False,
        log_dir: Path | None = None,
    ) -> None:
        self.port = int(port)
        self.host = host
        self.url = f"http://127.0.0.1:{self.port}/"
        self.browser_exe = browser_exe
        self.open_in_tab = open_in_tab
        self.no_browser = no_browser
        self.log_dir = Path(log_dir) if log_dir is not None else (pathmod.user_data_dir() / "logs")
        self.server = None
        self.server_thread: threading.Thread | None = None
        self.icon = None
        self._stop_lock = threading.Lock()
        self._stopping = False

    def start_server(self) -> None:
        import uvicorn

        from .server import create_app

        app = create_app()
        app.state.bind_host = self.host
        app.state.port = self.port
        if self.host == "0.0.0.0":
            _log.info("Modo Celular (LAN) ativo em %s:%s", netmod.lan_ips(), self.port)
        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
            log_config=None,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self.server = server
        self.server_thread = threading.Thread(
            target=server.run,
            name="aiyori-uvicorn",
            daemon=False,
        )
        self.server_thread.start()

    def _open_window(self) -> None:
        if self.open_in_tab:
            open_in_browser(self.url)
        else:
            open_app_window(self.url, self.browser_exe)

    def on_open_app(self, _icon=None, _item=None) -> None:
        open_app_window(self.url, self.browser_exe)

    def on_open_browser(self, _icon=None, _item=None) -> None:
        open_in_browser(self.url)

    def on_copy_lan(self, _icon=None, _item=None) -> None:
        lan_url = resolve_lan_url(port=self.port)
        ok = copy_to_clipboard(lan_url)
        _log.info("Link LAN %s (%s)", lan_url, "copiado" if ok else "falha ao copiar")

    def on_open_logs(self, _icon=None, _item=None) -> None:
        open_logs_folder(self.log_dir)

    def on_quit(self, _icon=None, _item=None) -> None:
        self.stop()

    def build_menu(self, strings: Mapping[str, str]):
        import pystray

        return pystray.Menu(
            pystray.MenuItem(strings["open_app"], self.on_open_app, default=True),
            pystray.MenuItem(strings["open_browser"], self.on_open_browser),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(strings["copy_lan"], self.on_copy_lan),
            pystray.MenuItem(strings["open_logs"], self.on_open_logs),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(strings["quit"], self.on_quit),
        )

    def stop(self, join_timeout: float = 15.0) -> None:
        """Encerra Uvicorn com ``should_exit = True``, aguarda o ``lifespan`` e fecha o ícone."""
        with self._stop_lock:
            if self._stopping:
                return
            self._stopping = True

        _log.info("Encerrando Aiyori Hub (porta %s)...", self.port)
        if self.server is not None:
            self.server.should_exit = True

        thread = self.server_thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=join_timeout)
            if thread.is_alive():
                _log.warning("Thread do Uvicorn ainda ativa após %.1fs", join_timeout)

        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Erro ao encerrar ícone da bandeja: %s", exc)
        _log.info("Aiyori Hub encerrado.")

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return

        def _handle(_signum, _frame) -> None:
            threading.Thread(target=self.stop, name="aiyori-stop", daemon=True).start()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handle)
            except (OSError, ValueError):
                pass

    def run(self) -> None:
        import pystray

        strings = get_tray_strings()
        self.start_server()
        self.icon = pystray.Icon(
            "aiyori-hub",
            load_tray_image(),
            title=strings["tooltip"],
            menu=self.build_menu(strings),
        )
        self._install_signal_handlers()

        def _setup(icon) -> None:
            icon.visible = True
            ready = wait_for_server(
                self.port,
                server=self.server,
                thread=self.server_thread,
                timeout=20.0,
            )
            if ready:
                if not self.no_browser:
                    self._open_window()
            elif self.server_thread is not None and not self.server_thread.is_alive():
                _log.error("Servidor falhou ao iniciar na porta %s.", self.port)
                self.stop()

        try:
            self.icon.run(setup=_setup)
        finally:
            self.stop()


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    cfg = cfgmod.load_config()

    ap = argparse.ArgumentParser(description="Aiyori Hub (System Tray)")
    ap.add_argument("--port", type=int, default=int(cfg.get("port") or cfgmod.HUB_PORT))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser", action="store_true", help="Abrir em aba normal do navegador")
    ap.add_argument("--browser-app", default="")
    args = ap.parse_args(argv)

    port = int(args.port)
    url = f"http://127.0.0.1:{port}/"
    browser_exe = args.browser_app or None

    if is_hub_running(port):
        _log.info("Aiyori Hub já está ativo em %s; abrindo janela existente.", url)
        if not args.no_browser:
            if args.browser:
                open_in_browser(url)
            else:
                open_app_window(url, browser_exe)
        return 0

    host = "0.0.0.0" if cfg.get("lan_enabled") else "127.0.0.1"
    controller = TrayController(
        port=port,
        host=host,
        browser_exe=browser_exe,
        open_in_tab=bool(args.browser),
        no_browser=bool(args.no_browser),
    )
    controller.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
