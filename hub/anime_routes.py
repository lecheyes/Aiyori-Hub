"""Addons Stremio como fonte extra de episódios na aba de Animes.

Só `stream` e `subtitles` são pedidos: o catálogo continua 100% AniList. Escopo `anime`, separado do Cinema."""
from __future__ import annotations

import logging
import re
import secrets
from difflib import SequenceMatcher

from fastapi import Body, FastAPI, HTTPException, Request

from . import anime_ids as idsmod
from . import audio_rank, cinema_settings, scanner, stream_tags
from .stremio import StremioClient, StremioError, norm_stream

log = logging.getLogger(__name__)
SCOPE = "anime"
RELEASE_LIKE = re.compile(r"\.(mkv|mp4)$|S\d{1,2}E\d{1,4}|^\[[^\]]+\]| - \d{1,4}\b", re.I)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) >= 3 and not w.isdigit()}


def titles_of(media: dict) -> list[str]:
    t = media.get("title") or {}
    return [x for x in (t.get("english"), t.get("romaji"), t.get("native"), *(media.get("synonyms") or [])) if x]


def related(stream: dict, titles: list[str]) -> bool:
    """Descarta só o que é claramente outra obra: nome de release sem nenhuma palavra em comum."""
    line = stream.get("filename") or (stream.get("title") or "").split("\n")[0]
    if not line or not (stream.get("filename") or RELEASE_LIKE.search(line)):
        return True
    name = (scanner.parse_release(line).title or "").casefold()
    words = _words(name)
    if not words:
        return True
    return any(words & _words(t) or SequenceMatcher(None, name, t.casefold()).ratio() >= 0.45 for t in titles)


def register(app: FastAPI, *, db, cfg, stremio: StremioClient, ids: idsmod.AnimeIds, tokens, max_tokens: int,
             require_loopback):
    """Registra as rotas e devolve `sources(media, episode)`."""

    def addon_list() -> dict:
        return {"addons": [stremio.public(a) for a in stremio.addons(scope=SCOPE)]}

    def known(aid: str) -> list[str]:
        have = [a["id"] for a in stremio.addons(scope=SCOPE)]
        if aid not in have:
            raise HTTPException(404, "addon desconhecido")
        return have

    @app.get("/api/anime/addons")
    async def anime_addons(request: Request):
        require_loopback(request)
        return addon_list()

    @app.post("/api/anime/addons")
    async def anime_addons_add(request: Request, body: dict = Body(...)):
        require_loopback(request)
        try:
            await stremio.install(str(body.get("url") or ""), scope=SCOPE)
        except (ValueError, StremioError) as e:
            raise HTTPException(400, str(e)) from e
        return addon_list()

    @app.patch("/api/anime/addons/{aid}")
    async def anime_addons_patch(request: Request, aid: str, body: dict = Body(...)):
        require_loopback(request)
        order = known(aid)
        if "enabled" in body:
            db.stremio_set_enabled(aid, bool(body["enabled"]))
        if body.get("move") in (-1, 1):
            i = order.index(aid)
            j = max(0, min(len(order) - 1, i + body["move"]))
            order[i], order[j] = order[j], order[i]
            db.stremio_reorder(order)
        return addon_list()

    @app.delete("/api/anime/addons/{aid}")
    async def anime_addons_delete(request: Request, aid: str):
        require_loopback(request)
        known(aid)
        db.stremio_delete(aid, SCOPE)
        return addon_list()

    def jobs(addons: list[dict], resource: str, cands: list) -> list[tuple[dict, str, str, str]]:
        out = []
        for a in addons:
            hit = idsmod.pick(a["manifest"], resource, cands)
            if hit:
                out.append((a, stremio.resource_url(a, resource, *hit), resource, hit))
        return out

    async def sources(media: dict, episode: int | None, audio_pref: str | None = None) -> dict:
        addons = stremio.addons(True, scope=SCOPE)
        empty = {"addons": [], "addon_count": len(addons)}
        movie = media.get("format") == "MOVIE"
        if not addons or (episode is None and not movie):
            return empty
        episode = None if movie else episode
        pref_audio = audio_rank.normalize_preference(
            audio_pref if audio_pref is not None else cfg().get("audio_preference")
        )
        mine = await ids.resolve(media["id"], media.get("idMal"))
        cands = idsmod.candidates(mine, episode, media.get("format") or "", media.get("episodes"))
        wanted = jobs(addons, "stream", cands)
        if not wanted:
            return empty
        titles = titles_of(media)
        name = titles[0] if titles else str(media["id"])
        label = name if episode is None else f"{name} - {episode:02d}"
        subs_jobs = jobs(addons, "subtitles", cands)

        async def find_subs() -> list[dict]:
            out = []
            for a, data, _, _ in await stremio._each([j[:3] for j in subs_jobs]):
                out += [{"url": s["url"], "lang": str(s.get("lang") or "")[:12], "addon": a["manifest"]["name"]}
                        for s in (data or {}).get("subtitles") or []
                        if isinstance(s, dict) and str(s.get("url") or "").startswith("http")]
            return out

        groups = []
        answers = await stremio._each([j[:3] for j in wanted])
        for (_, _, _, (mtype, vid)), (a, data, error, _) in zip(wanted, answers):
            found = [s for s in (norm_stream(x) for x in (data or {}).get("streams") or []) if s]
            found = [s for s in found if related(s, titles)][:80]
            addon, views = a["manifest"]["name"], []
            sorted_streams = cinema_settings.sort_streams(found, cfg()["cinema"] | {"preferred_audio": "any"})
            if pref_audio != "any":
                sorted_streams.sort(
                    key=lambda s: audio_rank.audio_bonus(
                        audio_rank.classify_audio(f"{s['name']} {s['title']} {s['filename']}")["audio_tags"],
                        pref_audio,
                    ),
                    reverse=True,
                )
            for s in sorted_streams:
                token = secrets.token_hex(10)
                ainfo = audio_rank.classify_audio(f"{s['name']} {s['title']} {s['filename']}")
                tokens[token] = {"stream": s, "mtype": mtype, "vid": vid, "title": label, "key": "", "season": None,
                                 "episode": episode, "addon": addon, "find_subs": find_subs,
                                 "anime": {"anilist_id": media["id"], "folder": name}}
                views.append({"token": token, "source_kind": "addon", "source": addon, "addon": addon, "kind": s["kind"],
                              "name": stream_tags.clean(s["name"]), "title": stream_tags.clean(s["title"]),
                              "filename": stream_tags.clean(s["filename"]), "size": s["size"],
                              "audio_tags": ainfo["audio_tags"], "audio_badge": ainfo["audio_badge"]})
            groups.append({"addon": addon, "error": error, "streams": views})
        while len(tokens) > max_tokens:
            tokens.popitem(last=False)
        return {"addons": groups, "addon_count": len(addons)}

    async def safe_sources(media: dict, episode: int | None, audio_pref: str | None = None) -> dict:
        try:
            return await sources(media, episode, audio_pref=audio_pref)
        except Exception:  # noqa: BLE001 — addons são extra: nunca derrubam os Providers
            log.exception("fontes de addons de anime")
            return {"addons": [], "addon_count": 0}

    return safe_sources
