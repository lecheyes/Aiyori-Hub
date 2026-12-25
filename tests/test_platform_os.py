"""Testes unitários e de integração da camada multiplataforma (`hub/platform_os.py`) e do sidecar (`hub/sidecar.py`)."""
from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest import mock

import pytest

from hub import __version__
from hub import platform_os
from hub import sidecar


def test_platform_predicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert platform_os.is_windows() is True
    assert platform_os.is_macos() is False
    assert platform_os.is_linux() is False

    monkeypatch.setattr(sys, "platform", "darwin")
    assert platform_os.is_windows() is False
    assert platform_os.is_macos() is True
    assert platform_os.is_linux() is False

    monkeypatch.setattr(sys, "platform", "linux")
    assert platform_os.is_windows() is False
    assert platform_os.is_macos() is False
    assert platform_os.is_linux() is True


def test_subprocess_kwargs_windows_and_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    below = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)

    assert platform_os.subprocess_kwargs() == {"creationflags": no_win}
    assert platform_os.subprocess_kwargs(hide_window=False) == {}
    assert platform_os.subprocess_kwargs(low_priority=True) == {"creationflags": no_win | below}
    assert platform_os.subprocess_kwargs(hide_window=False, low_priority=True) == {"creationflags": below}

    for plat in ("linux", "darwin"):
        monkeypatch.setattr(sys, "platform", plat)
        assert platform_os.subprocess_kwargs() == {}
        assert platform_os.subprocess_kwargs(low_priority=True) == {}


def test_open_folder_multiplatform_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "nao-existe"
    assert platform_os.open_folder(missing) is False

    regular_file = tmp_path / "arquivo.txt"
    regular_file.write_text("oi", encoding="utf-8")
    assert platform_os.open_folder(regular_file) is False

    # Windows com os.startfile
    monkeypatch.setattr(sys, "platform", "win32")
    with mock.patch.object(os, "startfile", create=True) as sf_mock:
        assert platform_os.open_folder(tmp_path) is True
        sf_mock.assert_called_once_with(str(tmp_path))

    # Windows fallback explorer quando startfile não existe
    with (
        mock.patch.object(os, "startfile", None, create=True),
        mock.patch("hub.platform_os.hasattr", side_effect=lambda obj, name: False if (obj is os and name == "startfile") else hasattr(obj, name)),
        mock.patch.object(subprocess, "Popen") as popen_mock,
    ):
        assert platform_os.open_folder(tmp_path) is True
        assert popen_mock.call_args.args[0] == ["explorer", str(tmp_path)]
        assert "creationflags" in popen_mock.call_args.kwargs

    # macOS
    monkeypatch.setattr(sys, "platform", "darwin")
    with mock.patch.object(subprocess, "Popen") as popen_mock:
        assert platform_os.open_folder(tmp_path) is True
        assert popen_mock.call_args.args[0] == ["open", str(tmp_path)]

    # Linux
    monkeypatch.setattr(sys, "platform", "linux")
    with mock.patch.object(subprocess, "Popen") as popen_mock:
        assert platform_os.open_folder(tmp_path) is True
        assert popen_mock.call_args.args[0] == ["xdg-open", str(tmp_path)]

    # OSError nunca vaza
    with mock.patch.object(subprocess, "Popen", side_effect=OSError("boom")):
        assert platform_os.open_folder(tmp_path) is False


def test_copy_to_clipboard_windows_macos_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows: sucesso via Win32 nativo
    monkeypatch.setattr(sys, "platform", "win32")
    with (
        mock.patch.object(platform_os, "_copy_clipboard_win32", return_value=True) as win32_mock,
        mock.patch.object(subprocess, "run") as run_mock,
    ):
        assert platform_os.copy_to_clipboard("abc") is True
        win32_mock.assert_called_once_with("abc")
        run_mock.assert_not_called()

    # Windows: falha Win32 -> fallback clip
    with (
        mock.patch.object(platform_os, "_copy_clipboard_win32", side_effect=OSError("sem clipboard")),
        mock.patch.object(subprocess, "run") as run_mock,
    ):
        assert platform_os.copy_to_clipboard("oi") is True
        assert run_mock.call_args.args[0] == ["clip"]
        assert run_mock.call_args.kwargs["input"] == "oi".encode("utf-16")
        assert "creationflags" in run_mock.call_args.kwargs

    # Windows: ambos falham -> False
    with (
        mock.patch.object(platform_os, "_copy_clipboard_win32", return_value=False),
        mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("no clip")),
    ):
        assert platform_os.copy_to_clipboard("oi") is False

    # macOS: pbcopy
    monkeypatch.setattr(sys, "platform", "darwin")
    with mock.patch.object(subprocess, "run") as run_mock:
        assert platform_os.copy_to_clipboard("mac") is True
        assert run_mock.call_args.args[0] == ["pbcopy"]
        assert run_mock.call_args.kwargs["input"] == b"mac"

    # Linux: fallback wl-copy -> xclip -> xsel
    monkeypatch.setattr(sys, "platform", "linux")
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if cmd[0] == "wl-copy":
            raise FileNotFoundError("wl-copy missing")
        if cmd[0] == "xclip":
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0)

    with mock.patch.object(subprocess, "run", side_effect=fake_run):
        assert platform_os.copy_to_clipboard("linux") is True
    assert calls == [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ]

    with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("none")):
        assert platform_os.copy_to_clipboard("linux") is False


def test_find_chromium_browser_all_platforms(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows
    monkeypatch.setattr(sys, "platform", "win32")
    env = {"ProgramFiles": r"C:\PF", "ProgramFiles(x86)": r"C:\PF86", "LOCALAPPDATA": r"C:\LA"}
    brave_w = r"C:\PF\BraveSoftware\Brave-Browser\Application\brave.exe"
    edge_w = r"C:\PF86\Microsoft\Edge\Application\msedge.exe"
    chrome_w = r"C:\PF\Google\Chrome\Application\chrome.exe"
    chromium_w = r"C:\LA\Chromium\Application\chrome.exe"

    assert platform_os.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p in {brave_w, edge_w, chrome_w}) == brave_w
    assert platform_os.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p in {edge_w, chrome_w}) == edge_w
    assert platform_os.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p in {chrome_w, chromium_w}) == chrome_w
    assert platform_os.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda p: p == chromium_w) == chromium_w
    assert platform_os.find_chromium_browser(env=env, which_fn=lambda _: None, exists_fn=lambda _: False) is None

    # macOS
    monkeypatch.setattr(sys, "platform", "darwin")
    mac_brave = "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
    mac_edge = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    mac_env = {"HOME": "/Users/tester"}
    assert platform_os.find_chromium_browser(env=mac_env, which_fn=lambda _: None, exists_fn=lambda p: p in {mac_brave, mac_chrome}) == mac_brave
    assert platform_os.find_chromium_browser(env=mac_env, which_fn=lambda _: None, exists_fn=lambda p: p in {mac_edge, mac_chrome}) == mac_edge
    assert platform_os.find_chromium_browser(env=mac_env, which_fn=lambda _: None, exists_fn=lambda p: p == mac_chrome) == mac_chrome
    assert platform_os.find_chromium_browser(env=mac_env, which_fn=lambda _: None, exists_fn=lambda _: False) is None

    # Linux
    monkeypatch.setattr(sys, "platform", "linux")
    assert platform_os.find_chromium_browser(which_fn=lambda n: f"/usr/bin/{n}" if n in {"brave-browser", "chromium"} else None) == "/usr/bin/brave-browser"
    assert platform_os.find_chromium_browser(which_fn=lambda n: f"/usr/bin/{n}" if n in {"microsoft-edge", "google-chrome"} else None) == "/usr/bin/microsoft-edge"
    assert platform_os.find_chromium_browser(which_fn=lambda n: f"/usr/bin/{n}" if n == "chromium-browser" else None) == "/usr/bin/chromium-browser"
    assert platform_os.find_chromium_browser(which_fn=lambda _: None) is None


def test_is_pid_alive() -> None:
    assert platform_os.is_pid_alive(os.getpid()) is True
    assert platform_os.is_pid_alive(0) is False
    assert platform_os.is_pid_alive(-10) is False
    assert platform_os.is_pid_alive(True) is False  # type: ignore[arg-type]
    assert platform_os.is_pid_alive(999_999_999) is False

    short = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **platform_os.subprocess_kwargs(),
    )
    short.wait(timeout=5)
    assert platform_os.is_pid_alive(short.pid) is False


def test_sidecar_port_ready_line_and_logging(tmp_path: Path) -> None:
    free = sidecar.pick_free_port("127.0.0.1")
    assert isinstance(free, int) and 1 <= free <= 65535
    assert 1 <= sidecar.resolve_port(0, "127.0.0.1") <= 65535
    assert sidecar.resolve_port(19999, "127.0.0.1") == 19999
    with pytest.raises(ValueError):
        sidecar.resolve_port(-1, "127.0.0.1")

    buf = io.StringIO()
    line = sidecar.emit_ready("127.0.0.1", 18770, "1.2.3", stream=buf)
    assert buf.getvalue() == line + "\n"
    assert line.startswith(sidecar.READY_PREFIX + " ")
    payload = json.loads(line[len(sidecar.READY_PREFIX) + 1 :])
    assert payload == {"host": "127.0.0.1", "port": 18770, "version": "1.2.3"}

    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    root = logging.getLogger()
    orig_handlers, orig_level = list(root.handlers), root.level
    target_log = tmp_path / "logs" / "sidecar.log"
    try:
        sys.stdout = None  # type: ignore[assignment]
        sys.stderr = None  # type: ignore[assignment]
        chosen = sidecar.configure_sidecar_logging(target_log)
        assert chosen == target_log
        assert target_log.parent.is_dir()
        assert sys.stdout is not None and sys.stderr is not None
        assert any(isinstance(h, RotatingFileHandler) for h in root.handlers)
    finally:
        for h in list(root.handlers):
            if getattr(h, "_aiyori_sidecar_handler", False):
                root.removeHandler(h)
                h.close()
        root.handlers[:] = orig_handlers
        root.setLevel(orig_level)
        sys.stdout, sys.stderr = orig_stdout, orig_stderr


def test_sidecar_parent_watchdog_triggers_shutdown() -> None:
    triggered = threading.Event()
    checks = iter([True, True, False])

    class FakeServer:
        should_exit = False

    srv = FakeServer()

    def on_dead() -> None:
        srv.should_exit = True
        triggered.set()

    thread, stop = sidecar.start_parent_watchdog(
        12345,
        on_dead,
        interval=0.02,
        is_alive_fn=lambda _pid: next(checks, False),
    )
    try:
        assert triggered.wait(timeout=2.0) is True
        assert srv.should_exit is True
        thread.join(timeout=2.0)
        assert not thread.is_alive()
    finally:
        stop.set()


def test_sidecar_end_to_end_ready_status_and_watchdog_exit(tmp_path: Path) -> None:
    data_dir = tmp_path / "sidecar_data"
    log_file = tmp_path / "sidecar.log"
    env = os.environ.copy()
    env["AIYORI_HUB_DATA"] = str(data_dir)
    env["PYTHONUNBUFFERED"] = "1"

    parent_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **platform_os.subprocess_kwargs(),
    )
    sidecar_proc: subprocess.Popen | None = None
    try:
        sidecar_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "hub.sidecar",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--parent-pid",
                str(parent_proc.pid),
                "--log-file",
                str(log_file),
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **platform_os.subprocess_kwargs(),
        )

        ready_line = ""
        assert sidecar_proc.stdout is not None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            line = sidecar_proc.stdout.readline()
            if not line:
                break
            if line.startswith(sidecar.READY_PREFIX + " "):
                ready_line = line.strip()
                break

        assert ready_line, f"AIYORI_SIDECAR_READY não emitido (stderr={sidecar_proc.stderr.read() if sidecar_proc.stderr else ''})"
        payload = json.loads(ready_line[len(sidecar.READY_PREFIX) + 1 :])
        assert payload["host"] == "127.0.0.1"
        assert isinstance(payload["port"], int) and payload["port"] > 0
        assert payload["version"] == __version__

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"http://127.0.0.1:{payload['port']}/api/status"
        with opener.open(url, timeout=5.0) as resp:
            assert resp.status == 200
            status_data = json.loads(resp.read().decode("utf-8"))
            assert status_data.get("app") == "Aiyori Hub"

        parent_proc.terminate()
        parent_proc.wait(timeout=5.0)

        code = sidecar_proc.wait(timeout=15.0)
        assert code == 0
        assert not platform_os.is_pid_alive(sidecar_proc.pid)
    finally:
        if parent_proc.poll() is None:
            parent_proc.kill()
            parent_proc.wait(timeout=5.0)
        if sidecar_proc is not None and sidecar_proc.poll() is None:
            sidecar_proc.kill()
            sidecar_proc.wait(timeout=5.0)
