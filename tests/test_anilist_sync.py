"""Testes 100% offline da sincronização bidirecional opcional com o AniList (Fase 3 v3.0)."""
from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import config as cfgmod
from hub import maintenance
from hub.anilist import AniList, AniListRateLimitError
from hub.anilist_sync import AniListSyncService
from hub.db import Database, file_id
from hub.server import create_app


def _make_mock_anilist(handler):
    return httpx.MockTransport(handler)


def _setup_env(td: str) -> None:
    os.environ["AIYORI_HUB_DATA"] = td


def test_connect_pull_push_and_disconnect():
    with tempfile.TemporaryDirectory() as td:
        old = os.environ.get("AIYORI_HUB_DATA")
        _setup_env(td)
        calls: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            q = body.get("query") or ""
            v = body.get("variables") or {}
            calls.append({"auth": request.headers.get("authorization"), "ua": request.headers.get("user-agent"), "q": q, "v": v})
            if "Viewer" in q:
                return httpx.Response(200, json={"data": {"Viewer": {"id": 77, "name": "AiyoriUser", "avatar": {"medium": "https://s4.anilist.co/file/anilistcdn/user/avatar/medium/b77.png"}}}})
            if "MediaListCollection" in q:
                return httpx.Response(200, json={"data": {"MediaListCollection": {"lists": [{"entries": [
                    {"mediaId": 1001, "status": "PLANNING", "progress": 0, "score": 0, "updatedAt": 1700000001,
                     "media": {"id": 1001, "episodes": 12, "title": {"english": "Anime Um"}, "coverImage": {"large": "https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/1001.jpg"}}},
                    {"mediaId": 1002, "status": "CURRENT", "progress": 4, "score": 80, "updatedAt": 1700000002,
                     "media": {"id": 1002, "episodes": 24, "title": {"romaji": "Anime Dois"}, "coverImage": {"large": "https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/1002.jpg"}}},
                ]}]}}})
            if "SaveMediaListEntry" in q:
                return httpx.Response(200, json={"data": {"SaveMediaListEntry": {
                    "id": 9, "mediaId": v["mediaId"], "status": v.get("status", "CURRENT"),
                    "progress": v.get("progress", 0), "score": v.get("scoreRaw", 0), "updatedAt": 1700000100,
                    "media": {"id": v["mediaId"], "episodes": 12, "title": {"english": "Anime Um"}, "coverImage": {"large": "https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/1001.jpg"}},
                }}})
            return httpx.Response(404, json={"errors": [{"message": "unknown"}]})

        try:
            app = create_app(anilist_sync_transport=_make_mock_anilist(handler))
            with TestClient(app) as client:
                r0 = client.get("/api/anilist/status")
                assert r0.status_code == 200
                assert r0.json()["connected"] is False

                secret_tok = "eyJ_TEST_SUPER_SECRET_TOKEN_123456"
                rc = client.post("/api/anilist/connect", json={"token": secret_tok, "client_id": "45678"})
                assert rc.status_code == 200
                st = rc.json()
                assert st["connected"] is True
                assert st["user"]["name"] == "AiyoriUser"
                assert st["list_count"] == 2
                assert st["pending_count"] == 0
                assert "client_id=45678" in st["oauth_url"]
                assert secret_tok not in json.dumps(st)

                # User-Agent e Bearer enviados corretamente
                assert any(c["auth"] == f"Bearer {secret_tok}" and (c["ua"] or "").startswith("AiyoriHub/") for c in calls)

                # /api/config nunca expõe o token
                cfg_res = client.get("/api/config").json()
                assert secret_tok not in json.dumps(cfg_res)

                # Edição manual funciona e atualiza lista
                rm = client.post("/api/anilist/entry/1001", json={"status": "CURRENT", "progress": 2, "score": 85})
                assert rm.status_code == 200
                assert rm.json()["synced"] is True
                assert rm.json()["pending"] is False
                assert rm.json()["entry"]["progress"] == 2

                # Disconnect preserva cache quando clear_cache=False
                rd = client.post("/api/anilist/disconnect", json={"clear_cache": False})
                assert rd.status_code == 200
                assert rd.json()["connected"] is False
                assert rd.json()["list_count"] == 2

                # Disconnect com clear_cache=True limpa lista
                rd2 = client.post("/api/anilist/disconnect", json={"clear_cache": True})
                assert rd2.status_code == 200
                assert rd2.json()["list_count"] == 0
        finally:
            if old is None:
                os.environ.pop("AIYORI_HUB_DATA", None)
            else:
                os.environ["AIYORI_HUB_DATA"] = old


def test_auto_progress_rules_and_cinema_isolation():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "hub.db")
            saved_calls: list[dict] = []

            def handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                q = body.get("query") or ""
                v = body.get("variables") or {}
                if "Viewer" in q:
                    return httpx.Response(200, json={"data": {"Viewer": {"id": 10, "name": "Tester"}}})
                if "MediaListCollection" in q:
                    return httpx.Response(200, json={"data": {"MediaListCollection": {"lists": []}}})
                if "SaveMediaListEntry" in q:
                    saved_calls.append(v)
                    return httpx.Response(200, json={"data": {"SaveMediaListEntry": {
                        "id": 1, "mediaId": v["mediaId"], "status": v["status"], "progress": v["progress"], "score": 0,
                        "updatedAt": int(time.time()), "media": {"id": v["mediaId"], "episodes": 12},
                    }}})
                return httpx.Response(404)

            svc = AniListSyncService(db, transport=_make_mock_anilist(handler))
            try:
                await svc.connect("tok_rules_test_99999")

                # Cria arquivos locais de teste
                p_ep1 = Path(td) / "anime_ep1.mkv"
                p_ep12 = Path(td) / "anime_ep12.mkv"
                p_rep = Path(td) / "rep_ep3.mkv"
                p_cin = Path(td) / "movie_cinema.mkv"
                for p in (p_ep1, p_ep12, p_rep, p_cin):
                    p.write_bytes(b"0")

                db.media_put({"id": 2001, "episodes": 12, "title": {"english": "Rule Show"}})
                db.media_put({"id": 2002, "episodes": 12, "title": {"english": "Repeat Show"}})
                fid1 = db.file_upsert(p_ep1, {"title": "Rule Show", "episode": 1, "season": 1, "group": "", "resolution": "1080p", "media_id": 2001})
                fid12 = db.file_upsert(p_ep12, {"title": "Rule Show", "episode": 12, "season": 1, "group": "", "resolution": "1080p", "media_id": 2001})
                fid_rep = db.file_upsert(p_rep, {"title": "Repeat Show", "episode": 3, "season": 1, "group": "", "resolution": "1080p", "media_id": 2002})
                fid_cin = db.file_upsert(p_cin, {"title": "Rule Show", "episode": 5, "season": 1, "group": "", "resolution": "1080p", "media_id": 2001})
                db.tmdb_link_file(fid_cin, "movie:555", season=None, episode=None)

                # Estado inicial: PLANNING ep 0
                db.anilist_list_upsert(2001, "PLANNING", 0, 0, 12, "Rule Show", "")
                # 1. < 85% não dispara
                r_low = await svc.handle_playback_progress(fid1, 84.0, 100.0)
                assert r_low["triggered"] is False
                assert len(saved_calls) == 0

                # 2. >= 85% em PLANNING -> transita para CURRENT
                r_ep1 = await svc.handle_playback_progress(fid1, 85.0, 100.0)
                assert r_ep1["triggered"] is True
                assert r_ep1["synced"] is True
                assert r_ep1["status"] == "CURRENT"
                assert r_ep1["progress"] == 1

                # 3. Cinema/TMDB é totalmente ignorado mesmo >= 85%
                r_cin = await svc.handle_playback_progress(fid_cin, 95.0, 100.0)
                assert r_cin["triggered"] is False
                assert r_cin["reason"] == "cinema_ignored"

                # 4. >= 85% no último episódio -> CURRENT -> COMPLETED
                r_ep12 = await svc.handle_playback_progress(fid12, 90.0, 100.0)
                assert r_ep12["triggered"] is True
                assert r_ep12["status"] == "COMPLETED"
                assert r_ep12["progress"] == 12

                # 5. Rewatch (ep 1 < 12) NÃO faz downgrade por padrão
                r_down = await svc.handle_playback_progress(fid1, 95.0, 100.0)
                assert r_down["triggered"] is False
                assert r_down["reason"] == "no_downgrade"

                # 6. Com allow_downgrade=True permite reduzir
                svc.update_settings(allow_downgrade=True)
                r_down_ok = await svc.handle_playback_progress(fid1, 95.0, 100.0)
                assert r_down_ok["triggered"] is True
                assert r_down_ok["progress"] == 1

                # 7. REPEATING nunca muda status automaticamente
                db.anilist_list_upsert(2002, "REPEATING", 2, 0, 12, "Repeat Show", "")
                r_rep = await svc.handle_playback_progress(fid_rep, 90.0, 100.0)
                assert r_rep["triggered"] is True
                assert r_rep["status"] == "REPEATING"
                assert r_rep["progress"] == 3
            finally:
                db.close()

    asyncio.run(_run())


def test_offline_queue_retry_429_401_and_pull_preservation():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "hub.db")
            mode = {"code": 200, "retry_after": None, "remote_prog": 1}

            def handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                q = body.get("query") or ""
                v = body.get("variables") or {}
                if "Viewer" in q:
                    return httpx.Response(200, json={"data": {"Viewer": {"id": 55, "name": "OfflineUser"}}})
                if "MediaListCollection" in q:
                    return httpx.Response(200, json={"data": {"MediaListCollection": {"lists": [{"entries": [
                        {"mediaId": 3001, "status": "CURRENT", "progress": mode["remote_prog"], "score": 0, "updatedAt": 1700000001,
                         "media": {"id": 3001, "episodes": 24, "title": {"english": "Queue Show"}}},
                    ]}]}}})
                if "SaveMediaListEntry" in q:
                    if mode["code"] == 429:
                        hdrs = {"Retry-After": str(mode["retry_after"])} if mode["retry_after"] else {}
                        return httpx.Response(429, headers=hdrs, json={"errors": [{"message": "Too Many Requests"}]})
                    if mode["code"] == 500:
                        return httpx.Response(500, text="server error")
                    if mode["code"] == 401:
                        return httpx.Response(401, json={"errors": [{"message": "Invalid token", "status": 401}]})
                    return httpx.Response(200, json={"data": {"SaveMediaListEntry": {
                        "id": 2, "mediaId": v["mediaId"], "status": v.get("status", "CURRENT"),
                        "progress": v.get("progress", 0), "score": 0, "updatedAt": int(time.time()),
                        "media": {"id": v["mediaId"], "episodes": 24},
                    }}})
                return httpx.Response(404)

            svc = AniListSyncService(db, transport=_make_mock_anilist(handler))
            try:
                await svc.connect("tok_queue_test_88888")

                p1 = Path(td) / "q_ep5.mkv"
                p2 = Path(td) / "q_ep3.mkv"
                p1.write_bytes(b"0")
                p2.write_bytes(b"0")
                db.media_put({"id": 3001, "episodes": 24, "title": {"english": "Queue Show"}})
                fid5 = db.file_upsert(p1, {"title": "Queue Show", "episode": 5, "season": 1, "group": "", "resolution": "1080p", "media_id": 3001})
                db.file_upsert(p2, {"title": "Queue Show", "episode": 3, "season": 1, "group": "", "resolution": "1080p", "media_id": 3001})

                # 1. Erro 429 com Retry-After enfileira e respeita delay
                mode["code"] = 429
                mode["retry_after"] = 120
                t_before = time.time()
                r1 = await svc.handle_playback_progress(fid5, 90.0, 100.0)
                assert r1["triggered"] is True
                assert r1["queued"] is True
                q_item = db.anilist_queue_get(3001)
                assert q_item is not None
                assert q_item["payload"]["progress"] == 5
                assert q_item["next_retry_at"] >= t_before + 115

                # 2. Deduplicação: enfileirar progresso menor (3) não rebaixa o pendente (5)
                db.anilist_queue_enqueue(3001, {"progress": 3, "status": "CURRENT"}, allow_downgrade=False)
                assert db.anilist_queue_get(3001)["payload"]["progress"] == 5

                # 3. Pull remoto NÃO sobrescreve item pendente na fila
                mode["remote_prog"] = 2
                await svc.pull_media_list("tok_queue_test_88888", 55)
                assert db.anilist_list_get(3001)["progress"] == 5

                # 4. Erro 401 marca token_expired sem apagar a fila
                mode["code"] = 401
                fl_401 = await svc.flush_queue(force=True)
                assert fl_401["token_expired"] is True
                assert svc.status()["token_expired"] is True
                assert db.anilist_queue_count() == 1

                # 5. Recuperação (200): flush entrega e limpa a fila
                mode["code"] = 200
                fl_ok = await svc.flush_queue(force=True)
                assert fl_ok["flushed"] == 1
                assert fl_ok["pending"] == 0
                assert svc.status()["token_expired"] is False

                # 6. Erro 500 também enfileira e mantém pendência
                mode["code"] = 500
                r500 = await svc.update_entry_manual(3001, progress=6, status="CURRENT")
                assert r500["queued"] is True
                assert db.anilist_queue_count() == 1
            finally:
                db.close()

    asyncio.run(_run())


def test_secret_redaction_backup_diagnostics_and_remote():
    with tempfile.TemporaryDirectory() as td:
        old = os.environ.get("AIYORI_HUB_DATA")
        _setup_env(td)
        secret_tok = "ANILIST_SECRET_TOKEN_ZXCVBNM98765"
        secret_cid = "987654321"
        try:
            db = Database(Path(td) / "hub.db")
            db.setting_set("anilist_token", secret_tok)
            db.setting_set("anilist_client_id", secret_cid)
            db.setting_set("anilist_user", {"id": 1, "name": "SafeUser"})
            db.anilist_list_upsert(10, "CURRENT", 3, 0, 12, "Safe", "")

            # 1. Backup sem chaves (include_keys=False) remove token e client_id do hub.db do ZIP
            cfg = cfgmod.load_config()
            bk_safe = maintenance.build_backup(db, cfg, "3.0.0", include_keys=False)
            with zipfile.ZipFile(io.BytesIO(bk_safe), "r") as z:
                snap_bytes = z.read("hub.db")
                assert secret_tok.encode("utf-8") not in snap_bytes
                snap_path = Path(td) / "snap_check.db"
                snap_path.write_bytes(snap_bytes)
                con = sqlite3.connect(str(snap_path))
                keys = [r[0] for r in con.execute("SELECT key FROM app_settings").fetchall()]
                con.close()
                assert "anilist_token" not in keys
                assert "anilist_client_id" not in keys

            # 2. Backup com include_keys=True preserva (fluxo de migração do usuário)
            bk_full = maintenance.build_backup(db, cfg, "3.0.0", include_keys=True)
            with zipfile.ZipFile(io.BytesIO(bk_full), "r") as z:
                assert secret_tok.encode("utf-8") in z.read("hub.db")

            # 3. Diagnóstico redige token mesmo se vazar em log
            log_dir = Path(td) / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "hub.log"
            log_file.write_text(f"ERROR failed request with {secret_tok} cid={secret_cid}\n", encoding="utf-8")
            diag_zip = maintenance.build_diagnostics_zip(
                db=db, cfg=cfg, version="3.0.0", data_dir=Path(td), cache_dir=Path(td) / "cache", log_file=log_file
            )
            with zipfile.ZipFile(io.BytesIO(diag_zip), "r") as z:
                for name in z.namelist():
                    txt = z.read(name).decode("utf-8", errors="ignore")
                    assert secret_tok not in txt
                    assert secret_cid not in txt
                assert "app_settings" not in json.loads(z.read("system.json"))["db_counts"]

            # 4. /ws/remote nunca expõe token
            db.close()
            app = create_app()
            with TestClient(app) as client:
                with client.websocket_connect("/ws/remote?role=controller") as ws:
                    raw = ws.receive_text()
                    assert secret_tok not in raw
        finally:
            if old is None:
                os.environ.pop("AIYORI_HUB_DATA", None)
            else:
                os.environ["AIYORI_HUB_DATA"] = old


def test_429_bloqueia_a_rede_e_serve_o_cache_vencido():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db = Database(Path(td) / "al.db")
        state, calls = {"limited": False}, []

        def handler(req: httpx.Request) -> httpx.Response:
            calls.append(1)
            if state["limited"]:
                return httpx.Response(429, headers={"Retry-After": "30"}, text="Too Many Requests")
            return httpx.Response(200, json={"data": {"Page": {"media": [{"id": 1, "title": {"romaji": "A"}}]}}})

        async def scenario():
            al = AniList(db, transport=httpx.MockTransport(handler))

            async def drain():
                await asyncio.gather(*list(al._bg_tasks), return_exceptions=True)

            await al.trending()
            db._exec("UPDATE anilist_cache SET fetched_at = 0")
            state["limited"] = True
            items, stale = await al.trending()          # SWR: o refresh em segundo plano leva o 429
            await drain()
            assert stale and items and al.rate_limit_left() > 0
            before = len(calls)
            items, stale = await al.trending()
            await drain()
            assert stale and items and len(calls) == before, "bloqueado: nada vai à rede"
            try:
                await al.search("sem cache nenhum")
            except AniListRateLimitError as e:
                assert 0 < e.retry_after <= 30 and "limite" in str(e)
            else:
                raise AssertionError("sem cache, o limite tem de virar erro claro")
            assert len(calls) == before
            al._blocked_until = time.monotonic() - 1    # passou o prazo: volta à rede
            state["limited"] = False
            await al.search("sem cache nenhum")
            assert len(calls) == before + 1
            await al.close()

        try:
            asyncio.run(scenario())
        finally:
            db.close()


def test_429_sem_cache_e_retry_after_com_teto_e_fallback():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db = Database(Path(td) / "al.db")

        async def blocked_for(header: str | None) -> float:
            headers = {} if header is None else {"Retry-After": header}
            al = AniList(db, transport=httpx.MockTransport(lambda r: httpx.Response(429, headers=headers)))
            try:
                await al.search("x")
            except AniListRateLimitError:
                return al.rate_limit_left()
            finally:
                await al.close()
            raise AssertionError("429 tem de levantar AniListRateLimitError")

        try:
            assert 40 < asyncio.run(blocked_for("45")) <= 45
            for header in (None, "amanha", "-5", "0", "nan"):
                assert 55 < asyncio.run(blocked_for(header)) <= 60, header
            assert 290 < asyncio.run(blocked_for("999999")) <= 300
            assert 290 < asyncio.run(blocked_for("inf")) <= 300
        finally:
            db.close()
