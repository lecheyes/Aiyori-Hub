"""Regressões de robustez: poda do cache AniList, vocab_stats em SQL e prazo no pipe IPC do mpv."""
from __future__ import annotations

import random
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import db as dbmod  # noqa: E402
from hub import external_player as epmod  # noqa: E402
from hub import platform_os  # noqa: E402


class AniListCachePruneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "hub.db"
        self.db = dbmod.Database(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _count(self) -> int:
        return self.db._exec("SELECT COUNT(*) AS n FROM anilist_cache")[0]["n"]

    def _insert(self, key: str, age: float) -> None:
        self.db._exec("INSERT INTO anilist_cache VALUES (?,?,?)", (key, "1", time.time() - age))

    def test_prune_drops_expired_keeps_stale_fallback_and_caps_entries(self):
        self._insert("velho", dbmod.ANILIST_CACHE_MAX_AGE + 60)
        self._insert("vencido-mas-util", 7 * 86400)
        self.db.close()
        self.db = dbmod.Database(self.path)  # a poda roda na abertura
        self.assertIsNone(self.db.cache_get("velho"))
        self.assertEqual(self.db.cache_get("vencido-mas-util"), 1)

        old_max = dbmod.ANILIST_CACHE_MAX_ENTRIES
        dbmod.ANILIST_CACHE_MAX_ENTRIES = 10
        try:
            for i in range(dbmod.ANILIST_PRUNE_EVERY):
                self.db.cache_put(f"k{i}", i)
        finally:
            dbmod.ANILIST_CACHE_MAX_ENTRIES = old_max
        self.assertEqual(self._count(), 10)
        self.assertEqual(self.db.cache_get(f"k{dbmod.ANILIST_PRUNE_EVERY - 1}"), dbmod.ANILIST_PRUNE_EVERY - 1)


def _expected_stats(log: list[tuple[str, str, float]], now: float) -> dict:
    t = time.localtime(now)
    midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    days = {time.localtime(at)[:3] for _, _, at in log}
    cur = date(t.tm_year, t.tm_mon, t.tm_mday)
    if (cur.year, cur.month, cur.day) not in days:
        cur -= timedelta(days=1)
    streak = 0
    while (cur.year, cur.month, cur.day) in days:
        streak += 1
        cur -= timedelta(days=1)
    return {"reviewed_today": len({c for c, _, at in log if at >= midnight}), "streak_days": streak,
            "accuracy_pct": round(sum(r in ("good", "easy") for _, r, _ in log) * 100.0 / len(log)),
            "total_reviews": len(log), "mastered": 0, "total_cards": 0}


class VocabStatsTests(unittest.TestCase):
    def test_sql_aggregation_matches_reference_without_loading_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = dbmod.Database(Path(tmp) / "hub.db")
            now = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))
            self.assertEqual(db.vocab_stats(now=now), {"reviewed_today": 0, "streak_days": 0, "accuracy_pct": None,
                                                       "total_reviews": 0, "mastered": 0, "total_cards": 0})
            rng = random.Random(7)
            log = [(f"c{rng.randrange(40)}", rng.choice(["again", "good", "easy"]),
                    now - rng.randrange(0, 9) * 86400 - rng.random() * 40000) for _ in range(600)]
            for row in log:
                db._exec("INSERT INTO study_review_log (card_id, rating, reviewed_at) VALUES (?,?,?)", row)

            fetched: list[int] = []
            real = db._exec
            db._exec = lambda *a, **k: (lambda rows: fetched.append(len(rows)) or rows)(real(*a, **k))
            got = db.vocab_stats(now=now)
            db.close()
            self.assertEqual(got, _expected_stats(log, now))
            self.assertLess(max(fetched), 30, "o histórico inteiro não pode ir para a memória")


@unittest.skipUnless(platform_os.is_windows(), "named pipe do Windows")
class MpvPipeTimeoutTests(unittest.TestCase):
    def _server(self, replies: bytes | None):
        import _winapi

        name = rf"\\.\pipe\aiyori-test-{random.randrange(10**9)}"
        handle = _winapi.CreateNamedPipe(name, _winapi.PIPE_ACCESS_DUPLEX, 0, 1, 4096, 4096, 0, _winapi.NULL)
        release = threading.Event()

        def serve():
            try:
                _winapi.ConnectNamedPipe(handle, False)
            except OSError:
                pass  # cliente já conectado
            try:
                _winapi.ReadFile(handle, 4096)
                if replies:
                    _winapi.WriteFile(handle, replies)
                release.wait(20)
            except OSError:
                pass
            finally:
                _winapi.CloseHandle(handle)

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(release.set)
        return name

    def _query(self, method: str, name: str, prop: str):
        mgr = epmod.ExternalPlayerManager(db=None, cache_dir=Path("."))
        out: list = []
        t = threading.Thread(target=lambda: out.append(getattr(mgr, method)(name, prop)), daemon=True)
        started = time.monotonic()
        t.start()
        t.join(epmod.MPV_IPC_TIMEOUT + 3)
        self.assertFalse(t.is_alive(), "a consulta ficou presa no pipe")
        return out[0], time.monotonic() - started

    def test_mute_mpv_times_out(self):
        for method in ("_query_mpv_pipe", "_query_mpv_bool"):
            value, elapsed = self._query(method, self._server(None), "time-pos")
            self.assertIsNone(value)
            self.assertLess(elapsed, epmod.MPV_IPC_TIMEOUT + 1.5)

    def test_reply_after_event_lines_is_read(self):
        name = self._server(b'{"event":"seek"}\n{"data":12.5,"error":"success"}\n')
        self.assertEqual(self._query("_query_mpv_pipe", name, "time-pos")[0], 12.5)
        name = self._server(b'{"data":true,"error":"success"}\n')
        self.assertIs(self._query("_query_mpv_bool", name, "pause")[0], True)


if __name__ == "__main__":
    unittest.main()
