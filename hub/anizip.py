"""Metadados de episódios via AniZip (gratuito, sem chave). Nunca levanta: falha = dict vazio."""
from __future__ import annotations

import re
import time

import httpx
from .httpclient import async_client

from .imghosts import safe_img


def _original(url) -> str | None:
    """A URL como o AniZip mandou (se for de host confiável e https), para servir de 2ª opção."""
    return url if isinstance(url, str) and url.startswith("https://") and safe_img(url) else None

ENDPOINT = "https://api.ani.zip/mappings"
TTL = 6 * 3600          # sucesso
NEG_TTL = 5 * 60        # falha/timeout: evita martelar o serviço


def _minutes(v) -> int | None:
    if isinstance(v, (int, float)) and v > 0:
        return int(v)
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else None


def _text(v, limit: int) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(v or ""))).strip()[:limit]


def parse_episodes(body: dict) -> dict[int, dict]:
    out: dict[int, dict] = {}
    eps = body.get("episodes") if isinstance(body, dict) else None
    if not isinstance(eps, dict):
        return out
    for key, e in eps.items():
        if not isinstance(e, dict) or not str(key).isdigit():     # ignora especiais ("S1", "T1"…)
            continue
        n = int(key)
        t = e.get("title") if isinstance(e.get("title"), dict) else {}
        out[n] = {
            "title": _text(t.get("en") or t.get("x-jat") or t.get("ja"), 160),
            "summary": _text(e.get("summary") or e.get("overview"), 1500),
            "image": safe_img(e.get("image")),
            "image_alt": _original(e.get("image")),
            "duration": _minutes(e.get("length") or e.get("runtime")),
            "air_date": _text(e.get("airDate") or e.get("airdate"), 10) or None,
        }
    return out


class AniZip:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 4.0):
        self._transport = transport
        self._timeout = timeout
        self._cache: dict[int, tuple[float, float, dict]] = {}

    async def episodes(self, anilist_id: int) -> dict[int, dict]:
        hit = self._cache.get(anilist_id)
        if hit and time.monotonic() - hit[0] < hit[1]:
            return hit[2]
        data: dict[int, dict] = {}
        ttl = NEG_TTL
        try:
            async with async_client(transport=self._transport, timeout=self._timeout) as c:
                r = await c.get(ENDPOINT, params={"anilist_id": int(anilist_id)}, headers={"Accept": "application/json"})
            if r.status_code == 200:
                data = parse_episodes(r.json())
                ttl = TTL if data else NEG_TTL
        except (httpx.HTTPError, ValueError, TypeError):
            data = {}
        if len(self._cache) >= 64:
            self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]), None)
        self._cache[anilist_id] = (time.monotonic(), ttl, data)
        return data
