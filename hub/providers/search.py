"""Agregador: consulta os provedores ativos, enriquece com o parser de releases e ranqueia."""
from __future__ import annotations

import asyncio
import hashlib
import re

from .. import audio_rank
from . import matcher
from .base import ProviderError, ProviderResult

RES_ORDER = ["2160p", "1080p", "720p", "576p", "480p"]


def res_points(resolution: str | None, preferred: str = "1080p") -> int:
    if resolution not in RES_ORDER or preferred not in RES_ORDER:
        return 0
    a, b = RES_ORDER.index(resolution), RES_ORDER.index(preferred)
    return 10 - 2 * abs(a - b) - (1 if a < b else 0)


def group_points(group: str | None, groups: list[str]) -> int:
    if not group:
        return 0
    names = [str(g).casefold() for g in groups or []]
    g = group.casefold()
    return len(names) - names.index(g) if g in names else 0


_MODERN = re.compile(r"hevc|x\.?265|h\.?265|av1|10[\s-]?bit|hi10p?", re.I)
_CLASSIC = re.compile(r"x\.?264|h\.?264|\bavc\b", re.I)


def codec_points(title: str) -> int:
    """2 = H.264 de 8 bits (toca direto); 0 = HEVC/AV1/10-bit (exige transcode); 1 = desconhecido."""
    if _MODERN.search(title or ""):
        return 0
    return 2 if _CLASSIC.search(title or "") else 1


def pick_best(results: list[dict], episode: int | None, prefs: dict | None = None,
              min_seeders: int = 3) -> dict | None:
    """Escolhe o release para o "assistir": compatibilidade e saúde antes de resolução bruta."""
    prefs = prefs or {}
    pref_res = prefs.get("preferred_resolution") or "1080p"
    pref_groups = prefs.get("preferred_groups") or []
    pref_audio = audio_rank.normalize_preference(prefs.get("audio_preference"))

    def usable(r: dict) -> bool:
        ex = r.get("extra") or {}
        if (r.get("seeders") or 0) < min_seeders or (ex.get("match") or 0) < 0.9:
            return False
        if not r.get("is_batch"):
            return episode is None or r.get("episode") == episode
        rng = ex.get("range")
        return episode is None or not rng or rng[0] <= episode <= (rng[1] if rng[1] is not None else rng[0])

    def key(r: dict):
        seeds = r.get("seeders") or 0
        tags = r.get("audio_tags") or audio_rank.classify_audio(r.get("title") or "")["audio_tags"]
        return (episode is not None and not r.get("is_batch") and r.get("episode") == episode,
                audio_rank.audio_bonus(tags, pref_audio),
                res_points(r.get("resolution"), pref_res), group_points(r.get("group"), pref_groups),
                0 if seeds < 10 else 1 if seeds < 50 else 2, codec_points(r.get("title") or ""), seeds)

    pool = [r for r in results if usable(r)]
    return max(pool, key=key) if pool else None


def _release_id(r: ProviderResult) -> str:
    if r.info_hash:
        return r.info_hash[:16]
    return hashlib.sha1((r.uri or r.title).encode("utf-8")).hexdigest()[:16]


def enrich(r: ProviderResult, work: matcher.ActiveWork | None = None) -> matcher.Judgement:
    """Preenche episódio/resolução/pack/áudio do release e devolve o julgamento contra a obra ativa."""
    j = (work or matcher.ActiveWork({})).judge(r.title)
    r.episode, r.resolution, r.group = j.episode, j.resolution, j.group
    r.clean_title, r.is_batch = j.title, j.is_batch
    audio_info = audio_rank.classify_audio(r.title)
    r.audio_tags = list(audio_info["audio_tags"])
    r.audio_badge = str(audio_info["audio_badge"])
    if not r.release_id:
        r.release_id = _release_id(r)
    r.extra.update({"match": j.score, "season": j.season, "year": j.year,
                    "range": [j.ep_start, j.ep_end] if j.ep_start is not None else None})
    return j


def dedupe(items: list[ProviderResult]) -> list[ProviderResult]:
    """Mesmo infoHash (ou mesma URI) vira um item: fica o de mais seeders, com os provedores somados."""
    seen: dict[str, ProviderResult] = {}
    for r in items:
        key = r.info_hash or r.uri
        cur = seen.get(key)
        if cur is None:
            r.extra.setdefault("providers", [r.provider])
            seen[key] = r
            continue
        provs = sorted(set(cur.extra.get("providers", [cur.provider]) + [r.provider]))
        if (r.seeders or 0) > (cur.seeders or 0):
            r.extra["providers"] = provs
            seen[key] = r
        else:
            cur.extra["providers"] = provs
    return list(seen.values())


def rank(items: list[ProviderResult], episode: int | None = None,
         prefs: dict | None = None) -> list[ProviderResult]:
    prefs = prefs or {}
    pref_res = prefs.get("preferred_resolution") or "1080p"
    pref_groups = prefs.get("preferred_groups") or []
    pref_audio = audio_rank.normalize_preference(prefs.get("audio_preference"))

    def key(r: ProviderResult):
        exact = episode is not None and not r.is_batch and r.episode == episode
        tags = r.audio_tags or audio_rank.classify_audio(r.title)["audio_tags"]
        return ((r.seeders or 0) > 0, exact, r.extra.get("match") or 0,
                audio_rank.audio_bonus(tags, pref_audio), not r.is_batch,
                res_points(r.resolution, pref_res), group_points(r.group, pref_groups),
                r.seeders or 0, r.size)
    return sorted(items, key=key, reverse=True)


def queries_for(media: dict, episode: int | None = None) -> list[str]:
    """Consultas principais (romaji + english). Pack e sinônimos só entram em `matcher.fallback_queries`."""
    return matcher.primary_queries(media, episode)


async def aggregate(providers: list, media: dict, episode: int | None = None,
                    prefs: dict | None = None) -> dict:
    """{"results": [dict], "errors": [{provider, error}], "queries": [...], "audio_preference": ..., "audio_fallback": bool}"""
    work = matcher.ActiveWork(media)
    queries = queries_for(media, episode)
    pref_audio = audio_rank.normalize_preference((prefs or {}).get("audio_preference"))
    results: list[ProviderResult] = []
    errors: dict[str, str] = {}
    failed: set[str] = set()

    async def run(provs: list, qs: list[str]) -> None:
        jobs = [(p, q) for p in provs for q in qs]
        done = await asyncio.gather(*(p.search(q, episode) for p, q in jobs), return_exceptions=True)
        for (p, _q), res in zip(jobs, done):
            if isinstance(res, BaseException):
                msg = str(res) if isinstance(res, ProviderError) else f"falha inesperada: {res.__class__.__name__}"
                errors.setdefault(p.id, msg)
                failed.add(p.id)
                continue
            for r in res:
                r.provider = r.provider or p.id
                j = enrich(r, work)
                if j.ok and work.wants(j, episode):
                    results.append(r)

    await run(providers, queries)
    if not results:                                    # nada válido: pack e sinônimos, só em provedores que responderam
        extra = matcher.fallback_queries(media, episode, queries)
        alive = [p for p in providers if p.id not in failed]
        if extra and alive:
            queries = queries + extra
            await run(alive, extra)
    if pref_audio in ("dual", "en", "pt-br") and not any(
        audio_rank.matches_preference(r.audio_tags, pref_audio) for r in results
    ):
        audio_qs = audio_rank.audio_queries(media, episode, pref_audio, queries)
        alive = [p for p in providers if p.id not in failed]
        if audio_qs and alive:
            queries = queries + audio_qs
            await run(alive, audio_qs)
    ranked = rank(dedupe(results), episode, prefs)
    audio_fallback = bool(
        pref_audio != "any"
        and ranked
        and not any(audio_rank.matches_preference(r.audio_tags, pref_audio) for r in ranked)
    )
    return {"results": [r.as_dict() for r in ranked],
            "errors": [{"provider": k, "error": v} for k, v in errors.items()],
            "queries": queries,
            "audio_preference": pref_audio,
            "audio_fallback": audio_fallback}
