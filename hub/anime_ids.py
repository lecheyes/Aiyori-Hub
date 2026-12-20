"""AniList → Kitsu/MAL/IMDb pelo mapeamento público Fribb/anime-lists, em cache no SQLite.

Cache novo → usa; cache velho → usa e atualiza em segundo plano; sem cache e sem rede → só o que o
AniList já deu (`idMal`). O IMDb só é guardado quando aponta para uma única obra (temporada 1)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter

import httpx
from .httpclient import async_client

from .stremio import StremioError, safe_request, supports

log = logging.getLogger(__name__)

MAP_URL = "https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-mini.json"
TTL = 7 * 86400
RETRY = 300
MAX_BYTES = 30 * 1024 * 1024
MAX_IMDB_EPISODES = 26          # acima disso a numeração por temporada do IMDb costuma divergir


def _num(v) -> int | None:
    return v if isinstance(v, int) and v > 0 else (int(v) if isinstance(v, str) and v.isdigit() else None)


def _imdb(v) -> list[str]:
    parts = v if isinstance(v, list) else str(v or "").split(",")
    return [p.strip() for p in parts if re.fullmatch(r"tt\d{5,10}", str(p).strip())]


def parse_mapping(raw: list) -> list[tuple]:
    """(anilist, kitsu, mal, imdb) — `imdb` vazio quando é ambíguo."""
    entries = [e for e in raw if isinstance(e, dict)]
    uses = Counter(i for e in entries for i in _imdb(e.get("imdb_id")))
    out = []
    for e in entries:
        aid = _num(e.get("anilist_id"))
        if not aid:
            continue
        ids = _imdb(e.get("imdb_id"))
        season = e.get("season")
        later = isinstance(season, dict) and any(v not in (None, 1) for v in season.values())
        imdb = ids[0] if len(ids) == 1 and uses[ids[0]] == 1 and not later else ""
        out.append((aid, _num(e.get("kitsu_id")), _num(e.get("mal_id")), imdb))
    return out


class AnimeIds:
    def __init__(self, db, transport: httpx.AsyncBaseTransport | None = None):
        self.db = db
        self.transport = transport
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._failed = float("-inf")

    async def refresh(self) -> bool:
        async with self._lock:
            if self.db.anime_ids_age() < TTL:
                return True
            if time.monotonic() - self._failed < RETRY:
                return False
            try:
                async with async_client(transport=self.transport, follow_redirects=False,
                                             timeout=httpx.Timeout(15.0, connect=5.0),
                                             headers={"User-Agent": "AiyoriHub"}) as client:
                    resp = await asyncio.wait_for(safe_request(client, MAP_URL, self.transport is None), 20)
                if resp.status_code != 200 or len(resp.content) > MAX_BYTES:
                    raise StremioError(f"HTTP {resp.status_code}")
                rows = await asyncio.to_thread(lambda: parse_mapping(json.loads(resp.content)))
                if not rows:
                    raise StremioError("empty")
            except (StremioError, asyncio.TimeoutError, httpx.HTTPError, ValueError, TypeError) as e:
                log.warning("mapa de IDs de anime indisponível: %s", type(e).__name__)
                self._failed = time.monotonic()
                return False
            await asyncio.to_thread(self.db.anime_ids_replace, rows)
            return True

    async def resolve(self, anilist_id: int, id_mal: int | None = None) -> dict:
        age = self.db.anime_ids_age()
        if age == float("inf"):
            await self.refresh()
        elif age >= TTL and (not self._task or self._task.done()):
            self._task = asyncio.create_task(self.refresh())
        row = self.db.anime_ids_get(anilist_id) or {}
        return {"anilist": anilist_id, "kitsu": row.get("kitsu"), "mal": row.get("mal") or _num(id_mal),
                "imdb": row.get("imdb") or ""}

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def candidates(ids: dict, episode: int | None, fmt: str, total: int | None) -> list[tuple[str, str]]:
    """(tipo, id) em ordem de preferência: kitsu → mal → anilist → IMDb (último recurso)."""
    movie = fmt == "MOVIE"
    if not movie and episode is None:
        return []
    types = ("movie", "anime") if movie else ("series", "anime")
    out = [(t, f"{p}:{ids[p]}" if movie else f"{p}:{ids[p]}:{episode}")
           for p in ("kitsu", "mal", "anilist") if ids.get(p) for t in types]
    if ids.get("imdb") and (movie or (total and total <= MAX_IMDB_EPISODES)):
        out.append((types[0], ids["imdb"] if movie else f"{ids['imdb']}:1:{episode}"))
    return out


def pick(manifest: dict, resource: str, cands: list[tuple[str, str]]) -> tuple[str, str] | None:
    return next(((t, v) for t, v in cands if supports(manifest, resource, t, v)), None)
