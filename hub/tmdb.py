"""Cliente assíncrono TMDB API v3 com cache SQLite e Stale-While-Revalidate."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

import httpx
from .httpclient import async_client

from .db import Database
from .imghosts import safe_img

log = logging.getLogger("hub.tmdb")

BASE = "https://api.themoviedb.org/3"
IMG_POSTER = "https://image.tmdb.org/t/p/w500"
IMG_BACKDROP = "https://image.tmdb.org/t/p/w1280"
IMG_STILL = "https://image.tmdb.org/t/p/w500"
TTL_LIST = 3600.0
TTL_DETAILS = 21600.0

_LANG_MAP = {
    "pt-BR": "pt-BR",
    "pt": "pt-BR",
    "en": "en-US",
    "es": "es-ES",
    "ja": "ja-JP",
}


class TMDBError(RuntimeError):
    pass


class TMDBNotConfigured(TMDBError):
    pass


def _norm_lang(lang: str | None) -> str:
    return _LANG_MAP.get((lang or "").strip(), "pt-BR")


def _year_of(date_str: str | None) -> int | None:
    if not date_str or len(date_str) < 4:
        return None
    head = date_str[:4]
    return int(head) if head.isdigit() else None


def _img(path: str | None, base: str) -> str | None:
    if not path or not isinstance(path, str):
        return None
    clean = path if path.startswith("/") else f"/{path}"
    return safe_img(f"{base}{clean}")


def _alt_titles(raw: dict) -> list[str]:
    alt = raw.get("alternative_titles") or {}
    rows = alt.get("titles") or alt.get("results") or []
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        t = str(row.get("title") or "").strip()
        if t and t.casefold() not in seen:
            seen.add(t.casefold())
            out.append(t)
    return out


class TMDBClient:
    """Cliente TMDB API v3: aceita API Key v3 ou Bearer Read Access Token."""

    def __init__(self, db: Database, key_getter: Callable[[], str],
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 8.0):
        self.db = db
        self._key_getter = key_getter
        self._transport = transport
        self._timeout = timeout
        self._refreshing: set[str] = set()
        self._bg_tasks: set[asyncio.Task] = set()

    def is_configured(self) -> bool:
        return bool((self._key_getter() or "").strip())

    def _spawn_refresh(self, key: str, coro_factory) -> None:
        if key in self._refreshing:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refreshing.add(key)

        async def _runner() -> None:
            try:
                await coro_factory()
            except (httpx.HTTPError, ValueError, KeyError, TMDBError, asyncio.CancelledError):
                pass
            except Exception:  # noqa: BLE001 — refresh em background não pode derrubar o loop
                log.debug("tmdb background refresh failed for %s", key, exc_info=True)
            finally:
                self._refreshing.discard(key)

        task = loop.create_task(_runner())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def close(self) -> None:
        for t in list(self._bg_tasks):
            if not t.done():
                t.cancel()
        for t in list(self._bg_tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._bg_tasks.clear()
        self._refreshing.clear()

    @staticmethod
    def _auth(key: str) -> tuple[dict, dict]:
        clean = (key or "").strip()
        if not clean:
            raise TMDBNotConfigured("TMDB API Key não configurada")
        if clean.startswith("eyJ") or len(clean) > 45:
            return {"Authorization": f"Bearer {clean}", "Accept": "application/json"}, {}
        return {"Accept": "application/json"}, {"api_key": clean}

    async def _get_json(self, path: str, params: dict | None = None, key_override: str | None = None) -> dict:
        key = key_override if key_override is not None else (self._key_getter() or "")
        headers, auth_params = self._auth(key)
        merged = {**(params or {}), **auth_params}
        url = f"{BASE}{path}"
        try:
            async with async_client(transport=self._transport, timeout=self._timeout) as c:
                r = await c.get(url, params=merged, headers=headers)
        except httpx.HTTPError as e:
            raise TMDBError(f"falha de rede no TMDB ({e.__class__.__name__})") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code == 401:
            raise TMDBError("chave do TMDB inválida ou não autorizada")
        if r.status_code == 404:
            raise TMDBError("título não encontrado no TMDB")
        if r.status_code != 200:
            msg = body.get("status_message") or f"HTTP {r.status_code}"
            raise TMDBError(f"erro do TMDB: {msg}")
        return body

    async def _cached_get(self, cache_key: str, path: str, params: dict, ttl: float) -> tuple[dict, bool]:
        fresh = self.db.tmdb_cache_get(cache_key, ttl)
        if fresh is not None:
            return fresh, False
        stale = self.db.tmdb_cache_get(cache_key)
        if stale is not None:
            async def _refresh() -> None:
                data = await self._get_json(path, params)
                self.db.tmdb_cache_put(cache_key, data)
            self._spawn_refresh(cache_key, _refresh)
            return stale, True
        data = await self._get_json(path, params)
        self.db.tmdb_cache_put(cache_key, data)
        return data, False

    @staticmethod
    def norm_item(raw: dict, fallback_type: str = "") -> dict | None:
        mtype = raw.get("media_type") or fallback_type
        if mtype not in ("movie", "tv"):
            return None
        tid = raw.get("id")
        if not tid:
            return None
        title = raw.get("title") or raw.get("name") or raw.get("original_title") or raw.get("original_name") or ""
        orig = raw.get("original_title") or raw.get("original_name") or title
        date = raw.get("release_date") or raw.get("first_air_date") or ""
        return {
            "id": int(tid),
            "tmdb_key": f"{mtype}:{int(tid)}",
            "media_type": mtype,
            "title": str(title).strip(),
            "original_title": str(orig).strip(),
            "year": _year_of(date),
            "release_date": date,
            "overview": str(raw.get("overview") or "").strip(),
            "poster": _img(raw.get("poster_path"), IMG_POSTER),
            "backdrop": _img(raw.get("backdrop_path"), IMG_BACKDROP),
            "vote_average": round(float(raw.get("vote_average") or 0), 1),
            "popularity": float(raw.get("popularity") or 0),
        }

    @classmethod
    def norm_details(cls, raw: dict, media_type: str) -> dict:
        base = cls.norm_item(raw, fallback_type=media_type) or {
            "id": int(raw["id"]),
            "tmdb_key": f"{media_type}:{int(raw['id'])}",
            "media_type": media_type,
            "title": "",
            "original_title": "",
            "year": None,
            "release_date": "",
            "overview": "",
            "poster": None,
            "backdrop": None,
            "vote_average": 0.0,
            "popularity": 0.0,
        }
        ext = raw.get("external_ids") or {}
        imdb_id = str(ext.get("imdb_id") or raw.get("imdb_id") or "").strip() or None
        runtime = raw.get("runtime")
        if not runtime and isinstance(raw.get("episode_run_time"), list) and raw["episode_run_time"]:
            runtime = raw["episode_run_time"][0]
        seasons = []
        if media_type == "tv":
            for s in raw.get("seasons") or []:
                if not isinstance(s, dict):
                    continue
                snum = s.get("season_number")
                if snum is None:
                    continue
                seasons.append({
                    "season_number": int(snum),
                    "name": str(s.get("name") or f"Temporada {snum}").strip(),
                    "episode_count": int(s.get("episode_count") or 0),
                    "air_date": s.get("air_date") or "",
                    "poster": _img(s.get("poster_path"), IMG_POSTER),
                    "overview": str(s.get("overview") or "").strip(),
                })
            seasons.sort(key=lambda x: (x["season_number"] == 0, x["season_number"]))
        return {
            **base,
            "imdb_id": imdb_id,
            "alternative_titles": _alt_titles(raw),
            "genres": [str(g.get("name") or "").strip() for g in (raw.get("genres") or []) if g.get("name")],
            "runtime": int(runtime) if runtime else None,
            "status": str(raw.get("status") or "").strip(),
            "tagline": str(raw.get("tagline") or "").strip(),
            "number_of_seasons": raw.get("number_of_seasons"),
            "number_of_episodes": raw.get("number_of_episodes"),
            "seasons": seasons,
        }

    @staticmethod
    def norm_season(raw: dict, tmdb_id: int, season_number: int) -> dict:
        eps = []
        for ep in raw.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            num = ep.get("episode_number")
            if num is None:
                continue
            eps.append({
                "episode_number": int(num),
                "season_number": int(ep.get("season_number") if ep.get("season_number") is not None else season_number),
                "name": str(ep.get("name") or f"Episódio {num}").strip(),
                "overview": str(ep.get("overview") or "").strip(),
                "air_date": ep.get("air_date") or "",
                "runtime": ep.get("runtime"),
                "still": _img(ep.get("still_path"), IMG_STILL),
                "vote_average": round(float(ep.get("vote_average") or 0), 1),
            })
        eps.sort(key=lambda x: x["episode_number"])
        return {
            "tmdb_id": int(tmdb_id),
            "season_number": int(season_number),
            "name": str(raw.get("name") or f"Temporada {season_number}").strip(),
            "overview": str(raw.get("overview") or "").strip(),
            "air_date": raw.get("air_date") or "",
            "poster": _img(raw.get("poster_path"), IMG_POSTER),
            "episodes": eps,
        }

    async def trending(self, media_type: str = "all", page: int = 1, lang: str = "pt-BR") -> dict:
        if not self.is_configured():
            return {"configured": False, "items": [], "page": 1, "total_pages": 0, "stale": False}
        mtype = media_type if media_type in ("all", "movie", "tv") else "all"
        p = max(1, min(int(page or 1), 20))
        lg = _norm_lang(lang)
        raw, stale = await self._cached_get(
            f"trend:{mtype}:{p}:{lg}",
            f"/trending/{mtype}/week",
            {"language": lg, "page": p},
            TTL_LIST,
        )
        items = [x for x in (self.norm_item(r, mtype if mtype != "all" else "") for r in raw.get("results") or []) if x]
        return {"configured": True, "items": items, "page": int(raw.get("page") or p),
                "total_pages": int(raw.get("total_pages") or 1), "stale": stale}

    async def search(self, query: str, media_type: str = "multi", page: int = 1, lang: str = "pt-BR") -> dict:
        if not self.is_configured():
            return {"configured": False, "items": [], "page": 1, "total_pages": 0, "stale": False}
        q = (query or "").strip()
        if not q:
            return await self.trending("all" if media_type == "multi" else media_type, page, lang)
        mtype = media_type if media_type in ("multi", "movie", "tv") else "multi"
        p = max(1, min(int(page or 1), 20))
        lg = _norm_lang(lang)
        raw, stale = await self._cached_get(
            f"search:{mtype}:{p}:{lg}:{q.casefold()}",
            f"/search/{mtype}",
            {"query": q, "language": lg, "page": p, "include_adult": "false"},
            TTL_LIST,
        )
        fb = "" if mtype == "multi" else mtype
        items = [x for x in (self.norm_item(r, fb) for r in raw.get("results") or []) if x]
        return {"configured": True, "items": items, "page": int(raw.get("page") or p),
                "total_pages": int(raw.get("total_pages") or 1), "stale": stale}

    async def details(self, media_type: str, tmdb_id: int, lang: str = "pt-BR") -> dict:
        if media_type not in ("movie", "tv"):
            raise ValueError("media_type deve ser movie ou tv")
        if not self.is_configured():
            cached = self.db.tmdb_media_get(f"{media_type}:{int(tmdb_id)}")
            if cached:
                return {"configured": False, "item": cached, "stale": True}
            return {"configured": False, "item": None, "stale": False}
        lg = _norm_lang(lang)
        tid = int(tmdb_id)
        raw, stale = await self._cached_get(
            f"det:{media_type}:{tid}:{lg}",
            f"/{media_type}/{tid}",
            {"language": lg, "append_to_response": "external_ids,alternative_titles"},
            TTL_DETAILS,
        )
        item = self.norm_details(raw, media_type)
        self.db.tmdb_media_upsert(item)
        return {"configured": True, "item": item, "stale": stale}

    async def season_details(self, tmdb_id: int, season_number: int, lang: str = "pt-BR") -> dict:
        if not self.is_configured():
            return {"configured": False, "season": None, "stale": False}
        tid = int(tmdb_id)
        snum = int(season_number)
        lg = _norm_lang(lang)
        raw, stale = await self._cached_get(
            f"season:{tid}:{snum}:{lg}",
            f"/tv/{tid}/season/{snum}",
            {"language": lg},
            TTL_DETAILS,
        )
        return {"configured": True, "season": self.norm_season(raw, tid, snum), "stale": stale}

    async def test_key(self, raw_key: str | None = None) -> dict:
        key = (raw_key if raw_key is not None else self._key_getter()) or ""
        t0 = time.perf_counter()
        try:
            await self._get_json("/configuration", key_override=key)
            ms = int((time.perf_counter() - t0) * 1000)
            return {"ok": True, "latency_ms": ms}
        except TMDBError as e:
            return {"ok": False, "error": str(e)}
