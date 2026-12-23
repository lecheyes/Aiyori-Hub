"""Testes offline de Skip OP/ED/Recap (capítulos MKV + AniSkip v2) e selos Filler/Recap (Jikan v4)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

from hub import config as cfgmod
from hub import fillers as fillermod
from hub import skip_times as skipmod
from hub.db import Database
from hub.server import create_app


def _make_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    aniskip_transport: httpx.AsyncBaseTransport | None = None,
    jikan_transport: httpx.AsyncBaseTransport | None = None,
    ffprobe_resolver=None,
) -> tuple[TestClient, Database]:
    monkeypatch.setenv("AIYORI_HUB_DATA", str(tmp_path))
    monkeypatch.setattr(cfgmod, "data_dir", lambda: tmp_path)
    app = create_app(
        aniskip_transport=aniskip_transport,
        jikan_transport=jikan_transport,
        ffprobe_resolver=ffprobe_resolver if ffprobe_resolver is not None else (lambda: None),
    )
    client = TestClient(app, base_url="http://127.0.0.1:18770")
    return client, app.state.db


def test_classify_chapter_title():
    assert skipmod.classify_chapter_title("Opening") == "op"
    assert skipmod.classify_chapter_title("OP 1") == "op"
    assert skipmod.classify_chapter_title("Intro Theme") == "op"
    assert skipmod.classify_chapter_title("Abertura") == "op"
    assert skipmod.classify_chapter_title("Ending") == "ed"
    assert skipmod.classify_chapter_title("ED2") == "ed"
    assert skipmod.classify_chapter_title("Outro") == "ed"
    assert skipmod.classify_chapter_title("End Credits") == "ed"
    assert skipmod.classify_chapter_title("Recap") == "recap"
    assert skipmod.classify_chapter_title("Previously on...") == "recap"
    assert skipmod.classify_chapter_title("Preview") == "preview"
    assert skipmod.classify_chapter_title("Next Episode") == "preview"
    assert skipmod.classify_chapter_title("Part A") is None
    assert skipmod.classify_chapter_title("Episode 1") is None


def test_probe_chapters_ffprobe_filters_invalid_intervals(tmp_path: Path):
    mkv = tmp_path / "ep01.mkv"
    mkv.write_bytes(b"fake")
    fake_json = {
        "chapters": [
            {"start_time": "0.0", "end_time": "45.0", "tags": {"title": "Recap"}},
            {"start_time": "45.0", "end_time": "135.0", "tags": {"title": "Opening"}},
            {"start_time": "200.0", "end_time": "190.0", "tags": {"title": "Ending"}},   # inválido: end <= start
            {"start_time": "300.0", "end_time": "302.0", "tags": {"title": "OP"}},       # inválido: curto demais (<5s)
            {"start_time": "400.0", "end_time": "1300.0", "tags": {"title": "Intro"}},   # inválido: duração absurda (>600s)
            {"start_time": "1310.0", "end_time": "1400.0", "tags": {"title": "Ending"}},
            {"start_time": "1400.0", "end_time": "1420.0", "tags": {"title": "Next Episode"}},
        ]
    }
    completed = subprocess.CompletedProcess(
        args=["ffprobe"],
        returncode=0,
        stdout=json.dumps(fake_json).encode("utf-8"),
        stderr=b"",
    )
    with mock.patch.object(skipmod.subprocess, "run", return_value=completed) as run_mock:
        segs = skipmod.probe_chapters_ffprobe(mkv, episode_duration=1420.0, ffprobe_path="ffprobe")
        assert run_mock.call_args.args[0][:5] == ["ffprobe", "-v", "quiet", "-print_format", "json"]
        assert "-show_chapters" in run_mock.call_args.args[0]
    assert [(s["type"], s["start"], s["end"], s["source"]) for s in segs] == [
        ("recap", 0.0, 45.0, "chapters"),
        ("op", 45.0, 135.0, "chapters"),
        ("ed", 1310.0, 1400.0, "chapters"),
        ("preview", 1400.0, 1420.0, "chapters"),
    ]


def test_merge_skip_segments_chapters_override_aniskip_by_type():
    chapters = [
        {"type": "op", "start": 85.0, "end": 175.0, "source": "chapters", "title": "Opening"},
    ]
    aniskip = [
        {"type": "op", "start": 90.0, "end": 180.0, "source": "aniskip", "title": ""},
        {"type": "ed", "start": 1300.0, "end": 1390.0, "source": "aniskip", "title": ""},
        {"type": "recap", "start": 0.0, "end": 60.0, "source": "aniskip", "title": ""},
    ]
    merged = skipmod.merge_skip_segments(chapters, aniskip)
    assert [(s["type"], s["start"], s["end"], s["source"]) for s in merged] == [
        ("recap", 0.0, 60.0, "aniskip"),
        ("op", 85.0, 175.0, "chapters"),
        ("ed", 1300.0, 1390.0, "aniskip"),
    ]


def test_skip_cache_mtime_invalidation_and_aniskip_ttls(tmp_path: Path):
    db = Database(tmp_path / "hub.db")
    mkv = tmp_path / "ep02.mkv"
    mkv.write_bytes(b"v1")

    probe_calls = 0
    ani_calls = 0

    def fake_probe(path: Path, dur: float, *, ffprobe_path=None, timeout=8.0):
        nonlocal probe_calls
        probe_calls += 1
        return [{"type": "op", "start": float(10 * probe_calls), "end": float(10 * probe_calls + 90), "source": "chapters", "title": "OP"}]

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal ani_calls
        ani_calls += 1
        if "999/1" in str(req.url):
            return httpx.Response(404, json={"found": False, "results": []})
        if "888/1" in str(req.url):
            return httpx.Response(429, text="rate limited")
        return httpx.Response(
            200,
            json={
                "found": True,
                "results": [
                    {"skipType": "op", "interval": {"startTime": 50.0, "endTime": 140.0}},
                    {"skipType": "mixed-ed", "interval": {"startTime": 1300.0, "endTime": 1390.0}},
                ],
            },
        )

    svc = skipmod.SkipTimesService(
        db,
        transport=httpx.MockTransport(handler),
        ffprobe_resolver=lambda: "ffprobe",
    )

    with mock.patch.object(skipmod, "probe_chapters_ffprobe", side_effect=fake_probe):
        r1 = asyncio.run(svc.get_skip_times(file_id="f1", file_path=mkv, file_mtime=100.0, mal_id=123, episode=1, duration=1440.0))
        r2 = asyncio.run(svc.get_skip_times(file_id="f1", file_path=mkv, file_mtime=100.0, mal_id=123, episode=1, duration=1440.0))
        assert probe_calls == 1
        assert ani_calls == 1
        assert [s["source"] for s in r1["segments"]] == ["chapters", "aniskip"]
        assert r1["segments"] == r2["segments"]

        # Mudou mtime -> re-executa ffprobe, mas reaproveita cache AniSkip.
        r3 = asyncio.run(svc.get_skip_times(file_id="f1", file_path=mkv, file_mtime=200.0, mal_id=123, episode=1, duration=1440.0))
        assert probe_calls == 2
        assert ani_calls == 1
        assert r3["segments"][0]["start"] == 20.0

        # 404 vira cache negativo curto (24h).
        asyncio.run(svc.get_skip_times(file_id="f2", file_path=None, file_mtime=None, mal_id=999, episode=1, duration=1440.0))
        asyncio.run(svc.get_skip_times(file_id="f2", file_path=None, file_mtime=None, mal_id=999, episode=1, duration=1440.0))
        neg = db.skip_cache_get("aniskip:999:1")
        assert neg is not None and neg["source"] == "aniskip_miss"
        assert ani_calls == 2
        assert (neg["expires_at"] - neg["updated_at"]) <= 25 * 3600

        # 429 não envenena cache e devolve lista vazia sem erro.
        r429 = asyncio.run(svc.get_skip_times(file_id="f3", file_path=None, file_mtime=None, mal_id=888, episode=1, duration=1440.0))
        assert r429["segments"] == []
        assert db.skip_cache_get("aniskip:888:1") is None


def test_skip_endpoint_missing_ffprobe_and_cinema_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls = {"aniskip": 0}

    def ani_handler(req: httpx.Request) -> httpx.Response:
        calls["aniskip"] += 1
        return httpx.Response(
            200,
            json={"found": True, "results": [{"skipType": "op", "interval": {"startTime": 90.0, "endTime": 180.0}}]},
        )

    client, db = _make_client(
        tmp_path,
        monkeypatch,
        aniskip_transport=httpx.MockTransport(ani_handler),
        ffprobe_resolver=lambda: None,
    )
    db.media_put({"id": 1001, "idMal": 555, "status": "FINISHED", "title": {"romaji": "Test Anime"}})
    anime_path = tmp_path / "anime_ep1.mkv"
    anime_path.write_bytes(b"anime")
    anime_fid = db.file_upsert(anime_path, {"parsed_title": "Test Anime", "episode": 1, "media_id": 1001, "size": 5, "mtime": 1.0})

    cinema_path = tmp_path / "movie.mkv"
    cinema_path.write_bytes(b"movie")
    cinema_fid = db.file_upsert(cinema_path, {"parsed_title": "Some Movie", "episode": None, "media_id": None, "size": 5, "mtime": 1.0})
    db.tmdb_link_file(cinema_fid, "movie:42")

    with client:
        # Anime sem ffprobe ainda retorna segmentos do AniSkip com HTTP 200.
        r = client.get(f"/api/episodes/{anime_fid}/skip-times")
        assert r.status_code == 200
        data = r.json()
        assert data["mal_id"] == 555
        assert len(data["segments"]) == 1 and data["segments"][0]["type"] == "op"
        assert calls["aniskip"] == 1

        # Arquivo do Cinema (vinculado ao TMDB) nunca chama ffprobe nem AniSkip.
        rc = client.get(f"/api/episodes/{cinema_fid}/skip-times")
        assert rc.status_code == 200
        assert rc.json()["segments"] == []
        assert rc.json()["sources"] == []
        assert calls["aniskip"] == 1

        # Arquivo inexistente -> 404.
        assert client.get("/api/episodes/naoexiste/skip-times").status_code == 404


def test_jikan_fillers_pagination_cache_ttl_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pages_seen: list[str] = []

    def jikan_handler(req: httpx.Request) -> httpx.Response:
        pages_seen.append(str(req.url))
        if "/anime/777/" in str(req.url):
            page = req.url.params.get("page", "1")
            if page == "1":
                return httpx.Response(
                    200,
                    json={
                        "pagination": {"has_next_page": True},
                        "data": [
                            {"mal_id": 1, "filler": False, "recap": False},
                            {"mal_id": 2, "filler": True, "recap": False},
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "pagination": {"has_next_page": False},
                    "data": [
                        {"mal_id": 3, "filler": False, "recap": True},
                        {"mal_id": 4, "filler": True, "recap": True},
                    ],
                },
            )
        if "/anime/429/" in str(req.url):
            return httpx.Response(429, text="too many requests")
        return httpx.Response(404, json={"status": 404})

    client, db = _make_client(
        tmp_path,
        monkeypatch,
        jikan_transport=httpx.MockTransport(jikan_handler),
    )
    db.media_put({"id": 2001, "idMal": 777, "status": "FINISHED", "title": {"romaji": "Finished Show"}})
    db.media_put({"id": 2002, "idMal": 429, "status": "RELEASING", "title": {"romaji": "Rate Limited Show"}})

    with client:
        r1 = client.get("/api/anime/2001/episode-flags")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["flags"] == {
            "2": {"filler": True, "recap": False},
            "3": {"filler": False, "recap": True},
            "4": {"filler": True, "recap": True},
        }
        assert len(pages_seen) == 2

        # Segunda chamada usa cache SQLite (TTL 14 dias para FINISHED).
        r2 = client.get("/api/anime/2001/episode-flags")
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert len(pages_seen) == 2
        row = db.filler_cache_get(2001)
        assert row is not None
        assert (row["expires_at"] - row["updated_at"]) >= 13 * 86400

        # 429 nunca gera 500 e não grava cache vazio.
        r429 = client.get("/api/anime/2002/episode-flags")
        assert r429.status_code == 200
        assert r429.json()["flags"] == {}
        assert db.filler_cache_get(2002) is None

        # TTL curto (3 dias) para série RELEASING.
        svc = fillermod.FillerService(
            db,
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json={"pagination": {"has_next_page": False}, "data": [{"mal_id": 5, "filler": True, "recap": False}]})
            ),
            page_delay=0.0,
            retry_delay=0.0,
        )
        asyncio.run(svc.get_episode_flags(2003, mal_id=500, status="RELEASING"))
        air = db.filler_cache_get(2003)
        assert air is not None
        ttl = air["expires_at"] - air["updated_at"]
        assert 2 * 86400 <= ttl <= 4 * 86400
