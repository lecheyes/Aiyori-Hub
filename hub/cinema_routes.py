"""Rotas /api/cinema/*: catálogo, detalhes, fontes, addons e reprodução (streaming ou aria2)."""
from __future__ import annotations

import asyncio
import re
import secrets
import shutil
from collections import OrderedDict
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request

from . import cinema_extras, cinema_settings, stream_tags
from . import media as mediamod
from .cinema_stream import CinemaStreams, UrlSrc
from .downloaders.aria2 import Aria2Error
from .imghosts import safe_img
from .providers.base import check_url
from .stremio import ID_RE, TYPES, StremioClient, StremioError, magnet_for

MAX_TOKENS = 1500
SUBS_PER_LANG = 3
SUB_LANGS = {"pob": "pt-BR", "por": "pt-BR", "pt": "pt-BR", "pt-br": "pt-BR", "eng": "en", "en": "en",
             "spa": "es", "es": "es", "jpn": "ja", "ja": "ja", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de",
             "ita": "it", "kor": "ko", "chi": "zh-CN", "zho": "zh-CN", "rus": "ru"}


def register(app: FastAPI, *, db, cfg, stremio: StremioClient, streams: CinemaStreams, manager, download_dir,
             safe_name, ensure_in_library, dl_view, files_for, require_loopback, provider_sources, tokens: OrderedDict,
             anime_dir, anime_library, tmdb):

    def check(mtype: str, vid: str) -> None:
        if mtype not in TYPES or not ID_RE.fullmatch(vid or ""):
            raise HTTPException(404, "título inválido")

    def media_key(mtype: str, vid: str) -> str:
        return f"{'tv' if mtype == 'series' else 'movie'}:{vid.split(':')[0]}"

    def remember(meta: dict, mtype: str) -> str:
        """Mesma tabela do TMDB, para arquivos baixados/vinculados aparecerem na Biblioteca do Cinema."""
        key = media_key(mtype, meta["id"])
        if re.fullmatch(r"(movie|tv):tt\d+", key):
            db.tmdb_media_upsert({"tmdb_key": key, "media_type": key.split(":")[0], "id": meta["id"],
                                  "title": meta["title"], "original_title": meta["title"], "year": meta["year"],
                                  "imdb_id": meta.get("imdb_id") or meta["id"], "poster": meta["poster"],
                                  "backdrop": meta["backdrop"], "overview": meta["overview"],
                                  "alternative_titles": []})
        return key

    # ---- catálogo e detalhes ---------------------------------------------------
    @app.get("/api/cinema/home")
    async def cinema_home(type: str = "", genre: str = ""):  # noqa: A002
        return await stremio.home(type if type in TYPES else "", genre[:40])

    @app.get("/api/cinema/search")
    async def cinema_search(q: str = "", type: str = ""):  # noqa: A002
        return await stremio.search(q, type if type in TYPES else "")

    @app.get("/api/cinema/catalogs")
    async def cinema_catalogs(type: str = "movie"):  # noqa: A002
        return await stremio.catalogs(type if type in TYPES else "movie")

    @app.get("/api/cinema/discover")
    async def cinema_discover(type: str = "movie", catalog: str = "", genre: str = "", year: int = 0,  # noqa: A002
                              q: str = "", skip: int = 0):
        return await stremio.discover(type if type in TYPES else "movie", catalog[:140], genre[:40],
                                      year if 1900 <= year <= 2100 else 0, q.strip()[:120], max(0, min(skip, 10000)))

    @app.get("/api/cinema/meta/{mtype}/{vid}")
    async def cinema_meta(mtype: str, vid: str):
        check(mtype, vid)
        res = await stremio.meta(mtype, vid)
        key = media_key(mtype, vid)
        extra_data = {"cast": [], "related": [], "recommendations": []}
        if res["item"]:
            remember(res["item"], mtype)
            conf = cfg()
            lang = conf["cinema"].get("metadata_lang") or conf.get("ui_language") or "pt-BR"
            try:
                extra_data = await cinema_extras.extras(tmdb, stremio, mtype, vid.split(":")[0], lang, meta=res["item"])
            except Exception:  # noqa: BLE001 — seções extras nunca bloqueiam a página de detalhes
                pass
        resume = db.cinema_continue(vid.split(":")[0], 1)
        return {**res, "media_key": key, "files": files_for(key), "resume": resume[0] if resume else None,
                "favorite": db.cinema_fav_has(vid),
                "cast": extra_data.get("cast") or [],
                "related": extra_data.get("related") or [],
                "recommendations": extra_data.get("recommendations") or []}

    @app.get("/api/cinema/favorites")
    async def cinema_favorites():
        return {"items": db.cinema_fav_list()}

    @app.post("/api/cinema/favorites/{vid}")
    async def cinema_favorite_add(vid: str, body: dict = Body(default={})):
        mtype = str(body.get("type") or "")
        check(mtype, vid)
        year = body.get("year")
        db.cinema_fav_add(vid, mtype, str(body.get("title") or vid)[:200], year if isinstance(year, int) else None,
                          safe_img(body.get("poster")) or "")
        return {"ok": True}

    @app.delete("/api/cinema/favorites/{vid}")
    async def cinema_favorite_remove(vid: str):
        db.cinema_fav_remove(vid)
        return {"ok": True}

    @app.get("/api/cinema/continue")
    async def cinema_continue():
        return {"items": db.cinema_continue()}

    @app.get("/api/cinema/extras/{mtype}/{vid}")
    async def cinema_extras_route(mtype: str, vid: str):
        check(mtype, vid)
        conf = cfg()
        lang = conf["cinema"].get("metadata_lang") or conf.get("ui_language") or "pt-BR"
        return await cinema_extras.extras(tmdb, stremio, mtype, vid.split(":")[0], lang)

    @app.get("/api/cinema/resolve/{mtype}/{tmdb_id}")
    async def cinema_resolve(mtype: str, tmdb_id: int):
        """Item recomendado pelo TMDB → id IMDb, que é o que os addons entendem."""
        if mtype not in TYPES or tmdb_id <= 0 or not tmdb.is_configured():
            raise HTTPException(404, "título inválido")
        kind = "tv" if mtype == "series" else "movie"
        try:
            data, _ = await tmdb._cached_get(f"external:{kind}:{tmdb_id}", f"/{kind}/{tmdb_id}/external_ids", {}, 30 * 86400)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(503, "TMDB indisponível") from e
        imdb = str((data or {}).get("imdb_id") or "")
        return {"imdb_id": imdb if re.fullmatch(r"tt\d+", imdb) else ""}

    @app.get("/api/cinema/streams/{mtype}/{vid}")
    async def cinema_streams(mtype: str, vid: str):
        check(mtype, vid)
        meta = (await stremio.meta(mtype, vid.split(":")[0]))["item"]
        title = (meta or {}).get("title") or vid
        parts = vid.split(":")
        season, episode = (int(parts[1]), int(parts[2])) if len(parts) == 3 else (None, None)
        if season is not None:
            title = f"{title} S{season:02d}E{episode:02d}"
        key = remember(meta, mtype) if meta else media_key(mtype, vid)
        groups = []
        answers, found_subs = await asyncio.gather(stremio.streams(mtype, vid), stremio.subtitles(mtype, vid))
        for g in answers:
            views = []
            for s in cinema_settings.sort_streams(g["streams"], cfg()["cinema"]):
                token = secrets.token_hex(10)
                tokens[token] = {"stream": s, "mtype": mtype, "vid": vid, "title": title, "key": key,
                                 "season": season, "episode": episode, "addon": g["addon"]}
                views.append({"token": token, "kind": s["kind"], "name": stream_tags.clean(s["name"]),
                              "title": stream_tags.clean(s["title"]), "filename": stream_tags.clean(s["filename"]),
                              "size": s["size"], "tags": stream_tags.classify(s)})
            groups.append({"addon": g["addon"], "error": g["error"], "streams": views})
        while len(tokens) > MAX_TOKENS:
            tokens.popitem(last=False)
        return {"groups": groups, "preferred_audio": cfg()["cinema"].get("preferred_audio") or "any",
                "addon_subs": sorted({SUB_LANGS.get(x["lang"].lower(), x["lang"].lower()) for x in found_subs if x["lang"]})}

    @app.get("/api/cinema/provider-sources/{mtype}/{vid}")
    async def cinema_provider_sources(mtype: str, vid: str, season: int | None = None, episode: int | None = None):
        check(mtype, vid)
        meta = db.tmdb_media_get(media_key(mtype, vid))
        if not meta:
            res = await stremio.meta(mtype, vid)
            if not res["item"]:
                raise HTTPException(404, "título não encontrado")
            meta = db.tmdb_media_get(remember(res["item"], mtype))
        return await provider_sources(meta, season, episode)

    # ---- addons (só no próprio computador) -----------------------------------
    def addon_list() -> dict:
        return {"addons": [stremio.public(a) for a in stremio.addons()]}

    @app.get("/api/cinema/addons")
    async def addons_get(request: Request):
        require_loopback(request)
        return addon_list()

    @app.post("/api/cinema/addons")
    async def addons_add(request: Request, body: dict = Body(...)):
        require_loopback(request)
        try:
            await stremio.install(str(body.get("url") or ""))
        except (ValueError, StremioError) as e:
            raise HTTPException(400, str(e)) from e
        return addon_list()

    @app.post("/api/cinema/addons/restore")
    async def addons_restore(request: Request):
        require_loopback(request)
        stremio.restore_official()
        return addon_list()

    @app.patch("/api/cinema/addons/{aid}")
    async def addons_patch(request: Request, aid: str, body: dict = Body(...)):
        require_loopback(request)
        ids = [a["id"] for a in stremio.addons()]
        if aid not in ids:
            raise HTTPException(404, "addon desconhecido")
        if "enabled" in body:
            db.stremio_set_enabled(aid, bool(body["enabled"]))
        if body.get("move") in (-1, 1):
            i = ids.index(aid)
            j = max(0, min(len(ids) - 1, i + body["move"]))
            ids[i], ids[j] = ids[j], ids[i]
            db.stremio_reorder(ids)
        return addon_list()

    @app.delete("/api/cinema/addons/{aid}")
    async def addons_delete(request: Request, aid: str):
        require_loopback(request)
        if not db.stremio_delete(aid):
            raise HTTPException(404, "addon desconhecido")
        return addon_list()

    # ---- reprodução -------------------------------------------------------------
    def entry(body: dict) -> dict:
        hit = tokens.get(str(body.get("token") or ""))
        if not hit:
            raise HTTPException(404, "fonte expirada: atualize a lista de fontes")
        return hit

    async def attach_subtitles(sid: str, info: dict) -> None:
        """Legendas dos addons viram trilhas do arquivo virtual (legenda dupla e Modo Estudante)."""
        anime = bool(info.get("anime"))
        if db.sub_list(sid) or not (anime or cfg()["cinema"].get("auto_addon_subs", True)):
            return
        conf = cfg()
        want = [conf["translation"].get("source") or "auto", "en", conf["translation"]["target"]]
        picked: list[tuple[str, int, dict]] = []
        count: dict[str, int] = {}
        found = await (info["find_subs"]() if anime else stremio.subtitles(info["mtype"], info["vid"]))
        for lang in dict.fromkeys(w for w in want if w != "auto"):
            for s in found:
                code = SUB_LANGS.get(s["lang"].lower(), s["lang"].lower())
                if code == lang and count.get(code, 0) < SUBS_PER_LANG and len(picked) < 9:
                    count[code] = count.get(code, 0) + 1
                    picked.append((code, count[code], s))

        async def one(code: str, n: int, s: dict):
            try:
                text = await stremio.download_text(s["url"])
                cues = await asyncio.to_thread(mediamod.cues_from_text, text)
            except Exception:  # noqa: BLE001 — legenda ruim não impede o vídeo
                return None
            return (code, f"{s['addon']} {code} {n}"[:80], cues) if cues else None

        for res in await asyncio.gather(*(one(*p) for p in picked)):
            if res:
                db.sub_add(sid, res[0], "external", res[1], res[2])

    @app.post("/api/cinema/play")
    async def cinema_play(request: Request, body: dict = Body(...)):
        info = entry(body)
        s = await streams.start(info, f"http://127.0.0.1:{request.url.port or cfg()['port']}")
        await attach_subtitles(s.sid, info)
        return s.view()

    def session(sid: str):
        s = streams.get(sid)
        if not s:
            raise HTTPException(404, "sessão encerrada")
        return s

    @app.get("/api/cinema/play/{sid}")
    async def cinema_play_status(sid: str):
        return session(sid).view()

    @app.get("/api/cinema/play/{sid}/raw")
    async def cinema_play_raw(sid: str, request: Request):
        return await streams.raw(session(sid), request.headers.get("range"))

    def adopt(seed: Path, dest: Path) -> None:
        """Aproveita o que o streaming já baixou: o aria2 confere as peças (check-integrity)."""
        if not seed.is_dir():
            return
        dest.mkdir(parents=True, exist_ok=True)
        for child in seed.iterdir():
            if not (dest / child.name).exists():
                shutil.move(str(child), str(dest / child.name))

    async def enqueue(info: dict, seed: Path | None = None) -> dict:
        s = info["stream"]
        if s["kind"] == "torrent":
            uri = magnet_for(s, info["title"])
        else:
            uri = s["url"]
            try:
                await asyncio.to_thread(check_url, uri, False, stremio.transport is None)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            if s.get("headers"):
                raise HTTPException(409, "esta fonte exige cabeçalhos próprios: só dá para assistir na hora")
        anime = info.get("anime")   # episódio de anime: pasta e vínculo AniList, como um download de Provider
        root = anime_dir() if anime else download_dir()
        dest = root / safe_name(anime["folder"] if anime else re.sub(r" S\d+E\d+$", "", info["title"]), 60)
        if info["season"] is not None:
            dest = dest / f"Season {info['season']:02d}"
        idx = s.get("fileIdx")
        try:
            if seed:
                await asyncio.to_thread(adopt, seed, dest)
            row = await manager.add(uri, title=info["title"], anilist_id=anime["anilist_id"] if anime else None,
                                    episode=info["episode"], dest_dir=dest, tmdb_key=info["key"] or None,
                                    season_number=info["season"],
                                    selected=[idx + 1] if idx is not None and s["kind"] == "torrent" else None)
        except Aria2Error as e:
            raise HTTPException(503, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        except OSError as e:
            raise HTTPException(400, f"pasta de downloads inválida: {e.strerror or e}") from e
        (anime_library if anime else ensure_in_library)(root)
        return {"item": dl_view(row), "reused": row.get("reused")}

    @app.post("/api/cinema/download")
    async def cinema_download(body: dict = Body(...)):
        return await enqueue(entry(body))

    @app.post("/api/cinema/play/{sid}/keep")
    async def cinema_keep(sid: str):
        """Manter na biblioteca: o download entra na fila quando a sessão de streaming terminar."""
        s = session(sid)
        s.info = {**s.info, "keep": True}
        return {"ok": True}

    @app.post("/api/cinema/play/{sid}/stop")
    async def cinema_stop(sid: str):
        s = streams.get(sid)
        keep = bool(s and s.info.get("keep"))
        s = await streams.stop(sid, keep_files=keep)
        if s and keep:
            seed = streams.root / sid
            try:
                await enqueue(s.info, seed)
            finally:
                await asyncio.to_thread(shutil.rmtree, seed, True)
        return {"ok": bool(s)}

    return attach_subtitles


def session_path(s) -> Path:
    """Caminho fictício (nunca existe em disco): só dá nome e extensão à sessão."""
    return Path("cinema-session") / s.sid / f"video{s.suffix}"


def session_row(s) -> dict:
    """Linha no formato da tabela `files`."""
    return {"id": s.sid, "path": str(session_path(s)), "parsed_title": s.info["title"], "episode": s.info["episode"],
            "season": s.info["season"], "grp": s.info["addon"], "resolution": "", "size": s.stream.get("size") or 0,
            "media_id": (s.info.get("anime") or {}).get("anilist_id"), "locked": 0, "score": None}


def session_src(s, port: int) -> UrlSrc:
    return UrlSrc(f"http://127.0.0.1:{port}/api/cinema/play/{s.sid}/raw", s.suffix)
