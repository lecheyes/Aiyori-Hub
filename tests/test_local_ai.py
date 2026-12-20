"""Testes de IA local (OpenAI-compatible / Ollama) e pacotes compartilháveis de glossário (.json)."""
from __future__ import annotations

import asyncio
import io
import json
import socket
import threading
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

from hub import config as cfgmod
from hub import maintenance
from hub import media as mediamod
from hub.db import Database
from hub.server import create_app
from hub.standalone_engine import EngineError, StandaloneEngine

LOCAL_SECRET = "loc_super_secret_token_98765"


@contextmanager
def mock_llm_server(mode: str = "openai"):
    """Servidor HTTP mock local em porta efêmera (zero dependência de Ollama)."""
    recorded: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            recorded.append({
                "method": "GET",
                "path": self.path,
                "auth": self.headers.get("Authorization"),
            })
            if self.path == "/v1/models":
                if mode == "openai":
                    return self._send_json(200, {
                        "object": "list",
                        "data": [{"id": "qwen2.5:7b"}, {"id": "llama3.1:8b"}, {"id": "qwen2.5:7b"}],
                    })
                if mode == "ollama_fallback":
                    return self._send_json(404, {"error": "not found"})
                if mode == "auth_error":
                    return self._send_json(401, {"error": "unauthorized"})
                return self._send_json(500, {"error": "boom"})
            if self.path == "/api/tags" and mode == "ollama_fallback":
                return self._send_json(200, {
                    "models": [{"name": "mistral:7b"}, {"model": "gemma2:9b"}],
                })
            return self._send_json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {}
            recorded.append({
                "method": "POST",
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": body,
            })
            if self.path == "/v1/chat/completions":
                msgs = body.get("messages") or []
                user_text = str(msgs[-1].get("content") if msgs else "")
                if "palavra_ou_expressao" in user_text:
                    content = json.dumps({
                        "traducao": "olá",
                        "pronunciation": "konnichiwa",
                        "literal": "este dia",
                        "funcional": "cumprimento usado durante o dia",
                        "exemplo": "こんにちは、元気？",
                        "exemplo_traducao": "Olá, tudo bem?",
                    }, ensure_ascii=False)
                else:
                    try:
                        payload = json.loads(user_text)
                        lines = payload.get("falas") or []
                    except ValueError:
                        lines = []
                    content = json.dumps(
                        [{"id": ln["id"], "texto": f"PT:{ln['texto']}"} for ln in lines],
                        ensure_ascii=False,
                    )
                return self._send_json(200, {
                    "id": "chatcmpl-mock",
                    "choices": [{"message": {"role": "assistant", "content": content}}],
                })
            return self._send_json(404, {"error": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}", recorded
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2.0)


def _unused_port_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


@pytest.fixture()
def hub_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("AIYORI_HUB_DATA", str(data_dir))
    no_anilist = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": {"Page": {"media": []}, "Media": None}})
    )
    app = create_app(
        anilist_transport=no_anilist,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )
    with TestClient(app) as client:
        yield client, app, data_dir, tmp_path


def test_local_ai_translate_and_explain_without_api_key(hub_client) -> None:
    client, _app, _data_dir, _tmp = hub_client
    with mock_llm_server("openai") as (base, recorded):
        r_cfg = client.post("/api/config", json={
            "llm": {
                "provider": "local",
                "local_ai_url": f"{base}/v1/",
                "local_ai_model": "qwen2.5:7b",
                "local_ai_api_key": "",
            },
        })
        assert r_cfg.status_code == 200
        llm_cfg = r_cfg.json()["llm"]
        assert llm_cfg["provider"] == "local"
        assert llm_cfg["ready"] is True
        assert llm_cfg["has_api_key"] is True
        assert llm_cfg["local_ai_url"] == f"{base}/v1"
        assert llm_cfg["local_ai_model"] == "qwen2.5:7b"
        assert llm_cfg["has_local_api_key"] is False

        st = client.get("/api/status").json()["engine"]
        assert st["ready"] is True
        assert "qwen2.5:7b" in st["label"]

        eng_test = client.post("/api/engine/test")
        assert eng_test.status_code == 200
        body_test = eng_test.json()
        assert body_test["ok"] is True
        assert body_test["translation"].startswith("PT:")

        r_exp = client.post("/api/explain", json={
            "word": "こんにちは",
            "sentence": "こんにちは、世界",
            "translation": "Olá, mundo",
            "source": "ja",
            "target": "pt-BR",
        })
        assert r_exp.status_code == 200
        exp = r_exp.json()
        assert exp["traducao"] == "olá"
        assert "qwen2.5:7b" in exp["engine"]

        posts = [x for x in recorded if x["method"] == "POST" and x["path"] == "/v1/chat/completions"]
        assert len(posts) == 2
        assert all(p["auth"] is None for p in posts), "sem API key não deve enviar header Authorization"

        # Com API key opcional configurada, header Bearer deve ser enviado
        client.post("/api/config", json={
            "llm": {"provider": "local", "local_ai_api_key": LOCAL_SECRET},
        })
        eng_auth = StandaloneEngine("local", LOCAL_SECRET, "qwen2.5:7b", base_url=f"{base}/v1")
        tr = asyncio.run(eng_auth.translate(["Hello"], "en", "pt-BR"))
        assert tr == ["PT:Hello"]
        assert recorded[-1]["auth"] == f"Bearer {LOCAL_SECRET}"


def test_local_ai_models_openai_ollama_fallback_and_offline(hub_client) -> None:
    client, _app, _data_dir, _tmp = hub_client

    # OpenAI /v1/models (testando URL temporária sem salvar config)
    with mock_llm_server("openai") as (base, recorded):
        r = client.post("/api/ai/local/models", json={"url": f"{base}/v1", "api_key": ""})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["models"] == ["qwen2.5:7b", "llama3.1:8b"]
        assert isinstance(data["latency_ms"], int) and data["latency_ms"] >= 0
        assert data["error"] == ""
        assert recorded[0]["auth"] is None

    # Fallback nativo Ollama /api/tags
    with mock_llm_server("ollama_fallback") as (base, recorded):
        r = client.post("/api/ai/local/models", json={"url": f"{base}/v1"})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["models"] == ["mistral:7b", "gemma2:9b"]
        assert [x["path"] for x in recorded] == ["/v1/models", "/api/tags"]

    # Erro de autenticação não faz fallback e não vaza segredo
    with mock_llm_server("auth_error") as (base, _recorded):
        r = client.post("/api/ai/local/models", json={"url": f"{base}/v1", "api_key": LOCAL_SECRET})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["models"] == []
        assert LOCAL_SECRET not in data["error"]

    # Servidor offline: retorna erro limpo sem stack trace
    r_off = client.post("/api/ai/local/models", json={"url": _unused_port_url()})
    assert r_off.status_code == 200
    off = r_off.json()
    assert off["ok"] is False
    assert off["models"] == []
    assert "Traceback" not in off["error"]
    assert off["error"]


def test_local_ai_offline_cues_readiness_without_cloud_key(hub_client) -> None:
    client, _app, _data_dir, tmp_path = hub_client
    lib = tmp_path / "lib"
    lib.mkdir()
    video = lib / "Show - 01.mp4"
    video.write_bytes(b"\x00" * 64)
    srt = lib / "Show - 01.en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello world\n", encoding="utf-8")

    with mock_llm_server("openai") as (base, _recorded):
        client.post("/api/config", json={
            "library": {"paths": [str(lib)]},
            "translation": {"target": "pt-BR"},
            "llm": {
                "provider": "local",
                "local_ai_url": f"{base}/v1",
                "local_ai_model": "",
                "local_ai_api_key": "",
            },
        })
        client.post("/api/library/scan")
        fid = client.get("/api/library").json()["unmatched"][0]["id"]

        # Sem modelo definido, IA local não está pronta
        assert client.get("/api/status").json()["engine"]["ready"] is False
        r_missing = client.post("/api/explain", json={"word": "Hello"})
        assert r_missing.status_code == 503

        # Com URL + modelo e sem API key, offline_cues (via /offline/package) traduz normalmente
        client.post("/api/config", json={
            "llm": {"provider": "local", "local_ai_url": f"{base}/v1", "local_ai_model": "qwen2.5:7b"},
        })
        fake_probe = mediamod.Probe(duration=120.0)
        with mock.patch("hub.media.probe", return_value=fake_probe):
            r_pkg = client.get(f"/api/offline/{fid}/package", params={"auto_translate": "true"})
        assert r_pkg.status_code == 200, r_pkg.text
        pkg = r_pkg.json()
        assert pkg["cues"]["translated"] is True
        assert pkg["cues"]["cues"][0]["tr"] == "PT:Hello world"


def test_local_ai_error_does_not_corrupt_when_api_key_empty() -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "internal fail"}})

    eng = StandaloneEngine(
        "local",
        "",
        "qwen2.5:7b",
        base_url="http://127.0.0.1:11434/v1",
        transport=httpx.MockTransport(handler),
        retry_delay=0.0,
    )
    with pytest.raises(EngineError) as exc:
        asyncio.run(eng.translate(["Hi"], "en", "pt-BR"))
    assert "internal fail" in str(exc.value)
    assert "***" not in str(exc.value)


def test_local_ai_api_key_never_leaks_in_config_or_diagnostics(hub_client) -> None:
    client, _app, data_dir, tmp_path = hub_client
    r_post = client.post("/api/config", json={
        "llm": {
            "provider": "local",
            "local_ai_url": "http://127.0.0.1:11434/v1",
            "local_ai_model": "qwen2.5:7b",
            "local_ai_api_key": LOCAL_SECRET,
        },
    })
    assert r_post.status_code == 200
    assert LOCAL_SECRET not in r_post.text
    assert r_post.json()["llm"]["has_local_api_key"] is True

    r_get = client.get("/api/config")
    assert r_get.status_code == 200
    assert LOCAL_SECRET not in r_get.text
    assert r_get.json()["llm"]["has_local_api_key"] is True

    cfg = cfgmod.load_config()
    stripped = maintenance.strip_secrets(cfg)
    assert "local_ai_api_key" not in stripped["llm"]
    assert LOCAL_SECRET not in json.dumps(stripped)

    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "hub.log").write_text(
        f"2026-12-19 01:00:00 [ERROR] local auth Bearer {LOCAL_SECRET}\n",
        encoding="utf-8",
    )
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    db = Database(data_dir / "hub.db")
    try:
        raw_zip = maintenance.build_diagnostics_zip(
            db=db,
            cfg=cfg,
            version="1.0.0",
            data_dir=data_dir,
            cache_dir=cache_dir,
        )
    finally:
        db.close()

    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as z:
        for name in z.namelist():
            content = z.read(name).decode("utf-8", errors="replace")
            assert LOCAL_SECRET not in content, f"segredo vazou em {name}"


def test_glossary_pack_export_merge_replace_and_validation(hub_client) -> None:
    client, _app, data_dir, _tmp = hub_client
    media_id = 4242

    # Semear título da obra no banco e um termo existente
    db = Database(data_dir / "hub.db")
    try:
        db.media_put({"id": media_id, "title": {"english": "Frieren: Beyond Journey's End"}})
        db.glossary_save(media_id, "Senpai", "Senpai", "honorífico", "title")
    finally:
        db.close()

    # Exportação .json
    r_exp = client.get(f"/api/media/{media_id}/glossary/pack")
    assert r_exp.status_code == 200
    cd = r_exp.headers.get("content-disposition", "")
    assert "attachment;" in cd and cd.endswith('.json"') and "frieren" in cd.lower()
    pack = r_exp.json()
    assert pack["schema"] == "aiyori-glossary-v1"
    assert pack["media_title"] == "Frieren: Beyond Journey's End"
    assert pack["src_lang"]
    assert pack["target_lang"]
    assert pack["exported_at"]
    assert pack["entries"] == [
        {"term": "Senpai", "translation": "Senpai", "note": "honorífico", "category": "title"},
    ]

    # Importação modo merge (atualiza case-insensitive, insere novo, ignora duplicado interno e inválido)
    merge_pack = {
        "schema": "aiyori-glossary-v1",
        "entries": [
            {"term": "senpai", "translation": "Veterano", "note": "atualizado", "category": "honorific"},
            {"term": "Zoltraak", "translation": "Zoltraak", "note": "magia", "category": "spell"},
            {"term": "zoltraak", "translation": "Dup", "note": "", "category": ""},
            {"term": "", "translation": "Sem termo"},
        ],
    }
    r_merge = client.post(f"/api/media/{media_id}/glossary/pack", json={"mode": "merge", "pack": merge_pack})
    assert r_merge.status_code == 200
    m = r_merge.json()
    assert (m["added"], m["updated"], m["skipped"], m["total"]) == (1, 1, 2, 2)
    by_term = {it["source_term"].casefold(): it for it in m["items"]}
    assert by_term["senpai"]["target_term"] == "Veterano"
    assert by_term["senpai"]["category"] == "honorific"
    assert by_term["zoltraak"]["category"] == "spell"

    # Importação modo replace
    replace_pack = {
        "schema": "aiyori-glossary-v1",
        "entries": [{"term": "Himmel", "translation": "Himmel", "note": "herói", "category": "character"}],
    }
    r_rep = client.post(f"/api/media/{media_id}/glossary/pack", json={"mode": "replace", "pack": replace_pack})
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert (rep["added"], rep["updated"], rep["skipped"], rep["total"]) == (1, 0, 0, 1)
    assert rep["items"][0]["source_term"] == "Himmel"

    # Rejeições de validação (JSON inválido, schema errado, entries inválido, modo inválido, limite de tamanho)
    r_bad_json = client.post(
        f"/api/media/{media_id}/glossary/pack",
        content=b"{nao-e-json",
        headers={"Content-Type": "application/json"},
    )
    assert r_bad_json.status_code == 400
    assert client.post(
        f"/api/media/{media_id}/glossary/pack",
        json={"schema": "wrong-v0", "entries": []},
    ).status_code == 400
    assert client.post(
        f"/api/media/{media_id}/glossary/pack",
        json={"schema": "aiyori-glossary-v1", "entries": "not-a-list"},
    ).status_code == 400
    assert client.post(
        f"/api/media/{media_id}/glossary/pack",
        json={"mode": "invalid", "pack": replace_pack},
    ).status_code == 400
    huge = b"{" + b" " * (513 * 1024) + b"}"
    assert client.post(
        f"/api/media/{media_id}/glossary/pack",
        content=huge,
        headers={"Content-Type": "application/json"},
    ).status_code == 400
    too_many = {
        "schema": "aiyori-glossary-v1",
        "entries": [{"term": f"t{i}", "translation": f"v{i}"} for i in range(501)],
    }
    assert client.post(f"/api/media/{media_id}/glossary/pack", json=too_many).status_code == 400


def test_lan_guard_blocks_unpaired_glossary_pack_and_local_models(hub_client) -> None:
    client, _app, _data_dir, _tmp = hub_client
    client.post("/api/config", json={"lan_enabled": True})
    headers = {"X-Forwarded-For": "192.168.1.55"}

    assert client.get("/api/media/101/glossary/pack", headers=headers).status_code == 401
    assert client.post(
        "/api/media/101/glossary/pack",
        json={"schema": "aiyori-glossary-v1", "entries": []},
        headers=headers,
    ).status_code == 401
    assert client.post(
        "/api/ai/local/models",
        json={"url": "http://127.0.0.1:11434/v1"},
        headers=headers,
    ).status_code == 401
