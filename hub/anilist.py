"""Cliente GraphQL público do AniList (sem chave) com cache em SQLite."""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import time
from datetime import datetime, timezone

import httpx
from .httpclient import async_client

from .db import Database
from .imghosts import safe_img

log = logging.getLogger("aiyori.anilist")

ENDPOINT = "https://graphql.anilist.co"
TTL = 6 * 3600
DETAILS_TTL = 30 * 60
SCHEDULE_TTL = 15 * 60
DISCOVER_TTL = 5 * 60
RATE_LIMIT_FALLBACK = 60.0     # 429 sem Retry-After utilizável (janela do AniList: 1 min)
RATE_LIMIT_MAX = 300.0         # teto: um cabeçalho absurdo não pode deixar o Hub mudo por horas
DISCOVER_SORTS = ("SCORE_DESC", "TRENDING_DESC", "POPULARITY_DESC", "START_DATE_DESC", "SEARCH_MATCH")
DISCOVER_FORMATS = ("TV", "TV_SHORT", "MOVIE", "OVA", "ONA", "SPECIAL", "MUSIC")
DISCOVER_SEASONS = ("WINTER", "SPRING", "SUMMER", "FALL")
DISCOVER_STATUSES = ("RELEASING", "FINISHED", "NOT_YET_RELEASED", "CANCELLED", "HIATUS")

MEDIA_FIELDS = """
id idMal format status episodes duration season seasonYear averageScore popularity
genres synonyms isAdult
title { romaji english native }
coverImage { extraLarge large color }
bannerImage
description(asHtml: false)
nextAiringEpisode { episode airingAt }
"""

Q_TRENDING = f"""query ($page:Int,$per:Int) {{ Page(page:$page, perPage:$per) {{
  media(type: ANIME, sort: TRENDING_DESC, isAdult: false) {{ {MEDIA_FIELDS} }} }} }}"""
Q_POPULAR_SEASON = f"""query ($season:MediaSeason,$year:Int,$per:Int) {{ Page(perPage:$per) {{
  media(type: ANIME, season:$season, seasonYear:$year, sort: POPULARITY_DESC, isAdult:false) {{ {MEDIA_FIELDS} }} }} }}"""
Q_SEARCH = f"""query ($q:String,$per:Int) {{ Page(perPage:$per) {{
  media(type: ANIME, search:$q, sort: SEARCH_MATCH, isAdult:false) {{ {MEDIA_FIELDS} }} }} }}"""
Q_DETAILS = f"""query ($id:Int) {{ Media(id:$id, type: ANIME) {{ {MEDIA_FIELDS}
  studios(isMain:true) {{ nodes {{ name }} }}
  relations {{ edges {{ relationType node {{ id type format season seasonYear averageScore episodes
    title {{ romaji english }} coverImage {{ large }} }} }} }}
  recommendations(perPage: 14, sort: RATING_DESC) {{ nodes {{ mediaRecommendation {{
    id format season seasonYear averageScore episodes title {{ romaji english }} coverImage {{ large }} }} }} }}
  characters(sort: [ROLE, RELEVANCE], perPage: 15) {{ edges {{ role node {{ id age name {{ full }} image {{ large medium }} }} }} }}
  streamingEpisodes {{ title thumbnail }}
}} }}"""
Q_USER_LIST = f"""query ($name:String) {{ MediaListCollection(userName:$name, type: ANIME) {{
  lists {{ name status entries {{ status progress score media {{ {MEDIA_FIELDS} }} }} }} }} }}"""
Q_SCHEDULE = """query ($start:Int,$end:Int,$page:Int,$per:Int) { Page(page:$page, perPage:$per) {
  pageInfo { hasNextPage currentPage }
  airingSchedules(airingAt_greater:$start, airingAt_lesser:$end, sort:TIME) {
    id episode airingAt
    media { id format status episodes averageScore isAdult
      title { romaji english native }
      coverImage { extraLarge large color } }
  } } }"""
Q_DISCOVER = f"""query ($page:Int,$per:Int,$search:String,$sort:[MediaSort],$genre:String,$format:MediaFormat,
       $season:MediaSeason,$seasonYear:Int,$status:MediaStatus,$minScore:Int,$isAdult:Boolean) {{
  Page(page:$page, perPage:$per) {{
    pageInfo {{ total currentPage lastPage hasNextPage perPage }}
    media(type:ANIME, search:$search, sort:$sort, genre:$genre, format:$format, season:$season,
          seasonYear:$seasonYear, status:$status, averageScore_greater:$minScore, isAdult:$isAdult) {{
      {MEDIA_FIELDS}
    }}
  }}
}}"""


class AniListError(RuntimeError):
    pass


class AniListRateLimitError(AniListError):
    def __init__(self, retry_after: float):
        self.retry_after = retry_after
        super().__init__(f"limite de requisições do AniList atingido — tente de novo em {max(1, round(retry_after))} s")


def _retry_after_secs(raw: str | None) -> float:
    try:
        secs = float(str(raw).strip())
    except ValueError:
        return RATE_LIMIT_FALLBACK
    if not secs > 0:                    # negativo, zero ou NaN
        return RATE_LIMIT_FALLBACK
    return max(1.0, min(RATE_LIMIT_MAX, secs))


class AniList:
    def __init__(self, db: Database, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 8.0):
        self.db = db
        self._transport = transport
        self._timeout = timeout
        self._mem_cache: dict[str, tuple[float, object]] = {}
        self._refreshing: set[str] = set()
        self._bg_tasks: set[asyncio.Task] = set()
        self._inflight: dict[str, asyncio.Task] = {}
        self._blocked_until = 0.0       # monotonic(); compartilhado por todas as consultas desta instância

    def rate_limit_left(self) -> float:
        return max(0.0, self._blocked_until - time.monotonic())

    def _spawn_refresh(self, key: str, coro_factory) -> None:
        """Dispara no máximo 1 atualização em background por chave (Stale-While-Revalidate)."""
        if key in self._refreshing or self.rate_limit_left():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refreshing.add(key)

        async def _runner() -> None:
            try:
                await coro_factory()
            except (httpx.HTTPError, ValueError, KeyError, AniListError, asyncio.CancelledError):
                pass
            except Exception:  # noqa: BLE001 — refresh em background não pode derrubar o loop
                log.debug("anilist background refresh failed for %s", key, exc_info=True)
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
        self._inflight.clear()

    async def _single_flight(self, key: str, factory):
        """Pedidos simultâneos da mesma chave sem cache compartilham uma única ida à rede."""
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.get_running_loop().create_task(factory())
            self._inflight[key] = task
            self._bg_tasks.add(task)

            def _done(t: asyncio.Task) -> None:
                self._bg_tasks.discard(t)
                if self._inflight.get(key) is t:
                    del self._inflight[key]
                if not t.cancelled():
                    t.exception()   # marca como lida mesmo se quem pediu já desistiu

            task.add_done_callback(_done)
        return await asyncio.shield(task)   # cancelar um pedido não derruba os outros

    def _mem_get(self, key: str, ttl: float):
        hit = self._mem_cache.get(key)
        if hit and (time.monotonic() - hit[0]) < ttl:
            return hit[1]
        return None

    def _mem_put(self, key: str, value: object) -> None:
        if len(self._mem_cache) >= 128:
            oldest = min(self._mem_cache.items(), key=lambda kv: kv[1][0])[0]
            self._mem_cache.pop(oldest, None)
        self._mem_cache[key] = (time.monotonic(), value)

    async def _post_graphql(self, query: str, variables: dict) -> dict:
        left = self.rate_limit_left()
        if left:
            raise AniListRateLimitError(left)
        async with async_client(transport=self._transport, timeout=self._timeout) as c:
            r = await c.post(ENDPOINT, json={"query": query, "variables": variables},
                             headers={"Accept": "application/json"})
        if r.status_code == 429:        # antes do json(): o corpo pode ser texto puro
            wait = _retry_after_secs(r.headers.get("retry-after"))
            self._blocked_until = max(self._blocked_until, time.monotonic() + wait)
            raise AniListRateLimitError(wait)
        body = r.json()
        if r.status_code != 200 or body.get("errors"):
            msg = (body.get("errors") or [{}])[0].get("message") or f"HTTP {r.status_code}"
            raise AniListError(msg)
        return body["data"]

    async def _query(self, query: str, variables: dict, cache_key: str, ttl: float = TTL):
        """Cache fresco → SWR (cache vencido imediato + refresh) → rede → AniListError."""
        fresh = self.db.cache_get(cache_key, ttl)
        if fresh is not None:
            return fresh, False
        stale = self.db.cache_get(cache_key)
        if stale is not None:
            async def _refresh():
                data = await self._post_graphql(query, variables)
                self.db.cache_put(cache_key, data)
            self._spawn_refresh(cache_key, _refresh)
            return stale, True
        async def _fetch():
            try:
                data = await self._post_graphql(query, variables)
            except (httpx.HTTPError, ValueError, KeyError, AniListError) as e:
                if isinstance(e, AniListError):
                    raise
                raise AniListError(str(e) or e.__class__.__name__) from e
            self.db.cache_put(cache_key, data)
            return data

        return await self._single_flight(cache_key, _fetch), False

    @staticmethod
    def _key(kind: str, variables: dict) -> str:
        h = hashlib.sha1(json.dumps(variables, sort_keys=True).encode()).hexdigest()[:16]
        return f"{kind}:{h}"

    def _remember(self, items: list[dict]) -> list[dict]:
        for m in items:
            self.db.media_put(m)
        return items

    async def trending(self, per: int = 24) -> tuple[list[dict], bool]:
        v = {"page": 1, "per": per}
        data, stale = await self._query(Q_TRENDING, v, self._key("trending", v), ttl=3600)
        return self._remember(data["Page"]["media"]), stale

    async def season(self, season: str, year: int, per: int = 24) -> tuple[list[dict], bool]:
        v = {"season": season.upper(), "year": int(year), "per": per}
        data, stale = await self._query(Q_POPULAR_SEASON, v, self._key("season", v))
        return self._remember(data["Page"]["media"]), stale

    async def search(self, q: str, per: int = 20) -> tuple[list[dict], bool]:
        q = (q or "").strip()[:120]
        if not q:
            return [], False
        v = {"q": q, "per": per}
        data, stale = await self._query(Q_SEARCH, v, self._key("search", v), ttl=24 * 3600)
        return self._remember(data["Page"]["media"]), stale

    @staticmethod
    def _clean_details(media: dict) -> dict:
        """Só URLs de imagem de hosts confiáveis (CSP) nos blocos ricos da obra."""
        for e in (media.get("characters") or {}).get("edges") or []:
            img = (e.get("node") or {}).get("image")
            if isinstance(img, dict):
                img["medium"] = safe_img(img.get("medium"))
                img["large"] = safe_img(img.get("large"))
                img["url"] = img["large"] or img["medium"]   # alta resolução primeiro, sem requisição extra
        for s in media.get("streamingEpisodes") or []:
            s["thumbnail"] = safe_img(s.get("thumbnail"))
        return media

    async def details(self, media_id: int) -> tuple[dict, bool]:
        v = {"id": int(media_id)}
        mem_key = f"details:{int(media_id)}"
        cached = self._mem_get(mem_key, DETAILS_TTL)
        if cached is not None:
            return cached, False
        # "media3": a query passou a trazer image.large dos personagens; cache antigo (só medium) não é reaproveitado
        data, stale = await self._query(Q_DETAILS, v, self._key("media3", v))
        media = self._clean_details(data["Media"])
        self.db.media_put(media)
        if not stale:
            self._mem_put(mem_key, media)
        return media, stale

    async def user_list(self, name: str) -> tuple[list[dict], bool]:
        """Listas públicas de um usuário: [{name, status, entries:[{status, progress, media}]}]."""
        v = {"name": (name or "").strip()[:60]}
        if not v["name"]:
            return [], False
        data, stale = await self._query(Q_USER_LIST, v, self._key("user", v), ttl=900)
        lists = (data.get("MediaListCollection") or {}).get("lists") or []
        for lst in lists:
            self._remember([e["media"] for e in lst.get("entries") or []])
        return lists, stale

    async def _fetch_schedule(self, year: int, month: int, mem_key: str) -> list[dict]:
        start_dt = datetime(year, month, 1, tzinfo=timezone.utc)
        last_day = calendar.monthrange(year, month)[1]
        end_dt = datetime(year, month, last_day, 23, 59, 59, tzinfo=timezone.utc)
        start_ts = int(start_dt.timestamp()) - 86400
        end_ts = int(end_dt.timestamp()) + 86400
        items: list[dict] = []
        try:
            for page in range(1, 7):
                data = await self._post_graphql(Q_SCHEDULE, {"start": start_ts, "end": end_ts, "page": page, "per": 50})
                pg = data.get("Page") or {}
                rows = pg.get("airingSchedules") or []
                if not rows:
                    break
                for row in rows:
                    media = row.get("media") or {}
                    if media.get("isAdult"):
                        continue
                    items.append(row)
                if not (pg.get("pageInfo") or {}).get("hasNextPage"):
                    break
        except (httpx.HTTPError, ValueError, KeyError, AniListError) as e:
            if isinstance(e, AniListError):
                raise
            raise AniListError(str(e) or e.__class__.__name__) from e
        self._remember([r["media"] for r in items if r.get("media")])
        self._mem_put(mem_key, items)
        self.db.cache_put(mem_key, items)
        return items

    async def schedule(self, year: int, month: int) -> tuple[list[dict], bool]:
        """Calendário mensal com RAM + SQLite e Stale-While-Revalidate (devolve na hora se houver cache)."""
        year, month = int(year), int(month)
        if not (1970 <= year <= 2100 and 1 <= month <= 12):
            raise ValueError("ano/mês inválido")
        mem_key = f"sched:{year:04d}-{month:02d}"
        cached = self._mem_get(mem_key, SCHEDULE_TTL)
        if cached is not None:
            return cached, True
        fresh = self.db.cache_get(mem_key, SCHEDULE_TTL)
        if fresh is not None:
            self._mem_put(mem_key, fresh)
            return fresh, True
        stale = self.db.cache_get(mem_key)
        if stale is not None:
            self._spawn_refresh(mem_key, lambda: self._fetch_schedule(year, month, mem_key))
            return stale, True
        items = await self._single_flight(mem_key, lambda: self._fetch_schedule(year, month, mem_key))
        return items, False

    async def _fetch_discover_filtered(self, variables: dict, page: int, cache_key: str) -> dict:
        try:
            data = await self._post_graphql(Q_DISCOVER, variables)
            pg = data.get("Page") or {}
            info = pg.get("pageInfo") or {}
            items = self._remember(pg.get("media") or [])
            res = {"items": items, "page": int(info.get("currentPage") or page),
                   "has_next": bool(info.get("hasNextPage")), "total": int(info.get("total") or len(items))}
        except (httpx.HTTPError, ValueError, KeyError, AniListError) as e:
            if isinstance(e, AniListError):
                raise
            raise AniListError(str(e) or e.__class__.__name__) from e
        self._mem_put(cache_key, res)
        self.db.cache_put(cache_key, res)
        return res

    async def discover_filtered(self, *, q: str = "", sort: str = "TRENDING_DESC", genre: str = "",
                                fmt: str = "", season: str = "", year: int | None = None,
                                status: str = "", min_score: int | None = None, adult: bool = False,
                                page: int = 1, per_page: int = 24) -> tuple[dict, bool, bool]:
        """Busca/descoberta avançada com filtros GraphQL, RAM + SQLite e SWR (5 min)."""
        q_clean = (q or "").strip()[:120]
        variables: dict = {"page": int(page), "per": int(per_page), "sort": [sort], "isAdult": bool(adult)}
        if q_clean:
            variables["search"] = q_clean
        if genre:
            variables["genre"] = genre.strip()[:40]
        if fmt:
            variables["format"] = fmt
        if season:
            variables["season"] = season
        if year is not None:
            variables["seasonYear"] = int(year)
        if status:
            variables["status"] = status
        if min_score is not None and int(min_score) > 0:
            variables["minScore"] = max(0, int(min_score) - 1)
        cache_key = self._key("disc_f", variables)
        cached = self._mem_get(cache_key, DISCOVER_TTL)
        if cached is not None:
            return cached, True, False
        fresh = self.db.cache_get(cache_key, DISCOVER_TTL)
        if fresh is not None:
            self._mem_put(cache_key, fresh)
            return fresh, True, False
        stale_data = self.db.cache_get(cache_key)
        if stale_data is not None:
            self._spawn_refresh(cache_key, lambda: self._fetch_discover_filtered(variables, page, cache_key))
            return stale_data, True, True
        res = await self._single_flight(cache_key, lambda: self._fetch_discover_filtered(variables, page, cache_key))
        return res, False, False
