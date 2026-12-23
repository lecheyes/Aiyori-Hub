"""Phase 6 v3.0 tests: cross-platform portability, headless mode, Docker/CI files and release manifest."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import build_release_manifest as brm  # noqa: E402
from hub import config as cfgmod  # noqa: E402
from hub import paths as pathmod  # noqa: E402
from hub import platform_os  # noqa: E402
from hub import server as srvmod  # noqa: E402
from hub import sidecar as sidecarmod  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Cross-platform paths
# ---------------------------------------------------------------------------

def test_user_data_dir_respects_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom_data"
    monkeypatch.setenv("AIYORI_HUB_DATA", str(custom))
    assert pathmod.user_data_dir() == custom
    assert custom.is_dir()


def test_user_data_dir_frozen_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIYORI_HUB_DATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    with (
        mock.patch.object(pathmod, "is_frozen", return_value=True),
        mock.patch.object(platform_os, "is_windows", return_value=True),
        mock.patch.object(platform_os, "is_macos", return_value=False),
        mock.patch.object(platform_os, "is_linux", return_value=False),
    ):
        assert pathmod.user_data_dir() == tmp_path / "LocalAppData" / "AiyoriHub" / "data"


def test_user_data_dir_frozen_linux_xdg_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIYORI_HUB_DATA", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg_data"))
    with (
        mock.patch.object(pathmod, "is_frozen", return_value=True),
        mock.patch.object(platform_os, "is_windows", return_value=False),
        mock.patch.object(platform_os, "is_macos", return_value=False),
        mock.patch.object(platform_os, "is_linux", return_value=True),
    ):
        assert pathmod.user_data_dir() == tmp_path / "xdg_data" / "aiyori-hub"

    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    fake_home = tmp_path / "linux_home"
    with (
        mock.patch.object(pathmod, "is_frozen", return_value=True),
        mock.patch.object(platform_os, "is_windows", return_value=False),
        mock.patch.object(platform_os, "is_macos", return_value=False),
        mock.patch.object(platform_os, "is_linux", return_value=True),
        mock.patch.object(Path, "home", return_value=fake_home),
    ):
        assert pathmod.user_data_dir() == fake_home / ".local" / "share" / "aiyori-hub"


def test_user_data_dir_frozen_macos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIYORI_HUB_DATA", raising=False)
    fake_home = tmp_path / "mac_home"
    with (
        mock.patch.object(pathmod, "is_frozen", return_value=True),
        mock.patch.object(platform_os, "is_windows", return_value=False),
        mock.patch.object(platform_os, "is_macos", return_value=True),
        mock.patch.object(platform_os, "is_linux", return_value=False),
        mock.patch.object(Path, "home", return_value=fake_home),
    ):
        assert pathmod.user_data_dir() == fake_home / "Library" / "Application Support" / "AiyoriHub" / "data"


# ---------------------------------------------------------------------------
# 2. Binary resolution across OSes
# ---------------------------------------------------------------------------

def test_find_binary_extra_dirs_path_and_fallbacks(tmp_path: Path) -> None:
    extra = tmp_path / "extra"
    extra.mkdir()
    fake_bin = extra / "ffmpeg"
    fake_bin.write_text("", encoding="utf-8")

    with (
        mock.patch.object(platform_os, "is_windows", return_value=False),
        mock.patch.object(platform_os, "is_macos", return_value=True),
        mock.patch.object(platform_os, "is_linux", return_value=False),
    ):
        assert platform_os.find_binary("ffmpeg", extra_dirs=(extra,), which_fn=lambda _: None) == str(fake_bin)

        # Falls back to /opt/homebrew/bin on macOS when not in extra_dirs or PATH
        brew_path = "/opt/homebrew/bin/ffprobe"
        found = platform_os.find_binary(
            "ffprobe",
            which_fn=lambda _: None,
            is_file_fn=lambda p: p == brew_path,
        )
        assert found == brew_path

        # Missing binary returns None cleanly
        assert platform_os.find_binary("nonexistent", which_fn=lambda _: None, is_file_fn=lambda _: False) is None

    with (
        mock.patch.object(platform_os, "is_windows", return_value=False),
        mock.patch.object(platform_os, "is_macos", return_value=False),
        mock.patch.object(platform_os, "is_linux", return_value=True),
    ):
        linux_path = "/usr/bin/aria2c"
        assert (
            platform_os.find_binary(
                "aria2c",
                which_fn=lambda _: None,
                is_file_fn=lambda p: p == linux_path,
            )
            == linux_path
        )


def test_find_binary_windows_exe_suffix(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "aria2c.exe"
    exe.write_text("", encoding="utf-8")
    with mock.patch.object(platform_os, "is_windows", return_value=True):
        assert platform_os.find_binary("aria2c", extra_dirs=(bin_dir,), which_fn=lambda _: None) == str(exe)


# ---------------------------------------------------------------------------
# 3. Headless mode, /api/health and AIYORI_ALLOWED_HOSTS / AIYORI_HUB_PORT
# ---------------------------------------------------------------------------

def test_is_headless_and_desktop_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for val in ("1", "true", "TRUE", "yes", "on"):
        assert platform_os.is_headless({"AIYORI_HEADLESS": val}) is True
    for val in ("", "0", "false", "no"):
        assert platform_os.is_headless({"AIYORI_HEADLESS": val}) is False

    monkeypatch.setenv("AIYORI_HEADLESS", "1")
    assert platform_os.open_folder(tmp_path) is False
    assert platform_os.copy_to_clipboard("hello") is False


def test_sidecar_resolve_port_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIYORI_HUB_PORT", "19999")
    assert sidecarmod.resolve_port(None, "127.0.0.1") == 19999
    monkeypatch.delenv("AIYORI_HUB_PORT", raising=False)


def test_headless_health_and_desktop_routes_return_400(monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory(prefix="aiyori-f6-test-") as tmp:
        monkeypatch.setenv("AIYORI_HUB_DATA", tmp)
        monkeypatch.setenv("AIYORI_HEADLESS", "1")
        monkeypatch.setenv("AIYORI_ALLOWED_HOSTS", "nas.local, *, 192.168.1.55")
        cfgmod.save_config({"lan_enabled": False})

        app = srvmod.create_app()
        with TestClient(app, base_url="http://127.0.0.1:18770") as client:
            r_health = client.get("/api/health")
            assert r_health.status_code == 200
            body = r_health.json()
            assert body["ok"] is True
            assert body["headless"] is True

            # Allowed host from AIYORI_ALLOWED_HOSTS works; wildcard "*" is ignored
            assert client.get("/api/health", headers={"Host": "nas.local:18770"}).status_code == 200
            assert client.get("/api/health", headers={"Host": "evil.example:18770"}).status_code == 400

            # Desktop-only actions return controlled 400 instead of 500
            assert client.post("/api/system/open-downloads").status_code == 400
            assert client.post("/api/system/open-logs").status_code == 400
            assert client.post("/api/player/external/launch/deadbeef").status_code == 400

        # Non-local client still reaches /api/health even with LAN disabled
        remote_app = srvmod.create_app()
        with TestClient(remote_app, base_url="http://127.0.0.1:18770", client=("192.168.1.55", 54321)) as remote:
            assert remote.get("/api/health", headers={"Host": "192.168.1.55:18770"}).status_code == 200
            assert remote.get("/api/status", headers={"Host": "192.168.1.55:18770"}).status_code == 403


# ---------------------------------------------------------------------------
# 4. Release manifest script (multi-OS latest.json + SHA256SUMS.txt)
# ---------------------------------------------------------------------------

def test_build_release_manifest_multi_os(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    out = tmp_path / "out"
    (raw / "windows-x86_64").mkdir(parents=True)
    (raw / "linux-x86_64").mkdir(parents=True)
    (raw / "darwin-aarch64").mkdir(parents=True)

    files = {
        "windows-x86_64/Aiyori Hub_3.0.0_x64-setup.exe": b"win-exe-bytes",
        "windows-x86_64/Aiyori Hub_3.0.0_x64-setup.exe.sig": b"sig-win-123\n",
        "linux-x86_64/Aiyori Hub_3.0.0_amd64.AppImage": b"linux-appimage-bytes",
        "linux-x86_64/Aiyori Hub_3.0.0_amd64.AppImage.sig": b"sig-linux-456\n",
        "linux-x86_64/Aiyori Hub_3.0.0_amd64.deb": b"linux-deb-bytes",
        "darwin-aarch64/Aiyori Hub_3.0.0_aarch64.dmg": b"mac-dmg-bytes",
        "darwin-aarch64/Aiyori Hub_3.0.0_aarch64.app.tar.gz": b"mac-tar-bytes",
        "darwin-aarch64/Aiyori Hub_3.0.0_aarch64.app.tar.gz.sig": b"sig-mac-789\n",
    }
    for rel, content in files.items():
        p = raw / rel
        p.write_bytes(content)

    result = brm.build_manifest(
        input_dir=raw,
        output_dir=out,
        repo="lecheyes/Aiyori-Hub",
        version="3.0.0",
        tag="v3.0.0",
        pub_date="2026-12-23T12:00:00Z",
    )

    # No spaces or %20 anywhere in output names
    for name in result["files"]:
        assert " " not in name and "%20" not in name

    assert "Aiyori.Hub_3.0.0_x64-setup.exe" in result["files"]
    assert "Aiyori.Hub_3.0.0_amd64.AppImage" in result["files"]
    assert "Aiyori.Hub_3.0.0_amd64.deb" in result["files"]
    assert "Aiyori.Hub_3.0.0_aarch64.dmg" in result["files"]
    assert "Aiyori.Hub_3.0.0_aarch64.app.tar.gz" in result["files"]

    latest = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert latest["version"] == "3.0.0"
    assert set(latest["platforms"].keys()) == {"windows-x86_64", "linux-x86_64", "darwin-aarch64"}
    assert latest["platforms"]["windows-x86_64"]["signature"] == "sig-win-123"
    assert latest["platforms"]["linux-x86_64"]["signature"] == "sig-linux-456"
    assert latest["platforms"]["darwin-aarch64"]["signature"] == "sig-mac-789"
    for info in latest["platforms"].values():
        assert " " not in info["url"] and "%20" not in info["url"]
        assert info["url"].startswith("https://github.com/lecheyes/Aiyori-Hub/releases/download/v3.0.0/")

    # Every SHA256SUMS.txt line matches actual file hash
    sums_lines = (out / "SHA256SUMS.txt").read_text(encoding="utf-8").strip().splitlines()
    parsed = {}
    for line in sums_lines:
        digest, fname = line.split("  ", 1)
        parsed[fname] = digest
        actual = hashlib.sha256((out / fname).read_bytes()).hexdigest()
        assert digest == actual
    expected_files = {p.name for p in out.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt"}
    assert set(parsed.keys()) == expected_files


# ---------------------------------------------------------------------------
# 5. Structural checks: Docker, CI/Release workflows, relative doc links
# ---------------------------------------------------------------------------

def test_docker_and_workflow_files_structure() -> None:
    targets = [
        ROOT / "Dockerfile",
        ROOT / ".dockerignore",
        ROOT / "docker-compose.yml",
        ROOT / ".github" / "workflows" / "ci.yml",
        ROOT / ".github" / "workflows" / "release.yml",
    ]
    for path in targets:
        assert path.is_file(), f"Missing {path}"
        text = path.read_text(encoding="utf-8")
        assert "\t" not in text, f"Tab character found in {path}"

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in dockerfile
    assert "USER aiyori" in dockerfile
    assert "AIYORI_HEADLESS=1" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "ffmpeg" in dockerfile and "aria2" in dockerfile

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "18770:18770" in compose
    assert "./data:/data" in compose
    assert "./media:/media" in compose

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "ubuntu-latest" in ci and "windows-latest" in ci
    assert "docker build" in ci
    assert "libwebkit2gtk-4.1-dev" in ci

    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for key in ("windows-x86_64", "linux-x86_64", "darwin-aarch64", "build_release_manifest.py", "docker-verify"):
        assert key in rel, f"Missing {key} in release.yml"


def test_updated_docs_relative_links_resolve() -> None:
    link_re = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")
    docs = [
        ROOT / "docs" / "DOCKER.md",
        ROOT / "docs" / "MIGRATION.md",
        ROOT / "README.md",
        ROOT / "README.pt-BR.md",
    ]
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        for raw_target in link_re.findall(text):
            target = raw_target.strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (doc.parent / target).resolve()
            assert resolved.exists(), f"Broken relative link in {doc}: {target}"
