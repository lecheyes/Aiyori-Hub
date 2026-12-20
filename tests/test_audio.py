"""Testes automatizados da Etapa 2: multi-áudio, ranking, fallback, escolha manual e troca no player."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

from hub import audio_rank, hls, media
from hub.providers import search as provsearch
from hub.providers.base import BaseProvider, ProviderResult
from hub.server import create_app

SHOW = {
    "id": 77001,
    "title": {"romaji": "Audio Show", "english": "Audio Show", "native": "オーディオショー"},
    "format": "TV",
    "episodes": 12,
    "seasonYear": 2025,
    "synonyms": [],
    "relations": {"edges": []},
}


def _fake_anilist(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": {"Media": SHOW, "Page": {"media": []}}})


class _FakeProvider(BaseProvider):
    driver = "fake"

    def __init__(self, pid: str, by_query: dict[str, list[ProviderResult]]):
        super().__init__({"id": pid, "name": pid})
        self.by_query = by_query
        self.seen_queries: list[str] = []

    async def search(self, query: str, episode: int | None = None) -> list[ProviderResult]:
        self.seen_queries.append(query)
        return [ProviderResult(**r.as_dict()) for r in self.by_query.get(query, [])]


def _make_rel(title: str, seeders: int = 20, *, res: str = "1080p", ep: int = 2, uri: str = "") -> dict:
    r = ProviderResult(
        title=title,
        uri=uri or f"magnet:?xt=urn:btih:{abs(hash(title)):040x}"[:60],
        seeders=seeders,
        info_hash=f"{abs(hash(title)):040x}"[:40],
        provider="fake",
        episode=ep,
        resolution=res,
        group="Grp",
    )
    provsearch.enrich(r)
    r.extra["match"] = 1.0
    return r.as_dict()


def test_classify_audio_tags_and_false_positives() -> None:
    cases = [
        ("[Grp] Audio Show - 01 Dual-Audio (1080p).mkv", "Dual", {"dual", "ja"}),
        ("[Grp] Audio Show - 01 Dual Audio [1080p].mkv", "Dual", {"dual", "ja"}),
        ("[Grp] Audio Show - 01 Multi-Audio (1080p).mkv", "Dual", {"dual", "ja"}),
        ("[Grp] Audio Show - 01 [Multi] 1080p.mkv", "Dual", {"dual", "ja"}),
        ("[Grp] Audio Show - 01 PT-BR 1080p.mkv", "PT-BR", {"pt-br"}),
        ("[Grp] Audio Show - 01 Dublado 1080p.mkv", "PT-BR", {"pt-br"}),
        ("[Grp] Audio Show - 01 Portuguese Dub 1080p.mkv", "PT-BR", {"pt-br"}),
        ("[Grp] Audio Show - 01 BR Dub 1080p.mkv", "PT-BR", {"pt-br"}),
        ("[Grp] Audio Show - 01 English Dub 1080p.mkv", "EN Dub", {"en"}),
        ("[Grp] Audio Show - 01 Eng Dub 1080p.mkv", "EN Dub", {"en"}),
        ("[Grp] Audio Show - 01 [Dub] 1080p.mkv", "EN Dub", {"en"}),
        ("[Grp] Audio Show - 01 (Dub) 1080p.mkv", "EN Dub", {"en"}),
        ("[Grp] Audio Show - 01 [ENG] 1080p.mkv", "EN Dub", {"en"}),
        ("[Grp] Audio Show - 01 JPN 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 Japanese 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 (1080p).mkv", "JP", {"ja"}),
        # Falsos positivos de legenda -> nunca podem virar dublado/dual
        ("[Grp] Audio Show - 01 EngSub 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 English Sub 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 English Subs 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 Multi-Sub 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 Multi Subs 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 PT-BR Sub 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 Legendado PT-BR 1080p.mkv", "JP", {"ja"}),
        ("[Grp] Audio Show - 01 Softsubs 1080p.mkv", "JP", {"ja"}),
    ]
    for title, expected_badge, expected_tags in cases:
        res = audio_rank.classify_audio(title)
        assert res["audio_badge"] == expected_badge, title
        assert set(res["audio_tags"]) == expected_tags, title


def test_ranking_and_pick_best_by_audio_preference() -> None:
    jp = _make_rel("[Grp] Audio Show - 02 1080p x264.mkv", seeders=80)
    dual = _make_rel("[Grp] Audio Show - 02 Dual Audio 1080p x264.mkv", seeders=20)
    en = _make_rel("[Grp] Audio Show - 02 English Dub 1080p x264.mkv", seeders=15)
    pt = _make_rel("[Grp] Audio Show - 02 Dublado PT-BR 1080p x264.mkv", seeders=10)
    pool = [jp, dual, en, pt]

    assert provsearch.pick_best(pool, 2, {"audio_preference": "any"}) is jp
    assert provsearch.pick_best(pool, 2, {"audio_preference": "ja"}) is jp
    assert provsearch.pick_best(pool, 2, {"audio_preference": "dual"}) is dual
    assert provsearch.pick_best(pool, 2, {"audio_preference": "en"}) is en
    assert provsearch.pick_best(pool, 2, {"audio_preference": "pt-br"}) is pt

    def as_objs():
        objs = []
        for d in pool:
            objs.append(ProviderResult(**d))
        return objs

    assert provsearch.rank(as_objs(), 2, {"audio_preference": "any"})[0].audio_badge == "JP"
    assert provsearch.rank(as_objs(), 2, {"audio_preference": "dual"})[0].audio_badge == "Dual"
    assert provsearch.rank(as_objs(), 2, {"audio_preference": "en"})[0].audio_badge == "EN Dub"
    assert provsearch.rank(as_objs(), 2, {"audio_preference": "pt-br"})[0].audio_badge == "PT-BR"


def test_expanded_audio_search_and_fallback() -> None:
    jp_res = ProviderResult(
        title="[Grp] Audio Show - 01 (1080p) x264.mkv",
        uri="magnet:?xt=urn:btih:" + "1" * 40,
        info_hash="1" * 40,
        seeders=40,
    )
    dual_res = ProviderResult(
        title="[Grp] Audio Show - 01 Dual Audio (1080p) x264.mkv",
        uri="magnet:?xt=urn:btih:" + "2" * 40,
        info_hash="2" * 40,
        seeders=12,
    )
    p_with_dual = _FakeProvider(
        "p1",
        {
            "Audio Show 01": [jp_res],
            "Audio Show 01 Dual Audio": [dual_res],
        },
    )
    out = asyncio.run(provsearch.aggregate([p_with_dual], SHOW, 1, {"audio_preference": "dual"}))
    assert any("Dual Audio" in q for q in p_with_dual.seen_queries)
    assert out["audio_fallback"] is False
    assert out["results"][0]["audio_badge"] == "Dual"

    # Sem dublado/dual mesmo após consulta ampliada -> retorna JP com audio_fallback=True
    p_only_jp = _FakeProvider("p2", {"Audio Show 01": [jp_res]})
    out_fb = asyncio.run(provsearch.aggregate([p_only_jp], SHOW, 1, {"audio_preference": "pt-br"}))
    assert any("Dublado" in q or "PT-BR" in q for q in p_only_jp.seen_queries)
    assert out_fb["audio_fallback"] is True
    assert len(out_fb["results"]) == 1
    assert out_fb["results"][0]["audio_badge"] == "JP"


def test_sources_manual_watch_and_config_audio_preference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("AIYORI_HUB_DATA", str(data_dir))

    jp_res = ProviderResult(
        title="[Grp] Audio Show - 02 (1080p) x264.mkv",
        uri="magnet:?xt=urn:btih:" + "a" * 40,
        info_hash="a" * 40,
        seeders=50,
    )
    en_res = ProviderResult(
        title="[Grp] Audio Show - 02 English Dub (1080p) x264.mkv",
        uri="magnet:?xt=urn:btih:" + "b" * 40,
        info_hash="b" * 40,
        seeders=10,
    )
    fake_prov = _FakeProvider("fake", {"Audio Show 02": [jp_res, en_res]})

    app = create_app(anilist_transport=httpx.MockTransport(_fake_anilist))
    with TestClient(app) as c:
        # Config: validação e persistência de audio_preference
        assert c.post("/api/config", json={"audio_preference": "klingon"}).status_code == 400
        r_cfg = c.post("/api/config", json={"audio_preference": "dual"})
        assert r_cfg.status_code == 200
        assert r_cfg.json()["audio_preference"] == "dual"
        assert c.get("/api/config").json()["audio_preference"] == "dual"

        # Sources com filtro explícito
        with mock.patch("hub.providers.registry.ProviderRegistry.enabled", return_value=[fake_prov]):
            r_src = c.get(f"/api/media/{SHOW['id']}/sources?episode=2&audio=en")
            assert r_src.status_code == 200
            body = r_src.json()
            assert body["audio_preference"] == "en"
            assert body["audio_fallback"] is False
            assert body["results"][0]["audio_badge"] == "EN Dub"
            chosen_id = body["results"][0]["release_id"]
            assert chosen_id
            assert c.get(f"/api/media/{SHOW['id']}/sources?episode=2&audio=bad").status_code == 400

            # Escolha manual por release_id
            async def fake_add(uri, title, anilist_id=None, episode=None, dest_dir=None, mode="auto"):
                return {
                    "id": "dl1234",
                    "title": title,
                    "anilist_id": anilist_id,
                    "episode_number": episode,
                    "status": "queued",
                    "progress": 0,
                    "speed_bps": 0,
                    "total_bytes": 0,
                    "source_uri": uri,
                    "file_path": "",
                    "reused": False,
                }

            with mock.patch.object(app.state.downloads, "add", side_effect=fake_add):
                r_watch = c.post(
                    f"/api/media/{SHOW['id']}/watch",
                    json={"episode": 2, "release_id": chosen_id},
                )
                assert r_watch.status_code == 200
                wd = r_watch.json()
                assert wd["action"] == "download"
                assert wd["release"]["audio_badge"] == "EN Dub"
                assert wd["audio_fallback"] is False

                # Escolha manual por magnet explícito
                r_uri = c.post(
                    f"/api/media/{SHOW['id']}/watch",
                    json={
                        "episode": 2,
                        "magnet": "magnet:?xt=urn:btih:" + "c" * 40,
                        "title": "[Grp] Audio Show - 02 PT-BR Dublado 1080p.mkv",
                    },
                )
                assert r_uri.status_code == 200
                assert r_uri.json()["release"]["audio_badge"] == "PT-BR"


def test_multi_audio_probe_prepare_hls_and_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stderr = """Input #0, matroska,webm, from 'ep.mkv':
  Duration: 00:24:00.00, start: 0.000000, bitrate: 2000 kb/s
  Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv), 1920x1080, 23.98 fps (default)
  Stream #0:1(jpn): Audio: aac (LC), 48000 Hz, stereo, fltp (default)
    Metadata:
      title           : Japanese
  Stream #0:2(eng): Audio: eac3, 48000 Hz, 5.1(side), fltp
    Metadata:
      title           : English Dub
  Stream #0:3(por): Audio: opus, 48000 Hz, stereo, fltp
    Metadata:
      title           : Português BR
"""
    pr = media.parse_probe(stderr)
    assert len(pr.audio) == 3
    assert [a.audio_index for a in pr.audio] == [0, 1, 2]
    assert [a.stream_index for a in pr.audio] == [1, 2, 3]
    assert [a.channels for a in pr.audio] == ["stereo", "5.1", "stereo"]
    assert pr.audio[0].default is True

    # Chaves de cache distintas por faixa de áudio
    fid = "0123456789abcdef0123"
    k0 = media.cache_key(fid, pr.audio[0].index, pr, "transcode")
    k1 = media.cache_key(fid, pr.audio[1].index, pr, "transcode")
    k2 = media.cache_key(fid, pr.audio[2].index, pr, "transcode")
    assert k0.endswith("-ad")
    assert k1.endswith("-a2")
    assert k2.endswith("-a3")
    assert len({k0, k1, k2}) == 3

    # PrepareJobs.build_args usa -map 0:v:0 -map 0:a:<audio_index>
    jobs = media.PrepareJobs(tmp_path / "play")
    args = jobs.build_args(Path("in.mkv"), tmp_path / "out.mp4", "transcode", 2, "libx264", False, audio_ordinal=1)
    joined = " ".join(args)
    assert "-map 0:v:0" in joined
    assert "-map 0:a:1" in joined

    # cancel_file_jobs encerra job ativo de outra faixa do mesmo arquivo
    fake_proc = mock.Mock()
    fake_proc.poll.return_value = None
    jobs.jobs[k1] = {"state": "working", "mode": "transcode", "path": str(tmp_path / f"{k1}.mp4")}
    jobs._procs[k1] = fake_proc
    cancelled = jobs.cancel_file_jobs(fid, except_key=k2)
    assert cancelled == 1
    fake_proc.kill.assert_called_once()

    # HLS gera -map 0:a:1 quando audio_ordinal=1 e encerra sessão anterior do mesmo fid
    hls_mgr = hls.HlsSessions(tmp_path / "hls")
    s1 = hls.Session("1" * 16, fid, Path("in.mkv"), 2, 120.0, "hevc", tmp_path / "hls", audio_ordinal=1)
    hls_cmd = " ".join(hls_mgr._args(s1, 0, "libx264", False))
    assert "-map 0:v:0" in hls_cmd
    assert "-map 0:a:1" in hls_cmd

    with mock.patch.object(hls_mgr, "_spawn"):
        first = hls_mgr.create(fid, Path("in.mkv"), 1, 120.0, "hevc", audio_ordinal=0)
        second = hls_mgr.create(fid, Path("in.mkv"), 3, 120.0, "hevc", audio_ordinal=2)
        assert hls_mgr.get(first.sid) is None
        assert hls_mgr.get(second.sid) is not None
        assert second.audio_ordinal == 2

    # Endpoint de persistência de áudio por file_id
    data_dir = tmp_path / "data-api"
    monkeypatch.setenv("AIYORI_HUB_DATA", str(data_dir))
    media_file = tmp_path / "ep.mkv"
    media_file.write_bytes(b"fake")
    app = create_app(anilist_transport=httpx.MockTransport(_fake_anilist))
    with TestClient(app) as c:
        up_id = app.state.db.file_upsert(media_file, {"title": "Audio Show", "episode": 1})
        with mock.patch.object(media, "probe", return_value=pr):
            r_save = c.post(f"/api/files/{up_id}/audio", json={"audio_index": 2})
            assert r_save.status_code == 200
            assert r_save.json() == {"audio": 3, "audio_index": 2}

            r_info = c.get(f"/api/files/{up_id}")
            assert r_info.status_code == 200
            info = r_info.json()
            assert info["saved_audio"] == 3
            assert [a["audio_index"] for a in info["audio"]] == [0, 1, 2]
            assert [a["stream_index"] for a in info["audio"]] == [1, 2, 3]
            assert [a["channels"] for a in info["audio"]] == ["stereo", "5.1", "stereo"]

            # Faixa inválida -> 400
            assert c.post(f"/api/files/{up_id}/audio", json={"audio_index": 9}).status_code == 400


def test_audio_map_args_rejects_negative_indices() -> None:
    with pytest.raises(ValueError):
        media.audio_map_args(audio_ordinal=-1)
    with pytest.raises(ValueError):
        media.audio_map_args(audio_index=-1)
    with pytest.raises(ValueError):
        media.audio_map_args(audio_ordinal=True)  # type: ignore[arg-type]


def test_prepare_jobs_stale_job_cannot_clobber_restarted_job(tmp_path: Path) -> None:
    jobs = media.PrepareJobs(tmp_path / "play")
    key = "0123456789abcdef0123-a2"
    old_job = {"state": "working", "mode": "transcode", "percent": 10, "speed": ""}
    new_job = {"state": "working", "mode": "transcode", "percent": 42, "speed": "2.0x"}
    jobs.jobs[key] = new_job

    jobs._update(key, old_job, percent=99, speed="9.0x")
    assert jobs.jobs[key]["percent"] == 42
    assert jobs.jobs[key]["speed"] == "2.0x"

    # job obsoleto não deve nem tentar lançar subprocesso FFmpeg
    with mock.patch.object(media.subprocess, "Popen") as popen_mock:
        with pytest.raises(RuntimeError, match="cancelado"):
            jobs._ffmpeg(key, ["-f", "null", "-"], 10.0, job=old_job)
        popen_mock.assert_not_called()
