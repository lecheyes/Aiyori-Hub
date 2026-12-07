"""Agregador: consulta os provedores ativos, enriquece com o parser de releases e ranqueia."""
from __future__ import annotations

import asyncio

from . import matcher
from .base import ProviderError, ProviderResult

RES_SCORE = {"2160p": 3, "1080p": 5, "720p": 4, "576p": 2, "480p": 1}


def enrich(r: ProviderResult, work: matcher.ActiveWork | None = None) -> matcher.Judgement:
    """Preenche episódio/resolução/pack do release e devolve o julgamento contra a obra ativa."""
    j = (work or matcher.ActiveWork({})).judge(r.title)
    r.episode, r.resolution, r.group = j.episode, j.resolution, j.group
    r.clean_title, r.is_batch = j.title, j.is_batch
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


def rank(items: list[ProviderResult], episode: int | None = None) -> list[ProviderResult]:
    def key(r: ProviderResult):
        exact = episode is not None and not r.is_batch and r.episode == episode
        return ((r.seeders or 0) > 0, exact, r.extra.get("match") or 0, not r.is_batch,
                RES_SCORE.get(r.resolution or "", 0), r.seeders or 0, r.size)
    return sorted(items, key=key, reverse=True)


def queries_for(media: dict, episode: int | None = None) -> list[str]:
    """Consultas principais (romaji + english). Pack e sinônimos só entram em `matcher.fallback_queries`."""
    return matcher.primary_queries(media, episode)


async def aggregate(providers: list, media: dict, episode: int | None = None) -> dict:
    """{"results": [dict], "errors": [{provider, error}], "queries": [...]}"""
    work = matcher.ActiveWork(media)
    queries = queries_for(media, episode)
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
    ranked = rank(dedupe(results), episode)
    return {"results": [r.as_dict() for r in ranked],
            "errors": [{"provider": k, "error": v} for k, v in errors.items()], "queries": queries}
