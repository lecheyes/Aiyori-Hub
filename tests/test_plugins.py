"""Testes automatizados (100% offline) da Fase 5 v3.0 — Plugins declarativos e registros externos."""
from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

from hub import config as cfgmod
from hub import maintenance
from hub import network as netmod
from hub.plugins import MAX_MANIFEST_BYTES, PluginError, detect_and_validate_manifest
from hub.server import create_app

HASH_ANIME = "11" * 20
HASH_MOVIE = "22" * 20
SECRET_PLUGIN_KEY = "tz_super_secret_plugin_key_987654"
SECRET_PLUGIN_HEADER = "Bearer plg-header-secret-token-654321"
SECRET_ADDON_TOKEN = "tokpathsecret999888777"

RSS_ANIME_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:nyaa="urn:test:nyaa"><channel><title>Anime Feed</title>
<item><title>[Group] Frieren - 01 [1080p].mkv</title>
<link>magnet:?xt=urn:btih:{HASH_ANIME}&amp;dn=Frieren01</link>
<nyaa:seeders>42</nyaa:seeders><nyaa:leechers>3</nyaa:leechers>
<nyaa:infoHash>{HASH_ANIME}</nyaa:infoHash><nyaa:size>1.4 GiB</nyaa:size></item>
</channel></rss>"""

RSS_MOVIE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:nyaa="urn:test:nyaa"><channel><title>Cinema Feed</title>
<item><title>Inception.2010.1080p.BluRay.x264</title>
<link>magnet:?xt=urn:btih:{HASH_MOVIE}&amp;dn=Inception</link>
<nyaa:seeders>55</nyaa:seeders><nyaa:infoHash>{HASH_MOVIE}</nyaa:infoHash>
<nyaa:size>2.2 GiB</nyaa:size></item>
</channel></rss>"""

ANIME_MEDIA = {
    "id": 154587,
    "idMal": 52991,
    "title": {"romaji": "Sousou no Frieren", "english": "Frieren", "native": "葬送のフリーレン"},
    "format": "TV",
    "episodes": 28,
    "seasonYear": 2023,
    "synonyms": [],
    "relations": {"edges": []},
}


def _make_mock_transport(state: dict | None = None) -> httpx.MockTransport:
    st = state if state is not None else {}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        host = req.url.host or ""
        path = req.url.path or ""

        if host == "evil-redirect.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:18770/api/config"})
        if host == "huge.example":
            return httpx.Response(200, content=b'{"id":"x","name":"x","pad":"' + b"a" * (MAX_MANIFEST_BYTES + 1024) + b'"}')
        if host == "down.example":
            return httpx.Response(503, text="unavailable")
        if host == "anime-rss.example":
            return httpx.Response(200, text=RSS_ANIME_XML, headers={"content-type": "application/rss+xml"})
        if host == "cinema-rss.example":
            return httpx.Response(200, text=RSS_MOVIE_XML, headers={"content-type": "application/rss+xml"})
        if host == "cinema-addon.example":
            if path.endswith("/manifest.json"):
                ver = st.get("addon_version", "1.2.0")
                return httpx.Response(200, json={
                    "id": "org.example.cinemaaddon",
                    "name": "Example Cinema Addon",
                    "version": ver,
                    "description": "Streams de filme para teste",
                    "types": ["movie", "series"],
                    "resources": ["stream"],
                    "idPrefixes": ["tt"],
                    "catalogs": [],
                })
            if "/stream/movie/tt1375666" in path:
                return httpx.Response(200, json={"streams": [
                    {"name": "1080p", "title": "Inception 1080p", "infoHash": HASH_MOVIE},
                ]})
        if host == "token-addon.example" and path.endswith("/manifest.json"):
            return httpx.Response(200, json={
                "id": "org.example.tokenaddon",
                "name": "Token Addon",
                "version": "1.0.0",
                "types": ["movie"],
                "resources": ["stream"],
                "idPrefixes": ["tt"],
                "catalogs": [],
            })
        if host == "registry.example" and path == "/catalog.json":
            ver = st.get("reg_plugin_version", "1.1.0")
            return httpx.Response(200, json={
                "name": "Comunidade Exemplo",
                "plugins": [
                    {
                        "id": "community-anime-rss",
                        "name": "Community Anime RSS",
                        "version": ver,
                        "kind": "anime_indexer",
                        "scope": "anime",
                        "adapter": "rss_nyaa",
                        "base_url": "https://anime-rss.example",
                        "search_template": "https://anime-rss.example/rss?q={query}",
                        "categories": "1_2",
                        "description": "Feed RSS de anime do registro externo",
                        "tags": ["rss", "community"],
                    },
                    {
                        "id": "bad-ssrf-entry",
                        "name": "Bad SSRF",
                        "version": "1.0.0",
                        "kind": "anime_indexer",
                        "scope": "anime",
                        "adapter": "rss_nyaa",
                        "base_url": "http://10.0.0.1",
                        "search_template": "http://10.0.0.1/rss?q={query}",
                    },
                ],
            })
        if host == "torznab-test.example":
            return httpx.Response(200, text="<caps><searching/></caps>", headers={"content-type": "application/xml"})
        return httpx.Response(404, text=f"not found: {url}")

    return httpx.MockTransport(handler)


def _offline_anilist(req: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": {"Media": ANIME_MEDIA}})


@pytest.fixture()
def hub_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    data_dir.mkdir(parents=True)
    cache_dir.mkdir(parents=True)
    monkeypatch.setenv("AIYORI_HUB_DATA", str(data_dir))
    monkeypatch.setenv("AIYORI_HUB_CACHE", str(cache_dir))

    mock_state: dict = {}
    transport = _make_mock_transport(mock_state)
    app = create_app(
        anilist_transport=httpx.MockTransport(_offline_anilist),
        provider_transport=transport,
        stremio_transport=transport,
        plugin_transport=transport,
    )
    app.state.db.media_put(ANIME_MEDIA)
    app.state.db.tmdb_media_upsert({
        "tmdb_key": "movie:tt1375666",
        "media_type": "movie",
        "id": "tt1375666",
        "title": "Inception",
        "original_title": "Inception",
        "year": 2010,
        "imdb_id": "tt1375666",
        "poster": "",
        "backdrop": "",
        "overview": "",
        "alternative_titles": ["Inception"],
    })
    app.state.db.tmdb_media_upsert({
        "tmdb_key": "movie:27205",
        "media_type": "movie",
        "id": 27205,
        "title": "Inception",
        "original_title": "Inception",
        "year": 2010,
        "imdb_id": "tt1375666",
        "poster": "",
        "backdrop": "",
        "overview": "",
        "alternative_titles": ["Inception"],
    })
    with TestClient(app) as client:
        yield client, app, data_dir, cache_dir, mock_state


def test_schema_validation_and_stremio_autodetect():
    # Aiyori Manifest v1 válido
    m = detect_and_validate_manifest({
        "id": "my-anime-rss",
        "name": "Meu Indexador Anime",
        "version": "1.2.3",
        "kind": "anime_indexer",
        "scope": "anime",
        "adapter": "rss_nyaa",
        "base_url": "https://anime-rss.example",
        "search_template": "https://anime-rss.example/?q={query}",
        "categories": ["1_2"],
        "nsfw": False,
    })
    assert m["id"] == "my-anime-rss"
    assert m["adapter"] == "rss_nyaa"
    assert m["scope"] == "anime"
    assert m["categories"] == "1_2"

    # Rejeita ID inseguro / traversal
    with pytest.raises(PluginError):
        detect_and_validate_manifest({
            "id": "../evil",
            "name": "Evil",
            "kind": "anime_indexer",
            "adapter": "rss_nyaa",
            "search_template": "https://anime-rss.example/?q={query}",
        })

    # Rejeita adapter fora da allowlist
    with pytest.raises(PluginError):
        detect_and_validate_manifest({
            "id": "bad-adapter",
            "name": "Bad",
            "kind": "anime_indexer",
            "adapter": "python_eval",
            "search_template": "https://anime-rss.example/?q={query}",
        })

    # Rejeita campos de execução arbitrária
    for key in ("script", "code", "eval", "exec", "python", "shell", "wasm"):
        with pytest.raises(PluginError):
            detect_and_validate_manifest({
                "id": "exec-plugin",
                "name": "Exec",
                "kind": "anime_indexer",
                "adapter": "json_search",
                "search_template": "https://anime-rss.example/api?q={query}",
                key: "alert(1)",
            })

    # Rejeita manifesto acima de 128 KB
    with pytest.raises(PluginError):
        detect_and_validate_manifest({
            "id": "too-big",
            "name": "Too Big",
            "kind": "anime_indexer",
            "adapter": "rss_nyaa",
            "search_template": "https://anime-rss.example/?q={query}",
            "description": "x" * (MAX_MANIFEST_BYTES + 200),
        })

    # Auto-detecção de Stremio manifest.json com normalização stremio://
    sm = detect_and_validate_manifest(
        {
            "id": "org.example.movies",
            "name": "Movies Addon",
            "version": "2.0.0",
            "types": ["movie", "series"],
            "resources": ["stream"],
            "catalogs": [],
        },
        manifest_url="stremio://cinema-addon.example/manifest.json",
    )
    assert sm["adapter"] == "stremio"
    assert sm["kind"] == "cinema_addon"
    assert sm["scope"] == "cinema"
    assert sm["manifest_url"] == "https://cinema-addon.example/manifest.json"


def test_ssrf_and_oversized_blocks(hub_env):
    client, *_ = hub_env
    blocked_urls = [
        "http://127.0.0.1:18770/manifest.json",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/manifest.json",
        "file:///etc/passwd",
        "https://evil-redirect.example/manifest.json",
        "https://huge.example/manifest.json",
    ]
    for url in blocked_urls:
        r = client.post("/api/plugins/install", json={"manifest_url": url})
        assert r.status_code == 400, f"esperado 400 para {url}, veio {r.status_code}: {r.text}"
        r_reg = client.post("/api/plugins/registries", json={"url": url})
        assert r_reg.status_code == 400, f"esperado 400 em registro para {url}, veio {r_reg.status_code}"


def test_catalog_install_toggle_health_update_delete_and_scope_isolation(hub_env):
    client, app, _data_dir, _cache_dir, mock_state = hub_env

    # 1) Catálogo built-in tem itens de Anime e Cinema
    cat_anime = client.get("/api/plugins/catalog?scope=anime").json()["items"]
    cat_cinema = client.get("/api/plugins/catalog?scope=cinema").json()["items"]
    assert any(i["id"] == "anime-rss-standard" for i in cat_anime)
    assert any(i["id"] == "com.linvo.cinemeta" for i in cat_cinema)
    assert not any(i["id"] == "com.linvo.cinemeta" for i in cat_anime)
    assert not any(i["id"] == "anime-rss-standard" for i in cat_cinema)

    # 2) Instalação 1-clique do catálogo built-in
    r_inst = client.post("/api/plugins/install", json={"catalog_id": "anime-rss-standard"})
    assert r_inst.status_code == 200, r_inst.text
    assert r_inst.json()["created"] is True
    assert r_inst.json()["plugin"]["id"] == "anime-rss-standard"
    assert client.post("/api/plugins/install", json={"catalog_id": "anime-rss-standard"}).json()["created"] is False

    # 3) Instala plugin de anime real (mock) e addon Stremio de cinema
    r_a = client.post("/api/plugins/install", json={"manifest": {
        "id": "mock-anime-rss",
        "name": "Mock Anime RSS",
        "version": "1.0.0",
        "kind": "anime_indexer",
        "scope": "anime",
        "adapter": "rss_nyaa",
        "base_url": "https://anime-rss.example",
        "search_template": "https://anime-rss.example/rss?q={query}",
    }})
    assert r_a.status_code == 200, r_a.text

    r_c = client.post("/api/plugins/install", json={"manifest_url": "stremio://cinema-addon.example/manifest.json"})
    assert r_c.status_code == 200, r_c.text
    c_plugin = r_c.json()["plugin"]
    assert c_plugin["kind"] == "cinema_addon"
    assert c_plugin["scope"] == "cinema"

    # Cinema addons lista o addon instalado automaticamente
    cinema_addons = client.get("/api/cinema/addons").json()["addons"]
    assert any(a["name"] == "Example Cinema Addon" and a["enabled"] for a in cinema_addons)

    # 4) Isolamento de escopo nas buscas:
    # Anime vê mock-anime-rss e NÃO vê cinema addon; Cinema NÃO vê mock-anime-rss
    anime_src = client.get("/api/media/154587/sources?episode=1").json()
    assert any(r["provider"] == "mock-anime-rss" for r in anime_src["results"])
    assert not any(g["addon"] == "Example Cinema Addon" for g in anime_src.get("addons") or [])

    cin_prov_src = client.get("/api/cinema/provider-sources/movie/tt1375666").json()
    assert not any(r.get("provider") == "mock-anime-rss" for r in cin_prov_src["results"])
    assert cin_prov_src["providers"] == 0

    tmdb_src = client.get("/api/tmdb/movie/27205/sources")
    assert tmdb_src.status_code == 200, tmdb_src.text
    assert tmdb_src.json()["providers"] == 0

    cin_streams = client.get("/api/cinema/streams/movie/tt1375666").json()
    assert any(g["addon"] == "Example Cinema Addon" and len(g["streams"]) == 1 for g in cin_streams["groups"])

    # 5) Toggle OFF interrompe uso imediatamente em Anime e Cinema (sem restart)
    assert client.post("/api/plugins/mock-anime-rss/toggle", json={"enabled": False}).json()["plugin"]["enabled"] is False
    anime_src_off = client.get("/api/media/154587/sources?episode=1").json()
    assert not any(r["provider"] == "mock-anime-rss" for r in anime_src_off["results"])

    assert client.post(f"/api/plugins/{c_plugin['id']}/toggle", json={"enabled": False}).json()["plugin"]["enabled"] is False
    cin_addons_off = client.get("/api/cinema/addons").json()["addons"]
    assert any(a["name"] == "Example Cinema Addon" and not a["enabled"] for a in cin_addons_off)

    # 6) Health check mede latência e atualiza status
    h_ok = client.post("/api/plugins/mock-anime-rss/health").json()
    assert h_ok["ok"] is True
    assert h_ok["status"] == "ok"
    assert isinstance(h_ok["latency_ms"], int) and h_ok["latency_ms"] >= 0

    # 7) Update de versão do addon Stremio via manifest_url
    mock_state["addon_version"] = "2.5.0"
    u = client.post(f"/api/plugins/{c_plugin['id']}/update").json()
    assert u["updated"] is True
    assert u["previous_version"] == "1.2.0"
    assert u["version"] == "2.5.0"

    # 8) Remoção limpa em ambos os escopos
    assert client.delete("/api/plugins/mock-anime-rss").status_code == 200
    assert client.delete(f"/api/plugins/{c_plugin['id']}").status_code == 200
    assert not any(a["name"] == "Example Cinema Addon" for a in client.get("/api/cinema/addons").json()["addons"])
    assert client.delete("/api/plugins/mock-anime-rss").status_code == 404


def test_external_registries_lifecycle(hub_env):
    client, _app, _data_dir, _cache_dir, mock_state = hub_env
    reg_url = "https://registry.example/catalog.json"

    r_add = client.post("/api/plugins/registries", json={"url": reg_url, "name": "Meu Registro"})
    assert r_add.status_code == 200, r_add.text
    # Entrada SSRF dentro do registro externo é descartada automaticamente
    assert r_add.json()["registry"]["count"] == 1

    cat = client.get("/api/plugins/catalog?scope=anime").json()["items"]
    entry = next(i for i in cat if i["id"] == "community-anime-rss")
    assert entry["source"] == "registry"
    assert entry["installed"] is False

    # Instala direto do registro em 1 clique
    assert client.post("/api/plugins/install", json={"catalog_id": "community-anime-rss"}).status_code == 200

    # Atualiza versão no registro e faz refresh -> marca update_available
    mock_state["reg_plugin_version"] = "2.0.0"
    ref = client.post("/api/plugins/registries/refresh", json={}).json()
    assert ref["refreshed"] == 1
    assert ref["errors"] == []

    cat2 = client.get("/api/plugins/catalog?scope=anime").json()["items"]
    entry2 = next(i for i in cat2 if i["id"] == "community-anime-rss")
    assert entry2["installed"] is True
    assert entry2["update_available"] is True

    # Atualiza plugin a partir do catálogo do registro
    upd = client.post("/api/plugins/community-anime-rss/update").json()
    assert upd["updated"] is True
    assert upd["version"] == "2.0.0"

    # Remove registro
    assert client.delete(f"/api/plugins/registries?url={reg_url}").status_code == 200
    assert client.get("/api/plugins/registries").json()["registries"] == []


def test_lan_local_only_blocks_plugin_mutations(hub_env):
    client, _app, data_dir, _cache_dir, _state = hub_env
    cfgmod.save_config({"lan_enabled": True})
    pairing = netmod.Pairing(data_dir / "lan_pairing.json")
    sid = pairing.session_value()

    # Simula cliente remoto da LAN (não loopback) com cookie válido
    client.cookies.set(netmod.COOKIE, sid)
    with mock.patch("hub.network.is_local_client", return_value=False):
        assert client.get("/api/plugins").status_code == 200
        assert client.get("/api/plugins/catalog").status_code == 200
        for method, path, payload in (
            ("POST", "/api/plugins/install", {"catalog_id": "anime-rss-standard"}),
            ("POST", "/api/plugins/x/toggle", {"enabled": False}),
            ("POST", "/api/plugins/x/update", {}),
            ("POST", "/api/plugins/x/health", {}),
            ("DELETE", "/api/plugins/x", None),
            ("POST", "/api/plugins/registries", {"url": "https://registry.example/catalog.json"}),
            ("POST", "/api/plugins/registries/refresh", {}),
            ("DELETE", "/api/plugins/registries?url=https://registry.example/catalog.json", None),
        ):
            res = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
            assert res.status_code == 403, f"esperado 403 LAN para {method} {path}, veio {res.status_code}"


def test_plugin_credentials_redacted_in_api_backup_and_diagnostics(hub_env):
    client, app, data_dir, cache_dir, _state = hub_env

    # Instala indexador Torznab com apikey + header sensível
    r_tz = client.post("/api/plugins/install", json={
        "manifest": {
            "id": "secret-torznab",
            "name": "Secret Torznab",
            "version": "1.0.0",
            "kind": "anime_indexer",
            "scope": "anime",
            "adapter": "torznab",
            "base_url": "https://torznab-test.example",
            "search_template": "https://torznab-test.example/api",
            "categories": "5070",
        },
        "apikey": SECRET_PLUGIN_KEY,
        "headers": {"Authorization": SECRET_PLUGIN_HEADER},
    })
    assert r_tz.status_code == 200, r_tz.text
    assert SECRET_PLUGIN_KEY not in r_tz.text
    assert SECRET_PLUGIN_HEADER not in r_tz.text
    assert r_tz.json()["plugin"]["has_credentials"] is True

    # Instala addon Stremio com token no caminho
    r_tok = client.post("/api/plugins/install", json={
        "manifest_url": f"https://token-addon.example/{SECRET_ADDON_TOKEN}/manifest.json",
    })
    assert r_tok.status_code == 200, r_tok.text
    assert SECRET_ADDON_TOKEN not in r_tok.text

    # API pública nunca vaza credenciais
    pub_text = client.get("/api/plugins").text
    for sec in (SECRET_PLUGIN_KEY, SECRET_PLUGIN_HEADER, SECRET_ADDON_TOKEN):
        assert sec not in pub_text

    # Backup ZIP include_keys=0 remove apikey, headers e manifest_url tokenizada
    z_no_keys = maintenance.build_backup(app.state.db, cfgmod.load_config(), "3.0.0", include_keys=False)
    with zipfile.ZipFile(io.BytesIO(z_no_keys), "r") as z:
        snap_path = data_dir / "_snap_check.db"
        snap_path.write_bytes(z.read("hub.db"))
    import sqlite3
    con = sqlite3.connect(str(snap_path))
    try:
        rows = con.execute("SELECT id, manifest_url, manifest_json FROM installed_plugins").fetchall()
    finally:
        con.close()
    snap_path.unlink(missing_ok=True)
    dump = json.dumps(rows)
    for sec in (SECRET_PLUGIN_KEY, SECRET_PLUGIN_HEADER, SECRET_ADDON_TOKEN):
        assert sec not in dump

    # Diagnóstico sanitizado redige segredos de plugins também em logs/hub.log
    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "hub.log").write_text(
        f"2026-12-23 [WARN] tz={SECRET_PLUGIN_KEY} hdr={SECRET_PLUGIN_HEADER} tok={SECRET_ADDON_TOKEN}\n",
        encoding="utf-8",
    )
    z_diag = maintenance.build_diagnostics_zip(
        db=app.state.db,
        cfg=cfgmod.load_config(),
        version="3.0.0",
        data_dir=data_dir,
        cache_dir=cache_dir,
    )
    with zipfile.ZipFile(io.BytesIO(z_diag), "r") as z:
        diag_text = "\n".join(z.read(n).decode("utf-8") for n in z.namelist())
    for sec in (SECRET_PLUGIN_KEY, SECRET_PLUGIN_HEADER, SECRET_ADDON_TOKEN):
        assert sec not in diag_text


def test_stremio_pipe_id_normalized_and_traversal_rejected():
    from hub.plugins import detect_and_validate_manifest, PluginError

    raw = {
        "id": "com.example.addon|hosted",
        "name": "Example Hosted Addon",
        "version": "1.2.3",
        "types": ["movie", "series"],
        "resources": [{"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]}],
        "catalogs": [],
    }
    validated = detect_and_validate_manifest(raw, manifest_url="https://addon.example/manifest.json")
    assert validated["id"] == "com.example.addon-hosted"
    assert validated["adapter"] == "stremio"
    assert validated["scope"] == "cinema"

    with pytest.raises(PluginError):
        detect_and_validate_manifest(
            {**raw, "id": "com.example..evil"},
            manifest_url="https://addon.example/manifest.json",
        )


def test_health_accepts_large_rss_feed_and_rejects_oversized(tmp_path):
    import asyncio
    from hub.db import Database
    from hub.providers.registry import ProviderRegistry
    from hub.stremio import StremioClient
    from hub.plugins import PluginManager

    ok_body = (b"<rss><channel>" + (b"<item><title>Ex</title></item>" * 6000) + b"</channel></rss>")
    assert len(ok_body) > 128 * 1024
    too_big_body = b"x" * (2 * 1024 * 1024 + 1024)

    def handler(req: httpx.Request) -> httpx.Response:
        if "big.example" in str(req.url):
            return httpx.Response(200, content=too_big_body, headers={"content-type": "application/xml"})
        return httpx.Response(200, content=ok_body, headers={"content-type": "application/xml"})

    db = Database(tmp_path / "hub.db")
    try:
        reg = ProviderRegistry(tmp_path / "providers")
        st = StremioClient(db, transport=httpx.MockTransport(handler))
        pm = PluginManager(db=db, provider_registry=reg, stremio=st, transport=httpx.MockTransport(handler))

        async def _run():
            p_ok, _ = await pm.install(manifest={
                "id": "rss-large-ok",
                "name": "Large RSS OK",
                "kind": "anime_indexer",
                "scope": "anime",
                "adapter": "rss_nyaa",
                "search_template": "https://feed.example/rss?q={query}",
            })
            h_ok = await pm.health(p_ok["id"])
            assert h_ok["ok"] is True
            assert h_ok["status"] == "ok"

            p_big, _ = await pm.install(manifest={
                "id": "rss-too-big",
                "name": "Too Big RSS",
                "kind": "anime_indexer",
                "scope": "anime",
                "adapter": "rss_nyaa",
                "search_template": "https://big.example/rss?q={query}",
            })
            h_big = await pm.health(p_big["id"])
            assert h_big["ok"] is False
            assert h_big["status"] == "error"

        asyncio.run(_run())
    finally:
        db.close()


def test_parse_rss_description_magnet_and_size_fallback():
    from hub.providers.drivers import parse_rss

    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Example Release 01</title>
        <link>https://tracker.example/get/1.torrent</link>
        <description><![CDATA[<a href="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&amp;tr=udp://tr.example:1337">Magnet</a><br />Size: 420.5MB]]></description>
      </item>
    </channel></rss>"""
    items = parse_rss(xml, provider="ex")
    assert len(items) == 1
    assert items[0].uri.startswith("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
    assert "&amp;" not in items[0].uri
    assert items[0].info_hash == "0123456789abcdef0123456789abcdef01234567"
    assert items[0].size > 400 * 1024 * 1024


def test_safe_fetch_bytes_wraps_ssrf_redirect_as_plugin_error():
    import asyncio
    from hub.plugins import safe_fetch_bytes, PluginError

    def handler(req: httpx.Request) -> httpx.Response:
        if "public.example" in str(req.url):
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/internal"})
        return httpx.Response(200, text="{}")

    with pytest.raises(PluginError, match="URL bloqueada"):
        asyncio.run(safe_fetch_bytes("https://public.example/manifest.json", transport=httpx.MockTransport(handler)))


def test_v31_templates_edit_reorder_test_search_and_last_seen_version(hub_env):
    client, _app, _data_dir, _cache_dir, _state = hub_env

    # 1) Catálogo marca templates .example como is_template=True
    cat = client.get("/api/plugins/catalog?scope=all").json()["items"]
    by_id = {it["id"]: it for it in cat}
    assert by_id["anime-rss-standard"]["is_template"] is True
    assert by_id["subs-json-provider"]["is_template"] is True
    assert by_id["com.linvo.cinemeta"]["is_template"] is False

    # 2) Instala dois indexadores de anime e valida manifest editável, PUT, reorder e test-search
    for pid, name in (("p-alpha", "Alpha Indexer"), ("p-beta", "Beta Indexer")):
        r = client.post("/api/plugins/install", json={
            "manifest": {
                "id": pid,
                "name": name,
                "version": "1.0.0",
                "kind": "anime_indexer",
                "scope": "anime",
                "adapter": "rss_nyaa",
                "base_url": "https://anime-rss.example",
                "search_template": "https://anime-rss.example/rss?q={query}",
            }
        })
        assert r.status_code == 200, r.text
        assert r.json()["plugin"]["can_test_search"] is True

    # GET /manifest e PUT /{id}
    m_res = client.get("/api/plugins/p-alpha/manifest")
    assert m_res.status_code == 200
    manifest = m_res.json()["manifest"]
    manifest["name"] = "Alpha Renamed"
    put_res = client.put("/api/plugins/p-alpha", json={"manifest": manifest})
    assert put_res.status_code == 200, put_res.text
    assert put_res.json()["plugin"]["name"] == "Alpha Renamed"

    # Reorder p-beta para cima (-1)
    re_res = client.post("/api/plugins/p-beta/reorder", json={"direction": -1, "scope": "anime"})
    assert re_res.status_code == 200, re_res.text
    ids = [p["id"] for p in re_res.json()["plugins"] if p["id"] in ("p-alpha", "p-beta")]
    assert ids == ["p-beta", "p-alpha"]

    # Test-search contra o MockTransport (retorna RSS válido)
    ts_res = client.post("/api/plugins/p-beta/test-search", json={"query": "Frieren"})
    assert ts_res.status_code == 200, ts_res.text
    assert ts_res.json()["ok"] is True

    # 3) Persistência de last_seen_version em /api/config
    cfg_save = client.post("/api/config", json={"last_seen_version": "3.0.0"})
    assert cfg_save.status_code == 200
    assert cfg_save.json()["last_seen_version"] == "3.0.0"
    cfg_get = client.get("/api/config").json()
    assert cfg_get["last_seen_version"] == "3.0.0"


def _torznab_manifest(pid: str, url: str) -> dict:
    return {"id": pid, "name": pid, "version": "1.0.0", "kind": "anime_indexer",
            "scope": "anime", "adapter": "torznab", "base_url": url, "search_template": url}


def test_install_local_indexer_requires_explicit_flag_and_loopback(hub_env):
    client = hub_env[0]
    local = _torznab_manifest("prowlarr", "http://127.0.0.1:9696/1/api")

    assert client.post("/api/plugins/install", json={"manifest": local}).status_code == 400
    # a flag dentro do manifesto, sozinha, não libera nada
    assert client.post("/api/plugins/install", json={"manifest": {**local, "local": True}}).status_code == 400

    ok = client.post("/api/plugins/install", json={"manifest": local, "local": True})
    assert ok.status_code == 200, ok.text
    assert ok.json()["plugin"]["local"] is True

    for url in ("http://192.168.0.10:9117/api", "http://169.254.169.254/latest", "https://indexer.example/api"):
        r = client.post("/api/plugins/install",
                        json={"manifest": _torznab_manifest("lan", url), "local": True})
        assert r.status_code == 400, f"{url}: {r.text}"
    sneaky = {**local, "id": "sneaky", "site_url": "http://192.168.0.1/"}
    assert client.post("/api/plugins/install", json={"manifest": sneaky, "local": True}).status_code == 400


def test_editing_legacy_provider_keeps_description(hub_env):
    client = hub_env[0]
    add = client.post("/api/providers", json={"name": "Old Feed", "driver": "rss_xml",
                                              "url": "https://feed.example/rss?q={query}"})
    assert add.status_code == 200, add.text
    pid = next(p["id"] for p in client.get("/api/plugins?scope=anime").json()["plugins"] if p["name"] == "Old Feed")

    manifest = client.get(f"/api/plugins/{pid}/manifest").json()["manifest"]
    manifest["description"] = "minha nota"
    assert client.put(f"/api/plugins/{pid}", json={"manifest": manifest}).status_code == 200

    def description() -> str:
        rows = client.get("/api/plugins?scope=anime").json()["plugins"]
        return next(p["description"] for p in rows if p["id"] == pid)

    assert description() == "minha nota"
    # um toggle reescreve o provedor legado; a descrição continua
    client.post(f"/api/plugins/{pid}/toggle", json={"enabled": False})
    client.post("/api/providers", json={"id": pid, "name": "Old Feed 2", "driver": "rss_xml",
                                        "url": "https://feed.example/rss?q={query}"})
    assert description() == "minha nota"


def test_builtin_anime_rss_template_has_no_site_specific_category(hub_env):
    items = hub_env[0].get("/api/plugins/catalog?scope=all").json()["items"]
    assert next(i for i in items if i["id"] == "anime-rss-standard")["categories"] == ""


def test_editing_any_plugin_manifest_is_persisted(hub_env):
    client = hub_env[0]
    manifest = _torznab_manifest("feed-a", "https://indexer.example/api")
    assert client.post("/api/plugins/install", json={"manifest": manifest}).status_code == 200
    saved = client.get("/api/plugins/feed-a/manifest").json()["manifest"]
    saved["description"] = "editado"
    put = client.put("/api/plugins/feed-a", json={"manifest": saved})
    assert put.json()["plugin"]["description"] == "editado", put.text
    assert client.get("/api/plugins/feed-a/manifest").json()["manifest"]["description"] == "editado"
