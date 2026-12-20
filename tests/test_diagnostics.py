"""Testes automatizados do pacote de diagnóstico sanitizado (`/api/maintenance/diagnostics`)."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

from hub import config as cfgmod
from hub import maintenance
from hub.db import Database
from hub.server import create_app

SECRET_GEMINI = "AIzaSyFakeSecretGeminiKey1234567890"
SECRET_OPENAI = "sk-fakeOpenAiSecretKey9876543210"
SECRET_TMDB = "tmdb_super_secret_key_abcdef"
SECRET_SUBDL = "subdl_secret_value_12345"
SECRET_DISCORD = "998877665544332211"
SECRET_LAN_URL = "https://my-private-pc.tail1234.ts.net/"
SECRET_PAIR_TOKEN = "tok_ultra_secret_lan_pairing_9999"
SECRET_PAIR_PIN = "482913"
SECRET_COOKIE_SID = "sess_secret_cookie_value_abcdef"
FAKE_HOME = r"C:\Users\SecretTester"


def _make_sample_cfg() -> dict:
    return {
        "host": "127.0.0.1",
        "port": 18770,
        "ui_language": "pt-BR",
        "lan_enabled": False,
        "lan_https_url": SECRET_LAN_URL,
        "library": {"paths": [rf"{FAKE_HOME}\Videos\Animes"]},
        "llm": {
            "provider": "gemini",
            "keys": {"gemini": SECRET_GEMINI, "openai": SECRET_OPENAI},
            "models": {"gemini": "gemini-2.5-flash"},
        },
        "tmdb": {"api_key": SECRET_TMDB},
        "subtitles": {"prefer_embedded": True, "subdl_key": SECRET_SUBDL, "opensubtitles_key": ""},
        "discord_rpc": {"enabled": False, "client_id": SECRET_DISCORD},
    }


def test_build_diagnostics_zip_sanitizes_secrets_paths_and_truncates_log(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True)
    cache_dir.mkdir(parents=True)

    db = Database(data_dir / "hub.db")
    try:
        db.vocab_save({"termo": "猫", "traducao": "gato"})
        (data_dir / "lan_pairing.json").write_text(
            json.dumps({
                "token": SECRET_PAIR_TOKEN,
                "pin": SECRET_PAIR_PIN,
                "sessions": {SECRET_COOKIE_SID: {"created_at": 1}},
            }),
            encoding="utf-8",
        )

        # 1250 linhas de log contendo segredos e caminho real de usuário
        lines = [f"2026-12-19 00:00:00 [INFO] line={i}" for i in range(1245)]
        lines.extend([
            f"2026-12-19 00:01:00 [INFO] path={FAKE_HOME}\\Videos\\ep1.mkv",
            f"2026-12-19 00:01:01 [ERROR] auth Bearer {SECRET_OPENAI}",
            f"2026-12-19 00:01:02 [WARN] gem={SECRET_GEMINI} tmdb={SECRET_TMDB}",
            f"2026-12-19 00:01:03 [WARN] pairing token={SECRET_PAIR_TOKEN} pin={SECRET_PAIR_PIN} aiyori_lan={SECRET_COOKIE_SID}",
            f"2026-12-19 00:01:04 [INFO] url={SECRET_LAN_URL} subdl={SECRET_SUBDL} discord={SECRET_DISCORD}",
        ])
        (logs_dir / "hub.log").write_text("\n".join(lines), encoding="utf-8")

        raw_zip = maintenance.build_diagnostics_zip(
            db=db,
            cfg=_make_sample_cfg(),
            version="1.0.0",
            data_dir=data_dir,
            cache_dir=cache_dir,
            tools={"ffmpeg": {"available": True, "path": rf"{FAKE_HOME}\bin\ffmpeg.exe"}},
            home_paths=(FAKE_HOME,),
            max_log_lines=1000,
        )
    finally:
        db.close()

    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as z:
        names = set(z.namelist())
        assert names == {"system.json", "config_sanitized.json", "logs/hub.log"}
        assert "hub.db" not in names
        assert "lan_pairing.json" not in names

        all_text = "\n".join(z.read(n).decode("utf-8") for n in names)
        for secret in (
            SECRET_GEMINI,
            SECRET_OPENAI,
            SECRET_TMDB,
            SECRET_SUBDL,
            SECRET_DISCORD,
            SECRET_LAN_URL,
            SECRET_PAIR_TOKEN,
            SECRET_PAIR_PIN,
            SECRET_COOKIE_SID,
            FAKE_HOME,
            FAKE_HOME.replace("\\", "/"),
        ):
            assert secret not in all_text, f"Vazamento detectado no zip: {secret}"

        system = json.loads(z.read("system.json").decode("utf-8"))
        assert system["app"] == "aiyori-hub"
        assert system["version"] == "1.0.0"
        assert system["db_counts"]["vocab"] == 1
        assert "<HOME>" in system["tools"]["ffmpeg"]["path"]

        cfg_s = json.loads(z.read("config_sanitized.json").decode("utf-8"))
        assert cfg_s["llm"]["keys"]["gemini"] == "<REDACTED>"
        assert cfg_s["llm"]["keys"]["openai"] == "<REDACTED>"
        assert cfg_s["tmdb"]["api_key"] == "<REDACTED>"
        assert cfg_s["subtitles"]["subdl_key"] == "<REDACTED>"
        assert cfg_s["discord_rpc"]["client_id"] == "<REDACTED>"
        assert cfg_s["lan_https_url"] == "<REDACTED_URL>"
        assert cfg_s["library"]["paths"] == [r"<HOME>\Videos\Animes"]

        log_lines = z.read("logs/hub.log").decode("utf-8").splitlines()
        assert len(log_lines) == 1000
        assert "line=0" not in "\n".join(log_lines)
        assert "<HOME>" in "\n".join(log_lines)
        assert "<REDACTED>" in "\n".join(log_lines)


def test_diagnostics_endpoint_and_lan_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data-api"
    monkeypatch.setenv("AIYORI_HUB_DATA", str(data_dir))
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": {}}))
    app = create_app(anilist_transport=transport)
    with TestClient(app) as c:
        cfgmod.save_config({
            "lan_https_url": SECRET_LAN_URL,
            "llm": {"provider": "gemini", "keys": {"gemini": SECRET_GEMINI}, "models": {}},
        })
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        (data_dir / "logs" / "hub.log").write_text(f"ok {SECRET_GEMINI}\n", encoding="utf-8")

        # 1. Loopback -> 200 OK com zip sanitizado
        with mock.patch.object(maintenance, "_default_home_paths", return_value=(FAKE_HOME,)):
            r = c.get("/api/maintenance/diagnostics")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/zip"
        assert 'attachment; filename="aiyori-diagnostics-' in r.headers["content-disposition"]
        assert r.headers["content-disposition"].endswith('.zip"')
        with zipfile.ZipFile(io.BytesIO(r.content), "r") as z:
            joined = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
            assert SECRET_GEMINI not in joined
            assert SECRET_LAN_URL not in joined
            assert "hub.db" not in z.namelist()
            assert "lan_pairing.json" not in z.namelist()

        # 2. LAN/proxy sem pareamento -> 401
        info = c.get("/api/network/info").json()
        tok = info["https_pair_url"].split("token=")[1]
        hdr = {"host": "my-private-pc.tail1234.ts.net", "x-forwarded-for": "100.101.102.104"}
        assert c.get("/api/maintenance/diagnostics", headers=hdr).status_code == 401

        # 3. LAN/proxy pareada -> 200 OK e sem vazar token/PIN de pareamento
        pin = json.loads((data_dir / "lan_pairing.json").read_text(encoding="utf-8"))["pin"]
        r_pair = c.get("/pair", params={"token": tok}, headers=hdr, follow_redirects=False)
        pair_hdr = {**hdr, "cookie": "; ".join(f"{k}={v}" for k, v in r_pair.cookies.items())}
        r_ok = c.get("/api/maintenance/diagnostics", headers=pair_hdr)
        assert r_ok.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_ok.content), "r") as z:
            joined = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
            assert tok not in joined
            assert pin not in joined
