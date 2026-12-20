"""Parser universal e matcher rigoroso para Filmes e Séries (100% guiado por metadados TMDB)."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .base import ProviderError, ProviderResult
from .drivers import TorznabDriver

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".ts", ".m2ts", ".wmv"}

_QUALITY_RX = re.compile(r"\b(2160|1080|720|576|480)[pi]\b|\b(4k|uhd)\b", re.I)
_SOURCE_RX = re.compile(
    r"\b(bd-?remux|remux|blu-?ray|bdrip|brrip|web-?dl|web-?rip|web|hdrip|hdtv|dvdrip|cam|hdcam|telesync)\b",
    re.I,
)
_CODEC_RX = re.compile(r"\b(av1|hevc|x265|h\.?265|x264|h\.?264|xvid)\b", re.I)
_JUNK_RX = re.compile(
    r"\b(sample|trailer|teaser|promo|featurette|soundtrack|ost|behind[\s._-]the[\s._-]scenes|making[\s._-]of)\b",
    re.I,
)
_DUAL_AUDIO_RX = re.compile(r"\b(dual[\s._-]*audio|dual)\b", re.I)
_PTBR_RX = re.compile(r"\b(pt-?br|portugues|portuguese|dublado|nacional|legendado)\b", re.I)
_MULTISUB_RX = re.compile(r"\b(multi[\s._-]*subs?|multi[\s._-]*sub|multi)\b", re.I)
_ATMOS_RX = re.compile(r"\b(atmos|truehd|dts-?hd|ddp5\.?1|eac3|ac3)\b", re.I)

_SXXEXX_RANGE_RX = re.compile(
    r"\bS(\d{1,2})[\s._-]*E(\d{1,3})(?:\s*[-–~]\s*E?(\d{1,3})|E(\d{1,3}))?\b",
    re.I,
)
_NXNN_RX = re.compile(r"\b(\d{1,2})x(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?\b", re.I)
_COMPLETE_SERIES_RX = re.compile(
    r"\b(?:complete[\s._-]+series|the[\s._-]+complete[\s._-]+series|s0?1\s*[-–]\s*s?0?(\d{1,2}))\b",
    re.I,
)
_SEASON_PACK_RX = re.compile(
    r"\b(?:season|temporada|saison)[\s._-]*0?(\d{1,2})(?:[\s._-]*(?:complete|pack|full|batch|integral))?\b"
    r"|\bS0?(\d{1,2})(?=[\s._-]*(?:complete|pack|full|batch|2160|1080|720|576|480|4k|uhd|web|blu|remux|hd|hevc|x26|av1|\.|\[|\(|$))",
    re.I,
)

_TECH_CUT_RX = re.compile(
    r"\b(2160p|1080p|720p|576p|480p|4k|uhd|bd-?remux|remux|blu-?ray|bdrip|brrip|web-?dl|web-?rip|"
    r"hdrip|hdtv|dvdrip|hevc|x265|h\.?265|x264|h\.?264|av1|10bit|10-bit|hdr10\+?|hdr|dv|dovi|dolby|"
    r"atmos|truehd|dts-?hd|ddp5\.?1|eac3|ac3|aac|flac|dual[\s._-]*audio|multi[\s._-]*subs?|pt-?br|"
    r"dublado|legendado|proper|repack|amzn|nf|dsnp|atvp|hmax|pcok)\b",
    re.I,
)
_YEAR_RX = re.compile(r"(?<!\d)(19[2-9]\d|20[0-3]\d)(?!\d)")
_BRACKETS_RX = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_GROUP_TAIL_RX = re.compile(r"-([A-Za-z0-9]{2,18})$")

_EDITION_TAILS = (
    ("directors", "cut"), ("director", "s", "cut"), ("extended", "cut"), ("extended", "edition"),
    ("extended",), ("unrated",), ("remastered",), ("imax",), ("theatrical", "cut"), ("theatrical",),
    ("final", "cut"), ("special", "edition"), ("ultimate", "edition"), ("proper",), ("repack",),
)

_QUALITY_SCORE = {"2160p": 5, "1080p": 4, "720p": 3, "576p": 2, "480p": 1}
_SOURCE_SCORE = {"REMUX": 5, "BluRay": 4, "WEB-DL": 3, "WEBRip": 2, "HDTV": 1, "HDRip": 1}


def norm_tokens(text: str) -> list[str]:
    """Normaliza texto para tokens alfanuméricos minúsculos sem acentos."""
    if not text:
        return []
    s = unicodedata.normalize("NFKD", text)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("&", " and ")
    s = re.sub(r"['’`´]", "", s)
    return re.findall(r"[a-z0-9]+", s.casefold())


def _norm_source(raw: str | None) -> str | None:
    if not raw:
        return None
    u = raw.upper().replace("-", "")
    if "REMUX" in u:
        return "REMUX"
    if "BLURAY" in u or u in ("BDRIP", "BRRIP"):
        return "BluRay"
    if "WEBDL" in u or u == "WEB":
        return "WEB-DL"
    if "WEBRIP" in u:
        return "WEBRip"
    if "HDTV" in u:
        return "HDTV"
    if "HDRIP" in u:
        return "HDRip"
    return raw


def _norm_codec(raw: str | None) -> str | None:
    if not raw:
        return None
    u = raw.upper().replace(".", "")
    if "AV1" in u:
        return "AV1"
    if u in ("HEVC", "X265", "H265"):
        return "HEVC"
    if u in ("X264", "H264"):
        return "x264"
    return raw


@dataclass
class MediaRelease:
    raw: str
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    ep_end: int | None = None
    is_pack: bool = False
    is_complete_series: bool = False
    quality: str | None = None
    source: str | None = None
    codec: str | None = None
    audio_tags: list[str] = field(default_factory=list)
    group: str | None = None
    is_junk: bool = False


@dataclass
class MediaJudgement:
    ok: bool
    score: float
    exact: bool
    reason: str
    release: MediaRelease


def _extract_year_and_title(head: str, known_title_tokens: set[tuple[str, ...]]) -> tuple[str, int | None]:
    """Extrai ano de lançamento preservando números que compõem o título (ex.: 1917, 2001, Blade Runner 2049)."""
    matches = list(_YEAR_RX.finditer(head))
    if not matches:
        return re.sub(r"\s+", " ", head).strip(" -.:_"), None

    # Se há múltiplos anos antes da parte técnica (ex.: "Blade Runner 2049 2017" ou "1917 2019"),
    # o último é o ano de lançamento e os anteriores fazem parte do título.
    if len(matches) >= 2:
        last = matches[-1]
        year = int(last.group(1))
        cleaned = (head[:last.start()] + " " + head[last.end():]).strip()
        return re.sub(r"\s+", " ", cleaned).strip(" -.:_"), year

    m = matches[0]
    cand_year = int(m.group(1))
    before = head[:m.start()].strip(" -.:_()[]")
    after = head[m.end():].strip(" -.:_()[]")

    # Se não há texto antes do ano (ex.: "1917 1080p" ou "2001 A Space Odyssey"), pertence ao título
    if not before:
        return re.sub(r"\s+", " ", head).strip(" -.:_"), None

    # Se os tokens sem remover o ano batem exatamente com um título conhecido, preserva no título
    full_toks = tuple(norm_tokens(head))
    if full_toks and full_toks in known_title_tokens:
        return re.sub(r"\s+", " ", head).strip(" -.:_"), None

    # Se remover o ano quebra o título conhecido mas manter bate (mesmo com prefixo/sufixo), checa tokens
    if str(cand_year) in " ".join(str(t) for kt in known_title_tokens for t in kt):
        # Só trata como ano se existir algum texto significativo depois dele ou se `before` já forma título conhecido
        before_toks = tuple(norm_tokens(before))
        if before_toks not in known_title_tokens and not after:
            return re.sub(r"\s+", " ", head).strip(" -.:_"), None

    cleaned = (head[:m.start()] + " " + head[m.end():]).strip()
    return re.sub(r"\s+", " ", cleaned).strip(" -.:_"), cand_year


def parse_media_release(name: str, known_titles: list[str] | None = None) -> MediaRelease:
    """Extrai metadados estruturados de um nome de release de filme ou série."""
    raw = str(name or "").strip()
    p = Path(raw)
    stem = p.stem if p.suffix.lower() in VIDEO_EXT else raw

    known_tok_sets = {tuple(norm_tokens(t)) for t in (known_titles or []) if norm_tokens(t)}
    known_words = {w for kt in known_tok_sets for w in kt}

    group = None
    gm = _GROUP_TAIL_RX.search(stem)
    if gm and not _QUALITY_RX.fullmatch(gm.group(1)):
        group = gm.group(1)

    quality = None
    qm = _QUALITY_RX.search(stem)
    if qm:
        quality = f"{qm.group(1)}p" if qm.group(1) else "2160p"

    source = None
    sm = _SOURCE_RX.search(stem)
    if sm:
        source = _norm_source(sm.group(1))

    codec = None
    cm = _CODEC_RX.search(stem)
    if cm:
        codec = _norm_codec(cm.group(1))

    audio_tags: list[str] = []
    if _DUAL_AUDIO_RX.search(stem):
        audio_tags.append("Dual Audio")
    if _PTBR_RX.search(stem):
        audio_tags.append("PT-BR")
    if _MULTISUB_RX.search(stem):
        audio_tags.append("Multi-Subs")
    if _ATMOS_RX.search(stem):
        audio_tags.append("Atmos/DD+")

    jm = _JUNK_RX.search(stem)
    is_junk = bool(jm and jm.group(1).casefold() not in known_words)

    work_str = re.sub(r"[._]+", " ", stem)
    # Desembrulha anos entre parênteses como (2017) ou (2021) antes de remover colchetes/parênteses
    work_str = re.sub(r"\(\s*(19[2-9]\d|20[0-3]\d)\s*\)", r" \1 ", work_str)
    work_str = _BRACKETS_RX.sub(" ", work_str)
    work_str = re.sub(r"\s+", " ", work_str).strip()

    season = episode = ep_end = None
    is_pack = is_complete_series = False
    cut = len(work_str)

    s_ep = _SXXEXX_RANGE_RX.search(work_str)
    n_ep = _NXNN_RX.search(work_str)
    comp = _COMPLETE_SERIES_RX.search(work_str)
    s_pack = _SEASON_PACK_RX.search(work_str)

    if s_ep:
        season = int(s_ep.group(1))
        episode = int(s_ep.group(2))
        end_str = s_ep.group(3) or s_ep.group(4)
        if end_str:
            ep_end = int(end_str)
            if ep_end > episode:
                is_pack = True
        cut = min(cut, s_ep.start())
    elif n_ep:
        season = int(n_ep.group(1))
        episode = int(n_ep.group(2))
        if n_ep.group(3):
            ep_end = int(n_ep.group(3))
            if ep_end > episode:
                is_pack = True
        cut = min(cut, n_ep.start())
    elif comp:
        is_complete_series = True
        is_pack = True
        cut = min(cut, comp.start())
    elif s_pack:
        snum = s_pack.group(1) or s_pack.group(2)
        if snum:
            season = int(snum)
            is_pack = True
            cut = min(cut, s_pack.start())

    tech = _TECH_CUT_RX.search(work_str)
    if tech:
        cut = min(cut, tech.start())

    head = work_str[:cut].strip(" -.:_")
    title, year = _extract_year_and_title(head, known_tok_sets)

    return MediaRelease(
        raw=raw,
        title=title,
        year=year,
        season=season,
        episode=episode,
        ep_end=ep_end,
        is_pack=is_pack,
        is_complete_series=is_complete_series,
        quality=quality,
        source=source,
        codec=codec,
        audio_tags=audio_tags,
        group=group,
        is_junk=is_junk,
    )


def _strip_known_edition_tail(tokens: tuple[str, ...], valid_sets: set[tuple[str, ...]]) -> tuple[str, ...]:
    """Remove apenas tags de edição no final (Extended, Director's Cut, Remastered) sem tocar em sequências."""
    if tokens in valid_sets:
        return tokens
    cur = tokens
    changed = True
    while changed and cur not in valid_sets:
        changed = False
        for tail in _EDITION_TAILS:
            n = len(tail)
            if len(cur) > n and cur[-n:] == tail:
                cur = cur[:-n]
                changed = True
                break
    return cur


class MediaWork:
    """Julgador rigoroso para um filme ou série do TMDB."""

    def __init__(self, meta: dict):
        self.meta = meta or {}
        self.media_type = str(self.meta.get("media_type") or "movie")
        self.year = self.meta.get("year")
        if self.year is not None:
            try:
                self.year = int(self.year)
            except (TypeError, ValueError):
                self.year = None
        self.imdb_id = str(self.meta.get("imdb_id") or "").strip() or None

        raw_titles = [
            self.meta.get("title"),
            self.meta.get("original_title"),
            *(self.meta.get("alternative_titles") or []),
        ]
        self.known_titles = [str(t).strip() for t in raw_titles if t and str(t).strip()]
        self.title_sets: set[tuple[str, ...]] = {
            tuple(norm_tokens(t)) for t in self.known_titles if norm_tokens(t)
        }

    def judge(self, raw_title: str, season: int | None = None, episode: int | None = None,
              allow_pack: bool = True) -> MediaJudgement:
        rel = parse_media_release(raw_title, self.known_titles)
        if rel.is_junk:
            return MediaJudgement(False, 0.0, False, "junk", rel)

        toks = tuple(norm_tokens(rel.title))
        if not toks or not self.title_sets:
            return MediaJudgement(False, 0.0, False, "empty_title", rel)

        stripped = _strip_known_edition_tail(toks, self.title_sets)
        if stripped not in self.title_sets:
            return MediaJudgement(False, 0.0, False, "title_mismatch", rel)

        title_bonus = 1.0 if toks in self.title_sets else 0.92

        if self.media_type == "movie":
            if rel.season is not None or rel.episode is not None or rel.is_complete_series:
                return MediaJudgement(False, 0.0, False, "series_marker_on_movie", rel)
            if self.year is not None and rel.year is not None:
                if rel.year != self.year:
                    return MediaJudgement(False, 0.0, False, "year_mismatch", rel)
                return MediaJudgement(True, title_bonus + 0.5, True, "exact_movie_year", rel)
            # Sem ano no release: aceita apenas com pontuação menor que match com ano
            return MediaJudgement(True, title_bonus, self.year is None, "movie_no_year", rel)

        # Série (tv)
        if self.year is not None and rel.year is not None and abs(rel.year - self.year) > 1:
            return MediaJudgement(False, 0.0, False, "series_year_mismatch", rel)

        if season is not None:
            if rel.is_complete_series:
                if not allow_pack:
                    return MediaJudgement(False, 0.0, False, "pack_disallowed", rel)
                return MediaJudgement(True, title_bonus + 0.1, False, "complete_series_pack", rel)
            if rel.season != int(season):
                return MediaJudgement(False, 0.0, False, "season_mismatch", rel)
            if episode is not None:
                ep = int(episode)
                if rel.episode == ep and not rel.is_pack:
                    return MediaJudgement(True, title_bonus + 0.6, True, "exact_episode", rel)
                if rel.episode is not None and rel.ep_end is not None and rel.episode <= ep <= rel.ep_end:
                    return MediaJudgement(allow_pack, title_bonus + 0.35 if allow_pack else 0.0, False,
                                          "episode_range" if allow_pack else "pack_disallowed", rel)
                if rel.is_pack and rel.episode is None:
                    return MediaJudgement(allow_pack, title_bonus + 0.2 if allow_pack else 0.0, False,
                                          "season_pack" if allow_pack else "pack_disallowed", rel)
                return MediaJudgement(False, 0.0, False, "episode_mismatch", rel)
            # Busca de temporada inteira (episode is None)
            if rel.is_pack:
                return MediaJudgement(allow_pack, title_bonus + 0.45 if allow_pack else 0.0, True,
                                      "season_pack" if allow_pack else "pack_disallowed", rel)
            return MediaJudgement(True, title_bonus + 0.25, False, "season_episode", rel)

        return MediaJudgement(True, title_bonus + 0.2, True, "series_match", rel)


def _clean_query(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[:/\\|]+", " ", str(t or ""))).strip()


def queries_for_media(meta: dict, season: int | None = None, episode: int | None = None,
                      allow_pack: bool = True) -> list[str]:
    """Gera de 1 a 3 consultas textuais limpas a partir dos metadados do TMDB."""
    mtype = meta.get("media_type") or "movie"
    year = meta.get("year")
    titles: list[str] = []
    for raw in (meta.get("original_title"), meta.get("title")):
        q = _clean_query(raw)
        if q and q.casefold() not in {x.casefold() for x in titles}:
            titles.append(q)
    if not titles:
        return []

    primary = titles[0]
    out: list[str] = []
    if mtype == "movie":
        for t in titles[:2]:
            q = f"{t} {year}" if year and str(year) not in t else t
            out.append(q)
    else:
        if season is not None and episode is not None:
            tag = f"S{int(season):02d}E{int(episode):02d}"
            out.append(f"{primary} {tag}")
            if len(titles) > 1:
                out.append(f"{titles[1]} {tag}")
            if allow_pack:
                out.append(f"{primary} S{int(season):02d}")
        elif season is not None:
            out.append(f"{primary} S{int(season):02d}")
            if len(titles) > 1:
                out.append(f"{titles[1]} S{int(season):02d}")
        else:
            out.append(primary)
    return out[:3]


def _dedupe(items: list[ProviderResult]) -> list[ProviderResult]:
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


def _rank(items: list[ProviderResult]) -> list[ProviderResult]:
    def key(r: ProviderResult):
        ex = r.extra or {}
        return (
            (r.seeders or 0) > 0,
            bool(ex.get("exact")),
            not bool(ex.get("is_pack")),
            float(ex.get("match") or 0),
            _QUALITY_SCORE.get(ex.get("quality") or "", 0),
            _SOURCE_SCORE.get(ex.get("source") or "", 0),
            r.seeders or 0,
            r.size or 0,
        )
    return sorted(items, key=key, reverse=True)


async def aggregate_media(providers: list, meta: dict, season: int | None = None,
                          episode: int | None = None, allow_pack: bool = True) -> dict:
    """Consulta provedores cadastrados usando busca estruturada (Torznab) e textual, filtra e ranqueia."""
    work = MediaWork(meta)
    queries = queries_for_media(meta, season=season, episode=episode, allow_pack=allow_pack)
    results: list[ProviderResult] = []
    errors: dict[str, str] = {}
    used_queries: list[str] = list(queries)

    async def _search_provider(p) -> list[ProviderResult]:
        if isinstance(p, TorznabDriver) and work.imdb_id:
            stype = "movie" if work.media_type == "movie" else "tvsearch"
            cats = "2000" if work.media_type == "movie" else "5000"
            try:
                res = await p.search(
                    queries[0] if queries else "",
                    episode=episode,
                    imdb_id=work.imdb_id,
                    season=season,
                    categories=cats,
                    search_type=stype,
                )
                if res:
                    return res
            except ProviderError:
                pass
        out: list[ProviderResult] = []
        for q in queries:
            out.extend(await p.search(q, episode))
        return out

    done = await asyncio.gather(*(_search_provider(p) for p in providers), return_exceptions=True)
    for p, res in zip(providers, done):
        if isinstance(res, BaseException):
            msg = str(res) if isinstance(res, ProviderError) else f"falha inesperada: {res.__class__.__name__}"
            errors.setdefault(p.id, msg)
            continue
        for r in res:
            r.provider = r.provider or p.id
            j = work.judge(r.title, season=season, episode=episode, allow_pack=allow_pack)
            if not j.ok:
                continue
            rel = j.release
            r.episode = rel.episode
            r.resolution = rel.quality
            r.group = rel.group
            r.clean_title = rel.title
            r.is_batch = rel.is_pack
            r.extra.update({
                "match": j.score,
                "exact": j.exact,
                "reason": j.reason,
                "year": rel.year,
                "season": rel.season,
                "episode": rel.episode,
                "ep_end": rel.ep_end,
                "is_pack": rel.is_pack,
                "is_complete_series": rel.is_complete_series,
                "quality": rel.quality,
                "source": rel.source,
                "codec": rel.codec,
                "audio_tags": rel.audio_tags,
            })
            results.append(r)

    ranked = _rank(_dedupe(results))
    return {
        "results": [r.as_dict() for r in ranked],
        "errors": [{"provider": k, "error": v} for k, v in errors.items()],
        "queries": used_queries,
    }
