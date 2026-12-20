"""Rotas `/api/offline/*`: exportação MP4/MKV com legendas duplas, lote sequencial e PWA offline."""
from __future__ import annotations

import asyncio
import re
import threading
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import config as cfgmod
from . import media as mediamod
from . import offline as offmod
from . import subtitles as submod

OFFLINE_ERRORS = {
    "no_subs": "Este episódio não tem legenda em texto para exportar.",
    "no_ai": (
        "Nenhuma chave de IA configurada para traduzir automaticamente. "
        "Configure um provedor em Configurações → Tradução/IA ou desmarque "
        "'Traduzir automaticamente' para baixar só com a legenda original."
    ),
}


def register(
    app: FastAPI,
    *,
    db,
    offline: offmod.OfflineJobs,
    tq,
    get_file,
    get_probe,
    sub_tracks,
    pick_tracks,
    load_track,
    build_cues,
    own_engine,
    file_info,
    range_response,
) -> None:
    """Registra as rotas `/api/offline/*` mantendo 100% de compatibilidade com contratos existentes."""

    def offline_saved_audio_ord(fid: str, pr: mediamod.Probe) -> int | None:
        if not pr.audio:
            return None
        saved_stream = db.choice_get(fid).get("audio")
        if saved_stream is None:
            return None
        return next((i for i, a in enumerate(pr.audio) if a.index == saved_stream), None)

    def offline_resolve_audio(fid: str, pr: mediamod.Probe, raw_audio=None) -> int | None:
        if raw_audio is not None and raw_audio != "":
            if isinstance(raw_audio, bool):
                raise HTTPException(400, "faixa de áudio inválida")
            try:
                idx = int(raw_audio)
            except (TypeError, ValueError) as e:
                raise HTTPException(400, "faixa de áudio inválida") from e
            if not 0 <= idx < len(pr.audio):
                raise HTTPException(400, "faixa de áudio inválida")
            return idx
        return offline_saved_audio_ord(fid, pr)

    def offline_default_lang_pair(cfg: dict, auto_translate: bool = True) -> str:
        if not auto_translate:
            return "orig-none"
        src = str(cfg["translation"].get("source") or "auto")
        tgt = str(cfg["translation"].get("target") or "pt-BR")
        return offmod.sanitize_lang_pair(f"{src}-{tgt}")

    async def offline_cues(
        fid: str,
        p: Path,
        job: dict | None = None,
        *,
        auto_translate: bool = True,
        cancel: threading.Event | None = None,
    ) -> dict:
        """Original + tradução 100% prontas (bypass imediato se já em cache; dispara fila se necessário)."""
        cfg = cfgmod.load_config()
        tracks = await sub_tracks(fid, p)
        target = cfg["translation"]["target"]
        choice = db.choice_get(fid)
        original, aux = pick_tracks(tracks, target, choice, cfg["subtitles"].get("prefer_embedded", True))
        if not original:
            raise offmod.OfflineError(OFFLINE_ERRORS["no_subs"])
        if not auto_translate:
            return await build_cues(fid, original, translate=False, wait_all=False)
        if aux != "ai":
            data = await build_cues(fid, original, wait_all=False, focus=0)
            if job is not None and data.get("warning"):
                job["warning"] = data["warning"]
            return data
        if db.cues_get(fid, original, target) is not None:
            data = await build_cues(fid, original, wait_all=False, focus=0)
            if job is not None and data.get("warning"):
                job["warning"] = data["warning"]
            return data
        _orig, src_lang = await load_track(fid, p, original)
        if submod.base_lang(src_lang) == submod.base_lang(target):
            return await build_cues(fid, original, wait_all=False, focus=0)
        if not own_engine(cfg).ready:
            raise offmod.OfflineError(OFFLINE_ERRORS["no_ai"])
        if job is not None:
            job["state"] = "translating"
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    tq.cancel((fid, original, target))
                    raise asyncio.CancelledError()
                data = await build_cues(fid, original, wait_all=False, focus=0)
                prog = data.get("progress") or {}
                if job is not None and prog.get("total"):
                    job.update(
                        done=prog["done"],
                        total=prog["total"],
                        percent=round(prog["done"] / max(1, prog["total"]) * 100, 1),
                    )
                if not data.get("partial"):
                    break
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            tq.cancel((fid, original, target))
            raise
        if data.get("aux_source") == "ai" and not data.get("translated"):
            raise offmod.OfflineError(data.get("warning") or "a tradução por IA falhou")
        if job is not None and data.get("warning"):
            job["warning"] = data["warning"]
        return data

    def offline_look(body: dict) -> dict:
        pl = cfgmod.load_config()["player"]

        def num(key: str, default: float, lo: float, hi: float) -> float:
            try:
                return min(hi, max(lo, float(body.get(key, default))))
            except (TypeError, ValueError):
                return default

        return {
            "invert": bool(body.get("invert", pl.get("invert", True))),
            "size_pct": num("size", 4.0, 2.0, 10.0),
            "sub_gap": num("gap", pl.get("sub_gap", 8), -8, 40),
            "bottom_pct": num("bottom", 6.0, 0.0, 30.0),
        }

    def offline_check(fid: str, kind: str, *, audio_ordinal: int | None = None, lang_pair: str = "") -> Path:
        try:
            return offline.path(fid, kind, audio_ordinal=audio_ordinal, lang_pair=lang_pair)
        except offmod.OfflineError:
            raise HTTPException(404, "arquivo ou formato inválido")

    def offline_kind(raw: str | None) -> str:
        try:
            return offmod.normalize_kind(raw)
        except offmod.OfflineError:
            raise HTTPException(404, "arquivo ou formato inválido")

    async def offline_execute(
        fid: str,
        kind: str,
        *,
        audio_ordinal: int | None,
        lang_pair: str,
        look: dict,
        auto_translate: bool,
        job: dict,
        cancel: threading.Event,
    ) -> None:
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        data = await offline_cues(fid, p, job, auto_translate=auto_translate, cancel=cancel)
        ass = orig_srt = tr_srt = orig_lang = tr_lang = ""
        if kind != "video":
            title = f"{f['parsed_title'] or ''} {f['episode'] or ''}".strip()
            tr_cues = offmod.translation_cues(data)
            ass = offmod.build_dual_ass(data["cues"], tr_cues, title=title, **look)
            if kind == "mkv":
                orig_srt = offmod.build_srt(data["cues"])
                tr_srt = offmod.build_srt(tr_cues)
                orig_lang = str(data.get("source") or "")
                tr_lang = str(data.get("aux_lang") or data.get("target") or "")
        out = offline.path(fid, kind, audio_ordinal=audio_ordinal, lang_pair=lang_pair)
        sig = await run_in_threadpool(
            offmod.signature,
            p,
            kind,
            ass,
            audio_ordinal=audio_ordinal,
            lang_pair=lang_pair,
            auto_translate=auto_translate,
        )
        if offline.is_current(out, sig):
            job["size"] = out.stat().st_size if out.is_file() else 0
            return
        job.update(state="rendering", percent=0, speed="")
        async with offline.render_lock:
            pref = cfgmod.load_config()["video_encoder"]
            await run_in_threadpool(
                offmod.render,
                kind,
                p,
                pr,
                out,
                ass,
                pref,
                job,
                cancel,
                audio_ordinal=audio_ordinal,
                orig_srt=orig_srt,
                tr_srt=tr_srt,
                orig_lang=orig_lang,
                tr_lang=tr_lang,
            )
        offline.mark(out, sig)
        if out.is_file():
            job["size"] = out.stat().st_size

    @app.post("/api/offline/estimate")
    async def offline_estimate(body: dict = Body(default={})):
        raw_ids = body.get("file_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 100:
            raise HTTPException(400, "lista de episódios inválida (1–100)")
        raw_kind = body.get("kind") if "kind" in body else body.get("mode")
        kind = offline_kind(str(raw_kind or "mp4"))
        items = []
        total = 0
        seen: set[str] = set()
        for raw_fid in raw_ids:
            fid = str(raw_fid or "")
            if fid in seen:
                continue
            seen.add(fid)
            f, p = get_file(fid)
            pr = await get_probe(fid, p)
            est = await run_in_threadpool(offmod.estimate_bytes, p, pr, kind)
            total += est
            audio = [
                {
                    "audio_index": i,
                    "stream_index": a.index,
                    "label": a.title or a.lang or f"Áudio {i + 1}",
                    "lang": a.lang,
                    "codec": a.codec,
                    "channels": a.channels,
                    "default": a.default,
                }
                for i, a in enumerate(pr.audio)
            ]
            items.append({
                "file_id": fid,
                "episode": f["episode"],
                "name": Path(f["path"]).name,
                "bytes": est,
                "duration": pr.duration,
                "audio": audio,
                "saved_audio": offline_saved_audio_ord(fid, pr),
            })
        return {"kind": kind, "total_bytes": total, "items": items}

    @app.post("/api/offline/batch")
    async def offline_batch_start(body: dict = Body(default={})):
        raw_ids = body.get("file_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 50:
            raise HTTPException(400, "lista de episódios inválida (1–50)")
        raw_kind = body.get("kind") if "kind" in body else body.get("mode")
        kind = offline_kind(str(raw_kind or ""))
        auto_translate = bool(body.get("auto_translate", True))
        look = offline_look(body)
        cfg = cfgmod.load_config()
        lang_pair = str(body.get("lang_pair") or offline_default_lang_pair(cfg, auto_translate))
        lang_pair = offmod.sanitize_lang_pair(lang_pair)
        raw_audio = body.get("audio") if "audio" in body else body.get("audio_index")

        seen: set[str] = set()
        items: list[dict] = []
        for raw_fid in raw_ids:
            fid = str(raw_fid or "")
            if fid in seen:
                continue
            seen.add(fid)
            _f, p = get_file(fid)
            pr = await get_probe(fid, p)
            audio_ord = offline_resolve_audio(fid, pr, raw_audio)
            offline_check(fid, kind, audio_ordinal=audio_ord, lang_pair=lang_pair)
            items.append({"file_id": fid, "audio_index": audio_ord, "lang_pair": lang_pair})

        async def worker(entry: dict, cancel: threading.Event) -> None:
            await offline_execute(
                entry["file_id"],
                kind,
                audio_ordinal=entry.get("audio_index"),
                lang_pair=entry.get("lang_pair") or "",
                look=look,
                auto_translate=auto_translate,
                job=entry,
                cancel=cancel,
            )

        return offline.start_batch(items, kind, worker)

    @app.get("/api/offline/batch/{batch_id}")
    async def offline_batch_status(batch_id: str):
        view = offline.batch_view(batch_id)
        if view is None:
            raise HTTPException(404, "lote não encontrado")
        return view

    @app.post("/api/offline/batch/{batch_id}/cancel")
    async def offline_batch_cancel(batch_id: str):
        view = offline.cancel_batch(batch_id)
        if view is None:
            raise HTTPException(404, "lote não encontrado")
        return view

    @app.post("/api/offline/{fid}/prepare")
    async def offline_prepare(fid: str, body: dict = Body(default={})):
        raw_kind = body.get("kind") if "kind" in body else body.get("mode")
        kind = offline_kind(str(raw_kind or ""))
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        raw_audio = body.get("audio") if "audio" in body else body.get("audio_index")
        audio_ord = offline_resolve_audio(fid, pr, raw_audio)
        auto_translate = bool(body.get("auto_translate", True))
        cfg = cfgmod.load_config()
        lang_pair = offmod.sanitize_lang_pair(str(body.get("lang_pair") or offline_default_lang_pair(cfg, auto_translate)))
        offline_check(fid, kind, audio_ordinal=audio_ord, lang_pair=lang_pair)
        look = offline_look(body)

        async def work(job: dict, cancel: threading.Event) -> None:
            await offline_execute(
                fid,
                kind,
                audio_ordinal=audio_ord,
                lang_pair=lang_pair,
                look=look,
                auto_translate=auto_translate,
                job=job,
                cancel=cancel,
            )

        return offline.start(fid, kind, work, audio_ordinal=audio_ord, lang_pair=lang_pair)

    @app.get("/api/offline/{fid}/status")
    async def offline_status(fid: str, kind: str, audio: int | None = None, lang: str | None = None):
        norm = offline_kind(kind)
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_ord = offline_resolve_audio(fid, pr, audio)
        lang_pair = offmod.sanitize_lang_pair(lang) if lang is not None else offline_default_lang_pair(cfgmod.load_config(), True)
        offline_check(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)
        return offline.view(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)

    @app.post("/api/offline/{fid}/cancel")
    async def offline_cancel(fid: str, body: dict = Body(default={})):
        raw_kind = body.get("kind") if "kind" in body else body.get("mode")
        norm = offline_kind(str(raw_kind or ""))
        _f, p = get_file(fid)
        pr = await get_probe(fid, p)
        raw_audio = body.get("audio") if "audio" in body else body.get("audio_index")
        audio_ord = offline_resolve_audio(fid, pr, raw_audio)
        lang_raw = body.get("lang_pair") if "lang_pair" in body else body.get("lang")
        auto_tr = bool(body.get("auto_translate", True))
        lang_pair = offmod.sanitize_lang_pair(str(lang_raw)) if lang_raw is not None else offline_default_lang_pair(cfgmod.load_config(), auto_tr)
        offline_check(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)
        cancelled = offline.cancel(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)
        return {"ok": True, "cancelled": cancelled, **offline.view(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)}

    @app.get("/api/offline/{fid}/file")
    async def offline_file(fid: str, kind: str, request: Request, audio: int | None = None, lang: str | None = None):
        norm = offline_kind(kind)
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        audio_ord = offline_resolve_audio(fid, pr, audio)
        lang_pair = offmod.sanitize_lang_pair(lang) if lang is not None else offline_default_lang_pair(cfgmod.load_config(), True)
        out = offline_check(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair)
        if offline.active(fid, norm, audio_ordinal=audio_ord, lang_pair=lang_pair) or not out.is_file():
            raise HTTPException(404, "arquivo ainda não preparado")
        offline.touch(out)
        base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", f"{f['parsed_title'] or 'Aiyori'}").strip()[:80] or "Aiyori"
        ep = f" - {int(f['episode']):02d}" if f["episode"] is not None else ""
        name = f"{base}{ep} (Aiyori){out.suffix}"
        resp = range_response(out, request.headers.get("range"))
        if norm != "video":
            from urllib.parse import quote
            ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "")
            resp.headers["Content-Disposition"] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'
        return resp

    @app.get("/api/offline/{fid}/package")
    async def offline_package(fid: str, audio: int | None = None, auto_translate: bool = True):
        """Tudo que o player precisa sem rede (o vídeo vem de `/file?kind=video`)."""
        f, p = get_file(fid)
        if audio is not None:
            pr = await get_probe(fid, p)
            audio = offline_resolve_audio(fid, pr, audio)
        try:
            data = await offline_cues(fid, p, auto_translate=auto_translate)
        except offmod.OfflineError as e:
            raise HTTPException(409, str(e))
        info = await file_info(fid)
        info.update(mode="direct", cinema=False, hls_js=False, queue=[q for q in info.get("queue") or [] if q.get("id") == fid])
        if audio is not None and info.get("audio"):
            hit = next((a for a in info["audio"] if a.get("audio_index") == audio), None)
            if hit:
                info["saved_audio"] = hit.get("stream_index")
        cfg = cfgmod.load_config()
        return {
            "version": 1,
            "file_id": fid,
            "saved_at": time.time(),
            "info": info,
            "cues": data,
            "glossary": db.glossary_list(f["media_id"]) if f["media_id"] else [],
            "vocab": db.vocab_list()[:2000],
            "player": cfg["player"],
            "media": info.get("media"),
        }

    @app.get("/api/offline/ping")
    async def offline_ping():
        """Fora do cache do service worker: diz ao celular se o Hub está alcançável."""
        return {"ok": True}

    @app.post("/api/offline/sync")
    async def offline_sync(body: dict = Body(...)):
        """Progresso assistido (vale o mais recente) e palavras salvas no celular sem rede."""
        prog = body.get("progress") if isinstance(body.get("progress"), list) else []
        vocab = body.get("vocab") if isinstance(body.get("vocab"), list) else []
        applied = skipped = saved = 0
        server_progress = {}
        for item in prog[:500]:
            if not isinstance(item, dict):
                continue
            fid = str(item.get("file_id") or "")
            if not re.fullmatch(r"[0-9a-f]{20}", fid) or not db.file_get(fid):
                skipped += 1
                continue
            try:
                pos, dur, ts = (
                    float(item.get("position") or 0),
                    float(item.get("duration") or 0),
                    float(item.get("updated_at") or 0),
                )
            except (TypeError, ValueError):
                skipped += 1
                continue
            if db.progress_merge(fid, max(0.0, pos), max(0.0, dur), ts):
                applied += 1
            else:
                skipped += 1
            cur = db.progress_get(fid) or {}
            server_progress[fid] = {
                "position": cur.get("position") or 0,
                "duration": cur.get("duration") or 0,
                "updated_at": cur.get("updated_at") or 0,
            }
        for item in vocab[:1000]:
            if isinstance(item, dict) and str(item.get("termo") or "").strip():
                db.vocab_save(item)
                saved += 1
        return {
            "ok": True,
            "progress_applied": applied,
            "progress_skipped": skipped,
            "vocab_saved": saved,
            "progress": server_progress,
        }
