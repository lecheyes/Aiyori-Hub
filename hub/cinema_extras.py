"""Elenco, relacionados e recomendações de um filme/série do Cinema.

Com chave do TMDB usa créditos, coleção e recomendações; sem ela (ou se falhar) usa só os addons (Cinemeta):
elenco por nome, franquia pelo título e recomendações pelos mesmos gêneros."""
from __future__ import annotations

import logging
import re

from .stremio import StremioClient
from .tmdb import IMG_POSTER, TTL_DETAILS, TMDBClient, TMDBError, _img

log = logging.getLogger(__name__)
MAX_CAST, MAX_RELATED, MAX_RECS, MAIN_ORDER = 20, 20, 16, 5
MAX_FRANCHISE = 8   # busca por título é palpite: poucos e só com pôster


def _person(name: str, character: str = "", image: str | None = None, role: str = "") -> dict:
    return {"name": character or name, "actor": name if character else "", "image": image or "", "role": role}


def _tmdb_item(raw: dict, mtype: str, relation: str = "") -> dict | None:
    title = raw.get("title") or raw.get("name")
    if not isinstance(raw.get("id"), int) or not title:
        return None
    year = str(raw.get("release_date") or raw.get("first_air_date") or "")[:4]
    score = raw.get("vote_average")
    return {"id": f"tmdb-{raw['id']}", "type": mtype, "title": str(title)[:200], "year": int(year) if year.isdigit() else None,
            "poster": _img(raw.get("poster_path"), IMG_POSTER) or "", "relation": relation,
            "score": f"{score:.1f}" if isinstance(score, (int, float)) and score else ""}


def _addon_item(raw: dict, relation: str = "") -> dict:
    return {"id": raw["id"], "type": raw["type"], "title": raw["title"], "year": raw.get("year"),
            "poster": raw.get("poster") or "", "score": raw.get("rating") or "", "relation": relation}


def _dedupe_items(items: list[dict], mtype: str, limit: int, prefer_poster: bool = False) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    ordered = sorted(items, key=lambda x: 0 if x.get("poster") else 1) if prefer_poster else items
    for item in ordered:
        if not item or item.get("type") != mtype:
            continue
        iid = str(item.get("id") or "")
        tkey = str(item.get("title") or "").strip().casefold()
        if not iid or iid in seen_ids or (tkey and tkey in seen_titles):
            continue
        seen_ids.add(iid)
        if tkey:
            seen_titles.add(tkey)
        out.append(item)
        if len(out) >= limit:
            break
    return out


async def _from_tmdb(tmdb: TMDBClient, mtype: str, imdb: str, lang: str) -> dict:
    kind = "tv" if mtype == "series" else "movie"
    found, _ = await tmdb._cached_get(f"find:{imdb}", f"/find/{imdb}", {"external_source": "imdb_id"}, TTL_DETAILS)
    hits = (found or {}).get(f"{kind}_results") or []
    if not hits:
        return {}
    tid = int(hits[0]["id"])
    data, _ = await tmdb._cached_get(f"extras:{kind}:{tid}:{lang}", f"/{kind}/{tid}",
                                     {"language": lang, "append_to_response": "credits,recommendations,similar"}, TTL_DETAILS)
    credits = data.get("credits") or {}
    cast = []
    seen_cast: set[str] = set()
    for i, c in enumerate((credits.get("cast") or [])[:MAX_CAST]):
        name = str(c.get("name") or "").strip()
        if name:
            seen_cast.add(name.casefold())
            cast.append(_person(name, str(c.get("character") or ""), _img(c.get("profile_path"), IMG_POSTER),
                                "MAIN" if i < MAIN_ORDER else "SUPPORTING"))
    directors = 0
    for c in credits.get("crew") or []:
        if directors >= 2 or len(cast) >= MAX_CAST:
            break
        if c.get("job") == "Director" and c.get("name"):
            name = str(c["name"]).strip()
            if name and name.casefold() not in seen_cast:
                seen_cast.add(name.casefold())
                cast.append(_person(name, "", _img(c.get("profile_path"), IMG_POSTER), "DIRECTOR"))
                directors += 1
    related = []
    collection = data.get("belongs_to_collection")
    if collection and collection.get("id"):
        cid = int(collection["id"])
        try:
            parts, _ = await tmdb._cached_get(f"collection:{cid}:{lang}", f"/collection/{cid}", {"language": lang}, TTL_DETAILS)
            ordered = sorted(parts.get("parts") or [], key=lambda p: str(p.get("release_date") or "9999"))
            raw_rel = [i for i in (_tmdb_item(p, mtype, "collection") for p in ordered if p.get("id") != tid) if i]
            related = _dedupe_items(raw_rel, mtype, MAX_RELATED)
        except TMDBError:
            pass
    pool = ((data.get("recommendations") or {}).get("results") or []) or ((data.get("similar") or {}).get("results") or [])
    skip = {r["id"] for r in related} | {f"tmdb-{tid}"}
    raw_recs = [i for i in (_tmdb_item(p, mtype) for p in pool) if i and i["id"] not in skip]
    recs = _dedupe_items(raw_recs, mtype, MAX_RECS, prefer_poster=any(i.get("poster") for i in raw_recs))
    return {"cast": cast, "related": related, "recommendations": recs}


def _franchise_base(title: str) -> str:
    base = re.split(r"\s*[:–—]\s+|\s+-\s+", title)[0]
    return re.sub(r"\s+(?:part\s+)?(?:\d{1,2}|[IVX]{1,4})$", "", base, flags=re.I).strip()


async def _franchise(stremio: StremioClient, meta: dict, mtype: str) -> list[dict]:
    base = _franchise_base(meta["title"])
    if len(base) < 4:
        return []
    # 1 palavra exige marcador de sequência (evita "Dunes of Joy"); títulos compostos aceitam subtítulo ("The Matrix Reloaded")
    suffix = r"(?:$|\s*[:–—-]|\s+\w)" if len(base.split()) >= 2 else r"(?:$|\s*[:–—]|\s+-\s|\s+(?:part\b|\d{1,2}\b|[IVX]{1,4}\b))"
    same = re.compile(rf"{re.escape(base)}{suffix}", re.I)
    found = (await stremio.search(base, mtype))["items"]
    hits = [i for i in found
            if i["id"] != meta["id"] and i["type"] == mtype and i.get("poster") and same.match(i["title"])]
    ordered = sorted(hits, key=lambda i: i.get("year") or 9999)
    return _dedupe_items([_addon_item(i, "franchise") for i in ordered], mtype, MAX_FRANCHISE)


async def _by_genre(stremio: StremioClient, meta: dict, mtype: str, skip: set[str]) -> list[dict]:
    genres = meta.get("genres") or []
    pool: dict[str, dict] = {}
    for genre in genres[:2]:
        for i in (await stremio.discover(mtype, "", genre))["items"]:
            if i["id"] != meta["id"] and i["type"] == mtype and i["id"] not in skip:
                pool.setdefault(i["id"], i)
    ranked = sorted(pool.values(), key=lambda i: (0 if i.get("poster") else 1,
                                                 -len(set(i.get("genres") or []) & set(genres))))
    return _dedupe_items([_addon_item(i) for i in ranked], mtype, MAX_RECS)


async def extras(tmdb: TMDBClient, stremio: StremioClient, mtype: str, vid: str, lang: str,
                 meta: dict | None = None) -> dict:
    out: dict = {}
    if tmdb.is_configured() and re.fullmatch(r"tt\d+", vid):
        try:
            out = await _from_tmdb(tmdb, mtype, vid, lang)
        except Exception as e:  # noqa: BLE001 — TMDB é opcional: cai no Cinemeta
            log.warning("extras do TMDB indisponíveis: %s", type(e).__name__)
    if out.get("cast") and out.get("related") and out.get("recommendations"):
        return {"cast": out.get("cast") or [], "related": out.get("related") or [],
                "recommendations": out.get("recommendations") or []}
    if meta is None:
        meta = (await stremio.meta(mtype, vid))["item"]
    if not meta:
        return {"cast": [], "related": [], "recommendations": [], **out}
    if not out.get("cast"):
        out["cast"] = [_person(c["name"], c["character"], c["image"], c["role"]) for c in meta.get("credits") or []] \
            or [_person(n, role="CAST") for n in meta.get("cast") or []] + [_person(n, role="DIRECTOR") for n in meta.get("director") or []]
    for key, build in (("related", lambda: _franchise(stremio, meta, mtype)),
                       ("recommendations", lambda: _by_genre(stremio, meta, mtype, {r["id"] for r in out.get("related") or []}))):
        if not out.get(key):
            try:
                out[key] = await build()
            except Exception as e:  # noqa: BLE001 — seção opcional
                log.warning("extras %s: %s", key, type(e).__name__)
                out[key] = []
    return {"cast": out.get("cast") or [], "related": out.get("related") or [],
            "recommendations": out.get("recommendations") or []}
