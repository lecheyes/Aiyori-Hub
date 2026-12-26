"""Regressões dos quick wins: transação do sync SRS, single-flight do AniList e leitura única de downloads."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hub import config as cfgmod
from hub import db as dbmod
from hub.anilist import AniList
from hub.server import create_app


def _item(word: str) -> dict:
    return {"word": word, "lang": "en", "updatedAt": 1700000000000}


class _CountingConn:
    def __init__(self, real):
        self.real = real
        self.commits = 0

    def commit(self):
        self.commits += 1
        self.real.commit()

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_vocab_sync_commits_once_per_batch(tmp_path: Path) -> None:
    db = dbmod.Database(tmp_path / "hub.db")
    spy = _CountingConn(db._conn)
    db._conn = spy
    res = db.vocab_sync([_item("alpha"), _item("beta"), _item("gamma")])
    assert res["stats"]["added"] == 3
    assert spy.commits == 1
    db.close()


def test_vocab_sync_rolls_back_the_whole_batch_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = dbmod.Database(tmp_path / "hub.db")
    real = dbmod.norm_sync_lang
    monkeypatch.setattr(dbmod, "norm_sync_lang", lambda v: (_ for _ in ()).throw(RuntimeError("boom"))
                        if v == "xx" else real(v))
    with pytest.raises(RuntimeError):
        db.vocab_sync([_item("alpha"), {"word": "beta", "lang": "xx"}])
    assert db.vocab_sync([])["items"] == []
    # a escrita comum continua sendo gravada depois do rollback
    db.cache_put("k", {"a": 1})
    db.close()
    again = dbmod.Database(tmp_path / "hub.db")
    assert again.cache_get("k") == {"a": 1}
    again.close()


def test_anilist_coalesces_concurrent_cache_misses(tmp_path: Path) -> None:
    db = dbmod.Database(tmp_path / "hub.db")
    ani = AniList(db)
    calls = 0

    async def fake_post(query, variables):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return {"n": calls}

    ani._post_graphql = fake_post

    async def scenario():
        first = await asyncio.gather(*[ani._query("q", {}, "same") for _ in range(5)])
        await ani.close()
        return first

    results = asyncio.run(scenario())
    assert calls == 1
    assert all(r == ({"n": 1}, False) for r in results)
    db.close()


def test_anilist_shared_failure_reaches_every_waiter_and_is_retried(tmp_path: Path) -> None:
    db = dbmod.Database(tmp_path / "hub.db")
    ani = AniList(db)
    calls = 0

    async def fake_post(query, variables):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        raise ValueError("fora do ar")

    ani._post_graphql = fake_post

    async def scenario():
        both = await asyncio.gather(ani._query("q", {}, "k"), ani._query("q", {}, "k"), return_exceptions=True)
        with pytest.raises(Exception):
            await ani._query("q", {}, "k")
        await ani.close()
        return both

    both = asyncio.run(scenario())
    assert [type(e).__name__ for e in both] == ["AniListError", "AniListError"]
    assert calls == 2
    db.close()


def test_downloads_list_reads_the_table_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfgmod, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(cfgmod, "cache_dir", lambda: tmp_path / "cache")
    (tmp_path / "data").mkdir()
    (tmp_path / "cache").mkdir()
    reads = 0
    real = dbmod.Database.dl_list

    def counting(self):
        nonlocal reads
        reads += 1
        return real(self)

    app = create_app()
    with TestClient(app) as client:
        monkeypatch.setattr(dbmod.Database, "dl_list", counting)
        body = client.get("/api/downloads").json()
    assert body["items"] == [] and body["active"] == 0
    assert reads == 1
