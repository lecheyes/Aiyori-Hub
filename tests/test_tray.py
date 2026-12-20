"""Testes unitários do launcher de bandeja (`hub/tray.py`) sem abrir janelas reais."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import subprocess
import sys
from pathlib import Path
from unittest import mock

from PIL import Image

from hub import tray


def test_configure_logging_handles_none_stdio(tmp_path: Path) -> None:
    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    root = logging.getLogger()
    orig_handlers = list(root.handlers)
    orig_level = root.level
    try:
        sys.stdout = None  # type: ignore[assignment]
        sys.stderr = None  # type: ignore[assignment]

        log_file = tray.configure_logging(tmp_path)
        assert log_file == tmp_path / "hub.log"
        assert sys.stdout is not None
        assert sys.stderr is not None
        assert sys.stdout.isatty() is False
        assert sys.stderr.isatty() is False

        print("linha stdout teste")
        sys.stderr.write("linha stderr teste\n")
        sys.stdout.flush()
        sys.stderr.flush()

        tray_handlers = [h for h in root.handlers if getattr(h, "_aiyori_tray_handler", False)]
        assert len(tray_handlers) == 1
        h = tray_handlers[0]
        assert isinstance(h, RotatingFileHandler)
        assert h.maxBytes == 2 * 1024 * 1024
        assert h.backupCount == 3
        h.flush()

        text = log_file.read_text(encoding="utf-8")
        assert "linha stdout teste" in text
        assert "linha stderr teste" in text
    finally:
        for h in list(root.handlers):
            if getattr(h, "_aiyori_tray_handler", False):
                root.removeHandler(h)
                h.close()
        root.handlers[:] = orig_handlers
        root.setLevel(orig_level)
        sys.stdout = orig_stdout
        sys.stderr = orig_stderr


def test_find_chromium_browser_priority_and_fallback() -> None:
    env = {
        "ProgramFiles": r"C:\PF",
        "ProgramFiles(x86)": r"C:\PF86",
        "LOCALAPPDATA": r"C:\LA",
    }
    brave = r"C:\PF\BraveSoftware\Brave-Browser\Application\brave.exe"
    edge = r"C:\PF86\Microsoft\Edge\Application\msedge.exe"
    chrome = r"C:\PF\Google\Chrome\Application\chrome.exe"

    # Brave tem prioridade sobre Edge e Chrome
    with mock.patch.object(sys, "platform", "win32"):
        assert (
            tray.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p in {brave, edge, chrome})
            == brave
        )
        # Sem Brave, escolhe Edge antes de Chrome
        assert (
            tray.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p in {edge, chrome})
            == edge
        )
        # Sem Brave nem Edge, escolhe Chrome
        assert tray.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p == chrome) == chrome
        # Nenhum instalado -> None
        assert tray.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda _: False) is None
        # Ignora env vazia e usa which_fn
        assert (
            tray.find_chromium_browser(
                env={"ProgramFiles": "", "ProgramFiles(x86)": "", "LOCALAPPDATA": ""},
                which_fn=lambda n: r"C:\bin\msedge.exe" if n == "msedge.exe" else None,
                exists_fn=lambda _: False,
            )
            == r"C:\bin\msedge.exe"
        )


def test_open_app_window_and_fallback() -> None:
    url = "http://127.0.0.1:18770/"
    with (
        mock.patch.object(tray, "find_chromium_browser", return_value=r"C:\brave.exe"),
        mock.patch.object(tray.subprocess, "Popen") as popen_mock,
        mock.patch.object(tray.webbrowser, "open") as wb_mock,
    ):
        assert tray.open_app_window(url) is True
        popen_mock.assert_called_once()
        args, kwargs = popen_mock.call_args
        assert args[0] == [r"C:\brave.exe", f"--app={url}"]
        if sys.platform == "win32":
            assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
        else:
            assert "creationflags" not in kwargs
        wb_mock.assert_not_called()

    # Fallback quando nenhum Chromium é encontrado
    with (
        mock.patch.object(tray, "find_chromium_browser", return_value=None),
        mock.patch.object(tray.subprocess, "Popen") as popen_mock,
        mock.patch.object(tray.webbrowser, "open") as wb_mock,
    ):
        assert tray.open_app_window(url) is False
        popen_mock.assert_not_called()
        wb_mock.assert_called_once_with(url)

    # Fallback quando Popen lança OSError
    with (
        mock.patch.object(tray, "find_chromium_browser", return_value=r"C:\broken.exe"),
        mock.patch.object(tray.subprocess, "Popen", side_effect=OSError("boom")),
        mock.patch.object(tray.webbrowser, "open") as wb_mock,
    ):
        assert tray.open_app_window(url) is False
        wb_mock.assert_called_once_with(url)


def test_single_instance_short_circuit() -> None:
    with (
        mock.patch.object(tray, "configure_logging"),
        mock.patch.object(tray, "is_hub_running", return_value=True) as running_mock,
        mock.patch.object(tray, "open_app_window") as open_mock,
        mock.patch.object(tray, "TrayController") as ctrl_mock,
    ):
        code = tray.main(["--port", "18770"])
        assert code == 0
        running_mock.assert_called_once_with(18770)
        open_mock.assert_called_once_with("http://127.0.0.1:18770/", None)
        ctrl_mock.assert_not_called()


def test_icon_loading_and_ico_generation(tmp_path: Path) -> None:
    img = tray.load_tray_image(size=64)
    assert isinstance(img, Image.Image)
    assert img.size == (64, 64)
    assert img.mode == "RGBA"

    # Fallback quando web_dir está vazio
    empty_dir = tmp_path / "empty_web"
    empty_dir.mkdir()
    fb = tray.load_tray_image(web_dir=empty_dir, size=48)
    assert fb.size == (48, 48)
    assert fb.mode == "RGBA"

    ico_path = tmp_path / "app.ico"
    generated = tray.ensure_ico(dest=ico_path, force=True)
    assert generated == ico_path
    assert ico_path.is_file() and ico_path.stat().st_size > 0
    with Image.open(ico_path) as ico:
        sizes = ico.info.get("sizes") or ico.ico.sizes()
        assert (16, 16) in sizes
        assert (256, 256) in sizes


def test_menu_i18n_parity_four_languages() -> None:
    expected_langs = {"pt-BR", "en", "es", "ja"}
    assert set(tray.TRAY_STRINGS.keys()) == expected_langs

    base_keys = set(tray.TRAY_STRINGS["pt-BR"].keys())
    for lang, table in tray.TRAY_STRINGS.items():
        assert set(table.keys()) == base_keys, f"Chaves divergentes em {lang}"
        for k, val in table.items():
            assert isinstance(val, str) and val.strip(), f"Valor vazio: {lang}.{k}"

    assert tray.get_tray_strings("en-US") == tray.TRAY_STRINGS["en"]
    assert tray.get_tray_strings("es-MX") == tray.TRAY_STRINGS["es"]
    assert tray.get_tray_strings("ja-JP") == tray.TRAY_STRINGS["ja"]
    assert tray.get_tray_strings("pt-BR") == tray.TRAY_STRINGS["pt-BR"]
    assert tray.get_tray_strings("fr-FR") == tray.TRAY_STRINGS["pt-BR"]


def test_resolve_lan_url_priority() -> None:
    with mock.patch.object(tray.netmod, "lan_ips", return_value=["192.168.1.50"]):
        assert (
            tray.resolve_lan_url(cfg={"lan_https_url": "https://pc.tailnet.ts.net/", "port": 18770})
            == "https://pc.tailnet.ts.net"
        )
        assert tray.resolve_lan_url(cfg={"lan_https_url": "", "port": 18770}) == "http://192.168.1.50:18770/"

    with mock.patch.object(tray.netmod, "lan_ips", return_value=[]):
        assert tray.resolve_lan_url(cfg={"lan_https_url": "", "port": 18771}) == "http://127.0.0.1:18771/"


def test_tray_controller_clean_shutdown(tmp_path: Path) -> None:
    order: list[str] = []

    class FakeServer:
        should_exit = False

    class FakeThread:
        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            assert fake_server.should_exit is True
            order.append("join")

    class FakeIcon:
        def stop(self) -> None:
            order.append("icon_stop")

    fake_server = FakeServer()
    ctrl = tray.TrayController(port=18770, log_dir=tmp_path)
    ctrl.server = fake_server
    ctrl.server_thread = FakeThread()  # type: ignore[assignment]
    ctrl.icon = FakeIcon()

    ctrl.stop(join_timeout=2.0)
    assert fake_server.should_exit is True
    assert order == ["join", "icon_stop"]

    # Idempotência
    ctrl.stop(join_timeout=2.0)
    assert order == ["join", "icon_stop"]
