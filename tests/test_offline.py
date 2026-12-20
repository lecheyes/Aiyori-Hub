"""Exportação para o celular / PWA offline (offline, sem rede). Roda com pytest ou `python tests/test_offline.py`."""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="aiyorihub-offline-"))
os.environ.setdefault("AIYORI_HUB_DATA", str(TMP / "data"))

from hub import media  # noqa: E402
from hub import offline as off  # noqa: E402

ORIG = [{"start": 1.0, "end": 3.0, "text": "こんにちは"}, {"start": 4.0, "end": 6.0, "text": "linha 1\nlinha 2"}]
TRAN = [{"start": 1.0, "end": 3.0, "text": "Olá"}, {"start": 4.0, "end": 6.0, "text": "Duas linhas"}]
FID = "0123456789abcdef0123"


def events(ass: str) -> list[list[str]]:
    return [ln[len("Dialogue: "):].split(",", 9) for ln in ass.splitlines() if ln.startswith("Dialogue: ")]


class TestDualAss(unittest.TestCase):
    def test_order_follows_invert(self):
        ev = events(off.build_dual_ass(ORIG, TRAN, invert=True))
        bottom = {e[9] for e in ev if e[3] == "Bottom"}
        top = {e[9] for e in ev if e[3] == "Top"}
        self.assertIn("こんにちは", bottom)
        self.assertIn("Olá", top)
        ev = events(off.build_dual_ass(ORIG, TRAN, invert=False))
        self.assertIn("Olá", {e[9] for e in ev if e[3] == "Bottom"})
        self.assertIn("こんにちは", {e[9] for e in ev if e[3] == "Top"})

    def test_sub_gap_moves_top_line(self):
        def top_margin(gap, idx=0):
            ev = [e for e in events(off.build_dual_ass(ORIG, TRAN, sub_gap=gap)) if e[3] == "Top"]
            return int(ev[idx][7])
        self.assertEqual(top_margin(40) - top_margin(0), round(40 * 1080 / 720))
        self.assertLess(top_margin(-8), top_margin(0))
        self.assertGreater(top_margin(8, 1), top_margin(8, 0))   # original com 2 linhas: tradução sobe mais

    def test_escape_special_characters(self):
        ass = off.build_dual_ass([{"start": 0, "end": 1, "text": "{\\an8}a\\b {x}\r\nc\x00"}], [], invert=True)
        text = events(ass)[0][9]
        self.assertNotIn("{", text)
        self.assertNotIn("}", text)
        self.assertNotIn("\x00", text)
        self.assertEqual(text.count("\\N"), 1)
        self.assertNotRegex(text.replace("\\N", ""), r"\\")
        self.assertEqual(off.ass_escape("  \n "), "")

    def test_font_switches_to_cjk_when_needed(self):
        latin = off.build_dual_ass([{"start": 0, "end": 1, "text": "Ação, episódio 1"}], [])
        self.assertIn(f"Style: Bottom,{off.FONT_LATIN},", latin)
        cjk = off.build_dual_ass([{"start": 0, "end": 1, "text": "生徒会にも穴はある！"}], TRAN)
        self.assertIn(f"Style: Bottom,{off.FONT_CJK},", cjk)
        self.assertIn(f"Style: Top,{off.FONT_CJK},", cjk)
        self.assertEqual(off.pick_font([{"text": "안녕"}]), off.FONT_CJK)

    def test_times_and_empty_lines(self):
        self.assertEqual(off.ass_time(3723.456), "1:02:03.46")
        self.assertEqual(off.ass_time(-1), "0:00:00.00")
        ass = off.build_dual_ass([{"start": 0, "end": 1, "text": "   "}], [{"start": 0, "end": 0, "text": "x"}])
        ev = events(ass)
        self.assertEqual(len(ev), 1)
        self.assertNotEqual(ev[0][1], ev[0][2])   # fim sempre depois do início

    def test_translation_cues_from_ai_or_track(self):
        self.assertEqual(off.translation_cues({"cues": [{"start": 0, "end": 1, "text": "a", "tr": "b"},
                                                        {"start": 1, "end": 2, "text": "c", "tr": ""}]}),
                         [{"start": 0, "end": 1, "text": "b"}])
        self.assertEqual(off.translation_cues({"cues": [], "aux_cues": [{"start": 5, "end": 6, "text": "z", "id": 1}]}),
                         [{"start": 5, "end": 6, "text": "z"}])


class TestJobsAndEncoding(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TMP))

    def test_path_traversal_rejected(self):
        jobs = off.OfflineJobs(self.dir)
        for fid, kind in (("../../etc/passwd", "mp4"), (FID, "../x"), (FID + "/..", "mp4"), (FID, "exe"),
                          ("0123456789ABCDEF0123", "mp4")):
            with self.assertRaises(off.OfflineError):
                jobs.path(fid, kind)
        self.assertEqual(jobs.path(FID, "mkv").parent, self.dir.resolve())

    def test_concurrent_prepare_is_deduplicated(self):
        jobs = off.OfflineJobs(self.dir)
        calls = []

        async def work(job, cancel):
            calls.append(1)
            job["state"] = "rendering"
            await asyncio.sleep(0.05)
            jobs.path(FID, "mkv").write_bytes(b"x")

        async def main():
            views = [jobs.start(FID, "mkv", work) for _ in range(5)]
            await asyncio.gather(*list(jobs.tasks.values()))
            return views

        views = asyncio.run(main())
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(v["state"] == "queued" for v in views))
        self.assertEqual(jobs.view(FID, "mkv")["state"], "ready")

    def test_job_error_is_reported(self):
        jobs = off.OfflineJobs(self.dir)

        async def work(job, cancel):
            raise off.OfflineError("sem legenda")

        async def main():
            jobs.start(FID, "mp4", work)
            await asyncio.gather(*list(jobs.tasks.values()))

        asyncio.run(main())
        v = jobs.view(FID, "mp4")
        self.assertEqual((v["state"], v["error"]), ("error", "sem legenda"))

    def test_encoder_falls_back_to_libx264(self):
        src = self.dir / "src.mkv"
        src.write_bytes(b"v")
        out = off.OfflineJobs(self.dir).path(FID, "mp4")
        probe = media.Probe(duration=10, video=[media.Track(0, "video", "hevc")], audio=[media.Track(1, "audio", "opus")])
        tried = []

        def runner(args, cwd, duration, progress, cancel):
            codec = args[args.index("-c:v") + 1]
            tried.append(codec)
            if codec == "libx264":
                Path(args[-1]).write_bytes(b"mp4")
                progress(100.0, "3.0x")
                return True
            Path(args[-1]).write_bytes(b"partial")   # GPU falhou no meio: o .part é descartado
            return False

        job = {}
        used = off.render("mp4", src, probe, out, "[Script Info]\n", "auto", job, threading.Event(),
                          runner=runner, detect=lambda pref: "h264_nvenc")
        self.assertEqual(tried, ["h264_nvenc", "libx264"])
        self.assertEqual(used, "libx264")
        self.assertEqual(job["encoder"], "CPU")
        self.assertEqual(out.read_bytes(), b"mp4")
        self.assertFalse(list(self.dir.glob("*.part")))
        self.assertTrue((self.dir / f"{FID}.ass").is_file())

    def test_mkv_is_stream_copy_with_default_ass(self):
        probe = media.Probe(duration=5, video=[media.Track(0, "video", "hevc")], audio=[media.Track(1, "audio", "flac")])
        args = off.build_args("mkv", Path("in.mkv"), Path("out.mkv"), f"{FID}.ass", probe, None)
        self.assertIn("-c:v", args)
        self.assertEqual(args[args.index("-c:v") + 1], "copy")
        self.assertEqual(args[args.index("-c:a") + 1], "copy")
        self.assertEqual(args[args.index("-disposition:s:0") + 1], "default")
        self.assertFalse(off.needs_encode("mkv", probe))

    def test_pwa_video_copies_h264_and_fails_over_to_encode(self):
        h264 = media.Probe(duration=5, video=[media.Track(0, "video", "h264")], audio=[media.Track(1, "audio", "aac")])
        self.assertFalse(off.needs_encode("video", h264))
        args = off.build_args("video", Path("a.mkv"), Path("b.mp4"), "", h264, None)
        self.assertEqual(args[args.index("-c:v") + 1], "copy")
        self.assertEqual(args[args.index("-c:a") + 1], "copy")
        ten = media.Probe(duration=5, video=[media.Track(0, "video", "h264", ten_bit=True)])
        self.assertTrue(off.needs_encode("video", ten))
        self.assertIn("-an", off.build_args("video", Path("a"), Path("b"), "", ten, "libx264"))

    def test_lru_limit_keeps_active_and_recent(self):
        jobs = off.OfflineJobs(self.dir, limit_bytes=lambda: 15)
        old, new = jobs.path(FID, "mp4"), jobs.path(FID, "mkv")
        old.write_bytes(b"0" * 10)
        new.write_bytes(b"0" * 10)
        os.utime(old, (time.time() - 100, time.time() - 100))
        (self.dir / "outro.mp4").write_bytes(b"0" * 50)   # fora do padrão: nunca apagado
        jobs.enforce_limit()
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue((self.dir / "outro.mp4").exists())


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from hub.server import create_app
        cls.app = create_app()
        cls.c = TestClient(cls.app)
        cls.c.__enter__()
        vid = TMP / "lib" / "[Grp] Show - 01.mkv"
        vid.parent.mkdir(parents=True, exist_ok=True)
        vid.write_bytes(b"x")
        cls.fid = cls.app.state.db.file_upsert(vid, {"title": "Show", "episode": 1})

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)

    def test_invalid_kind_or_id_is_404(self):
        self.assertEqual(self.c.get(f"/api/offline/{self.fid}/status", params={"kind": "../../x"}).status_code, 404)
        self.assertEqual(self.c.get("/api/offline/..%2F..%2Fhub/status", params={"kind": "mp4"}).status_code, 404)
        self.assertEqual(self.c.get(f"/api/offline/{self.fid}/file", params={"kind": "mp4"}).status_code, 404)
        self.assertEqual(self.c.post(f"/api/offline/{self.fid}/prepare", json={"kind": "exe"}).status_code, 404)

    def test_sync_round_trip_keeps_newest(self):
        db = self.app.state.db
        db.progress_put(self.fid, 100.0, 1400.0)          # salvo agora no computador
        old = time.time() - 3600
        r = self.c.post("/api/offline/sync", json={"progress": [
            {"file_id": self.fid, "position": 50, "duration": 1400, "updated_at": old},
            {"file_id": "../etc", "position": 1, "duration": 2, "updated_at": old}],
            "vocab": [{"termo": "猫", "frase": "猫がいる", "traducao": "gato"}, {"termo": ""}, "x"]}).json()
        self.assertEqual((r["progress_applied"], r["progress_skipped"], r["vocab_saved"]), (0, 2, 1))
        self.assertEqual(db.progress_get(self.fid)["position"], 100.0)
        newer = time.time() + 1
        r = self.c.post("/api/offline/sync", json={"progress": [
            {"file_id": self.fid, "position": 700, "duration": 1400, "updated_at": newer}]}).json()
        self.assertEqual(r["progress_applied"], 1)
        self.assertEqual(r["progress"][self.fid]["position"], 700.0)
        self.assertLessEqual(db.progress_get(self.fid)["updated_at"], time.time())   # futuro é limitado a agora
        self.assertTrue(any(v["termo"] == "猫" for v in self.c.get("/api/vocab").json()["items"]))

    def test_https_url_validation_and_proxied_requests_need_pairing(self):
        bad = self.c.post("/api/config", json={"lan_https_url": "http://x.ts.net"})
        self.assertEqual(bad.status_code, 400)
        ok = self.c.post("/api/config", json={"lan_https_url": "https://pc.tail1234.ts.net/"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["lan_https_url"], "https://pc.tail1234.ts.net")
        info = self.c.get("/api/network/info").json()
        self.assertTrue(info["https_pair_url"].startswith("https://pc.tail1234.ts.net/pair?token="))
        self.assertEqual(self.c.get("/api/network/qr", params={"mode": "https"}).headers["content-type"], "image/svg+xml")
        # via Tailscale Serve: chega como loopback, mas precisa de pareamento e não vê PIN
        hdr = {"host": "pc.tail1234.ts.net", "x-forwarded-for": "100.101.102.103"}
        self.assertEqual(self.c.get("/api/library", headers=hdr).status_code, 401)
        self.assertEqual(self.c.get("/", headers=hdr, follow_redirects=False).status_code, 303)
        tok = info["https_pair_url"].split("token=")[1]
        r = self.c.get("/pair", params={"token": tok}, headers=hdr, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        pair_hdr = {**hdr, "cookie": "; ".join(f"{k}={v}" for k, v in r.cookies.items())}
        paired = self.c.get("/api/network/info", headers=pair_hdr).json()
        self.assertFalse(paired["local"])
        self.assertNotIn("pin", paired)
        self.assertEqual(self.c.get("/api/network/qr", headers=pair_hdr).status_code, 403)
        self.assertEqual(self.c.get("/api/config", headers=pair_hdr).json()["is_local"], False)
        self.c.post("/api/config", json={"lan_https_url": ""})


class TestStage3MultiAudioAutoTranslateBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from hub.server import create_app
        cls.app = create_app()
        cls.c = TestClient(cls.app)
        cls.c.__enter__()
        d = TMP / "lib-s3"
        d.mkdir(parents=True, exist_ok=True)
        cls.v1 = d / "[Grp] S3 - 01.mkv"
        cls.v2 = d / "[Grp] S3 - 02.mkv"
        cls.v1.write_bytes(b"a" * 2048)
        cls.v2.write_bytes(b"b" * 4096)
        cls.fid1 = cls.app.state.db.file_upsert(cls.v1, {"title": "S3", "episode": 1})
        cls.fid2 = cls.app.state.db.file_upsert(cls.v2, {"title": "S3", "episode": 2})
        cls.probe2 = media.Probe(
            duration=120.0,
            video=[media.Track(0, "video", "h264")],
            audio=[
                media.Track(1, "audio", "aac", lang="jpn", title="Japanese", default=True, channels="stereo", audio_index=0),
                media.Track(2, "audio", "aac", lang="eng", title="English Dub", channels="5.1", audio_index=1),
            ],
            subtitles=[media.Track(3, "subtitle", "ass", lang="eng", title="English", default=True, text=True)],
        )

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)

    def test_audio_selection_map_and_cache_isolation(self):
        self.assertEqual(off.normalize_kind("mp4_burn"), "mp4")
        self.assertEqual(off.normalize_kind("mkv_soft"), "mkv")
        self.assertEqual(off.normalize_kind("pwa"), "video")

        for kind in ("mp4_burn", "mkv_soft", "pwa"):
            args = off.build_args(
                kind, self.v1, TMP / f"out.{kind}", f"{FID}.ass", self.probe2, None,
                audio_ordinal=1,
                orig_sub_name=f"{FID}-orig.srt" if kind == "mkv_soft" else None,
                tr_sub_name=f"{FID}-tr.srt" if kind == "mkv_soft" else None,
                orig_lang="en",
                tr_lang="pt",
            )
            joined = " ".join(args)
            self.assertIn("-map 0:v:0 -map 0:a:1", joined)
            if kind == "mkv_soft":
                self.assertIn("-c:s:0 ass", joined)
                self.assertIn("-c:s:1 srt", joined)
                self.assertIn("-c:s:2 srt", joined)

        jobs = off.OfflineJobs(TMP / "iso-cache")
        p0 = jobs.path(FID, "mp4_burn", audio_ordinal=0, lang_pair="ja-ptbr")
        p1 = jobs.path(FID, "mp4_burn", audio_ordinal=1, lang_pair="ja-ptbr")
        p2 = jobs.path(FID, "mp4_burn", audio_ordinal=1, lang_pair="en-ptbr")
        self.assertEqual(len({p0, p1, p2}), 3)
        self.assertTrue(off.FILE_RE.fullmatch(p1.name))

        s0 = off.signature(self.v1, "mp4_burn", "ass", audio_ordinal=0, lang_pair="ja-ptbr")
        s1 = off.signature(self.v1, "mp4_burn", "ass", audio_ordinal=1, lang_pair="ja-ptbr")
        s2 = off.signature(self.v1, "mp4_burn", "ass", audio_ordinal=1, lang_pair="en-ptbr")
        self.assertEqual(len({s0, s1, s2}), 3)

    def test_saved_audio_and_explicit_audio_override_route(self):
        from unittest import mock

        self.app.state.db.choice_set(self.fid1, audio=2)  # stream_index 2 -> ordinal 1

        def fake_render(kind, src, pr, out, ass, pref, job, cancel, **kwargs):
            out.write_bytes(b"ok")
            return "copy"

        with mock.patch.object(media, "probe", return_value=self.probe2), \
                mock.patch.object(media, "extract_subtitle", return_value=self._write_srt(TMP / "s3.srt")), \
                mock.patch.object(off, "render", side_effect=fake_render):
            # Sem audio explícito: usa saved_audio (ordinal 1) e auto_translate=False para não precisar de chave IA
            r1 = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mp4_burn", "auto_translate": False})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json()["audio_index"], 1)

            # Com audio explícito: sobrescreve saved_audio para ordinal 0
            r2 = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mp4_burn", "audio": 0, "auto_translate": False})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["audio_index"], 0)

            # Faixa inválida -> 400
            r_bad = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mp4_burn", "audio": 5})
            self.assertEqual(r_bad.status_code, 400)

    def test_auto_translate_stage_bypass_and_error(self):
        from unittest import mock

        srt_path = self._write_srt(TMP / "s3-tr.srt")
        seen_states: list[str] = []

        def wait_ready(fid, kind, audio, lang_pair, timeout=5.0):
            deadline = time.monotonic() + timeout
            st = {}
            while time.monotonic() < deadline:
                st = self.c.get(f"/api/offline/{fid}/status", params={"kind": kind, "audio": audio, "lang": lang_pair}).json()
                seen_states.append(st["state"])
                if st["state"] not in off.ACTIVE:
                    return st
                time.sleep(0.05)
            return st

        class FakeEngine:
            ready = True

            async def translate_batch(self, texts, ctx, src, tgt, glossary):
                await asyncio.sleep(0.08)
                return [f"TR:{t}" for t in texts]

        class UnreadyEngine:
            ready = False

        # 1. Sem chave de IA + auto_translate=True -> erro acionável
        with mock.patch.object(media, "probe", return_value=self.probe2), \
                mock.patch.object(media, "extract_subtitle", return_value=srt_path), \
                mock.patch("hub.server.StandaloneEngine", lambda *a, **kw: UnreadyEngine()):
            r = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mkv_soft", "audio": 0, "auto_translate": True})
            self.assertEqual(r.status_code, 200)
            d = r.json()
            st = wait_ready(self.fid1, d["kind"], d["audio_index"], d["lang_pair"])
            self.assertEqual(st["state"], "error")
            self.assertIn("chave", st["error"].lower())

        # 2. Com motor pronto -> executa translating e grava no cache
        self.app.state.db.choice_set(self.fid1, original="s3", aux="ai")
        with mock.patch.object(media, "probe", return_value=self.probe2), \
                mock.patch.object(media, "extract_subtitle", return_value=srt_path), \
                mock.patch.object(off, "render", side_effect=lambda *a, **kw: a[3].write_bytes(b"mkv") or "copy"), \
                mock.patch("hub.server.StandaloneEngine", lambda *a, **kw: FakeEngine()):
            seen_states.clear()
            r = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mkv_soft", "audio": 0, "auto_translate": True})
            self.assertEqual(r.status_code, 200)
            d = r.json()
            st = wait_ready(self.fid1, d["kind"], d["audio_index"], d["lang_pair"])
            self.assertEqual(st["state"], "ready")
            self.assertIsNotNone(self.app.state.db.cues_get(self.fid1, "s3", "pt-BR"))

        # 3. Com tradução já em cache -> bypass imediato de 'translating'
        with mock.patch.object(media, "probe", return_value=self.probe2), \
                mock.patch.object(media, "extract_subtitle", return_value=srt_path), \
                mock.patch.object(off, "render", side_effect=lambda *a, **kw: a[3].write_bytes(b"mp4") or "copy"), \
                mock.patch("hub.server.StandaloneEngine", lambda *a, **kw: UnreadyEngine()):
            seen_states.clear()
            r = self.c.post(f"/api/offline/{self.fid1}/prepare", json={"mode": "mp4_burn", "audio": 0, "auto_translate": True})
            self.assertEqual(r.status_code, 200)
            d = r.json()
            st = wait_ready(self.fid1, d["kind"], d["audio_index"], d["lang_pair"])
            self.assertEqual(st["state"], "ready")
            self.assertNotIn("translating", seen_states)

    def test_estimate_and_sequential_batch_with_cancel(self):
        from unittest import mock

        with mock.patch.object(media, "probe", return_value=self.probe2):
            for mode in ("mp4_burn", "mkv_soft", "pwa"):
                r = self.c.post("/api/offline/estimate", json={"file_ids": [self.fid1, self.fid2], "mode": mode})
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertEqual(len(body["items"]), 2)
                self.assertGreater(body["total_bytes"], 0)

        # Execução sequencial estrita via start_batch (max_active == 1)
        active = 0
        max_active = 0
        jobs = off.OfflineJobs(TMP / "batch-seq")

        async def run_seq():
            nonlocal active, max_active

            async def worker(entry, cancel):
                nonlocal active, max_active
                active += 1
                max_active = max(max_active, active)
                entry["state"] = "rendering"
                await asyncio.sleep(0.05)
                active -= 1

            bv = jobs.start_batch([{"file_id": self.fid1}, {"file_id": self.fid2}], "mp4_burn", worker)
            await asyncio.gather(*list(jobs._batch_tasks.values()))
            return jobs.batch_view(bv["id"])

        final_view = asyncio.run(run_seq())
        self.assertEqual(max_active, 1)
        self.assertEqual(final_view["state"], "ready")
        self.assertEqual(final_view["done"], 2)

        # Cancelamento limpo de lote
        async def run_cancel():
            async def slow_worker(entry, cancel):
                entry["state"] = "rendering"
                await asyncio.sleep(5.0)

            bv = jobs.start_batch([{"file_id": self.fid1}, {"file_id": self.fid2}], "mp4_burn", slow_worker)
            await asyncio.sleep(0.03)
            canceled = jobs.cancel_batch(bv["id"])
            for t in list(jobs._batch_tasks.values()):
                try:
                    await t
                except asyncio.CancelledError:
                    pass
            return canceled

        canceled_view = asyncio.run(run_cancel())
        self.assertEqual(canceled_view["state"], "canceled")
        self.assertEqual(len(jobs._batch_tasks), 0)

    def test_new_offline_routes_require_lan_pairing(self):
        from unittest import mock

        self.c.post("/api/config", json={"lan_https_url": "https://pc.tail5678.ts.net/"})
        info = self.c.get("/api/network/info").json()
        tok = info["https_pair_url"].split("token=")[1]
        hdr = {"host": "pc.tail5678.ts.net", "x-forwarded-for": "100.101.102.104"}

        self.assertEqual(self.c.post("/api/offline/estimate", json={"file_ids": [self.fid1]}, headers=hdr).status_code, 401)
        self.assertEqual(self.c.post("/api/offline/batch", json={"file_ids": [self.fid1], "mode": "mp4_burn"}, headers=hdr).status_code, 401)

        r_pair = self.c.get("/pair", params={"token": tok}, headers=hdr, follow_redirects=False)
        pair_hdr = {**hdr, "cookie": "; ".join(f"{k}={v}" for k, v in r_pair.cookies.items())}
        with mock.patch.object(media, "probe", return_value=self.probe2):
            self.assertEqual(self.c.post("/api/offline/estimate", json={"file_ids": [self.fid1]}, headers=pair_hdr).status_code, 200)
        self.c.post("/api/config", json={"lan_https_url": ""})

    def test_batch_running_is_busy_and_invalid_audio_rejected(self):
        jobs = off.OfflineJobs(TMP / "busy-running")
        with self.assertRaises(off.OfflineError):
            jobs.path(self.fid1, "mp4", audio_ordinal=-1)
        with self.assertRaises(off.OfflineError):
            jobs.path(self.fid1, "mp4", audio_ordinal=True)  # type: ignore[arg-type]

        p = jobs.path(self.fid1, "mp4", audio_ordinal=0)
        jobs.batches["b1"] = {
            "id": "b1",
            "kind": "mp4",
            "state": "running",
            "total": 1,
            "done": 0,
            "current_file_id": self.fid1,
            "error": "",
            "items": [{"file_id": self.fid1, "audio_index": 0, "lang_pair": "", "state": "rendering"}],
        }
        self.assertIn(p, jobs.busy_paths())

        # encode_with_fallback não dispara segundo encoder se cancel já estiver setado
        cancel = threading.Event()
        calls: list[str | None] = []

        def run_enc(_args):
            calls.append("run")
            cancel.set()
            return False

        part = p.with_name(p.name + ".part")
        res = off.encode_with_fallback(lambda enc: [str(enc)], ["h264_nvenc", "libx264"], run_enc, part, cancel=cancel)
        self.assertEqual(res, "canceled")
        self.assertEqual(calls, ["run"])

    def test_estimate_dedupes_ids_and_package_validates_audio(self):
        from unittest import mock

        with mock.patch.object(media, "probe", return_value=self.probe2):
            r_dup = self.c.post("/api/offline/estimate", json={"file_ids": [self.fid1, self.fid1, self.fid2], "mode": "mp4_burn"})
            self.assertEqual(r_dup.status_code, 200)
            items = r_dup.json()["items"]
            self.assertEqual([it["file_id"] for it in items], [self.fid1, self.fid2])
            self.assertEqual(r_dup.json()["total_bytes"], sum(it["bytes"] for it in items))

            r_bad_neg = self.c.get(f"/api/offline/{self.fid1}/package", params={"audio": -1})
            self.assertEqual(r_bad_neg.status_code, 400)
            r_bad_oob = self.c.get(f"/api/offline/{self.fid1}/package", params={"audio": 9})
            self.assertEqual(r_bad_oob.status_code, 400)

    def test_cancel_during_translating_cancels_tq(self):
        from unittest import mock

        srt_path = self._write_srt(TMP / "cancel-tr.srt")
        fid = self.fid2
        self.app.state.db.choice_set(fid, original="s3", aux="ai")
        started = threading.Event()
        canceled_keys: list[tuple] = []

        class SlowEngine:
            ready = True

            async def translate_batch(self, texts, ctx, src, tgt, glossary):
                started.set()
                await asyncio.sleep(5.0)
                return [f"TR:{t}" for t in texts]

        orig_cancel = self.app.state.tq.cancel

        def spy_cancel(key):
            canceled_keys.append(key)
            return orig_cancel(key)

        with mock.patch.object(media, "probe", return_value=self.probe2), \
                mock.patch.object(media, "extract_subtitle", return_value=srt_path), \
                mock.patch("hub.server.StandaloneEngine", lambda *a, **kw: SlowEngine()), \
                mock.patch.object(self.app.state.tq, "cancel", side_effect=spy_cancel):
            r = self.c.post(f"/api/offline/{fid}/prepare", json={"mode": "mkv_soft", "audio": 0, "auto_translate": True})
            self.assertEqual(r.status_code, 200)
            d = r.json()
            self.assertTrue(started.wait(timeout=3.0))
            rc = self.c.post(f"/api/offline/{fid}/cancel", json={"kind": d["kind"], "audio": d["audio_index"], "lang_pair": d["lang_pair"]})
            self.assertEqual(rc.status_code, 200)
            self.assertEqual(rc.json()["state"], "canceled")
            self.assertTrue(any(k[0] == fid for k in canceled_keys))

    @staticmethod
    def _write_srt(path: Path) -> Path:
        path.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello world\n", encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main(verbosity=1)
