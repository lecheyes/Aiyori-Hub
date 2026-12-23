"""Flags de Filler/Recap por episódio via Jikan API v4 com cache SQLite."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from . import __version__, httpclient
from .providers.base import check_url

log = logging.getLogger(__name__)

JIKAN_BASE = "https://api.jikan.moe/v4"
MAX_PAGES = 20
TTL_FINISHED = 14 * 86400
TTL_AIRING = 3 * 86400
PAGE_DELAY = 0.35
RETRY_429_DELAY = 1.0


class FillerService:
    """Busca e mantém cache SQLite dos flags filler/recap via Jikan v4."""

    def __init__(
        self,
        db,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_pages: int = MAX_PAGES,
        page_delay: float = PAGE_DELAY,
        retry_delay: float = RETRY_429_DELAY,
    ):
        self.db = db
        self.transport = transport
        self.max_pages = max(1, int(max_pages))
        self.page_delay = max(0.0, float(page_delay))
        self.retry_delay = max(0.0, float(retry_delay))

    async def fetch_jikan_flags(self, mal_id: int) -> dict[str, dict[str, bool]] | None:
        if not mal_id or mal_id <= 0:
            return None
        headers = {
            "User-Agent": f"AiyoriHub/{__version__}",
            "Accept": "application/json",
        }
        flags: dict[str, dict[str, bool]] = {}
        try:
            async with httpclient.async_client(
                transport=self.transport,
                follow_redirects=False,
                timeout=httpx.Timeout(8.0, connect=4.0),
                headers=headers,
            ) as client:
                for page in range(1, self.max_pages + 1):
                    url = f"{JIKAN_BASE}/anime/{int(mal_id)}/episodes"
                    if self.transport is None:
                        try:
                            check_url(url)
                        except ValueError:
                            return None
                    resp = await client.get(url, params={"page": page})
                    if resp.status_code == 429:
                        if self.retry_delay > 0:
                            await asyncio.sleep(self.retry_delay)
                        resp = await client.get(url, params={"page": page})
                        if resp.status_code == 429:
                            return None
                    if resp.status_code == 404:
                        return {} if page == 1 else flags
                    if resp.status_code != 200:
                        return None
                    try:
                        payload = resp.json()
                    except (ValueError, TypeError):
                        return None
                    if not isinstance(payload, dict):
                        return None
                    data = payload.get("data")
                    if not isinstance(data, list) or not data:
                        break
                    for item in data:
                        if not isinstance(item, dict):
                            continue
                        ep_num = item.get("mal_id")
                        if not isinstance(ep_num, int) or ep_num <= 0:
                            continue
                        is_filler = bool(item.get("filler"))
                        is_recap = bool(item.get("recap"))
                        if is_filler or is_recap:
                            flags[str(ep_num)] = {"filler": is_filler, "recap": is_recap}
                    pagination = payload.get("pagination") if isinstance(payload.get("pagination"), dict) else {}
                    if not pagination.get("has_next_page"):
                        break
                    if page < self.max_pages and self.page_delay > 0:
                        await asyncio.sleep(self.page_delay)
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            log.debug("Jikan indisponível (mal_id=%s): %s", mal_id, type(exc).__name__)
            return None
        return flags

    async def get_episode_flags(
        self,
        anilist_id: int,
        *,
        mal_id: int | None,
        status: str = "",
    ) -> dict:
        aid = int(anilist_id)
        now = time.time()
        cached = self.db.filler_cache_get(aid)
        if cached is not None and float(cached.get("expires_at") or 0) > now:
            return {
                "anilist_id": aid,
                "mal_id": cached.get("mal_id"),
                "flags": cached["flags"],
                "cached": True,
            }
        if not mal_id or mal_id <= 0:
            return {
                "anilist_id": aid,
                "mal_id": None,
                "flags": {},
                "cached": False,
            }
        flags = await self.fetch_jikan_flags(int(mal_id))
        if flags is not None:
            ttl = TTL_FINISHED if str(status or "").upper() in ("FINISHED", "CANCELLED") else TTL_AIRING
            self.db.filler_cache_set(aid, int(mal_id), str(status or ""), flags, now + ttl)
            return {
                "anilist_id": aid,
                "mal_id": int(mal_id),
                "flags": flags,
                "cached": False,
            }
        # Fallback: devolve stale cache se houver; nunca falha com 500.
        if cached is not None:
            return {
                "anilist_id": aid,
                "mal_id": cached.get("mal_id") or int(mal_id),
                "flags": cached["flags"],
                "cached": True,
            }
        return {
            "anilist_id": aid,
            "mal_id": int(mal_id),
            "flags": {},
            "cached": False,
        }
