"""Capítulos MKV (via ffprobe) + AniSkip API v2 com merge prioritário e cache SQLite."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

import httpx

from . import __version__, httpclient, media as mediamod, paths, platform_os
from .providers.base import check_url

log = logging.getLogger(__name__)

ANISKIP_BASE = "https://api.aniskip.com/v2"
ANISKIP_TTL = 7 * 86400
ANISKIP_NEG_TTL = 24 * 3600
CHAPTER_TTL = 365 * 86400
MIN_SEG_SECONDS = 5.0
MAX_SEG_SECONDS = 600.0

_OP_RE = re.compile(r"\b(op\d*|opening|intro|abertura)\b", re.I)
_ED_RE = re.compile(r"\b(ed\d*|ending|outro|encerramento|(?:end\s+)?credits)\b", re.I)
_RECAP_RE = re.compile(r"\b(recap|previously(?:\s+on)?|resumo)\b", re.I)
_PREVIEW_RE = re.compile(r"\b(preview|next\s+episode|pr[oó]ximo\s+epis[oó]dio)\b", re.I)

_ANISKIP_TYPE_MAP = {
    "op": "op",
    "mixed-op": "op",
    "ed": "ed",
    "mixed-ed": "ed",
    "recap": "recap",
}


def ffprobe_exe() -> str | None:
    """Resolve o executável `ffprobe` sem hardcode de caminho pessoal."""
    extra_dirs: list[Path] = [paths.bin_dir()]
    try:
        ff = mediamod.ffmpeg_exe()
        if ff:
            extra_dirs.append(Path(ff).parent)
    except Exception:  # noqa: BLE001
        pass
    extra_dirs.append(paths.user_bin_dir())
    return platform_os.find_binary("ffprobe", extra_dirs=extra_dirs)


def classify_chapter_title(title: str) -> str | None:
    """Classifica o título de um capítulo em op | ed | recap | preview, ou None."""
    text = str(title or "").strip()
    if not text:
        return None
    if _OP_RE.search(text):
        return "op"
    if _ED_RE.search(text):
        return "ed"
    if _RECAP_RE.search(text):
        return "recap"
    if _PREVIEW_RE.search(text):
        return "preview"
    return None


def _valid_interval(start: float, end: float, episode_duration: float = 0.0) -> tuple[float, float] | None:
    try:
        s = float(start)
        e = float(end)
        ep_dur = float(episode_duration or 0.0)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(s) and math.isfinite(e) and math.isfinite(ep_dur)):
        return None
    if s < 0 or e <= s:
        return None
    if ep_dur > 0:
        if s >= ep_dur:
            return None
        if e > ep_dur:
            if e <= ep_dur + 5.0:
                e = ep_dur
            else:
                return None
    dur = e - s
    if dur < MIN_SEG_SECONDS or dur > MAX_SEG_SECONDS:
        return None
    if ep_dur > 60.0 and dur > ep_dur * 0.6:
        return None
    return (round(s, 3), round(e, 3))


def probe_chapters_ffprobe(
    path: Path,
    episode_duration: float = 0.0,
    *,
    ffprobe_path: str | None = None,
    timeout: float = 8.0,
) -> list[dict]:
    """Extrai e classifica capítulos embutidos via `ffprobe` (lista de args, sem shell)."""
    exe = ffprobe_path if ffprobe_path is not None else ffprobe_exe()
    if not exe or not path or not path.is_file():
        return []
    cmd = [exe, "-v", "quiet", "-print_format", "json", "-show_chapters", str(path)]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            **platform_os.subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("ffprobe capítulos indisponível: %s", type(exc).__name__)
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return []
    raw_chapters = payload.get("chapters") if isinstance(payload, dict) else None
    if not isinstance(raw_chapters, list):
        return []
    out: list[dict] = []
    for ch in raw_chapters:
        if not isinstance(ch, dict):
            continue
        tags = ch.get("tags") if isinstance(ch.get("tags"), dict) else {}
        title = str(tags.get("title") or ch.get("title") or "").strip()
        kind = classify_chapter_title(title)
        if not kind:
            continue
        bounds = _valid_interval(ch.get("start_time"), ch.get("end_time"), episode_duration)
        if not bounds:
            continue
        out.append({
            "type": kind,
            "start": bounds[0],
            "end": bounds[1],
            "source": "chapters",
            "title": title,
        })
    out.sort(key=lambda item: (item["start"], item["end"]))
    return out


async def fetch_aniskip(
    mal_id: int,
    episode: int,
    episode_length: float = 0.0,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 6.0,
) -> tuple[list[dict], int]:
    """Consulta AniSkip API v2 e retorna `(segmentos, http_status)` (`0` em erro de rede)."""
    if not mal_id or mal_id <= 0 or not episode or episode <= 0:
        return ([], 0)
    url = f"{ANISKIP_BASE}/skip-times/{int(mal_id)}/{int(episode)}"
    if transport is None:
        try:
            check_url(url)
        except ValueError:
            return ([], 0)
    ep_len = str(round(float(episode_length), 3)) if episode_length and episode_length > 0 else "0"
    params = [
        ("types", "op"),
        ("types", "ed"),
        ("types", "mixed-op"),
        ("types", "mixed-ed"),
        ("types", "recap"),
        ("episodeLength", ep_len),
    ]
    headers = {
        "User-Agent": f"AiyoriHub/{__version__}",
        "Accept": "application/json",
    }
    try:
        async with httpclient.async_client(
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout, connect=min(4.0, timeout)),
            headers=headers,
        ) as client:
            resp = await client.get(url, params=params)
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        log.debug("AniSkip indisponível (%s/%s): %s", mal_id, episode, type(exc).__name__)
        return ([], 0)
    if resp.status_code == 404:
        return ([], 404)
    if resp.status_code != 200:
        return ([], resp.status_code)
    try:
        payload = resp.json()
    except (ValueError, TypeError):
        return ([], 0)
    if not isinstance(payload, dict) or payload.get("found") is False:
        return ([], 404)
    results = payload.get("results")
    if not isinstance(results, list):
        return ([], 200)
    out: list[dict] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        raw_type = str(item.get("skipType") or "").strip().lower()
        kind = _ANISKIP_TYPE_MAP.get(raw_type)
        if not kind:
            continue
        interval = item.get("interval") if isinstance(item.get("interval"), dict) else {}
        bounds = _valid_interval(interval.get("startTime"), interval.get("endTime"), episode_length)
        if not bounds:
            continue
        out.append({
            "type": kind,
            "start": bounds[0],
            "end": bounds[1],
            "source": "aniskip",
            "title": "",
        })
    out.sort(key=lambda s: (s["start"], s["end"]))
    return (out, 200)


def merge_skip_segments(chapter_segs: list[dict], aniskip_segs: list[dict]) -> list[dict]:
    """Prioriza capítulos locais por tipo; complementa tipos ausentes com AniSkip sem sobreposição."""
    covered = {s["type"] for s in chapter_segs if s.get("type")}
    combined: list[dict] = [dict(s) for s in chapter_segs]
    for s in aniskip_segs:
        if s.get("type") not in covered:
            combined.append(dict(s))
    # Prioridade: capítulos locais antes de AniSkip em caso de sobreposição residual.
    combined.sort(key=lambda s: (0 if s.get("source") == "chapters" else 1, s["start"], s["end"]))
    accepted: list[dict] = []
    for seg in combined:
        start = float(seg["start"])
        end = float(seg["end"])
        overlap = False
        for prev in accepted:
            if start < prev["end"] and end > prev["start"]:
                if seg.get("source") == "chapters":
                    overlap = True
                    break
                # Para AniSkip sobrepondo um capítulo já aceito, recorta se sobrar trecho válido.
                if start < prev["start"] and prev["start"] - start >= MIN_SEG_SECONDS:
                    end = round(prev["start"], 3)
                elif end > prev["end"] and end - prev["end"] >= MIN_SEG_SECONDS:
                    start = round(prev["end"], 3)
                else:
                    overlap = True
                    break
        if overlap or end - start < MIN_SEG_SECONDS:
            continue
        item = dict(seg)
        item["start"] = round(start, 3)
        item["end"] = round(end, 3)
        accepted.append(item)
    accepted.sort(key=lambda s: (s["start"], s["end"]))
    return accepted


class SkipTimesService:
    """Combina capítulos MKV e AniSkip API v2 com cache SQLite."""

    def __init__(
        self,
        db,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ffprobe_resolver: Callable[[], str | None] | None = None,
    ):
        self.db = db
        self.transport = transport
        self.ffprobe_resolver = ffprobe_resolver or ffprobe_exe

    async def _local_chapters(
        self,
        file_id: str,
        file_path: Path | None,
        file_mtime: float | None,
        duration: float,
    ) -> list[dict]:
        cache_key = f"chapters:{file_id}"
        cached = self.db.skip_cache_get(cache_key)
        if cached is not None and file_mtime is not None and cached.get("file_mtime") is not None:
            if abs(float(cached["file_mtime"]) - float(file_mtime)) < 1e-3:
                return list(cached["data"])
        if not file_path or not file_path.is_file():
            return list(cached["data"]) if cached is not None else []
        exe = self.ffprobe_resolver()
        if not exe:
            return []
        segs = await asyncio.to_thread(
            probe_chapters_ffprobe,
            file_path,
            duration,
            ffprobe_path=exe,
        )
        self.db.skip_cache_set(
            cache_key,
            data=segs,
            source="chapters",
            expires_at=time.time() + CHAPTER_TTL,
            file_id=file_id,
            file_mtime=file_mtime,
        )
        return segs

    async def _aniskip_segments(self, mal_id: int | None, episode: int | None, duration: float) -> list[dict]:
        if not mal_id or mal_id <= 0 or not episode or episode <= 0:
            return []
        cache_key = f"aniskip:{int(mal_id)}:{int(episode)}"
        now = time.time()
        cached = self.db.skip_cache_get(cache_key)
        if cached is not None and float(cached.get("expires_at") or 0) > now:
            return list(cached["data"])
        segs, status = await fetch_aniskip(
            int(mal_id),
            int(episode),
            duration,
            transport=self.transport,
        )
        if status == 200:
            self.db.skip_cache_set(
                cache_key,
                data=segs,
                source="aniskip",
                expires_at=now + ANISKIP_TTL,
                mal_id=int(mal_id),
                episode=int(episode),
            )
            return segs
        if status == 404:
            self.db.skip_cache_set(
                cache_key,
                data=[],
                source="aniskip_miss",
                expires_at=now + ANISKIP_NEG_TTL,
                mal_id=int(mal_id),
                episode=int(episode),
            )
            return []
        # 429 / 5xx / timeout: não envenena cache; devolve stale se existir.
        return list(cached["data"]) if cached is not None else []

    async def get_skip_times(
        self,
        *,
        file_id: str,
        file_path: Path | None,
        file_mtime: float | None,
        mal_id: int | None,
        episode: int | None,
        duration: float = 0.0,
    ) -> dict:
        chap_segs, ani_segs = await asyncio.gather(
            self._local_chapters(file_id, file_path, file_mtime, duration),
            self._aniskip_segments(mal_id, episode, duration),
        )
        merged = merge_skip_segments(chap_segs, ani_segs)
        return {
            "file_id": file_id,
            "mal_id": int(mal_id) if mal_id else None,
            "episode": int(episode) if episode else None,
            "segments": merged,
            "sources": sorted({s["source"] for s in merged}),
        }
