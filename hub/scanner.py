"""Parser de nomes de release + varredura de pastas + match com AniList."""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".ts", ".m2ts", ".wmv"}
MATCH_THRESHOLD = 0.6

_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_RES = re.compile(r"\b(2160|1080|720|576|480)[pi]\b|\b(4k)\b", re.I)
_SXXEXX = re.compile(r"\bS(\d{1,2})\s*E(\d{1,4})(?:v\d)?\b", re.I)
_EP_WORD = re.compile(r"\b(?:ep|episode|episodio|episódio|e)\.?\s*(\d{1,4})(?:v\d)?\b", re.I)
_DASH_EP = re.compile(r"\s-\s(\d{1,4})(?:v\d)?(?:\s|$)")
_TRAIL_EP = re.compile(r"\s(\d{1,4})(?:v\d)?$")
_SEASON = re.compile(r"\b(?:season|temporada|saison)\s*(\d{1,2})\b|\b(\d{1,2})(?:st|nd|rd|th)\s+season\b|\bS(\d{1,2})\b", re.I)
_NOISE = re.compile(
    r"\b(web-?dl|web-?rip|bluray|blu-ray|bd(rip)?|hevc|x26[45]|h\.?26[45]|av1|aac\d?(\.\d)?|flac|opus|"
    r"10-?bit|8-?bit|dual[- ]audio|multi[- ]subs?|uncensored|batch|complete|remux|hdr|dv|amzn|cr|nf)\b", re.I)
_PAREN_SEASON = re.compile(
    r"[(\[]\s*((?:season|temporada|saison|part|cour)\s*\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season|S\d{1,2})\s*[)\]]", re.I)
_YEAR = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")


@dataclass
class Release:
    title: str
    episode: int | None = None
    season: int | None = None
    group: str | None = None
    resolution: str | None = None
    year: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def parse_release(name: str) -> Release:
    """`[Grupo] Título - 02 (1080p).mkv` → Release(title, episode, season, group, resolution)."""
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO_EXT else name
    group = None
    m = re.match(r"^\s*\[([^\]]+)\]", stem)
    if m:
        group = m.group(1).strip()
    res = None
    rm = _RES.search(stem)
    if rm:
        res = (rm.group(1) + "p") if rm.group(1) else "2160p"
    year = None
    ym = _YEAR.search(stem)
    if ym:
        year = int(ym.group(1))

    # "(Season 2)" / "(2nd Season)" / "(Part 2)" entre parênteses fazem parte da identidade: desembrulha antes de limpar
    stem_id = _PAREN_SEASON.sub(r" \1 ", stem)
    body = _BRACKETS.sub(" ", stem_id)
    body = re.sub(r"[._]+", " ", body)
    body = _RES.sub(" ", body)
    body = _NOISE.sub(" ", body)
    body = re.sub(r"\s+", " ", body).strip(" -")

    episode = season = None
    cut = len(body)
    sm = _SXXEXX.search(body)
    if re.fullmatch(r"(?:ep\.?\s*)?(\d{1,4})(?:v\d)?", body, re.I):
        episode, cut = int(re.search(r"\d+", body).group()), 0
    elif sm:
        season, episode = int(sm.group(1)), int(sm.group(2))
        cut = sm.start()
    else:
        for rx in (_EP_WORD, _DASH_EP):
            em = rx.search(body)
            if em:
                episode, cut = int(em.group(1)), em.start()
                break
        else:
            tm = _TRAIL_EP.search(body)
            if tm and not (ym and int(tm.group(1)) == year):
                episode, cut = int(tm.group(1)), tm.start()

    title = body[:cut]
    if year:
        title = re.sub(rf"\b{year}\b", " ", title)
    ss = _SEASON.search(title)
    if ss:
        season = season or int(next(g for g in ss.groups() if g))
        title = title[: ss.start()] + title[ss.end():]
    title = re.sub(r"\s+", " ", title).strip(" -:")
    return Release(title=title, episode=episode, season=season, group=group, resolution=res, year=year)


def parse_path(path: Path) -> Release:
    """Usa a pasta como título quando o nome do arquivo é só número/episódio."""
    rel = parse_release(path.name)
    if len(rel.title) < 2 and path.parent.name:
        folder = parse_release(path.parent.name)
        rel.title = folder.title
        rel.season = rel.season or folder.season
    return rel


def scan_paths(paths: list[str]) -> list[Path]:
    """Lista vídeos (recursivo) das pastas configuradas; ignora pastas ocultas."""
    out: list[Path] = []
    for raw in paths:
        root = Path(raw).expanduser()
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.suffix.lower() in VIDEO_EXT:
                    out.append(p.resolve())
    return sorted(set(out))


def dir_signature(paths: list[str]) -> tuple:
    """(pasta, mtime_ns) de cada pasta visível: muda quando algo é criado, removido ou renomeado."""
    out: list[tuple[str, int]] = []
    for raw in paths:
        root = Path(raw).expanduser()
        if not root.is_dir():
            out.append((str(root), -1))
            continue
        for dirpath, dirnames, _ in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            try:
                out.append((dirpath, os.stat(dirpath).st_mtime_ns))
            except OSError:
                out.append((dirpath, -1))
    return tuple(sorted(out))


def is_incomplete(path: Path) -> bool:
    """Download do aria2 em andamento: `<arquivo>.aria2`, ou `<pasta do torrent>.aria2` acima dele."""
    return any(p.parent != p and p.with_name(p.name + ".aria2").exists() for p in (path, *path.parents))


def normalize_title(t: str) -> str:
    t = (t or "").lower()
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\b(the|season|part|cour|tv)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def media_titles(media: dict) -> list[str]:
    t = media.get("title") or {}
    names = [t.get("romaji"), t.get("english"), t.get("native"), *(media.get("synonyms") or [])]
    return [n for n in names if n]


def best_match(title: str, candidates: list[dict], season: int | None = None) -> tuple[dict | None, float]:
    """Maior similaridade entre o título parseado e os títulos/sinônimos de cada obra."""
    q = normalize_title(title)
    if not q:
        return None, 0.0
    best, score = None, 0.0
    for media in candidates:
        for name in media_titles(media):
            s = SequenceMatcher(None, q, normalize_title(name)).ratio()
            if season and season > 1 and re.search(rf"\b({season}|{_ordinal(season)})\b", name.lower()):
                s += 0.08
            if s > score:
                best, score = media, s
    score = min(score, 1.0)
    return (best, score) if score >= MATCH_THRESHOLD else (None, score)


def _ordinal(n: int) -> str:
    return {2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def search_query(rel: Release) -> str:
    return f"{rel.title} season {rel.season}" if rel.season and rel.season > 1 else rel.title
