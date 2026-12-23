"""Rotas do player: vídeo (direct/remux/transcode/HLS), legendas, pré-preparo, player externo e Discord RPC."""
from __future__ import annotations

import contextlib
import re
import secrets
from collections import OrderedDict
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import cinema_routes
from . import config as cfgmod
from . import external_player as extmod
from . import hls as hlsmod
from . import media as mediamod
from . import mediastream as msmod
from . import network as netmod
from . import platform_os
from . import subtitles as submod
from .cinema_stream import UrlSrc
from .prewarm import Prewarm
from .standalone_engine import BATCH, LANG_NAMES

SUB_ROLES = ("aux", "original")
AUX_SOURCE = {"embedded": "embedded", "sidecar": "embedded", "external": "external", "upload": "upload"}


def register(
    app: FastAPI,
    *,
    db,
    jobs,
    hls,
    mediastream=None,
    streams,
    tq,
    ext_player,
    discord_rpc,
    subs_lock,
    subs_busy,
    subs_tried: set[str],
    get_file,
    get_probe,
    sidecars,
    file_view,
    cinema_origin,
    own_engine,
    lang_code,
    focus_index,
    range_response,
    subtitle_transport,
    llm_memo,
    attach_addon_subs,
    web_dir: Path,
    max_at: float,
    window_wait: float,
) -> dict:
    """Registra rotas de reprodução/legendas/player externo/Discord e devolve helpers compartilhados."""

    def episode_queue(cur: dict) -> list[dict]:
        """Arquivos locais da mesma obra, um por episódio (o atual e o mesmo grupo têm preferência)."""
        same = db.files_siblings(cur["media_id"], cur["parsed_title"])
        same.sort(key=lambda f: (f["id"] != cur["id"], f["grp"] != cur["grp"], Path(f["path"]).name))
        picked: dict = {}
        for f in same:
            key = (f["season"] or 0, f["episode"]) if f["episode"] is not None else f["id"]
            if key not in picked and (f["id"] == cur["id"] or Path(f["path"]).is_file()):
                picked[key] = f
        rows = sorted(
            picked.values(),
            key=lambda f: (f["season"] or 0, f["episode"] if f["episode"] is not None else 1e9, Path(f["path"]).name),
        )

        def watched(f: dict) -> bool:
            pg = db.progress_get(f["id"]) or {}
            dur, pos = pg.get("duration") or 0, pg.get("position") or 0
            return dur > 0 and pos / dur >= 0.9

        return [
            {
                "id": f["id"],
                "episode": f["episode"],
                "season": f["season"],
                "name": Path(f["path"]).name,
                "current": f["id"] == cur["id"],
                "watched": watched(f),
            }
            for f in rows
        ]

    # ---- trilhas de legenda: embutida (s), arquivo ao lado (x), pronta/upload (u) --------
    async def sub_tracks(fid: str, p: Path) -> list[dict]:
        pr = await get_probe(fid, p)
        out = [
            {
                "key": f"s{t.index}",
                "label": t.title or t.lang or "",
                "lang": t.lang,
                "code": lang_code(t.lang, ""),
                "codec": t.codec,
                "text": t.text,
                "default": t.default,
                "kind": "embedded",
            }
            for t in pr.subtitles
        ]
        for i, sc in enumerate(sidecars(p)):
            parts = sc.stem.split(".")
            lang = parts[-1] if len(parts) > 1 and len(parts[-1]) <= 5 else ""
            out.append({
                "key": f"x{i}",
                "label": sc.name,
                "lang": lang,
                "code": lang_code(lang, ""),
                "codec": sc.suffix[1:].lower(),
                "text": True,
                "default": False,
                "kind": "sidecar",
            })
        for s in db.sub_list(fid):
            kind = "upload" if s["source"] == "upload" else "external"
            out.append({
                "key": f"u{s['id']}",
                "label": s["label"],
                "lang": s["lang"] or "",
                "code": s["lang"] or "",
                "codec": "srt",
                "text": True,
                "default": False,
                "kind": kind,
            })
        return out

    def auto_aux(tracks: list[dict], orig: str | None, target: str, choice: dict, prefer: bool) -> str:
        """Trilha de tradução: escolha salva → faixa no idioma alvo (se preferida) → IA."""
        keys = {t["key"]: t for t in tracks if t["text"]}
        want = choice.get("aux")
        if want in ("ai", "none") or (want in keys and want != orig):
            return want
        if prefer:
            tb = submod.base_lang(target)
            for kinds in (("embedded", "sidecar"), ("external", "upload")):
                hit = next(
                    (t for t in keys.values() if t["kind"] in kinds and t["key"] != orig and submod.base_lang(t["code"]) == tb),
                    None,
                )
                if hit:
                    return hit["key"]
        return "ai"

    def pick_tracks(
        tracks: list[dict],
        target: str,
        choice: dict,
        prefer: bool,
        streaming: bool = False,
    ) -> tuple[str | None, str]:
        """(original, tradução) sugeridos: o original é a faixa texto em outro idioma (a padrão primeiro)."""
        keys = {t["key"]: t for t in tracks if t["text"]}
        orig = choice.get("original") if choice.get("original") in keys else None
        if not orig:
            tb = submod.base_lang(target)
            pool = [t for t in keys.values() if submod.base_lang(t["code"]) != tb] or list(keys.values())
            # streaming: extrair a faixa embutida lê o arquivo inteiro, então a legenda de addon vem primeiro
            pool.sort(key=lambda t: ((t["kind"] in ("external", "upload")) != streaming, not t["default"]))
            orig = pool[0]["key"] if pool else None
        return orig, auto_aux(tracks, orig, target, choice, prefer)

    def sub_client() -> submod.SubtitleClient:
        return submod.SubtitleClient(cfgmod.load_config()["subtitles"], transport=subtitle_transport)

    def resolve_audio_param(pr: mediamod.Probe, audio: int | None, a: int | None) -> tuple[int | None, int | None]:
        """Resolve ``audio`` (stream index) ou ``a`` (índice 0-based entre faixas de áudio)."""
        if a is not None:
            if not 0 <= a < len(pr.audio):
                raise HTTPException(400, "faixa de áudio inválida")
            return pr.audio[a].index, a
        if audio is not None:
            for i, track in enumerate(pr.audio):
                if track.index == audio:
                    return track.index, i
            raise HTTPException(400, "faixa de áudio inválida")
        return None, None

    def job_key(fid: str, audio: int | None, pr: mediamod.Probe, mode: str = "") -> str:
        return mediamod.cache_key(fid, audio, pr, mode)

    def source_of(fid: str, p: Path, request: Request):
        """O que o FFmpeg lê: o arquivo, ou a URL de loopback da sessão de streaming."""
        s = streams.get(fid)
        return cinema_routes.session_src(s, request.url.port or cfgmod.load_config()["port"]) if s else p

    def start_prepare(
        fid: str,
        p: Path,
        pr: mediamod.Probe,
        audio: int | None,
        mode: str,
        *,
        audio_ordinal: int | None = None,
    ) -> dict:
        return jobs.start(
            job_key(fid, audio, pr, mode),
            p,
            mode,
            audio,
            duration=pr.duration,
            source=pr.video[0].codec if pr.video else "",
            audio_ordinal=audio_ordinal,
        )

    def mode_for(p: Path, pr: mediamod.Probe, audio: int | None, caps: str | None) -> str:
        return mediamod.play_mode(p, pr, audio, mediamod.parse_caps(caps))

    @app.get("/api/files/{fid}")
    async def file_info(fid: str):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        cfg = cfgmod.load_config()
        origin = cinema_origin(fid)
        if origin and not streams.get(fid) and fid not in subs_tried:
            subs_tried.add(fid)
            with contextlib.suppress(Exception):   # addon fora do ar não impede abrir o vídeo
                await attach_addon_subs(fid, {"mtype": origin["type"], "vid": origin["vid"]})
        view = file_view(f)
        saved = db.cinema_progress_get(origin["vid"]) if origin else None
        session = streams.get(fid)
        if session and session.info.get("anime"):
            saved = db.anime_progress_get(session.info["anime"]["anilist_id"], session.info["episode"])
        if saved:   # retoma o mesmo ponto mesmo trocando de fonte
            view.update(position=saved["position"], duration=saved["duration"])
        subs = await sub_tracks(fid, p)
        target = cfg["translation"]["target"]
        choice = db.choice_get(fid)
        original, aux = pick_tracks(subs, target, choice, cfg["subtitles"].get("prefer_embedded", True), bool(session))
        audio = [
            {
                "index": a.index,
                "stream_index": a.index,
                "audio_index": i,
                "label": a.title or a.lang or f"Áudio {i + 1}",
                "title": a.title,
                "lang": a.lang,
                "codec": a.codec,
                "channels": a.channels,
                "default": a.default,
            }
            for i, a in enumerate(pr.audio)
        ]
        saved_audio_raw = choice.get("audio")
        valid_audio_idx = {a.index for a in pr.audio}
        saved_audio = saved_audio_raw if saved_audio_raw in valid_audio_idx else None
        return {
            "file": view,
            "origin": origin,
            "duration": pr.duration,
            "subtitles": subs,
            "audio": audio,
            "saved_audio": saved_audio,
            "cinema": bool(streams.get(fid)),
            "chapters": pr.chapters,
            "queue": [] if streams.get(fid) else await run_in_threadpool(episode_queue, f),   # stats em disco lento
            "mode": mediamod.play_mode(p, pr),
            "hls_js": (web_dir / "vendor" / "hls.min.js").is_file(),
            "media": db.media_get(f["media_id"]) if f["media_id"] else None,
            "target": target,
            "original": original,
            "aux": aux,
            "subtitle_providers": sub_client().enabled(),
        }

    @app.post("/api/files/{fid}/audio")
    async def file_audio_select(fid: str, body: dict = Body(...)):
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        raw_audio = body.get("audio")
        raw_ord = body.get("audio_index") if "audio_index" in body else body.get("a")
        if raw_audio is None and raw_ord is None:
            db.choice_set(fid, audio=None)
            return {"audio": None, "audio_index": None}
        if isinstance(raw_audio, bool) or isinstance(raw_ord, bool):
            raise HTTPException(400, "faixa de áudio inválida")
        try:
            a_stream = int(raw_audio) if raw_audio is not None else None
            a_ord = int(raw_ord) if raw_ord is not None else None
        except (TypeError, ValueError) as e:
            raise HTTPException(400, "faixa de áudio inválida") from e
        stream_idx, ord_idx = resolve_audio_param(pr, a_stream, a_ord)
        db.choice_set(fid, audio=stream_idx)
        return {"audio": stream_idx, "audio_index": ord_idx}

    @app.post("/api/files/{fid}/prepare")
    async def prepare(fid: str, request: Request, audio: int | None = None, a: int | None = None, caps: str | None = None):
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_stream, audio_ord = resolve_audio_param(pr, audio, a)
        mode = mode_for(p, pr, audio_stream, caps)
        if mode == "direct":
            return {"state": "ready", "mode": "direct"}
        prewarm.claim(fid)
        st = start_prepare(fid, source_of(fid, p, request), pr, audio_stream, mode, audio_ordinal=audio_ord)
        view = mediamod.job_view(st)
        return {**view, "state": st["state"], "phase": view["state"], "mode": st["mode"]}

    # ---- HLS progressivo (transcode obrigatório): toca em ~3–5 s enquanto o resto é gerado ----
    @app.post("/api/files/{fid}/hls/start")
    async def hls_start(fid: str, request: Request, audio: int | None = None, a: int | None = None, caps: str | None = None):
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_stream, audio_ord = resolve_audio_param(pr, audio, a)
        mode = mode_for(p, pr, audio_stream, caps)
        # no streaming o remux também vai por HLS: um MP4 completo só ficaria pronto no fim do download
        if mode != "transcode" and not (streams.get(fid) and mode == "remux"):
            raise HTTPException(409, "este arquivo não precisa de HLS")
        key = job_key(fid, audio_stream, pr, mode)
        if not streams.get(fid) and jobs.available(key, p):
            prewarm.claim(fid)                         # antes do await: o pré-preparo não recria o MP4
            if not await run_in_threadpool(jobs.discard_slow_background, key, pr.duration):
                raise HTTPException(409, "MP4 já preparado ou em preparo")   # /prepare faz o join
        prewarm.claim(fid)
        try:
            s = await run_in_threadpool(
                hls.create,
                fid,
                source_of(fid, p, request),
                audio_stream,
                pr.duration,
                pr.video[0].codec if pr.video else "",
                audio_ordinal=audio_ord,
            )
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return hls.view(s)

    def hls_session(fid: str, sid: str) -> hlsmod.Session:
        s = hls.get(sid)
        if not s or s.fid != fid:
            raise HTTPException(404, "sessão HLS inexistente")
        return s

    @app.get("/api/files/{fid}/hls/{sid}/status")
    async def hls_status(fid: str, sid: str):
        return hls.view(hls_session(fid, sid))

    @app.post("/api/files/{fid}/hls/{sid}/stop")
    async def hls_stop(fid: str, sid: str):
        hls_session(fid, sid)
        await run_in_threadpool(hls.stop, sid)
        return {"ok": True}

    @app.get("/api/files/{fid}/hls/{sid}/index.m3u8")
    async def hls_playlist(fid: str, sid: str):
        s = hls_session(fid, sid)
        return Response(hls.playlist(s), media_type="application/vnd.apple.mpegurl")

    @app.get("/api/files/{fid}/hls/{sid}/{name}")
    async def hls_segment(fid: str, sid: str, name: str):
        s = hls_session(fid, sid)
        n = hlsmod.segment_index(name)
        if n is None:
            raise HTTPException(404, "segmento inválido")
        path = await run_in_threadpool(hls.segment, s, n)
        if path is None:
            raise HTTPException(404, "segmento indisponível")
        return FileResponse(path, media_type="video/mp2t")

    # ---- pré-preparo do próximo episódio (mesma chave de cache e negociação do player) ----
    async def prewarm_video(fid: str, options: dict) -> tuple | None:
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        cfg = cfgmod.load_config()
        audio = None                                   # escolha salva -> preferredAudio() do player
        saved_a = db.choice_get(fid).get("audio")
        if saved_a in {x.index for x in pr.audio}:
            audio = saved_a
        elif len(pr.audio) > 1:
            target = options.get("target") or cfg["translation"]["target"]
            source = cfg["translation"].get("source") or "auto"
            want = (target if options.get("audio_pref") == "dub" else "ja" if source == "auto" else source).split("-")[0]
            default = next((a for a in pr.audio if a.default), pr.audio[0])
            if lang_code(default.lang, "").split("-")[0] != want:
                audio = next((a.index for a in pr.audio if lang_code(a.lang, "").split("-")[0] == want), None)
        mode = mode_for(p, pr, audio, options.get("caps"))
        if mode == "direct":
            return None
        return job_key(fid, audio, pr, mode), p, mode, audio, pr.duration, pr.video[0].codec if pr.video else ""

    async def prewarm_subtitles(fid: str, options: dict) -> None:
        _f, p = get_file(fid)
        cfg = cfgmod.load_config()
        target = options.get("target") or cfg["translation"]["target"]
        tracks = await sub_tracks(fid, p)
        original, aux = pick_tracks(tracks, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
        for t in tracks:
            if t["text"] and (t["kind"] == "embedded" or t["key"] in (original, aux)):
                try:
                    await load_track(fid, p, t["key"])
                except HTTPException:
                    pass                               # faixa ruim não impede as outras
        # IA só com chave, trilha "ai" e pré-tradução automática ligada (não gasta cota à toa)
        if original and aux == "ai" and cfg["downloads"].get("pretranslate", True) and own_engine(cfg).ready:
            await build_cues(fid, original, True, target, aux)

    prewarm = app.state.prewarm = Prewarm(jobs, lambda: hls.busy() or jobs.working(), prewarm_video, prewarm_subtitles)

    @app.post("/api/player/prewarm")
    async def prewarm_start(body: dict):
        if not cfgmod.load_config()["player"].get("prewarm_next", True):
            return {"state": "disabled"}
        fid = str(body.get("file_id") or "")
        get_file(fid)
        if streams.get(fid):
            return {"state": "idle", "file_id": fid}
        target = str(body.get("target") or "")
        return await prewarm.request(
            fid,
            {
                "caps": str(body.get("caps") or "")[:100],
                "audio_pref": str(body.get("audio_pref") or ""),
                "target": target if target in LANG_NAMES else "",
            },
        )

    @app.get("/api/player/prewarm/status")
    async def prewarm_status(file_id: str = ""):
        return prewarm.view(file_id)

    @app.post("/api/player/prewarm/cancel")
    async def prewarm_cancel(file_id: str = ""):
        return {"cancelled": await prewarm.cancel(file_id)}

    @app.get("/api/files/{fid}/prepare/status")
    async def prepare_status(fid: str, audio: int | None = None, a: int | None = None, caps: str | None = None):
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_stream, _ = resolve_audio_param(pr, audio, a)
        mode = mode_for(p, pr, audio_stream, caps)
        if mode == "direct":
            return {**mediamod.job_view(None), "state": "ready", "percent": 100}
        return mediamod.job_view(jobs.status(job_key(fid, audio_stream, pr, mode)))

    @app.get("/api/files/{fid}/stream")
    async def stream(fid: str, request: Request, audio: int | None = None, a: int | None = None, caps: str | None = None):
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_stream, _ = resolve_audio_param(pr, audio, a)
        target = p
        mode = mode_for(p, pr, audio_stream, caps)
        if mode != "direct":
            key = job_key(fid, audio_stream, pr, mode)
            st = jobs.status(key)
            if not st or st["state"] != "ready":
                raise HTTPException(409, "vídeo ainda em preparo")
            jobs.touch(key)
            target = Path(st["path"])
        elif streams.get(fid):
            return await streams.raw(streams.get(fid), request.headers.get("range"))
        return range_response(target, request.headers.get("range"))

    @app.get("/api/files/{fid}/cues")
    async def cues(
        fid: str,
        track: str,
        translate: bool = True,
        target: str | None = None,
        aux: str | None = None,
        at: float | None = None,
    ):
        if at is not None and not 0 <= at <= max_at:
            raise HTTPException(400, "posição inválida")
        return await build_cues(fid, track, translate, target, aux, wait_all=at is None, at=at, foreground=True)

    @app.get("/api/files/{fid}/subtitles/{sub_id}.vtt")
    async def subtitle_vtt(fid: str, sub_id: int):
        get_file(fid)
        hit = db.sub_cues(fid, sub_id) if 0 < sub_id < 10 ** 9 else None
        if not hit:
            raise HTTPException(404, "legenda desconhecida")
        return PlainTextResponse(mediamod.cues_to_vtt(hit[1]), media_type="text/vtt; charset=utf-8")

    async def load_track(fid: str, p: Path, track: str) -> tuple[list[dict], str]:
        """(cues, idioma) de uma trilha; embutidas/ao lado ficam no cache `cues` com target "orig"."""
        if not re.fullmatch(r"[sx]\d{1,3}|u\d{1,9}", track or ""):
            raise HTTPException(400, "faixa inválida")
        if track[0] == "u":
            hit = db.sub_cues(fid, int(track[1:]))
            if not hit:
                raise HTTPException(404, "legenda não encontrada")
            return hit[1], hit[0]["lang"] or "en"
        orig = db.cues_get(fid, track, "orig")
        src_lang = "en"
        out_dir = cfgmod.cache_dir() / "subs" / fid
        held = False
        try:
            if track[0] == "s":
                pr = await get_probe(fid, p)
                t = next((t for t in pr.subtitles if t.index == int(track[1:])), None)
                if not t:
                    raise HTTPException(404, "faixa não encontrada")
                if not t.text:
                    raise HTTPException(422, "faixa de legenda em imagem (PGS/VobSub) não suportada")
                src_lang = lang_code(t.lang)
                if orig is None:
                    with subs_lock:
                        subs_busy[fid] = subs_busy.get(fid, 0) + 1
                    held = True
                    try:
                        s = streams.get(fid)
                        src, limit = (UrlSrc(s.raw_url, s.suffix), 900) if s else (p, 120)
                        sub = await run_in_threadpool(mediamod.extract_subtitle, src, t.index, out_dir, t.codec, limit)
                    except (RuntimeError, OSError) as e:
                        raise HTTPException(500, str(e)) from e
            else:
                side = sidecars(p)
                i = int(track[1:])
                if i >= len(side):
                    raise HTTPException(404, "legenda externa não encontrada")
                sub = side[i]
                parts = sub.stem.split(".")
                src_lang = lang_code(parts[-1] if len(parts) > 1 else "", "en")
            if orig is None:
                try:
                    orig = await run_in_threadpool(mediamod.load_cues, sub)
                except Exception as e:  # noqa: BLE001 — legenda ilegível
                    raise HTTPException(422, f"legenda ilegível: {e}") from e
                db.cues_put(fid, track, "orig", orig)
            return orig, src_lang
        finally:
            if held:
                with subs_lock:
                    rem = subs_busy.get(fid, 1) - 1
                    if rem <= 0:
                        subs_busy.pop(fid, None)
                    else:
                        subs_busy[fid] = rem

    async def build_cues(
        fid: str,
        track: str,
        translate: bool = True,
        target: str | None = None,
        aux: str | None = None,
        fresh: bool = False,
        *,
        wait_all: bool = True,
        focus: int = 0,
        foreground: bool = False,
        at: float | None = None,
    ) -> dict:
        """Original + tradução em 3 níveis: faixa no idioma alvo (embutida/ao lado) → pronta/upload → IA."""
        f, p = get_file(fid)
        cfg = cfgmod.load_config()
        target = target or cfg["translation"]["target"]
        orig, src_lang = await load_track(fid, p, track)
        result = {
            "cues": orig,
            "source": src_lang,
            "target": target,
            "translated": False,
            "warning": None,
            "track": track,
            "aux_track": None,
            "aux_source": None,
            "aux_label": "",
            "aux_lang": "",
            "aux_cues": None,
        }
        if not translate or not orig or submod.base_lang(src_lang) == submod.base_lang(target):
            return result
        tracks = await sub_tracks(fid, p)
        if aux is None:
            aux = auto_aux(tracks, track, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
        meta = next((t for t in tracks if t["key"] == aux and t["text"] and aux != track), None)
        if meta:
            try:
                aux_cues, aux_lang = await load_track(fid, p, aux)
            except HTTPException as e:
                result["warning"] = f"trilha de tradução indisponível ({e.detail}); usando a IA"
            else:
                result.update(
                    aux_track=aux,
                    aux_source=AUX_SOURCE[meta["kind"]],
                    aux_label=meta["label"],
                    aux_lang=meta["code"] or aux_lang,
                    aux_cues=aux_cues,
                    translated=True,
                )
                return result
        if aux == "none":
            result["aux_track"] = "none"
            return result
        result.update(aux_track="ai", aux_source="ai", aux_label="IA")
        tr = None if fresh else db.cues_get(fid, track, target)
        if tr is not None:
            total = -(-sum(1 for c in orig if c["text"].strip()) // BATCH)
            result.update(progress={"done": total, "total": total}, partial=False)
        else:
            texts = [c["text"] for c in orig]
            if at is not None:
                focus = focus_index(orig, at)
            job = tq.ensure(
                (fid, track, target),
                texts,
                src_lang,
                target,
                own_engine(cfg),
                db.glossary_pairs(f["media_id"]),
                focus=focus,
                foreground=foreground,
            )
            snap = await (tq.wait_done(job) if wait_all else tq.wait_index(job, focus, window_wait if at is not None else 0))
            tr = snap["tr"]
            result.update(progress={"done": snap["done"], "total": snap["total"]}, partial=snap["state"] == "running")
            if snap["state"] == "error":
                result["warning"] = snap["error"]
                return result
            if snap["missing"] and snap["state"] != "running":
                result["warning"] = f"{snap['missing']} fala(s) ficaram sem tradução; reabra a legenda para tentar de novo."
        result["cues"] = [{**c, "tr": tr[i] if i < len(tr) else ""} for i, c in enumerate(orig)]
        result["translated"] = True
        return result

    # ---- legendas: escolha de trilhas, busca pronta, upload e retradução ----------------
    def sub_role(body: dict) -> str:
        role = str(body.get("role") or "aux")
        if role not in SUB_ROLES:
            raise HTTPException(400, "role inválido (aux ou original)")
        return role

    def sub_lang(raw, default: str) -> str:
        lang = str(raw or default)
        if lang not in LANG_NAMES:
            raise HTTPException(400, "idioma não suportado")
        return lang

    def store_sub(fid: str, name: str, text: str, lang: str, source: str, role: str) -> dict:
        try:
            cues_data = mediamod.cues_from_text(text)
        except Exception as e:  # noqa: BLE001 — legenda ilegível
            raise HTTPException(422, f"legenda ilegível: {str(e)[:200]}") from e
        if not cues_data:
            raise HTTPException(422, "a legenda não tem falas")
        label = (Path(name).stem or "legenda")[:80]
        key = f"u{db.sub_add(fid, lang, source, label, cues_data)}"
        db.choice_set(fid, **{role: key})
        return {"track": key, "role": role, "count": len(cues_data), "label": label, "lang": lang, "source": source}

    @app.post("/api/files/{fid}/subtitles/select")
    async def subs_select(fid: str, body: dict = Body(...)):
        _f, p = get_file(fid)
        keys = {t["key"] for t in await sub_tracks(fid, p) if t["text"]}
        patch = {}
        if "original" in body:
            if body["original"] not in keys:
                raise HTTPException(400, "faixa original inválida")
            patch["original"] = body["original"]
        if "aux" in body:
            if body["aux"] not in keys | {"ai", "none"}:
                raise HTTPException(400, "trilha de tradução inválida")
            patch["aux"] = body["aux"]
        return db.choice_set(fid, **patch)

    sub_results: OrderedDict[str, tuple[str, submod.SubResult]] = OrderedDict()

    @app.get("/api/files/{fid}/subtitles/search")
    async def subs_search(fid: str, lang: str | None = None, q: str | None = None):
        f, p = get_file(fid)
        lang = sub_lang(lang, cfgmod.load_config()["translation"]["target"])
        m = db.media_get(f["media_id"]) if f["media_id"] else None
        t = (m or {}).get("title") or {}
        title = (q or "").strip()[:200] or t.get("romaji") or t.get("english") or f["parsed_title"] or p.stem
        client = sub_client()
        info = {"title": title, "episode": f["episode"], "lang": lang}
        if not client.enabled(lang):
            return {
                "results": [],
                "errors": [],
                "providers": [],
                "query": info,
                "hint": "Cadastre uma chave gratuita (SubDL, OpenSubtitles ou Jimaku) em Configurações → Legendas prontas.",
            }
        mh = await run_in_threadpool(submod.moviehash, p)
        query = submod.SubQuery(
            title, lang, f["episode"], f["season"], f["media_id"], mh, p.name, f["grp"] or "", f["resolution"] or ""
        )
        results, errors = await client.search(query)
        out = []
        for r in results[:40]:
            token = secrets.token_hex(8)
            sub_results[token] = (fid, r)
            out.append(r.public(token))
        while len(sub_results) > 500:
            sub_results.popitem(last=False)
        return {"results": out, "errors": errors, "providers": client.enabled(lang), "query": info}

    @app.post("/api/files/{fid}/subtitles/apply")
    async def subs_apply(fid: str, body: dict = Body(...)):
        f, _p = get_file(fid)
        role = sub_role(body)
        hit = sub_results.get(str(body.get("token") or ""))
        if not hit or hit[0] != fid:
            raise HTTPException(404, "resultado de busca expirado; busque de novo")
        r = hit[1]
        try:
            name, text = await sub_client().download(r, f["episode"])
        except submod.SubtitleError as e:
            raise HTTPException(502, f"{submod.PROVIDERS[r.provider]['label']}: {e}") from e
        return store_sub(fid, name, text, lang_code(r.lang, r.lang), "external", role)

    @app.post("/api/files/{fid}/subtitles/upload")
    async def subs_upload(fid: str, body: dict = Body(...)):
        get_file(fid)
        role = sub_role(body)
        content, name = body.get("content"), str(body.get("name") or "legenda.srt")[:200]
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(400, "arquivo de legenda vazio")
        if len(content.encode("utf-8")) > submod.MAX_SUB_BYTES:
            raise HTTPException(413, "legenda grande demais (máx. 5 MB)")
        if Path(name).suffix.lower() not in submod.SUB_EXT:
            raise HTTPException(400, "envie um arquivo .srt, .ass, .ssa ou .vtt")
        lang = sub_lang(body.get("lang"), cfgmod.load_config()["translation"]["target"] if role == "aux" else "en")
        return store_sub(fid, Path(name.replace("\\", "/")).name, content, lang, "upload", role)

    @app.post("/api/files/{fid}/subtitles/retranslate")
    async def subs_retranslate(fid: str, body: dict = Body(...)):
        """Nova tradução por IA (com o glossário atual); só sobrescreve o cache se vier completa."""
        get_file(fid)
        track = str(body.get("track") or "")
        raw_target = str(body.get("target") or "").strip()
        target = (
            raw_target
            if raw_target and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,4})?", raw_target)
            else cfgmod.load_config()["translation"]["target"]
        )
        raw_at = body.get("at")
        at: float | None = None
        if raw_at is not None:
            try:
                at = float(raw_at)
            except (TypeError, ValueError) as e:
                raise HTTPException(400, "posição inválida") from e
            if not 0 <= at <= max_at:
                raise HTTPException(400, "posição inválida")
        tq.cancel((fid, track, target))
        llm_memo.clear()
        db.choice_set(fid, aux="ai")
        return await build_cues(fid, track, True, target, aux="ai", fresh=True, wait_all=at is None, at=at, foreground=True)

    # ---- Player Externo (MPV / VLC / MPC-HC / Custom) -------------------------
    @app.get("/api/player/external/detect")
    async def external_detect():
        return {"players": await run_in_threadpool(extmod.detect_players)}

    @app.get("/api/player/external/status")
    async def external_status():
        return ext_player.status()

    @app.post("/api/player/external/launch/{fid}")
    async def external_launch(fid: str, body: dict = Body(default={})):
        if platform_os.is_headless():
            raise HTTPException(400, "Player externo indisponível em modo headless.")
        f, p = get_file(fid)
        cfg = cfgmod.load_config()
        kind = str(body.get("player") or cfg.get("external_player") or "mpv")
        custom_path = str(body.get("path") if "path" in body else (cfg.get("external_player_path") or ""))
        extra_args = str(body.get("args") if "args" in body else (cfg.get("external_player_args") or ""))
        sub_files: list[Path] = []
        try:
            subs = await sub_tracks(fid, p)
            target = cfg["translation"]["target"]
            orig, _ = pick_tracks(subs, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
            if orig:
                built = await build_cues(fid, orig, translate=True, target=target)
                sub_files = extmod.export_cues_to_srt(built.get("cues") or [], cfgmod.cache_dir() / "ext_subs", fid)
        except Exception:
            sub_files = []
        prog = db.progress_get(fid) or {}
        pos, dur = float(prog.get("position") or 0), float(prog.get("duration") or 0)
        start_sec = pos if (pos > 5 and (not dur or pos / dur < 0.92)) else 0.0
        origin = cinema_origin(fid)
        media_row = db.media_get(f["media_id"]) if f.get("media_id") else None
        if origin:
            ext_media = {
                "kind": "series" if origin.get("type") == "series" else "movie",
                "is_cinema": True,
                "title": origin.get("title") or f.get("parsed_title") or Path(f["path"]).stem,
                "year": origin.get("year"),
                "season": origin.get("season"),
                "episode": origin.get("episode"),
                "poster_url": origin.get("poster") or "",
                "duration": dur,
            }
        else:
            mtitle = (
                (media_row or {}).get("title_romaji")
                or (media_row or {}).get("title_english")
                or f.get("parsed_title")
                or Path(f["path"]).stem
            )
            ext_media = {
                "kind": "anime",
                "is_cinema": False,
                "title": mtitle,
                "episode": f.get("episode"),
                "poster_url": (media_row or {}).get("cover") or "",
                "duration": dur,
            }
        try:
            st = ext_player.launch(
                f,
                kind,
                custom_path=custom_path,
                extra_args=extra_args,
                start_sec=start_sec,
                sub_files=sub_files,
                media_info=ext_media,
            )
            return {"ok": True, **st}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except FileNotFoundError as e:
            raise HTTPException(404, str(e)) from e
        except OSError as e:
            raise HTTPException(500, f"Falha ao iniciar player externo: {e}") from e

    # ---- Discord Rich Presence (Local IPC) ------------------------------------
    @app.get("/api/discord/status")
    async def discord_status(request: Request):
        if netmod.is_local_client(request.client.host if request.client else ""):
            return await run_in_threadpool(discord_rpc.probe_connection)
        return discord_rpc.status()

    @app.post("/api/discord/presence")
    async def discord_presence(request: Request, body: dict = Body(default={})):
        if not netmod.is_local_client(request.client.host if request.client else ""):
            return {"ok": True, "ignored": "lan"}
        cfg = cfgmod.load_config()
        rpc = cfg.get("discord_rpc") or {}
        if not rpc.get("enabled"):
            return {"ok": True, "ignored": "disabled"}
        is_cinema = bool(body.get("is_cinema")) or str(body.get("kind") or "").lower() in ("movie", "series")
        if is_cinema and not rpc.get("show_cinema", True):
            return {"ok": True, "ignored": "cinema_disabled"}
        payload = {
            "kind": str(
                body.get("kind")
                or ("series" if is_cinema and body.get("season") is not None else ("movie" if is_cinema else "anime"))
            ),
            "is_cinema": is_cinema,
            "title": str(body.get("title") or "").strip(),
            "year": body.get("year"),
            "season": body.get("season"),
            "episode": body.get("episode"),
            "episode_title": str(body.get("episode_title") or "").strip(),
            "poster_url": str(body.get("poster_url") or "").strip(),
            "position": body.get("position") or 0,
            "duration": body.get("duration") or 0,
            "paused": bool(body.get("paused")),
        }
        ev = str(body.get("event") or ("pause" if payload["paused"] else "play")).strip().lower()
        sent = discord_rpc.update(payload, event=ev)
        return {"ok": True, "sent": sent}

    @app.post("/api/discord/clear")
    async def discord_clear(request: Request):
        if not netmod.is_local_client(request.client.host if request.client else ""):
            return {"ok": True, "ignored": "lan"}
        discord_rpc.clear()
        return {"ok": True}

    # ---- Mediastream sob demanda (FFmpeg/HLS/fMP4 + legendas separadas) ----
    if mediastream is not None:
        @app.get("/api/episodes/{episode_id}/stream-info")
        async def episode_stream_info(episode_id: str, audio_index: int | None = None):
            _f, p = get_file(episode_id)
            return await run_in_threadpool(mediastream.stream_info, p, audio_index)

        @app.get("/api/episodes/{episode_id}/embedded-sub/{stream_index}")
        async def episode_embedded_sub(episode_id: str, stream_index: int, format: str = "ass"):  # noqa: A002
            fmt = str(format or "ass").strip().lower()
            if fmt not in msmod.VALID_SUB_FORMATS:
                raise HTTPException(400, "formato de legenda inválido (ass, vtt ou json)")
            if stream_index < 0:
                raise HTTPException(400, "índice de legenda inválido")
            _f, p = get_file(episode_id)
            info = await run_in_threadpool(mediastream.stream_info, p)
            if not info.get("available"):
                raise HTTPException(503, "ffmpeg/ffprobe indisponível")
            track = next((t for t in info.get("subtitle_tracks") or [] if t.get("index") == stream_index), None)
            if not track:
                raise HTTPException(404, "faixa de legenda não encontrada")
            if not track.get("text"):
                raise HTTPException(422, "faixa de legenda em imagem não suportada")
            ff = mediastream.ffmpeg_resolver()
            if not ff:
                raise HTTPException(503, "ffmpeg indisponível")
            try:
                sub_path, _out_fmt = await run_in_threadpool(
                    msmod.extract_embedded_subtitle,
                    p,
                    episode_id,
                    stream_index,
                    str(track.get("codec") or ""),
                    "vtt" if fmt == "vtt" else "ass",
                    mediastream.root,
                    ff,
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            except (RuntimeError, OSError) as exc:
                raise HTTPException(500, str(exc)) from exc
            raw_text = await run_in_threadpool(sub_path.read_text, "utf-8", "replace")
            if fmt == "vtt":
                return PlainTextResponse(raw_text, media_type="text/vtt; charset=utf-8")
            if fmt == "json":
                try:
                    cues_list = await run_in_threadpool(msmod.parse_ass_cues, raw_text)
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(422, f"legenda ilegível: {exc}") from exc
                return JSONResponse({"stream_index": stream_index, "codec": track.get("codec") or "", "cues": cues_list})
            return PlainTextResponse(raw_text, media_type="text/plain; charset=utf-8")

        @app.get("/api/mediastream/status")
        async def mediastream_status():
            cfg = cfgmod.load_config()
            ff_ok = bool(mediastream.ffmpeg_resolver())
            fp_ok = bool(mediastream.ffprobe_resolver())
            pref = str(cfg.get("video_encoder") or "auto")
            detected = mediamod.CPU_ENCODER
            if ff_ok:
                detected = await run_in_threadpool(mediamod.detect_encoder, "auto")
            active = mediamod.CPU_ENCODER if pref == "cpu" else detected
            with mediastream._lock:
                active_sessions = len(mediastream.sessions)
            cache_bytes = await run_in_threadpool(msmod.dir_bytes, mediastream.root)
            return {
                "ffmpeg_available": ff_ok,
                "ffprobe_available": fp_ok,
                "encoder_detected": mediamod.ENCODER_LABELS.get(detected, detected),
                "encoder_active": mediamod.ENCODER_LABELS.get(active, active),
                "encoder_preference": pref,
                "lan_default_quality": str(cfg.get("mediastream_lan_quality") or "720p"),
                "active_sessions": active_sessions,
                "cache_bytes": cache_bytes,
            }

        @app.post("/api/mediastream/cleanup")
        async def mediastream_cleanup():
            return await run_in_threadpool(mediastream.cleanup)

        @app.post("/api/mediastream/start")
        async def mediastream_start(body: dict = Body(...)):
            if not isinstance(body, dict):
                raise HTTPException(400, "payload inválido")
            episode_id = str(body.get("episode_id") or "").strip()
            if not episode_id:
                raise HTTPException(400, "episode_id obrigatório")
            _f, p = get_file(episode_id)
            quality = str(body.get("quality") or "source").strip().lower()
            if quality not in msmod.QUALITIES:
                raise HTTPException(400, "qualidade inválida (source, 1080p, 720p ou 480p)")
            req_mode = str(body.get("mode") or "auto").strip().lower()
            if req_mode not in msmod.VALID_MODES:
                raise HTTPException(400, "modo inválido (auto, remux ou transcode)")
            raw_start = body.get("start_seconds")
            if raw_start is None:
                start_seconds = 0.0
            elif isinstance(raw_start, bool):
                raise HTTPException(400, "start_seconds inválido")
            else:
                try:
                    start_seconds = float(raw_start)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(400, "start_seconds inválido") from exc
                if start_seconds < 0:
                    raise HTTPException(400, "start_seconds inválido")
            raw_audio = body.get("audio_index")
            audio_index: int | None = None
            if raw_audio is not None:
                if isinstance(raw_audio, bool):
                    raise HTTPException(400, "audio_index inválido")
                try:
                    audio_index = int(raw_audio)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(400, "audio_index inválido") from exc
                if audio_index < 0:
                    raise HTTPException(400, "audio_index inválido")

            info = await run_in_threadpool(mediastream.stream_info, p, audio_index)
            if not info.get("ffmpeg_available"):
                raise HTTPException(503, "ffmpeg indisponível")
            audio_tracks = info.get("audio_tracks") or []
            if audio_index is not None and audio_tracks and not any(a["index"] == audio_index for a in audio_tracks):
                raise HTTPException(400, "faixa de áudio inválida")
            a_default = next((a for a in audio_tracks if a.get("default")), audio_tracks[0] if audio_tracks else None)
            audio_selected = bool(audio_index is not None and a_default and audio_index != a_default["index"])
            try:
                sess = await run_in_threadpool(
                    lambda: mediastream.start_session(
                        episode_id,
                        p,
                        audio_index=audio_index,
                        start_seconds=start_seconds,
                        quality=quality,
                        mode=req_mode,
                        duration=float(info.get("duration") or 0.0),
                        video_codec=str(info.get("video_codec") or ""),
                        pix_fmt=str(info.get("pix_fmt") or ""),
                        audio_codec=str(info.get("audio_codec") or ""),
                        audio_selected=audio_selected,
                    )
                )
            except RuntimeError as exc:
                raise HTTPException(503, str(exc)) from exc
            return {
                "session_id": sess.sid,
                "playlist_url": f"/api/mediastream/{sess.sid}/index.m3u8",
                "stream_url": f"/api/mediastream/{sess.sid}/stream.mp4",
                "mode": sess.mode,
                "decision": sess.decision,
                "audio_index": sess.audio_index,
                "start_offset": sess.start_seconds,
                "duration": sess.duration,
                "quality": sess.quality,
                "encoder": sess.encoder,
            }

        @app.get("/api/mediastream/{session_id}/index.m3u8")
        async def mediastream_playlist(session_id: str):
            sess = mediastream.get_session(session_id)
            if not sess:
                raise HTTPException(404, "sessão inexistente")
            playlist = await run_in_threadpool(mediastream.get_playlist, sess)
            return Response(
                playlist,
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store"},
            )

        @app.get("/api/mediastream/{session_id}/stream.mp4")
        async def mediastream_fmp4(session_id: str):
            sess = mediastream.get_session(session_id)
            if not sess:
                raise HTTPException(404, "sessão inexistente")
            try:
                gen = await run_in_threadpool(mediastream.open_fmp4_stream, sess)
            except RuntimeError as exc:
                raise HTTPException(503, str(exc)) from exc
            return StreamingResponse(
                gen,
                media_type="video/mp4",
                headers={"Cache-Control": "no-store"},
            )

        @app.post("/api/mediastream/{session_id}/stop")
        async def mediastream_stop(session_id: str):
            if not msmod.SID_RE.fullmatch(session_id or ""):
                raise HTTPException(404, "sessão inexistente")
            await run_in_threadpool(mediastream.stop_session, session_id)
            return {"ok": True}

        @app.get("/api/mediastream/{session_id}/{segment}")
        async def mediastream_segment(session_id: str, segment: str):
            sess = mediastream.get_session(session_id)
            if not sess:
                raise HTTPException(404, "sessão inexistente")
            if msmod.validate_segment_name(segment) is None:
                raise HTTPException(404, "segmento inválido")
            seg_path = await run_in_threadpool(mediastream.get_segment, sess, segment)
            if seg_path is None:
                raise HTTPException(404, "segmento indisponível")
            return FileResponse(
                seg_path,
                media_type="video/mp2t",
                headers={"Cache-Control": "private, max-age=60"},
            )

    return {
        "file_info": file_info,
        "sub_tracks": sub_tracks,
        "auto_aux": auto_aux,
        "pick_tracks": pick_tracks,
        "load_track": load_track,
        "build_cues": build_cues,
        "prewarm": prewarm,
        "start_prepare": start_prepare,
        "job_key": job_key,
    }
