"""Rotas de estudo: glossário, progresso, explicações IA, caderno/SRS, TTS e favoritos."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import time
from datetime import datetime, timezone

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import config as cfgmod
from . import network as netmod
from . import tts as ttsmod
from .standalone_engine import EngineError
from .tts_voices import find_voice
from .tts_voices import list_catalog as tts_catalog


GLOSSARY_PACK_SCHEMA = "aiyori-glossary-v1"
GLOSSARY_PACK_MAX_BYTES = 512 * 1024
GLOSSARY_PACK_MAX_ENTRIES = 500
SRS_SYNC_MAX_BYTES = 512 * 1024
SRS_SYNC_MAX_ITEMS = 2000
_LOOPBACK_ORIGIN_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.I)
_EXT_ORIGIN_RE = re.compile(r"^chrome-extension://[a-z0-9]{16,64}$", re.I)


def _srs_sync_cors_headers(request: Request) -> tuple[bool, dict[str, str]]:
    client = request.client.host if request.client else ""
    if not netmod.is_local_client(client):
        return False, {}
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return True, {}
    if _LOOPBACK_ORIGIN_RE.match(origin) or _EXT_ORIGIN_RE.match(origin):
        return True, {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Vary": "Origin",
        }
    return False, {}


def _media_title(media: dict | None, media_id: int) -> str:
    if isinstance(media, dict):
        title = media.get("title")
        if isinstance(title, dict):
            for k in ("english", "romaji", "native", "userPreferred"):
                val = str(title.get(k) or "").strip()
                if val:
                    return val
        elif isinstance(title, str) and title.strip():
            return title.strip()
    return f"media-{int(media_id)}"


def _pack_filename(media_title: str, media_id: int) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(media_title or "").lower()).strip("-_")[:60]
    slug = re.sub(r"-{2,}", "-", slug)
    if slug and slug != f"media-{int(media_id)}":
        return f"aiyori-glossary-{slug}-{int(media_id)}.json"
    return f"aiyori-glossary-{int(media_id)}.json"


def build_glossary_pack(
    items: list[dict],
    *,
    media_title: str,
    src_lang: str,
    target_lang: str,
) -> dict:
    return {
        "schema": GLOSSARY_PACK_SCHEMA,
        "media_title": media_title,
        "src_lang": src_lang,
        "target_lang": target_lang,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entries": [
            {
                "term": g["source_term"],
                "translation": g["target_term"],
                "note": g.get("note") or "",
                "category": g.get("category") or "",
            }
            for g in items
        ],
    }


def parse_glossary_pack(pack: dict) -> tuple[list[tuple[str, str, str, str]], int]:
    if not isinstance(pack, dict):
        raise HTTPException(400, "pacote de glossário inválido (esperado objeto JSON)")
    if pack.get("schema") != GLOSSARY_PACK_SCHEMA:
        raise HTTPException(400, f"schema inválido (esperado {GLOSSARY_PACK_SCHEMA})")
    entries = pack.get("entries")
    if not isinstance(entries, list):
        raise HTTPException(400, "campo entries deve ser uma lista")
    if len(entries) > GLOSSARY_PACK_MAX_ENTRIES:
        raise HTTPException(400, f"pacote excede o limite de {GLOSSARY_PACK_MAX_ENTRIES} termos")
    out: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    skipped = 0
    for e in entries:
        if not isinstance(e, dict):
            skipped += 1
            continue
        term = str(e.get("term") or e.get("source_term") or "").strip()[:200]
        translation = str(e.get("translation") or e.get("target_term") or "").strip()[:200]
        note = str(e.get("note") or "").strip()[:500]
        category = str(e.get("category") or "").strip()[:60]
        if not term or not translation:
            skipped += 1
            continue
        cf = term.casefold()
        if cf in seen:
            skipped += 1
            continue
        seen.add(cf)
        out.append((term, translation, note, category))
    return out, skipped


def anki_field(text) -> str:
    """Campo TSV do Anki: sem tab/quebra de linha; aspas no padrão CSV."""
    s = re.sub(r"\s*[\r\n]+\s*", " / ", str(text or "")).replace("\t", " ").strip()
    return f'"{s.replace(chr(34), chr(34) * 2)}"' if '"' in s else s


def notebook_markdown(items: list[dict]) -> str:
    """Caderno → Markdown legível (um bloco por item)."""
    def one(s) -> str:
        return re.sub(r"\s*[\r\n]+\s*", " ", str(s or "")).strip()

    out = ["# Caderno — Aiyori Hub", ""]
    for it in items:
        term = one(it.get("termo") or it.get("frase"))
        if not term:
            continue
        out.append(f"## {term}")
        for label, key in (
            ("Tradução", "traducao"),
            ("Pronúncia", "pronunciacao"),
            ("Literal", "literal"),
            ("Nota", "nota"),
            ("Exemplo", "exemplo"),
            ("Exemplo (tradução)", "exemplo_traducao"),
            ("Frase", "frase"),
            ("Frase (tradução)", "traducao_frase"),
            ("Momento", "tempo"),
        ):
            if it.get(key) and (key != "frase" or one(it[key]) != term):
                out.append(f"- **{label}:** {one(it[key])}")
        out.append("")
    return "\n".join(out)


def glossary_csv(items: list[dict]) -> str:
    """Glossário → CSV UTF-8 (BOM p/ o Excel): original, tradução, nota."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["source_term", "target_term", "note"])
    for g in items:
        w.writerow([g["source_term"], g["target_term"], g.get("note") or ""])
    return "\ufeff" + buf.getvalue()


def parse_glossary_csv(text: str) -> list[tuple[str, str, str]]:
    """CSV (vírgula, ponto e vírgula ou tab) → [(origem, tradução, nota)]; ignora cabeçalho e linhas incompletas."""
    text = text.lstrip("\ufeff")
    first = text.split("\n", 1)[0]
    delim = max(",;\t", key=first.count) if any(d in first for d in ",;\t") else ","
    rows = []
    for r in csv.reader(io.StringIO(text), delimiter=delim):
        r = [c.strip() for c in r]
        if len(r) < 2 or not r[0] or not r[1]:
            continue
        if not rows and r[0].lower() in ("source_term", "original", "termo", "source") and r[1].lower() in (
            "target_term", "traducao", "tradução", "target", "translation"
        ):
            continue
        rows.append((r[0][:200], r[1][:200], (r[2] if len(r) > 2 else "")[:500]))
    return rows


def anki_tsv(items: list[dict]) -> str:
    """Caderno → TSV UTF-8 importável no Anki (Termo, Explicação, Contexto, Tags)."""
    lines = ["#separator:tab", "#html:false", "#columns:Termo\tExplicação\tContexto\tTags", "#tags column:4"]
    for it in items:
        term = it.get("termo") or it.get("frase") or ""
        expl = " — ".join(
            x
            for x in (
                it.get("traducao"),
                f"[{it['pronunciacao']}]" if it.get("pronunciacao") else "",
                f"literal: {it['literal']}" if it.get("literal") else "",
                it.get("nota"),
                f"ex.: {it['exemplo']}" + (f" = {it['exemplo_traducao']}" if it.get("exemplo_traducao") else "")
                if it.get("exemplo")
                else "",
            )
            if x
        )
        ctx = " — ".join(
            x
            for x in (it.get("frase") if it.get("frase") != term else "", it.get("traducao_frase"), it.get("tempo"))
            if x
        )
        work = re.sub(r"[^\w-]+", "_", it.get("titulo") or "").strip("_")[:60]
        tags = " ".join(x for x in ("aiyori", work, re.sub(r"[^\w-]+", "", it.get("idioma_origem") or "")) if x)
        lines.append("\t".join(anki_field(x) for x in (term, expl, ctx, tags)))
    return "\n".join(lines) + "\n"


def register(
    app: FastAPI,
    *,
    db,
    jobs,
    tts,
    streams,
    own_engine,
    get_file,
    cinema_origin,
    anilist_sync=None,
) -> None:
    """Registra rotas de glossário, progresso, explicações IA, caderno/SRS, TTS e favoritos."""

    # ---- glossário por obra ---------------------------------------------------------
    @app.get("/api/anime/{anilist_id}/glossary")
    async def glossary_get(anilist_id: int):
        return {"items": db.glossary_list(anilist_id)}

    @app.post("/api/anime/{anilist_id}/glossary")
    async def glossary_add(anilist_id: int, body: dict = Body(...)):
        src = str(body.get("source_term") or "").strip()
        tgt = str(body.get("target_term") or "").strip()
        note = str(body.get("note") or "").strip()
        if anilist_id <= 0 or not src or not tgt:
            raise HTTPException(400, "informe o termo original e a tradução")
        if len(src) > 200 or len(tgt) > 200 or len(note) > 500:
            raise HTTPException(400, "termo longo demais (máx. 200 caracteres; nota 500)")
        items = db.glossary_list(anilist_id)
        if len(items) >= 500 and src.casefold() not in {g["source_term"].casefold() for g in items}:
            raise HTTPException(400, "glossário cheio (máx. 500 termos por obra)")
        return {"item": db.glossary_save(anilist_id, src, tgt, note)}

    @app.get("/api/anime/{anilist_id}/glossary/export")
    async def glossary_export(anilist_id: int):
        return Response(
            content=glossary_csv(db.glossary_list(anilist_id)).encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="aiyori-glossario-{int(anilist_id)}.csv"'},
        )

    @app.post("/api/anime/{anilist_id}/glossary/import")
    async def glossary_import(anilist_id: int, body: dict = Body(...)):
        text = body.get("csv")
        if anilist_id <= 0 or not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "envie o conteúdo do CSV")
        if len(text) > 500_000:
            raise HTTPException(400, "arquivo grande demais (máx. 500 KB)")
        known = {g["source_term"].casefold() for g in db.glossary_list(anilist_id)}
        added = updated = skipped = 0
        for src, tgt, note in parse_glossary_csv(text):
            new = src.casefold() not in known
            if new and len(known) >= 500:
                skipped += 1
                continue
            db.glossary_save(anilist_id, src, tgt, note)
            known.add(src.casefold())
            added, updated = (added + 1, updated) if new else (added, updated + 1)
        return {"added": added, "updated": updated, "skipped": skipped, "items": db.glossary_list(anilist_id)}

    @app.get("/api/media/{media_id}/glossary/pack")
    async def glossary_pack_export(media_id: int):
        if media_id <= 0:
            raise HTTPException(400, "id de obra inválido")
        items = db.glossary_list(media_id)
        media = db.media_get(media_id)
        cfg = cfgmod.load_config()
        tr = cfg.get("translation") or {}
        title = _media_title(media, media_id)
        pack = build_glossary_pack(
            items,
            media_title=title,
            src_lang=str(tr.get("source") or "auto"),
            target_lang=str(tr.get("target") or "pt-BR"),
        )
        fname = _pack_filename(title, media_id)
        return Response(
            content=json.dumps(pack, ensure_ascii=False, indent=2).encode("utf-8"),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.post("/api/media/{media_id}/glossary/pack")
    async def glossary_pack_import(media_id: int, request: Request, mode: str = ""):
        if media_id <= 0:
            raise HTTPException(400, "id de obra inválido")
        raw = await request.body()
        if not raw:
            raise HTTPException(400, "envie um pacote de glossário (.json)")
        if len(raw) > GLOSSARY_PACK_MAX_BYTES:
            raise HTTPException(400, "pacote grande demais (máx. 512 KB)")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise HTTPException(400, "arquivo JSON inválido") from e
        if not isinstance(payload, dict):
            raise HTTPException(400, "pacote de glossário inválido (esperado objeto JSON)")
        if "pack" in payload:
            pack = payload["pack"]
            eff_mode = str(payload.get("mode") or mode or "merge").strip().lower()
        else:
            pack = payload
            eff_mode = str(payload.get("mode") or mode or "merge").strip().lower()
        if eff_mode not in ("merge", "replace"):
            raise HTTPException(400, "modo inválido (use merge ou replace)")
        entries, parse_skipped = parse_glossary_pack(pack)
        res = db.glossary_import_pack(
            media_id,
            entries,
            mode=eff_mode,
            max_items=GLOSSARY_PACK_MAX_ENTRIES,
        )
        total_skipped = parse_skipped + res["skipped"]
        return {
            "ok": True,
            "mode": eff_mode,
            "added": res["added"],
            "updated": res["updated"],
            "skipped": total_skipped,
            "total": len(res["items"]),
            "items": res["items"],
        }

    @app.delete("/api/anime/{anilist_id}/glossary/{item_id}")
    async def glossary_remove(anilist_id: int, item_id: int):
        if not db.glossary_delete(anilist_id, item_id):
            raise HTTPException(404, "termo não encontrado")
        return {"ok": True}

    @app.post("/api/progress")
    async def progress(body: dict = Body(...)):
        fid = str(body.get("file_id") or "")
        get_file(fid)
        try:
            pos, dur = float(body.get("position") or 0), float(body.get("duration") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "progresso inválido")
        db.progress_put(fid, max(0.0, pos), max(0.0, dur))
        s = streams.get(fid)
        if s and s.info.get("anime"):
            db.anime_progress_put(s.info["anime"]["anilist_id"], s.info["episode"], max(0.0, pos), max(0.0, dur))
        origin = cinema_origin(fid)
        if origin:
            db.cinema_progress_put(origin, fid, max(0.0, pos), max(0.0, dur))
        jobs.touch_file(fid)   # player aberto: o MP4 em uso não é limpo
        anilist_res = None
        if anilist_sync is not None and not origin:
            try:
                res = await anilist_sync.handle_playback_progress(
                    fid,
                    max(0.0, pos),
                    max(0.0, dur),
                    stream_info=s.info if s else None,
                )
                if isinstance(res, dict) and res.get("triggered"):
                    anilist_res = res
            except Exception:  # noqa: BLE001 — sync externo nunca bloqueia o progresso local
                pass
        return {"ok": True, **({"anilist": anilist_res} if anilist_res else {})}

    # ---- Estudo (motor próprio do Hub) ---------------------------------------------
    @app.post("/api/explain")
    async def explain(body: dict = Body(...)):
        word = str(body.get("word") or "").strip()
        if not word:
            raise HTTPException(400, "palavra vazia")
        engine = own_engine(cfgmod.load_config())
        try:
            return await engine.explain(
                word[:500],
                str(body.get("sentence") or "")[:2000],
                str(body.get("translation") or "")[:2000],
                str(body.get("source") or "en"),
                str(body.get("target") or "pt-BR"),
            )
        except EngineError as e:
            raise HTTPException(503, f"Explicação indisponível: {e}") from e

    @app.get("/api/vocab")
    def vocab_list():   # def: o SQLite roda no threadpool, fora do event loop
        return {"items": db.vocab_list()}

    @app.post("/api/vocab")
    async def vocab_save(body: dict = Body(...)):
        if not str(body.get("termo") or "").strip() and not str(body.get("frase") or "").strip():
            raise HTTPException(400, "nada para salvar")
        return {"ok": True, "item": db.vocab_save(body), "saved_to": "hub"}

    @app.get("/api/vocab/due")
    def vocab_due(limit: int = 100):
        items, total = db.vocab_due(limit)
        stats = db.vocab_stats()
        return {"items": items, "count": total, "reviewed_today": stats["reviewed_today"], "stats": stats}

    @app.get("/api/vocab/stats")
    def vocab_stats():
        return db.vocab_stats()

    @app.get("/api/vocab/export")
    async def vocab_export(format: str = "anki_tsv"):  # noqa: A002 — nome do parâmetro da rota
        if format == "markdown":
            return Response(
                content=notebook_markdown(db.vocab_list()).encode("utf-8"),
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="aiyori-caderno.md"'},
            )
        if format != "anki_tsv":
            raise HTTPException(400, "formato não suportado (use anki_tsv ou markdown)")
        return Response(
            content=anki_tsv(db.vocab_list()).encode("utf-8"),
            media_type="text/tab-separated-values; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="aiyori-caderno.tsv"'},
        )

    @app.post("/api/vocab/{vocab_id}/review")
    async def vocab_review(vocab_id: str, body: dict = Body(...)):
        try:
            item = db.vocab_review(vocab_id, str(body.get("rating") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if not item:
            raise HTTPException(404, "item não encontrado")
        return {"item": item}

    @app.delete("/api/vocab/{vocab_id}")
    async def vocab_delete(vocab_id: str):
        if not db.vocab_delete(vocab_id):
            raise HTTPException(404, "item não encontrado")
        return {"ok": True}

    @app.options("/api/srs/sync")
    async def srs_sync_preflight(request: Request):
        ok, hdrs = _srs_sync_cors_headers(request)
        if not ok:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        return Response(status_code=204, headers=hdrs)

    @app.post("/api/srs/sync")
    async def srs_sync(request: Request):
        ok, hdrs = _srs_sync_cors_headers(request)
        if not ok:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        raw = await request.body()
        if len(raw) > SRS_SYNC_MAX_BYTES:
            return JSONResponse({"detail": "payload too large"}, status_code=413, headers=hdrs)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            return JSONResponse({"detail": "invalid json"}, status_code=400, headers=hdrs)
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            return JSONResponse({"detail": "items must be a list"}, status_code=400, headers=hdrs)
        if len(body["items"]) > SRS_SYNC_MAX_ITEMS:
            return JSONResponse({"detail": "too many items"}, status_code=400, headers=hdrs)
        res = await run_in_threadpool(db.vocab_sync, body["items"])
        return JSONResponse(res, headers=hdrs)

    # ---- TTS (Vozes Neurais + Kokoro Offline opcional) ------------------------
    @app.get("/api/tts/voices")
    async def tts_voices(lang: str | None = None):
        cfg = cfgmod.load_config()
        kokoro, cache = await asyncio.gather(
            run_in_threadpool(tts.kokoro_status),
            run_in_threadpool(tts.cache_stats),
        )
        return {"catalog": tts_catalog(lang), "config": cfg.get("tts") or {}, "kokoro": kokoro, "cache": cache}

    @app.post("/api/tts/speak")
    async def tts_speak(body: dict = Body(...)):
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "texto vazio")
        try:
            audio, media_type, meta = await tts.synthesize(
                text, lang=body.get("lang"), voice=body.get("voice"), speed=body.get("speed"), engine=body.get("engine")
            )
            return Response(
                content=audio,
                media_type=media_type,
                headers={"X-TTS-Engine": meta["engine"], "X-TTS-Voice": meta["voice"]},
            )
        except ttsmod.TTSFallbackRequired as e:
            return JSONResponse({"fallback": "browser", "reason": str(e)}, status_code=503)

    @app.post("/api/tts/preview")
    async def tts_preview(body: dict = Body(...)):
        norm, _, v = find_voice(body.get("lang"), body.get("voice"))
        sample = str(body.get("text") or "").strip() or v["sample_text"]
        try:
            audio, media_type, meta = await tts.synthesize(
                sample, lang=norm, voice=v["id"], speed=body.get("speed"), engine=body.get("engine")
            )
            return Response(
                content=audio,
                media_type=media_type,
                headers={"X-TTS-Engine": meta["engine"], "X-TTS-Voice": meta["voice"]},
            )
        except ttsmod.TTSFallbackRequired as e:
            return JSONResponse({"fallback": "browser", "reason": str(e), "sample": sample}, status_code=503)

    @app.get("/api/tts/kokoro/status")
    async def tts_kokoro_status():
        kokoro, cache = await asyncio.gather(
            run_in_threadpool(tts.kokoro_status),
            run_in_threadpool(tts.cache_stats),
        )
        return {**kokoro, "cache": cache}

    @app.post("/api/tts/kokoro/install")
    async def tts_kokoro_install():
        return await run_in_threadpool(tts.start_kokoro_install)

    @app.delete("/api/tts/kokoro")
    async def tts_kokoro_delete():
        return await run_in_threadpool(tts.remove_kokoro)

    @app.delete("/api/tts/cache")
    async def tts_cache_clear():
        res = await run_in_threadpool(tts.cache_clear)
        cache = await run_in_threadpool(tts.cache_stats)
        return {**res, "cache": cache}

    # ---- Favoritos e avisos de lançamento -------------------------------------
    def _latest_aired_episode(aid: int, sched_rows: list[dict], now_ts: float) -> tuple[int, int | None]:
        best_ep, best_at = 0, None
        for row in sched_rows:
            m = row.get("media") or {}
            if int(m.get("id") or 0) != aid:
                continue
            ep = int(row.get("episode") or 0)
            at = int(row.get("airingAt") or 0)
            if ep > 0 and at <= now_ts and ep > best_ep:
                best_ep, best_at = ep, at
        m = db.media_get(aid) or {}
        nxt = m.get("nextAiringEpisode") or {}
        if nxt.get("episode"):
            nep, nat = int(nxt["episode"]), int(nxt.get("airingAt") or 0)
            aired = nep if (nat and nat <= now_ts) else (nep - 1 if nep > 1 else 0)
            if aired > best_ep:
                best_ep, best_at = aired, nat or best_at
        return best_ep, best_at

    @app.get("/api/favorites")
    async def favorites_list():
        return {"items": db.fav_list()}

    @app.post("/api/favorites/{anilist_id}")
    async def favorites_add(anilist_id: int, body: dict = Body(default={})):
        m = db.media_get(anilist_id) or {}
        t = m.get("title") or {}
        title_str = str(body.get("title") or t.get("english") or t.get("romaji") or t.get("native") or "").strip()
        cov = m.get("coverImage") or {}
        cover_str = str(body.get("cover") or cov.get("large") or cov.get("extraLarge") or "").strip()
        seen = body.get("last_seen_ep")
        if seen is None:
            ep, _ = _latest_aired_episode(anilist_id, db.cached_schedule_entries(), time.time())
            seen = ep
        return {"item": db.fav_add(anilist_id, title_str, cover_str, int(seen or 0))}

    @app.delete("/api/favorites/{anilist_id}")
    async def favorites_remove(anilist_id: int):
        db.fav_remove(anilist_id)
        return {"ok": True}

    @app.get("/api/favorites/notifications")
    async def favorites_notifications():
        favs = db.fav_list()
        if not favs:
            return {"items": [], "count": 0}
        sched = db.cached_schedule_entries()
        now_ts = time.time()
        notes = []
        for fav in favs:
            aid = int(fav["anilist_id"])
            latest_ep, air_at = _latest_aired_episode(aid, sched, now_ts)
            if latest_ep > int(fav.get("last_seen_ep") or 0):
                notes.append({
                    "anilist_id": aid,
                    "title": fav.get("title") or f"#{aid}",
                    "cover": fav.get("cover") or "",
                    "episode": latest_ep,
                    "airing_at": air_at,
                })
        return {"items": notes, "count": len(notes)}

    @app.post("/api/favorites/{anilist_id}/seen")
    async def favorites_seen(anilist_id: int, body: dict = Body(default={})):
        ep = body.get("episode")
        if ep is None:
            ep, _ = _latest_aired_episode(anilist_id, db.cached_schedule_entries(), time.time())
        item = db.fav_mark_seen(anilist_id, int(ep or 0))
        if not item:
            raise HTTPException(404, "favorito não encontrado")
        return {"item": item}
