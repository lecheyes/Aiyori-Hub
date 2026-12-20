"""Auto-download inteligente do próximo episódio via aria2 com controle dinâmico de banda.

Mantém isolamento completo entre Animes (AniList + provedores/addons scope='anime') e Cinema
(TMDB/IMDb + addons scope='cinema'), sem nunca enfileirar em cascata (sempre no máximo Ep N+1).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
from pathlib import Path
from typing import Awaitable, Callable

from . import cinema_settings, scanner, stream_tags
from .providers import media_matcher

log = logging.getLogger("aiyori.auto_next")

MIN_PROGRESS = 0.45
MIN_STREAM_DOWNLOAD = 0.85
MIN_STREAM_BUFFER_SEC = 20.0
MIN_FREE_BYTES = 3 * 1024 ** 3
BASE_ARIA2_OPTS = {"bt-max-peers": "15", "max-upload-limit": "100K"}
BANDWIDTH_LIMITS = ("1500K", "3000K", "5000K", "0")

DONE_STATUSES = ("ready", "downloaded")
ACTIVE_QUEUE_STATUSES = (
    "metadata", "downloading", "registering", "translating", "converting", "paused", "choose", *DONE_STATUSES
)
RES_RANK = {"2160p": 3, "1080p": 5, "720p": 4, "576p": 2, "480p": 1}


def _safe_name(text: str, limit: int = 80) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text or "").strip(" .")[:limit].rstrip(" .") or "Downloads"


def release_fingerprint(name: str, is_cinema: bool = False) -> dict:
    """Extrai assinatura de release (grupo/fansub, resolução e tags de áudio) para matching consistente."""
    raw = str(name or "").strip()
    if is_cinema:
        mr = media_matcher.parse_media_release(raw)
        tags = stream_tags.classify({"filename": raw, "title": raw, "name": ""})
        return {
            "group": (mr.group or "").casefold(),
            "resolution": (mr.quality or tags.get("quality") or "").casefold(),
            "audio": set(tags.get("audio") or []),
        }
    rel = scanner.parse_release(raw)
    tags = stream_tags.classify({"filename": raw, "title": raw, "name": ""})
    return {
        "group": (rel.group or "").casefold(),
        "resolution": (rel.resolution or tags.get("quality") or "").casefold(),
        "audio": set(tags.get("audio") or []),
    }


def score_candidate(cand: dict, fp: dict, next_ep: int) -> tuple:
    """Ranqueia candidatos do Ep N+1 priorizando mesmo grupo, resolução e áudio."""
    name = cand.get("filename") or cand.get("title") or cand.get("name") or ""
    cand_fp = release_fingerprint(name, is_cinema=bool(cand.get("is_cinema")))
    group = (cand.get("group") or cand_fp["group"] or "").casefold()
    res = (cand.get("resolution") or cand_fp["resolution"] or "").casefold()
    audio = set(cand.get("audio") or []) | cand_fp["audio"]

    same_group = bool(fp.get("group") and group and fp["group"] == group)
    same_res = bool(fp.get("resolution") and res and fp["resolution"] == res)
    want_audio = set(fp.get("audio") or [])
    audio_overlap = len(want_audio & audio) if want_audio else 0
    exact_ep = (cand.get("episode") == next_ep) and not bool(cand.get("is_batch"))
    seeders = int(cand.get("seeders") or 0)
    is_http = cand.get("kind") == "http"
    alive = is_http or seeders > 0 or bool(cand.get("uri"))
    return (
        alive,
        exact_ep,
        same_group,
        same_res,
        audio_overlap,
        float(cand.get("match") or 0.0),
        RES_RANK.get(res, 0),
        seeders,
    )


def check_disk_space(dest_root: Path, min_bytes: int = MIN_FREE_BYTES,
                     disk_usage=shutil.disk_usage) -> tuple[bool, int]:
    """Verifica espaço livre mínimo na unidade/pasta de destino."""
    probe = Path(dest_root)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = disk_usage(probe)
    return usage.free >= min_bytes, int(usage.free)


class AutoNextManager:
    """Coordena gatilho, deduplicação, matching, limite dinâmico de banda e prewarm do Ep N+1."""

    def __init__(
        self,
        *,
        db,
        cfg_loader: Callable[[], dict],
        manager,
        streams,
        prewarm,
        search_anime_next: Callable[[dict, int], Awaitable[list[dict]]],
        search_cinema_next: Callable[[str, int, int], Awaitable[list[dict]]],
        anime_download_root: Callable[[dict], Path],
        cinema_download_root: Callable[[dict], Path],
        ensure_in_library: Callable[[Path], None],
        cinema_adopt_dir: Callable[[Path], bool],
        disk_usage=shutil.disk_usage,
        poll_interval: float = 2.0,
    ):
        self.db = db
        self.cfg_loader = cfg_loader
        self.manager = manager
        self.streams = streams
        self.prewarm = prewarm
        self.search_anime_next = search_anime_next
        self.search_cinema_next = search_cinema_next
        self.anime_download_root = anime_download_root
        self.cinema_download_root = cinema_download_root
        self.ensure_in_library = ensure_in_library
        self.cinema_adopt_dir = cinema_adopt_dir
        self.disk_usage = disk_usage
        self.poll_interval = poll_interval
        self._lock = asyncio.Lock()
        self._job: dict | None = None
        self._monitor_task: asyncio.Task | None = None

    def _resolve_context(self, file_id: str) -> dict | None:
        session = self.streams.get(file_id)
        if session:
            info = session.info
            anime = info.get("anime")
            if anime:
                ep = info.get("episode")
                if ep is None:
                    return None
                aid = int(anime["anilist_id"])
                media = self.db.media_get(aid) or {"id": aid, "title": {"romaji": anime.get("folder") or info["title"]}}
                return {
                    "scope": "anime",
                    "is_stream": True,
                    "source_file_id": file_id,
                    "anilist_id": aid,
                    "media": media,
                    "title": anime.get("folder") or info["title"],
                    "season": None,
                    "episode": int(ep),
                    "release_name": session.filename or info.get("title") or "",
                    "work_key": ("anime", aid, 0),
                }
            if info.get("mtype") == "series" and info.get("season") is not None and info.get("episode") is not None:
                vid_base = str(info["vid"]).split(":")[0]
                return {
                    "scope": "cinema",
                    "is_stream": True,
                    "source_file_id": file_id,
                    "tmdb_key": info.get("key") or "",
                    "vid_base": vid_base,
                    "title": re.sub(r" S\d+E\d+$", "", info.get("title") or ""),
                    "season": int(info["season"]),
                    "episode": int(info["episode"]),
                    "release_name": session.filename or info.get("title") or "",
                    "work_key": ("cinema", info.get("key") or vid_base, int(info["season"])),
                }
            return None

        f = self.db.file_get(file_id)
        if not f:
            return None
        link = self.db.tmdb_link_get(file_id)
        if link and str(link["tmdb_key"]).startswith("tv:") and link.get("season") is not None and link.get("episode") is not None:
            tkey = str(link["tmdb_key"])
            meta = self.db.tmdb_media_get(tkey) or {}
            vid_base = str(meta.get("imdb_id") or tkey.split(":", 1)[-1])
            if not re.fullmatch(r"tt\d+", vid_base):
                return None
            return {
                "scope": "cinema",
                "is_stream": False,
                "source_file_id": file_id,
                "tmdb_key": tkey,
                "vid_base": vid_base,
                "title": meta.get("title") or f.get("parsed_title") or vid_base,
                "season": int(link["season"]),
                "episode": int(link["episode"]),
                "release_name": Path(f["path"]).name,
                "work_key": ("cinema", tkey, int(link["season"])),
            }
        if f.get("episode") is not None:
            aid = f.get("media_id")
            media = self.db.media_get(aid) if aid else None
            title = ""
            if media:
                t = media.get("title") or {}
                title = t.get("english") or t.get("romaji") or t.get("native") or ""
            title = title or f.get("parsed_title") or Path(f["path"]).stem
            if not media and not f.get("parsed_title"):
                return None
            return {
                "scope": "anime",
                "is_stream": False,
                "source_file_id": file_id,
                "anilist_id": aid,
                "parsed_title": f.get("parsed_title") or "",
                "media": media or {"id": aid or 0, "title": {"romaji": title}},
                "title": title,
                "season": f.get("season"),
                "episode": int(f["episode"]),
                "release_name": Path(f["path"]).name,
                "work_key": ("anime", aid or (f.get("parsed_title") or "").casefold(), int(f.get("season") or 0)),
            }
        return None

    def _find_local_next(self, ctx: dict, next_ep: int) -> str | None:
        if ctx["scope"] == "anime":
            siblings = self.db.files_siblings(ctx.get("anilist_id"), ctx.get("parsed_title") or ctx["title"])
            want_season = ctx.get("season")
            for f in siblings:
                if f.get("episode") == next_ep and (want_season is None or f.get("season") in (None, want_season)):
                    if Path(f["path"]).is_file():
                        return f["id"]
            return None
        for f in self.db.tmdb_links_for(ctx["tmdb_key"]):
            if f.get("season") == ctx["season"] and f.get("episode") == next_ep and Path(f["path"]).is_file():
                return f["file_id"]
        return None

    def _find_queued_next(self, ctx: dict, next_ep: int) -> dict | None:
        for row in self.db.dl_list():
            if row.get("status") not in ACTIVE_QUEUE_STATUSES:
                continue
            if row.get("episode_number") != next_ep:
                continue
            if ctx["scope"] == "anime":
                if ctx.get("anilist_id") and row.get("anilist_id") == ctx["anilist_id"]:
                    return row
                if not ctx.get("anilist_id") and (row.get("title") or "").casefold() == ctx["title"].casefold():
                    return row
            else:
                if row.get("tmdb_key") == ctx["tmdb_key"] and row.get("season_number") == ctx["season"]:
                    return row
        return None

    def _is_enabled(self, cfg: dict, scope: str) -> tuple[bool, str]:
        if scope == "cinema":
            c = cfg.get("cinema") or {}
            limit = str(c.get("auto_next_stream_limit") or "1500K")
            return bool(c.get("auto_next_enabled", False)), limit if limit in BANDWIDTH_LIMITS else "1500K"
        d = cfg.get("downloads") or {}
        limit = str(d.get("auto_next_stream_limit") or "1500K")
        return bool(d.get("auto_next_enabled", False)), limit if limit in BANDWIDTH_LIMITS else "1500K"

    def _dest_dir(self, cfg: dict, ctx: dict) -> tuple[Path, Path]:
        if ctx["scope"] == "cinema":
            root = self.cinema_download_root(cfg)
            dest = root / _safe_name(ctx["title"], 60) / f"Season {ctx['season']:02d}"
            return root, dest
        root = self.anime_download_root(cfg)
        return root, root / _safe_name(ctx["title"], 80)

    def _sync_job_state(self) -> None:
        job = self._job
        if not job:
            return
        dl_id = job.get("dl_id")
        if dl_id:
            row = self.db.dl_get(dl_id)
            if row:
                job["progress"] = float(row.get("progress") or 0.0)
                if row["status"] in DONE_STATUSES and row.get("file_id"):
                    job["next_file_id"] = row["file_id"]
                    job["progress"] = 1.0
                elif row["status"] == "error" and job["state"] not in ("error", "low_disk_space"):
                    job["state"] = "error"
                    job["reason"] = row.get("error") or "error"
                elif row["status"] == "canceled" and job["state"] not in ("idle", "canceled"):
                    job["state"] = "canceled"
        if job.get("state") == "prewarm" and job.get("next_file_id"):
            pw = self.prewarm.view(job["next_file_id"])
            if pw.get("state") == "ready":
                job["state"] = "ready"
            elif pw.get("state") == "error":
                job["state"] = "ready"   # arquivo já baixado e pronto mesmo se prewarm falhar

    def view(self, file_id: str = "") -> dict:
        self._sync_job_state()
        job = self._job
        if not job or (file_id and job.get("source_file_id") != file_id):
            return {"state": "idle", "next_episode": None, "progress": 0.0, "bandwidth_limit": None}
        return {
            "source_file_id": job["source_file_id"],
            "scope": job["scope"],
            "state": job["state"],
            "next_episode": job["next_episode"],
            "season": job.get("season"),
            "dl_id": job.get("dl_id"),
            "next_file_id": job.get("next_file_id"),
            "progress": round(float(job.get("progress") or 0.0), 4),
            "bandwidth_limit": job.get("bandwidth_limit"),
            "reason": job.get("reason") or "",
        }

    async def trigger(self, file_id: str, progress: float, *, buffered_ahead: float = 0.0,
                      prewarm_opts: dict | None = None) -> dict:
        ctx = self._resolve_context(file_id)
        if not ctx:
            return {"state": "idle", "reason": "no_episode"}
        cfg = self.cfg_loader()
        enabled, stream_limit = self._is_enabled(cfg, ctx["scope"])
        if not enabled:
            return {"state": "disabled", "next_episode": ctx["episode"] + 1}
        if float(progress or 0.0) < MIN_PROGRESS:
            return {"state": "idle", "reason": "below_threshold", "next_episode": ctx["episode"] + 1}

        next_ep = ctx["episode"] + 1
        dedupe_key = (*ctx["work_key"], next_ep)

        async with self._lock:
            if self._job and self._job.get("dedupe_key") == dedupe_key and self._job.get("state") not in ("error", "not_found", "canceled"):
                self._job["source_file_id"] = file_id
                if prewarm_opts:
                    self._job["prewarm_opts"] = prewarm_opts
                return self.view(file_id)

            local_fid = self._find_local_next(ctx, next_ep)
            if local_fid:
                return {"state": "already_local", "next_episode": next_ep, "next_file_id": local_fid}

            queued = self._find_queued_next(ctx, next_ep)
            if queued:
                return {
                    "state": "already_queued",
                    "next_episode": next_ep,
                    "dl_id": queued["id"],
                    "next_file_id": queued.get("file_id"),
                }

            ratio = 1.0
            if ctx["is_stream"]:
                ratio = await self.streams.stream_download_ratio(file_id)
                if ratio >= 0 and ratio < MIN_STREAM_DOWNLOAD:
                    return {"state": "waiting_stream", "next_episode": next_ep, "stream_ratio": round(ratio, 3)}
                if ratio < 0 and float(buffered_ahead or 0.0) < MIN_STREAM_BUFFER_SEC:
                    return {"state": "waiting_stream", "next_episode": next_ep, "buffered_ahead": round(float(buffered_ahead or 0.0), 1)}

            root, dest = self._dest_dir(cfg, ctx)
            ok_disk, free_bytes = check_disk_space(root, MIN_FREE_BYTES, disk_usage=self.disk_usage)
            if not ok_disk:
                return {"state": "low_disk_space", "next_episode": next_ep, "free_bytes": free_bytes}

            await self._stop_monitor()
            self._job = {
                "source_file_id": file_id,
                "scope": ctx["scope"],
                "dedupe_key": dedupe_key,
                "next_episode": next_ep,
                "season": ctx.get("season"),
                "state": "searching",
                "dl_id": None,
                "next_file_id": None,
                "progress": 0.0,
                "bandwidth_limit": None,
                "is_stream": ctx["is_stream"],
                "pre_stall_state": None,
                "reason": "",
                "prewarm_opts": prewarm_opts or {},
            }

        try:
            if ctx["scope"] == "cinema":
                cands = await self.search_cinema_next(ctx["vid_base"], ctx["season"], next_ep)
            else:
                cands = await self.search_anime_next(ctx["media"], next_ep)
        except Exception as e:  # noqa: BLE001
            log.warning("auto-next busca falhou: %s", e)
            async with self._lock:
                if self._job and self._job["dedupe_key"] == dedupe_key:
                    self._job["state"] = "error"
                    self._job["reason"] = str(e)[:180]
                return self.view(file_id)

        fp = release_fingerprint(ctx["release_name"], is_cinema=(ctx["scope"] == "cinema"))
        valid = [c for c in (cands or []) if c.get("uri")]
        if not valid:
            async with self._lock:
                if self._job and self._job["dedupe_key"] == dedupe_key:
                    self._job["state"] = "not_found"
                return self.view(file_id)

        best = max(valid, key=lambda c: score_candidate(c, fp, next_ep))

        # Revalida espaço, stream e duplicidade antes de enfileirar no aria2
        async with self._lock:
            if not self._job or self._job["dedupe_key"] != dedupe_key or self._job["state"] == "canceled":
                return self.view(file_id)
            if self._find_local_next(ctx, next_ep) or self._find_queued_next(ctx, next_ep):
                self._job["state"] = "idle"
                return {"state": "already_queued", "next_episode": next_ep}

            cur_ratio = 1.0
            if ctx["is_stream"]:
                cur_ratio = await self.streams.stream_download_ratio(file_id)
            throttled = ctx["is_stream"] and (cur_ratio < 0 or cur_ratio < 1.0) and stream_limit != "0"
            limit_val = stream_limit if throttled else "0"
            aria2_opts = {**BASE_ARIA2_OPTS, "max-download-limit": limit_val}
            ep_title = f"{ctx['title']} S{ctx['season']:02d}E{next_ep:02d}" if ctx["scope"] == "cinema" else f"{ctx['title']} - {next_ep:02d}"
            selected = [int(best["file_idx"]) + 1] if best.get("file_idx") is not None else None
            try:
                row = await self.manager.add(
                    best["uri"],
                    title=ep_title,
                    anilist_id=ctx.get("anilist_id"),
                    episode=next_ep,
                    dest_dir=dest,
                    tmdb_key=ctx.get("tmdb_key"),
                    season_number=ctx.get("season"),
                    selected=selected,
                    aria2_options=aria2_opts,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("auto-next falha ao enfileirar: %s", e)
                self._job["state"] = "error"
                self._job["reason"] = str(e)[:180]
                return self.view(file_id)

            if ctx["scope"] == "cinema":
                self.cinema_adopt_dir(root)
            else:
                self.ensure_in_library(root)

            self._job["dl_id"] = row["id"]
            self._job["bandwidth_limit"] = limit_val
            self._job["state"] = "throttled" if throttled else "full_speed"
            if throttled and cur_ratio >= 0:
                self._start_monitor()
            return self.view(file_id)

    def _start_monitor(self) -> None:
        if self._monitor_task and not self._monitor_task.done():
            return
        self._monitor_task = asyncio.create_task(self._monitor_loop())

    async def _stop_monitor(self) -> None:
        t = self._monitor_task
        self._monitor_task = None
        if t and not t.done():
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t

    async def _monitor_loop(self) -> None:
        while True:
            await asyncio.sleep(self.poll_interval)
            async with self._lock:
                job = self._job
                if not job or job["state"] != "throttled" or not job.get("dl_id"):
                    return
                if not job.get("is_stream"):
                    return
                ratio = await self.streams.stream_download_ratio(job["source_file_id"])
                if ratio >= 1.0:
                    try:
                        await self.manager.set_options(job["dl_id"], {"max-download-limit": "0"})
                        job["bandwidth_limit"] = "0"
                        job["state"] = "full_speed"
                    except Exception:  # noqa: BLE001
                        log.warning("falha ao liberar banda do auto-next", exc_info=True)
                    return

    async def set_stall(self, file_id: str, stalled: bool) -> dict:
        async with self._lock:
            job = self._job
            if not job or job.get("source_file_id") != file_id or not job.get("dl_id"):
                return self.view(file_id)
            if stalled and job["state"] in ("throttled", "full_speed"):
                try:
                    if await self.manager.pause_auto(job["dl_id"]):
                        job["pre_stall_state"] = job["state"]
                        job["state"] = "paused_on_stall"
                except Exception:  # noqa: BLE001
                    log.warning("falha ao pausar auto-next por stall", exc_info=True)
            elif not stalled and job["state"] == "paused_on_stall":
                target_state = job.get("pre_stall_state") or "throttled"
                if target_state == "throttled" and job.get("is_stream"):
                    ratio = await self.streams.stream_download_ratio(file_id)
                    if ratio >= 1.0:
                        await self.manager.set_options(job["dl_id"], {"max-download-limit": "0"})
                        job["bandwidth_limit"] = "0"
                        target_state = "full_speed"
                try:
                    if await self.manager.resume_auto(job["dl_id"]):
                        job["state"] = target_state
                        job["pre_stall_state"] = None
                        if target_state == "throttled":
                            self._start_monitor()
                except Exception:  # noqa: BLE001
                    log.warning("falha ao retomar auto-next pós-stall", exc_info=True)
            return self.view(file_id)

    async def on_download_complete(self, row: dict | None) -> None:
        if not row:
            return
        prewarm_target: tuple[str, dict] | None = None
        async with self._lock:
            job = self._job
            if not job or job.get("dl_id") != row.get("id"):
                return
            await self._stop_monitor()
            if row.get("status") in DONE_STATUSES and row.get("file_id"):
                job["next_file_id"] = row["file_id"]
                job["progress"] = 1.0
                cfg = self.cfg_loader()
                want_prewarm = bool((cfg.get("player") or {}).get("prewarm_next", True))
                if job["scope"] == "anime" and want_prewarm and self.prewarm:
                    job["state"] = "prewarm"
                    prewarm_target = (row["file_id"], dict(job.get("prewarm_opts") or {}))
                else:
                    job["state"] = "ready"
            elif row.get("status") == "canceled":
                job["state"] = "canceled"
            else:
                job["state"] = "error"
                job["reason"] = row.get("error") or ""
        if prewarm_target:
            fid, opts = prewarm_target
            await self.prewarm.request(fid, opts)

    async def cancel(self, file_id: str = "") -> dict:
        dl_to_cancel: str | None = None
        async with self._lock:
            if not self._job or (file_id and self._job.get("source_file_id") != file_id):
                return {"cancelled": False}
            await self._stop_monitor()
            dl_to_cancel = self._job.get("dl_id")
            self._job["state"] = "canceled"
            self._job = None
        if dl_to_cancel:
            with contextlib.suppress(Exception):
                await self.manager.cancel(dl_to_cancel)
        return {"cancelled": True}

    async def close(self) -> None:
        await self._stop_monitor()
