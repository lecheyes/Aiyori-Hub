"""Testes da Fase 4 v3.0 — Mediastream (FFmpeg/HLS/fMP4) e extração segura de legendas ASS."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hub import config as cfgmod  # noqa: E402
from hub import media as mediamod  # noqa: E402
from hub import mediastream as msmod  # noqa: E402
from hub import platform_os  # noqa: E402
from hub.db import Database  # noqa: E402
from hub.server import create_app  # noqa: E402


def _fid(path: Path) -> str:
    return hashlib.sha1(str(path.resolve()).encode("utf-8", "replace")).hexdigest()[:20]


def _register_file(data_dir: Path, file_path: Path) -> str:
    db = Database(data_dir / "hub.db")
    try:
        return db.file_upsert(
            file_path.resolve(),
            {"title": "TestAnime", "episode": 1, "season": 1, "group": "", "resolution": "", "media_id": None},
        )
    finally:
        db.close()


class MediastreamLimitsTests(unittest.TestCase):
    def _manager(self, tmp: str, **kw):
        src = Path(tmp) / "ep.mkv"
        src.write_bytes(b"x")
        mgr = msmod.MediastreamManager(Path(tmp) / "ms", ffmpeg_resolver=lambda: "ffmpeg",
                                       ffprobe_resolver=lambda: "ffprobe", **kw)
        start = lambda ep: mgr.start_session(ep * 20, src, duration=20.0, video_codec="h264",
                                             pix_fmt="yuv420p", audio_codec="flac")
        return mgr, start

    def test_disk_cap_evicts_only_idle_sessions_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, start = self._manager(tmp, max_sessions=5, max_disk_bytes=2500)
            old, newer, active = start("a"), start("b"), start("c")
            for s in (old, newer, active):
                (s.dir / "seg0.ts").write_bytes(b"0" * 1000)
            old.last_access = time.monotonic() - 200.0
            newer.last_access = time.monotonic() - 100.0
            mgr._enforce_disk_cap()
            self.assertEqual(set(mgr.sessions), {newer.sid, active.sid})

            # acima do teto só com sessão em uso: nada é encerrado
            (active.dir / "seg1.ts").write_bytes(b"0" * 5000)
            newer.last_access = time.monotonic()
            mgr._enforce_disk_cap()
            self.assertEqual(set(mgr.sessions), {newer.sid, active.sid})
            mgr.close()

    def test_simultaneous_starts_respect_session_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, start = self._manager(tmp, max_sessions=1)
            real_token = msmod.secrets.token_hex
            barrier = threading.Barrier(2)

            def slow_reap(*a, **k):
                barrier.wait(5)  # as duas partidas chegam juntas à seção de admissão
                return 0

            mgr.reap_idle = slow_reap
            threads = [threading.Thread(target=start, args=(ep,)) for ep in "ab"]
            # alarga a janela entre escolher o que encerrar e registrar a sessão nova
            with mock.patch.object(msmod.secrets, "token_hex", lambda n: (time.sleep(0.2), real_token(n))[1]):
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(10)
            self.assertEqual(len(mgr.sessions), 1)
            mgr.close()


class MediastreamUnitTests(unittest.TestCase):
    def test_decide_playback_matrix(self):
        self.assertEqual(msmod.decide_playback(".mp4", "h264", "yuv420p", "aac")[0], "direct")
        self.assertEqual(msmod.decide_playback(".mp4", "h264", "yuv420p", "aac", audio_selected=True)[0], "remux")
        self.assertEqual(msmod.decide_playback(".mkv", "h264", "yuv420p", "flac")[0], "remux")
        self.assertEqual(msmod.decide_playback(".mkv", "h264", "yuv420p", "eac3")[0], "remux")
        self.assertEqual(msmod.decide_playback(".mkv", "h264", "yuv420p", "dts")[0], "remux")
        self.assertEqual(msmod.decide_playback(".mkv", "hevc", "yuv420p10le", "aac")[0], "transcode")
        self.assertEqual(msmod.decide_playback(".mp4", "h264", "yuv420p10le", "aac")[0], "transcode")
        self.assertEqual(msmod.decide_playback(".mp4", "h264", "yuv420p", "aac", quality="720p")[0], "transcode")

    def test_validate_segment_name_blocks_traversal(self):
        self.assertEqual(msmod.validate_segment_name("seg0.ts"), 0)
        self.assertEqual(msmod.validate_segment_name("seg123.ts"), 123)
        for bad in ("../secret", "..\\secret", "seg0.ts.bak", "index.m3u8", "seg-1.ts", "", "a/seg0.ts", "seg0.mp4"):
            self.assertIsNone(msmod.validate_segment_name(bad), bad)

    def test_build_commands_no_burn_in_and_libx264_fallback(self):
        src = Path("C:/fake/ep01.mkv")
        out_dir = Path("C:/fake/hls")
        hls_cmd = msmod.build_hls_args(
            "ffmpeg",
            src,
            out_dir,
            mode="transcode",
            codec="libx264",
            quality="720p",
            start_seg=2,
        )
        self.assertIsInstance(hls_cmd, list)
        self.assertIn("-sn", hls_cmd)
        self.assertIn("-dn", hls_cmd)
        self.assertIn("libx264", hls_cmd)
        self.assertIn("veryfast", hls_cmd)
        self.assertIn("yuv420p", hls_cmd)
        joined = " ".join(hls_cmd)
        self.assertNotIn("subtitles=", joined)
        self.assertNotIn("ass=", joined)

        fmp4_cmd = msmod.build_fmp4_args(
            "ffmpeg",
            src,
            mode="remux",
            codec="libx264",
            quality="source",
            start_seconds=12.5,
        )
        self.assertIn("copy", fmp4_cmd)
        self.assertIn("-sn", fmp4_cmd)
        self.assertIn("frag_keyframe+empty_moov+default_base_moof", fmp4_cmd)
        self.assertNotIn("subtitles=", " ".join(fmp4_cmd))
        self.assertNotIn("ass=", " ".join(fmp4_cmd))

    def test_parse_ass_cues_safe_styles_no_html(self):
        sample_ass = """[Script Info]
Title: Test
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:02.50,Default,,0,0,0,,{\\an8\\i1\\b1\\c&H0000FF&}<script>alert(1)</script> Hello
"""
        cues = msmod.parse_ass_cues(sample_ass)
        self.assertEqual(len(cues), 1)
        c = cues[0]
        self.assertTrue(c["top"])
        self.assertEqual(c["style"]["align"], "top")
        self.assertTrue(c["style"]["italic"])
        self.assertTrue(c["style"]["bold"])
        self.assertEqual(c["style"]["color"], "#FF0000")
        self.assertNotIn("\\an8", c["text"])
        self.assertNotIn("\\i1", c["text"])
        # Mantido como texto literal (o frontend usa textContent, nunca innerHTML).
        self.assertIn("<script>alert(1)</script>", c["text"])

    def test_missing_ffmpeg_graceful_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ep = Path(tmp) / "ep01.mp4"
            ep.write_bytes(b"fake")
            old = os.environ.get("AIYORI_HUB_DATA")
            os.environ["AIYORI_HUB_DATA"] = str(data_dir)
            try:
                fid = _register_file(data_dir, ep)
                app = create_app(ffprobe_resolver=lambda: None, ffmpeg_resolver=lambda: None)
                with TestClient(app) as client:
                    r = client.get(f"/api/episodes/{fid}/stream-info")
                    self.assertEqual(r.status_code, 200)
                    body = r.json()
                    self.assertFalse(body["available"])
                    self.assertEqual(body["decision"], "direct")
                    self.assertNotIn(str(tmp), r.text)

                    st = client.get("/api/mediastream/status")
                    self.assertEqual(st.status_code, 200)
                    self.assertFalse(st.json()["ffmpeg_available"])
                    self.assertFalse(st.json()["ffprobe_available"])

                    bad = client.post("/api/mediastream/start", json={"episode_id": fid})
                    self.assertEqual(bad.status_code, 503)
            finally:
                if old is None:
                    os.environ.pop("AIYORI_HUB_DATA", None)
                else:
                    os.environ["AIYORI_HUB_DATA"] = old

    def test_session_lifecycle_kills_previous_and_reaps_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ms"
            mgr = msmod.MediastreamManager(
                root,
                ffmpeg_resolver=lambda: "ffmpeg",
                ffprobe_resolver=lambda: "ffprobe",
                idle_ttl=10.0,
            )
            fake_src = Path(tmp) / "ep.mkv"
            fake_src.write_bytes(b"x")
            s1 = mgr.start_session("a" * 20, fake_src, duration=20.0, video_codec="h264", pix_fmt="yuv420p", audio_codec="flac")
            mock_proc = mock.MagicMock()
            mock_proc.poll.return_value = None
            s1.proc = mock_proc
            s1_dir = s1.dir
            self.assertTrue(s1_dir.is_dir())

            # Nova sessão para o mesmo episódio encerra a anterior e remove pasta.
            s2 = mgr.start_session("a" * 20, fake_src, duration=20.0, video_codec="h264", pix_fmt="yuv420p", audio_codec="flac")
            mock_proc.kill.assert_called_once()
            self.assertFalse(s1_dir.exists())
            self.assertIn(s2.sid, mgr.sessions)

            # Reaper remove sessão expirada e pasta órfã.
            orphan = root / "orphan_dir"
            orphan.mkdir(parents=True, exist_ok=True)
            s2.last_access = time.monotonic() - 100.0
            removed = mgr.reap_idle()
            self.assertGreaterEqual(removed, 2)
            self.assertFalse(s2.dir.exists())
            self.assertFalse(orphan.exists())
            mgr.close()

    def test_path_traversal_and_unknown_episode_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ep = Path(tmp) / "ep.mkv"
            ep.write_bytes(b"x")
            old = os.environ.get("AIYORI_HUB_DATA")
            os.environ["AIYORI_HUB_DATA"] = str(data_dir)
            try:
                fid = _register_file(data_dir, ep)
                app = create_app(ffmpeg_resolver=lambda: "ffmpeg", ffprobe_resolver=lambda: "ffprobe")
                with TestClient(app) as client:
                    # episódio desconhecido
                    self.assertEqual(client.get("/api/episodes/00000000000000000000/stream-info").status_code, 404)
                    # cria sessão manualmente para testar validação de segmento
                    sess = app.state.mediastream.start_session(
                        fid, ep, duration=12.0, video_codec="h264", pix_fmt="yuv420p", audio_codec="flac"
                    )
                    for bad in ("..%2Fsecret", "..%5Csecret", "secret.txt", "seg-1.ts"):
                        r = client.get(f"/api/mediastream/{sess.sid}/{bad}")
                        self.assertIn(r.status_code, (400, 404), bad)
                    client.post(f"/api/mediastream/{sess.sid}/stop")
            finally:
                if old is None:
                    os.environ.pop("AIYORI_HUB_DATA", None)
                else:
                    os.environ["AIYORI_HUB_DATA"] = old

    @unittest.skipUnless(msmod.ffmpeg_exe_safe() and msmod.ffprobe_exe_safe(), "ffmpeg/ffprobe indisponível")
    def test_real_ffmpeg_smoke_mkv_remux_and_ass_extract(self):
        ff = msmod.ffmpeg_exe_safe()
        assert ff is not None
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            ass_file = Path(tmp) / "sample.ass"
            ass_file.write_text(
                "[Script Info]\nScriptType: v4.00+\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.20,0:00:03.50,Default,,0,0,0,,{\\i1}Konnichiwa sekai!\n",
                encoding="utf-8",
            )
            mkv = Path(tmp) / "TestAnime - 01.mkv"
            gen = subprocess.run(
                [
                    ff, "-hide_banner", "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=24:d=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                    "-i", str(ass_file),
                    "-map", "0:v", "-map", "1:a", "-map", "2:s",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "flac",
                    "-c:s", "ass",
                    "-metadata:s:a:0", "language=jpn",
                    "-metadata:s:s:0", "language=jpn",
                    str(mkv),
                ],
                capture_output=True,
                timeout=30,
                stdin=subprocess.DEVNULL,
                **platform_os.subprocess_kwargs(),
            )
            self.assertEqual(gen.returncode, 0, gen.stderr.decode("utf-8", "replace"))

            old = os.environ.get("AIYORI_HUB_DATA")
            os.environ["AIYORI_HUB_DATA"] = str(data_dir)
            try:
                msmod.clear_probe_cache()
                fid = _register_file(data_dir, mkv)
                # sem auto_scan: a varredura do boot (BOOT_SCAN_DELAY) apaga do banco o MKV, que está fora da biblioteca
                app = create_app(auto_scan=False)
                with TestClient(app) as client:
                    info_r = client.get(f"/api/episodes/{fid}/stream-info")
                    self.assertEqual(info_r.status_code, 200)
                    info = info_r.json()
                    self.assertTrue(info["available"])
                    self.assertEqual(info["decision"], "remux")
                    self.assertEqual(info["audio_codec"], "flac")
                    self.assertNotIn(str(tmp), info_r.text)
                    self.assertTrue(info["subtitle_tracks"])
                    sub_idx = info["subtitle_tracks"][0]["index"]

                    ass_r = client.get(f"/api/episodes/{fid}/embedded-sub/{sub_idx}?format=ass")
                    self.assertEqual(ass_r.status_code, 200)
                    self.assertIn("Konnichiwa sekai!", ass_r.text)

                    vtt_r = client.get(f"/api/episodes/{fid}/embedded-sub/{sub_idx}?format=vtt")
                    self.assertEqual(vtt_r.status_code, 200)
                    self.assertIn("WEBVTT", vtt_r.text)

                    json_r = client.get(f"/api/episodes/{fid}/embedded-sub/{sub_idx}?format=json")
                    self.assertEqual(json_r.status_code, 200)
                    cues = json_r.json()["cues"]
                    self.assertEqual(len(cues), 1)
                    self.assertTrue(cues[0]["style"]["italic"])

                    start_r = client.post("/api/mediastream/start", json={"episode_id": fid, "mode": "auto"})
                    self.assertEqual(start_r.status_code, 200)
                    start_body = start_r.json()
                    sid = start_body["session_id"]
                    self.assertEqual(start_body["mode"], "remux")

                    pl_r = client.get(start_body["playlist_url"])
                    self.assertEqual(pl_r.status_code, 200)
                    self.assertIn("#EXTM3U", pl_r.text)
                    self.assertIn("seg0.ts", pl_r.text)

                    seg_r = client.get(f"/api/mediastream/{sid}/seg0.ts")
                    self.assertEqual(seg_r.status_code, 200)
                    self.assertGreater(len(seg_r.content), 1000)

                    stop_r = client.post(f"/api/mediastream/{sid}/stop")
                    self.assertEqual(stop_r.status_code, 200)
                    self.assertFalse((app.state.mediastream.root / sid).exists())
            finally:
                if old is None:
                    os.environ.pop("AIYORI_HUB_DATA", None)
                else:
                    os.environ["AIYORI_HUB_DATA"] = old

    def test_open_fmp4_stream_closes_stdout_on_exit(self):
        from unittest.mock import MagicMock, patch
        import tempfile
        from hub import mediastream as ms

        fake_stdout = MagicMock()
        fake_stdout.read.side_effect = [b"chunk1", b""]
        fake_proc = MagicMock()
        fake_proc.stdout = fake_stdout
        fake_proc.poll.return_value = 0

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "ep.mkv"
            src.write_bytes(b"fake")
            mgr = ms.MediastreamManager(root / "ms", ffmpeg_resolver=lambda: "ffmpeg", ffprobe_resolver=lambda: "ffprobe")
            try:
                s = mgr.start_session("ep1", src, mode="remux", quality="source", duration=10.0)
                with patch("hub.mediastream.subprocess.Popen", return_value=fake_proc):
                    chunks = list(mgr.open_fmp4_stream(s))
                self.assertEqual(chunks, [b"chunk1"])
                fake_stdout.close.assert_called_once()
            finally:
                mgr.close()

    def test_parse_ass_cues_keeps_dialogue_styles_containing_op_or_ed(self):
        from hub import mediastream as ms

        raw = """[Script Info]
ScriptType: v4.00+
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,30,1
Style: TopDialogue,Arial,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,8,20,20,30,1
Style: Centered,Arial,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,5,20,20,30,1
Style: OP1,Arial,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,30,1
Style: ED,Arial,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,2,1,2,20,20,30,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,TopDialogue,,0,0,0,,Keep top dialogue
Dialogue: 0,0:00:02.50,0:00:03.50,Centered,,0,0,0,,Keep centered line
Dialogue: 0,0:00:04.00,0:00:05.00,OP1,,0,0,0,,Skip opening lyric
Dialogue: 0,0:00:05.50,0:00:06.50,ED,,0,0,0,,Skip ending lyric
"""
        cues = ms.parse_ass_cues(raw)
        self.assertEqual([c["text"] for c in cues], ["Keep top dialogue", "Keep centered line"])


if __name__ == "__main__":
    unittest.main()
