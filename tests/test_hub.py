"""Suíte 100% offline do Aiyori Hub (AniList e Aiyori simulados; vídeo sintético via ffmpeg lavfi).

Rodar: venv\\Scripts\\python.exe tests\\test_hub.py
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import zipfile
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="aiyorihub-test-"))
os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

import httpx  # noqa: E402

from hub import config, media, scanner  # noqa: E402
from hub import subtitles as submod  # noqa: E402
from hub.anilist import AniList, AniListError  # noqa: E402
from hub.db import Database, file_id  # noqa: E402
from hub.standalone_engine import EngineError, StandaloneEngine, valid_model  # noqa: E402

SHOW = {"id": 4242, "title": {"romaji": "Test Show", "english": "Test Show", "native": "テスト"},
        "synonyms": [], "format": "TV", "episodes": 12, "coverImage": {"large": None}, "description": "x"}
OTHER = {"id": 7, "title": {"romaji": "Completely Different", "english": None, "native": None}, "synonyms": []}


def run(coro):
    return asyncio.run(coro)


def anilist_handler(calls: list):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        q = body["query"]
        if "MediaListCollection" in q:
            data = {"MediaListCollection": {"lists": [{"name": "Watching", "status": "CURRENT",
                                                       "entries": [{"status": "CURRENT", "progress": 3, "score": 0, "media": SHOW}]}]}}
        elif "Media(id" in q:
            data = {"Media": {**SHOW, "id": body["variables"]["id"]}}
        else:
            data = {"Page": {"media": [OTHER, SHOW]}}
        return httpx.Response(200, json={"data": data})
    return handler


def offline_handler(req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("recusado", request=req)


# ----------------------------------------------------------------------------------
class TestScanner(unittest.TestCase):
    CASES = [
        ("[SubsPlease] Sousou no Frieren - 05 (1080p) [ABCD1234].mkv", "Sousou no Frieren", 5, None, "SubsPlease", "1080p"),
        ("[Erai-raws] Kimetsu no Yaiba 2nd Season - 03v2 [720p][Multiple Subtitle].mkv", "Kimetsu no Yaiba", 3, 2, "Erai-raws", "720p"),
        ("Show.Name.S02E05.1080p.WEB-DL.x264.mkv", "Show Name", 5, 2, None, "1080p"),
        ("Show Name - S01E03 - The Title.mkv", "Show Name", 3, 1, None, None),
        ("Some Anime Ep 07.mp4", "Some Anime", 7, None, None, None),
        ("Bocchi the Rock! 12.mkv", "Bocchi the Rock!", 12, None, None, None),
        ("Your Name (2016) [1080p].mkv", "Your Name", None, None, None, "1080p"),
        ("[Grp] One Piece - 1071 [1080p].mkv", "One Piece", 1071, None, "Grp", "1080p"),
        ("Attack on Titan Season 3 - 10.mkv", "Attack on Titan", 10, 3, None, None),
    ]

    def test_parse_release(self):
        for name, title, ep, season, grp, res in self.CASES:
            with self.subTest(name=name):
                r = scanner.parse_release(name)
                self.assertEqual((r.title, r.episode, r.season, r.group, r.resolution), (title, ep, season, grp, res))

    def test_parse_never_raises(self):
        for name in ["", "05.mkv", "[]", "....mkv", "- - -", "[A][B][C]"]:
            scanner.parse_release(name)

    def test_folder_fallback(self):
        r = scanner.parse_path(Path("C:/Animes/Frieren/05.mkv"))
        self.assertEqual((r.title, r.episode), ("Frieren", 5))

    def test_best_match(self):
        m, score = scanner.best_match("Test Show", [OTHER, SHOW])
        self.assertEqual(m["id"], 4242)
        self.assertGreaterEqual(score, 0.9)
        m, _ = scanner.best_match("Nada a ver", [SHOW])
        self.assertIsNone(m)


class TestMediaHelpers(unittest.TestCase):
    def test_parse_range(self):
        self.assertIsNone(media.parse_range(None, 100))
        self.assertEqual(media.parse_range("bytes=0-", 100), (0, 99))
        self.assertEqual(media.parse_range("bytes=10-19", 100), (10, 19))
        self.assertEqual(media.parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(media.parse_range("bytes=90-500", 100), (90, 99))
        for bad in ["bytes=100-", "bytes=50-10", "items=0-1", "bytes=-", "bytes=-0"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                media.parse_range(bad, 100)

    def test_parse_probe(self):
        err = """Input #0, matroska,webm, from 'x.mkv':
  Metadata:
    title           : Container
  Duration: 00:23:40.04, start: 0.000000, bitrate: 1 kb/s
  Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv), 1920x1080, 23.98 fps (default)
  Stream #0:1(jpn): Audio: aac (LC), 48000 Hz, stereo, fltp (default)
    Metadata:
      title           : Japonês
  Stream #0:2(eng): Audio: opus, 48000 Hz, stereo
  Stream #0:3(eng): Subtitle: ass (default)
    Metadata:
      title           : English
  Stream #0:4[0x1](por): Subtitle: hdmv_pgs_subtitle
"""
        pr = media.parse_probe(err)
        self.assertAlmostEqual(pr.duration, 1420.04, places=2)
        self.assertTrue(pr.video[0].ten_bit)
        self.assertEqual([a.index for a in pr.audio], [1, 2])
        self.assertEqual(pr.audio[0].title, "Japonês")
        self.assertEqual([(s.index, s.lang, s.text, s.title) for s in pr.subtitles],
                         [(3, "eng", True, "English"), (4, "por", False, "")])
        self.assertEqual(media.play_mode(Path("x.mkv"), pr), "transcode")


class TestDatabase(unittest.TestCase):
    def test_roundtrip(self):
        d = TMP / "dbtest"
        d.mkdir(exist_ok=True)
        f = d / "a.mkv"
        f.write_bytes(b"x")
        db = Database(d / "t.db")
        db.cache_put("k", {"a": 1})
        self.assertEqual(db.cache_get("k"), {"a": 1})
        self.assertIsNone(db.cache_get("k", ttl=-1))
        db.media_put(SHOW)
        self.assertEqual(db.media_get(4242)["id"], 4242)
        fid = db.file_upsert(f, {"title": "Test Show", "episode": 1})
        self.assertEqual(fid, file_id(f))
        self.assertTrue(db.set_match(fid, 4242, locked=True))
        db.file_upsert(f, {"title": "Test Show", "episode": 1, "media_id": 7})
        self.assertEqual(db.file_get(fid)["media_id"], 4242, "match manual não pode ser sobrescrito")
        db.progress_put(fid, 100, 1000)
        self.assertEqual(db.continue_watching()[0]["file_id"], fid)
        db.progress_put(fid, 990, 1000)
        self.assertEqual(db.continue_watching(), [])
        db.cues_put(fid, "s2", "pt-BR", ["a"])
        self.assertEqual(db.cues_get(fid, "s2", "pt-BR"), ["a"])
        self.assertEqual(db.files_prune(set()), 1)
        db.close()


class TestAniList(unittest.TestCase):
    def test_cache_and_offline(self):
        db = Database(TMP / "al.db")
        calls: list = []
        al = AniList(db, transport=httpx.MockTransport(anilist_handler(calls)))
        items, stale = run(al.trending())
        self.assertEqual([m["id"] for m in items], [7, 4242])
        self.assertFalse(stale)
        run(al.trending())
        self.assertEqual(len(calls), 1, "segunda chamada deve vir do cache")
        self.assertEqual(db.media_get(4242)["title"]["romaji"], "Test Show")
        lists, _ = run(al.user_list("alguem"))
        self.assertEqual(lists[0]["entries"][0]["progress"], 3)
        # offline: cache vencido ainda serve; sem cache → erro
        db._exec("UPDATE anilist_cache SET fetched_at = 0")
        off = AniList(db, transport=httpx.MockTransport(offline_handler))
        items, stale = run(off.trending())
        self.assertTrue(stale)
        self.assertEqual(len(items), 2)
        with self.assertRaises(AniListError):
            run(off.search("algo inédito"))
        self.assertEqual(run(off.search("   ")), ([], False))
        db.close()


# ----------------------------------------------------------------------------------
SRT = """1
00:00:00,200 --> 00:00:01,200
Hello there

2
00:00:01,400 --> 00:00:02,600
How are you?
"""


def make_video(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    srt = folder / "_src.srt"
    srt.write_text(SRT, encoding="utf-8")
    out = folder / "[Grp] Test Show - 03 (1080p).mkv"
    r = media._run(["-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-i", str(srt),
                    "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "ass",
                    "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=English", str(out)], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-600:])
    srt.unlink()
    (folder / "[Grp] Test Show - 03 (1080p).ja.srt").write_text(SRT.replace("Hello there", "こんにちは"), encoding="utf-8")
    return out


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        cls.lib = TMP / "lib"
        cls.video = make_video(cls.lib / "Test Show")
        cls.al_calls: list = []
        cls.llm_seen: list = []
        cls.app = create_app(anilist_transport=httpx.MockTransport(anilist_handler(cls.al_calls)),
                             llm_transport=httpx.MockTransport(llm_handler(cls.llm_seen)))
        cls.c = TestClient(cls.app)
        cls.c.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)

    def test_01_static_and_security(self):
        r = self.c.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Aiyori Hub", r.text)
        self.assertIn("script-src 'self'", r.headers["content-security-policy"])
        self.assertNotIn("<script>", r.text, "CSP: nada de script inline")
        self.assertEqual(self.c.get("/styles.css").headers["cache-control"], "no-cache", "UI atualiza sem Ctrl+F5")
        self.assertEqual(self.c.get("/api/status", headers={"host": "evil.example"}).status_code, 400)
        st = self.c.get("/api/status").json()
        self.assertNotIn("aiyori", st, "sem ponte do Aiyori Desktop")
        self.assertEqual(st["engine"]["active"], "standalone")
        self.assertEqual(st["providers"], [])
        self.assertEqual([d["id"] for d in st["downloaders"]], ["aria2"])

    def test_02_config(self):
        r = self.c.post("/api/config", json={"library": {"paths": [str(self.lib)]},
                                              "llm": {"provider": "gemini", "api_key": "test-gemini-key-123456"},
                                              "aiyori": {"url": "http://127.0.0.1:18765", "token": "t0k"},
                                              "engine": {"mode": "bridge"},
                                              "translation": {"target": "pt-BR"}, "port": 1})
        self.assertEqual(r.status_code, 200, "chaves da ponte antiga são ignoradas sem erro")
        cfg = r.json()
        self.assertNotIn("aiyori", cfg)
        self.assertNotIn("engine", cfg)
        self.assertEqual(cfg["port"], 18770)
        raw = json.loads((TMP / "data" / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("aiyori", raw)

    def test_03_scan_and_library(self):
        r = self.c.post("/api/library/scan").json()
        self.assertEqual((r["files"], r["matched_now"], r["unmatched"], r["offline"]), (1, 1, 0, False))
        lib = self.c.get("/api/library").json()
        self.assertEqual(len(lib["entries"]), 1)
        e = lib["entries"][0]
        self.assertEqual(e["media"]["id"], 4242)
        self.assertEqual(e["files"][0]["episode"], 3)
        self.__class__.fid = e["files"][0]["id"]
        det = self.c.get("/api/media/4242").json()
        self.assertEqual(det["files"][0]["id"], self.fid)

    def test_04_manual_match(self):
        self.assertEqual(self.c.post("/api/library/match", json={"file_ids": [self.fid], "media_id": None}).json()["updated"], 1)
        self.assertEqual(len(self.c.get("/api/library").json()["unmatched"]), 1)
        self.c.post("/api/library/scan")
        self.assertEqual(len(self.c.get("/api/library").json()["unmatched"]), 1, "desassociação manual fica travada")
        self.c.post("/api/library/match", json={"file_ids": [self.fid], "media_id": 4242})
        self.assertEqual(len(self.c.get("/api/library").json()["entries"]), 1)

    def test_05_file_info_and_cues(self):
        info = self.c.get(f"/api/files/{self.fid}").json()
        self.assertEqual(info["mode"], "remux")
        keys = {s["key"]: s for s in info["subtitles"]}
        self.assertEqual(keys["s2"]["lang"], "eng")
        self.assertIn("x0", keys)
        self.assertEqual(len(info["audio"]), 1)
        r = self.c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()
        self.assertTrue(r["translated"])
        self.assertEqual([c["text"] for c in r["cues"]], ["Hello there", "How are you?"])
        self.assertEqual(r["cues"][0]["tr"], "PT:Hello there")
        n = len(self.llm_seen)
        self.c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"})
        self.assertEqual(len(self.llm_seen), n, "cues traduzidas vêm do cache")
        side = self.c.get(f"/api/files/{self.fid}/cues", params={"track": "x0"}).json()
        self.assertEqual((side["source"], side["cues"][0]["text"]), ("ja", "こんにちは"))
        self.assertEqual(self.c.get(f"/api/files/{self.fid}/cues", params={"track": "../1"}).status_code, 400)
        self.assertEqual(self.c.get(f"/api/files/{self.fid}/cues", params={"track": "s9"}).status_code, 404)

    def test_06_prepare_and_stream(self):
        self.assertEqual(self.c.get(f"/api/files/{self.fid}/stream").status_code, 409)
        st = self.c.post(f"/api/files/{self.fid}/prepare").json()
        deadline = time.time() + 60
        while st["state"] == "working" and time.time() < deadline:
            time.sleep(0.3)
            st = self.c.post(f"/api/files/{self.fid}/prepare").json()
        self.assertEqual(st["state"], "ready", st)
        self.assertNotIn("path", st, "caminho local nunca vai ao navegador")
        full = self.c.get(f"/api/files/{self.fid}/stream")
        self.assertEqual(full.status_code, 200)
        size = len(full.content)
        self.assertEqual(full.content[4:8], b"ftyp")
        part = self.c.get(f"/api/files/{self.fid}/stream", headers={"Range": "bytes=0-99"})
        self.assertEqual(part.status_code, 206)
        self.assertEqual(len(part.content), 100)
        self.assertEqual(part.headers["content-range"], f"bytes 0-99/{size}")
        bad = self.c.get(f"/api/files/{self.fid}/stream", headers={"Range": f"bytes={size}-"})
        self.assertEqual(bad.status_code, 416)

    def test_07_unknown_ids(self):
        for fid in ["0" * 20, "..%2F..%2Fwin.ini", "abc"]:
            with self.subTest(fid=fid):
                self.assertEqual(self.c.get(f"/api/files/{fid}").status_code, 404)
        self.assertEqual(self.c.post("/api/progress", json={"file_id": "../x"}).status_code, 404)

    def test_08_progress_continue(self):
        self.assertTrue(self.c.post("/api/progress", json={"file_id": self.fid, "position": 1.5, "duration": 3}).json()["ok"])
        self.assertEqual(self.c.get("/api/continue").json()["items"], [], "posição < 5 s não conta")
        self.c.post("/api/progress", json={"file_id": self.fid, "position": 600, "duration": 1400})
        items = self.c.get("/api/continue").json()["items"]
        self.assertEqual(items[0]["file"]["id"], self.fid)
        self.assertEqual(items[0]["media"]["id"], 4242)
        self.assertEqual(self.c.post("/api/progress", json={"file_id": self.fid, "position": "x"}).status_code, 400)

    def test_09_study_engine(self):
        r = self.c.post("/api/explain", json={"word": "Hello", "sentence": "Hello there"})
        self.assertEqual(r.json()["traducao"], "oi")
        self.assertEqual(self.c.post("/api/explain", json={"word": " "}).status_code, 400)
        v = self.c.post("/api/vocab", json={"termo": "Hello", "frase": "Hello there"}).json()
        self.assertEqual((v["ok"], v["saved_to"]), (True, "hub"))
        self.assertTrue(all(q.url.port != 18765 for q in self.llm_seen))
        self.assertEqual(self.c.get("/api/glossaries").status_code, 404, "rota da ponte removida")

    def test_10_discover_and_lists(self):
        d = self.c.get("/api/discover").json()
        self.assertEqual(len(d["trending"]), 2)
        self.assertFalse(d["offline"])
        self.c.post("/api/config", json={"anilist": {"username": "alguem"}})
        self.assertEqual(self.c.get("/api/anilist/user").json()["lists"][0]["status"], "CURRENT")
        self.assertEqual(self.c.get("/api/search", params={"q": ""}).json()["results"], [])


class TestServerOffline(unittest.TestCase):
    def test_everything_offline(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        if not (TMP / "lib").exists():      # roda também sozinho, sem depender de TestServer
            make_video(TMP / "lib" / "Test Show")
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data-offline")
        try:
            app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                             llm_transport=httpx.MockTransport(offline_handler))
            with TestClient(app) as c:
                self.assertFalse(c.get("/api/status").json()["engine"]["ready"])
                d = c.get("/api/discover").json()
                self.assertEqual((d["trending"], d["offline"]), ([], True))
                self.assertEqual(c.post("/api/explain", json={"word": "x"}).status_code, 503)
                self.assertEqual(c.get("/api/media/1").status_code, 503)
                c.post("/api/config", json={"library": {"paths": [str(TMP / "lib")]}})
                r = c.post("/api/library/scan").json()
                self.assertEqual((r["files"], r["unmatched"], r["offline"]), (1, 1, True))
                fid = c.get("/api/library").json()["unmatched"][0]["id"]
                cues = c.get(f"/api/files/{fid}/cues", params={"track": "s2"}).json()
                self.assertFalse(cues["translated"])
                self.assertTrue(cues["warning"])
                self.assertEqual(len(cues["cues"]), 2)
        finally:
            os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")


def llm_handler(seen: list, max_ok: int = 1000, poison: str | None = None):
    """Simula Gemini (nativo) e os provedores compatíveis com OpenAI.

    Lotes maiores que `max_ok`, ou contendo `poison`, voltam desalinhados (falta o último id).
    """
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        body = json.loads(req.content)
        gemini = req.url.host == "generativelanguage.googleapis.com"
        user = body["contents"][0]["parts"][0]["text"] if gemini else body["messages"][1]["content"]
        data = json.loads(user)
        if "falas" in data:
            items = [{"id": f["id"], "texto": "PT:" + f["texto"]} for f in data["falas"]]
            if len(items) > max_ok or any(f["texto"] == poison for f in data["falas"]):
                items = items[:-1]
            text = "```json\n" + json.dumps(items) + "\n```"
        else:
            text = json.dumps({"traducao": "oi", "pronunciation": "he-LOU", "literal": "olá",
                               "funcional": "saudação", "exemplo": "Hello!", "exemplo_traducao": "Oi!"})
        if gemini:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"text": "pensando", "thought": True}, {"text": text}]}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
    return handler


def recording_offline(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        raise httpx.ConnectError("recusado", request=req)
    return handler


def batch_sizes(seen: list) -> list[int]:
    out = []
    for r in seen:
        b = json.loads(r.content)
        user = b["contents"][0]["parts"][0]["text"] if "contents" in b else b["messages"][1]["content"]
        out.append(len(json.loads(user).get("falas") or []))
    return out


class TestStandaloneEngine(unittest.TestCase):
    KEY = "test-key-0000000000"

    def engine(self, handler, provider="groq", model=""):
        return StandaloneEngine(provider, self.KEY, model, transport=httpx.MockTransport(handler), retry_delay=0)

    def test_translate_batch_uses_context_and_memo(self):
        seen: list = []
        eng = self.engine(llm_handler(seen))
        out = run(eng.translate_batch(["a", "b"], ["ctx"], "en", "pt-BR"))
        self.assertEqual(out, ["PT:a", "PT:b"])
        self.assertIn("ctx", seen[0].content.decode())
        run(eng.translate_batch(["a", "b"], ["ctx"], "en", "pt-BR"))
        self.assertEqual(len(seen), 1, "segundo pedido igual vem do memo")

    def test_batches_by_id(self):
        seen: list = []
        texts = [f"line {i}" for i in range(120)]
        out = run(self.engine(llm_handler(seen)).translate(texts, "en", "pt-BR"))
        self.assertEqual(out, ["PT:" + t for t in texts])
        self.assertEqual(batch_sizes(seen), [50, 50, 20])
        self.assertEqual(seen[0].headers["authorization"], f"Bearer {self.KEY}")
        self.assertEqual(str(seen[0].url), "https://api.groq.com/openai/v1/chat/completions")

    def test_misaligned_batch_is_subdivided(self):
        seen: list = []
        texts = [f"line {i}" for i in range(40)]
        out = run(self.engine(llm_handler(seen, max_ok=10), "gemini").translate(texts, "en", "pt-BR"))
        self.assertEqual(out, ["PT:" + t for t in texts])
        self.assertEqual(batch_sizes(seen), [40, 20, 10, 10, 20, 10, 10])
        self.assertEqual(seen[0].headers["x-goog-api-key"], self.KEY)
        self.assertNotIn(self.KEY, str(seen[0].url))

    def test_unrecoverable_line_and_budget(self):
        texts = ["a", "b", "ruim", "d"]
        out = run(self.engine(llm_handler([], poison="ruim")).translate(texts, "en", "pt-BR"))
        self.assertEqual(out, ["PT:a", "PT:b", "", "PT:d"])
        seen: list = []
        with self.assertRaises(EngineError):
            run(self.engine(llm_handler(seen, max_ok=0)).translate([str(i) for i in range(50)], "en", "pt-BR"))
        self.assertLessEqual(len(seen), 20, "resposta sempre ruim não esgota a cota")

    def test_explain_fallback_and_redaction(self):
        good = llm_handler([])

        def first_model_missing(req):
            if "gpt-oss-120b" in req.content.decode():
                return httpx.Response(404, json={"error": {"message": "model not found"}})
            return good(req)
        d = run(self.engine(first_model_missing).explain("Hello", "Hello there"))
        self.assertEqual((d["traducao"], d["nota"], d["pronunciation"]), ("oi", "saudação", "he-LOU"))
        self.assertIn("gpt-oss-20b", d["engine"])
        for status in (400, 401):
            def echo(req, status=status):
                return httpx.Response(status, json={"error": {"message": f"bad key {self.KEY}"}})
            with self.assertRaises(EngineError) as ctx:
                run(self.engine(echo).explain("Hello"))
            self.assertNotIn(self.KEY, str(ctx.exception))
        with self.assertRaises(EngineError):
            run(self.engine(offline_handler).explain("Hello"))
        self.assertFalse(valid_model("openrouter", "openai/gpt-4o"))
        self.assertTrue(valid_model("openrouter", "meta-llama/llama-3.3-70b-instruct:free"))
        self.assertFalse(valid_model("gemini", "../x"))


class TestStandaloneServer(unittest.TestCase):
    """Motor próprio do Hub (único motor; a ponte do Aiyori Desktop foi removida)."""
    KEY = "test-gemini-key-123456"

    @classmethod
    def setUpClass(cls):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data-solo")
        make_video(TMP / "solo" / "Test Show")

    @classmethod
    def tearDownClass(cls):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

    def setUp(self):
        shutil.rmtree(TMP / "data-solo", ignore_errors=True)
        self.llm: list = []

    def client(self, **llm_opts):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                         llm_transport=httpx.MockTransport(llm_handler(self.llm, **llm_opts)))
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def scan(self, c) -> str:
        c.post("/api/config", json={"library": {"paths": [str(TMP / "solo")]}})
        c.post("/api/library/scan")
        return c.get("/api/library").json()["unmatched"][0]["id"]

    def set_key(self, c, **extra):
        return c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": self.KEY}, **extra})

    def test_key_never_returned(self):
        c = self.client()
        r = self.set_key(c)
        self.assertTrue(r.json()["llm"]["has_api_key"])
        for resp in (r, c.get("/api/config"), c.get("/api/status")):
            self.assertNotIn(self.KEY, resp.text)
        raw = TMP / "data-solo" / "config.json"
        # campo vazio ou máscara mantêm a chave; outro provedor não a herda
        c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": ""}})
        c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": "••••••••"}})
        self.assertEqual(json.loads(raw.read_text(encoding="utf-8"))["llm"]["keys"]["gemini"], self.KEY)
        self.assertFalse(c.post("/api/config", json={"llm": {"provider": "groq"}}).json()["llm"]["has_api_key"])
        r = c.post("/api/config", json={"llm": {"provider": "gemini", "clear_api_key": True}}).json()
        self.assertFalse(r["llm"]["has_api_key"])
        self.assertNotIn(self.KEY, raw.read_text(encoding="utf-8"))
        for bad in ({"llm": {"provider": "openrouter", "model": "openai/gpt-4o"}}, {"llm": {"provider": "x"}},
                    {"llm": {"api_key": "com espaço"}}, {"llm": "x"}):
            self.assertEqual(c.post("/api/config", json=bad).status_code, 400, bad)

    def test_standalone_study_with_aiyori_closed(self):
        c = self.client()
        fid = self.scan(c)
        st = c.get("/api/status").json()["engine"]
        self.assertEqual((st["active"], st["ready"]), ("standalone", False))
        r = c.post("/api/explain", json={"word": "Hello"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("Configurações", r.json()["detail"])
        self.assertNotIn("Aiyori", r.json()["detail"])
        self.set_key(c)
        cues = c.get(f"/api/files/{fid}/cues", params={"track": "s2"}).json()
        self.assertEqual((cues["translated"], cues["cues"][0]["tr"], cues["warning"]), (True, "PT:Hello there", None))
        n = len(self.llm)
        c.get(f"/api/files/{fid}/cues", params={"track": "s2"})
        self.assertEqual(len(self.llm), n, "cues traduzidas vêm do cache")
        self.assertEqual(c.post("/api/explain", json={"word": "Hello"}).json()["traducao"], "oi")
        self.assertTrue(c.post("/api/engine/test").json()["ok"])
        self.assertTrue(all(q.url.port != 18765 for q in self.llm), "nenhuma chamada à antiga ponte")

    def test_partial_translation_not_cached(self):
        c = self.client(poison="How are you?")
        fid = self.scan(c)
        self.set_key(c)
        r = c.get(f"/api/files/{fid}/cues", params={"track": "s2"}).json()
        self.assertEqual([x["tr"] for x in r["cues"]], ["PT:Hello there", ""])
        self.assertTrue(r["warning"])
        self.assertIsNone(c.app.state.db.cues_get(fid, "s2", "pt-BR"))

    def test_cues_report_progress(self):
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        r = c.get(f"/api/files/{fid}/cues", params={"track": "s2"}).json()
        self.assertIs(r["partial"], False)
        self.assertGreaterEqual(r["progress"]["total"], 1)
        self.assertEqual(r["progress"]["done"], r["progress"]["total"])
        n = len(self.llm)
        r2 = c.get(f"/api/files/{fid}/cues", params={"track": "s2"}).json()
        self.assertEqual(len(self.llm), n, "segunda chamada vem do cache")
        self.assertIs(r2["partial"], False)
        self.assertEqual(r2["progress"]["done"], r2["progress"]["total"])

    def long_sidecar(self) -> None:
        side = next((TMP / "solo" / "Test Show").glob("*.mkv")).with_suffix(".en.srt")
        side.write_text("".join(
            f"{i + 1}\n00:{i // 60:02d}:{i % 60:02d},000 --> 00:{i // 60:02d}:{i % 60:02d},900\nl{i}\n\n"
            for i in range(120)), encoding="utf-8")
        self.addCleanup(side.unlink, missing_ok=True)

    def test_cues_at_returns_window_first(self):
        self.long_sidecar()
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        r = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "at": 100.5}).json()
        first = llm_users(self.llm[:1])[0]["falas"]
        self.assertIn("l100", [f["texto"] for f in first])
        self.assertNotIn("l0", [f["texto"] for f in first])
        self.assertIsInstance(r["partial"], bool)
        self.assertGreaterEqual(r["progress"]["done"], 1)
        self.assertEqual(r["progress"]["total"], 3)
        self.assertTrue(all(x["tr"] == f"PT:l{i}" for i, x in enumerate(r["cues"]) if i >= 100))
        r2 = c.get(f"/api/files/{fid}/cues", params={"track": "x0"}).json()
        self.assertIs(r2["partial"], False)
        self.assertTrue(all(x["tr"] == f"PT:l{i}" for i, x in enumerate(r2["cues"])))
        self.assertIsNotNone(c.app.state.db.cues_get(fid, "x0", "pt-BR"))
        self.assertEqual(len(self.llm), 3, "nenhum lote repetido")

    def test_cues_at_missing_warning_only_when_done(self):
        self.long_sidecar()
        c = self.client(poison="l110")
        fid = self.scan(c)
        self.set_key(c)
        tq = c.app.state.tq
        real = tq.wait_index

        async def running_with_gaps(job, index, timeout):
            snap = await real(job, index, timeout)
            return {**snap, "state": "running", "missing": 2}
        tq.wait_index = running_with_gaps
        r = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "at": 100.5}).json()
        tq.wait_index = real
        self.assertIs(r["partial"], True)
        self.assertFalse(r["warning"])
        final = c.get(f"/api/files/{fid}/cues", params={"track": "x0"}).json()
        self.assertIs(final["partial"], False)
        self.assertTrue(final["warning"])
        self.assertIsNone(c.app.state.db.cues_get(fid, "x0", "pt-BR"))

    def test_cues_at_cache_hit_no_engine_calls(self):
        self.long_sidecar()
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        c.get(f"/api/files/{fid}/cues", params={"track": "x0"})
        n = len(self.llm)
        r = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "at": 50}).json()
        self.assertEqual(len(self.llm), n)
        self.assertIs(r["partial"], False)

    def test_focus_index(self):
        from hub.server import focus_index
        cues = [{"start": i, "end": i + 0.9} for i in range(10)]
        self.assertEqual(focus_index(cues, 3.5), 3)
        self.assertEqual(focus_index(cues, 3.95), 4)
        self.assertEqual(focus_index(cues, 500), 9)
        self.assertEqual(focus_index(cues, 0), 0)
        self.assertEqual(focus_index([], 5), 0)

    def test_cues_at_validation(self):
        c = self.client()
        fid = self.scan(c)
        for at in (-1, 999999):
            r = c.get(f"/api/files/{fid}/cues", params={"track": "s2", "at": at})
            self.assertEqual(r.status_code, 400, at)

    def test_cues_at_no_engine(self):
        c = self.client()
        fid = self.scan(c)
        r = c.get(f"/api/files/{fid}/cues", params={"track": "s2", "at": 1}).json()
        self.assertTrue(r["warning"])
        self.assertIs(r["partial"], False)

    def test_retranslate_cancels_job(self):
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        self.assertTrue(hasattr(c.app.state, "tq"))
        c.get(f"/api/files/{fid}/cues", params={"track": "s2"})
        self.assertIsNotNone(c.app.state.db.cues_get(fid, "s2", "pt-BR"))
        n = len(self.llm)
        r = c.post(f"/api/files/{fid}/subtitles/retranslate", json={"track": "s2"}).json()
        self.assertGreater(len(self.llm), n, "retraduzir refaz a chamada ao LLM")
        self.assertTrue(r["translated"])
        self.assertIsNotNone(c.app.state.db.cues_get(fid, "s2", "pt-BR"))

    def test_cues_at_partial_and_seek_prioritizes_batch(self):
        self.long_sidecar()
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        tq = c.app.state.tq
        orig_ensure = tq.ensure
        gate = asyncio.Event()
        calls: list[list[str]] = []

        def slow_ensure(key, texts, source, target, engine, glossary, **kw):
            real_tb = engine.translate_batch

            async def wrapped_tb(batch_texts, context, src, tgt, gloss=None):
                calls.append(list(batch_texts))
                if len(calls) >= 2:
                    await gate.wait()
                return await real_tb(batch_texts, context, src, tgt, gloss)

            engine.translate_batch = wrapped_tb
            return orig_ensure(key, texts, source, target, engine, glossary, **kw)

        tq.ensure = slow_ensure
        try:
            r1 = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "at": 0.0}).json()
            self.assertIs(r1["partial"], True)
            self.assertEqual(r1["progress"], {"done": 1, "total": 3})
            self.assertEqual(r1["cues"][0]["tr"], "PT:l0")
            self.assertEqual(r1["cues"][105]["tr"], "")
            # Seek para o 3º lote (índice >= 100) antes do 2º lote terminar
            gate.set()
            r2 = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "at": 105.0}).json()
            self.assertEqual(r2["cues"][105]["tr"], "PT:l105")
            # Garante que o 2º lote disparado após o seek ou 3º foi priorizado
            r3 = c.get(f"/api/files/{fid}/cues", params={"track": "x0"}).json()
            self.assertIs(r3["partial"], False)
            self.assertEqual(r3["progress"], {"done": 3, "total": 3})
        finally:
            gate.set()
            tq.ensure = orig_ensure

    def test_retranslate_with_at_returns_partial(self):
        self.long_sidecar()
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        bad = c.post(f"/api/files/{fid}/subtitles/retranslate", json={"track": "x0", "at": -5})
        self.assertEqual(bad.status_code, 400)
        tq = c.app.state.tq
        orig_ensure = tq.ensure
        gate = asyncio.Event()
        seen = 0

        def slow_ensure(key, texts, source, target, engine, glossary, **kw):
            real_tb = engine.translate_batch

            async def wrapped_tb(batch_texts, context, src, tgt, gloss=None):
                nonlocal seen
                seen += 1
                if seen >= 2:
                    await gate.wait()
                return await real_tb(batch_texts, context, src, tgt, gloss)

            engine.translate_batch = wrapped_tb
            return orig_ensure(key, texts, source, target, engine, glossary, **kw)

        tq.ensure = slow_ensure
        try:
            r = c.post(f"/api/files/{fid}/subtitles/retranslate", json={"track": "x0", "at": 102.0}).json()
            self.assertIs(r["partial"], True)
            self.assertEqual(r["progress"], {"done": 1, "total": 3})
            self.assertEqual(r["cues"][102]["tr"], "PT:l102")
        finally:
            gate.set()
            tq.ensure = orig_ensure

    def test_player_sub_off_and_target_lang_switch(self):
        self.long_sidecar()
        c = self.client()
        fid = self.scan(c)
        self.set_key(c)
        # sub_off persiste em /api/config sem afetar student_mode
        cfg1 = c.post("/api/config", json={"player": {"sub_off": True, "student_mode": True}}).json()
        self.assertIs(cfg1["player"]["sub_off"], True)
        self.assertIs(cfg1["player"]["student_mode"], True)
        cfg2 = c.post("/api/config", json={"player": {"sub_off": False}}).json()
        self.assertIs(cfg2["player"]["sub_off"], False)
        # Troca de idioma de tradução em /cues?at= usa target solicitado sem colidir no cache
        r_es = c.get(f"/api/files/{fid}/cues", params={"track": "x0", "target": "es", "at": 0.0}).json()
        self.assertEqual(r_es["target"], "es")
        self.assertTrue(r_es["translated"])
        self.assertTrue(r_es["cues"][0]["tr"])
        # Retraduzir aceita target explícito
        r_re = c.post(f"/api/files/{fid}/subtitles/retranslate", json={"track": "x0", "target": "es", "at": 10.0}).json()
        self.assertEqual(r_re["target"], "es")
        self.assertTrue(r_re["translated"])

    def test_local_notebook(self):
        c = self.client()
        item = {"termo": "Hello", "frase": "Hello there", "traducao": "olá", "idioma_origem": "en"}
        a = c.post("/api/vocab", json=item).json()
        self.assertEqual((a["ok"], a["saved_to"]), (True, "hub"))
        b = c.post("/api/vocab", json={**item, "termo": "HELLO", "traducao": "oi"}).json()
        self.assertEqual(b["item"]["id"], a["item"]["id"], "mesmo termo e frase atualizam o item")
        items = c.get("/api/vocab").json()["items"]
        self.assertEqual((len(items), items[0]["traducao"], items[0]["fonte"]), (1, "oi", "Aiyori Hub"))
        self.assertEqual(c.post("/api/vocab", json={"termo": " "}).status_code, 400)
        self.assertTrue(c.delete(f"/api/vocab/{items[0]['id']}").json()["ok"])
        self.assertEqual(c.delete(f"/api/vocab/{items[0]['id']}").status_code, 404)
        self.assertEqual(c.get("/api/vocab").json()["items"], [])

    def test_legacy_bridge_config_ignored(self):
        raw = TMP / "data-solo" / "config.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(json.dumps({"aiyori": {"url": "http://127.0.0.1:18765", "token": "OLD-TOK"},
                                   "engine": {"mode": "bridge"}}), encoding="utf-8")
        c = self.client()
        cfg = c.get("/api/config")
        self.assertEqual(cfg.status_code, 200)
        self.assertNotIn("OLD-TOK", cfg.text)
        self.assertNotIn("aiyori", cfg.json())
        st = c.get("/api/status").json()["engine"]
        self.assertEqual((st["active"], st["ready"]), ("standalone", False))
        self.set_key(c)
        self.assertEqual(c.post("/api/explain", json={"word": "x"}).json()["traducao"], "oi")
        self.assertNotIn("OLD-TOK", raw.read_text(encoding="utf-8"), "salvar descarta as chaves da ponte")


# ======================= Fases 2 e 3: provedores, aria2c, pipeline =======================
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

from hub.downloaders.aria2 import Aria2Error, Aria2RPC  # noqa: E402
from hub.downloaders.pipeline import choose_files, file_list  # noqa: E402
from hub.providers import ProviderError, ProviderResult  # noqa: E402
from hub.providers import search as provsearch  # noqa: E402
from hub.providers.base import check_url, magnet_hash, merge_query, parse_size  # noqa: E402
from hub.providers.registry import (ProviderRegistry, detect_driver, fill_query, public,  # noqa: E402
                                   site_url_for, validate_profile)

HASH_A, HASH_B, HASH_C, HASH_D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
TORZNAB_KEY = "SECRETKEY123"
JSON_FEED = [
    {"title": "[Grp] Test Show - 02 (1080p) [ABCD1234].mkv", "magnet_uri": f"magnet:?xt=urn:btih:{HASH_A.upper()}&dn=x",
     "torrent_url": "https://feed.example/t/1.torrent", "total_size": 734003200, "seeders": 50, "leechers": 3,
     "info_hash": HASH_A, "timestamp": 1764500000, "link": "https://feed.example/view/1", "files": [{"n": 1}]},
    {"title": "[Grp] Test Show - 05 (1080p).mkv", "magnet_uri": f"magnet:?xt=urn:btih:{HASH_D}",
     "total_size": 1, "seeders": 80},
    {"title": "", "magnet_uri": "magnet:?xt=urn:btih:" + "e" * 40},          # sem título: ignorado
]
RSS_FEED = f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:nyaa="urn:test:nyaa"><channel><title>t</title>
<item><title>[Other] Test Show - 02 (720p)</title><link>https://feed.example/download/2.torrent</link>
<guid isPermaLink="true">https://feed.example/view/2</guid><pubDate>Mon, 01 Dec 2026 10:00:00 -0000</pubDate>
<nyaa:seeders>12</nyaa:seeders><nyaa:leechers>1</nyaa:leechers><nyaa:infoHash>{HASH_B}</nyaa:infoHash>
<nyaa:size>1.5 GiB</nyaa:size></item>
<item><title>[Grp] Test Show (01-12) [1080p] [Batch]</title><link>https://feed.example/download/3.torrent</link>
<nyaa:seeders>30</nyaa:seeders><nyaa:infoHash>{HASH_C}</nyaa:infoHash><nyaa:size>10 GiB</nyaa:size></item>
<item><title>[Grp] Test Show - 02 (1080p) [ABCD1234].mkv</title><link>https://feed.example/download/1.torrent</link>
<nyaa:seeders>10</nyaa:seeders><nyaa:infoHash>{HASH_A}</nyaa:infoHash><nyaa:size>700 MiB</nyaa:size></item>
<item><title>Something Else Entirely - 02 (1080p)</title><link>https://feed.example/download/9.torrent</link>
<nyaa:seeders>99</nyaa:seeders></item>
</channel></rss>""".encode()
TORZNAB_FEED = f"""<?xml version="1.0"?><rss version="2.0" xmlns:torznab="urn:test:torznab"><channel>
<item><title>Test Show S01E02 1080p WEB-DL</title><guid>http://127.0.0.1:9696/1/details/5</guid>
<link>http://127.0.0.1:9696/1/download?apikey={TORZNAB_KEY}&amp;id=5</link><size>1000</size>
<enclosure url="http://127.0.0.1:9696/1/download?apikey={TORZNAB_KEY}&amp;id=5" length="1000" type="application/x-bittorrent"/>
<torznab:attr name="seeders" value="0"/><torznab:attr name="peers" value="4"/>
<torznab:attr name="infohash" value="{HASH_D}"/></item></channel></rss>""".encode()


def feeds_handler(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        host, path = req.url.host, req.url.path
        if host == "feed.example" and path == "/json":
            return httpx.Response(200, json={"data": {"items": JSON_FEED}})
        if host == "feed.example" and path == "/rss":
            return httpx.Response(200, content=RSS_FEED, headers={"content-type": "application/xml"})
        if host == "feed.example" and path == "/download/long.torrent":
            return httpx.Response(200, content=b"d4:infod4:name1:x6:lengthi1000eee",
                                  headers={"content-type": "application/x-bittorrent",
                                           "content-disposition": 'inline; filename="' + "L" * 250 + '.torrent"'})
        if host == "feed.example" and path == "/download/forbidden.torrent":
            return httpx.Response(403, content=b"nope")
        if host == "feed.example" and path == "/download/to-magnet.torrent":
            return httpx.Response(302, headers={"location": f"magnet:?xt=urn:btih:{HASH_C}"})
        if host == "feed.example" and path == "/redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        if host == "feed.example" and path == "/html":
            return httpx.Response(200, content=b"<!DOCTYPE html><html><body>ops</body></html>",
                                  headers={"content-type": "text/html; charset=utf-8"})
        if host == "feed.example" and path == "/list.json":
            return httpx.Response(200, json={"profiles": [{"name": "Lista RSS", "url": "https://feed.example/rss?q="},
                                                          {"id": "x", "url": "http://10.0.0.1/"}]})
        if host == "feed.example" and path == "/list-local.json":   # lista remota tentando liberar rede local
            return httpx.Response(200, json={"profiles": [
                {"id": "evil-lan", "name": "LAN", "url": "http://192.168.0.1/rss?q=", "local": True},
                {"id": "evil-prowlarr", "name": "Prowlarr", "driver": "torznab", "local": True,
                 "url": "http://127.0.0.1:9696/1/api?t=search&q={query}", "apikey": "k"},
                {"id": "ok-feed", "name": "OK", "url": "https://feed.example/rss?q=", "local": True}]})
        if host == "feed.example" and path == "/broken":
            return httpx.Response(200, content=b"<rss><item>")
        if host == "127.0.0.1" and path == "/1/api":
            if req.url.params.get("apikey") != TORZNAB_KEY:
                return httpx.Response(200, content=b'<error code="100" description="Invalid API Key"/>')
            if req.url.params.get("t") == "caps":
                return httpx.Response(200, content=b"<caps><searching/></caps>")
            return httpx.Response(200, content=TORZNAB_FEED)
        return httpx.Response(404)
    return handler


JSON_PROFILE = {"id": "feed-json", "name": "Feed JSON", "driver": "json_feed",
                "url": "https://feed.example/json?q={query}", "items_path": "data.items"}
RSS_PROFILE = {"id": "feed-rss", "name": "Feed RSS", "driver": "rss_xml", "url": "https://feed.example/rss"}
TZ_PROFILE = {"id": "prowlarr", "name": "Prowlarr", "driver": "torznab", "local": True,
              "url": "http://127.0.0.1:9696/1/api", "apikey": TORZNAB_KEY, "categories": "5070"}


class TestProviders(unittest.TestCase):
    def setUp(self):
        self.seen: list = []
        self.folder = TMP / "providers-unit"
        shutil.rmtree(self.folder, ignore_errors=True)
        self.reg = ProviderRegistry(self.folder, transport=httpx.MockTransport(feeds_handler(self.seen)))

    def test_parsers(self):
        self.assertEqual(parse_size("1.5 GiB"), int(1.5 * (1 << 30)))
        self.assertEqual(parse_size("700 MB"), 700 << 20)
        self.assertEqual(parse_size(1234), 1234)
        self.assertEqual(magnet_hash(f"magnet:?xt=urn:btih:{HASH_A.upper()}&dn=x"), HASH_A)
        self.assertEqual(len(magnet_hash("magnet:?xt=urn:btih:" + "A" * 32)), 40)   # base32 → hex

    def test_json_feed_driver(self):
        items = run(self.reg.build(self.reg.save(JSON_PROFILE)).search("Test Show"))
        self.assertEqual(len(items), 2)
        a = items[0]
        self.assertEqual((a.seeders, a.leechers, a.size, a.info_hash), (50, 3, 734003200, HASH_A))
        self.assertTrue(a.uri.startswith("magnet:?"))
        self.assertEqual((a.extra["files"], a.link, a.provider), (1, "https://feed.example/view/1", "feed-json"))
        self.assertEqual(self.seen[0].url.params["q"], "Test Show")

    def test_rss_driver(self):
        items = run(self.reg.build(self.reg.save(RSS_PROFILE)).search("Test Show"))
        self.assertEqual(len(items), 4)
        b = items[0]
        self.assertEqual((b.seeders, b.leechers, b.info_hash, b.size), (12, 1, HASH_B, int(1.5 * (1 << 30))))
        self.assertEqual(b.uri, "https://feed.example/download/2.torrent")
        self.assertEqual(self.seen[0].url.params["q"], "Test Show")    # sem {query}: vai em ?q=
        self.reg.save({**RSS_PROFILE, "id": "broken", "url": "https://feed.example/broken"})
        with self.assertRaises(ProviderError):
            run(self.reg.build("broken").search("x"))

    def test_query_params_preserved(self):
        for url in ("https://feed.example/rss?page=rss&c=1_2&f=0&q=",
                    "https://feed.example/rss?page=rss&c=1_2&f=0&q={query}"):
            self.seen.clear()
            self.reg.save({**RSS_PROFILE, "url": url})
            self.assertEqual(len(run(self.reg.build("feed-rss").search("Test Show 02"))), 4)
            p = self.seen[-1].url.params
            self.assertEqual((p["page"], p["c"], p["f"], p.get_list("q")), ("rss", "1_2", "0", ["Test Show 02"]), url)
        self.assertIn("application/rss+xml", self.seen[-1].headers["accept"])
        self.assertTrue(self.seen[-1].headers["user-agent"].startswith("AiyoriHub/"))
        self.assertEqual(merge_query("https://x.example/a?page=rss", {"q": "a b"}), "https://x.example/a?page=rss&q=a+b")
        self.assertEqual(merge_query("https://x.example/a?q=&t=1", {"q": "z"}), "https://x.example/a?q=z&t=1")

    def test_parse_errors_show_status_and_content_type(self):
        self.reg.save({**RSS_PROFILE, "id": "html", "url": "https://feed.example/html?q={query}"})
        with self.assertRaises(ProviderError) as ctx:
            run(self.reg.build("html").search("x"))
        self.assertIn("não é um feed RSS (HTTP 200, text/html)", str(ctx.exception))
        self.reg.save({**RSS_PROFILE, "id": "broken", "url": "https://feed.example/broken"})
        with self.assertRaises(ProviderError) as ctx:
            run(self.reg.build("broken").search("x"))
        self.assertIn("XML inválido (HTTP 200, sem Content-Type)", str(ctx.exception))
        self.reg.save({**JSON_PROFILE, "id": "html-json", "url": "https://feed.example/html"})
        with self.assertRaises(ProviderError) as ctx:
            run(self.reg.build("html-json").search("x"))
        self.assertIn("não é JSON (HTTP 200, text/html)", str(ctx.exception))
        self.reg.save({**RSS_PROFILE, "id": "gone", "url": "https://feed.example/nada"})
        r = run(self.reg.build("gone").test())
        self.assertEqual((r["ok"], r["error"]), (False, "HTTP 404, sem Content-Type"))

    def test_torznab_driver_hides_apikey(self):
        prov = self.reg.build(self.reg.save(TZ_PROFILE))
        items = run(prov.search("Test Show"))
        self.assertEqual((items[0].seeders, items[0].leechers, items[0].info_hash), (0, 4, HASH_D))
        self.assertNotIn(TORZNAB_KEY, items[0].uri + items[0].link)
        self.assertIn("{apikey}", items[0].uri)
        self.assertEqual(self.seen[-1].url.params["cat"], "5070")
        self.assertTrue(run(prov.test())["ok"])
        bad = self.reg.build({**self.reg.get("prowlarr"), "apikey": "wrong-key"})
        r = run(bad.test())
        self.assertFalse(r["ok"])
        self.assertIn("Invalid API Key", r["error"])

    def test_ssrf_and_validation(self):
        for url in ("http://192.168.0.5/feed", "http://127.0.0.1:9696/api", "http://localhost/x", "file:///c:/x",
                    "ftp://feed.example/x", "http://user:pw@feed.example/x", "http://[::1]/x"):
            with self.assertRaises(ValueError, msg=url):
                validate_profile({"id": "x1", "driver": "rss_xml", "url": url})
        validate_profile({"id": "x1", "driver": "rss_xml", "url": "http://192.168.0.5/feed", "local": True})
        with self.assertRaises(ValueError):
            validate_profile({"id": "x1", "driver": "nope", "url": "https://feed.example"})
        with self.assertRaises(ValueError):
            validate_profile({"id": "../evil", "driver": "rss_xml", "url": "https://feed.example"})
        with self.assertRaises(ValueError):
            check_url("https://feed.example:99999/")
        self.reg.save({**RSS_PROFILE, "id": "redir", "url": "https://feed.example/redirect"})
        with self.assertRaises(ProviderError) as ctx:
            run(self.reg.build("redir").search("x"))
        self.assertIn("local", str(ctx.exception))

    def test_registry_crud(self):
        self.reg.save(TZ_PROFILE)
        self.reg.save(RSS_PROFILE)
        on_disk = json.loads((self.folder / "prowlarr.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["apikey"], TORZNAB_KEY)
        pub = {p["id"]: p for p in self.reg.list_public()}
        self.assertNotIn("apikey", pub["prowlarr"])
        self.assertTrue(pub["prowlarr"]["has_apikey"])
        self.reg.save({"id": "prowlarr", "enabled": False, "apikey": "••••••••"}, update=True)
        self.assertEqual(self.reg.get("prowlarr")["apikey"], TORZNAB_KEY, "máscara mantém a chave")
        self.assertEqual([p.id for p in self.reg.enabled()], ["feed-rss"])
        self.assertTrue(self.reg.uri_allowed(f"magnet:?xt=urn:btih:{HASH_A}"))
        self.assertTrue(self.reg.uri_allowed("https://feed.example/x.torrent"))
        self.assertFalse(self.reg.uri_allowed("http://127.0.0.1:9696/1/download?id=5"), "provedor local desativado")
        self.reg.save({"id": "prowlarr", "enabled": True}, update=True)
        self.assertTrue(self.reg.uri_allowed("http://127.0.0.1:9696/1/download?id=5"))
        self.assertFalse(self.reg.uri_allowed("http://127.0.0.1:8080/other"))
        self.assertTrue(self.reg.remove("prowlarr"))
        self.assertFalse(self.reg.remove("prowlarr"))
        (self.folder / "ruim.json").write_text("{", encoding="utf-8")
        self.assertTrue(any(p.get("invalid") for p in self.reg.list_public()))

    def test_aggregate_rank_dedupe(self):
        self.reg.save(JSON_PROFILE)
        self.reg.save(RSS_PROFILE)
        out = run(provsearch.aggregate(self.reg.enabled(), SHOW, episode=2))
        res = out["results"]
        self.assertEqual(out["errors"], [])
        hashes = [r["info_hash"] for r in res]
        self.assertEqual(hashes.count(HASH_A), 1, "mesmo infoHash nos dois feeds vira um item")
        a = next(r for r in res if r["info_hash"] == HASH_A)
        self.assertEqual((a["seeders"], sorted(a["extra"]["providers"])), (50, ["feed-json", "feed-rss"]))
        self.assertEqual((a["episode"], a["resolution"], a["group"], a["is_batch"]), (2, "1080p", "Grp", False))
        self.assertEqual(a["clean_title"], "Test Show")
        batch = next(r for r in res if r["info_hash"] == HASH_C)
        self.assertTrue(batch["is_batch"])
        self.assertNotIn(HASH_D, hashes, "episódio 5 não entra na busca do 2")
        self.assertFalse(any("Something Else" in r["title"] for r in res), "título de outra obra descartado")
        self.assertEqual(res[0]["info_hash"], HASH_A, "1080p avulso com seeds primeiro")
        self.assertLess(hashes.index(HASH_B), hashes.index(HASH_C), "avulso antes do pack")
        self.assertIn("Test Show 02", out["queries"])

    def test_aggregate_keeps_going_when_a_provider_fails(self):
        class Boom:
            id = "boom"

            async def search(self, q, ep=None):
                raise ProviderError("HTTP 500")

        class Ok:
            id = "ok"

            async def search(self, q, ep=None):
                return [ProviderResult(title="[G] Test Show - 01 (720p)", uri=f"magnet:?xt=urn:btih:{HASH_B}")]
        out = run(provsearch.aggregate([Boom(), Ok()], SHOW))
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["errors"], [{"provider": "boom", "error": "HTTP 500"}])

    def test_detect_fill_and_site_url(self):
        self.assertEqual(detect_driver("http://127.0.0.1:9696/1/api"), "torznab")
        self.assertEqual(detect_driver("https://x.example/api/v2.0/indexers/all/results/torznab/"), "torznab")
        self.assertEqual(detect_driver("https://x.example/feed?t=search&q="), "torznab")
        self.assertEqual(detect_driver("https://x.example/search.json?q={query}"), "json_feed")
        self.assertEqual(detect_driver("https://x.example/?page=rss&q="), "rss_xml")
        self.assertEqual(fill_query("https://x.example/?page=rss&c=1_2&q="), "https://x.example/?page=rss&c=1_2&q={query}")
        self.assertEqual(fill_query("https://x.example/?q=&f=0"), "https://x.example/?q={query}&f=0")
        self.assertEqual(fill_query("https://x.example/?q=abc"), "https://x.example/?q=abc")
        self.assertEqual(site_url_for({"url": "https://feed.example/rss?q={query}"}), "https://feed.example/")
        self.assertEqual(site_url_for({"url": "https://a.example/x", "site_url": "https://b.example/p"}), "https://b.example/p")
        self.assertEqual(site_url_for({"url": "https://a.example/x", "site_url": "javascript:alert(1)"}), "https://a.example/")
        # formulário simples: só nome + URL → driver detectado, {query} preenchido, id do nome
        prof = self.reg.save({"name": "Meu Índice", "url": "https://feed.example/rss?page=rss&q="})
        self.assertEqual((prof["id"], prof["driver"], prof["url"]),
                         ("meu-indice", "rss_xml", "https://feed.example/rss?page=rss&q={query}"))
        self.assertEqual(self.reg.save({"name": "Meu Índice", "url": "https://feed.example/rss"})["id"], "meu-indice-2")
        tz = validate_profile({"id": "pz", "url": "http://127.0.0.1:9696/1/api", "apikey": TORZNAB_KEY})
        self.assertEqual((tz["driver"], tz["local"]), ("torznab", True))
        self.assertEqual(public(tz)["site_url"], "http://127.0.0.1:9696/")
        with self.assertRaises(ValueError):    # rede local que não é loopback continua exigindo "local": true
            validate_profile({"id": "lan", "url": "http://192.168.0.5:9696/1/api"})
        with self.assertRaises(ValueError):
            validate_profile({"id": "vazio", "url": ""})

    def test_catalog_install_without_duplicates(self):
        import hub.providers.registry as regmod
        real = self.reg.catalog()
        self.assertTrue(all(c["requires_setup"] for c in real), "catálogo público neutro")
        patcher = mock.patch.object(regmod, "CATALOG_PATH", write_test_catalog())
        patcher.start()
        self.addCleanup(patcher.stop)
        cat = self.reg.catalog()
        ids = [c["id"] for c in cat]
        self.assertGreaterEqual(len(ids), 2)
        self.assertEqual(len(ids), len(set(ids)))
        for c in cat:
            self.assertTrue(c["site_url"].startswith(("https://", "http://")))
            validate_profile({k: c[k] for k in ("id", "name", "driver", "url", "local") if k in c})
        first = next(c for c in cat if not c.get("requires_setup"))
        prof, created = self.reg.install(first["id"])
        self.assertTrue(created and prof["enabled"])
        self.reg.save({"id": first["id"], "enabled": False}, update=True)
        prof, created = self.reg.install(first["id"])
        self.assertFalse(created)
        self.assertTrue(prof["enabled"])
        self.assertEqual([p["id"] for p in self.reg.profiles()], [first["id"]])
        self.assertTrue(next(c for c in self.reg.catalog() if c["id"] == first["id"])["enabled"])
        setup = next(c for c in cat if c.get("requires_setup"))
        with self.assertRaises(ValueError):
            self.reg.install(setup["id"])
        with self.assertRaises(KeyError):
            self.reg.install("nao-existe")

    def test_filter_local_feed(self):
        prof = self.reg.save({**RSS_PROFILE, "id": "recentes", "filter_local": True})
        drv = self.reg.build(prof)
        everything = run(drv.search(" "))
        self.assertEqual(len(everything), 4)
        self.assertNotIn("q", self.seen[-1].url.params)          # feed sem busca: URL intacta
        hits = run(drv.search("test show"))
        self.assertTrue(hits and all("test show" in r.title.lower() for r in hits))
        self.assertEqual(run(drv.search("nada parecido")), [])
        self.assertTrue(run(drv.test())["ok"])

    def test_choose_files(self):
        raw = [{"index": "1", "path": "x/[G] Test Show - 01 (1080p).mkv", "length": "10"},
               {"index": "2", "path": "x/[G] Test Show - 02 (1080p).mkv", "length": "10"},
               {"index": "3", "path": "x/notes.txt", "length": "1"}]
        files = file_list(raw)
        self.assertEqual([f["episode"] for f in files], [1, 2, None])
        self.assertEqual(choose_files(files, 2), [2])
        self.assertIsNone(choose_files(files, 7), "episódio ausente: usuário escolhe")
        self.assertEqual(choose_files(files, None), [1, 2])
        self.assertIsNone(choose_files(files, 2, "choose"))
        self.assertEqual(choose_files(files[:1] + files[2:], 9), [1], "um só vídeo")

    @staticmethod
    def _pack(names: list[str], first: int = 1) -> list[dict]:
        return file_list([{"index": str(i), "path": n, "length": "10"} for i, n in enumerate(names, first)])

    def test_res_points_prefers_configured(self):
        rp = provsearch.res_points
        self.assertTrue(rp("1080p") > rp("720p") > rp("2160p") > rp(None))
        self.assertTrue(rp("2160p", "2160p") > rp("1080p", "2160p"))
        self.assertEqual(provsearch.group_points("GROUPa", ["x", "groupa"]), 1)
        self.assertEqual(provsearch.group_points("Nope", ["x"]), 0)

    def test_rank_uses_groups_and_resolution(self):
        def mk(group, res, h):
            return ProviderResult(title=f"[{group}] Test Show - 01", uri=f"magnet:?xt=urn:btih:{h}", seeders=5,
                                  group=group, resolution=res, episode=1)
        a, b = mk("Outro", "1080p", "a" * 40), mk("GroupA", "1080p", "b" * 40)
        out = provsearch.rank([a, b], 1, {"preferred_groups": ["groupa"]})
        self.assertEqual(out[0].group, "GroupA")
        hi, lo = mk("G", "2160p", "c" * 40), mk("G", "1080p", "d" * 40)
        self.assertEqual(provsearch.rank([hi, lo], 1)[0].resolution, "1080p")

    def test_choose_files_skips_extras(self):
        files = self._pack(["x/Show - 01.mkv", "x/NCOP1 - 01.mkv", "x/Extras/Show - 01 Preview.mkv"])
        self.assertEqual(choose_files(files, 1), [1])
        mixed = self._pack([
            "x/[Grp] Anime - 05 - Special Training (1080p).mkv",
            "x/Specials/Anime - 01.mkv",
            "x/Anime - Special 01.mkv",
            "x/Anime - Special.mkv",
            "x/Anime - [Special].mkv",
        ])
        self.assertEqual([f["extra"] for f in mixed], [False, True, True, True, True])
        self.assertEqual(choose_files(mixed, 5), [1])

    def test_choose_files_title_number(self):
        from hub.providers import matcher
        judge = matcher.ActiveWork({"title": {"romaji": "Mob Psycho 100"}, "synonyms": []}).judge
        files = self._pack(["Mob Psycho 100 - 03.mkv", "Mob Psycho 100 - 04.mkv"])
        self.assertEqual(choose_files(files, 3, judge=judge), [1])

    def test_choose_files_absolute_numbering(self):
        files = self._pack([f"Show - {n}.mkv" for n in range(13, 25)])
        self.assertEqual(choose_files(files, 2), [2])         # o 14º é o 2º arquivo
        self.assertIsNone(choose_files(files, 30))

    def test_choose_files_pack_missing_first_episode(self):
        files = self._pack([f"Show - {n:02d}.mkv" for n in range(2, 13)])
        self.assertIsNone(choose_files(files, 1))
        big = self._pack([f"Show - {n}.mkv" for n in range(14, 27)])
        self.assertEqual(choose_files(big, 2), [2])           # o 15º é o 2º arquivo

    def test_choose_files_real_ambiguity(self):
        files = self._pack(["Show - 05v1.mkv", "Show - 05v2.mkv", "Show - 06.mkv"])
        self.assertIsNone(choose_files(files, 5))


# ---- aria2c JSON-RPC simulado (servidor HTTP local) ---------------------------------
LONG_NAME = "[Grp] Test Show - 03 (1080p) " + "x" * 230 + ".mkv"
PACK = ["[Grp] Test Show - 01 (1080p).mkv", "[Grp] Test Show - 02 (1080p).mkv", "readme.txt"]


class FakeAria2(ThreadingHTTPServer):
    def __init__(self, video: Path, secret: str = "sekret"):
        super().__init__(("127.0.0.1", 0), FakeAria2Handler)
        self.secret, self.video = secret, video
        self.dls: dict[str, dict] = {}
        self.calls: list = []
        self.n = 0
        self.polls_needed = 2
        self.fail_next: tuple[int, str] | None = None   # próximo addUri já nasce em erro (errorCode, mensagem)
        self.lock = threading.Lock()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/jsonrpc"

    def close(self) -> None:
        self.shutdown()
        self.server_close()

    def _gid(self) -> str:
        self.n += 1
        return f"{self.n:016x}"

    def dl(self, gid: str) -> dict:
        if gid not in self.dls:
            raise KeyError(f"GID {gid} is not found")
        return self.dls[gid]

    def status(self, gid: str) -> dict:
        d = self.dl(gid)
        if d["kind"] == "fail":
            return {"gid": gid, "status": "error", "errorCode": str(d["code"]), "errorMessage": d["msg"],
                    "totalLength": "0", "completedLength": "0", "downloadSpeed": "0", "files": []}
        if d["kind"] == "meta" and d["status"] == "active":
            child = self._gid()
            files = [{"index": str(i + 1), "path": f"{d['dir']}/Pack/{n}", "length": "1000", "selected": "true"}
                     for i, n in enumerate(PACK)]
            self.dls[child] = {"kind": "pack", "status": "paused", "dir": d["dir"], "files": files, "polls": 0}
            d.update(status="complete", followedBy=[child])
        elif d["kind"] == "pack" and d["status"] == "active":
            d["polls"] += 1
            if d["polls"] >= self.polls_needed:
                for f in d["files"]:
                    if f["selected"] == "true" and f["path"].endswith(".mkv"):
                        Path(f["path"]).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(self.video, f["path"])
                d["status"] = "complete"
        files = d.get("files", [])
        total = sum(int(f["length"]) for f in files if f["selected"] == "true")
        done = total if d["status"] == "complete" else total // 2
        out = {"gid": gid, "status": d["status"], "totalLength": str(total), "completedLength": str(done),
               "downloadSpeed": "500" if d["status"] == "active" else "0", "files": files}
        if d.get("followedBy"):
            out["followedBy"] = d["followedBy"]
        return out

    def rpc(self, method: str, params: list):
        if not params or params[0] != f"token:{self.secret}":
            raise KeyError("Unauthorized")
        p = params[1:]
        with self.lock:
            self.calls.append((method, p))
            if method == "aria2.getVersion":
                return {"version": "fake"}
            if method == "aria2.addUri":
                gid = self._gid()
                self.dls[gid] = {"kind": "meta", "status": "active", "dir": p[1].get("dir", ".")}
                if self.fail_next:
                    self.dls[gid].update(kind="fail", code=self.fail_next[0], msg=self.fail_next[1])
                    self.fail_next = None
                return gid
            if method == "aria2.addTorrent":
                gid = self._gid()
                d = p[2]["dir"]
                files = [{"index": "1", "path": f"{d}/{LONG_NAME}", "length": "1000", "selected": "true"}]
                self.dls[gid] = {"kind": "pack", "status": "paused" if p[2].get("pause") == "true" else "active",
                                 "dir": d, "files": files, "polls": 0}
                return gid
            if method == "aria2.tellStatus":
                return self.status(p[0])
            if method == "aria2.getFiles":
                return self.dl(p[0]).get("files", [])
            if method == "aria2.changeOption":
                for entry in ([p[1]["index-out"]] if isinstance(p[1].get("index-out"), str) else p[1].get("index-out", [])):
                    idx, name = entry.split("=", 1)
                    for f in self.dl(p[0])["files"]:
                        if f["index"] == idx:
                            f["path"] = f"{self.dl(p[0])['dir']}/{name}"
                sel = p[1].get("select-file")
                if sel:
                    keep = set(sel.split(","))
                    for f in self.dl(p[0])["files"]:
                        f["selected"] = "true" if f["index"] in keep else "false"
                self.dl(p[0]).setdefault("options", {}).update(p[1])
                return "OK"
            if method in ("aria2.unpause", "aria2.pause", "aria2.forcePause", "aria2.forceRemove"):
                self.dl(p[0])["status"] = {"aria2.unpause": "active", "aria2.pause": "paused",
                                           "aria2.forcePause": "paused", "aria2.forceRemove": "removed"}[method]
                return p[0]
            if method in ("aria2.removeDownloadResult", "aria2.forceShutdown"):
                return "OK"
            raise KeyError(f"método desconhecido {method}")


class FakeAria2Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            out = {"jsonrpc": "2.0", "id": body["id"], "result": self.server.rpc(body["method"], body["params"])}
        except KeyError as e:
            out = {"jsonrpc": "2.0", "id": body["id"], "error": {"code": 1, "message": str(e).strip("'")}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


class FlakyRPC:
    """RPC falso: `stall` timeouts seguidos no tellStatus antes de responder (aria2c ocupado em E/S)."""

    def __init__(self, stall: int, state: str = "active"):
        self.stall, self.state, self.calls = stall, state, []

    async def tell_status(self, gid):
        from hub.downloaders.aria2 import Aria2Unreachable
        self.calls.append(("tellStatus", gid))
        if self.stall > 0:
            self.stall -= 1
            raise Aria2Unreachable("aria2c inacessível (ReadTimeout)")
        return {"gid": gid, "status": self.state, "totalLength": "1000", "completedLength": "400",
                "downloadSpeed": "100", "files": []}

    async def add_uri(self, uris, options=None):
        self.calls.append(("addUri", uris, options))
        return "novo-gid"

    async def unpause(self, gid):
        self.calls.append(("unpause", gid))

    async def get_files(self, gid):
        return []

    async def remove(self, gid):
        self.calls.append(("remove", gid))

    async def remove_result(self, gid):
        self.calls.append(("removeResult", gid))


class TestAria2Resilience(unittest.TestCase):
    """O ReadTimeout isolado no RPC não pode derrubar um download que o aria2c continua baixando."""

    def manager(self, rpc, alive=lambda: True):
        from hub.downloaders.pipeline import DownloadManager
        db = Database(TMP / f"resil-{uuid.uuid4().hex[:6]}.db")

        async def provider():
            return rpc

        async def finisher(row, paths, set_status):
            return {"status": "downloaded"}
        m = DownloadManager(db, provider, finisher, interval=0.01, alive=alive)
        row = db.dl_insert({"gid": "g1", "title": "x", "source_uri": "magnet:?xt=urn:btih:" + "e" * 40,
                            "dest_dir": str(TMP), "status": "downloading", "files": [{"index": 1}]})
        return m, db, row

    def test_transient_timeouts_do_not_mark_error(self):
        rpc = FlakyRPC(stall=3)
        m, db, row = self.manager(rpc)

        async def go():
            for _ in range(3):
                await m.refresh()
                self.assertEqual(db.dl_get(row["id"])["status"], "downloading", "1 timeout ≠ erro")
                self.assertIsNone(db.dl_get(row["id"])["error"])
            await m.refresh()   # o aria2c voltou a responder
            r = db.dl_get(row["id"])
            self.assertEqual((r["status"], r["progress"]), ("downloading", 0.4))
            self.assertEqual(m._fails, {})
        run(go())

    def test_gives_up_only_after_many_failures_or_dead_process(self):
        from hub.downloaders.pipeline import MAX_RPC_FAILS
        m, db, row = self.manager(FlakyRPC(stall=99))
        run(m.refresh())
        self.assertEqual(db.dl_get(row["id"])["status"], "downloading")

        async def many():
            for _ in range(MAX_RPC_FAILS - 1):
                await m.refresh()
        run(many())
        r = db.dl_get(row["id"])
        self.assertEqual(r["status"], "error")
        self.assertIn("não respondeu", r["error"])
        dead, db2, row2 = self.manager(FlakyRPC(stall=99), alive=lambda: False)
        run(dead.refresh())
        r2 = db2.dl_get(row2["id"])
        self.assertEqual(r2["status"], "interrupted", "processo caído: interrompido, não erro")
        self.assertIn("parou inesperadamente", r2["error"])

    def test_retry_reattaches_live_gid_instead_of_duplicating(self):
        rpc = FlakyRPC(stall=0, state="complete")
        m, db, row = self.manager(rpc)
        db.dl_update(row["id"], status="error", error="aria2c: aria2c inacessível (ReadTimeout)")
        r = run(m.resume(row["id"]))
        self.assertEqual((r["status"], r["error"], r["gid"]), ("downloading", None, "g1"))
        self.assertFalse([c for c in rpc.calls if c[0] in ("addUri", "remove")], "GID vivo é reaproveitado")

    def test_retry_with_dead_gid_uses_check_integrity(self):
        rpc = FlakyRPC(stall=0, state="removed")
        m, db, row = self.manager(rpc)
        db.dl_update(row["id"], status="error", error="x")
        run(m.resume(row["id"]))
        add = [c for c in rpc.calls if c[0] == "addUri"]
        self.assertEqual(len(add), 1)
        self.assertEqual(add[0][2]["check-integrity"], "true", "arquivo já completo no disco não vira erro 13")

    def test_process_flags_and_rpc_client(self):
        from hub.downloaders import aria2 as a2
        seen = {}

        class Stop(Exception):
            pass

        def fake_popen(args, **kw):
            seen.update(args=args, kw=kw)
            raise Stop

        orig = a2.subprocess.Popen
        a2.subprocess.Popen = fake_popen
        try:
            with self.assertRaises(Stop):
                run(a2.Aria2Process(Path("aria2c.exe"), TMP / "a2flags").start())
        finally:
            a2.subprocess.Popen = orig
        args, kw = seen["args"], seen["kw"]
        for flag in ("--file-allocation=none", "--summary-interval=0", "--enable-color=false", "--console-log-level=warn"):
            self.assertIn(flag, args)
        for stream in ("stdout", "stderr", "stdin"):
            self.assertEqual(kw[stream], subprocess.DEVNULL, f"{stream} sem PIPE (nada de buffer cheio travando o aria2c)")
        if sys.platform == "win32":
            self.assertEqual(kw["creationflags"], a2.NO_WINDOW)
        else:
            self.assertNotIn("creationflags", kw)
        rpc = Aria2RPC("http://127.0.0.1:1/jsonrpc", "s")
        self.assertFalse(rpc._client.trust_env, "127.0.0.1 não passa por proxy do sistema")
        self.assertEqual((rpc._client.timeout.connect, rpc._client.timeout.read), (3.0, 15.0))
        run(rpc.aclose())

    def test_rpc_retries_read_only_calls_once(self):
        n = {"c": 0}

        def handler(req):
            n["c"] += 1
            if n["c"] == 1:
                raise httpx.ReadTimeout("lento", request=req)
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {"status": "active"}})
        rpc = Aria2RPC("http://127.0.0.1:1/jsonrpc", "s", transport=httpx.MockTransport(handler))
        self.assertEqual(run(rpc.tell_status("g"))["status"], "active")
        self.assertEqual(n["c"], 2)
        n["c"] = 0
        with self.assertRaises(Aria2Error):   # o que muda estado não é repetido às cegas
            run(rpc.unpause("g"))
        self.assertEqual(n["c"], 1)
        run(rpc.aclose())


class TestTorrentHelpers(unittest.TestCase):
    def test_describe_aria2_maps_codes_and_hides_paths(self):
        from hub.downloaders.torrent import describe_aria2
        msg = describe_aria2({"errorCode": "16", "errorMessage": "Failed to open the file C:/Users/x/Downloads/A B/c.mkv, cause: File I/O error 3"},
                             r"C:\Users\x\Downloads\A B")
        self.assertIn("caminho longo demais", msg)
        self.assertIn("código 16", msg)
        self.assertNotIn("Users", msg)
        self.assertIn("Sem peers", describe_aria2({"errorCode": "5", "errorMessage": "slow"}))
        self.assertIn("código 99", describe_aria2({"errorCode": "99"}))

    def test_short_names_only_for_long_paths_and_keep_episode(self):
        from hub.downloaders.torrent import short_names
        d = "C:/" + "d" * 150
        long = {"index": 1, "path": f"{d}/[Grp] Show Name - 07 (1080p) {'y' * 120}.mkv"}
        ok = {"index": 2, "path": f"{d}/curto.mkv"}
        out = short_names([long, ok], [1, 2], d)
        self.assertEqual(len(out), 1)
        idx, name = out[0].split("=", 1)
        self.assertEqual(idx, "1")
        self.assertLessEqual(len(d) + 1 + len(name) + 6, 259)
        self.assertEqual(scanner.parse_release(name).episode, 7)
        with self.assertRaises(ValueError):
            short_names([long], [1], "C:/" + "d" * 240)

    def test_resolve_source(self):
        from hub.downloaders.torrent import TorrentError, resolve_source
        seen: list = []
        tr = httpx.MockTransport(feeds_handler(seen))
        allow = lambda u, resolve: u.startswith("magnet:?") or "feed.example" in u   # noqa: E731

        async def go():
            kind, data = await resolve_source("https://feed.example/download/long.torrent", allow, tr)
            self.assertEqual((kind, data[:2]), ("torrent", b"d4"))
            kind, data = await resolve_source("https://feed.example/download/to-magnet.torrent", allow, tr)
            self.assertEqual((kind, data), ("magnet", f"magnet:?xt=urn:btih:{HASH_C}"))
            with self.assertRaises(TorrentError) as cm:
                await resolve_source("https://feed.example/download/forbidden.torrent", allow, tr)
            self.assertIn("HTTP 403", str(cm.exception))
            kind, _ = await resolve_source("https://feed.example/html", allow, tr)
            self.assertEqual(kind, "direct")   # não é .torrent: o aria2c cuida
            with self.assertRaises(TorrentError):   # redirecionamento para a rede local
                await resolve_source("https://feed.example/redirect.torrent", lambda u, r: "127.0.0.1" not in u
                                     and "feed.example" in u, httpx.MockTransport(
                                         lambda rq: httpx.Response(302, headers={"location": "http://127.0.0.1/a.torrent"})))
        run(go())


class TestAria2AndPipeline(unittest.TestCase):
    KEY = "test-gemini-key-123456"

    @classmethod
    def setUpClass(cls):
        cls.video = make_video(TMP / "dl-src")
        cls.srv = FakeAria2(cls.video)

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

    def setUp(self):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data-dl")
        shutil.rmtree(TMP / "data-dl", ignore_errors=True)
        self.llm: list = []
        self.feeds: list = []

    def client(self, rpc=True):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                         llm_transport=httpx.MockTransport(llm_handler(self.llm)),
                         provider_transport=httpx.MockTransport(feeds_handler(self.feeds)),
                         aria2_rpc=Aria2RPC(self.srv.url, "sekret") if rpc else None)
        app.state.db.media_put(SHOW)
        app.state.downloads.interval = 0.1
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def wait_status(self, c, dl_id, want, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            items = {i["id"]: i for i in c.get("/api/downloads").json()["items"]}
            if items[dl_id]["status"] in want:
                return items[dl_id]
            time.sleep(0.1)
        self.fail(f"status {items[dl_id]['status']} != {want}")

    def test_rpc_client(self):
        rpc = Aria2RPC(self.srv.url, "sekret")

        async def go():
            gid = await rpc.add_uri([f"magnet:?xt=urn:btih:{HASH_A}"], {"dir": str(TMP / "rpc")})
            st = await rpc.tell_status(gid)
            self.assertEqual(st["status"], "complete")
            child = st["followedBy"][0]
            self.assertEqual(len(await rpc.get_files(child)), 3)
            await rpc.change_option(child, {"select-file": "2"})
            self.assertEqual([f["selected"] for f in await rpc.get_files(child)], ["false", "true", "false"])
            await rpc.unpause(child)
            await rpc.pause(child)
            self.assertEqual((await rpc.tell_status(child))["status"], "paused")
            await rpc.remove(child)
            self.assertEqual((await rpc.tell_status(child))["status"], "removed")
            with self.assertRaises(Aria2Error):
                await rpc.tell_status("ffff")
            bad = Aria2RPC(self.srv.url, "wrong")
            with self.assertRaises(Aria2Error):
                await bad.version()
            await bad.aclose()
            await rpc.aclose()
        run(go())

    def test_full_pipeline_ready(self):
        c = self.client()
        c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": self.KEY}})
        r = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_A}", "title": "[Grp] Test Show - 02",
                                           "media_id": SHOW["id"], "episode": 2})
        self.assertEqual(r.status_code, 200, r.text)
        item = r.json()["item"]
        self.assertNotIn("source_uri", item)
        done = self.wait_status(c, item["id"], ("ready", "downloaded", "error"))
        self.assertEqual(done["status"], "ready", done)
        self.assertEqual(done["selected_files"], [2], "só o episódio 2 do pack")
        self.assertEqual(done["file_name"], PACK[1])
        self.assertNotIn("file_path", done)
        sel = [p for m, p in self.srv.calls if m == "aria2.changeOption"][-1]
        self.assertEqual(sel[1]["select-file"], "2")
        self.assertEqual(sel[1]["bt-remove-unselected-file"], "true")
        # registrado e vinculado à obra, sem re-scan
        files = c.get(f"/api/media/{SHOW['id']}").json()["files"]
        self.assertEqual([(f["id"], f["episode"], f["locked"]) for f in files], [(done["file_id"], 2, True)])
        dl_root = TMP / "data-dl" / "downloads"
        self.assertIn(str(dl_root), c.get("/api/config").json()["library"]["paths"])
        # cache de tradução pronto: o player não chama o LLM de novo
        calls = len(self.llm)
        self.assertGreater(calls, 0)
        info = c.get(f"/api/files/{done['file_id']}").json()
        track = next(s["key"] for s in info["subtitles"] if s["text"])
        cues = c.get(f"/api/files/{done['file_id']}/cues", params={"track": track}).json()
        self.assertTrue(cues["translated"])
        self.assertTrue(cues["cues"][0]["tr"].startswith("PT:"))
        self.assertEqual(len(self.llm), calls, "veio do cache SQLite")
        # a varredura não poda o arquivo baixado
        c.post("/api/library/scan")
        self.assertEqual(len(c.get(f"/api/media/{SHOW['id']}").json()["files"]), 1)
        self.assertEqual(c.post("/api/downloads/clear").json()["removed"], 1)

    def test_download_prefs_validation(self):
        c = self.client()
        post = lambda dl: c.post("/api/config", json={"downloads": dl})  # noqa: E731
        self.assertEqual(post({"preferred_resolution": "999p"}).status_code, 400)
        self.assertEqual(post({"preferred_groups": [f"g{i}" for i in range(11)]}).status_code, 400)
        self.assertEqual(post({"preferred_groups": ["x" * 41]}).status_code, 400)
        self.assertEqual(post({"preferred_groups": [3]}).status_code, 400)
        self.assertEqual(post({"preferred_resolution": "720p", "preferred_groups": [" A ", ""]}).status_code, 200)
        self.assertEqual(post({"preferred_groups": ["SubA", "suba", "SubB"]}).status_code, 200)
        post({"pretranslate": False})
        d = c.get("/api/config").json()["downloads"]
        self.assertEqual((d["preferred_resolution"], d["preferred_groups"]), ("720p", ["SubA", "SubB"]))
        cfg_file = TMP / "data-dl" / "config.json"
        raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        raw["downloads"]["preferred_resolution"] = "999p"
        raw["downloads"]["preferred_groups"] = ["SubA", "suba", 123, "x" * 50, "SubC"]
        cfg_file.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(post({"pretranslate": True}).status_code, 200)
        d2 = c.get("/api/config").json()["downloads"]
        self.assertEqual((d2["preferred_resolution"], d2["preferred_groups"]), ("1080p", ["SubA", "SubC"]))

    def test_long_torrent_uses_addtorrent_and_short_names(self):
        """Causa raiz do "Download aborted." (errorCode 16): caminho acima de 260 caracteres no Windows."""
        c = self.client()
        c.post("/api/config", json={"downloads": {"pretranslate": False}})
        r = c.post("/api/downloads", json={"uri": "https://feed.example/download/long.torrent", "title": "x",
                                           "media_id": SHOW["id"], "episode": 3})
        self.assertEqual(r.status_code, 200, r.text)
        done = self.wait_status(c, r.json()["item"]["id"], ("downloaded", "ready", "error"))
        self.assertEqual(done["status"], "downloaded", done)
        dest = [p for m, p in self.srv.calls if m == "aria2.addTorrent"][-1][2]["dir"]
        self.assertLessEqual(len(dest) + 1 + len(done["file_name"]) + len(".aria2"), 259, "caminho cabe no Windows")
        self.assertGreater(len(LONG_NAME) + len(dest), 260, "o original estouraria o limite")
        self.assertIn("Test Show - 03", done["file_name"])
        calls = [m for m, _ in self.srv.calls]
        self.assertIn("aria2.addTorrent", calls)
        self.assertNotIn("https://feed.example/download/long.torrent",
                         [p[0][0] for m, p in self.srv.calls if m == "aria2.addUri"])
        out = [p[1]["index-out"] for m, p in self.srv.calls if m == "aria2.changeOption" and "index-out" in p[1]][-1]
        self.assertTrue(out[0].startswith("1=[Grp] Test Show - 03"))

    def test_torrent_http_failure_is_clear_and_retry_reuses_card(self):
        c = self.client()
        url = "https://feed.example/download/forbidden.torrent"
        item = c.post("/api/downloads", json={"uri": url, "title": "x"}).json()["item"]
        self.assertEqual(item["status"], "error")
        self.assertIn("Falha ao baixar o arquivo .torrent (HTTP 403)", item["error"])
        again = c.post("/api/downloads", json={"uri": url, "title": "x"}).json()
        self.assertEqual(again["reused"], "retried")
        self.assertEqual(again["item"]["id"], item["id"])
        self.assertEqual(len(c.get("/api/downloads").json()["items"]), 1)

    def test_aria2_error_code_retry_new_gid_and_no_duplicates(self):
        c = self.client()
        mag = f"magnet:?xt=urn:btih:{HASH_C}&dn=Teste"
        self.srv.fail_next = (5, f"Download speed too slow in {TMP / 'data-dl' / 'downloads' / 'Show'}")
        item = c.post("/api/downloads", json={"uri": mag, "media_id": SHOW["id"], "episode": 2}).json()["item"]
        bad = self.wait_status(c, item["id"], ("error",))
        self.assertEqual(bad["error_code"], 5)
        self.assertIn("Sem peers/sementes", bad["error"])
        self.assertNotIn("Download aborted", bad["error"])
        self.assertNotIn(str(TMP), json.dumps(bad), "nenhum caminho local na interface")
        gid_before = self.srv.n
        # Tentar novamente: mesmo card, GID novo e limpo
        r = c.post(f"/api/downloads/{item['id']}/resume")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreater(self.srv.n, gid_before)
        self.assertNotIn(r.json()["item"]["status"], ("error", "paused"))
        self.assertIsNone(r.json()["item"]["error"])
        # Baixar de novo o mesmo release (agora ativo ou concluído) não duplica enquanto ativo
        self.srv.fail_next = (13, "x")
        item2 = c.post("/api/downloads", json={"uri": mag + "&tr=udp://t.example", "media_id": SHOW["id"],
                                               "episode": 2})
        self.assertEqual(item2.status_code, 200, item2.text)
        self.assertEqual(item2.json()["item"]["id"], item["id"])
        self.assertIn(item2.json()["reused"], ("active", "retried"))
        self.assertEqual(len([i for i in c.get("/api/downloads").json()["items"]
                              if i["id"] == item["id"]]), 1)
        self.srv.fail_next = None

    def test_choose_pause_cancel_and_no_engine(self):
        c = self.client()
        c.post("/api/config", json={"downloads": {"pretranslate": True}})     # sem chave: sem motor
        item = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_B}", "media_id": SHOW["id"],
                                              "episode": 2, "mode": "choose"}).json()["item"]
        st = self.wait_status(c, item["id"], ("choose",))
        self.assertEqual([f["name"] for f in st["files"]], PACK)
        self.assertEqual(c.post(f"/api/downloads/{item['id']}/select", json={"indexes": [99]}).status_code, 400)
        self.assertEqual(c.post(f"/api/downloads/{item['id']}/pause").status_code, 400)
        c.post(f"/api/downloads/{item['id']}/select", json={"indexes": [2]})
        done = self.wait_status(c, item["id"], ("downloaded", "ready", "error"))
        self.assertEqual(done["status"], "downloaded", "sem motor: baixado, sem pré-tradução")
        self.assertEqual(self.llm, [])
        # pausar / retomar / cancelar / remover
        other = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_C}", "media_id": SHOW["id"],
                                               "mode": "choose"}).json()["item"]
        self.wait_status(c, other["id"], ("choose",))
        self.srv.polls_needed = 10 ** 6          # mantém o download em andamento
        self.addCleanup(setattr, self.srv, "polls_needed", 2)
        c.post(f"/api/downloads/{other['id']}/select", json={"indexes": [1]})
        self.assertEqual(c.post(f"/api/downloads/{other['id']}/pause").json()["item"]["status"], "paused")
        self.assertEqual(c.post(f"/api/downloads/{other['id']}/resume").json()["item"]["status"], "downloading")
        self.assertEqual(c.post(f"/api/downloads/{other['id']}/cancel").json()["item"]["status"], "canceled")
        self.assertEqual(c.delete(f"/api/downloads/{other['id']}").status_code, 200)
        self.assertEqual(c.delete(f"/api/downloads/{other['id']}").status_code, 404)

    def test_download_validation_and_missing_aria2(self):
        c = self.client(rpc=False)
        for uri in ("file:///c:/windows", "http://192.168.0.2/x.torrent", "magnet:?dn=sem-hash", ""):
            self.assertEqual(c.post("/api/downloads", json={"uri": uri}).status_code, 400, uri)
        st = c.get("/api/downloads").json()
        if not st["aria2"]["available"]:
            r = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_A}"})
            self.assertEqual(r.status_code, 503)
            self.assertIn("aria2c", r.json()["detail"].lower())
            self.assertNotIn("instalar_aria2", r.json()["detail"])
            self.assertNotIn("1_Instalar", r.json()["detail"])

    def test_catalog_and_import_routes(self):
        import hub.providers.registry as regmod
        patcher = mock.patch.object(regmod, "CATALOG_PATH", write_test_catalog())
        patcher.start()
        self.addCleanup(patcher.stop)
        c = self.client(rpc=False)
        cat = c.get("/api/providers/catalog").json()["items"]
        cid = next(x["id"] for x in cat if not x.get("requires_setup"))
        r = c.post(f"/api/providers/catalog/{cid}/install").json()
        self.assertTrue(r["created"])
        self.assertFalse(c.post(f"/api/providers/catalog/{cid}/install").json()["created"])
        self.assertEqual(len(c.get("/api/providers").json()["providers"]), 1)
        setup = next(x["id"] for x in cat if x.get("requires_setup"))
        self.assertEqual(c.post(f"/api/providers/catalog/{setup}/install").status_code, 400)
        self.assertEqual(c.post("/api/providers/catalog/nao-existe/install").status_code, 404)
        r = c.post("/api/providers/import-url", json={"url": "https://feed.example/list.json"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((len(r.json()["saved"]), len(r.json()["errors"])), (1, 1))
        self.assertEqual(r.json()["saved"][0]["url"], "https://feed.example/rss?q={query}")
        for bad in ("http://127.0.0.1:9696/list.json", "file:///C:/x.json", "https://feed.example/redirect",
                    "https://feed.example/html"):
            self.assertEqual(c.post("/api/providers/import-url", json={"url": bad}).status_code, 400, bad)
        self.assertFalse(any(q.url.host == "127.0.0.1" for q in self.feeds))

    def test_import_url_never_enables_local_network(self):
        """Lista remota com "local": true não instala perfil apontando para LAN/loopback (anti-SSRF)."""
        c = self.client(rpc=False)
        r = c.post("/api/providers/import-url", json={"url": "https://feed.example/list-local.json"})
        self.assertEqual(r.status_code, 200, r.text)
        saved = {p["id"]: p for p in r.json()["saved"]}
        self.assertEqual(set(saved), {"ok-feed"})
        self.assertFalse(saved["ok-feed"]["local"])
        self.assertEqual({e["id"] for e in r.json()["errors"]}, {"evil-lan", "evil-prowlarr"})
        ids = {p["id"] for p in c.get("/api/providers").json()["providers"]}
        self.assertTrue({"evil-lan", "evil-prowlarr"}.isdisjoint(ids))
        self.assertFalse(any(q.url.host in ("127.0.0.1", "192.168.0.1") for q in self.feeds))

    def test_default_library_folder(self):
        from hub import config as cfgmod
        c = self.client(rpc=False)
        paths = c.get("/api/config").json()["library"]["paths"]
        dl = TMP / "data-dl" / "downloads"
        self.assertEqual([Path(p) for p in paths], [dl])
        self.assertTrue(dl.is_dir())
        cfgmod.save_config({"library": {"paths": []}})            # o usuário tirou a pasta: não volta sozinha
        self.assertEqual(cfgmod.ensure_default_library(), [])

    def test_provider_routes_and_sources(self):
        c = self.client()
        r = c.post("/api/providers", json={"profiles": [JSON_PROFILE, RSS_PROFILE, TZ_PROFILE,
                                                        {"id": "bad", "driver": "rss_xml", "url": "http://10.0.0.1/"}]})
        self.assertEqual(len(r.json()["saved"]), 3)
        self.assertEqual(r.json()["errors"][0]["id"], "bad")
        body = c.get("/api/providers").text
        self.assertNotIn(TORZNAB_KEY, body)
        self.assertNotIn(TORZNAB_KEY, c.get("/api/status").text)
        self.assertTrue(set(json.loads(body)["templates"]) == {"json_feed", "rss_xml", "torznab"})
        self.assertNotIn(TORZNAB_KEY, c.patch("/api/providers/prowlarr", json={"apikey": "••••••••"}).text)
        self.assertTrue(c.post("/api/providers/prowlarr/test").json()["ok"])
        self.assertEqual(c.patch("/api/providers/feed-json", json={"enabled": False}).json()["provider"]["enabled"], False)
        src = c.get(f"/api/media/{SHOW['id']}/sources", params={"episode": 2}).json()
        self.assertEqual(src["providers"], 2)
        self.assertNotIn(TORZNAB_KEY, json.dumps(src))
        tz = next(x for x in src["results"] if x["provider"] == "prowlarr")
        # o link do indexador volta com o marcador e o servidor repõe a apikey só no aria2c
        r = c.post("/api/downloads", json={"uri": tz["uri"], "provider": "prowlarr", "media_id": SHOW["id"],
                                           "episode": 2})
        self.assertEqual(r.status_code, 200, r.text)
        sent = [p for m, p in self.srv.calls if m == "aria2.addUri"][-1][0][0]
        self.assertIn(f"apikey={TORZNAB_KEY}", sent)
        self.assertEqual(c.post("/api/downloads", json={"uri": tz["uri"]}).status_code, 400)
        self.assertEqual(c.delete("/api/providers/feed-json").status_code, 200)
        self.assertEqual(c.delete("/api/providers/feed-json").status_code, 404)


def _rel(title, seeders, episode=2, res="1080p", group="Grp", batch=False, match=1.0, rng=None):
    return {"title": title, "seeders": seeders, "episode": episode, "resolution": res, "group": group,
            "is_batch": batch, "provider": "p", "uri": "magnet:?xt=urn:btih:" + "1" * 40,
            "extra": {"match": match, "range": rng}}


class TestWatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.video = make_video(TMP / "watch-src")
        cls.srv = FakeAria2(cls.video)

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

    def setUp(self):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data-watch")
        shutil.rmtree(TMP / "data-watch", ignore_errors=True)
        self.llm: list = []
        self.feeds: list = []

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                         llm_transport=httpx.MockTransport(llm_handler(self.llm)),
                         provider_transport=httpx.MockTransport(feeds_handler(self.feeds)),
                         aria2_rpc=Aria2RPC(self.srv.url, "sekret"))
        app.state.db.media_put(SHOW)
        app.state.downloads.interval = 0.1
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_pick_best_rules(self):
        pick = provsearch.pick_best
        small = _rel("[Grp] Test Show - 02 1080p x264", 50)
        big = _rel("[Grp] Test Show - 02 2160p HEVC", 200, res="2160p")
        self.assertIs(pick([big, small], 2), small)
        a = _rel("[Grp] Test Show - 02 1080p HEVC", 20)
        b = _rel("[Grp] Test Show - 02 1080p x264", 15)
        self.assertIs(pick([a, b], 2), b)
        self.assertIs(pick([a], 2), a, "HEVC só perde desempate")
        self.assertIsNone(pick([_rel("x", 2), _rel("y", 0)], 2))
        pack = _rel("[Grp] Test Show (01-12) 1080p", 90, episode=None, batch=True, rng=[1, 12])
        single = _rel("[Grp] Test Show - 02 1080p", 12)
        self.assertIs(pick([pack, single], 2), single)
        self.assertIs(pick([pack], 2), pack)
        self.assertIsNone(pick([_rel("[Grp] Test Show (03-12)", 90, episode=None, batch=True, rng=[3, 12])], 2))
        open_pack = _rel("[Grp] Test Show (Batch) 1080p", 50, episode=None, batch=True, rng=None)
        self.assertIs(pick([open_pack], 2), open_pack)
        g1 = _rel("[SubA] Test Show - 02 1080p", 12, group="SubA")
        g2 = _rel("[SubB] Test Show - 02 1080p", 80, group="SubB")
        self.assertIs(pick([g2, g1], 2, {"preferred_groups": ["suba", "subb"]}), g1)
        s9 = _rel("[Grp] Test Show - 02 1080p HEVC", 9)
        s10 = _rel("[Grp] Test Show - 02 1080p HEVC", 10)
        self.assertIs(pick([s9, s10], 2), s10)
        s49 = _rel("[Grp] Test Show - 02 1080p x264", 49)
        s50 = _rel("[Grp] Test Show - 02 1080p HEVC", 50)
        self.assertIs(pick([s49, s50], 2), s50)
        self.assertEqual([provsearch.codec_points(t) for t in
                          ("a x264", "a H.265", "a Hi10P", "a x264 10bit", "a AVCHD", "a AVC", "a")],
                         [2, 0, 0, 0, 1, 2, 1])

    def test_watch_plays_local_file(self):
        c = self.client()
        f = TMP / "watch-src" / "[Grp] Test Show - 01 (1080p).mkv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
        fid = c.app.state.db.file_upsert(f, {"title": "Test Show", "episode": 1, "media_id": SHOW["id"]})
        r = c.post(f"/api/media/{SHOW['id']}/watch", json={"episode": 1})
        self.assertEqual(r.json(), {"action": "play", "file_id": fid})
        self.assertEqual(c.post(f"/api/media/{SHOW['id']}/watch", json={}).status_code, 400)
        self.assertEqual(c.post(f"/api/media/{SHOW['id']}/watch", json={"episode": "1"}).status_code, 400)
        self.assertEqual(c.post("/api/media/999999/watch", json={"episode": 1}).status_code, 503,
                         "AniList offline: mesma resposta de /sources")

    def test_watch_starts_download(self):
        c = self.client()
        c.post("/api/providers", json={"profiles": [JSON_PROFILE, RSS_PROFILE]})
        url = f"/api/media/{SHOW['id']}/watch"
        r = c.post(url, json={"episode": 2})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["action"], d["reused"]), ("download", False))
        self.assertEqual(d["release"]["title"], "[Grp] Test Show - 02 (1080p) [ABCD1234].mkv")
        self.assertEqual(d["release"]["seeders"], 50)
        self.assertNotIn("source_uri", d["item"])
        row = next(x for x in c.app.state.downloads.items() if x["id"] == d["item"]["id"])
        self.assertEqual(row["mode"], "auto")
        again = c.post(url, json={"episode": 2}).json()
        self.assertTrue(again["reused"])
        self.assertEqual(again["item"]["id"], d["item"]["id"])
        self.assertEqual(len(c.get("/api/downloads").json()["items"]), 1)

    def test_watch_torznab_key_never_leaks(self):
        c = self.client()
        c.post("/api/providers", json={"profiles": [{**TZ_PROFILE}]})
        db_ = c.app.state.db
        db_.media_put({**SHOW, "relations": {}})
        r = c.post(f"/api/media/{SHOW['id']}/watch", json={"episode": 2})
        self.assertEqual(r.json()["reason"], "no_candidate")
        self.assertNotIn(TORZNAB_KEY, r.text)

    def test_watch_falls_back_to_choose(self):
        c = self.client()
        url = f"/api/media/{SHOW['id']}/watch"
        self.assertEqual(c.post(url, json={"episode": 2}).json(),
                         {"action": "choose", "reason": "no_providers", "count": 0})
        c.post("/api/providers", json={"profiles": [{**JSON_PROFILE, "url": "https://feed.example/html?q={query}"}]})
        self.assertEqual(c.post(url, json={"episode": 2}).json()["reason"], "no_results")
        c.delete("/api/providers/feed-json")
        c.post("/api/providers", json={"profiles": [TZ_PROFILE]})
        r = c.post(url, json={"episode": 2}).json()
        self.assertEqual((r["reason"], r["count"] >= 1), ("no_candidate", True))

    def test_watch_never_leaks_paths(self):
        c = self.client()
        c.post("/api/providers", json={"profiles": [JSON_PROFILE]})
        url = f"/api/media/{SHOW['id']}/watch"
        for body in ({"episode": 2}, {"episode": 2}, {"episode": 9}):
            self.assertNotIn(str(TMP), c.post(url, json=body).text)
            self.assertNotIn("magnet:", c.post(url, json=body).text)


# ----------------------------------------------------------------------------------
def make_hevc(folder: Path, name: str = "[Grp] Test Show - 05 (1080p).mkv") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / name
    r = media._run(["-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx265", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p10le", "-c:a", "aac", str(out)], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-600:])
    return out


def wait_job(jobs, key, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        st = jobs.status(key)
        if st and st["state"] != "working":
            return st
        time.sleep(0.05)
    raise TimeoutError("preparo não terminou")


class TestFastStart(unittest.TestCase):
    """Remux por codec do cliente, cascata NVENC/hwaccel e sessões HLS progressivas (FFmpeg simulado)."""

    @staticmethod
    def _mode(video, caps, name="a.mkv"):
        pr = media.parse_probe(f"  Duration: 00:00:20.00\n  Stream #0:0: Video: {video}\n"
                               "  Stream #0:1: Audio: aac, 48000 Hz, stereo\n")
        return media.play_mode(Path(name), pr, None, media.parse_caps(caps))

    def test_codec_negotiation(self):
        av1 = "av1 (Main), yuv420p(tv), 1920x1080"
        hevc10 = "hevc (Main 10), yuv420p10le(tv), 1920x1080"
        self.assertEqual(self._mode(av1, "h264,av1"), "remux")
        self.assertEqual(self._mode(av1, "h264"), "transcode")
        self.assertEqual(self._mode(av1, None), "transcode")
        self.assertEqual(self._mode(hevc10, "h264,hevc"), "transcode", "10-bit exige o token _10")
        self.assertEqual(self._mode(hevc10, "h264,hevc_10"), "remux")
        self.assertEqual(self._mode(av1, "lixo,av1;rm"), "transcode", "tokens desconhecidos são ignorados")

    def test_cache_profile_keys(self):
        self.assertTrue(media.CACHE_FILE.fullmatch("a" * 20 + "-ad-cp.mp4"))
        self.assertTrue(media.CACHE_FILE.fullmatch("a" * 20 + "-ad-cp.part.mp4"))
        self.assertTrue(media.CACHE_FILE.fullmatch("a" * 20 + "-ad.mp4"))
        from hub import server  # noqa: F401  (importa sem efeito colateral)

    def test_nvenc_cascade_and_args(self):
        self.assertEqual(media.encode_attempts("h264_nvenc"),
                         [("h264_nvenc", True), ("h264_nvenc", False), ("libx264", False)])
        self.assertEqual(media.encode_attempts("libx264"), [("libx264", False)])
        self.assertEqual(media.hwaccel_args("h264_nvenc", True), ["-hwaccel", "cuda"])
        self.assertEqual(media.hwaccel_args("h264_nvenc", False), [])
        args = media.VIDEO_ARGS["h264_nvenc"]
        self.assertIn("p2", args)
        self.assertIn("ll", args)

    def test_hls_sessions(self):
        from hub import hls
        self.assertEqual(hls.segment_index("seg12.ts"), 12)
        for bad in ("../seg1.ts", "seg1.ts/..", "seg1.ts\\x", "seg-1.ts", "index.m3u8", "", "..", "seg1.tsx"):
            self.assertIsNone(hls.segment_index(bad), bad)
        starts: list[int] = []
        code = ("import sys,time,pathlib\nd=pathlib.Path(sys.argv[1]);s=int(sys.argv[2])\n"
                "for n in (s,s+1):\n (d/f'seg{n}.ts').write_bytes(b'x')\ntime.sleep(60)\n")

        def fake_args(self_, s, start, codec, hw):
            starts.append(start)
            return [sys.executable, "-c", code, str(s.dir), str(start)]
        src = TMP / "hls-src.mkv"
        src.write_bytes(b"x")
        sessions = hls.HlsSessions(TMP / "hls-cache")
        with mock.patch.object(hls.HlsSessions, "_args", fake_args), \
                mock.patch.object(media, "detect_encoder", lambda p="auto": "libx264"):
            s = sessions.create("f" * 20, src, None, 62.0, "av1")
            end = time.time() + 10
            while sessions.view(s)["state"] != "ready" and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(sessions.view(s)["state"], "ready", "liberado com 2 segmentos")
            pl = sessions.playlist(s)
            self.assertIn("#EXT-X-ENDLIST", pl)
            self.assertEqual(pl.count("#EXTINF"), 16)              # 62 s / 4 s
            self.assertIn("#EXTINF:2.000,", pl)                    # último segmento = resto
            first = s.proc
            self.assertIsNone(sessions.get("../etc"))
            self.assertIsNotNone(sessions.segment(s, 1))
            self.assertIsNone(sessions.segment(s, 99), "fora da duração")
            s.seg(6).write_bytes(b"x")                             # simula o ffmpeg já ter chegado lá
            self.assertEqual(sessions.segment(s, 6), s.seg(6))
            self.assertEqual(starts, [0])
            got = sessions.segment(s, 14)                          # seek longe: reinicia no segmento pedido
            self.assertEqual(starts, [0, 14])
            self.assertIsNotNone(got)
            self.assertIsNotNone(first.poll(), "FFmpeg anterior encerrado no reinício")
            proc, d = s.proc, s.dir
            self.assertTrue(sessions.stop(s.sid))
            self.assertIsNotNone(proc.poll(), "sem processo órfão")
            self.assertFalse(d.exists())
            s2 = sessions.create("e" * 20, src, None, 10.0)
            time.sleep(0.5)
            p2 = s2.proc
            sessions.close()
            self.assertIsNotNone(p2.poll(), "close() mata tudo")
        with self.assertRaises(ValueError):
            sessions.create("d" * 20, src, None, 0)

    def test_hls_command_line(self):
        from hub import hls
        s = hls.Session("0" * 16, "f" * 20, Path("in.mkv"), 2, 40.0, "av1", TMP / "hls-cmd")
        sessions = hls.HlsSessions(TMP / "hls-cmd")
        cmd = sessions._args(s, 3, "h264_nvenc", True)
        joined = " ".join(cmd)
        for piece in ("-hwaccel cuda", "-ss 12.000", "-output_ts_offset 12.000", "-start_number 3",
                      "-f hls", "-hls_time 4", "-map 0:2", "-preset p2"):
            self.assertIn(piece, joined)
        self.assertNotIn("-hwaccel", " ".join(sessions._args(s, 0, "libx264", False)))


class TestVideoEncoders(unittest.TestCase):
    def setUp(self):
        media.reset_encoder_cache()
        self.addCleanup(media.reset_encoder_cache)

    def test_hardware_priority_cache_and_cpu_fallback(self):
        asked: list = []

        def works(codec):
            asked.append(codec)
            return codec in ("h264_qsv", "h264_amf")
        with mock.patch.object(media, "encoder_works", works):
            self.assertEqual(media.detect_encoder(), "h264_qsv")
            self.assertEqual(media.detect_encoder(), "h264_qsv")
            self.assertEqual(asked, ["h264_nvenc", "h264_qsv"], "ordem fixa e uma detecção só")
            self.assertEqual(media.detect_encoder("cpu"), "libx264")
        media.reset_encoder_cache()
        with mock.patch.object(media, "encoder_works", lambda c: False):
            self.assertEqual(media.detect_encoder(), "libx264")
        for codec in (*media.HW_ENCODERS, "libx264"):
            self.assertEqual(media.encoder_args(codec)[-2:], ["-pix_fmt", "yuv420p"])

    def test_runtime_failure_falls_back_to_cpu(self):
        src = make_hevc(TMP / "hevc-fallback")
        jobs = media.PrepareJobs(TMP / "fallback-cache")
        with mock.patch.object(media, "encoder_works", lambda c: c == "h264_nvenc"), \
                mock.patch.dict(media.VIDEO_ARGS, {"h264_nvenc": ["-c:v", "encoder_que_nao_existe"]}):
            key = "a" * 20 + "-ad"
            jobs.start(key, src, "transcode", None)
            st = wait_job(jobs, key)
        self.assertEqual((st["state"], st["encoder"], st["percent"]), ("ready", "CPU", 100), st)
        self.assertEqual(media.probe(st["path"]).video[0].codec, "h264")

    def test_progress_parser(self):
        p = media.Progress(10.0)
        for line, pct in [("out_time_us=N/A", 0), ("out_time_us=-5", 0), ("out_time_us=2500000", 25),
                          ("out_time_ms=5000000", 50), ("out_time_us=99000000", 99.9)]:
            p.feed(line)
            self.assertEqual(p.percent, pct, line)
        p.feed("speed=5.4x\n")
        p.feed("speed=N/A")
        self.assertEqual(p.speed, "5.4x")
        p.feed("progress=end")
        self.assertEqual(p.percent, 100)
        unknown = media.Progress(0)
        unknown.feed("out_time_us=5000000")
        self.assertEqual(unknown.percent, 0, "sem duração não inventa percentual")

    def test_concurrent_prepare_is_deduplicated(self):
        src = TMP / "dedup.mkv"
        src.write_bytes(b"x")
        gate, calls = threading.Event(), []

        def slow(self_, key, args, duration, timeout=0):
            calls.append(key)
            gate.wait(10)
            Path(args[-1]).write_bytes(b"mp4")
        jobs = media.PrepareJobs(TMP / "dedup-cache")
        key = "b" * 20 + "-ad"
        with mock.patch.object(media.PrepareJobs, "_ffmpeg", slow):
            threads = [threading.Thread(target=jobs.start, args=(key, src, "remux", None, 1.0)) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(media.job_view(jobs.status(key))["state"], "remuxing")
            self.assertEqual(jobs.clear()["removed"], 0)
            gate.set()
            self.assertEqual(wait_job(jobs, key)["state"], "ready")
        self.assertEqual(calls, [key])

    def test_incompatible_profiles(self):
        def mode(video):
            pr = media.parse_probe(f"  Duration: 00:00:02.00\n  Stream #0:0: Video: {video}\n")
            return media.play_mode(Path("a.mp4"), pr)
        self.assertEqual(mode("h264 (High), yuv420p(progressive), 320x240"), "direct")
        for video in ("h264 (High 4:4:4 Predictive), yuv444p, 320x240", "h264 (High 10), yuv420p10le, 320x240",
                      "av1 (Main), yuv420p, 320x240", "hevc (Main), yuv420p, 320x240"):
            self.assertEqual(mode(video), "transcode", video)

    def test_lru_removes_oldest_idle_only(self):
        folder = TMP / "lru-cache"
        folder.mkdir()
        names = [c * 20 + "-ad.mp4" for c in "123"]
        now = time.time()
        for age, name in zip((300, 200, 100), names):
            (folder / name).write_bytes(b"x" * 100)
            os.utime(folder / name, (now - age, now - age))
        (folder / "meu video original.mp4").write_bytes(b"x" * 1000)
        jobs = media.PrepareJobs(folder, limit_bytes=lambda: 200)
        jobs.touch(names[0][:-4])                       # o mais antigo está em uso
        self.assertEqual(jobs.enforce_limit(), 1)
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         sorted([names[0], names[2], "meu video original.mp4"]))
        jobs._held.clear()
        self.assertEqual(jobs.clear()["removed"], 2)
        self.assertEqual([p.name for p in folder.iterdir()], ["meu video original.mp4"])


class TestVideoServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.video = make_hevc(TMP / "hevc-src")

    @classmethod
    def tearDownClass(cls):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

    def setUp(self):
        self.data = TMP / "data-video"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)

    def client(self, rpc=None):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                         aria2_rpc=rpc)
        app.state.db.media_put(SHOW)
        app.state.downloads.interval = 0.1
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_hevc_to_playable_mp4_and_cache_endpoints(self):
        c = self.client()
        original = self.data / "downloads" / self.video.name
        shutil.copyfile(self.video, original)
        subs = self.data / "cache" / "subs" / "keep.srt"
        subs.parent.mkdir(parents=True)
        subs.write_text(SRT, encoding="utf-8")
        c.post("/api/library/scan")
        fid = file_id(original)
        self.assertEqual(c.get(f"/api/files/{fid}").json()["mode"], "transcode")
        self.assertEqual(c.get(f"/api/files/{fid}/prepare/status").json()["state"], "idle")
        st = c.post(f"/api/files/{fid}/prepare").json()
        self.assertNotIn("path", st)
        end = time.time() + 90
        while st["state"] not in ("ready", "error") and time.time() < end:
            time.sleep(0.2)
            st = c.get(f"/api/files/{fid}/prepare/status").json()
        self.assertEqual((st["state"], st["percent"], st["source"]), ("ready", 100, "hevc"), st)
        self.assertIn(st["encoder"], ("NVENC", "QSV", "AMF", "CPU"))
        part = c.get(f"/api/files/{fid}/stream", headers={"Range": "bytes=0-99"})
        self.assertEqual(part.status_code, 206)
        self.assertEqual(part.content[4:8], b"ftyp")
        out = self.data / "cache" / "play" / f"{fid}-ad.mp4"
        info = media._run(["-i", str(out)], timeout=30).stderr.decode(errors="replace")
        self.assertRegex(info, r"Video: h264.*yuv420p")
        self.assertIn("Audio: aac", info)

        stats = c.get("/api/cache/stats").json()
        self.assertEqual((stats["files"], stats["bytes"], stats["limit_gb"]), (1, out.stat().st_size, 10))
        self.assertIn(stats["detected"], ("NVENC", "QSV", "AMF", "CPU"))
        c.post("/api/progress", json={"file_id": fid, "position": 1, "duration": 2})
        self.assertEqual(c.post("/api/cache/clear").json()["removed"], 0, "vídeo em uso é preservado")
        c.app.state.jobs._held.clear()
        db_rows = c.app.state.db.file_get(fid)
        r = c.post("/api/cache/clear").json()
        self.assertEqual((r["removed"], r["files"], r["bytes"]), (1, 0, 0))
        self.assertTrue(original.is_file())
        self.assertEqual(subs.read_text(encoding="utf-8"), SRT)
        self.assertEqual(c.app.state.db.file_get(fid), db_rows)
        self.assertEqual(c.get(f"/api/files/{fid}/stream").status_code, 409)
        self.assertEqual(c.get(f"/api/files/{fid}/prepare/status").json()["state"], "idle")

    def test_cues_cache_survives_cleanup(self):
        c = self.client()
        video = make_video(self.data / "downloads" / "Test Show")
        c.post("/api/library/scan")
        fid = file_id(video)
        params = {"track": "s2", "translate": False}
        first = c.get(f"/api/files/{fid}/cues", params=params).json()
        cached = sorted((self.data / "cache" / "subs" / fid).iterdir())
        self.assertTrue(cached)
        c.post("/api/cache/clear")
        c.post("/api/config", json={"media_cache_max_gb": 0.000001})
        self.assertEqual(c.get(f"/api/files/{fid}/cues", params=params).json(), first)
        self.assertTrue(video.is_file())

    def test_cache_clear_covers_hls_and_subs(self):
        c = self.client()
        video = make_video(self.data / "downloads" / "Test Show")
        c.post("/api/library/scan")
        fid = file_id(video)
        orphan = self.data / "cache" / "hls" / "orfao"
        orphan.mkdir(parents=True)
        (orphan / "seg.ts").write_bytes(b"x" * 100)
        busy_fid = "b" * 20
        for name in (fid, busy_fid):
            d = self.data / "cache" / "subs" / name
            d.mkdir(parents=True)
            (d / "x.ass").write_bytes(b"y" * 50)
        st = c.get("/api/cache/stats").json()
        self.assertGreater(st["hls_bytes"], 0)
        self.assertGreater(st["subs_bytes"], 0)
        c.app.state.jobs.touch(f"{busy_fid}-ad")
        r = c.post("/api/cache/clear").json()
        self.assertEqual((r["hls_bytes"], r["freed_hls"], r["freed_subs"]), (0, 100, 50))
        self.assertFalse(orphan.exists())
        self.assertFalse((self.data / "cache" / "subs" / fid).exists())
        self.assertTrue((self.data / "cache" / "subs" / busy_fid / "x.ass").is_file(), "fid em uso preservado")
        self.assertEqual(r["subs_bytes"], 50)
        self.assertTrue(video.is_file())

    def test_cache_clear_protects_extracting_subs(self):
        import threading
        from hub import media as mediamod
        c = self.client()
        video = make_video(self.data / "downloads" / "Test Show")
        c.post("/api/library/scan")
        fid = file_id(video)
        probe = mediamod.Probe(duration=120.0, audio=[], subtitles=[
            mediamod.Track(index=0, kind="subtitle", codec="ass", lang="en", title="English", text=True, default=True),
        ])
        entered = threading.Event()
        release = threading.Event()

        def fake_extract(src, idx, out_dir, codec, limit):
            out_dir.mkdir(parents=True, exist_ok=True)
            sub = out_dir / "0.ass"
            sub.write_text("[Script Info]\n", encoding="utf-8")
            entered.set()
            self.assertTrue(release.wait(5))
            return sub

        with mock.patch("hub.media.probe", return_value=probe), \
                mock.patch("hub.media.extract_subtitle", side_effect=fake_extract), \
                mock.patch("hub.media.load_cues", side_effect=lambda p: [{"start": 0.0, "end": 1.0, "text": "Hi"}] if p.is_file() else (_ for _ in ()).throw(FileNotFoundError(p))):
            res_holder = []
            t = threading.Thread(target=lambda: res_holder.append(c.get(f"/api/files/{fid}/cues?track=s0&translate=false")))
            t.start()
            self.assertTrue(entered.wait(5))
            c.post("/api/cache/clear")
            self.assertTrue((self.data / "cache" / "subs" / fid / "0.ass").is_file())
            release.set()
            t.join(5)
        self.assertEqual(len(res_holder), 1)
        self.assertEqual(res_holder[0].status_code, 200)
        self.assertEqual(res_holder[0].json()["cues"][0]["text"], "Hi")

    def test_hls_clear_idle_keeps_busy_and_recent_sessions(self):
        from hub import hls as hlsmod
        root = self.data / "cache" / "hls"
        h = hlsmod.HlsSessions(root)

        def fake(sid, used, running):
            s = hlsmod.Session(sid, "f" + sid, Path("v.mkv"), None, 60, "", root)
            s.dir.mkdir(parents=True)
            (s.dir / "seg0.ts").write_bytes(b"z" * 10)
            s.used = used
            if running:
                s.proc = mock.Mock(poll=mock.Mock(return_value=None))
            h.sessions[sid] = s
            return s
        now = time.monotonic()
        idle, recent, running = fake("a1", now - 500, False), fake("a2", now, False), fake("a3", now - 500, True)
        (root / "orfao").mkdir()
        (root / "orfao" / "seg.ts").write_bytes(b"o" * 5)
        self.assertEqual(h.clear_idle(60), 15)
        self.assertEqual(sorted(h.sessions), ["a2", "a3"])
        self.assertFalse(idle.dir.exists() or (root / "orfao").exists())
        self.assertTrue(recent.dir.exists() and running.dir.exists())

    def test_video_config(self):
        c = self.client()
        cfg = c.get("/api/config").json()
        self.assertEqual((cfg["video_encoder"], cfg["auto_transcode_after_download"], cfg["media_cache_max_gb"]),
                         ("auto", False, 10))
        r = c.post("/api/config", json={"video_encoder": "cpu", "media_cache_max_gb": 2.5}).json()
        self.assertEqual((r["video_encoder"], r["media_cache_max_gb"]), ("cpu", 2.5))
        self.assertEqual(c.get("/api/cache/stats").json()["encoder"], "CPU")
        for bad in ({"video_encoder": "gpu"}, {"media_cache_max_gb": -1}, {"media_cache_max_gb": "10"}):
            self.assertEqual(c.post("/api/config", json=bad).status_code, 400, bad)

    def test_pipeline_preconverts_after_download(self):
        srv = FakeAria2(self.video)
        self.addCleanup(srv.close)
        c = self.client(Aria2RPC(srv.url, "sekret"))
        c.post("/api/config", json={"auto_transcode_after_download": True})
        seen: list = []
        db = c.app.state.db
        update = db.dl_update

        def spy(dl_id, **fields):
            seen.append(fields.get("status"))
            return update(dl_id, **fields)
        with mock.patch.object(db, "dl_update", spy):
            item = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_A}", "title": "x",
                                                  "media_id": SHOW["id"], "episode": 2}).json()["item"]
            end = time.time() + 90
            while time.time() < end:
                done = c.get("/api/downloads").json()["items"][0]
                if done["status"] in ("ready", "downloaded", "error"):
                    break
                time.sleep(0.1)
        self.assertEqual((done["status"], done["progress"]), ("downloaded", 1.0), done)
        self.assertIn("converting", seen)
        self.assertTrue((self.data / "cache" / "play" / f"{done['file_id']}-ad.mp4").is_file())
        db.dl_update(item["id"], status="converting", progress=0.4)
        again = self.client(Aria2RPC(srv.url, "sekret")).get("/api/downloads").json()["items"][0]
        self.assertEqual(again["status"], "downloaded", "reiniciar no meio da conversão não perde o download")


# ---- Passo 3: legendas em 3 níveis, glossário e Caderno ativo ----------------------
SRT_PT = SRT.replace("Hello there", "Olá").replace("How are you?", "Como vai?")
OS_KEY, SUBDL_KEY = "os-key-1234567890", "subdl-key-1234567890"


def make_dual_video(folder: Path) -> Path:
    """MKV com duas faixas de legenda texto: eng (s2) e por (s3)."""
    folder.mkdir(parents=True, exist_ok=True)
    en, pt = folder / "_en.srt", folder / "_pt.srt"
    en.write_text(SRT, encoding="utf-8")
    pt.write_text(SRT_PT, encoding="utf-8")
    out = folder / "[Grp] Dual Show - 04 (1080p).mkv"
    r = media._run(["-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-i", str(en), "-i", str(pt),
                    "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=por", str(out)], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[-600:])
    en.unlink()
    pt.unlink()
    return out


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def subs_handler(seen: list):
    """OpenSubtitles + SubDL + Jimaku simulados (sem rede)."""
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        host, path = req.url.host, req.url.path
        if host == "api.opensubtitles.com" and path == "/api/v1/subtitles":
            if req.headers.get("api-key") != OS_KEY:
                return httpx.Response(401, json={"message": "bad key"})
            item = lambda fid, rel, match, dl: {"id": str(fid), "attributes": {  # noqa: E731
                "language": "pt-BR", "release": rel, "download_count": dl, "moviehash_match": match,
                "feature_details": {"episode_number": 4}, "files": [{"file_id": fid, "file_name": f"{rel}.srt"}]}}
            return httpx.Response(200, json={"data": [item(11, "[Outro] Dual Show - 04", False, 9000),
                                                      item(22, "[Grp] Dual Show - 04 (1080p)", True, 10)]})
        if host == "api.opensubtitles.com" and path == "/api/v1/download":
            fid = json.loads(req.content)["file_id"]
            return httpx.Response(200, json={"link": f"https://dl.subs.example/{fid}.srt", "file_name": f"{fid}.srt"})
        if host == "dl.subs.example":
            return httpx.Response(200, content=SRT_PT.encode("utf-8"))
        if host == "api.subdl.com":
            if req.url.params.get("api_key") != SUBDL_KEY:
                raise httpx.ConnectError(f"falhou {req.url}", request=req)
            return httpx.Response(200, json={"status": True, "subtitles": [
                {"release_name": "Dual Show 04 pack", "url": "/subtitle/1-2.zip", "episode": 4}]})
        if host == "dl.subdl.com" and path == "/subtitle/1-2.zip":
            return httpx.Response(200, content=zip_bytes({
                "../../evil - 03.srt": SRT.encode(), "Dual.Show.S01E04.srt": SRT_PT.encode("utf-8"), "leia.txt": b"x"}))
        if host == "jimaku.cc" and path == "/redir.srt":
            return httpx.Response(302, headers={"location": "http://10.0.0.5/x.srt"})
        return httpx.Response(404)
    return handler


def llm_users(seen: list) -> list[dict]:
    out = []
    for r in seen:
        b = json.loads(r.content)
        out.append(json.loads(b["contents"][0]["parts"][0]["text"] if "contents" in b else b["messages"][1]["content"]))
    return out


class TestSmartSubtitles(unittest.TestCase):
    KEY = "test-gemini-key-123456"

    @classmethod
    def setUpClass(cls):
        cls.lib = TMP / "subs-lib"
        cls.video = make_dual_video(cls.lib / "Dual Show")

    @classmethod
    def tearDownClass(cls):
        os.environ["AIYORI_HUB_DATA"] = str(TMP / "data")

    def setUp(self):
        self.data = TMP / "data-subs"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.llm: list = []
        self.subs: list = []

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                         llm_transport=httpx.MockTransport(llm_handler(self.llm)),
                         subtitle_transport=httpx.MockTransport(subs_handler(self.subs)))
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        c.post("/api/config", json={"library": {"paths": [str(self.lib)]},
                                    "llm": {"provider": "gemini", "api_key": self.KEY}})
        c.post("/api/library/scan")
        self.fid = file_id(self.video)
        app.state.db.media_put(SHOW)
        app.state.db.set_match(self.fid, SHOW["id"])
        return c

    def test_dual_embedded_track_skips_llm(self):
        c = self.client()
        info = c.get(f"/api/files/{self.fid}").json()
        self.assertEqual((info["original"], info["aux"]), ("s2", "s3"))
        self.assertEqual({s["key"]: s["code"] for s in info["subtitles"]}, {"s2": "en", "s3": "pt-BR"})
        r = c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()
        self.assertEqual((r["aux_source"], r["aux_track"], r["translated"]), ("embedded", "s3", True))
        self.assertEqual([x["text"] for x in r["cues"]], ["Hello there", "How are you?"])
        self.assertEqual([x["text"] for x in r["aux_cues"]], ["Olá", "Como vai?"])
        self.assertNotIn("tr", r["cues"][0])
        self.assertEqual(self.llm, [], "faixa dupla não chama o motor LLM")
        c.post("/api/config", json={"subtitles": {"prefer_embedded": False}})
        self.assertEqual(c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()["aux_source"], "ai")

    def test_ai_fallback_retranslate_and_glossary(self):
        c = self.client()
        db = c.app.state.db
        self.assertEqual(c.post(f"/api/files/{self.fid}/subtitles/select", json={"aux": "ai"}).status_code, 200)
        self.assertEqual(c.post(f"/api/files/{self.fid}/subtitles/select", json={"aux": "u99"}).status_code, 400)
        r = c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()
        self.assertEqual((r["aux_source"], r["cues"][0]["tr"]), ("ai", "PT:Hello there"))
        db.cues_put(self.fid, "s2", "pt-BR", ["velho", "velho"])
        n = len(self.llm)
        self.assertEqual(c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()["cues"][0]["tr"], "velho")
        self.assertEqual(len(self.llm), n, "cache da IA")
        g = f"/api/anime/{SHOW['id']}/glossary"
        c.post(g, json={"source_term": "Hello", "target_term": "Olá", "note": "saudação"})
        c.post(g, json={"source_term": "Zebra", "target_term": "Zebra-PT"})
        r = c.post(f"/api/files/{self.fid}/subtitles/retranslate", json={"track": "s2"}).json()
        self.assertEqual([x["tr"] for x in r["cues"]], ["PT:Hello there", "PT:How are you?"])
        self.assertEqual(db.cues_get(self.fid, "s2", "pt-BR"), ["PT:Hello there", "PT:How are you?"], "cache sobrescrito")
        sent = [u for u in llm_users(self.llm[n:]) if "falas" in u]
        self.assertTrue(sent)
        self.assertEqual(sent[0]["glossario"], {"Hello": "Olá"}, "só os termos presentes no lote vão ao prompt")
        self.assertEqual(c.post(f"/api/files/{self.fid}/subtitles/retranslate", json={"track": "../x"}).status_code, 400)

    def test_glossary_crud(self):
        c = self.client()
        g = f"/api/anime/{SHOW['id']}/glossary"
        self.assertEqual(c.get(g).json()["items"], [])
        a = c.post(g, json={"source_term": "Senpai", "target_term": "Veterano"}).json()["item"]
        b = c.post(g, json={"source_term": "senpai", "target_term": "Senpai", "note": "manter"}).json()["item"]
        self.assertEqual((a["id"], b["target_term"], b["note"]), (b["id"], "Senpai", "manter"), "mesmo termo atualiza")
        for bad in ({"source_term": "", "target_term": "x"}, {"source_term": "x" * 201, "target_term": "y"}):
            self.assertEqual(c.post(g, json=bad).status_code, 400)
        self.assertEqual(len(c.get(g).json()["items"]), 1)
        self.assertEqual(c.get("/api/anime/7/glossary").json()["items"], [], "glossário é por obra")
        self.assertEqual(c.delete(f"{g}/{a['id']}").status_code, 200)
        self.assertEqual(c.delete(f"{g}/{a['id']}").status_code, 404)

    def test_engine_glossary_is_compact(self):
        seen: list = []
        eng = StandaloneEngine("groq", "test-key-0000000000", transport=httpx.MockTransport(llm_handler(seen)), retry_delay=0)
        out = run(eng.translate(["Naruto runs", "plain line"], "en", "pt-BR",
                                glossary=[("naruto", "Naruto"), ("Konoha", "Folha")]))
        self.assertEqual(out, ["PT:Naruto runs", "PT:plain line"])
        self.assertEqual(llm_users(seen)[0]["glossario"], {"naruto": "Naruto"})
        run(eng.translate(["plain line"], "en", "pt-BR"))
        self.assertNotIn("glossario", llm_users(seen)[-1])

    def test_upload_and_external_search(self):
        c = self.client()
        up = f"/api/files/{self.fid}/subtitles/upload"
        r = c.post(up, json={"name": "C:\\x\\minha.srt", "content": SRT_PT, "role": "aux", "lang": "pt-BR"})
        self.assertEqual(r.status_code, 200, r.text)
        key = r.json()["track"]
        self.assertEqual(r.json()["label"], "minha")
        cues = c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()
        self.assertEqual((cues["aux_source"], cues["aux_track"]), ("upload", key))
        for body, code in (({"name": "a.srt", "content": SRT_PT, "role": "x"}, 400),
                           ({"name": "a.exe", "content": SRT_PT}, 400),
                           ({"name": "a.srt", "content": "isto não é legenda"}, 422),
                           ({"name": "a.srt", "content": "x" * (6 << 20)}, 413),
                           ({"name": "a.srt", "content": SRT, "lang": "xx"}, 400)):
            self.assertEqual(c.post(up, json=body).status_code, code, body)
        orig = c.post(up, json={"name": "jp.srt", "content": SRT, "role": "original", "lang": "ja"}).json()
        self.assertEqual(c.get(f"/api/files/{self.fid}").json()["original"], orig["track"])

        # sem chaves: a busca explica o que fazer, sem chamar a rede
        none = c.get(f"/api/files/{self.fid}/subtitles/search").json()
        self.assertEqual((none["results"], none["providers"]), ([], []))
        self.assertTrue(none["hint"])
        c.post("/api/config", json={"subtitles": {"opensubtitles_key": OS_KEY, "subdl_key": SUBDL_KEY}})
        pub = c.get("/api/config").json()
        self.assertNotIn(OS_KEY, json.dumps(pub))
        self.assertNotIn(SUBDL_KEY, json.dumps(pub))
        self.assertEqual({p["id"]: p["has_key"] for p in pub["subtitles"]["providers"]},
                         {"opensubtitles": True, "subdl": True, "jimaku": False})
        raw = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["subtitles"]["subdl_key"], SUBDL_KEY)
        c.post("/api/config", json={"subtitles": {"subdl_key": "••••••••"}})   # máscara não apaga
        self.assertEqual(json.loads((self.data / "config.json").read_text(encoding="utf-8"))["subtitles"]["subdl_key"], SUBDL_KEY)
        self.assertEqual(c.post("/api/config", json={"subtitles": {"subdl_key": "a b"}}).status_code, 400)

        s = c.get(f"/api/files/{self.fid}/subtitles/search", params={"lang": "pt-BR"}).json()
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["query"]["title"], "Test Show")
        self.assertTrue(s["results"][0]["hash_match"], "hash do arquivo vem primeiro")
        names = [r["name"] for r in s["results"]]
        self.assertLess(names.index("[Grp] Dual Show - 04 (1080p)"), names.index("[Outro] Dual Show - 04"),
                        "mesmo grupo/release ganha de mais downloads")
        self.assertNotIn("ref", s["results"][0])
        os_req = next(q for q in self.subs if q.url.path == "/api/v1/subtitles")
        self.assertEqual(os_req.url.params["episode_number"], "4")
        pack = next(r for r in s["results"] if r["provider"] == "subdl")
        a = c.post(f"/api/files/{self.fid}/subtitles/apply", json={"token": pack["token"], "role": "aux"}).json()
        self.assertEqual((a["source"], a["label"], a["lang"]), ("external", "Dual.Show.S01E04", "pt-BR"))
        cues = c.get(f"/api/files/{self.fid}/cues", params={"track": "s2"}).json()
        self.assertEqual((cues["aux_source"], [x["text"] for x in cues["aux_cues"]]), ("external", ["Olá", "Como vai?"]))
        top = s["results"][0]
        self.assertEqual(c.post(f"/api/files/{self.fid}/subtitles/apply", json={"token": top["token"]}).status_code, 200)
        self.assertEqual(c.post(f"/api/files/{self.fid}/subtitles/apply", json={"token": "nada"}).status_code, 404)

        c.post("/api/config", json={"subtitles": {"subdl_key": "subdl-errada-123"}})
        err = c.get(f"/api/files/{self.fid}/subtitles/search").json()["errors"]
        self.assertEqual([e["provider"] for e in err], ["subdl"])
        self.assertNotIn("subdl-errada-123", json.dumps(err), "chave nunca aparece nos erros")

    def test_safe_download_and_extraction(self):
        client = submod.SubtitleClient({"jimaku_key": "jimaku-key-123"}, transport=httpx.MockTransport(subs_handler([])))
        for url in ("http://127.0.0.1:8080/x.srt", "file:///C:/Windows/win.ini", "https://jimaku.cc/redir.srt",
                    "http://[::1]/x.srt", "http://intranet.local/x.srt"):
            with self.subTest(url=url), self.assertRaises(submod.SubtitleError):
                run(client.download(submod.SubResult("jimaku", "x", "ja", {"url": url})))
        name, text = submod.extract_subtitle("p.zip", zip_bytes({"../../../evil.srt": SRT.encode()}))
        self.assertEqual((name, "Hello there" in text), ("evil.srt", True))
        self.assertFalse((TMP / "evil.srt").exists())
        bomb = zip_bytes({"big.srt": b"0" * (6 << 20)})
        with self.assertRaises(submod.SubtitleError):
            submod.extract_subtitle("b.zip", bomb)
        for bad in (zip_bytes({"leia.txt": b"x"}), b"PK\x03\x04lixo"):
            with self.assertRaises(submod.SubtitleError):
                submod.extract_subtitle("c.zip", bad)
        self.assertEqual(submod.extract_subtitle("a.srt", "Olá".encode("cp1252"))[1], "Olá")
        f = TMP / "hash.bin"
        f.write_bytes(b"\0" * 131072)
        self.assertEqual(submod.moviehash(f), "0000000000020000")
        f.write_bytes(b"\0" * 10)
        self.assertEqual(submod.moviehash(f), "")


class TestUiLanguage(unittest.TestCase):
    """Idioma da interface (ui_language): validação/persistência, /pair bilíngue e paridade dos dicionários."""

    def setUp(self):
        self.data = TMP / "data-i18n"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler))
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_ui_language_default_validation_and_persistence(self):
        c = self.client()
        self.assertEqual(c.get("/api/config").json()["ui_language"], "pt-BR")
        self.assertEqual(c.post("/api/config", json={"ui_language": "klingon"}).status_code, 400)
        self.assertEqual(c.post("/api/config", json={"ui_language": 7}).status_code, 400)
        r = c.post("/api/config", json={"ui_language": "en"})
        self.assertEqual((r.status_code, r.json()["ui_language"]), (200, "en"))
        self.assertEqual(json.loads((self.data / "config.json").read_text(encoding="utf-8"))["ui_language"], "en")
        # trocar o idioma da interface não mexe no idioma de tradução nem em chaves
        self.assertEqual(c.get("/api/config").json()["translation"]["target"], "pt-BR")

    def test_pair_page_follows_ui_language_and_shows_error(self):
        c = self.client()
        pt = c.get("/pair").text
        self.assertIn('lang="pt-BR"', pt)
        self.assertIn("Parear", pt)
        self.assertNotIn("{{", pt)
        self.assertNotIn("pair-error", pt)
        c.post("/api/config", json={"ui_language": "en"})
        en = c.get("/pair").text
        self.assertIn('lang="en"', en)
        self.assertIn("Pair with Aiyori Hub", en)
        self.assertNotIn("{{", en)
        bad = c.get("/pair", params={"erro": "1"}).text
        self.assertIn('class="pair-error"', bad)
        self.assertNotIn("<script>", bad)

    def test_translation_dictionaries_have_same_keys_and_cover_the_code(self):
        import re
        web = ROOT / "web"

        def keys(name):
            text = (web / "lang" / name).read_text(encoding="utf-8")
            return set(re.findall(r'^  "([^"]+)":', text, re.M))
        pt = keys("pt-BR.js")
        self.assertGreater(len(pt), 300)
        for name in ("en.js", "es.js", "ja.js"):
            other = keys(name)
            self.assertEqual(pt - other, set(), f"chaves sem tradução em {name}")
            self.assertEqual(other - pt, set(), f"chaves só em {name}")
        used: set[str] = set()
        for f in list(web.glob("*.js")) + [web / "index.html"]:
            src = f.read_text(encoding="utf-8")
            used |= set(re.findall(r"\bT\('([a-z0-9_.]+)'", src))
            used |= set(re.findall(r"window\.t\('([a-z0-9_.]+)'", src))
            used |= set(re.findall(r'data-i18n(?:-[a-z]+)?="([a-z0-9_.]+)"', src))
        self.assertEqual(sorted(k for k in used if k not in pt), [], "chave usada no código sem dicionário")
        # plural/variáveis: as mesmas {chaves} nos 4 idiomas
        srcs = {name: (web / "lang" / name).read_text(encoding="utf-8")
                for name in ("pt-BR.js", "en.js", "es.js", "ja.js")}
        for name, txt in srcs.items():
            self.assertNotIn("undefined", txt, name)
        for key in sorted(pt):
            expected_vars = set(re.findall(r"\{(\w+)\}", re.search(rf'^  "{re.escape(key)}": "(.*)",?$', srcs["pt-BR.js"], re.M).group(1)))
            for name in ("en.js", "es.js", "ja.js"):
                val = re.search(rf'^  "{re.escape(key)}": "(.*)",?$', srcs[name], re.M).group(1)
                self.assertEqual(expected_vars, set(re.findall(r"\{(\w+)\}", val)), f"{name}:{key}")

    def test_i18n_loaded_before_modules_and_no_inline_script(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        order = [html.index(f'src="/{n}"') for n in ("i18n.js", "lang/pt-BR.js", "lang/en.js", "lang/es.js", "lang/ja.js",
                                                      "tts.js", "app.js", "shortcuts.js", "player.js", "onboarding.js")]
        self.assertEqual(order, sorted(order))
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)")

    def test_watch_module_registered_and_keys_in_all_dictionaries(self):
        web = ROOT / "web"
        self.assertTrue((web / "watch.js").exists())
        html = (web / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index('src="/watch.js"'), html.index('src="/app.js"'))
        src = (web / "watch.js").read_text(encoding="utf-8")
        used = set(re.findall(r"\bT\('(w\.[a-z0-9_]+)'", src))
        self.assertTrue({"w.picking", "w.downloading", "w.translating", "w.choose_file", "w.failed",
                         "w.see_sources", "w.cancel"} <= used)
        used |= {"w.watch", "w.choose_no_providers", "w.choose_no_results", "w.choose_no_candidate"}
        sets = {}
        for name in ("pt-BR.js", "en.js", "es.js", "ja.js"):
            txt = (web / "lang" / name).read_text(encoding="utf-8")
            sets[name] = set(re.findall(r'^  "(w\.[a-z0-9_]+)":', txt, re.M))
            self.assertTrue(used <= sets[name], f"{name}: {sorted(used - sets[name])}")
        self.assertEqual(len({frozenset(v) for v in sets.values()}), 1, "chaves w.* diferentes entre idiomas")
        app = (web / "app.js").read_text(encoding="utf-8")
        self.assertIn("AiyoriWatch.start(", app)


class TestNotebookSRS(unittest.TestCase):
    def setUp(self):
        self.data = TMP / "data-srs"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        app = create_app(anilist_transport=httpx.MockTransport(offline_handler))
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_migration_of_old_database_is_idempotent(self):
        path = TMP / "old-hub.db"
        path.unlink(missing_ok=True)
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE vocab (id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, data TEXT NOT NULL, "
                    "created_at REAL NOT NULL, updated_at REAL NOT NULL)")
        con.execute("INSERT INTO vocab VALUES ('abc', 'k', ?, 1, 1)", (json.dumps({"termo": "猫", "frase": "猫だ"}),))
        con.commit()
        con.close()
        for _ in range(2):
            db = Database(path)
            items = db.vocab_list()
            self.assertEqual([(i["id"], i["termo"], i["srs"]["review_count"], i["srs"]["ease"]) for i in items],
                             [("abc", "猫", 0, 2.5)])
            self.assertEqual(db.vocab_due()[1], 1, "item antigo já entra na revisão")
            db.close()
        cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(vocab)")}
        self.assertTrue({"review_count", "interval_days", "ease", "next_review_at", "last_reviewed_at"} <= cols)

    def test_review_schedule_and_anki_export(self):
        c = self.client()
        a = c.post("/api/vocab", json={"termo": "猫", "frase": "猫が\tいる", "traducao": "gato",
                                       "nota": "linha1\nlinha2", "titulo": "Test Show", "idioma_origem": "ja"}).json()["item"]
        b = c.post("/api/vocab", json={"termo": "犬", "frase": "犬だ", "traducao": 'cão "fiel"'}).json()["item"]
        due = c.get("/api/vocab/due").json()
        self.assertEqual(due["count"], 2)
        now = time.time()
        r = c.post(f"/api/vocab/{a['id']}/review", json={"rating": "again"}).json()["item"]["srs"]
        self.assertAlmostEqual(r["next_review_at"] - now, 600, delta=30)
        self.assertEqual((r["review_count"], r["interval_days"], r["ease"]), (1, 0, 2.3))
        r = c.post(f"/api/vocab/{b['id']}/review", json={"rating": "good"}).json()["item"]["srs"]
        self.assertAlmostEqual(r["next_review_at"] - now, 86400, delta=30)
        r = c.post(f"/api/vocab/{b['id']}/review", json={"rating": "good"}).json()["item"]["srs"]
        self.assertEqual(r["interval_days"], 6)
        r = c.post(f"/api/vocab/{a['id']}/review", json={"rating": "easy"}).json()["item"]["srs"]
        self.assertAlmostEqual(r["next_review_at"] - now, 4 * 86400, delta=30)
        self.assertGreater(r["ease"], 2.3)
        self.assertEqual(c.get("/api/vocab/due").json()["count"], 0)
        self.assertEqual(c.post(f"/api/vocab/{a['id']}/review", json={"rating": "meh"}).status_code, 400)
        self.assertEqual(c.post("/api/vocab/nada/review", json={"rating": "good"}).status_code, 404)
        c.post("/api/vocab", json={"termo": "猫", "frase": "猫が\tいる", "traducao": "gato!", "nota": "linha1\nlinha2",
                                   "titulo": "Test Show", "idioma_origem": "ja"})
        self.assertEqual(c.get("/api/vocab").json()["items"][0]["srs"]["review_count"], 2, "salvar de novo mantém o SRS")

        exp = c.get("/api/vocab/export", params={"format": "anki_tsv"})
        self.assertEqual(exp.status_code, 200)
        self.assertTrue(exp.headers["content-type"].startswith("text/tab-separated-values"))
        self.assertIn("charset=utf-8", exp.headers["content-type"])
        self.assertIn("attachment", exp.headers["content-disposition"])
        lines = exp.content.decode("utf-8").splitlines()
        self.assertEqual(lines[:4], ["#separator:tab", "#html:false", "#columns:Termo\tExplicação\tContexto\tTags",
                                     "#tags column:4"])
        rows = {line.split("\t")[0]: line.split("\t") for line in lines[4:]}
        self.assertEqual(set(rows), {"猫", "犬"})
        self.assertTrue(all(len(r) == 4 for r in rows.values()))
        self.assertEqual(rows["猫"][1], "gato! — linha1 / linha2")
        self.assertEqual(rows["猫"][2], "猫が いる")
        self.assertEqual(rows["猫"][3], "aiyori Test_Show ja")
        self.assertEqual(rows["犬"][1], '"cão ""fiel"""')
        self.assertEqual(c.get("/api/vocab/export", params={"format": "csv"}).status_code, 400)

    def test_reviewed_today_and_markdown_export(self):
        c = self.client()
        a = c.post("/api/vocab", json={"termo": "猫", "frase": "猫が\nいる", "traducao": "gato"}).json()["item"]
        c.post("/api/vocab", json={"termo": "犬", "traducao": "cão"})
        self.assertEqual(c.get("/api/vocab/due").json()["reviewed_today"], 0)
        c.post(f"/api/vocab/{a['id']}/review", json={"rating": "good"})
        c.post(f"/api/vocab/{a['id']}/review", json={"rating": "good"})
        self.assertEqual(c.get("/api/vocab/due").json()["reviewed_today"], 1, "cartões distintos")
        md = c.get("/api/vocab/export", params={"format": "markdown"})
        self.assertEqual(md.status_code, 200)
        self.assertTrue(md.headers["content-type"].startswith("text/markdown"))
        text = md.content.decode("utf-8")
        self.assertIn("## 猫", text)
        self.assertIn("- **Tradução:** gato", text)
        self.assertIn("- **Frase:** 猫が いる", text)
        self.assertIn("## 犬", text)

    def test_glossary_csv_roundtrip(self):
        c = self.client()
        c.post("/api/anime/21/glossary", json={"source_term": "先輩", "target_term": "senpai", "note": 'dizer "veterano", sempre'})
        c.post("/api/anime/21/glossary", json={"source_term": "魔法", "target_term": "magia"})
        exp = c.get("/api/anime/21/glossary/export")
        self.assertTrue(exp.headers["content-type"].startswith("text/csv"))
        text = exp.content.decode("utf-8")
        self.assertTrue(text.startswith("﻿source_term,target_term,note"))
        r = c.post("/api/anime/22/glossary/import", json={"csv": text}).json()
        self.assertEqual((r["added"], r["updated"], r["skipped"]), (2, 0, 0))
        got = {g["source_term"]: (g["target_term"], g["note"]) for g in r["items"]}
        self.assertEqual(got["先輩"], ("senpai", 'dizer "veterano", sempre'))
        r = c.post("/api/anime/22/glossary/import", json={"csv": "先輩;sempai;nota\n;vazio\nlinha-solta\n"}).json()
        self.assertEqual((r["added"], r["updated"]), (0, 1))
        self.assertEqual(c.post("/api/anime/22/glossary/import", json={"csv": "  "}).status_code, 400)
        self.assertEqual(c.post("/api/anime/22/glossary/import", json={"csv": "x" * 600_000}).status_code, 400)


class TestLanMode(unittest.TestCase):
    """Modo Celular: opt-in, pareamento por cookie HttpOnly, loopback livre, QR em SVG."""
    LAN_IP = ("192.168.0.50", 50123)

    def setUp(self):
        self.data = TMP / "data-lan"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))
        from hub.server import create_app
        self.app = create_app(anilist_transport=httpx.MockTransport(offline_handler))

    def client(self, remote: bool = False):
        from fastapi.testclient import TestClient
        c = TestClient(self.app, client=self.LAN_IP) if remote else TestClient(self.app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_disabled_by_default_and_blocks_lan(self):
        local = self.client()
        self.assertIs(local.get("/api/config").json()["lan_enabled"], False)
        remote = self.client(remote=True)
        self.assertEqual(remote.get("/api/library").status_code, 403)
        self.assertEqual(remote.get("/pair").status_code, 403)
        self.assertEqual(local.get("/api/library").status_code, 200)   # loopback sem atrito

    def test_pairing_cookie_and_rotation(self):
        local = self.client()
        self.assertTrue(local.post("/api/config", json={"lan_enabled": True}).json()["lan_enabled"])
        remote = self.client(remote=True)
        self.assertEqual(remote.get("/api/library").status_code, 401)
        r = remote.get("/", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/pair"))
        self.assertEqual(remote.get("/pair").status_code, 200)
        r = remote.get("/pair", params={"token": "errado"}, follow_redirects=False)
        self.assertNotIn("set-cookie", r.headers)
        info = local.get("/api/network/info").json()
        token = info["pair_url"].split("token=")[1] if info["pair_url"] else self.app.state.pairing.load()["token"]
        r = remote.get("/pair", params={"token": token}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        self.assertEqual(remote.get("/api/library").status_code, 200)
        # pareado, mas administração continua só no computador
        self.assertEqual(remote.get("/api/network/qr").status_code, 403)
        self.assertEqual(remote.post("/api/config", json={"lan_enabled": False}).status_code, 403)
        rinfo = remote.get("/api/network/info").json()
        self.assertNotIn("pin", rinfo)
        self.assertNotIn("pair_url", rinfo)
        # rotação invalida o pareamento antigo
        self.assertTrue(local.post("/api/network/rotate-token").json()["ok"])
        self.assertEqual(remote.get("/api/library").status_code, 401)

    def test_pin_pairing_and_lockout(self):
        local = self.client()
        local.post("/api/config", json={"lan_enabled": True})
        pin = local.get("/api/network/info").json()["pin"]
        self.assertRegex(pin, r"^\d{6}$")
        remote = self.client(remote=True)
        wrong = "000000" if pin != "000000" else "111111"
        r = remote.post("/pair", content=f"pin={wrong}", follow_redirects=False,
                        headers={"content-type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.headers["location"], "/pair?erro=1")
        self.assertEqual(remote.get("/api/library").status_code, 401)
        r = remote.post("/pair", content=f"pin={pin}", follow_redirects=False,
                        headers={"content-type": "application/x-www-form-urlencoded"})
        self.assertIn("httponly", r.headers["set-cookie"].lower())
        self.assertEqual(remote.get("/api/library").status_code, 200)
        pairing = self.app.state.pairing
        for _ in range(5):
            pairing.check_pin("10.0.0.9", wrong)
        self.assertFalse(pairing.check_pin("10.0.0.9", pin))           # bloqueado mesmo com o PIN certo

    def test_qr_svg_and_info_without_secrets(self):
        local = self.client()
        r = local.get("/api/network/qr")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("image/svg+xml"))
        self.assertTrue(r.text.startswith("<svg"))
        self.assertIn("viewBox", r.text)
        cfgmod_mod = __import__("hub.config", fromlist=["save_config"])
        cfgmod_mod.save_config({"llm": {"keys": {"gemini": "SEGREDO-IA-123456"}},
                                "subtitles": {"opensubtitles_key": "SEGREDO-SUB-123456"}})
        body = local.get("/api/network/info").text
        for secret in ("SEGREDO-IA", "SEGREDO-SUB", "apikey", "api_key"):
            self.assertNotIn(secret, body)
        self.assertNotIn(self.app.state.pairing.load()["token"], local.get("/api/config").text)

    def test_qr_encoder_consistency(self):
        from hub import network as n
        # Reed-Solomon: palavra-código (dados + resto) zera nas raízes α^0..α^(k-1)
        data = list(range(1, 20))
        for deg in (10, 16, 26):
            cw = data + n._rs_remainder(data, n._rs_divisor(deg))
            root = 1
            for _ in range(deg):
                acc = 0
                for b in cw:
                    acc = n._gf_mul(acc, root) ^ b
                self.assertEqual(acc, 0)
                root = n._gf_mul(root, 2)
        m = n.qr_matrix("http://192.168.0.12:18770/pair?token=" + "A" * 32)
        size = len(m)
        self.assertEqual((size - 17) % 4, 0)
        ver = (size - 17) // 4
        self.assertEqual(n._data_codewords(1), 16)        # v1-M: 16 palavras de dados (tabela ISO)
        self.assertEqual(n._data_codewords(5), 86)        # v5-M: 86
        self.assertEqual(n._align_positions(7), [6, 22, 38])
        for cx, cy in ((0, 0), (size - 7, 0), (0, size - 7)):        # finders 7x7 com centro 3x3
            self.assertTrue(all(m[cy][cx + i] and m[cy + 6][cx + i] for i in range(7)))
            self.assertTrue(m[cy + 3][cx + 3] and not m[cy + 1][cx + 1])
        self.assertTrue(m[size - 8][8])                                   # dark module
        bits = sum((1 << i) for i in range(6) if m[i][8])                 # formato (cópia 1, bits 0-5)
        bits |= (m[7][8] << 6) | (m[8][8] << 7) | (m[8][7] << 8)
        bits |= sum((1 << i) for i in range(9, 15) if m[8][14 - i])
        raw = bits ^ 0x5412
        rem = raw >> 10
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        self.assertEqual(rem & 0x3FF, raw & 0x3FF)                        # BCH(15,5) válido
        self.assertEqual(raw >> 13, 0)                                    # ECC nível M
        self.assertLessEqual(ver, 10)


class TestSeanimeUpgrade(unittest.TestCase):
    """Calendário, Descobrir avançado, magnet manual e abertura de pasta restrita a loopback."""

    def setUp(self):
        self.data = TMP / "data-seanime"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def test_schedule_endpoint_month_scope_and_cache(self):
        from datetime import datetime, timezone
        from fastapi.testclient import TestClient
        from hub.server import create_app

        calls: list[dict] = []
        ts_day5 = int(datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc).timestamp())
        ts_day12 = int(datetime(2026, 12, 12, 18, 30, tzinfo=timezone.utc).timestamp())
        m1 = {**SHOW, "id": 101, "isAdult": False, "title": {"romaji": "Anime A", "english": "Anime A", "native": "A"}}
        m2 = {**SHOW, "id": 202, "isAdult": False, "title": {"romaji": "Anime B", "english": "Anime B", "native": "B"}}
        m_adult = {**SHOW, "id": 999, "isAdult": True, "title": {"romaji": "Adult X", "english": "Adult X", "native": "X"}}

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            calls.append(body)
            q = body["query"]
            if "airingSchedules" in q:
                return httpx.Response(200, json={"data": {"Page": {
                    "pageInfo": {"hasNextPage": False, "currentPage": 1},
                    "airingSchedules": [
                        {"id": 1, "episode": 4, "airingAt": ts_day5, "media": m1},
                        {"id": 2, "episode": 9, "airingAt": ts_day12, "media": m2},
                        {"id": 3, "episode": 1, "airingAt": ts_day5, "media": m_adult},
                    ],
                }}})
            if "MediaListCollection" in q:
                return httpx.Response(200, json={"data": {"MediaListCollection": {"lists": [
                    {"name": "Watching", "status": "CURRENT", "entries": [{"status": "CURRENT", "progress": 3, "score": 0, "media": m1}]},
                ]}}})
            return httpx.Response(200, json={"data": {"Page": {"media": [m1, m2]}}})

        app = create_app(anilist_transport=httpx.MockTransport(handler))
        with TestClient(app) as c:
            r1 = c.get("/api/anilist/schedule?year=2026&month=12&scope=all")
            self.assertEqual(r1.status_code, 200)
            d1 = r1.json()
            self.assertIs(d1["cached"], False)
            self.assertIn("2026-12-05", d1["days"])
            self.assertIn("2026-12-12", d1["days"])
            ids = {it["media"]["id"] for it in d1["items"]}
            self.assertEqual(ids, {101, 202})  # isAdult filtrado

            sched_calls = sum(1 for x in calls if "airingSchedules" in x["query"])
            r2 = c.get("/api/anilist/schedule?year=2026&month=12&scope=all")
            self.assertEqual(r2.status_code, 200)
            self.assertIs(r2.json()["cached"], True)
            self.assertEqual(sum(1 for x in calls if "airingSchedules" in x["query"]), sched_calls)

            c.post("/api/config", json={"anilist": {"username": "aluno"}})
            r3 = c.get("/api/anilist/schedule?year=2026&month=12&scope=list")
            self.assertEqual(r3.status_code, 200)
            self.assertEqual([it["media"]["id"] for it in r3.json()["items"]], [101])

            self.assertEqual(c.get("/api/anilist/schedule?year=2026&month=13").status_code, 400)
            self.assertEqual(c.get("/api/anilist/schedule?year=2026&month=12&scope=x").status_code, 400)

    def test_discover_advanced_filters_and_adult_default(self):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        calls: list[dict] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            calls.append(body)
            return httpx.Response(200, json={"data": {"Page": {
                "pageInfo": {"total": 48, "currentPage": 1, "lastPage": 2, "hasNextPage": True, "perPage": 24},
                "media": [{**SHOW, "season": "FALL", "seasonYear": 2023, "averageScore": 91}],
            }}})

        app = create_app(anilist_transport=httpx.MockTransport(handler))
        with TestClient(app) as c:
            url = "/api/anilist/discover?q=frieren&sort=SCORE_DESC&genre=Fantasy&format=TV&season=FALL&year=2023&status=FINISHED&min_score=80&page=1"
            r1 = c.get(url)
            self.assertEqual(r1.status_code, 200)
            d1 = r1.json()
            self.assertTrue(d1["has_next"])
            self.assertEqual(d1["total"], 48)
            self.assertIs(d1["cached"], False)
            v = calls[-1]["variables"]
            self.assertIs(v["isAdult"], False)
            self.assertEqual(v["search"], "frieren")
            self.assertEqual(v["sort"], ["SCORE_DESC"])
            self.assertEqual(v["genre"], "Fantasy")
            self.assertEqual(v["format"], "TV")
            self.assertEqual(v["season"], "FALL")
            self.assertEqual(v["seasonYear"], 2023)
            self.assertEqual(v["status"], "FINISHED")
            self.assertEqual(v["minScore"], 79)

            r2 = c.get(url)
            self.assertEqual(r2.status_code, 200)
            self.assertIs(r2.json()["cached"], True)
            self.assertEqual(len(calls), 1)

            self.assertEqual(c.get("/api/anilist/discover?sort=INVALID").status_code, 400)
            self.assertEqual(c.get("/api/anilist/discover?format=BAD").status_code, 400)
            self.assertEqual(c.get("/api/anilist/discover?season=BAD").status_code, 400)
            self.assertEqual(c.get("/api/anilist/discover?status=BAD").status_code, 400)

    def test_manual_magnet_and_open_downloads_loopback_only(self):
        from fastapi.testclient import TestClient
        from hub import server as srvmod
        from hub.downloaders.aria2 import Aria2RPC

        video = make_video(TMP / "vid-seanime")
        srv = FakeAria2(video, "sekret")
        self.addCleanup(srv.close)
        self.addCleanup(srv.shutdown)
        app = srvmod.create_app(anilist_transport=httpx.MockTransport(offline_handler),
                                aria2_rpc=Aria2RPC(srv.url, "sekret"))

        opened: list[Path] = []
        with mock.patch.object(srvmod, "open_folder_native", side_effect=lambda p: opened.append(p)):
            with TestClient(app) as local:
                # CSP no HTML: sem script/style/on* inline
                html = local.get("/").text
                self.assertNotIn("<script>", html)
                self.assertNotIn("style=", html)
                self.assertNotIn("onclick=", html)

                # Logo oficial (PNG real RGBA) + favicon + paleta Sapphire sem restos de violeta
                logo = local.get("/logo.png")
                self.assertEqual(logo.status_code, 200)
                self.assertTrue(logo.headers["content-type"].startswith("image/png"))
                self.assertTrue(logo.content.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(local.get("/favicon.ico").status_code, 200)
                pair_html = local.get("/pair").text
                self.assertIn("/logo.png", pair_html)
                self.assertNotIn("<script>", pair_html)
                self.assertNotIn("style=", pair_html)
                css_text = local.get("/styles.css").text.lower()
                self.assertNotIn("#6152df", css_text)
                self.assertNotIn("#9f92ff", css_text)
                self.assertIn("#0474c4", css_text)

                # Magnet manual sem título explícito extrai dn
                mag = f"magnet:?xt=urn:btih:{HASH_A}&dn=Anime+Manual+Ep01"
                r = local.post("/api/downloads", json={"uri": mag, "mode": "auto"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["item"]["title"], "Anime Manual Ep01")

                # Anti-SSRF preservado para URLs privadas
                self.assertEqual(local.post("/api/downloads", json={"uri": "http://192.168.1.50/a.torrent"}).status_code, 400)

                # Loopback abre a pasta e nunca vaza caminho local
                op = local.post("/api/system/open-downloads")
                self.assertEqual(op.status_code, 200)
                self.assertEqual(op.json(), {"ok": True})
                self.assertEqual(len(opened), 1)

                # Cliente LAN pareado continua proibido de abrir pasta no host (403)
                local.post("/api/config", json={"lan_enabled": True})
                tok = app.state.pairing.load()["token"]
                with TestClient(app, client=("192.168.0.50", 50123)) as remote:
                    self.assertEqual(remote.get("/logo.png").status_code, 200)
                    self.assertEqual(remote.get("/favicon.ico").status_code, 200)
                    remote.get("/pair", params={"token": tok}, follow_redirects=False)
                    self.assertEqual(remote.post("/api/system/open-downloads").status_code, 403)
                self.assertEqual(len(opened), 1)


RICH_ID = 9100
RICH_MEDIA = {
    "id": RICH_ID, "format": "TV", "status": "FINISHED", "episodes": 4, "duration": 23, "season": "FALL", "seasonYear": 2023,
    "averageScore": 88, "genres": ["Drama"], "synonyms": [], "isAdult": False,
    "title": {"romaji": "Rich Show", "english": "Rich Show", "native": "リッチ"},
    "coverImage": {"extraLarge": "https://s4.anilist.co/c.jpg", "large": "https://s4.anilist.co/c.jpg"},
    "bannerImage": "https://s4.anilist.co/banner.jpg", "description": "d",
    "studios": {"nodes": [{"name": "Studio"}]},
    "relations": {"edges": [{"relationType": "SEQUEL", "node": {
        "id": 9101, "type": "ANIME", "format": "TV", "season": "SPRING", "seasonYear": 2024, "averageScore": 80,
        "title": {"romaji": "Rich Show 2", "english": None}, "coverImage": {"large": "https://s4.anilist.co/r.jpg"}}}]},
    "recommendations": {"nodes": [{"mediaRecommendation": {
        "id": 9102, "format": "TV", "season": "WINTER", "seasonYear": 2022, "averageScore": 85,
        "title": {"romaji": "Reco", "english": None}, "coverImage": {"large": "https://s4.anilist.co/x.jpg"}}}]},
    "characters": {"edges": [
        {"role": "MAIN", "node": {"id": 1, "age": "17", "name": {"full": "Hero One"}, "image": {"large": "https://s4.anilist.co/h-l.png", "medium": "https://s4.anilist.co/h.png"}}},
        {"role": "SUPPORTING", "node": {"id": 2, "age": None, "name": {"full": "Evil Tracker"}, "image": {"medium": "https://evil.example/t.png"}}},
        {"role": "SUPPORTING", "node": {"id": 3, "age": None, "name": {"full": "Only Medium"}, "image": {"medium": "https://s4.anilist.co/m.png"}}}]},
    "streamingEpisodes": [
        {"title": "Episode 2 - Streaming Two", "thumbnail": "https://artworks.thetvdb.com/s2.jpg"},
        {"title": "Episode 3 - Streaming Three", "thumbnail": "https://evil.example/s3.jpg"}],
}
ANIZIP_BODY = {"episodes": {
    "1": {"title": {"en": "The Beginning", "x-jat": "Hajimari"}, "overview": "Sinopse do primeiro.", "image": "https://image.tmdb.org/t/p/e1.jpg",
          "length": 24, "airDate": "2023-09-29"},
    "2": {"title": {"x-jat": "Futatsume"}, "summary": "Segundo.", "image": "https://evil.example/e2.jpg", "runtime": "25m"},
    "S1": {"title": {"en": "Especial"}}}}


def rich_anilist(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    if "Media(id" in body["query"]:
        return httpx.Response(200, json={"data": {"Media": RICH_MEDIA}})
    return httpx.Response(200, json={"data": {"Page": {"media": []}}})


class TestRichMediaPage(unittest.TestCase):
    """Personagens, relacionados, recomendações e episódios enriquecidos (AniList + AniZip, 100% offline)."""

    def setUp(self):
        self.data = TMP / "data-rich"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))
        self.zip_calls: list = []

    def client(self, zip_handler):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        def counting(req):
            self.zip_calls.append(req)
            return zip_handler(req)
        app = create_app(anilist_transport=httpx.MockTransport(rich_anilist),
                         anizip_transport=httpx.MockTransport(counting))
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_details_have_characters_relations_recommendations(self):
        c = self.client(lambda req: httpx.Response(200, json=ANIZIP_BODY))
        m = c.get(f"/api/media/{RICH_ID}").json()["media"]
        chars = m["characters"]["edges"]
        self.assertEqual([(e["role"], e["node"]["name"]["full"]) for e in chars], [("MAIN", "Hero One"), ("SUPPORTING", "Evil Tracker"), ("SUPPORTING", "Only Medium")])
        self.assertEqual(chars[0]["node"]["image"]["medium"], "https://s4.anilist.co/h.png")
        self.assertIsNone(chars[1]["node"]["image"]["medium"], "host fora da lista não passa")
        self.assertEqual(chars[0]["node"]["image"]["url"], "https://s4.anilist.co/h-l.png", "large tem prioridade")
        self.assertIsNone(chars[1]["node"]["image"]["url"])
        self.assertEqual(chars[2]["node"]["image"]["url"], "https://s4.anilist.co/m.png", "fallback para medium")
        self.assertEqual(m["relations"]["edges"][0]["relationType"], "SEQUEL")
        self.assertEqual(m["relations"]["edges"][0]["node"]["seasonYear"], 2024)
        self.assertEqual(m["recommendations"]["nodes"][0]["mediaRecommendation"]["id"], 9102)

    def test_episodes_enriched_with_anizip(self):
        c = self.client(lambda req: httpx.Response(200, json=ANIZIP_BODY))
        r = c.get(f"/api/media/{RICH_ID}/episodes")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual((d["total"], d["anizip"], len(d["items"])), (4, True, 4))
        e1, e2, e3, e4 = d["items"]
        self.assertEqual((e1["title"], e1["summary"], e1["duration"], e1["air_date"], e1["source"]),
                         ("The Beginning", "Sinopse do primeiro.", 24, "2023-09-29", "anizip"))
        self.assertEqual(e1["image"], "https://image.tmdb.org/t/p/e1.jpg")
        self.assertEqual((e2["title"], e2["duration"]), ("Futatsume", 25))
        self.assertEqual(e2["image"], "https://artworks.thetvdb.com/s2.jpg", "imagem de host não confiável cai para o streamingEpisodes")
        self.assertEqual((e3["title"], e3["source"], e3["duration"]), ("Streaming Three", "streaming", 23))
        self.assertEqual((e4["source"], e4["image"], e4["duration"]), ("fallback", "https://s4.anilist.co/banner.jpg", 23))
        c.get(f"/api/media/{RICH_ID}/episodes")
        self.assertEqual(len(self.zip_calls), 1, "AniZip em cache")
        self.assertEqual(self.zip_calls[0].url.params["anilist_id"], str(RICH_ID))

    def test_anizip_failure_falls_back_silently(self):
        for name, handler in (("erro de rede", lambda req: (_ for _ in ()).throw(httpx.ConnectError("x", request=req))),
                              ("timeout", lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("t", request=req))),
                              ("HTTP 500", lambda req: httpx.Response(500)),
                              ("lixo", lambda req: httpx.Response(200, content=b"<html>"))):
            with self.subTest(name):
                self.zip_calls.clear()
                c = self.client(handler)
                r = c.get(f"/api/media/{RICH_ID}/episodes")
                self.assertEqual(r.status_code, 200)
                d = r.json()
                self.assertEqual((d["total"], d["anizip"]), (4, False))
                self.assertEqual([i["number"] for i in d["items"]], [1, 2, 3, 4])
                self.assertEqual(d["items"][1]["title"], "Streaming Two")
                self.assertEqual(d["items"][0]["image"], "https://s4.anilist.co/banner.jpg")
                self.assertEqual(c.get(f"/api/media/{RICH_ID}").status_code, 200)

    def test_airing_without_anizip_uses_next_airing_episode(self):
        """Obra em exibição (episodes = null) sem AniZip nem streamingEpisodes: total = nextAiringEpisode - 1."""
        with mock.patch.dict(RICH_MEDIA, {"episodes": None, "status": "RELEASING", "streamingEpisodes": [],
                                          "nextAiringEpisode": {"episode": 7, "airingAt": 1900000000}}):
            c = self.client(lambda req: httpx.Response(404))
            d = c.get(f"/api/media/{RICH_ID}/episodes").json()
        self.assertEqual((d["total"], d["anizip"]), (6, False))
        self.assertEqual([i["number"] for i in d["items"]], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(i["source"] == "fallback" and i["image"] for i in d["items"]))

    def test_episode_grid_frontend_has_no_out_of_scope_refs(self):
        """Regressão: renderEpisodeGrid usava `d.watched_episodes` (ReferenceError → "Não foi possível carregar")."""
        src = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        start = src.index("async function renderEpisodeGrid(")
        body = src[start:src.index("\n}\n", start)]
        self.assertIsNone(re.search(r"(?<![\w.])d\.\w", body), "renderEpisodeGrid não pode usar `d` do chamador")
        self.assertIn("fallbackEpisodes(m, files)", body, "sem metadados, monta a lista pelo AniList")
        self.assertIn("nextAiringEpisode", src[src.index("function knownEpisodeTotal("):start])
        self.assertIn("d.watched_episodes, epCount", src)

    def test_selected_episode_chip_contrast_rule(self):
        """Chip selecionado vence o `.epb` do tema escuro e usa --on-brand (nunca #FFF fixo)."""
        css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('html[data-theme]:not([data-app-mode="cinema"]) .epb.sel', css)
        self.assertNotRegex(css, r'html\[data-theme="light"\] \.epb\.sel \{[^}]*color: #FFFFFF')
        self.assertRegex(css, r":root[^{]*\{[^}]*--on-brand: #fff")

    def test_episode_images_mirror_and_cascade(self):
        from hub.imghosts import normalize_img, safe_img
        self.assertEqual(normalize_img("https://artworks.thetvdb.com/banners/v4/episode/1/a.jpg"),
                         "https://thetvdb.com/banners/v4/episode/1/a.jpg")
        self.assertEqual(safe_img("http://img1.ak.crunchyroll.com/i/x.jpg"), "https://img1.ak.crunchyroll.com/i/x.jpg")
        self.assertIsNone(safe_img("http://evil.example/x.jpg"))
        self.assertIsNone(safe_img("https://thetvdb.com:8443/banners/x.jpg"), "porta fora do padrão não passa")
        body = {"episodes": {"1": {"title": {"en": "Um"}, "image": "https://artworks.thetvdb.com/banners/episodes/1/1.jpg"}}}
        c = self.client(lambda req: httpx.Response(200, json=body))
        e1 = c.get(f"/api/media/{RICH_ID}/episodes").json()["items"][0]
        self.assertEqual(e1["image"], "https://thetvdb.com/banners/episodes/1/1.jpg", "espelho alcançável primeiro")
        self.assertEqual(e1["images"], ["https://thetvdb.com/banners/episodes/1/1.jpg",
                                        "https://artworks.thetvdb.com/banners/episodes/1/1.jpg",
                                        "https://s4.anilist.co/banner.jpg"], "cascata termina no banner da obra")

    def test_csp_allows_only_trusted_image_hosts(self):
        c = self.client(lambda req: httpx.Response(200, json=ANIZIP_BODY))
        csp = c.get("/").headers["content-security-policy"]
        img = next(p for p in csp.split(";") if "img-src" in p)
        for host in ("s4.anilist.co", "image.tmdb.org", "artworks.thetvdb.com", "thetvdb.com", "media.kitsu.app", "media.kitsu.io",
                     "cdn.myanimelist.net", "img1.ak.crunchyroll.com", "static.crunchyroll.com", "simkl.in", "m.media-amazon.com"):
            self.assertIn(f"https://{host}", img)
        self.assertNotIn(" https: ", img + " ")
        self.assertIn("script-src 'self';", csp)


class TestPlayerOnboarding(unittest.TestCase):
    """Preferências do player, onboarding, capítulos e fila de episódios."""

    STDERR = """Input #0, matroska,webm, from 'x.mkv':
  Duration: 00:01:40.00, start: 0.000000, bitrate: 100 kb/s
  Chapters:
    Chapter #0:0: start 0.000000, end 10.000000
      Metadata:
        title           : OP
    Chapter #0:1: start 10.000000, end 90.000000
      Metadata:
        title           : Episode
    Chapter #0:2: start 90.000000, end 100.000000
      Metadata:
        title           : Ending
  Stream #0:0: Video: h264, yuv420p, 160x120
  Stream #0:1(jpn): Audio: aac, 44100 Hz
"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old = os.environ.get("AIYORI_HUB_DATA")
        os.environ["AIYORI_HUB_DATA"] = str(self.tmp / "data")

    def tearDown(self):
        os.environ["AIYORI_HUB_DATA"] = self.old or ""
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        c = TestClient(create_app(anilist_transport=httpx.MockTransport(anilist_handler([]))))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_onboarding_default_new_install(self):
        cfg = self.client().get("/api/config").json()
        self.assertIs(cfg["onboardingCompleted"], False)
        self.assertIs(cfg["is_local"], True)
        self.assertEqual(cfg["player"]["skip_mode"], "button")
        self.assertIs(cfg["player"]["auto_next"], False)
        self.assertEqual(cfg["appearance"]["accent"], "sapphire")

    def test_onboarding_existing_config_is_completed(self):
        d = self.tmp / "data"
        d.mkdir(parents=True)
        (d / "config.json").write_text(json.dumps({"library": {"paths": ["C:/x"], "default_added": True},
                                                    "player": {"student_mode": False}}), encoding="utf-8")
        cfg = self.client().get("/api/config").json()
        self.assertIs(cfg["onboardingCompleted"], True)
        self.assertEqual(cfg["library"]["paths"], ["C:/x"])
        self.assertIs(cfg["player"]["student_mode"], False)
        self.assertIs(cfg["player"]["auto_play"], True)

    def test_player_prefs_validation(self):
        c = self.client()
        for bad in ({"player": {"speed": 9}}, {"player": {"speed": True}}, {"player": {"skip_mode": "x"}},
                    {"player": {"visual_profile": "x"}}, {"player": []}, {"appearance": {"accent": "red;}"}}):
            self.assertEqual(c.post("/api/config", json=bad).status_code, 400, bad)
        r = c.post("/api/config", json={"player": {"skip_mode": "auto", "speed": 1.5}, "onboardingCompleted": True})
        self.assertEqual(r.status_code, 200)
        cfg = r.json()
        self.assertEqual((cfg["player"]["skip_mode"], cfg["player"]["speed"], cfg["player"]["invert"]),
                         ("auto", 1.5, True))
        self.assertIs(cfg["onboardingCompleted"], True)

    def test_corrupt_or_empty_config_is_not_a_new_install(self):
        from hub import config as cfgmod
        d = self.tmp / "data"
        d.mkdir(parents=True)
        for content in ("{}", "{trunc", "", "[]"):
            (d / "config.json").write_text(content, encoding="utf-8")
            self.assertIs(cfgmod.load_config()["onboardingCompleted"], True, repr(content))

    def test_player_post_marks_legacy_migration_done(self):
        c = self.client()
        self.assertIs(c.get("/api/config").json()["player"]["migrated"], False)
        c.post("/api/config", json={"onboardingCompleted": True})
        self.assertIs(c.get("/api/config").json()["player"]["migrated"], False)
        c.post("/api/config", json={"player": {"speed": 1.25}})
        self.assertIs(c.get("/api/config").json()["player"]["migrated"], True)

    def test_files_siblings(self):
        db = Database(self.tmp / "q.db")
        self.addCleanup(db.close)
        for path, media_id, name in (("a1", 7, "A"), ("a2", 7, "B"), ("b1", None, "A"), ("b2", None, "A"), ("c", None, "C")):
            (self.tmp / path).write_bytes(b"x")
            fid = db.file_upsert(Path(self.tmp / path), {"title": name, "episode": 1, "season": 1, "group": "", "resolution": ""})
            if media_id:
                db._exec("UPDATE files SET media_id=? WHERE id=?", (media_id, fid))
        names = lambda rows: sorted(Path(r["path"]).name for r in rows)
        self.assertEqual(names(db.files_siblings(7, "A")), ["a1", "a2"])
        self.assertEqual(names(db.files_siblings(None, "A")), ["b1", "b2"])

    def test_parse_probe_chapters(self):
        pr = media.parse_probe(self.STDERR)
        self.assertEqual([(c["kind"], c["title"], c["start"], c["end"]) for c in pr.chapters],
                         [("op", "OP", 0.0, 10.0), ("episode", "Episode", 10.0, 90.0), ("ed", "Ending", 90.0, 100.0)])
        self.assertEqual([t.title for t in pr.video + pr.audio], ["", ""])

    def test_chapters_normalized(self):
        raw = [{"start": 50, "end": 500, "title": "B"}, {"start": 0, "end": 60, "title": "Opening"},
               {"start": 200, "end": 210, "title": "fora"}]
        got = media.normalize_chapters(raw, 100)
        self.assertEqual([(c["start"], c["end"]) for c in got], [(0, 50), (50, 100)])
        self.assertEqual(media.normalize_chapters([{"start": 0, "end": 100, "title": "x"}], 100), [],
                         "um capítulo só não segmenta a barra")
        self.assertEqual(media.chapter_kind("Episode"), "episode", "'Ed' dentro de palavra não é encerramento")
        self.assertEqual(media.chapter_kind("Prologue"), "episode")
        self.assertEqual(media.chapter_kind("ED2"), "ed")

    def test_file_info_queue(self):
        lib = self.tmp / "lib" / "Test Show"
        first = make_video(lib)
        shutil.copy(first, lib / "[Grp] Test Show - 04 (1080p).mkv")
        c = self.client()
        c.post("/api/config", json={"library": {"paths": [str(self.tmp / "lib")]}})
        c.post("/api/library/scan")
        files = c.get("/api/library").json()["entries"][0]["files"]
        fid = next(f["id"] for f in files if f["episode"] == 3)
        info = c.get(f"/api/files/{fid}").json()
        self.assertEqual([(q["episode"], q["current"]) for q in info["queue"]], [(3, True), (4, False)])
        self.assertEqual(info["chapters"], [])
        self.assertNotIn(str(self.tmp), json.dumps(info))
        self.assertEqual([q["watched"] for q in info["queue"]], [False, False])
        c.post("/api/progress", json={"file_id": fid, "position": 95, "duration": 100})
        info = c.get(f"/api/files/{fid}").json()
        self.assertEqual([(q["episode"], q["watched"]) for q in info["queue"]], [(3, True), (4, False)])

    def test_onboarding_assets_served_without_inline_script(self):
        c = self.client()
        page = c.get("/").text
        for name in ("prefs.js", "playerbar.js", "player-menu.js", "onboarding.js", "player.css", "onboarding.css"):
            self.assertIn(f"/{name}", page)
            self.assertEqual(c.get(f"/{name}").status_code, 200, name)
        self.assertNotIn("<script>", page)
        self.assertNotIn(" style=", page)


class TestV1ReleaseFeatures(unittest.TestCase):
    def setUp(self):
        self.data = TMP / "data-v1"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def make_app_client(self, anilist_transport=None, tts_service=None):
        from fastapi.testclient import TestClient
        from hub.server import create_app
        app = create_app(
            anilist_transport=anilist_transport or httpx.MockTransport(offline_handler),
            tts_service=tts_service,
        )
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return app, c

    def test_aria2_cancel_removes_only_partial_inside_dest_dir(self):
        from hub.downloaders.pipeline import DownloadManager
        dest = TMP / "cancel-dest"
        outside = TMP / "cancel-outside.mkv"
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        part = dest / "Ep01.mkv"
        part_aria = dest / "Ep01.mkv.aria2"
        done = dest / "Ep02.mkv"
        part.write_bytes(b"partial")
        part_aria.write_bytes(b"ctrl")
        done.write_bytes(b"complete")
        outside.write_bytes(b"keep-me")

        class StubRPC:
            async def get_files(self, gid):
                return [
                    {"path": str(part), "completedLength": "10", "length": "100"},
                    {"path": str(done), "completedLength": "100", "length": "100"},
                    {"path": str(outside), "completedLength": "5", "length": "100"},
                ]

            async def remove(self, gid):
                return "OK"

            async def remove_result(self, gid):
                return "OK"

        async def _rpc():
            return StubRPC()

        db = Database(TMP / "cancel.db")
        self.addCleanup(db.close)
        mgr = DownloadManager(db, _rpc, None, lambda: None, lambda: None, lambda: True)
        row = db.dl_insert({"source_uri": "magnet:?xt=urn:btih:123", "dest_dir": str(dest),
                            "status": "downloading", "gid": "g1", "title": "Test"})
        res = run(mgr.cancel(row["id"]))
        self.assertEqual(res["status"], "canceled")
        self.assertFalse(part.exists())
        self.assertFalse(part_aria.exists())
        self.assertTrue(done.exists())
        self.assertTrue(outside.exists())

    def test_calendar_stale_cache_warning_offline(self):
        app, c = self.make_app_client()
        now_ts = int(time.time())
        dt = time.gmtime(now_ts)
        key = f"sched:{dt.tm_year:04d}-{dt.tm_mon:02d}"
        sample = [{"id": 1, "episode": 7, "airingAt": now_ts - 60,
                   "media": {**SHOW, "id": 999, "coverImage": {"large": None, "color": "#3366CC"}}}]
        app.state.db.cache_put(key, sample)
        r = c.get(f"/api/anilist/schedule?year={dt.tm_year}&month={dt.tm_mon}")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["cached"])
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["episode"], 7)

    def test_tts_voices_catalog_all_languages_and_extensible(self):
        from hub.standalone_engine import LANG_NAMES
        from hub.tts_voices import VOICE_CATALOG, find_voice, list_catalog, normalize_lang
        for lang in LANG_NAMES:
            self.assertIn(lang, VOICE_CATALOG)
            entry = list_catalog(lang)
            self.assertGreaterEqual(len(entry["voices"]), 4)
            for v in entry["voices"]:
                self.assertTrue(v["id"] and v["label"] and v["sample_text"])
        self.assertEqual(normalize_lang("ja-JP"), "ja")
        self.assertEqual(normalize_lang("pt_BR"), "pt-BR")
        lang_code, _, v = find_voice("en", "en-GB-SoniaNeural")
        self.assertEqual((lang_code, v["id"]), ("en", "en-GB-SoniaNeural"))

    def test_tts_lru_cache_cascade_fallback_and_config(self):
        from hub import config as cfgmod
        from hub.tts import TTSService

        class FakeTTS(TTSService):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.edge_ok = True
                self.kokoro_ok = False
                self.calls = []

            def kokoro_ready(self) -> bool:
                return self.kokoro_ok

            async def _synth_edge(self, text: str, voice_id: str, speed: float) -> bytes:
                self.calls.append(("edge", voice_id, speed, text))
                if not self.edge_ok:
                    raise RuntimeError("edge offline")
                return b"ID3-MP3-" + text.encode("utf-8")

            def _synth_kokoro_sync(self, text: str, kokoro_voice: str, kokoro_lang: str, speed: float) -> bytes:
                self.calls.append(("kokoro", kokoro_voice, speed, text))
                if not self.kokoro_ok:
                    raise RuntimeError("kokoro off")
                return b"RIFF-WAV-" + text.encode("utf-8")

        tts = FakeTTS(self.data / "cache" / "tts", self.data / "models" / "kokoro", cfgmod.load_config)
        app, c = self.make_app_client(tts_service=tts)

        # Config validation + persistence
        self.assertEqual(c.post("/api/config", json={"tts": {"speed": 2.5}}).status_code, 400)
        self.assertEqual(c.post("/api/config", json={"tts": {"engine": "invalid"}}).status_code, 400)
        r = c.post("/api/config", json={"tts": {"engine": "edge", "speed": 1.15, "voices": {"ja": "ja-JP-KeitaNeural"}, "fallback": True}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["tts"]["voices"]["ja"], "ja-JP-KeitaNeural")

        # Edge speak + cache hit
        sp1 = c.post("/api/tts/speak", json={"text": "hello", "lang": "en"})
        self.assertEqual(sp1.status_code, 200)
        self.assertEqual(sp1.headers["x-tts-engine"], "edge")
        sp2 = c.post("/api/tts/speak", json={"text": "hello", "lang": "en"})
        self.assertEqual(sp2.status_code, 200)
        self.assertEqual(len(tts.calls), 1, "2a chamada deve vir do cache em disco")

        # Cascade: edge falha -> kokoro pronto assume
        tts.edge_ok = False
        tts.kokoro_ok = True
        sp3 = c.post("/api/tts/speak", json={"text": "world", "lang": "en"})
        self.assertEqual(sp3.status_code, 200)
        self.assertEqual(sp3.headers["x-tts-engine"], "kokoro")

        # Ambos falham -> 503 {"fallback": "browser"}
        tts.kokoro_ok = False
        sp4 = c.post("/api/tts/speak", json={"text": "fallback", "lang": "en"})
        self.assertEqual(sp4.status_code, 503)
        self.assertEqual(sp4.json()["fallback"], "browser")

        # Preview + cache clear + LRU eviction
        tts.edge_ok = True
        pv = c.post("/api/tts/preview", json={"lang": "ja"})
        self.assertEqual(pv.status_code, 200)
        self.assertEqual(c.delete("/api/tts/cache").status_code, 200)
        self.assertEqual(tts.cache_stats()["files"], 0)

        tts._cache_put("edge", "v", 1.0, "old", b"x" * (6 * 1024 * 1024))
        old_p = next(tts.cache_dir.glob("*.mp3"))
        os.utime(old_p, (1000, 1000))
        tts._cache_put("edge", "v", 1.0, "new", b"y" * (6 * 1024 * 1024))
        c.post("/api/config", json={"tts": {"cache_max_mb": 10}})
        tts._enforce_cache_limit()
        self.assertFalse(old_p.exists(), "entrada mais antiga deve sair no LRU")

    def test_study_review_log_streak_and_accuracy(self):
        db = Database(TMP / "stats.db")
        self.addCleanup(db.close)
        c1 = db.vocab_save({"termo": "猫", "traducao": "gato"})
        c2 = db.vocab_save({"termo": "犬", "traducao": "cão"})
        day = 86400
        now = 1_700_000_000.0
        # 2 dias atrás, ontem e hoje -> streak = 3; 3 acertos + 1 erro -> 75%
        db.vocab_review(c1["id"], "good", now=now - 2 * day)
        db.vocab_review(c1["id"], "again", now=now - day)
        db.vocab_review(c1["id"], "good", now=now)
        db.vocab_review(c2["id"], "easy", now=now)
        # Simula cartão dominado (>= 14 dias)
        db._exec("UPDATE vocab SET interval_days=14 WHERE id=?", (c2["id"],))
        st = db.vocab_stats(now=now)
        self.assertEqual(st["streak_days"], 3)
        self.assertEqual(st["accuracy_pct"], 75)
        self.assertEqual(st["reviewed_today"], 2)
        self.assertEqual(st["mastered"], 1)
        self.assertEqual(st["total_cards"], 2)

    def prewarm_library(self, name):
        lib = TMP / name
        shutil.rmtree(lib, ignore_errors=True)
        raw = make_video(lib)
        ep1 = lib / "Show - 01.mkv"
        raw.rename(ep1)
        shutil.copy(ep1, lib / "Show - 02.mkv")
        app, c = self.make_app_client()
        c.post("/api/config", json={"library": {"paths": [str(lib)]}, "player": {"prewarm_next": True}})
        c.post("/api/library/scan")
        files = sorted(app.state.db.files_all(), key=lambda x: x["episode"] or 0)
        app.state.prewarm.poll = 0.05
        return app, c, files[0]["id"], files[1]["id"]

    def prewarm_wait(self, c, fid, states, timeout=20.0):
        end = time.time() + timeout
        while time.time() < end:
            st = c.get(f"/api/player/prewarm/status?file_id={fid}").json()
            if st["state"] in states:
                return st
            time.sleep(0.05)
        self.fail(f"pré-preparo não chegou em {states}: {st}")

    def test_prewarm_flag_persists_and_blocks(self):
        app, c, _, f2 = self.prewarm_library("lib-pw-flag")
        r = c.post("/api/config", json={"player": {"prewarm_next": False}})
        self.assertFalse(r.json()["player"]["prewarm_next"])
        self.assertEqual(c.post("/api/player/prewarm", json={"file_id": f2}).json()["state"], "disabled")
        self.assertEqual(app.state.jobs.jobs, {})

    def test_prewarm_prepares_video_and_subtitles_with_caps(self):
        app, c, _, f2 = self.prewarm_library("lib-pw-full")

        def fake_ffmpeg(jobs_self, key, args, duration, timeout=0):
            Path(args[-1]).write_bytes(b"mp4")

        seen = []
        with mock.patch.object(media, "play_mode", side_effect=lambda p, pr, a=None, caps=None: seen.append(caps) or "remux"), \
             mock.patch.object(media.PrepareJobs, "_ffmpeg", fake_ffmpeg):
            c.post("/api/player/prewarm", json={"file_id": f2, "caps": "h264,hevc"})
            self.prewarm_wait(c, f2, ("ready",))
            self.assertIn("hevc", seen[0])
            self.assertEqual(c.post(f"/api/files/{f2}/prepare?caps=h264,hevc").json()["state"], "ready")
        subs = [t for t in c.get(f"/api/files/{f2}").json()["subtitles"] if t["text"] and t["kind"] == "embedded"]
        for t in subs:
            self.assertIsNotNone(app.state.db.cues_get(f2, t["key"], "orig"))

    def test_prewarm_join_reuses_job_and_blocks_hls_duplicate(self):
        app, c, _, f2 = self.prewarm_library("lib-pw-join")
        gate, calls = threading.Event(), []

        def slow(jobs_self, key, args, duration, timeout=0):
            calls.append(key)
            gate.wait(10)
            Path(args[-1]).write_bytes(b"mp4")

        with mock.patch.object(media, "play_mode", return_value="transcode"), \
             mock.patch.object(media, "detect_encoder", return_value=media.CPU_ENCODER), \
             mock.patch.object(media.PrepareJobs, "_ffmpeg", slow):
            c.post("/api/player/prewarm", json={"file_id": f2})
            self.prewarm_wait(c, f2, ("video",))
            while not calls:                    # o job já zerou o percentual ao iniciar
                time.sleep(0.01)
            app.state.jobs._update(app.state.prewarm.key, percent=90)            # quase pronto: vale o join
            self.assertEqual(c.post(f"/api/files/{f2}/hls/start").status_code, 409)
            self.assertEqual(c.post(f"/api/files/{f2}/prepare").json()["state"], "working")
            # o player assumiu: cancelar o pré-preparo não derruba o job
            c.post(f"/api/player/prewarm/cancel?file_id={f2}")
            self.assertTrue(app.state.jobs.working())
            gate.set()
            wait_job(app.state.jobs, calls[0])
        self.assertEqual(len(calls), 1, "o join não pode duplicar o FFmpeg")

    def test_prewarm_join_threshold_vs_hls_discard(self):
        app, c, _, f2 = self.prewarm_library("lib-pw-hls")
        jobs, gate, calls = app.state.jobs, threading.Event(), []

        def slow(jobs_self, key, args, duration, timeout=0):
            calls.append(key)
            gate.wait(10)
            raise RuntimeError("morto")

        with mock.patch.object(media, "play_mode", return_value="transcode"),              mock.patch.object(media, "detect_encoder", return_value=media.CPU_ENCODER),              mock.patch.object(media.PrepareJobs, "_ffmpeg", slow),              mock.patch.object(app.state.hls, "_spawn") as spawn:
            c.post("/api/player/prewarm", json={"file_id": f2})
            self.prewarm_wait(c, f2, ("video",))
            while not calls:                    # o job já zerou o percentual ao iniciar
                time.sleep(0.01)
            key = app.state.prewarm.key
            # quase pronto (por percentual ou por tempo restante) → join
            for fields in ({"percent": 80, "speed": "0.1x"}, {"percent": 50, "speed": "100x"}):
                jobs._update(key, **fields)
                self.assertEqual(c.post(f"/api/files/{f2}/hls/start").status_code, 409)
                self.assertTrue(jobs.working())
            # remux nunca é descartado
            jobs._update(key, percent=1, speed="", mode="remux")
            self.assertFalse(jobs.discard_slow_background(key, 600))
            # transcode longe do fim → descarta o MP4 e abre HLS
            jobs._update(key, percent=79, speed="0.001x", mode="transcode")
            self.assertEqual(c.post(f"/api/files/{f2}/hls/start").status_code, 200)
            spawn.assert_called_once()
            gate.set()
            self.prewarm_wait(c, f2, ("ready",))       # legendas seguem; o MP4 não é recriado
        self.assertEqual(len(calls), 1)
        self.assertIsNone(jobs.status(key))
        for t in c.get(f"/api/files/{f2}").json()["subtitles"]:
            if t["text"] and t["kind"] == "embedded":
                self.assertIsNotNone(app.state.db.cues_get(f2, t["key"], "orig"))

    def test_prewarm_cancel_only_kills_background_job(self):
        app, c, f1, f2 = self.prewarm_library("lib-pw-cancel")
        gate, calls = threading.Event(), []

        def slow(jobs_self, key, args, duration, timeout=0):
            calls.append(key)
            gate.wait(10)
            raise RuntimeError("morto")

        current = app.state.jobs.out_dir / f"{f1}-ad.mp4"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"atual")
        with mock.patch.object(media, "play_mode", return_value="transcode"), \
             mock.patch.object(media, "detect_encoder", return_value=media.CPU_ENCODER), \
             mock.patch.object(media.PrepareJobs, "_ffmpeg", slow):
            c.post("/api/player/prewarm", json={"file_id": f2})
            self.prewarm_wait(c, f2, ("video",))
            self.assertTrue(c.post(f"/api/player/prewarm/cancel?file_id={f2}").json()["cancelled"])
            self.assertFalse(app.state.jobs.working())
            gate.set()
            time.sleep(0.2)
        self.assertEqual(len(calls), 1, "cancelado não pode cair na próxima etapa da cascata")
        self.assertTrue(current.exists())

    def test_prewarm_legacy_flag_migrates(self):
        _, c = self.make_app_client()
        path = config.data_dir() / "config.json"
        path.write_text(json.dumps({"preprepare_next_episode": False}), encoding="utf-8")
        self.assertFalse(config.load_config()["player"]["prewarm_next"])
        path.unlink()

    def test_shortcuts_config_persistence_and_validation(self):
        _, c = self.make_app_client()
        self.assertEqual(c.post("/api/config", json={"shortcuts": {"bad-key!": "R"}}).status_code, 400)
        r = c.post("/api/config", json={"shortcuts": {"repeat": "T", "shadowing": "Alt+S"}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["shortcuts"], {"repeat": "T", "shadowing": "Alt+S"})

    def test_favorites_notifications_without_extra_network_and_ui_langs(self):
        app, c = self.make_app_client()  # anilist_transport falha se tentar rede!
        now_ts = int(time.time())
        dt = time.gmtime(now_ts)
        app.state.db.media_put({**SHOW, "id": 555, "coverImage": {"large": "https://s4.anilist.co/file/x.jpg", "color": "#2255AA"}})
        app.state.db.cache_put(f"sched:{dt.tm_year:04d}-{dt.tm_mon:02d}", [
            {"id": 10, "episode": 4, "airingAt": now_ts - 120, "media": {**SHOW, "id": 555}},
            {"id": 11, "episode": 5, "airingAt": now_ts + 3600, "media": {**SHOW, "id": 555}},
        ])
        add = c.post("/api/favorites/555", json={"last_seen_ep": 3})
        self.assertEqual(add.status_code, 200)
        notif = c.get("/api/favorites/notifications").json()
        self.assertEqual(notif["count"], 1)
        self.assertEqual(notif["items"][0]["episode"], 4)
        c.post("/api/favorites/555/seen", json={"episode": 4})
        self.assertEqual(c.get("/api/favorites/notifications").json()["count"], 0)
        self.assertEqual(c.delete("/api/favorites/555").status_code, 200)

        # Idiomas es e ja aceitos + /pair renderiza nos 4 idiomas
        for lang, marker in (("pt-BR", "Parear com o Aiyori Hub"), ("en", "Pair with Aiyori Hub"),
                             ("es", "Vincular con Aiyori Hub"), ("ja", "Aiyori Hub と連携")):
            self.assertEqual(c.post("/api/config", json={"ui_language": lang}).status_code, 200)
            html = c.get("/pair").text
            self.assertIn(marker, html)
            self.assertNotIn("{{", html)
            self.assertNotIn("<script>", html)

    def test_pwa_manifest_valid_and_served(self):
        _, c = self.make_app_client()
        r = c.get("/manifest.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("manifest+json", r.headers["content-type"])
        m = r.json()
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(m["theme_color"], "#0E111B")
        for ico in m["icons"]:
            path = ROOT / "web" / ico["src"].lstrip("/")
            self.assertTrue(path.is_file(), ico["src"])
            self.assertEqual(c.get(ico["src"]).status_code, 200)
        html = c.get("/").text
        self.assertIn('rel="manifest" href="/manifest.json"', html)

    def test_external_player_commands_ipc_and_endpoints(self):
        from hub import external_player as extmod
        # 1. Montagem segura de comandos sem shell=True
        sub1 = TMP / "a.orig.srt"
        sub2 = TMP / "a.tr.srt"
        cmd_mpv = extmod.build_command("mpv", r"C:\mpv\mpv.exe", r"D:\ep 01.mkv",
                                       sub_files=[sub1, sub2], start_sec=120,
                                       extra_args='--fullscreen --sub-font="Google Sans"',
                                       ipc_pipe=r"\\.\pipe\aiyori-mpv-1")
        self.assertEqual(cmd_mpv[0], r"C:\mpv\mpv.exe")
        self.assertIn(r"--input-ipc-server=\\.\pipe\aiyori-mpv-1", cmd_mpv)
        self.assertIn(f"--sub-file={sub1}", cmd_mpv)
        self.assertIn(f"--secondary-sub-file={sub2}", cmd_mpv)
        self.assertIn("--start=120", cmd_mpv)
        self.assertIn("--sub-font=Google Sans", cmd_mpv)

        cmd_vlc = extmod.build_command("vlc", "vlc.exe", "v.mkv", sub_files=[sub1], start_sec=45)
        self.assertEqual(cmd_vlc[:4], ["vlc.exe", "v.mkv", "--start-time=45", f"--sub-file={sub1}"])

        cmd_mpc = extmod.build_command("mpchc", "mpc-hc64.exe", "v.mkv", sub_files=[sub1], start_sec=12)
        self.assertEqual(cmd_mpc, ["mpc-hc64.exe", "v.mkv", "/sub", str(sub1), "/start", "12000"])

        # 2. Exportação SRT + parsing JSON IPC do MPV
        srt_dir = TMP / "ext-subs"
        exported = extmod.export_cues_to_srt([{"start": 1.0, "end": 3.5, "text": "hello", "tr": "olá"}], srt_dir, "f1")
        self.assertEqual(len(exported), 2)
        self.assertIn("00:00:01,000 --> 00:00:03,500", exported[0].read_text(encoding="utf-8"))
        self.assertAlmostEqual(extmod.parse_mpv_ipc_response('{"data": 42.5, "error": "success"}'), 42.5)
        self.assertIsNone(extmod.parse_mpv_ipc_response('{"error": "unavailable"}'))

        # 3. Config validation + launch endpoint mockado
        lib = TMP / "lib-ext"
        shutil.rmtree(lib, ignore_errors=True)
        vid = make_video(lib)
        app, c = self.make_app_client()
        self.assertEqual(c.post("/api/config", json={"playback_mode": "bad"}).status_code, 400)
        self.assertEqual(c.post("/api/config", json={"external_player": "bad"}).status_code, 400)
        self.assertEqual(c.post("/api/config", json={"external_player_path": "relative.exe"}).status_code, 400)

        fake_mpv = TMP / "fake-mpv.exe"
        fake_mpv.write_bytes(b"MZ")
        c.post("/api/config", json={"library": {"paths": [str(lib)]}, "playback_mode": "external",
                                    "external_player": "mpv", "external_player_path": str(fake_mpv)})
        c.post("/api/library/scan")
        fid = app.state.db.files_all()[0]["id"]
        self.assertEqual(c.get("/api/player/external/detect").status_code, 200)

        class FakeProc:
            def poll(self):
                return None

        with mock.patch.object(extmod.subprocess, "Popen", return_value=FakeProc()) as pop:
            res = c.post(f"/api/player/external/launch/{fid}")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["player"], "mpv")
            self.assertTrue(pop.called)
            self.assertFalse(pop.call_args.kwargs.get("shell", False))
            self.assertEqual(c.get("/api/player/external/status").json()["file_id"], fid)

    def test_frozen_paths_and_kokoro_without_pip(self):
        from hub import config as cfgmod
        from hub import paths as pathmod
        from hub import tts as ttsmod

        # 1. user_data_dir em modo frozen sem AIYORI_HUB_DATA aponta para %LocalAppData%\AiyoriHub\data
        fake_local = TMP / "localappdata"
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}, clear=False), \
             mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(pathmod.platform_os, "is_windows", return_value=True):
            old_env = os.environ.pop("AIYORI_HUB_DATA", None)
            try:
                self.assertEqual(pathmod.user_data_dir(), fake_local / "AiyoriHub" / "data")
            finally:
                if old_env is not None:
                    os.environ["AIYORI_HUB_DATA"] = old_env

        # 2. TTSService em modo frozen nunca chama pip e grava pesos em models_dir
        models = TMP / "frozen-kokoro"
        shutil.rmtree(models, ignore_errors=True)
        svc = ttsmod.TTSService(TMP / "frozen-tts-cache", models, cfgmod.load_config)
        svc.MIN_VOICES_BYTES = 4
        svc.MIN_MODEL_BYTES = 4
        with mock.patch.object(pathmod, "is_frozen", return_value=True), \
             mock.patch.object(svc, "kokoro_pkg_installed", return_value=False), \
             mock.patch.object(ttsmod.subprocess, "Popen") as pip_mock:
            svc._install_worker()
            self.assertFalse(pip_mock.called, "modo frozen nunca deve invocar pip")
            self.assertEqual(svc.kokoro_status()["state"], "error")

        with mock.patch.object(pathmod, "is_frozen", return_value=True), \
             mock.patch.object(svc, "kokoro_pkg_installed", return_value=True), \
             mock.patch.object(svc, "_download_fixed", side_effect=lambda u, d, *a: (d.parent.mkdir(parents=True, exist_ok=True), d.write_bytes(b"OK123456"))) as dl_mock:
            svc._install_worker()
            self.assertEqual(dl_mock.call_count, 2)
            self.assertEqual(svc.kokoro_status()["state"], "ready")


class TestPreReleaseFixesAndBatch(unittest.TestCase):
    def setUp(self):
        self.data = TMP / "data-prerelease"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def make_client(self, **kwargs):
        from fastapi.testclient import TestClient
        from hub.server import create_app
        app = create_app(
            anilist_transport=kwargs.pop("anilist_transport", httpx.MockTransport(offline_handler)),
            **kwargs,
        )
        c = TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return app, c

    def test_themes_validation_and_persistence(self):
        _, c = self.make_client()
        cfg = c.get("/api/config").json()
        self.assertEqual(cfg["appearance"]["theme"], "aiyori")
        self.assertEqual(c.post("/api/config", json={"appearance": {"theme": "neon"}}).status_code, 400)
        for theme in ("dark", "light", "aiyori"):
            r = c.post("/api/config", json={"appearance": {"theme": theme}})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["appearance"]["theme"], theme)
        c.post("/api/config", json={"appearance": {"theme": "light"}})
        saved = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["appearance"]["theme"], "light")
        html = c.get("/").text
        self.assertIn('src="/theme-init.js"', html)
        self.assertNotIn("<script>", html)

    def test_batch_downloads_partial_all_dedup_and_antissrf(self):
        from hub.downloaders.aria2 import Aria2RPC
        video = make_video(TMP / "vid-batch")
        srv = FakeAria2(video, "sekret")
        self.addCleanup(srv.close)
        self.addCleanup(srv.shutdown)
        app, c = self.make_client(aria2_rpc=Aria2RPC(srv.url, "sekret"))

        # Ep 1 já existe na biblioteca local
        lib = TMP / "lib-batch"
        shutil.rmtree(lib, ignore_errors=True)
        lib.mkdir(parents=True)
        ep1 = lib / "Batch Show - 01.mkv"
        ep1.write_bytes(b"mkv")
        fid1 = app.state.db.file_upsert(ep1, {"title": "Batch Show", "episode": 1})
        app.state.db.set_match(fid1, SHOW["id"], locked=True, score=1.0)
        app.state.db.media_put(SHOW)

        # Ep 2 já está ativo na fila
        c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_A}", "title": "Batch Show - 02",
                                       "media_id": SHOW["id"], "episode": 2, "mode": "auto"})

        # Todos inválidos / SSRF → 400
        bad = c.post("/api/downloads/batch", json={"media_id": SHOW["id"], "items": [
            {"uri": "http://127.0.0.1:9000/a.torrent", "title": "SSRF"},
            {"uri": "file:///c:/windows/win.ini", "title": "File"},
        ]})
        self.assertEqual(bad.status_code, 400)

        # Batch misto: Ep 1 (local), Ep 2 (já ativo), Ep 3 (novo), Ep 3 duplicado, Ep 4 (novo) + SSRF ignorado no resumo
        res = c.post("/api/downloads/batch", json={"media_id": SHOW["id"], "items": [
            {"uri": f"magnet:?xt=urn:btih:{HASH_B}", "title": "Batch Show - 01", "episode": 1},
            {"uri": f"magnet:?xt=urn:btih:{HASH_A}", "title": "Batch Show - 02", "episode": 2},
            {"uri": f"magnet:?xt=urn:btih:{HASH_C}", "title": "Batch Show - 03", "episode": 3},
            {"uri": f"magnet:?xt=urn:btih:{HASH_C}", "title": "Batch Show - 03 mirror", "episode": 3},
            {"uri": f"magnet:?xt=urn:btih:{'d'*40}", "title": "Batch Show - 04", "episode": 4},
            {"uri": "http://192.168.1.99/bad.torrent", "title": "Bad", "episode": 5},
        ]})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["added"], 2)
        self.assertEqual(body["skipped_local"], 1)
        self.assertEqual(body["skipped_active"], 2)
        self.assertEqual(len(body["errors"]), 1)
        self.assertEqual(len(body["items"]), 2)

    def test_lan_ips_priority_dynamic_host_and_engine_test_metadata(self):
        from hub import network as netmod

        class FakeSock:
            def __init__(self, *a):
                self._target = None

            def connect(self, addr):
                self._target = addr

            def getsockname(self):
                return ("192.168.1.45", 0) if self._target[0] == "8.8.8.8" else ("10.8.0.2", 0)

            def close(self):
                pass

        fake_addr = [
            (2, 1, 0, "", ("127.0.0.1", 0)),
            (2, 1, 0, "", ("169.254.12.34", 0)),
            (2, 1, 0, "", ("192.168.56.1", 0)),
            (2, 1, 0, "", ("10.8.0.2", 0)),
            (2, 1, 0, "", ("192.168.1.45", 0)),
        ]
        with mock.patch.object(netmod.socket, "socket", return_value=FakeSock()), \
             mock.patch.object(netmod.socket, "getaddrinfo", return_value=fake_addr):
            ips = netmod.lan_ips()
        self.assertEqual(ips[0], "192.168.1.45")
        self.assertNotIn("169.254.12.34", ips)
        self.assertNotIn("127.0.0.1", ips)
        self.assertEqual(ips[-1], "192.168.56.1")

        # Dynamic host validation + /api/network/info + /api/engine/test
        with mock.patch.object(netmod, "lan_ips", return_value=["192.168.1.45"]):
            app, c = self.make_client(llm_transport=httpx.MockTransport(llm_handler([])))
            # LAN desligada: IP LAN no Host não entra; evil.example = 400
            self.assertEqual(c.get("/api/status", headers={"host": "192.168.1.45:18770"}).status_code, 400)
            self.assertEqual(c.get("/api/status", headers={"host": "evil.example"}).status_code, 400)

            # Liga LAN dinamicamente sem recriar app: IP LAN passa na validação de Host
            c.post("/api/config", json={"lan_enabled": True})
            self.assertEqual(c.get("/pair", headers={"host": "192.168.1.45:18770"}).status_code, 200)
            self.assertEqual(c.get("/api/status", headers={"host": "evil.example"}).status_code, 400)

            info = c.get("/api/network/info").json()
            self.assertEqual(info["listening_host"], "127.0.0.1")
            self.assertTrue(info["restart_required"])
            self.assertIn("netsh advfirewall", info["firewall_cmd"])
            self.assertTrue(info["lan_urls"][0].startswith("http://192.168.1.45:"))

            # Engine test retorna provider, model e latency_ms
            c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": "AIzaSyTestKey123456"}})
            eng = c.post("/api/engine/test").json()
            self.assertTrue(eng["ok"])
            self.assertEqual(eng["provider"], "gemini")
            self.assertTrue(eng["model"])
            self.assertIsInstance(eng["latency_ms"], int)
            self.assertGreaterEqual(eng["latency_ms"], 0)

    def test_frozen_default_downloads_dir_and_download_root_fallback(self):
        from hub import config as cfgmod
        from hub import paths as pathmod
        from hub.downloaders.aria2 import Aria2RPC

        # Em modo frozen sem AIYORI_HUB_DATA, downloads vão para ~/Downloads/AiyoriHub (fora de LocalAppData)
        with mock.patch.object(pathmod, "is_frozen", return_value=True):
            old_env = os.environ.pop("AIYORI_HUB_DATA", None)
            try:
                dl_dir = cfgmod.default_downloads_dir()
                self.assertEqual(dl_dir, Path.home() / "Downloads" / "AiyoriHub")
                self.assertNotIn("appdata\\local\\aiyorihub", str(dl_dir).lower())
            finally:
                if old_env is not None:
                    os.environ["AIYORI_HUB_DATA"] = old_env

        # Com AIYORI_HUB_DATA definido (testes/dev), continua em data_dir()/downloads
        self.assertEqual(cfgmod.default_downloads_dir(), cfgmod.data_dir() / "downloads")

        # Fallback seguro quando library.paths[0] é caminho antigo inexistente de AppData ou muito longo
        video = make_video(TMP / "vid-dlroot")
        srv = FakeAria2(video, "sekret")
        self.addCleanup(srv.close)
        self.addCleanup(srv.shutdown)
        app, c = self.make_client(aria2_rpc=Aria2RPC(srv.url, "sekret"))
        stale_appdata = str(Path.home() / "AppData" / "Local" / "AiyoriHub" / "data" / "downloads")
        c.post("/api/config", json={"library": {"paths": [stale_appdata]}})
        r = c.post("/api/downloads", json={"uri": f"magnet:?xt=urn:btih:{HASH_A}", "title": "Fallback Show - 01"})
        self.assertEqual(r.status_code, 200)
        dest_dir = [p for m, p in srv.calls if m == "aria2.addUri"][-1][1]["dir"]
        self.assertTrue(Path(dest_dir).is_dir())
        self.assertIn(str((self.data / "downloads").resolve()), str(Path(dest_dir).resolve()))

    def test_schedule_stale_while_revalidate_and_dedup(self):
        import asyncio
        import time
        from datetime import datetime, timezone

        ts = int(datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc).timestamp())
        calls = 0

        async def slow_handler(req: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.30)
            return httpx.Response(200, json={"data": {"Page": {
                "pageInfo": {"hasNextPage": False, "currentPage": 1},
                "airingSchedules": [{"id": 2, "episode": 2, "airingAt": ts, "media": SHOW}],
            }}})

        app, c = self.make_client(anilist_transport=httpx.MockTransport(slow_handler))
        stale_items = [{"id": 1, "episode": 1, "airingAt": ts, "media": SHOW}]
        app.state.db.cache_put("sched:2026-12", stale_items)
        app.state.db._exec("UPDATE anilist_cache SET fetched_at = 0 WHERE key = ?", ("sched:2026-12",))

        t0 = time.perf_counter()
        r1 = c.get("/api/anilist/schedule?year=2026&month=12&scope=all")
        r2 = c.get("/api/anilist/schedule?year=2026&month=12&scope=all")
        elapsed = time.perf_counter() - t0

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertLess(elapsed, 0.22)
        self.assertTrue(r1.json()["cached"])
        self.assertEqual(r1.json()["items"][0]["episode"], 1)
        self.assertEqual(r2.json()["items"][0]["episode"], 1)

        deadline = time.perf_counter() + 1.5
        latest_ep = 1
        while time.perf_counter() < deadline:
            time.sleep(0.08)
            r3 = c.get("/api/anilist/schedule?year=2026&month=12&scope=all")
            self.assertEqual(r3.status_code, 200)
            latest_ep = r3.json()["items"][0]["episode"]
            if latest_ep == 2:
                break
        self.assertEqual(calls, 1)
        self.assertEqual(latest_ep, 2)

    def test_tts_nonblocking_concurrent_language_switch(self):
        import asyncio
        import concurrent.futures
        import threading
        import time
        from hub.tts import TTSService

        tts = TTSService(
            self.data / "tts_cache",
            self.data / "tts_models",
            lambda: {"tts": {"engine": "edge", "voice": "ja-JP-NanamiNeural", "speed": 1.0}},
        )
        self.assertIs(type(tts._lock), type(threading.RLock()))
        # Prova ausência de deadlock quando start_kokoro_install chama kokoro_status sob _lock
        tts._install_worker = lambda: None
        install_res = tts.start_kokoro_install()
        self.assertIn(install_res["state"], ("downloading", "installing", "ready"))

        async def slow_edge(text: str, voice_id: str, speed: float) -> bytes:
            await asyncio.sleep(0.30)
            return b"ID3-test-audio"

        tts.edge_ok = True
        tts._synth_edge = slow_edge
        app, c = self.make_client(tts_service=tts)

        def call_preview():
            return c.post("/api/tts/preview", json={"text": "konnichiwa", "voice": "ja-JP-NanamiNeural", "lang": "ja"})

        def call_fast(path: str):
            t0 = time.perf_counter()
            resp = c.get(path)
            return resp.status_code, time.perf_counter() - t0

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            f_prev = pool.submit(call_preview)
            time.sleep(0.03)
            f_voices = pool.submit(call_fast, "/api/tts/voices")
            f_status = pool.submit(call_fast, "/api/status")
            r_prev = f_prev.result(timeout=3.0)
            st_voices, t_voices = f_voices.result(timeout=2.0)
            st_status, t_status = f_status.result(timeout=2.0)

        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(st_voices, 200)
        self.assertEqual(st_status, 200)
        self.assertLess(t_voices, 0.25)
        self.assertLess(t_status, 0.25)


def write_test_catalog() -> Path:
    """Catálogo de teste (só feed.example): o real é 100% neutro e exige configuração."""
    p = TMP / "catalog-test.json"
    p.write_text(json.dumps([
        {"id": "feed-ok", "name": "Feed ok", "driver": "rss_xml", "url": "https://feed.example/rss?q={query}",
         "site_url": "https://feed.example/", "requires_setup": False},
        {"id": "feed-setup", "name": "Feed setup", "driver": "torznab", "url": "http://127.0.0.1:9696/1/api",
         "site_url": "https://feed.example/", "local": True, "requires_setup": True}]), encoding="utf-8")
    return p


class TestV100Maintenance(unittest.TestCase):
    """Backup/restauração, espaço em disco, abrir logs e verificador de atualização (v1.0.0)."""
    LAN_IP = ("192.168.0.50", 50123)

    def setUp(self):
        self.data = TMP / f"data-v100-{uuid.uuid4().hex[:6]}"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def app(self, **kw):
        from hub.server import create_app
        return create_app(anilist_transport=httpx.MockTransport(offline_handler),
                          **kw)

    def client(self, app, remote: bool = False):
        from fastapi.testclient import TestClient
        c = TestClient(app, client=self.LAN_IP) if remote else TestClient(app)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    @staticmethod
    def mkzip(members: dict, meta="default") -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in members.items():
                z.writestr(name, data)
            if meta == "default":
                meta = {"app": "aiyori-hub", "format": 1, "version": "1.0.0"}
            if meta:
                z.writestr("metadata.json", json.dumps(meta))
        return buf.getvalue()

    @staticmethod
    def empty_db() -> bytes:
        p = TMP / f"empty-{uuid.uuid4().hex[:6]}.db"
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE x(a)")
        con.commit()
        con.close()
        return p.read_bytes()

    def test_backup_roundtrip_sanitizes_secrets_and_keeps_safety_copy(self):
        c = self.client(self.app())
        c.post("/api/config", json={"aiyori": {"token": "SECRET-TOK"}, "llm": {"provider": "gemini", "api_key": "SECRET-KEY"},
                                    "subtitles": {"opensubtitles_key": "SECRET-SUB"}})
        self.assertEqual(c.post("/api/anime/7/glossary", json={"source_term": "alpha", "target_term": "um"}).status_code, 200)
        r = c.get("/api/backup/export")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["content-disposition"])
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertEqual(set(z.namelist()), {"hub.db", "config.json", "metadata.json"})
        meta = json.loads(z.read("metadata.json"))
        self.assertEqual((meta["app"], meta["version"], meta["includes_keys"]), ("aiyori-hub", "4.0.0", False))
        for secret in ("SECRET-TOK", "SECRET-KEY", "SECRET-SUB"):
            self.assertNotIn(secret, z.read("config.json").decode())
        full = zipfile.ZipFile(io.BytesIO(c.get("/api/backup/export", params={"include_keys": 1}).content))
        self.assertIn("SECRET-KEY", full.read("config.json").decode())
        c.post("/api/anime/7/glossary", json={"source_term": "beta", "target_term": "dois"})
        self.assertEqual(len(c.get("/api/anime/7/glossary").json()["items"]), 2)
        res = c.post("/api/backup/restore", content=r.content, headers={"content-type": "application/zip"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue((self.data / "backups" / res.json()["safety_backup"]).exists())
        self.assertEqual([i["source_term"] for i in c.get("/api/anime/7/glossary").json()["items"]], ["alpha"])
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["llm"]["keys"]["gemini"], "SECRET-KEY", "backup sem chaves não apaga as locais")
        self.assertFalse(cfg["lan_enabled"])
        # Roundtrip COM chaves: limpa chave local e restaura o backup exportado com include_keys=1
        c.post("/api/config", json={"llm": {"provider": "gemini", "clear_api_key": True}})
        cfg_cleared = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertFalse((cfg_cleared.get("llm", {}).get("keys") or {}).get("gemini"))
        full_raw = c.get("/api/backup/export", params={"include_keys": 1})
        # Re-salva chave e re-exporta para validar restauração real de include_keys=1
        c.post("/api/config", json={"llm": {"provider": "gemini", "api_key": "RESTORED-KEY"}})
        full_with_key = c.get("/api/backup/export", params={"include_keys": 1}).content
        c.post("/api/config", json={"llm": {"provider": "gemini", "clear_api_key": True}})
        res_full = c.post("/api/backup/restore", content=full_with_key, headers={"content-type": "application/zip"})
        self.assertEqual(res_full.status_code, 200, res_full.text)
        cfg_restored = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg_restored["llm"]["keys"]["gemini"], "RESTORED-KEY")
        self.assertEqual(full_raw.status_code, 200)

    def test_restore_rejects_unsafe_or_corrupt_backups(self):
        c = self.client(self.app())
        c.post("/api/anime/7/glossary", json={"source_term": "keep", "target_term": "fica"})
        db_bytes = zipfile.ZipFile(io.BytesIO(c.get("/api/backup/export").content)).read("hub.db")
        bad = {
            "zip slip": self.mkzip({"hub.db": db_bytes, "../evil.txt": "x"}),
            "extra file": self.mkzip({"hub.db": db_bytes, "notes.txt": "x"}),
            "absolute path": self.mkzip({"hub.db": db_bytes, "/etc/passwd": "x"}),
            "not a zip": b"isto nao e um zip",
            "sqlite corrompido": self.mkzip({"hub.db": b"SQLite format 3\x00" + b"\xff" * 4096}),
            "outro app": self.mkzip({"hub.db": db_bytes}, meta={"app": "outro", "format": 1}),
            "sem metadata": self.mkzip({"hub.db": db_bytes}, meta=None),
            "banco sem tabelas": self.mkzip({"hub.db": self.empty_db()}),
        }
        for label, payload in bad.items():
            r = c.post("/api/backup/restore", content=payload, headers={"content-type": "application/zip"})
            self.assertEqual(r.status_code, 400, label)
        self.assertEqual(c.post("/api/backup/restore", content=b"").status_code, 400)
        self.assertEqual([i["source_term"] for i in c.get("/api/anime/7/glossary").json()["items"]], ["keep"],
                         "banco atual intacto após rejeições")
        self.assertFalse((self.data.parent / "evil.txt").exists())

    def test_storage_stats_and_clear_keep_user_data(self):
        c = self.client(self.app())
        play, tts, kokoro, logs = (self.data / "cache" / "play", self.data / "cache" / "tts",
                                   self.data / "models" / "kokoro", self.data / "logs")
        for d in (play, tts, kokoro, logs, self.data / "downloads"):
            d.mkdir(parents=True, exist_ok=True)
        (play / ("a" * 20 + "-a0.mp4")).write_bytes(b"v" * 1000)
        (tts / "x.mp3").write_bytes(b"t" * 500)
        (kokoro / "model.onnx").write_bytes(b"k" * 300)
        (logs / "hub.log").write_bytes(b"l" * 200)
        episode = self.data / "downloads" / "ep01.mkv"
        episode.write_bytes(b"e" * 50)
        s = c.get("/api/storage/stats").json()
        self.assertEqual((s["video_cache"], s["tts_cache"], s["kokoro_models"], s["logs"]), (1000, 500, 300, 200))
        self.assertEqual(c.post("/api/storage/clear-cache", json={"targets": ["db"]}).status_code, 400)
        s = c.post("/api/storage/clear-cache", json={"targets": ["video", "tts"]}).json()
        self.assertEqual((s["video_cache"], s["tts_cache"]), (0, 0))
        self.assertEqual((s["kokoro_models"], s["logs"]), (300, 200), "modelos e logs não são caches")
        self.assertTrue(episode.exists())
        self.assertTrue((self.data / "hub.db").exists())

    def test_open_logs_creates_folder_and_is_loopback_only(self):
        app = self.app()
        c = self.client(app)
        with mock.patch("hub.server.open_folder_native") as opener:
            self.assertEqual(c.post("/api/system/open-logs").status_code, 200)
            opener.assert_called_once_with(self.data / "logs")
        self.assertTrue((self.data / "logs").is_dir())
        remote = self.client(app, remote=True)
        with mock.patch("hub.server.open_folder_native") as opener:
            self.assertEqual(remote.post("/api/system/open-logs").status_code, 403)
            opener.assert_not_called()

    def test_sensitive_routes_blocked_from_lan_even_when_paired(self):
        app = self.app()
        local = self.client(app)
        remote = self.client(app, remote=True)
        calls = [("get", "/api/backup/export"), ("post", "/api/backup/restore"), ("get", "/api/storage/stats"),
                 ("post", "/api/storage/clear-cache"), ("post", "/api/system/open-logs"),
                 ("get", "/api/anime/addons"), ("post", "/api/anime/addons")]
        for verb, path in calls:                                   # LAN desligada
            self.assertEqual(getattr(remote, verb)(path).status_code, 403, path)
        local.post("/api/config", json={"lan_enabled": True})
        token = local.get("/api/network/info").json()["pair_url"].split("token=")[1]
        self.assertEqual(remote.get("/pair", params={"token": token}, follow_redirects=False).status_code, 303)
        self.assertEqual(remote.get("/api/library").status_code, 200)
        for verb, path in calls:                                   # pareado: administração continua local
            self.assertEqual(getattr(remote, verb)(path).status_code, 403, path)

    def test_update_check_semver_cache_and_silent_failures(self):
        from hub import config as cfgmod
        from hub import maintenance
        self.assertEqual(maintenance.parse_semver("v1.10.2"), (1, 10, 2))
        self.assertGreater(maintenance.parse_semver("1.10.0"), maintenance.parse_semver("1.9.9"))
        self.assertIsNone(maintenance.parse_semver("latest"))
        seen: list = []

        def handler_for(tag, url="https://github.com/owner/repo/releases/tag/x", status=200):
            def handler(request):
                seen.append(str(request.url))
                return httpx.Response(status, json={"tag_name": tag, "html_url": url})
            return handler

        def check(handler, repo="owner/repo"):
            app = self.app(update_transport=httpx.MockTransport(handler))
            c = self.client(app)
            with mock.patch.object(cfgmod, "GITHUB_REPO", repo):
                return c, c.get("/api/update/check").json()

        c, r = check(handler_for("v4.1.0"))
        self.assertEqual((r["available"], r["latest"], r["current"]), (True, "4.1.0", "4.0.0"))
        self.assertTrue(r["url"].startswith("https://github.com/"))
        n = len(seen)
        with mock.patch.object(cfgmod, "GITHUB_REPO", "owner/repo"):
            c.get("/api/update/check")
        self.assertEqual(len(seen), n, "cache de 6 h: segunda chamada não vai à rede")
        self.assertTrue(seen[0].startswith("https://api.github.com/repos/owner/repo/releases/latest"))
        self.assertFalse(check(handler_for("v4.0.0"))[1]["available"])
        self.assertFalse(check(handler_for("v1.9.0"))[1]["available"])
        self.assertFalse(check(handler_for("v9.0.0", url="https://evil.example/x"))[1]["available"])
        self.assertFalse(check(handler_for("v9.0.0", status=500))[1]["available"])

        def offline(request):
            raise httpx.ConnectError("sem rede")
        self.assertFalse(check(offline)[1]["available"])
        before = len(seen)
        self.assertFalse(check(handler_for("v9.0.0"), repo="")[1]["available"])
        self.assertFalse(check(handler_for("v9.0.0"), repo="../x")[1]["available"])
        self.assertEqual(len(seen), before, "repo vazio/inválido nunca consulta a rede")

    def test_catalog_is_neutral_and_i18n_has_no_tracker_names(self):
        import re
        raw = (ROOT / "hub" / "providers" / "catalog.json").read_text(encoding="utf-8")
        hosts = set(re.findall(r"https?://([^/:\"?]+)", raw))
        self.assertLessEqual(hosts, {"feed.example", "indexer.example", "127.0.0.1"})
        items = json.loads(raw)
        self.assertGreaterEqual(len(items), 5)
        self.assertTrue(all(i["requires_setup"] for i in items), "nenhum preset funciona sem configuração do usuário")
        self.assertEqual({i["driver"] for i in items}, {"rss_xml", "json_feed", "torznab"})
        for lang in ("pt-BR", "en", "es", "ja"):
            text = (ROOT / "web" / "lang" / f"{lang}.js").read_text(encoding="utf-8").lower()
            self.assertNotIn("nyaa", text)
            self.assertNotIn("subsplease", text)


class TestSubGap(unittest.TestCase):
    """sub_gap: validação/persistência no config e paridade de chaves i18n."""

    def setUp(self):
        self.data = TMP / "data-subgap"
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        shutil.rmtree(self.data, ignore_errors=True)
        self.addCleanup(os.environ.__setitem__, "AIYORI_HUB_DATA", str(TMP / "data"))

    def test_sub_gap_default_validation_and_persistence(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        c = TestClient(create_app(anilist_transport=httpx.MockTransport(offline_handler)))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        self.assertEqual(c.get("/api/config").json()["player"]["sub_gap"], 8)
        for bad in (-10, -9, 42, 7, -3, "8", 8.0, True, None):
            self.assertEqual(c.post("/api/config", json={"player": {"sub_gap": bad}}).status_code, 400, bad)
        for ok in (-8, -2, 0, 24, 40):
            self.assertEqual(c.post("/api/config", json={"player": {"sub_gap": ok}}).json()["player"]["sub_gap"], ok)
        saved = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["player"]["sub_gap"], 40)

    def client(self):
        from fastapi.testclient import TestClient

        from hub.server import create_app
        c = TestClient(create_app(anilist_transport=httpx.MockTransport(offline_handler)))
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        return c

    def test_sub_blur_aux_default_and_persistence(self):
        c = self.client()
        self.assertIs(c.get("/api/config").json()["player"]["sub_blur_aux"], False)
        self.assertIs(c.post("/api/config", json={"player": {"sub_blur_aux": True}}).json()["player"]["sub_blur_aux"], True)
        saved = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertIs(saved["player"]["sub_blur_aux"], True)
        self.assertIs(c.post("/api/config", json={"player": {"sub_blur_aux": 0}}).json()["player"]["sub_blur_aux"], False)

    def test_custom_accent_hex(self):
        c = self.client()
        for preset in ("sapphire", "violet", "emerald", "rose", "amber"):
            self.assertEqual(c.post("/api/config", json={"appearance": {"accent": preset}}).json()["appearance"]["accent"], preset)
        for ok, norm in (("#ffcc00", "#FFCC00"), ("#0474C4", "#0474C4"), ("#00ffff", "#00FFFF")):
            self.assertEqual(c.post("/api/config", json={"appearance": {"accent": ok}}).json()["appearance"]["accent"], norm)
        for bad in ("#fff", "#GGGGGG", "ffcc00", "#ffcc001", "#ffcc00;}body{display:none", "red",
                    "#ffcc00" + chr(10), "url(x)", "", 123, None, ["#ffcc00"]):
            self.assertEqual(c.post("/api/config", json={"appearance": {"accent": bad}}).status_code, 400, bad)
        saved = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["appearance"]["accent"], "#00FFFF")

    def test_i18n_key_parity_all_languages(self):
        import re as _re
        sets = {}
        for lang in ("pt-BR", "en", "es", "ja"):
            text = (ROOT / "web" / "lang" / f"{lang}.js").read_text(encoding="utf-8")
            sets[lang] = set(_re.findall(r'^\s*"([^"]+)"\s*:', text, _re.M))
            for key in ("look.sub_gap", "menu.blur_aux", "p.exit", "accent.custom", "accent.hex",
                        "set.tab.appearance", "set.tab.player", "set.tab.engine", "set.tab.library", "set.tab.data"):
                self.assertIn(key, sets[lang], f"{lang}: {key}")
            self.assertFalse([k for k in sets[lang] if "bridge" in k], f"{lang}: chaves da ponte removida")
            self.assertNotIn("Aiyori Desktop", text)
        for lang in ("en", "es", "ja"):
            self.assertEqual(sets["pt-BR"] ^ sets[lang], set(), lang)

    def test_no_bridge_leftovers(self):
        for folder, exts in (("hub", (".py",)), ("web", (".js", ".html", ".css"))):
            for f in (ROOT / folder).rglob("*"):
                if f.suffix in exts:
                    text = f.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn("18765", text, f)
                    self.assertNotIn("aiyori_client", text, f)
        self.assertFalse((ROOT / "hub" / "aiyori_client.py").exists())


class TestGenericReleaseMatcher(unittest.TestCase):
    """Filtro genérico: só metadados da obra aberta; nada por anime."""

    @staticmethod
    def work(romaji, english=None, syn=(), year=None, prequel=False):
        from hub.providers.matcher import ActiveWork
        m = {"title": {"romaji": romaji, "english": english}, "synonyms": list(syn), "seasonYear": year}
        if prequel:
            m["relations"] = {"edges": [{"relationType": "PREQUEL", "node": {"format": "TV"}}]}
        return ActiveWork(m)

    def check(self, w, name, ep, expected):
        j = w.judge(name)
        got = j.ok and (w.wants(j, ep) if ep else True)
        self.assertEqual(got, expected, name)

    def test_matrix(self):
        W = self.work
        rows = [
            # títulos curtos nunca casam com spin-offs/sufixos/prefixos
            (W("Naruto", year=2002), "[G] Naruto Shippuuden - 05 [1080p]", 5, False),
            (W("Naruto", year=2002), "[G] Naruto - 05 [1080p]", 5, True),
            (W("Bleach", year=2004), "[G] Bleach: Sennen Kessen-hen - 05", 5, False),
            (W("K", year=2012), "[G] K Return of Kings - 05", 5, False),
            (W("K", year=2012), "[G] K - 05 [1080p]", 5, True),
            (W("Clannad", year=2007), "[G] Clannad After Story - 05", 5, False),
            (W("Fate/Zero", year=2011), "[G] Fate stay night - 05", 5, False),
            (W("Fate/Zero", year=2011), "[G] Fate Zero - 05 [BD 1080p HEVC]", 5, True),
            # números fazem parte do título
            (W("86", "86 -Eighty Six-", year=2021), "[G] 86 - 05 [1080p]", 5, True),
            (W("86", "86 -Eighty Six-", year=2021), "[G] 91 Days - 05 [1080p]", 5, False),
            (W("91 Days", year=2016), "[G] 91 Days - 05 [1080p]", 5, True),
            (W("Mob Psycho 100", year=2016), "[G] Mob Psycho 100 - 05 [1080p]", 5, True),
            (W("Mob Psycho 100", year=2016), "[G] Mob Psycho 100 II - 05", 5, False),
            (W("Steins;Gate 0", year=2018), "[G] Steins;Gate 0 - 05 [1080p]", 5, True),
            (W("Steins;Gate 0", year=2018), "[G] Steins;Gate - 05 [1080p]", 5, False),
            (W("Steins;Gate", year=2011), "[G] Steins;Gate 0 - 05 [1080p]", 5, False),
            (W("One Piece", year=1999), "[G] One Piece - 1090 [1080p]", 1090, True),
            # temporadas / partes
            (W("Overlord III", year=2018, prequel=True), "[G] Overlord S3 - 05", 5, True),
            (W("Overlord", year=2015), "[G] Overlord III - 05", 5, False),
            (W("Overlord", year=2015), "[G] Overlord S02E05", 5, False),
            (W("Haikyuu!!", year=2014), "[G] Haikyuu!! 2nd Season - 05", 5, False),
            (W("Haikyuu!! 2nd Season", year=2015, prequel=True), "[G] Haikyuu!! S2 - 05", 5, True),
            (W("Haikyuu!! 2nd Season", year=2015, prequel=True), "[G] Haikyuu!! Season 3 - 05", 5, False),
            (W("Spy x Family", year=2022), "[G] Spy x Family Part 2 - 05", 5, False),
            (W("Spy x Family", year=2022), "[G] Spy x Family (Season 2) - 05", 5, False),
            (W("Sword Art Online: Alicization", year=2018, prequel=True), "[G] Sword Art Online S2 - 05", 5, False),
            (W("Sword Art Online: Alicization", year=2018, prequel=True), "[G] Sword Art Online 2nd Season - 05", 5, False),
            # romaji / english / synonyms
            (W("Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", year=2019), "[G] Demon Slayer - 05", 5, False),
            (W("Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", year=2019), "[G] Kimetsu no Yaiba - 05", 5, True),
            (W("Shingeki no Kyojin", "Attack on Titan", ["AoT"], year=2013), "[G] Attack on Titan - 05", 5, True),
            (W("Shingeki no Kyojin", "Attack on Titan", ["AoT"], year=2013), "[G] AoT - 05", 5, True),
            # packs / batches
            (W("Spy x Family", year=2022), "[G] Spy x Family 01-25 Batch", 5, True),
            (W("Spy x Family", year=2022), "[G] Spy x Family 01-12 Batch", 15, False),
            (W("Spy x Family", year=2022), "[G] Spy x Family Complete 1080p", 5, True),
        ]
        for w, name, ep, exp in rows:
            self.check(w, name, ep, exp)


class TMDBClientTests(unittest.TestCase):
    def setUp(self):
        self.db_path = TMP / f"tmdb-{uuid.uuid4().hex[:8]}.db"
        self.db = Database(self.db_path)

    def tearDown(self):
        self.db.close()

    def test_unconfigured_returns_clean_state(self):
        from hub.tmdb import TMDBClient
        c = TMDBClient(self.db, lambda: "")
        res = run(c.trending())
        self.assertFalse(res["configured"])
        self.assertEqual(res["items"], [])
        det = run(c.details("movie", 438631))
        self.assertFalse(det["configured"])
        self.assertIsNone(det["item"])
        run(c.close())

    def test_auth_modes_parse_and_swr_cache(self):
        from hub.tmdb import TMDBClient
        seen_calls = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen_calls.append((req.url.path, dict(req.url.params), req.headers.get("authorization", "")))
            if req.url.path.endswith("/trending/all/week"):
                return httpx.Response(200, json={
                    "page": 1, "total_pages": 3,
                    "results": [{"id": 438631, "media_type": "movie", "title": "Dune",
                                 "original_title": "Dune", "release_date": "2021-09-15",
                                 "poster_path": "/d5NXSklXo0qyIYkgV94XAgMIckC.jpg",
                                 "backdrop_path": "/jYEW5xZkZk2WTrdbMGAPFuBqbDc.jpg",
                                 "vote_average": 7.8, "overview": "Paul Atreides."}]
                })
            if req.url.path.endswith("/movie/438631"):
                return httpx.Response(200, json={
                    "id": 438631, "title": "Duna", "original_title": "Dune",
                    "release_date": "2021-09-15", "runtime": 155, "vote_average": 7.8,
                    "genres": [{"name": "Ficção científica"}],
                    "external_ids": {"imdb_id": "tt1160419"},
                    "alternative_titles": {"titles": [{"title": "Dune: Part One"}]},
                    "poster_path": "/p.jpg", "backdrop_path": "/b.jpg",
                })
            if req.url.path.endswith("/tv/1396/season/1"):
                return httpx.Response(200, json={
                    "season_number": 1, "name": "Temporada 1",
                    "episodes": [{"episode_number": 2, "season_number": 1, "name": "Cat's in the Bag...",
                                  "overview": "Walt and Jesse.", "still_path": "/s.jpg"}]
                })
            if req.url.path.endswith("/configuration"):
                return httpx.Response(200, json={"images": {}})
            return httpx.Response(404, json={"status_message": "not found"})

        transport = httpx.MockTransport(handler)
        key_holder = {"k": "v3_simple_key_1234"}
        client = TMDBClient(self.db, lambda: key_holder["k"], transport=transport)

        tr = run(client.trending())
        self.assertTrue(tr["configured"])
        self.assertFalse(tr["stale"])
        self.assertEqual(tr["items"][0]["tmdb_key"], "movie:438631")
        self.assertEqual(tr["items"][0]["year"], 2021)
        self.assertEqual(seen_calls[-1][1].get("api_key"), "v3_simple_key_1234")

        # Bearer Token (JWT)
        key_holder["k"] = "eyJhbGciOiJIUzI1NiJ9." + ("a" * 40)
        det = run(client.details("movie", 438631))
        self.assertTrue(seen_calls[-1][2].startswith("Bearer eyJ"))
        self.assertEqual(det["item"]["imdb_id"], "tt1160419")
        self.assertIn("Dune: Part One", det["item"]["alternative_titles"])
        self.assertIsNotNone(self.db.tmdb_media_get("movie:438631"))

        s = run(client.season_details(1396, 1))
        self.assertEqual(s["season"]["episodes"][0]["episode_number"], 2)

        # Stale-While-Revalidate: força cache expirado no SQLite e confirma resposta imediata + refresh async
        self.db._exec("UPDATE tmdb_cache SET fetched_at=? WHERE key LIKE 'trend:%'", (time.time() - 99999,))
        before = len(seen_calls)

        async def check_swr():
            res_stale = await client.trending()
            self.assertTrue(res_stale["stale"])
            await asyncio.sleep(0.05)
            await client.close()

        run(check_swr())
        self.assertGreater(len(seen_calls), before)

    def test_server_tmdb_routes_and_linking(self):
        from fastapi.testclient import TestClient
        from hub import config as cfgmod
        from hub.server import create_app

        cfgmod.save_config({"tmdb": {"api_key": ""}})

        def tmdb_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/trending/all/week"):
                return httpx.Response(200, json={"page": 1, "total_pages": 1, "results": [
                    {"id": 100, "media_type": "movie", "title": "1917", "release_date": "2019-12-25"}
                ]})
            if req.url.path.endswith("/movie/100"):
                return httpx.Response(200, json={
                    "id": 100, "title": "1917", "original_title": "1917",
                    "release_date": "2019-12-25", "external_ids": {"imdb_id": "tt8579674"},
                    "alternative_titles": {"titles": []},
                })
            return httpx.Response(200, json={"results": []})

        app = create_app(tmdb_transport=httpx.MockTransport(tmdb_handler))
        with TestClient(app) as c:
            r0 = c.get("/api/tmdb/trending")
            self.assertEqual(r0.status_code, 200)
            self.assertFalse(r0.json()["configured"])

            c.post("/api/config", json={"tmdb": {"api_key": "tmdb_test_key_123456"}})
            cfg_resp = c.get("/api/config").json()
            self.assertTrue(cfg_resp["tmdb"]["has_api_key"])
            self.assertNotIn("api_key", cfg_resp["tmdb"])

            r1 = c.get("/api/tmdb/trending")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json()["items"][0]["title"], "1917")

            vid = TMP / "1917.2019.1080p.mkv"
            vid.write_bytes(b"x")
            fid = app.state.db.file_upsert(vid, {"title": "1917", "resolution": "1080p"})
            lnk = c.post("/api/tmdb/link", json={"file_id": fid, "media_type": "movie", "tmdb_id": 100})
            self.assertEqual(lnk.status_code, 200)
            self.assertEqual(lnk.json()["files"][0]["id"], fid)
            self.assertNotIn("path", lnk.json()["files"][0])

            lib = c.get("/api/tmdb/library").json()
            self.assertEqual(len(lib["entries"]), 1)
            self.assertEqual(c.delete(f"/api/tmdb/link/{fid}").json()["ok"], True)


class MediaMatcherMovieTests(unittest.TestCase):
    @staticmethod
    def movie(title, year, orig=None, alts=None, imdb_id=None):
        return {
            "media_type": "movie", "title": title, "original_title": orig or title,
            "alternative_titles": alts or [], "year": year, "imdb_id": imdb_id,
        }

    def test_movie_matrix(self):
        from hub.providers.media_matcher import MediaWork
        dune = MediaWork(self.movie("Duna", 2021, "Dune", ["Dune: Part One"]))
        wick = MediaWork(self.movie("John Wick", 2014))
        br2049 = MediaWork(self.movie("Blade Runner 2049", 2017))
        m1917 = MediaWork(self.movie("1917", 2019))
        odyssey = MediaWork(self.movie("2001: A Space Odyssey", 1968))
        fargo = MediaWork(self.movie("Fargo", 1996))

        cases = [
            (dune, "Dune.2021.2160p.WEB-DL.DDP5.1.Atmos.HEVC-GRP", True),
            (dune, "Duna (2021) Dual Audio 1080p BluRay x265", True),
            (dune, "Dune.2021.Extended.Cut.1080p.WEB-DL", True),
            (dune, "Dune.1984.1080p.BluRay.x264", False),
            (dune, "Dune.Part.Two.2024.1080p.WEB-DL", False),
            (dune, "Dune.2021.1080p.SAMPLE.mkv", False),
            (dune, "Dune.2021.Official.Trailer.1080p.mp4", False),
            (dune, "Dune.2021.S01E01.1080p.WEB-DL", False),
            (wick, "John.Wick.2014.1080p.BluRay", True),
            (wick, "John.Wick.Chapter.2.2017.1080p.BluRay", False),
            (wick, "John.Wick.2.2017.1080p.BluRay", False),
            (wick, "John.Wick.II.2017.1080p", False),
            (br2049, "Blade.Runner.2049.2017.1080p.UHD.BluRay.x265", True),
            (br2049, "Blade.Runner.1982.1080p.BluRay", False),
            (br2049, "Blade.Runner.2049.2020.1080p.WEB-DL", False),
            (m1917, "1917.2019.2160p.UHD.BluRay.REMUX", True),
            (m1917, "1917.2019.1080p.WEB-DL.Multi-Subs", True),
            (m1917, "1917.2015.1080p.BluRay", False),
            (odyssey, "2001.A.Space.Odyssey.1968.1080p.BluRay", True),
            (fargo, "Fargo.S01E01.1080p.WEB-DL", False),
        ]
        for work, rel_name, expected in cases:
            j = work.judge(rel_name)
            self.assertEqual(j.ok, expected, f"{rel_name!r} -> {j.reason} (esperado {expected})")


class MediaMatcherSeriesTests(unittest.TestCase):
    @staticmethod
    def series(title, year, orig=None, alts=None, imdb_id=None):
        return {
            "media_type": "tv", "title": title, "original_title": orig or title,
            "alternative_titles": alts or [], "year": year, "imdb_id": imdb_id,
        }

    def test_series_matrix(self):
        from hub.providers.media_matcher import MediaWork
        bb = MediaWork(self.series("Breaking Bad", 2008))
        twd = MediaWork(self.series("The Walking Dead", 2010))

        cases = [
            (bb, "Breaking.Bad.S01E02.1080p.BluRay.x264-DEMAND", 1, 2, True, True),
            (bb, "Breaking.Bad.1x02.720p.HDTV", 1, 2, True, True),
            (bb, "Breaking.Bad.S01E01-E04.1080p.WEB-DL", 1, 2, True, True),
            (bb, "Breaking.Bad.S01.Complete.1080p.BluRay", 1, 2, True, True),
            (bb, "Breaking.Bad.S01.Complete.1080p.BluRay", 1, 2, False, False),
            (bb, "Breaking.Bad.S02E02.1080p.BluRay", 1, 2, True, False),
            (bb, "Breaking.Bad.S01E03.1080p.BluRay", 1, 2, True, False),
            (bb, "Better.Call.Saul.S01E02.1080p.WEB-DL", 1, 2, True, False),
            (bb, "Breaking.Bad.S01E02.SAMPLE.mkv", 1, 2, True, False),
            (twd, "The.Walking.Dead.S01E01.1080p.BluRay", 1, 1, True, True),
            (twd, "The.Walking.Dead.Dead.City.S01E01.1080p.WEB-DL", 1, 1, True, False),
            (twd, "Fear.The.Walking.Dead.S01E01.1080p.WEB-DL", 1, 1, True, False),
        ]
        for work, rel_name, s, e, allow_pack, expected in cases:
            j = work.judge(rel_name, season=s, episode=e, allow_pack=allow_pack)
            self.assertEqual(j.ok, expected, f"{rel_name!r} -> {j.reason} (esperado {expected})")

    def test_torznab_imdbid_and_aggregate(self):
        from hub.providers.drivers import TorznabDriver
        from hub.providers.media_matcher import aggregate_media

        captured = []
        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/nzb">
          <channel>
            <item>
              <title>Dune.2021.2160p.WEB-DL.HEVC.Dual.Audio-GRP</title>
              <enclosure url="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" length="8000000000" type="application/x-bittorrent" />
              <torznab:attr name="seeders" value="42" />
            </item>
            <item>
              <title>Dune.1984.1080p.BluRay-OLD</title>
              <enclosure url="magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" length="4000000000" type="application/x-bittorrent" />
              <torznab:attr name="seeders" value="99" />
            </item>
          </channel>
        </rss>"""

        def handler(req: httpx.Request) -> httpx.Response:
            captured.append(dict(req.url.params))
            return httpx.Response(200, content=rss_xml)

        drv = TorznabDriver({"id": "tz", "name": "TZ", "driver": "torznab", "local": True,
                             "url": "http://127.0.0.1:9696/1/api", "apikey": "k1"},
                            transport=httpx.MockTransport(handler))
        meta = {"media_type": "movie", "title": "Duna", "original_title": "Dune",
                "alternative_titles": [], "year": 2021, "imdb_id": "tt1160419"}
        out = run(aggregate_media([drv], meta))
        self.assertEqual(captured[0].get("t"), "movie")
        self.assertEqual(captured[0].get("imdbid"), "1160419")
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["results"][0]["extra"]["quality"], "2160p")
        self.assertIn("Dual Audio", out["results"][0]["extra"]["audio_tags"])


class I18nAndCatalogIntegrityTests(unittest.TestCase):
    def test_lang_key_parity_across_all_languages(self):
        script = (
            "const fs=require('fs'), vm=require('vm');"
            "const load=(f)=>{const ctx={window:{AiyoriI18n:{register:(c,d)=>{ctx._out=d}}}};vm.runInNewContext(fs.readFileSync(f,'utf8'),ctx);return Object.keys(ctx._out);};"
            "const langs=['pt-BR','en','es','ja'].map(l=>[l,load('web/lang/'+l+'.js')]);"
            "console.log(JSON.stringify(Object.fromEntries(langs)));"
        )
        p = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=True)
        data = json.loads(p.stdout)
        base = set(data["pt-BR"])
        for lang, keys in data.items():
            cur = set(keys)
            self.assertEqual(cur, base, f"Chaves divergentes em {lang}: faltando={base - cur}, extras={cur - base}")

    def test_catalog_has_no_hardcoded_tracker_urls(self):
        raw = (ROOT / "hub" / "providers" / "catalog.json").read_text(encoding="utf-8")
        self.assertNotRegex(raw, r"https?://(?!(?:SEU-SERVIDOR|127\.0\.0\.1|localhost|[a-z0-9-]+\.example)(?::\d+)?(?:/|$))")


HASH = "ab" * 20


def stremio_handler(calls: list):
    """Addons falsos em hosts `.example`: um completo, um quebrado e o Cinemeta oficial simulado."""
    manifest = {"id": "t.full", "name": "Full", "version": "1", "types": ["movie", "series"],
                "resources": ["stream", "subtitles"], "catalogs": []}

    def handler(req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        calls.append(str(req.url))
        if host == "broken.example":
            if path.endswith("manifest.json"):
                return httpx.Response(200, json={**manifest, "id": "t.broken", "name": "Broken"})
            return httpx.Response(500)
        if host == "evil.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/manifest.json"})
        if host == "cat.example" and path.endswith("manifest.json"):
            return httpx.Response(200, json={**manifest, "id": "t.cat", "name": "Cats", "resources": ["catalog"], "catalogs": [
                {"type": "movie", "id": "best", "name": "Top rated", "extra": [
                    {"name": "genre", "options": ["Action", "Sci-Fi"]}, {"name": "skip"}]},
                {"type": "series", "id": "shows", "name": "Shows", "extra": [{"name": "genre", "options": ["Drama"]}]},
                {"type": "movie", "id": "hidden", "name": "Hidden", "extra": [{"name": "search", "isRequired": True}]}]})
        if path.endswith("manifest.json"):
            return httpx.Response(200, json=manifest)
        if path.startswith("/catalog/"):
            kind = path.split("/")[2]
            return httpx.Response(200, json={"metas": [{
                "id": "tt0000001", "type": kind, "name": f"Pop {kind}",
                "poster": "https://images.metahub.space/poster/a.jpg"}]})
        if path.startswith("/meta/"):
            return httpx.Response(200, json={"meta": {
                "id": "tt0000001", "type": path.split("/")[2], "name": "The Show",
                "videos": [{"id": "tt0000001:1:2", "season": 1, "episode": 2, "name": "Two"}]}})
        if path.startswith("/stream/"):
            return httpx.Response(200, json={"streams": [
                {"name": "T", "infoHash": HASH.upper(), "fileIdx": 1, "sources": ["tracker:udp://t.example:80", "dht:x"]},
                {"name": "H", "url": "https://cdn.example/v.mp4",
                 "behaviorHints": {"proxyHeaders": {"request": {"Referer": "https://a.example/", "Host": "x"}}}},
                {"name": "Y", "ytId": "abc"}]})
        if path.startswith("/subtitles/"):
            return httpx.Response(200, json={"subtitles": [{"url": "https://cdn.example/s.srt", "lang": "eng"}]})
        if path == "/s.srt":
            return httpx.Response(200, text="1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        if path == "/v.mp4":
            return httpx.Response(206, content=b"abcd", headers={"content-type": "video/mp4",
                                                                  "content-range": "bytes 0-3/4"})
        return httpx.Response(404)
    return handler


class RecordingRPC:
    def __init__(self):
        self.added: list = []

    async def add_uri(self, uris, options=None):
        self.added.append((uris, options))
        return "gid1"

    async def tell_status(self, gid):
        return {"status": "active"}

    async def get_files(self, gid):
        return []


class TestStremioCinema(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        self.old = os.environ["AIYORI_HUB_DATA"]
        os.environ["AIYORI_HUB_DATA"] = tempfile.mkdtemp(dir=TMP)
        self.calls: list = []
        self.rpc = RecordingRPC()
        self.app = create_app(stremio_transport=httpx.MockTransport(stremio_handler(self.calls)), aria2_rpc=self.rpc)
        self.client = TestClient(self.app)

    def tearDown(self):
        os.environ["AIYORI_HUB_DATA"] = self.old

    def install(self, url: str):
        return self.client.post("/api/cinema/addons", json={"url": url})

    def test_discover_catalogs_genre_and_skip(self):
        self.assertEqual(self.install("https://cat.example/manifest.json").status_code, 200)
        cats = self.client.get("/api/cinema/catalogs?type=movie").json()["catalogs"]
        best = next(c for c in cats if c["addon"] == "Cats")
        self.assertEqual((best["name"], best["genres"], best["skip"]), ("Top rated", ["Action", "Sci-Fi"], True))
        self.assertNotIn("Hidden", [c["name"] for c in cats])
        official = next(c for c in cats if c["official"])
        self.assertIn("Horror", official["genres"])
        self.calls.clear()
        res = self.client.get("/api/cinema/discover", params={
            "type": "movie", "catalog": best["key"], "genre": "Sci-Fi", "skip": 40}).json()
        self.assertTrue(any("/catalog/movie/best/genre=Sci-Fi&skip=40.json" in u for u in self.calls))
        self.assertEqual((res["items"][0]["title"], res["skip_next"], res["has_more"]), ("Pop movie", 41, True))
        none = self.client.get("/api/cinema/discover", params={"type": "movie", "catalog": best["key"], "year": 1990}).json()
        self.assertEqual(none["items"], [])
        self.calls.clear()
        self.client.get("/api/cinema/discover?type=movie&q=dune")
        self.assertTrue(any("search=dune" in u for u in self.calls))
        series = self.client.get("/api/cinema/catalogs?type=series").json()["catalogs"]
        self.assertIn(["Drama"], [c["genres"] for c in series])

    def test_restore_cinemeta(self):
        official = next(a for a in self.client.get("/api/cinema/addons").json()["addons"] if a["official"])
        self.client.delete(f"/api/cinema/addons/{official['id']}")
        after = self.client.post("/api/cinema/addons/restore").json()["addons"]
        self.assertEqual([a["official"] for a in after], [True])

    def test_manifest_url_normalization_and_ssrf(self):
        from hub.stremio import normalize_manifest_url
        self.assertEqual(normalize_manifest_url("stremio://full.example/a/manifest.json"),
                         "https://full.example/a/manifest.json")
        for bad in ("http://127.0.0.1/manifest.json", "http://192.168.0.2/manifest.json",
                    "stremio://localhost/manifest.json", "file:///manifest.json", "https://full.example/other"):
            with self.assertRaises(ValueError, msg=bad):
                normalize_manifest_url(bad)
        self.assertEqual(self.install("https://evil.example/manifest.json").status_code, 400, "redirect p/ loopback")

    def test_addons_install_persist_toggle_reorder_remove(self):
        names = lambda r: [a["name"] for a in r.json()["addons"]]  # noqa: E731
        self.assertEqual(names(self.client.get("/api/cinema/addons")), ["Cinemeta"])
        r = self.install("stremio://full.example/token123/manifest.json")
        self.assertEqual(names(r), ["Cinemeta", "Full"])
        self.assertNotIn("token123", r.text, "URL do addon não volta ao navegador")
        full = r.json()["addons"][1]["id"]
        r = self.client.patch(f"/api/cinema/addons/{full}", json={"move": -1, "enabled": False})
        self.assertEqual((names(r), r.json()["addons"][0]["enabled"]), (["Full", "Cinemeta"], False))
        cinemeta = r.json()["addons"][1]["id"]
        self.client.delete(f"/api/cinema/addons/{cinemeta}")
        from hub.stremio import StremioClient
        self.assertEqual([a["manifest"]["name"] for a in StremioClient(self.app.state.db).addons()], ["Full"],
                         "Cinemeta removido não volta")

    def test_aggregation_survives_broken_addon(self):
        self.install("https://full.example/manifest.json")
        self.install("https://broken.example/manifest.json")
        rows = self.client.get("/api/cinema/home").json()["rows"]
        self.assertEqual([r["type"] for r in rows], ["movie", "series"])
        self.assertEqual(rows[0]["items"][0]["poster"], "https://images.metahub.space/poster/a.jpg")
        self.assertTrue(self.client.get("/api/cinema/search?q=x").json()["items"])
        meta = self.client.get("/api/cinema/meta/series/tt0000001").json()
        self.assertEqual(meta["item"]["videos"][0]["id"], "tt0000001:1:2")
        groups = self.client.get("/api/cinema/streams/series/tt0000001:1:2").json()["groups"]
        by = {g["addon"]: g for g in groups}
        self.assertTrue(by["Broken"]["error"])
        self.assertEqual([s["kind"] for s in by["Full"]["streams"]], ["torrent", "http"])
        self.assertNotIn(HASH, json.dumps(groups).lower(), "infoHash/URL ficam no servidor")

    def test_download_builds_magnet_with_file_index(self):
        self.install("https://full.example/manifest.json")
        streams = self.client.get("/api/cinema/streams/series/tt0000001:1:2").json()["groups"][0]["streams"]
        r = self.client.post("/api/cinema/download", json={"token": streams[0]["token"]})
        self.assertEqual(r.status_code, 200, r.text)
        magnet = self.rpc.added[0][0][0]
        self.assertIn(f"xt=urn:btih:{HASH}", magnet)
        self.assertIn("tr=udp%3A%2F%2Ft.example%3A80", magnet)
        self.assertIn("tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce", magnet)
        row = self.app.state.db.dl_list()[0]
        self.assertEqual((row["selected_files"], row["tmdb_key"], row["season_number"], row["episode_number"]),
                         ([2], "tv:tt0000001", 1, 2))

    def test_magnet_for_injects_default_trackers_without_duplicates(self):
        from hub.stremio import DEFAULT_TRACKERS, magnet_for
        m_empty = magnet_for({"infoHash": HASH, "trackers": []}, "Matrix")
        self.assertIn(f"xt=urn:btih:{HASH}", m_empty)
        self.assertIn("tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce", m_empty)
        custom = DEFAULT_TRACKERS[0]
        m_dup = magnet_for({"infoHash": HASH, "trackers": [custom, "udp://custom.example:80"]}, "Matrix")
        self.assertEqual(m_dup.count("tracker.opentrackr.org"), 1)
        self.assertIn("tr=udp%3A%2F%2Fcustom.example%3A80", m_dup)

    def test_cinema_aria2_stream_telemetry_zero_peers_and_unavailable(self):
        from hub import cinema_stream
        from hub.downloaders.aria2 import Aria2Error

        class FakeStreamRPC:
            def __init__(self, mode: str):
                self.mode = mode
                self.opts: list[tuple[str, dict]] = []
                self.unpaused: list[str] = []
                self.added: list[tuple[list[str], dict]] = []
                self.polls = 0

            async def add_uri(self, uris, options=None):
                self.added.append((uris, options or {}))
                return "meta-gid"

            async def call(self, method, *params):
                if method == "aria2.tellStatus":
                    gid = params[0]
                    if self.mode == "zero_peers":
                        return {"status": "active", "connections": "0", "numSeeders": "0", "downloadSpeed": "0"}
                    if gid == "meta-gid":
                        return {"status": "complete", "followedBy": ["real-gid"], "connections": "4", "numSeeders": "2"}
                    self.polls += 1
                    root = Path(self.added[0][1]["dir"])
                    target = root / "movie.mkv"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"0" * 64)
                    return {
                        "status": "active",
                        "bitfield": "f0",
                        "pieceLength": str(64),
                        "completedLength": str(64),
                        "totalLength": str(64),
                        "downloadSpeed": "1048576",
                        "connections": "7",
                        "numSeeders": "3",
                    }
                return {}

            async def get_files(self, gid):
                root = Path(self.added[0][1]["dir"])
                return [
                    {"index": "1", "path": str(root / "sample.txt"), "length": "10"},
                    {"index": "2", "path": str(root / "movie.mkv"), "length": "64"},
                ]

            async def change_option(self, gid, options):
                self.opts.append((gid, options))

            async def unpause(self, gid):
                self.unpaused.append(gid)

            async def remove(self, gid):
                return "OK"

            async def remove_result(self, gid):
                return "OK"

        async def run_cases():
            root = Path(tempfile.mkdtemp(dir=TMP))
            info = {"vid": "tt0133093", "title": "The Matrix", "key": "movie:tt0133093", "season": None, "episode": None,
                    "addon": "Test", "mtype": "movie",
                    "stream": {"kind": "torrent", "infoHash": HASH, "fileIdx": 1, "trackers": []}}

            rpc_ok = FakeStreamRPC("ok")
            cs_ok = cinema_stream.CinemaStreams(root / "ok", lambda: _ret(rpc_ok), lambda: "")
            s_ok = cinema_stream.Session("sid1", info)
            await cs_ok._aria2(s_ok)
            v_ok = s_ok.view()
            self.assertEqual(rpc_ok.opts[0][1]["select-file"], "2")
            self.assertEqual(rpc_ok.opts[0][1]["bt-prioritize-piece"], "head=10M,tail=10M")
            self.assertEqual(rpc_ok.unpaused, ["real-gid"])
            self.assertEqual((v_ok["peers"], v_ok["seeders"], v_ok["download_speed"], v_ok["state"]),
                             (7, 3, 1048576, "buffering"))

            rpc_zero = FakeStreamRPC("zero_peers")
            cs_zero = cinema_stream.CinemaStreams(root / "zero", lambda: _ret(rpc_zero), lambda: "")
            s_zero = cinema_stream.Session("sid2", info)
            with mock.patch.object(cinema_stream, "ZERO_PEERS_SECONDS", 0.05):
                await cs_zero._prepare(s_zero, "http://127.0.0.1/raw")
            v_zero = s_zero.view()
            self.assertEqual((v_zero["state"], v_zero["error_code"]), ("error", "addon:no_peers"))

            async def fail_aria2():
                raise Aria2Error("aria2c missing")

            cs_fail = cinema_stream.CinemaStreams(root / "fail", fail_aria2, lambda: "")
            s_fail = cinema_stream.Session("sid3", info)
            await cs_fail._prepare(s_fail, "http://127.0.0.1/raw")
            v_fail = s_fail.view()
            self.assertEqual((v_fail["state"], v_fail["error_code"]), ("error", "addon:aria2_unavailable"))

        async def _ret(val):
            return val

        asyncio.run(run_cases())

    def test_http_stream_session_plays_as_file_with_addon_subtitles(self):
        self.install("https://full.example/manifest.json")
        token = self.client.get("/api/cinema/streams/movie/tt0000001").json()["groups"][0]["streams"][1]["token"]
        probe = media.Probe(duration=60, video=[media.Track(0, "video", "h264")],
                            audio=[media.Track(1, "audio", "aac")])
        with mock.patch.object(media, "probe", return_value=probe), self.client as c:
            sid = c.post("/api/cinema/play", json={"token": token}).json()["sid"]
            for _ in range(50):
                if c.get(f"/api/cinema/play/{sid}").json()["state"] != "buffering":
                    break
                time.sleep(0.05)
            info = c.get(f"/api/files/{sid}").json()
            self.assertEqual((info["cinema"], info["mode"], info["queue"]), (True, "direct", []))
            track = info["subtitles"][0]
            cues = c.get(f"/api/files/{sid}/cues?track={track['key']}&translate=false").json()["cues"]
            self.assertEqual(cues[0]["text"], "Hello")
            r = c.get(f"/api/files/{sid}/stream", headers={"Range": "bytes=0-3"})
            self.assertEqual((r.status_code, r.content), (206, b"abcd"))
            self.assertEqual(c.post("/api/progress", json={"file_id": sid, "position": 5, "duration": 60}).status_code, 200)
            self.assertTrue(c.post(f"/api/cinema/play/{sid}/stop").json()["ok"])
            self.assertEqual(c.get(f"/api/files/{sid}").status_code, 404)

    def test_cinema_study_progress_vocab_and_vtt(self):
        self.install("https://full.example/manifest.json")
        db = self.app.state.db
        db.progress_put("a" * 20, 30, 100)   # registro de anime preexistente
        anime = self.client.post("/api/vocab", json={"termo": "neko", "titulo": "Anime"}).json()["item"]
        token = self.client.get("/api/cinema/streams/series/tt0000001:1:2").json()["groups"][0]["streams"][1]["token"]
        probe = media.Probe(duration=60, video=[media.Track(0, "video", "h264")], audio=[media.Track(1, "audio", "aac")])
        with mock.patch.object(media, "probe", return_value=probe), self.client as c:
            sid = c.post("/api/cinema/play", json={"token": token}).json()["sid"]
            for _ in range(50):
                if c.get(f"/api/cinema/play/{sid}").json()["state"] != "buffering":
                    break
                time.sleep(0.05)
            info = c.get(f"/api/files/{sid}").json()
            o = info["origin"]
            self.assertEqual((o["imdb_id"], o["season"], o["episode"], o["title"]), ("tt0000001", 1, 2, "The Show"))
            n = info["subtitles"][0]["key"][1:]
            vtt = c.get(f"/api/files/{sid}/subtitles/{n}.vtt")
            self.assertIn("text/vtt", vtt.headers["content-type"])
            self.assertTrue(vtt.text.startswith("WEBVTT"))
            self.assertIn("00:00:01.000 --> 00:00:02.000\nHello", vtt.text)
            self.assertEqual(c.get(f"/api/files/{sid}/subtitles/999999.vtt").status_code, 404)
            c.post("/api/progress", json={"file_id": sid, "position": 20, "duration": 60})
            item = c.get("/api/cinema/continue").json()["items"][0]
            self.assertEqual((item["vid"], item["position"], item["file_id"]), ("tt0000001:1:2", 20, None))
            self.assertEqual(c.get("/api/cinema/meta/series/tt0000001").json()["resume"]["episode"], 2)
            self.assertEqual(c.get(f"/api/files/{sid}").json()["file"]["position"], 20)
            saved = c.post("/api/vocab", json={"termo": "hello", "titulo": "The Show S01E02", "imdb_id": "tt0000001",
                                               "temporada": 1, "episodio": 2, "tempo": "0:01"}).json()["item"]
            self.assertEqual((saved["imdb_id"], saved["temporada"], saved["episodio"]), ("tt0000001", "1", "2"))
            items = {i["id"]: i for i in c.get("/api/vocab").json()["items"]}
            self.assertEqual((items[anime["id"]]["titulo"], items[anime["id"]].get("imdb_id") or ""), ("Anime", ""))
            c.post("/api/progress", json={"file_id": sid, "position": 59, "duration": 60})
            self.assertEqual(c.get("/api/cinema/continue").json()["items"], [], "terminado sai da fileira")
            self.assertEqual(db.progress_get("a" * 20)["position"], 30)

    def test_addon_errors_are_translatable_codes(self):
        for url, code in (("https://full.example/other", "addon:manifest_suffix"),
                          ("http://127.0.0.1/manifest.json", "addon:blocked_url")):
            r = self.install(url)
            self.assertEqual((r.status_code, r.json()["detail"]), (400, code))
        raw = "".join((ROOT / "hub" / f).read_text(encoding="utf-8") for f in ("stremio.py", "cinema_stream.py"))
        codes = set(re.findall(r"addon:([a-z_]+)", raw))
        for lang in ("pt-BR", "en", "es", "ja"):
            text = (ROOT / "web" / "lang" / f"{lang}.js").read_text(encoding="utf-8")
            self.assertEqual([c for c in sorted(codes) if f"addon_err.{c}" not in text], [], lang)

    def test_aria2_piece_map_and_file_choice(self):
        from hub.cinema_stream import has_pieces, pick_file
        self.assertTrue(has_pieces("c0", 0, 1))
        self.assertFalse(has_pieces("c0", 1, 2))
        self.assertFalse(has_pieces("", 0, 0))
        files = [{"path": "a.nfo", "length": "999"}, {"path": "b.mkv", "length": "10"}, {"path": "c.mkv", "length": "50"}]
        self.assertEqual((pick_file(files, None), pick_file(files, 1)), (3, 2))

    def test_cinema_config_and_backup_without_addon_tokens(self):
        self.assertEqual(self.client.post("/api/config", json={"cinema": {"playback_mode": "download"}})
                         .json()["cinema"]["playback_mode"], "download")
        self.assertEqual(self.client.post("/api/config", json={"cinema": {"torrserver_url": "http://10.0.0.1:8090"}})
                         .status_code, 400)
        self.install("https://full.example/secret-token/manifest.json")
        raw = self.client.get("/api/backup/export").content
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertNotIn(b"secret-token", z.read("hub.db"))

    def test_only_official_addon_url_is_hardcoded(self):
        found = set()
        for f in [*(ROOT / "hub").rglob("*.py"), *(ROOT / "web").rglob("*.js")]:
            found |= set(re.findall(r"https?://[^\s\"'`]+/manifest\.json", f.read_text(encoding="utf-8")))
        self.assertEqual({u for u in found if "…" not in u and "..." not in u},
                         {"https://v3-cinemeta.strem.io/manifest.json"})


def anime_handler(calls: list):
    manifest = {"id": "a.kitsu", "name": "AniStreams", "version": "1", "types": ["anime", "movie", "series"],
                "idPrefixes": ["kitsu"], "resources": ["stream", "subtitles", "catalog", "meta"],
                "catalogs": [{"type": "anime", "id": "x"}]}

    def handler(req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        calls.append(str(req.url))
        if host == "nostream.example":
            return httpx.Response(200, json={**manifest, "id": "a.cat", "resources": ["catalog"]})
        if path.endswith("manifest.json"):
            return httpx.Response(200, json={**manifest, "name": host.split(".")[0]})
        if host == "down.example":
            return httpx.Response(500)
        if path.startswith("/stream/"):
            return httpx.Response(200, json={"streams": [
                {"name": "T", "infoHash": HASH, "fileIdx": 0, "behaviorHints": {"filename": "[G] Frieren - 02 (1080p).mkv"}},
                {"name": "bad", "infoHash": "cd" * 20, "behaviorHints": {"filename": "[G] Totally Different Show - 02.mkv"}},
                {"name": "H", "url": "https://cdn.example/v.mkv"}]})
        if path.startswith("/subtitles/"):
            return httpx.Response(200, json={"subtitles": [{"url": "https://cdn.example/s.srt", "lang": "eng"}]})
        if path == "/s.srt":
            return httpx.Response(200, text="1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        return httpx.Response(404)
    return handler


MAPPING = [{"anilist_id": 154587, "kitsu_id": 46474, "mal_id": 52991, "imdb_id": "tt22248376"},
           {"anilist_id": 1, "kitsu_id": 5, "imdb_id": "tt0000009", "season": {"tvdb": 1}},
           {"anilist_id": 2, "kitsu_id": 6, "imdb_id": "tt0000009", "season": {"tvdb": 2}}]


class TestAnimeAddons(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        self.old = os.environ["AIYORI_HUB_DATA"]
        os.environ["AIYORI_HUB_DATA"] = tempfile.mkdtemp(dir=TMP)
        self.calls: list = []
        self.rpc = RecordingRPC()
        self.app = create_app(stremio_transport=httpx.MockTransport(anime_handler(self.calls)), aria2_rpc=self.rpc,
                              anime_ids_transport=httpx.MockTransport(lambda r: httpx.Response(200, json=MAPPING)))
        self.client = TestClient(self.app)
        self.db = self.app.state.db
        self.db.media_put({"id": 154587, "title": {"romaji": "Sousou no Frieren", "english": "Frieren"},
                           "format": "TV", "episodes": 28, "relations": {}, "synonyms": []})

    def tearDown(self):
        os.environ["AIYORI_HUB_DATA"] = self.old

    def add(self, url, scope="anime"):
        return self.client.post(f"/api/{scope}/addons", json={"url": url})

    def names(self, scope):
        return [a["name"] for a in self.client.get(f"/api/{scope}/addons").json()["addons"]]

    def test_scopes_are_isolated(self):
        url = "https://good.example/manifest.json"
        self.assertEqual(self.names("anime"), [])
        self.assertEqual(self.add(url).status_code, 200)
        self.assertEqual((self.names("anime"), self.names("cinema")), (["good"], ["Cinemeta"]))
        self.assertEqual(self.add(url, "cinema").status_code, 200, "a mesma URL vale nos dois escopos")
        anime = self.client.get("/api/anime/addons").json()["addons"][0]["id"]
        cine = [a for a in self.client.get("/api/cinema/addons").json()["addons"] if a["name"] == "good"][0]["id"]
        self.assertEqual(self.client.delete(f"/api/cinema/addons/{anime}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/anime/addons/{cine}").status_code, 404)
        self.assertEqual(self.client.patch(f"/api/anime/addons/{cine}", json={"enabled": False}).status_code, 404)
        self.client.delete(f"/api/anime/addons/{anime}")
        self.assertEqual((self.names("anime"), "good" in self.names("cinema")), ([], True))
        r = self.add("https://nostream.example/manifest.json")
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "addon:no_stream"))
        self.assertEqual(self.add("http://127.0.0.1/manifest.json").status_code, 400)

    def test_old_addons_table_migrates_to_cinema_scope(self):
        import sqlite3
        from hub.db import Database
        path = Path(tempfile.mkdtemp(dir=TMP)) / "old.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE stremio_addons (id TEXT PRIMARY KEY, url TEXT UNIQUE NOT NULL, manifest TEXT NOT NULL, "
                    "enabled INTEGER DEFAULT 1, position INTEGER NOT NULL)")
        con.execute("INSERT INTO stremio_addons VALUES ('a','https://x.example/manifest.json','{}',1,1)")
        con.commit()
        con.close()
        for _ in range(2):
            db = Database(path)
            self.assertEqual(([a["id"] for a in db.stremio_addons()], db.stremio_addons("anime")), (["a"], []))
            db.close()

    def test_ids_mapping_cache_and_offline_fallback(self):
        import asyncio
        from hub.anime_ids import AnimeIds, candidates
        ids = asyncio.run(AnimeIds(self.db, httpx.MockTransport(lambda r: httpx.Response(200, json=MAPPING))).resolve(154587))
        self.assertEqual(candidates(ids, 2, "TV", 28)[0], ("series", "kitsu:46474:2"))
        self.assertEqual(candidates(ids, None, "MOVIE", 1)[0], ("movie", "kitsu:46474"))
        self.assertNotIn("tt", " ".join(v for _, v in candidates(ids, 2, "TV", 28)), "série longa não usa IMDb")
        offline = AnimeIds(self.db, httpx.MockTransport(lambda r: httpx.Response(500)))
        self.assertEqual(asyncio.run(offline.resolve(154587))["kitsu"], 46474, "cache SQLite")
        self.assertEqual(asyncio.run(offline.resolve(1))["imdb"], "", "IMDb repetido é ambíguo")
        self.db.anime_ids_replace([])
        self.db._exec("DELETE FROM anime_ids")
        miss = asyncio.run(offline.resolve(154587, 52991))
        self.assertEqual((miss["kitsu"], miss["mal"]), (None, 52991))

    def test_sources_play_progress_and_download(self):
        self.add("https://good.example/manifest.json")
        self.add("https://down.example/manifest.json")
        r = self.client.get("/api/media/154587/sources?episode=2").json()
        by = {g["addon"]: g for g in r["addons"]}
        self.assertTrue(by["down"]["error"])
        self.assertEqual([s["name"] for s in by["good"]["streams"]].count("bad"), 0, "outra obra é descartada")
        self.assertEqual({s["source_kind"] for s in by["good"]["streams"]}, {"addon"})
        self.assertEqual(r["providers"], 0)
        self.assertNotIn(HASH, json.dumps(r))
        self.assertTrue(any("/stream/series/kitsu:46474:2.json" in u for u in self.calls))
        self.assertFalse(any("/catalog/" in u or "/meta/" in u for u in self.calls))
        streams = {s["name"]: s["token"] for s in by["good"]["streams"]}
        self.assertEqual(self.client.post("/api/cinema/download", json={"token": streams["T"]}).status_code, 200)
        row = self.db.dl_list()[0]
        self.assertEqual((row["anilist_id"], row["episode_number"], row["tmdb_key"]), (154587, 2, None))
        probe = media.Probe(duration=100, video=[media.Track(0, "video", "h264")], audio=[media.Track(1, "audio", "aac")],
                            subtitles=[media.Track(2, "subtitle", "ass")])
        with mock.patch.object(media, "probe", return_value=probe), self.client as c:
            sid = c.post("/api/cinema/play", json={"token": streams["H"]}).json()["sid"]
            for _ in range(50):
                if c.get(f"/api/cinema/play/{sid}").json()["state"] != "buffering":
                    break
                time.sleep(0.05)
            info = c.get(f"/api/files/{sid}").json()
            self.assertEqual((info["origin"], info["file"]["media_id"], info["file"]["episode"]), (None, 154587, 2))
            kinds = {t["key"]: t["kind"] for t in info["subtitles"]}
            self.assertIn("embedded", kinds.values())
            self.assertEqual(kinds[info["original"]], "external")
            c.post("/api/progress", json={"file_id": sid, "position": 30, "duration": 100})
            item = c.get("/api/continue").json()["items"][0]
            self.assertEqual((item["stream"], item["media"]["id"], item["file"]["episode"]), (True, 154587, 2))
            self.assertEqual(c.get("/api/cinema/continue").json()["items"], [])
            card = c.post("/api/vocab", json={"termo": "x", "anilist_id": 154587}).json()["item"]
            self.assertEqual(card["anilist_id"], "154587")


class TestStreamTagsAndExtras(unittest.TestCase):
    def setUp(self):
        self.old = os.environ["AIYORI_HUB_DATA"]
        os.environ["AIYORI_HUB_DATA"] = tempfile.mkdtemp(dir=TMP)

    def tearDown(self):
        os.environ["AIYORI_HUB_DATA"] = self.old

    def test_classifies_audio_and_subtitles_and_strips_emoji(self):
        from hub.stream_tags import classify, clean
        flag = lambda c: "".join(chr(0x1F1E6 + ord(x) - 65) for x in c)  # noqa: E731
        t = classify({"name": "Torrentio\n4k", "title": f"Movie.2160p.MULTi\n\U0001F464 240\nMulti Audio / {flag('GB')} / {flag('BR')} / {flag('JP')}"})
        self.assertEqual((t["audio"], t["subs"], t["quality"]), (["en", "ja", "multi", "pt"], [], "2160p"))
        t = classify({"title": f"Show\nMulti Subs / {flag('GB')} / {flag('ES')}"})
        self.assertEqual((t["audio"], t["subs"]), ([], ["en", "es", "multi"]))
        self.assertEqual(classify({"title": "Filme 1080p DUBLADO"})["audio"], ["pt"])
        self.assertEqual(classify({"filename": "Filme.2020.WEB-DL.DUAL.5.1.mkv"})["audio"], ["dual", "multi"])
        t = classify({"title": "Film.1080p.MultiSub.ENG"})
        self.assertEqual((t["audio"], t["subs"]), (["en"], ["multi"]))
        t = classify({"title": "Film PT-BR SUB Legendado"})
        self.assertEqual((t["audio"], t["subs"]), ([], ["pt", "subbed"]))
        self.assertEqual(classify({"title": "Film.BRRip.x264"})["audio"], [])
        self.assertEqual(clean(f"\U0001F464 240 \U0001F4BE 24 GB \u2699\ufe0f EXT\n{flag('GB')} / {flag('RU')}"),
                         "Seeds 240 · 24 GB · EXT\nGB / RU")

    def run_extras(self, with_key: bool):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        def addons(req):
            path = req.url.path
            if path.startswith("/meta/"):
                return httpx.Response(200, json={"meta": {"id": "tt0000001", "type": "movie", "name": "Dune",
                                                          "genres": ["Drama"], "cast": ["Ana Lima"]}})
            if "search=" in path:
                art = "https://images.metahub.space/p.jpg"
                two = {"id": "tt0000002", "type": "movie", "name": "Dune: Part Two", "poster": art}
                clones = [{"id": f"tt00001{n:02}", "type": "movie", "name": f"Dune {n}", "poster": art} for n in range(2, 14)]
                return httpx.Response(200, json={"metas": [two, two, {"id": "tt0000003", "type": "movie", "name": "Dunes of Joy", "poster": art},
                                                           {"id": "tt0000004", "type": "movie", "name": "Dune: No Poster"}, *clones]})
            if path.startswith("/catalog/"):
                return httpx.Response(200, json={"metas": [{"id": "tt0000001", "type": "movie", "name": "Dune"},
                                                           {"id": "tt0000009", "type": "movie", "name": "Other", "imdbRating": "7.1"}]})
            return httpx.Response(404)

        def tmdb(req):
            path = req.url.path
            if "/find/" in path:
                return httpx.Response(200, json={"movie_results": [{"id": 10}]})
            if path.endswith("/movie/10"):
                return httpx.Response(200, json={"belongs_to_collection": {"id": 5},
                    "credits": {"cast": [{"name": "Actor", "character": "Hero", "profile_path": "/a.jpg"}]},
                    "recommendations": {"results": [{"id": 30, "title": "Rec", "vote_average": 8.26}]}})
            if path.endswith("/collection/5"):
                return httpx.Response(200, json={"parts": [{"id": 10, "title": "Dune"}, {"id": 11, "title": "Dune 2"}]})
            if path.endswith("/movie/30/external_ids"):
                return httpx.Response(200, json={"imdb_id": "tt0000030"})
            return httpx.Response(404)

        app = create_app(stremio_transport=httpx.MockTransport(addons), tmdb_transport=httpx.MockTransport(tmdb))
        client = TestClient(app)
        client.post("/api/config", json={"tmdb": {"api_key": "tmdb_test_key_123456"} if with_key else {"clear_api_key": True}})
        return client, client.get("/api/cinema/extras/movie/tt0000001").json()

    def test_extras_with_tmdb(self):
        client, r = self.run_extras(True)
        self.assertEqual((r["cast"][0]["name"], r["cast"][0]["actor"], r["cast"][0]["role"]), ("Hero", "Actor", "MAIN"))
        self.assertTrue(r["cast"][0]["image"].startswith("https://image.tmdb.org/"))
        self.assertEqual([i["id"] for i in r["related"]], ["tmdb-11"])
        self.assertEqual((r["recommendations"][0]["id"], r["recommendations"][0]["score"]), ("tmdb-30", "8.3"))
        self.assertEqual(client.get("/api/cinema/resolve/movie/30").json()["imdb_id"], "tt0000030")
        meta = client.get("/api/cinema/meta/movie/tt0000001").json()
        self.assertEqual(meta["cast"][0]["actor"], "Actor")
        self.assertEqual([i["id"] for i in meta["related"]], ["tmdb-11"])
        self.assertEqual([i["id"] for i in meta["recommendations"]], ["tmdb-30"])

    def test_extras_without_tmdb_use_addons(self):
        client, r = self.run_extras(False)
        self.assertEqual((r["cast"][0]["name"], r["cast"][0]["image"]), ("Ana Lima", ""))
        titles = [i["title"] for i in r["related"]]
        self.assertEqual((len(titles), len(set(titles))), (8, 8))
        self.assertIn("Dune: Part Two", titles)
        self.assertNotIn("Dune: No Poster", titles)
        self.assertEqual(r["cast"][0]["role"], "CAST")
        self.assertEqual([(i["id"], i["score"]) for i in r["recommendations"]], [("tt0000009", "7.1")])
        meta = client.get("/api/cinema/meta/movie/tt0000001").json()
        self.assertEqual(meta["cast"][0]["name"], "Ana Lima")
        self.assertEqual(len(meta["related"]), 8)
        self.assertEqual([(i["id"], i["score"]) for i in meta["recommendations"]], [("tt0000009", "7.1")])

    def test_franchise_matches_multiword_sequels_without_colon(self):
        from hub.cinema_extras import _franchise
        class FakeStremio:
            async def search(self, q, mtype):
                art = "https://images.metahub.space/p.jpg"
                return {"items": [
                    {"id": "tt0133093", "type": "movie", "title": "The Matrix", "poster": art, "year": 1999},
                    {"id": "tt0234215", "type": "movie", "title": "The Matrix Reloaded", "poster": art, "year": 2003},
                    {"id": "tt0242653", "type": "movie", "title": "The Matrix Revolutions", "poster": art, "year": 2003},
                    {"id": "tt9999999", "type": "movie", "title": "Matrix Something Else", "poster": art, "year": 2020},
                ]}
        res = asyncio.run(_franchise(FakeStremio(), {"id": "tt0133093", "title": "The Matrix"}, "movie"))
        self.assertEqual([i["id"] for i in res], ["tt0234215", "tt0242653"])


    def test_meta_description_fallbacks(self):
        from hub.stremio import norm_meta
        base = {"id": "tt0000001", "type": "movie", "name": "Dune", "releaseInfo": "2021", "originalTitle": "Dune: Part One"}
        for key in ("description", "overview", "plot"):
            m = norm_meta({**base, key: "Sinopse"}, "movie")
            self.assertEqual(m["overview"], "Sinopse", key)
        m = norm_meta(base, "movie")
        self.assertEqual((m["overview"], m["original_title"], m["release_info"], m["year"]), ("", "Dune: Part One", "2021", 2021))

    def test_cinema_favorites(self):
        client, _ = self.run_extras(False)
        body = {"type": "movie", "title": "Dune", "year": 2021, "poster": "https://evil.example/x.jpg"}
        self.assertEqual(client.post("/api/cinema/favorites/tt0000001", json=body).status_code, 200)
        items = client.get("/api/cinema/favorites").json()["items"]
        self.assertEqual([(i["id"], i["poster"]) for i in items], [("tt0000001", "")])
        self.assertTrue(client.get("/api/cinema/meta/movie/tt0000001").json()["favorite"])
        client.delete("/api/cinema/favorites/tt0000001")
        self.assertEqual(client.get("/api/cinema/favorites").json()["items"], [])


class TestCinemaSettings(unittest.TestCase):
    """Preferências próprias do Cinema, pastas separadas e rotas só do computador."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from hub.server import create_app

        self.old = os.environ["AIYORI_HUB_DATA"]
        self.root = Path(tempfile.mkdtemp(dir=TMP))
        os.environ["AIYORI_HUB_DATA"] = str(self.root / "data")
        self.app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                              stremio_transport=httpx.MockTransport(lambda r: httpx.Response(200, text="MatriX.1")))
        self.client = TestClient(self.app)

    def tearDown(self):
        os.environ["AIYORI_HUB_DATA"] = self.old

    def post(self, **cinema):
        return self.client.post("/api/config", json={"cinema": cinema})

    def test_persists_and_validates_without_touching_anime_appearance(self):
        before = self.client.get("/api/config").json()
        self.assertEqual((before["cinema"]["theme"], before["cinema"]["hero_autoplay"],
                          before["cinema"]["cover_accent"]), ("crimson", True, False))
        folder = str(self.root / "movies")
        res = self.post(theme="midnight", accent_color="#12abef", preferred_quality="2160p", preferred_audio="pt-BR",
                        hero_autoplay=False, library_folders=[folder, folder, " "], playback_mode="aria2")
        self.assertEqual(res.status_code, 200)
        saved = self.client.get("/api/config").json()
        self.assertEqual((saved["cinema"]["theme"], saved["cinema"]["accent_color"], saved["cinema"]["library_folders"],
                          saved["cinema"]["hero_autoplay"], saved["cinema"]["preferred_audio"]),
                         ("midnight", "#12ABEF", [folder], False, "pt-BR"))
        self.assertEqual(saved["appearance"], before["appearance"])
        self.assertEqual(saved["library"]["paths"], before["library"]["paths"])
        for bad in ({"theme": "light"}, {"accent_color": "red"}, {"accent_color": "#12345"}, {"preferred_quality": "8k"},
                    {"preferred_audio": "fr"}, {"library_folders": ["relativa"]}, {"downloads_dir": "x"},
                    {"torrserver_url": "http://192.168.0.2:8090"}):
            self.assertEqual(self.post(**bad).status_code, 400, bad)

    def test_cache_clear_engine_test_and_lan_block(self):
        from fastapi.testclient import TestClient
        db = self.app.state.db
        db.stremio_cache_put("catalog:x", {"a": 1})
        db.tmdb_cache_put("trending:x", {"a": 1})
        self.assertEqual(self.client.post("/api/cinema/cache/clear").json()["removed"], 2)
        self.assertIsNone(db.stremio_cache_get("catalog:x"))
        self.assertTrue(db.stremio_cache_get("seeded"))
        ok = self.client.post("/api/cinema/engine/test", json={"torrserver_url": "http://127.0.0.1:8090"}).json()
        self.assertEqual((ok["ok"], ok["version"]), (True, "MatriX.1"))
        self.assertEqual(self.client.post("/api/cinema/engine/test",
                                          json={"torrserver_url": "http://example.com:80"}).status_code, 400)
        self.client.post("/api/config", json={"lan_enabled": True})
        remote = TestClient(self.app, client=("192.168.0.50", 50123))
        for url in ("/api/cinema/cache/clear", "/api/cinema/engine/test", "/api/cinema/library/scan"):
            self.assertIn(remote.post(url).status_code, (401, 403), url)
        token = self.app.state.pairing.load()["token"]
        remote.get("/pair", params={"token": token}, follow_redirects=False)
        self.assertEqual(remote.post("/api/cinema/cache/clear").status_code, 403)

    def test_cinema_folders_stay_out_of_anime_library(self):
        anime, movies = self.root / "anime", self.root / "movies"
        for f in (anime / "Show - 01.mkv", movies / "Film (2020).mkv"):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
        self.client.post("/api/config", json={"library": {"paths": [str(anime)]},
                                              "cinema": {"library_folders": [str(movies)]}})
        self.assertEqual(self.client.post("/api/cinema/library/scan").json(), {"files": 1, "removed": 0})
        self.assertEqual(self.client.post("/api/library/scan").json()["files"], 1)
        names = [f["name"] for f in self.client.get("/api/library").json()["unmatched"]]
        self.assertEqual(names, ["Show - 01.mkv"])
        cinema = [f["name"] for f in self.client.get("/api/tmdb/library").json()["unlinked_files"]]
        self.assertEqual(cinema, ["Film (2020).mkv"])     # varredura de Animes não podou o filme
        (movies / "Film (2020).mkv").unlink()
        self.assertEqual(self.client.post("/api/cinema/library/scan").json()["removed"], 1)

    def test_preferred_sources_come_first(self):
        from hub.cinema_settings import sort_streams
        streams = [{"name": "A 720p"}, {"name": "B 1080p"}, {"name": "C 1080p Dublado"}]
        prefs = {"preferred_quality": "1080p", "preferred_audio": "pt-BR"}
        self.assertEqual([s["name"][0] for s in sort_streams(streams, prefs)], ["C", "B", "A"])
        self.assertEqual(sort_streams(streams, {}), streams)


class AutoNextTests(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("AIYORI_HUB_DATA", "")
        self.root = Path(tempfile.mkdtemp(dir=TMP))
        os.environ["AIYORI_HUB_DATA"] = str(self.root / "data")
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.video = self.root / "src.mkv"
        self.video.write_bytes(b"\x00" * 1024)
        self.aria2 = FakeAria2(self.video)

        def stremio_handler(req: httpx.Request) -> httpx.Response:
            u = str(req.url)
            if u.endswith("/manifest.json"):
                return httpx.Response(200, json={
                    "id": "t.auto", "name": "AutoAddon", "version": "1",
                    "types": ["movie", "series"], "resources": ["stream"], "catalogs": [],
                })
            if "/stream/series/" in u:
                return httpx.Response(200, json={"streams": [
                    {"name": "Torrentio\n720p", "title": "Show.S01E02.720p.WEB-DL-Other\nS: 50",
                     "infoHash": "1" * 40, "fileIdx": 0},
                    {"name": "Torrentio\n1080p PT-BR", "title": "Show.S01E02.1080p.WEB-DL.Dual.PT-BR-GrupX\nS: 20",
                     "infoHash": "2" * 40, "fileIdx": 0},
                ]})
            return httpx.Response(200, json={"streams": []})

        from hub.downloaders.aria2 import Aria2RPC
        from hub.server import create_app
        from fastapi.testclient import TestClient

        self.rpc = Aria2RPC(self.aria2.url, self.aria2.secret)
        self.app = create_app(
            aria2_rpc=self.rpc,
            stremio_transport=httpx.MockTransport(stremio_handler),
        )
        self.client = TestClient(self.app)
        self.client.post("/api/cinema/addons", json={"url": "https://auto.example/manifest.json"})
        self.client.post("/api/config", json={
            "library": {"paths": [str(self.lib)]},
            "downloads": {"dir": str(self.lib), "pretranslate": False,
                          "auto_next_enabled": True, "auto_next_stream_limit": "1500K"},
            "cinema": {"library_folders": [str(self.root / "cinema")],
                       "downloads_dir": str(self.root / "cinema"),
                       "auto_next_enabled": True, "auto_next_stream_limit": "1500K"},
            "player": {"prewarm_next": True},
        })

    def tearDown(self):
        try:
            asyncio.run(self.rpc.aclose())
        except Exception:  # noqa: BLE001
            pass
        try:
            self.client.close()
        finally:
            self.aria2.shutdown()
            self.aria2.server_close()
            os.environ["AIYORI_HUB_DATA"] = self.old

    def _seed_anime_ep1(self, name: str = "[SubGrupo] My Show - 01 (1080p).mkv"):
        p = self.lib / name
        p.write_bytes(b"v" * 200)
        db = self.app.state.db
        db.media_put({"id": 9001, "title": {"romaji": "My Show", "english": "My Show"}, "episodes": 12})
        from hub.scanner import parse_path
        rel = parse_path(p)
        fid = db.file_upsert(p, {"title": rel.title, "episode": 1, "season": None,
                                 "group": "SubGrupo", "resolution": "1080p"})
        db.set_match(fid, 9001, locked=True, score=1.0)
        return fid, p

    def test_config_validation_and_lan_block(self):
        from fastapi.testclient import TestClient
        r = self.client.post("/api/config", json={"downloads": {"auto_next_enabled": True,
                                                                "auto_next_stream_limit": "9999K"}})
        self.assertEqual(r.status_code, 400)
        r2 = self.client.post("/api/config", json={"cinema": {"auto_next_stream_limit": "3000K"}})
        self.assertEqual(r2.status_code, 200)
        cfg = self.client.get("/api/config").json()
        self.assertTrue(cfg["downloads"]["auto_next_enabled"])
        self.assertEqual(cfg["downloads"]["auto_next_stream_limit"], "1500K")
        self.assertEqual(cfg["cinema"]["auto_next_stream_limit"], "3000K")

        self.client.post("/api/config", json={"lan_enabled": True})
        remote = TestClient(self.app, client=("192.168.0.55", 50011))
        self.assertIn(remote.post("/api/config", json={"downloads": {"auto_next_enabled": False}}).status_code,
                      (401, 403))

    def test_local_trigger_and_prewarm_and_dedupe(self):
        fid, _ = self._seed_anime_ep1()
        an = self.app.state.auto_next
        prewarm_calls = []

        async def fake_prewarm_req(nfid, opts):
            prewarm_calls.append((nfid, opts))
            self.app.state.prewarm.fid = nfid
            self.app.state.prewarm.state = "ready"
            self.app.state.prewarm.percent = 100
            return self.app.state.prewarm.view()

        async def fake_search(media, ep):
            return [
                {"uri": "magnet:?xt=urn:btih:" + "a" * 40, "title": f"[Outro] My Show - {ep:02d} (720p).mkv",
                 "group": "Outro", "resolution": "720p", "episode": ep, "is_batch": False, "seeders": 90, "match": 1.0},
                {"uri": "magnet:?xt=urn:btih:" + "b" * 40, "title": f"[SubGrupo] My Show - {ep:02d} (1080p).mkv",
                 "group": "SubGrupo", "resolution": "1080p", "episode": ep, "is_batch": False, "seeders": 12, "match": 1.0},
            ]

        an.search_anime_next = fake_search
        self.app.state.prewarm.request = fake_prewarm_req

        # < 45% não dispara
        low = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.44}).json()
        self.assertEqual(low["state"], "idle")

        # >= 45% em arquivo local dispara com max-download-limit="0" (sem throttle) e opts de proteção
        res = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.45}).json()
        self.assertEqual(res["state"], "full_speed")
        self.assertEqual(res["next_episode"], 2)
        add_calls = [p for m, p in self.aria2.calls if m == "aria2.addUri"]
        self.assertTrue(add_calls)
        self.assertIn("b" * 40, add_calls[0][0][0])   # escolheu mesmo fansub/qualidade
        self.assertEqual(add_calls[0][1]["bt-max-peers"], "15")
        self.assertEqual(add_calls[0][1]["max-upload-limit"], "100K")
        self.assertEqual(add_calls[0][1]["max-download-limit"], "0")

        # Deduplicação: chamar de novo não cria 2º download nem Ep 3
        res2 = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.80}).json()
        self.assertEqual(res2["dl_id"], res["dl_id"])
        self.assertEqual(len([m for m, _ in self.aria2.calls if m == "aria2.addUri"]), 1)

        # Simula conclusão do download -> engatilha Prewarm e estado vira ready
        ep2_path = self.lib / "[SubGrupo] My Show - 02 (1080p).mkv"
        ep2_path.write_bytes(b"v" * 200)
        ep2_fid = self.app.state.db.file_upsert(ep2_path, {"title": "My Show", "episode": 2, "group": "SubGrupo",
                                                           "resolution": "1080p"})
        self.app.state.db.set_match(ep2_fid, 9001, locked=True, score=1.0)
        self.app.state.db.dl_update(res["dl_id"], status="downloaded", file_id=ep2_fid, file_path=str(ep2_path))

        async def _finish():
            await an.on_download_complete(self.app.state.db.dl_get(res["dl_id"]))

        asyncio.run(_finish())
        self.assertEqual(len(prewarm_calls), 1)
        self.assertEqual(prewarm_calls[0][0], ep2_fid)
        st = self.client.get("/api/player/auto-next/status", params={"file_id": fid}).json()
        self.assertEqual(st["state"], "ready")

        # Novo trigger com Ep 2 já na biblioteca local retorna already_local
        an._job = None
        again = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.6}).json()
        self.assertEqual(again["state"], "already_local")

    def test_streaming_throttle_promote_and_stall_pause_resume(self):
        from hub.cinema_stream import Session
        sid = "a" * 20
        sess = Session(sid, {
            "stream": {"kind": "torrent", "infoHash": "c" * 40, "fileIdx": 0,
                       "filename": "Show.S01E01.1080p.WEB-DL.Dual.PT-BR-GrupX.mkv"},
            "title": "Show S01E01", "key": "tv:100", "mtype": "series", "vid": "tt100:1:1",
            "season": 1, "episode": 1, "addon": "Torrentio",
        })
        sess.engine = "aria2"
        sess.gid = "streamgid1"
        sess.filename = "Show.S01E01.1080p.WEB-DL.Dual.PT-BR-GrupX.mkv"
        sess.status = {"status": "active", "totalLength": "1000", "completedLength": "700"}
        self.app.state.streams.sessions[sid] = sess

        # Patch get_file / stream_download_ratio
        async def ratio(_sid):
            if sess.status.get("status") == "complete":
                return 1.0
            return int(sess.status["completedLength"]) / int(sess.status["totalLength"])

        self.app.state.streams.stream_download_ratio = ratio
        self.app.state.auto_next.poll_interval = 0.05

        # Prepara arquivo dummy só para get_file(sid) passar como no fluxo de Cinema
        self.app.state.db.tmdb_media_upsert({"tmdb_key": "tv:100", "media_type": "series", "id": "tt100",
                                             "title": "Show", "original_title": "Show", "year": 2024,
                                             "imdb_id": "tt100"})

        async def _scenario():
            # < 85% baixado -> bloqueado em waiting_stream
            sess.status["completedLength"] = "700"
            blocked = await self.app.state.auto_next.trigger(sid, 0.50)
            self.assertEqual(blocked["state"], "waiting_stream")

            # >= 85% baixado -> inicia throttled com max-download-limit="1500K"
            sess.status["completedLength"] = "900"
            started = await self.app.state.auto_next.trigger(sid, 0.50)
            self.assertEqual(started["state"], "throttled")
            self.assertEqual(started["bandwidth_limit"], "1500K")
            add_calls = [p for m, p in self.aria2.calls if m == "aria2.addUri"]
            self.assertIn("2" * 40, add_calls[-1][0][0])   # escolheu 1080p PT-BR
            self.assertEqual(add_calls[-1][1]["max-download-limit"], "1500K")
            self.assertEqual(add_calls[-1][1]["bt-max-peers"], "15")
            self.assertEqual(add_calls[-1][1]["max-upload-limit"], "100K")

            # Stall (waiting >= 2s) -> aria2.pause -> paused_on_stall
            paused = await self.app.state.auto_next.set_stall(sid, True)
            self.assertEqual(paused["state"], "paused_on_stall")
            self.assertTrue(any(m == "aria2.pause" for m, _ in self.aria2.calls))

            # Recuperação (playing) -> aria2.unpause -> throttled novamente
            resumed = await self.app.state.auto_next.set_stall(sid, False)
            self.assertEqual(resumed["state"], "throttled")
            self.assertTrue(any(m == "aria2.unpause" for m, _ in self.aria2.calls))

            # Episódio atual atinge 100% -> aria2.changeOption libera para "0"
            sess.status = {"status": "complete", "totalLength": "1000", "completedLength": "1000"}
            for _ in range(30):
                await asyncio.sleep(0.05)
                if self.app.state.auto_next.view(sid)["state"] == "full_speed":
                    break
            self.assertEqual(self.app.state.auto_next.view(sid)["state"], "full_speed")
            self.assertEqual(self.app.state.auto_next.view(sid)["bandwidth_limit"], "0")
            self.assertTrue(any(m == "aria2.changeOption" and p[1].get("max-download-limit") == "0"
                                for m, p in self.aria2.calls))
            await self.app.state.auto_next.close()

        asyncio.run(_scenario())

    def test_low_disk_space_and_already_queued_guardrails(self):
        fid, _ = self._seed_anime_ep1()
        an = self.app.state.auto_next
        an.disk_usage = lambda _p: shutil._ntuple_diskusage(100 * 1024 ** 3, 98 * 1024 ** 3, 2 * 1024 ** 3)
        low = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.6}).json()
        self.assertEqual(low["state"], "low_disk_space")

        an.disk_usage = lambda _p: shutil._ntuple_diskusage(100 * 1024 ** 3, 50 * 1024 ** 3, 50 * 1024 ** 3)
        self.app.state.db.dl_insert({"gid": "q1", "anilist_id": 9001, "episode_number": 2, "title": "My Show - 02",
                                     "source_uri": "magnet:?xt=urn:btih:" + "d" * 40, "dest_dir": str(self.lib),
                                     "status": "downloading"})
        queued = self.client.post("/api/player/auto-next/trigger", json={"file_id": fid, "progress": 0.6}).json()
        self.assertEqual(queued["state"], "already_queued")


class DiscordRPCTests(unittest.TestCase):
    def setUp(self):
        self.data = TMP / f"discord_{uuid.uuid4().hex[:8]}"
        self.data.mkdir(parents=True, exist_ok=True)
        self.prev_data = os.environ.get("AIYORI_HUB_DATA")
        os.environ["AIYORI_HUB_DATA"] = str(self.data)
        self.frames: list[tuple[int, dict]] = []
        self.closed_transports = 0

    def tearDown(self):
        if self.prev_data is None:
            os.environ.pop("AIYORI_HUB_DATA", None)
        else:
            os.environ["AIYORI_HUB_DATA"] = self.prev_data
        shutil.rmtree(self.data, ignore_errors=True)

    def _make_fake_transport(self):
        frames = self.frames
        outer = self

        class FakeTransport:
            def __init__(self):
                self._buf = bytearray()
                self.closed = False

            def write(self, data: bytes) -> None:
                from hub import discord_rpc as drpc
                op, payload = drpc.decode_frame(data)
                frames.append((op, payload))
                resp = {"evt": "READY", "cmd": "DISPATCH"} if op == drpc.OP_HANDSHAKE else {"cmd": "SET_ACTIVITY", "evt": None}
                self._buf.extend(drpc.encode_frame(drpc.OP_FRAME, resp))

            def read_exact(self, n: int) -> bytes:
                if len(self._buf) < n:
                    raise EOFError("buffer vazio")
                out = bytes(self._buf[:n])
                del self._buf[:n]
                return out

            def close(self) -> None:
                if not self.closed:
                    self.closed = True
                    outer.closed_transports += 1

        return FakeTransport()

    def test_framing_and_activity_builders(self):
        import struct
        from hub import discord_rpc as drpc

        raw = drpc.encode_frame(drpc.OP_HANDSHAKE, {"v": 1, "client_id": "123456789012345678"})
        op, length = struct.unpack("<II", raw[:8])
        self.assertEqual(op, drpc.OP_HANDSHAKE)
        self.assertEqual(length, len(raw) - 8)
        dec_op, dec_payload = drpc.decode_frame(raw)
        self.assertEqual(dec_op, drpc.OP_HANDSHAKE)
        self.assertEqual(dec_payload["client_id"], "123456789012345678")

        base_cfg = {"show_poster": True, "show_timestamps": True, "hide_when_paused": False}
        # Anime tocando -> timestamps presentes + capa HTTPS
        act = drpc.build_activity({
            "kind": "anime", "title": "Frieren", "episode": 4,
            "poster_url": "https://s4.anilist.co/cover.jpg",
            "position": 120, "duration": 1440, "paused": False,
        }, base_cfg, now=10_000.0)
        self.assertEqual(act["type"], 3)
        self.assertEqual(act["details"], "Frieren")
        self.assertEqual(act["state"], "Episódio 4")
        self.assertEqual(act["timestamps"], {"start": 9880, "end": 11320})
        self.assertEqual(act["assets"]["large_image"], "https://s4.anilist.co/cover.jpg")

        # Anime pausado -> sem timestamps; hide_when_paused -> None
        act_p = drpc.build_activity({
            "kind": "anime", "title": "Frieren", "episode": 4,
            "position": 120, "duration": 1440, "paused": True,
        }, base_cfg, now=10_000.0)
        self.assertEqual(act_p["state"], "Episódio 4 · Pausado")
        self.assertNotIn("timestamps", act_p)
        self.assertEqual(act_p["assets"]["large_image"], drpc.DEFAULT_ASSET_KEY)
        self.assertIsNone(drpc.build_activity(
            {"kind": "anime", "title": "Frieren", "paused": True},
            {**base_cfg, "hide_when_paused": True},
        ))

        # Filme (Cinema) com ano
        act_m = drpc.build_activity({
            "kind": "movie", "title": "Spirited Away", "year": 2001,
            "poster_url": "http://insecure.example/x.jpg", "paused": False,
        }, base_cfg)
        self.assertEqual(act_m["details"], "Spirited Away (2001)")
        self.assertEqual(act_m["state"], "Filme")
        self.assertEqual(act_m["assets"]["large_image"], drpc.DEFAULT_ASSET_KEY)  # rejeita http://

        # Série (Cinema)
        act_s = drpc.build_activity({
            "kind": "series", "title": "Dark", "season": 1, "episode": 2,
            "episode_title": "Lies", "paused": False,
        }, base_cfg)
        self.assertEqual(act_s["details"], "Dark")
        self.assertEqual(act_s["state"], "S01E02 · Lies")

    def test_manager_handshake_debounce_clear_and_silent_fail(self):
        from hub import discord_rpc as drpc

        cfg = {"discord_rpc": {
            "enabled": True, "client_id": "123456789012345678",
            "show_poster": True, "show_timestamps": True, "show_cinema": True, "hide_when_paused": False,
        }}
        mgr = drpc.DiscordRPCManager(lambda: cfg, transport_factory=self._make_fake_transport, debounce_sec=0.08)
        try:
            self.assertTrue(mgr.update({"kind": "anime", "title": "Bocchi", "episode": 1, "position": 10, "duration": 1400, "paused": False}, event="play"))
            time.sleep(0.15)
            # Handshake + SET_ACTIVITY
            self.assertGreaterEqual(len(self.frames), 2)
            self.assertEqual(self.frames[0][0], drpc.OP_HANDSHAKE)
            self.assertEqual(self.frames[1][1]["cmd"], "SET_ACTIVITY")
            self.assertEqual(self.frames[1][1]["args"]["activity"]["type"], 3)

            # Debounce de seek: 3 seeks rápidos viram apenas 1 envio
            before = len(self.frames)
            for pos in (100, 200, 300):
                mgr.update({"kind": "anime", "title": "Bocchi", "episode": 1, "position": pos, "duration": 1400, "paused": False}, event="seek")
            time.sleep(0.22)
            self.assertEqual(len(self.frames) - before, 1)

            # Clear envia activity: None
            mgr.clear()
            time.sleep(0.12)
            self.assertIsNone(self.frames[-1][1]["args"]["activity"])
        finally:
            mgr.close()
        self.assertGreaterEqual(self.closed_transports, 1)

        # Sem pipe disponível -> falha silenciosa sem exceção
        mgr_none = drpc.DiscordRPCManager(lambda: cfg, transport_factory=lambda: None, debounce_sec=0.01)
        try:
            mgr_none.update({"kind": "anime", "title": "Silent", "paused": False}, event="play")
            time.sleep(0.1)
            st = mgr_none.status()
            self.assertFalse(st["connected"])
            self.assertEqual(st["state"], "disconnected")
        finally:
            mgr_none.close()

    def test_config_endpoints_lan_guard_and_i18n_parity(self):
        from fastapi.testclient import TestClient
        from hub import server as srvmod
        from hub import network as netmod

        app = srvmod.create_app(discord_transport=self._make_fake_transport)
        with TestClient(app) as client:
            # Config padrão
            cfg0 = client.get("/api/config").json()
            self.assertIn("discord_rpc", cfg0)
            self.assertFalse(cfg0["discord_rpc"]["enabled"])

            # Client ID inválido -> 400
            bad = client.post("/api/config", json={"discord_rpc": {"enabled": True, "client_id": "abc"}})
            self.assertEqual(bad.status_code, 400)

            # Salvar config válida e persistir
            ok = client.post("/api/config", json={"discord_rpc": {
                "enabled": True, "client_id": "123456789012345678",
                "show_poster": True, "show_timestamps": True, "show_cinema": False, "hide_when_paused": True,
            }})
            self.assertEqual(ok.status_code, 200)
            saved = client.get("/api/config").json()["discord_rpc"]
            self.assertTrue(saved["enabled"])
            self.assertEqual(saved["client_id"], "123456789012345678")
            self.assertFalse(saved["show_cinema"])
            self.assertTrue(saved["hide_when_paused"])

            # Cinema ignorado silenciosamente quando show_cinema=False
            r_cin = client.post("/api/discord/presence", json={"kind": "movie", "is_cinema": True, "title": "Dune"})
            self.assertEqual(r_cin.status_code, 200)
            self.assertEqual(r_cin.json().get("ignored"), "cinema_disabled")

            # Anime local funciona
            r_ani = client.post("/api/discord/presence", json={"kind": "anime", "title": "Frieren", "episode": 1, "duration": 1400, "position": 30, "paused": False})
            self.assertEqual(r_ani.status_code, 200)
            self.assertTrue(r_ani.json().get("sent"))

            # Habilitar LAN e testar cliente remoto pareado
            client.post("/api/config", json={"lan_enabled": True})
            info = client.get("/api/network/info").json()
            lan_client = TestClient(app, client=("192.168.1.55", 51234))
            pair = lan_client.post("/pair", content=f"pin={info['pin']}", follow_redirects=False,
                                   headers={"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(pair.status_code, 303)
            # Mutação de config pela LAN continua bloqueada (403)
            lan_cfg = lan_client.post("/api/config", json={"discord_rpc": {"enabled": False}})
            self.assertEqual(lan_cfg.status_code, 403)
            # Presence e clear vindos da LAN são ignorados silenciosamente (200)
            lan_pres = lan_client.post("/api/discord/presence", json={"kind": "anime", "title": "Phone"})
            self.assertEqual(lan_pres.status_code, 200)
            self.assertEqual(lan_pres.json().get("ignored"), "lan")
            lan_clr = lan_client.post("/api/discord/clear")
            self.assertEqual(lan_clr.status_code, 200)
            self.assertEqual(lan_clr.json().get("ignored"), "lan")

        # Paridade 100% em web/lang/{pt-BR,en,es,ja}.js
        lang_dir = Path(__file__).resolve().parent.parent / "web" / "lang"
        key_re = re.compile(r'^\s*"([^"]+)"\s*:', re.MULTILINE)
        dicts = {p.stem: set(key_re.findall(p.read_text(encoding="utf-8"))) for p in sorted(lang_dir.glob("*.js"))}
        self.assertEqual(set(dicts.keys()), {"pt-BR", "en", "es", "ja"})
        base_keys = dicts["pt-BR"]
        for lang_name, keys in dicts.items():
            self.assertEqual(keys, base_keys, f"Divergência de chaves i18n em {lang_name}.js")


class FakeQueueEngine:
    """Motor falso da fila: registra a 1ª fala de cada lote e pode ser travado por `gate`."""

    def __init__(self, gate: asyncio.Event | None = None, fail=None, blank=()):
        self.calls: list[str] = []
        self.contexts: list[list[str]] = []
        self.gate = gate
        self.fail = fail
        self.blank = set(blank)
        self.started = asyncio.Event()

    async def translate_batch(self, texts, context, source, target, glossary=None):
        self.calls.append(texts[0])
        self.contexts.append(list(context))
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.fail is not None:
            exc = self.fail(len(self.calls))
            if exc is not None:
                raise exc
        return ["" if t in self.blank else t.upper() for t in texts]


class TestTranslateQueue(unittest.TestCase):
    KEY = ("f1", "s0", "pt-BR")

    @staticmethod
    def lines(n: int, prefix: str = "l") -> list[str]:
        return [f"{prefix}{i}" for i in range(n)]

    def setUp(self):
        self.completed: list[tuple] = []

    def queue(self):
        from hub.translate_queue import TranslationQueue
        return TranslationQueue(lambda key, tr: self.completed.append((key, list(tr))))

    def test_focus_orders_batches(self):
        async def go():
            q, eng = self.queue(), FakeQueueEngine()
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None, focus=160)
            snap = await q.wait_done(job)
            q.close()
            return eng, snap
        eng, snap = run(go())
        self.assertEqual(eng.calls, ["l150", "l200", "l100", "l50", "l0"])
        self.assertEqual(eng.contexts[0], [f"l{i}" for i in range(144, 150)])
        self.assertEqual(eng.contexts[-1], [])
        self.assertEqual(snap["tr"][160], "L160")
        self.assertEqual(len(self.completed), 1)

    def test_same_key_is_deduplicated(self):
        async def go():
            q, eng = self.queue(), FakeQueueEngine()
            a = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            b = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            self.assertIs(a, b)
            await asyncio.gather(q.wait_done(a), q.wait_done(b))
            q.close()
            return eng
        eng = run(go())
        self.assertEqual(len(eng.calls), 5)
        self.assertEqual(len(self.completed), 1)

    def test_seek_reprioritizes(self):
        async def go():
            gate = asyncio.Event()
            q, eng = self.queue(), FakeQueueEngine(gate=gate)
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None, focus=0)
            await eng.started.wait()
            q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None, focus=210)
            gate.set()
            await q.wait_done(job)
            q.close()
            return eng
        eng = run(go())
        self.assertEqual(eng.calls[:2], ["l0", "l200"])
        self.assertEqual(len(eng.calls), 5)

    def test_snapshot_progress(self):
        async def go():
            first_gate, rest_gate = asyncio.Event(), asyncio.Event()
            q, eng = self.queue(), FakeQueueEngine(gate=first_gate)
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            await eng.started.wait()
            before = job.snapshot()
            eng.gate = rest_gate
            first_gate.set()
            first = await q.wait_index(job, 0, 5)
            rest_gate.set()
            last = await q.wait_done(job)
            q.close()
            return before, first, last
        before, first, last = run(go())
        self.assertEqual((before["done"], before["state"]), (0, "running"))
        self.assertEqual((first["done"], first["total"]), (1, 5))
        self.assertEqual(first["tr"][0], "L0")
        self.assertEqual(first["tr"][50], "")
        self.assertEqual(last["state"], "done")
        self.assertEqual((last["done"], last["missing"]), (5, 0))

    def test_foreground_preempts_background(self):
        async def go():
            gate = asyncio.Event()
            q, eng = self.queue(), FakeQueueEngine(gate=gate)
            b = q.ensure(("fb", "s0", "pt-BR"), self.lines(150, "b"), "en", "pt-BR", eng, None, foreground=False)
            await eng.started.wait()
            a = q.ensure(("fa", "s0", "pt-BR"), self.lines(100, "a"), "en", "pt-BR", eng, None)
            gate.set()
            await asyncio.gather(q.wait_done(a), q.wait_done(b))
            q.close()
            return eng
        eng = run(go())
        self.assertEqual(eng.calls, ["b0", "a0", "a50", "b50", "b100"])

    def test_first_batch_error_sets_state(self):
        async def go():
            q = self.queue()
            eng = FakeQueueEngine(fail=lambda n: EngineError("sem cota"))
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            snap = await q.wait_index(job, 0, 5)
            again = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            q.close()
            return eng, snap, job, again
        eng, snap, job, again = run(go())
        self.assertEqual(snap["state"], "error")
        self.assertEqual(snap["error"], "sem cota")
        self.assertEqual(len(eng.calls), 1)
        self.assertIsNot(job, again)
        self.assertEqual(self.completed, [])

    def test_later_batch_error_keeps_translated(self):
        async def go():
            q = self.queue()
            eng = FakeQueueEngine(fail=lambda n: EngineError("cota acabou") if n == 2 else None)
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            snap = await q.wait_done(job)
            await asyncio.sleep(0)
            q.close()
            return eng, snap
        eng, snap = run(go())
        self.assertEqual((snap["state"], snap["error"]), ("error", "cota acabou"))
        self.assertEqual(snap["tr"][:50], [f"L{i}" for i in range(50)])
        self.assertEqual(snap["tr"][50:], [""] * 200)
        self.assertEqual(len(eng.calls), 2)
        self.assertEqual(self.completed, [])

    def test_first_batch_all_empty_is_error(self):
        async def go():
            q = self.queue()
            eng = FakeQueueEngine(blank=self.lines(250))
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            snap = await q.wait_done(job)
            q.close()
            return eng, snap
        eng, snap = run(go())
        self.assertEqual(snap["state"], "error")
        self.assertEqual(snap["error"], "o provedor não devolveu uma tradução utilizável; tente outro modelo.")
        self.assertEqual(len(eng.calls), 1)
        self.assertEqual(self.completed, [])

    def test_missing_not_completed(self):
        async def go():
            q, eng = self.queue(), FakeQueueEngine(blank={"l3"})
            job = q.ensure(self.KEY, self.lines(120), "en", "pt-BR", eng, None)
            snap = await q.wait_done(job)
            again = q.ensure(self.KEY, self.lines(120), "en", "pt-BR", eng, None)
            q.cancel(self.KEY)
            q.close()
            return snap, job, again
        snap, job, again = run(go())
        self.assertEqual((snap["state"], snap["missing"]), ("done", 1))
        self.assertEqual(snap["tr"][3], "")
        self.assertIsNot(job, again)
        self.assertEqual(self.completed, [])

    def test_cancel_discards_job(self):
        async def go():
            gate = asyncio.Event()
            q, eng = self.queue(), FakeQueueEngine(gate=gate)
            job = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            await eng.started.wait()
            q.cancel(self.KEY)
            waited = await q.wait_done(job)
            gate.set()
            for _ in range(10):
                await asyncio.sleep(0)
            again = q.ensure(self.KEY, self.lines(250), "en", "pt-BR", eng, None)
            q.close()
            return eng, job, waited, again
        eng, job, waited, again = run(go())
        self.assertEqual((waited["state"], waited["error"]), ("error", "cancelado"))
        self.assertEqual(job.snapshot()["tr"], [""] * 250)
        self.assertEqual(eng.calls[:1], ["l0"])
        self.assertEqual(self.completed, [])
        self.assertIsNot(job, again)

    def test_focus_out_of_range(self):
        async def go():
            q = self.queue()
            e1, e2 = FakeQueueEngine(), FakeQueueEngine()
            j1 = q.ensure(("a", "s0", "pt-BR"), self.lines(120), "en", "pt-BR", e1, None, focus=-5)
            await q.wait_done(j1)
            j2 = q.ensure(("b", "s0", "pt-BR"), self.lines(120), "en", "pt-BR", e2, None, focus=10_000)
            await q.wait_done(j2)
            snap = await q.wait_index(j2, 10_000, 1)
            q.close()
            return e1, e2, snap
        e1, e2, snap = run(go())
        self.assertEqual(e1.calls, ["l0", "l50", "l100"])
        self.assertEqual(e2.calls, ["l100", "l50", "l0"])
        self.assertEqual(snap["state"], "done")

    def test_wait_index_timeout_and_close_release_waiters(self):
        async def go():
            gate = asyncio.Event()
            q, eng = self.queue(), FakeQueueEngine(gate=gate)
            job = q.ensure(self.KEY, self.lines(100), "en", "pt-BR", eng, None)
            snap = await q.wait_index(job, 0, 0.05)
            waiter = asyncio.ensure_future(q.wait_done(job))
            await asyncio.sleep(0)
            q.close()
            done = await asyncio.wait_for(waiter, 1)
            gate.set()
            return snap, done
        snap, done = run(go())
        self.assertEqual((snap["state"], snap["done"]), ("running", 0))
        self.assertEqual(done["state"], "error")

    def test_non_iterable_batch_does_not_kill_runner(self):
        class BrokenThenOkEngine:
            async def translate_batch(self, texts, context, source, target, glossary=None):
                if texts and texts[0] == "bad0":
                    return None
                return [f"ok:{t}" for t in texts]

        async def go():
            q, eng = self.queue(), BrokenThenOkEngine()
            bad = q.ensure(("bad", "s0", "pt-BR"), ["bad0", "bad1"], "en", "pt-BR", eng, None)
            s_bad = await q.wait_done(bad)
            ok = q.ensure(("ok", "s0", "pt-BR"), ["hi"], "en", "pt-BR", eng, None)
            s_ok = await q.wait_done(ok)
            q.close()
            return s_bad, s_ok

        s_bad, s_ok = run(go())
        self.assertEqual(s_bad["state"], "error")
        self.assertEqual(s_ok["state"], "done")
        self.assertEqual(s_ok["tr"], ["ok:hi"])


class TestReleaseQARegressions(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent

    def test_installer_iss_icon_paths_valid_for_pyinstaller_onedir(self):
        iss_path = self.ROOT / "build" / "installer.iss"
        if iss_path.exists():
            iss = iss_path.read_text(encoding="utf-8")
            # PyInstaller 6 --onedir places datas in _internal/, never directly in {app}\web\
            self.assertNotIn(r"{app}\web\favicon.ico", iss)
            self.assertIn(r'IconFilename: "{app}\{#MyAppExeName}"', iss)
        else:
            # v2.0.0+: instalador migrado para Tauri v2 NSIS
            conf = json.loads((self.ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
            self.assertIn("nsis", conf.get("bundle", {}).get("targets", []))
            icons = conf.get("bundle", {}).get("icon", [])
            self.assertTrue(icons, "tauri.conf.json deve declarar ícones do bundle")
            for rel in icons:
                self.assertTrue((self.ROOT / "src-tauri" / rel).exists(), f"Ícone ausente: {rel}")

    def test_ui_zero_color_emojis(self):
        import re
        emoji_re = re.compile(r"[\U0001F000-\U0001FAFF\uFE0F]")
        web = self.ROOT / "web"
        files = list(web.glob("*.html")) + list(web.glob("*.js")) + list((web / "lang").glob("*.js"))
        hits = []
        for fp in files:
            m = emoji_re.findall(fp.read_text(encoding="utf-8"))
            if m:
                hits.append((fp.name, m))
        self.assertEqual(hits, [], f"Emojis coloridos encontrados na UI: {hits}")

    def test_aria2_install_hint_matches_installer_bat(self):
        from hub.downloaders.aria2 import INSTALL_HINT
        self.assertNotIn("/aria2", INSTALL_HINT)

    def test_player_skips_hls_for_local_remux(self):
        js = (self.ROOT / "web" / "player.js").read_text(encoding="utf-8")
        self.assertIn("S.info.mode === 'transcode'", js)
        self.assertNotIn("const direct = audio == null && S.info && S.info.mode === 'direct';", js)

    def test_light_theme_hero_and_watch_card_mobile_css(self):
        css = (self.ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        pcss = (self.ROOT / "web" / "player.css").read_text(encoding="utf-8")
        self.assertIn('html[data-theme="light"] .hero-text .chip.accent', css)
        self.assertIn('html[data-theme="light"] .hero-genres .pill', css)
        self.assertIn("@media (max-width: 767px) { .watch-card { left: 12px; right: 12px;", css)
        self.assertNotIn("rgba(168, 196, 236", pcss)
        self.assertNotIn("rgba(143, 227, 191", pcss)


class TestPreReleaseHardening(unittest.TestCase):
    """Fechamento pré-release: event loop livre (SSL), corrida no Cinema e pip órfão do Kokoro."""
    ROOT = Path(__file__).resolve().parent.parent

    def test_shared_ssl_context_reused_and_client_is_cheap(self):
        import time
        from hub import httpclient
        ctx = httpclient.ssl_context()
        self.assertIs(httpclient.ssl_context(), ctx)

        async def build():
            t = time.perf_counter()
            for _ in range(5):
                c = httpclient.async_client(timeout=5)
                await c.aclose()
            return (time.perf_counter() - t) / 5 * 1000
        # antes: ~150–230 ms por cliente (certifi carregado de forma síncrona no event loop)
        self.assertLess(asyncio.run(build()), 20.0)
        mock_t = httpx.MockTransport(lambda req: httpx.Response(204))

        async def via_transport():
            async with httpclient.async_client(transport=mock_t) as c:
                return (await c.get("https://feed.example/x")).status_code
        self.assertEqual(asyncio.run(via_transport()), 204)   # transport de teste continua valendo

    def test_no_per_call_asyncclient_left_in_outbound_modules(self):
        mods = ["anilist", "anizip", "anime_ids", "tmdb", "standalone_engine", "subtitles", "cinema_settings",
                "maintenance", "cinema_stream", "stremio", "providers/base", "downloaders/torrent"]
        for m in mods:
            src = (self.ROOT / "hub" / f"{m}.py").read_text(encoding="utf-8")
            self.assertNotIn("httpx.AsyncClient(", src, m)
            self.assertIn("async_client(", src, m)

    def test_cinema_concurrent_start_creates_single_session(self):
        from hub import cinema_stream
        info = {"vid": "tt0133093", "title": "The Matrix", "key": "movie:tt0133093", "season": None, "episode": None,
                "addon": "Test", "mtype": "movie",
                "stream": {"kind": "torrent", "infoHash": HASH_A, "fileIdx": 1, "trackers": []}}

        async def run():
            cs = cinema_stream.CinemaStreams(Path(tempfile.mkdtemp(dir=TMP)) / "cs", lambda: None, lambda: "")
            prepared = []

            async def fake_prepare(s, raw):
                prepared.append(s.sid)

            async def slow_stop(sid):           # stop real faz rede/aria2: cede o loop no meio do start()
                await asyncio.sleep(0.02)
                cs.sessions.pop(sid, None)
            cs._prepare, cs.stop = fake_prepare, slow_stop
            cs.sessions["anterior"] = cinema_stream.Session("anterior", info)
            a, b = await asyncio.gather(cs.start(info, "http://x"), cs.start(info, "http://x"))
            await asyncio.sleep(0)
            if cs._reaper:
                cs._reaper.cancel()
            return a, b, prepared, list(cs.sessions)
        a, b, prepared, sessions = asyncio.run(run())
        self.assertIs(a, b)
        self.assertEqual(len(prepared), 1)          # sem a trava: 2 preparos → gid aria2 órfão
        self.assertEqual(sessions, [a.sid])

    def test_kokoro_pip_timeout_kills_process(self):
        from hub import tts as ttsmod

        class FakeProc:
            returncode = None

            def __init__(self):
                self.killed = False
                self.waited = False

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired("pip", timeout)

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                self.waited = True
                return -9

        root = Path(tempfile.mkdtemp(dir=TMP))
        svc = ttsmod.TTSService(root / "cache", root / "models", lambda: {})
        proc = FakeProc()
        with mock.patch.object(ttsmod.subprocess, "Popen", return_value=proc), \
                mock.patch.object(ttsmod.TTSService, "kokoro_pkg_installed", return_value=False), \
                mock.patch.object(ttsmod.paths, "is_frozen", return_value=False):
            svc._install_worker()
        self.assertTrue(proc.killed and proc.waited)
        self.assertIsNone(svc._install_proc)
        st = svc._install_state
        self.assertEqual(st["state"], "error", st)
        self.assertIn("tempo esgotado", st["error"])


class TestPreReleasePackage(unittest.TestCase):
    def test_github_repo_configured_and_offline_safe(self):
        from fastapi.testclient import TestClient
        from hub import config as cfgmod
        from hub.server import create_app

        self.assertEqual(cfgmod.GITHUB_REPO, "lecheyes/Aiyori-Hub")
        old = os.environ.get("AIYORI_HUB_DATA")
        d = Path(tempfile.mkdtemp(dir=TMP))
        os.environ["AIYORI_HUB_DATA"] = str(d)
        try:
            app = create_app(anilist_transport=httpx.MockTransport(offline_handler),
                             update_transport=httpx.MockTransport(offline_handler))
            with TestClient(app) as c:
                r = c.get("/api/update/check")
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()["available"])
        finally:
            if old is None:
                os.environ.pop("AIYORI_HUB_DATA", None)
            else:
                os.environ["AIYORI_HUB_DATA"] = old

    def test_backup_strip_secrets_and_providers_roundtrip(self):
        import io
        import zipfile
        from hub import maintenance

        cfg = {
            "llm": {"provider": "gemini", "keys": {"gemini": "sec-llm"}},
            "subtitles": {"opensubtitles_key": "sec-os", "prefer_embedded": True},
            "tmdb": {"api_key": "sec-tmdb"},
            "discord_rpc": {"enabled": True, "client_id": "123456789012345678"},
        }
        stripped = maintenance.strip_secrets(cfg)
        self.assertNotIn("keys", stripped["llm"])
        self.assertNotIn("opensubtitles_key", stripped["subtitles"])
        self.assertNotIn("api_key", stripped["tmdb"])
        self.assertNotIn("client_id", stripped["discord_rpc"])
        self.assertTrue(stripped["discord_rpc"]["enabled"])

        src_dir = Path(tempfile.mkdtemp(dir=TMP))
        dst_dir = Path(tempfile.mkdtemp(dir=TMP))
        pdir = src_dir / "providers"
        pdir.mkdir()
        (pdir / "prowlarr.json").write_text(json.dumps({
            "id": "prowlarr", "name": "Prowlarr", "driver": "torznab",
            "url": "http://127.0.0.1:9696/1/api", "apikey": "torz-secret-99", "enabled": True,
        }), encoding="utf-8")

        db_src = Database(src_dir / "hub.db")
        db_dst = Database(dst_dir / "hub.db")
        try:
            # 1) include_keys=False -> strips apikey from providers/prowlarr.json
            z_no_keys = maintenance.build_backup(db_src, cfg, "1.0.0", include_keys=False, providers_dir=pdir)
            with zipfile.ZipFile(io.BytesIO(z_no_keys)) as z:
                self.assertIn("providers/prowlarr.json", z.namelist())
                pdata = json.loads(z.read("providers/prowlarr.json").decode("utf-8"))
                self.assertNotIn("apikey", pdata)
                self.assertEqual(pdata["id"], "prowlarr")
            saved_cfgs: list[dict] = []
            res = maintenance.restore_backup(db_dst, dst_dir, z_no_keys, saved_cfgs.append)
            self.assertTrue(res["ok"])
            self.assertEqual(res["providers"], 1)
            restored_p = json.loads((dst_dir / "providers" / "prowlarr.json").read_text(encoding="utf-8"))
            self.assertNotIn("apikey", restored_p)

            # 2) include_keys=True -> preserves apikey in providers/prowlarr.json
            z_with_keys = maintenance.build_backup(db_src, cfg, "1.0.0", include_keys=True, providers_dir=pdir)
            res2 = maintenance.restore_backup(db_dst, dst_dir, z_with_keys, saved_cfgs.append)
            self.assertEqual(res2["providers"], 1)
            restored_p2 = json.loads((dst_dir / "providers" / "prowlarr.json").read_text(encoding="utf-8"))
            self.assertEqual(restored_p2["apikey"], "torz-secret-99")

            # 3) Zip Slip rejection on providers/
            bad_buf = io.BytesIO()
            with zipfile.ZipFile(bad_buf, "w") as bz, zipfile.ZipFile(io.BytesIO(z_no_keys)) as oz:
                for n in ("hub.db", "config.json", "metadata.json"):
                    bz.writestr(n, oz.read(n))
                bz.writestr("providers/../evil.json", b"{}")
            with self.assertRaises(maintenance.BackupError):
                maintenance.read_backup(bad_buf.getvalue())
        finally:
            db_src.close()
            db_dst.close()

    def test_watched_downloads_preview_and_cleanup_security(self):
        from fastapi.testclient import TestClient
        from hub import maintenance
        from hub.server import create_app

        work = Path(tempfile.mkdtemp(dir=TMP))
        dl_dir = work / "downloads"
        ext_dir = work / "external_lib"
        (dl_dir / "ShowA").mkdir(parents=True)
        ext_dir.mkdir(parents=True)

        f_watched = dl_dir / "ShowA" / "ShowA - 01.mkv"
        f_unwatched = dl_dir / "ShowA" / "ShowA - 02.mkv"
        f_busy = dl_dir / "ShowA" / "ShowA - 03.mkv"
        f_external = ext_dir / "External - 01.mkv"
        f_watched.write_bytes(b"w" * 4096)
        f_unwatched.write_bytes(b"u" * 2048)
        f_busy.write_bytes(b"b" * 3072)
        f_external.write_bytes(b"e" * 5120)

        db = Database(work / "hub.db")
        try:
            fid_w = db.file_upsert(f_watched, {"title": "ShowA", "episode": 1, "media_id": 4242})
            fid_u = db.file_upsert(f_unwatched, {"title": "ShowA", "episode": 2, "media_id": 4242})
            fid_b = db.file_upsert(f_busy, {"title": "ShowA", "episode": 3, "media_id": 4242})
            fid_e = db.file_upsert(f_external, {"title": "External", "episode": 1, "media_id": 7777})

            db.progress_put(fid_w, 950, 1000)   # 95% -> watched
            db.progress_put(fid_u, 400, 1000)   # 40% -> unwatched
            db.progress_put(fid_b, 980, 1000)   # 98% -> watched, but busy
            db.progress_put(fid_e, 990, 1000)   # 99% -> watched, but outside downloads_root

            prev = maintenance.watched_cleanup_preview(db, dl_dir, busy_fids={fid_b})
            self.assertEqual(prev, {"count": 1, "bytes": 4096})

            res = maintenance.clean_watched_downloads(db, dl_dir, busy_fids={fid_b})
            self.assertEqual(res["removed"], 1)
            self.assertEqual(res["freed_bytes"], 4096)
            self.assertEqual(res["count"], 0)

            self.assertFalse(f_watched.exists())
            self.assertTrue(f_unwatched.exists())
            self.assertTrue(f_busy.exists())
            self.assertTrue(f_external.exists())

            # File record deleted, progress preserved so episode stays watched
            self.assertIsNone(db.file_get(fid_w))
            self.assertIsNotNone(db.progress_get(fid_w))
            self.assertIn(1, db.watched_episodes(4242))
        finally:
            db.close()

        # Also validate HTTP endpoints (/api/storage/watched/preview & /clear)
        old = os.environ.get("AIYORI_HUB_DATA")
        api_dir = Path(tempfile.mkdtemp(dir=TMP))
        os.environ["AIYORI_HUB_DATA"] = str(api_dir)
        try:
            app = create_app(anilist_transport=httpx.MockTransport(offline_handler))
            with TestClient(app) as c:
                ep_file = api_dir / "downloads" / "Ep 01.mkv"
                ep_file.parent.mkdir(parents=True, exist_ok=True)
                ep_file.write_bytes(b"x" * 1024)
                c.post("/api/config", json={"downloads": {"dir": str(ep_file.parent)},
                                            "library": {"paths": [str(ep_file.parent)], "default_added": True}})
                c.post("/api/library/scan")
                lib = c.get("/api/library").json()
                fid = lib["unmatched"][0]["id"]
                c.post("/api/progress", json={"file_id": fid, "position": 95, "duration": 100})
                rp = c.get("/api/storage/watched/preview")
                self.assertEqual(rp.status_code, 200)
                self.assertEqual(rp.json(), {"count": 1, "bytes": 1024})
                rc = c.post("/api/storage/watched/clear")
                self.assertEqual(rc.status_code, 200)
                self.assertEqual(rc.json()["removed"], 1)
                self.assertFalse(ep_file.exists())
        finally:
            if old is None:
                os.environ.pop("AIYORI_HUB_DATA", None)
            else:
                os.environ["AIYORI_HUB_DATA"] = old


class TestAria2Installer(unittest.TestCase):
    """Instalador 1-clique do aria2c: validação anti-Zip-Slip, PE magic, URL allowlist e rotas API."""

    @staticmethod
    def _make_zip(entries: dict[str, bytes], *, symlink_name: str | None = None) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, payload in entries.items():
                info = zipfile.ZipInfo(name)
                if symlink_name and name == symlink_name:
                    info.external_attr = (0o120777 << 16)
                z.writestr(info, payload)
        return buf.getvalue()

    def test_safe_extract_rejects_zip_slip_symlink_and_invalid_binary(self):
        from hub.downloaders.aria2_installer import Aria2InstallError, safe_extract_aria2_exe

        pe_bytes = b"MZ" + b"\x00" * 128
        for bad_name in ("../evil.exe", "foo/../../aria2c.exe", "/aria2c.exe", r"C:\aria2c.exe"):
            raw = self._make_zip({bad_name: pe_bytes})
            with self.assertRaises(Aria2InstallError) as ctx:
                safe_extract_aria2_exe(raw)
            self.assertEqual(ctx.exception.code, "zip_slip", bad_name)

        sym_raw = self._make_zip({"aria2-1.37/aria2c.exe": pe_bytes}, symlink_name="aria2-1.37/aria2c.exe")
        with self.assertRaises(Aria2InstallError) as ctx:
            safe_extract_aria2_exe(sym_raw)
        self.assertEqual(ctx.exception.code, "zip_slip")

        non_pe = self._make_zip({"aria2-1.37/aria2c.exe": b"not a windows executable"})
        with self.assertRaises(Aria2InstallError) as ctx:
            safe_extract_aria2_exe(non_pe)
        self.assertEqual(ctx.exception.code, "invalid_binary")

        self.assertEqual(safe_extract_aria2_exe(self._make_zip({"aria2-1.37/aria2c.exe": pe_bytes})), pe_bytes)

    def test_installer_api_flow_unexpected_url_platform_and_lan_guard(self):
        from fastapi.testclient import TestClient
        from hub.downloaders.aria2_installer import Aria2Installer
        from hub.server import create_app

        dest = TMP / f"aria2-inst-{uuid.uuid4().hex[:6]}"
        pe_bytes = b"MZ" + b"A" * 256
        zip_bytes = self._make_zip({"aria2-1.37.0-win-64bit-build1/aria2c.exe": pe_bytes})

        def make_transport(download_url: str) -> httpx.MockTransport:
            def handler(request: httpx.Request) -> httpx.Response:
                if "api.github.com" in str(request.url):
                    return httpx.Response(200, json={
                        "assets": [{
                            "name": "aria2-1.37.0-win-64bit-build1.zip",
                            "browser_download_url": download_url,
                        }],
                    })
                return httpx.Response(200, content=zip_bytes, headers={"Content-Length": str(len(zip_bytes))})
            return httpx.MockTransport(handler)

        # URL inesperada é bloqueada
        bad_inst = Aria2Installer(
            dest_dir=dest,
            transport=make_transport("https://evil.example/aria2c.zip"),
            find_fn=lambda: None,
        )
        with mock.patch("hub.platform_os.is_windows", return_value=True):
            bad_inst.start_install()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                st = bad_inst.status()
                if st["state"] == "error":
                    break
                time.sleep(0.05)
            self.assertEqual(st["state"], "error")
            self.assertEqual(st["error_code"], "unexpected_url")

        # Plataforma não-Windows retorna erro estruturado
        non_win = Aria2Installer(dest_dir=dest, find_fn=lambda: None)
        with mock.patch("hub.platform_os.is_windows", return_value=False):
            st_nw = non_win.start_install()
            self.assertEqual(st_nw["state"], "error")
            self.assertEqual(st_nw["error_code"], "unsupported_platform")

        # Fluxo completo via FastAPI + detecção imediata sem reinício
        def find_in_dest():
            cand = dest / "aria2c.exe"
            return cand if cand.is_file() else None

        good_inst = Aria2Installer(
            dest_dir=dest,
            transport=make_transport("https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip"),
            find_fn=find_in_dest,
        )
        data_dir = TMP / f"aria2-api-{uuid.uuid4().hex[:6]}"
        old = os.environ.get("AIYORI_HUB_DATA")
        os.environ["AIYORI_HUB_DATA"] = str(data_dir)
        try:
            with mock.patch("hub.platform_os.is_windows", return_value=True):
                app = create_app(aria2_installer=good_inst)
                with TestClient(app) as c:
                    st0 = c.get("/api/tools/aria2/status").json()
                    self.assertFalse(st0["available"])
                    self.assertEqual(st0["code"], "aria2_missing")
                    self.assertEqual(c.post("/api/tools/aria2/install").status_code, 200)
                    deadline = time.monotonic() + 5.0
                    st_final = {}
                    while time.monotonic() < deadline:
                        st_final = c.get("/api/tools/aria2/status").json()
                        if st_final["state"] == "ready":
                            break
                        time.sleep(0.05)
                    self.assertTrue(st_final["available"])
                    self.assertTrue(st_final["managed"])
                    self.assertEqual(st_final["state"], "ready")
                    self.assertEqual(st_final["bytes"], len(pe_bytes))

                # Cliente LAN recebe 403 em /api/tools/aria2/install
                lan_app = create_app(aria2_installer=good_inst)
                with TestClient(lan_app, client=("192.168.1.50", 54321)) as lc:
                    self.assertEqual(lc.post("/api/tools/aria2/install").status_code, 403)
        finally:
            if old is None:
                os.environ.pop("AIYORI_HUB_DATA", None)
            else:
                os.environ["AIYORI_HUB_DATA"] = old


class TestLibraryAutoScan(unittest.TestCase):
    """Scan no boot + vigia por mtime (sem libs externas)."""

    def setUp(self):
        self.root = TMP / f"auto-{uuid.uuid4().hex[:8]}"
        self.lib = self.root / "lib"
        self.lib.mkdir(parents=True)
        self.env = mock.patch.dict(os.environ, {"AIYORI_HUB_DATA": str(self.root / "data"), "AIYORI_HEADLESS": ""})
        self.env.start()
        cfg = config.load_config()
        cfg["library"]["paths"] = [str(self.lib)]
        config.save_config(cfg)

    def tearDown(self):
        self.env.stop()

    def video(self, rel: str) -> Path:
        p = self.lib / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"0")
        return p

    def app(self, **kw):
        from hub.server import create_app
        calls: list = []
        return create_app(anilist_transport=httpx.MockTransport(anilist_handler(calls)),
                          llm_transport=httpx.MockTransport(offline_handler), library_watch_secs=0.05, **kw)

    @staticmethod
    def names(c) -> set:
        d = c.get("/api/library").json()
        files = d["unmatched"] + [f for e in d["entries"] for f in e["files"]]
        return {f["name"] for f in files}

    def wait_names(self, c, expected: set):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if self.names(c) == expected:
                return
            time.sleep(0.05)
        self.assertEqual(self.names(c), expected)

    def test_dir_signature_e_download_incompleto(self):
        a = scanner.dir_signature([str(self.lib), str(self.root / "nao-existe")])
        self.assertEqual(a, scanner.dir_signature([str(self.lib), str(self.root / "nao-existe")]))
        time.sleep(0.05)
        self.video("Show/ep 01.mkv")
        self.assertNotEqual(a, scanner.dir_signature([str(self.lib), str(self.root / "nao-existe")]))
        done = self.video("Show/ep 02.mkv")
        self.assertFalse(scanner.is_incomplete(done))
        single = self.video("solo.mkv")
        (self.lib / "solo.mkv.aria2").write_bytes(b"")
        self.assertTrue(scanner.is_incomplete(single))
        packed = self.video("Pack/sub/ep 03.mkv")
        (self.lib / "Pack.aria2").write_bytes(b"")
        self.assertTrue(scanner.is_incomplete(packed))

    def test_scan_no_boot_e_so_quando_muda(self):
        from fastapi.testclient import TestClient
        self.video("Test Show - 01.mkv")
        partial = self.video("Test Show - 09.mkv")
        (self.lib / (partial.name + ".aria2")).write_bytes(b"")
        with TestClient(self.app(auto_scan=True)) as c:
            self.wait_names(c, {"Test Show - 01.mkv"})
            self.video("Test Show - 02.mkv")
            self.wait_names(c, {"Test Show - 01.mkv", "Test Show - 02.mkv"})
            (self.lib / "Test Show - 01.mkv").unlink()
            self.wait_names(c, {"Test Show - 02.mkv"})

    def test_pasta_indisponivel_nao_apaga_registros(self):
        from fastapi.testclient import TestClient
        self.video("Test Show - 01.mkv")
        with TestClient(self.app(auto_scan=True)) as c:
            self.wait_names(c, {"Test Show - 01.mkv"})
            self.lib.rename(self.root / "desconectado")
            time.sleep(0.5)
            self.assertEqual(self.names(c), {"Test Show - 01.mkv"})

    def test_headless_nao_varre(self):
        from fastapi.testclient import TestClient
        self.video("Test Show - 01.mkv")
        with mock.patch.dict(os.environ, {"AIYORI_HEADLESS": "1"}):
            with TestClient(self.app(auto_scan=True)) as c:
                time.sleep(0.5)
                self.assertEqual(self.names(c), set())

    def test_preferencia_de_spoiler_de_episodios(self):
        from fastapi.testclient import TestClient
        with TestClient(self.app(auto_scan=False)) as c:
            self.assertIs(c.get("/api/config").json()["player"]["hide_episode_spoilers"], False)
            r = c.post("/api/config", json={"player": {"hide_episode_spoilers": 1}})
            self.assertEqual(r.status_code, 200)
            self.assertIs(c.get("/api/config").json()["player"]["hide_episode_spoilers"], True)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
