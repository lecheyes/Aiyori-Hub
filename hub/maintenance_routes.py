"""Rotas de manutenção, sistema, backup/restauração, espaço em disco, atualização e diagnóstico."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from . import config as cfgmod
from . import maintenance
from . import media as mediamod
from . import network as netmod
from . import platform_os
from .downloaders.aria2 import find_aria2


def register(
    app: FastAPI,
    *,
    db,
    jobs,
    hls,
    streams,
    tts,
    subs_lock,
    subs_busy,
    download_root,
    require_loopback,
    open_folder,
    update_transport,
    update_cache: dict,
    version: str,
) -> None:
    """Registra rotas de sistema, backup, armazenamento, atualização e diagnóstico sanitizado."""

    def busy_media() -> tuple[set[str], set[Path]]:
        """IDs e caminhos com download, transcode, HLS, streaming ou extração de legenda em andamento."""
        bfids: set[str] = set()
        bpaths: set[Path] = set()
        with subs_lock:
            bfids.update(fid for fid, n in subs_busy.items() if n > 0)
        with jobs._lock:
            for key, st in jobs.jobs.items():
                if st.get("state") in ("working", "remuxing", "transcoding", "queued", "pending"):
                    bfids.add(key.split("-", 1)[0].split(":", 1)[0])
        with hls._lock:
            for s in hls.sessions.values():
                if s.fid:
                    bfids.add(s.fid)
        for s in list(streams.sessions.values()):
            if s.sid:
                bfids.add(s.sid)
            if getattr(s, "path", None):
                try:
                    bpaths.add(Path(s.path).resolve(strict=False))
                except OSError:
                    pass
        for row in db.dl_list():
            if row.get("status") in ("metadata", "choose", "downloading", "paused", "post"):
                if row.get("file_id"):
                    bfids.add(row["file_id"])
                if row.get("file_path"):
                    try:
                        bpaths.add(Path(row["file_path"]).resolve(strict=False))
                    except OSError:
                        pass
        return bfids, bpaths

    def collect_tools_status() -> dict[str, dict]:
        ffmpeg_info: dict = {"available": False, "path": ""}
        try:
            exe = mediamod.ffmpeg_exe()
            ffmpeg_info = {"available": bool(exe and Path(exe).is_file()), "path": str(exe or "")}
        except Exception as exc:  # noqa: BLE001
            ffmpeg_info = {"available": False, "error": type(exc).__name__}

        aria2_info: dict = {"available": False, "path": ""}
        try:
            aexe = find_aria2()
            aria2_info = {"available": bool(aexe), "path": str(aexe or "")}
        except Exception as exc:  # noqa: BLE001
            aria2_info = {"available": False, "error": type(exc).__name__}

        kokoro_info: dict = {"available": False}
        try:
            kst = tts.kokoro_status()
            if isinstance(kst, dict):
                kokoro_info = {
                    "available": bool(kst.get("ready") or kst.get("installed")),
                    "installed": bool(kst.get("installed")),
                    "ready": bool(kst.get("ready")),
                    "installing": bool(kst.get("installing")),
                }
        except Exception as exc:  # noqa: BLE001
            kokoro_info = {"available": False, "error": type(exc).__name__}

        return {"ffmpeg": ffmpeg_info, "aria2c": aria2_info, "kokoro": kokoro_info}

    @app.post("/api/system/open-downloads")
    async def system_open_downloads(request: Request):
        client = request.client.host if request.client else ""
        if not netmod.is_local_client(client):
            raise HTTPException(403, "Disponível só no computador onde o Hub roda.")
        if platform_os.is_headless():
            raise HTTPException(400, "Ação de desktop indisponível em modo headless.")
        root = download_root(cfgmod.load_config())
        root.mkdir(parents=True, exist_ok=True)
        try:
            await run_in_threadpool(open_folder, root)
        except OSError as e:
            raise HTTPException(500, f"não foi possível abrir a pasta: {e}") from e
        return {"ok": True}

    @app.post("/api/system/open-logs")
    async def system_open_logs(request: Request):
        require_loopback(request)
        if platform_os.is_headless():
            raise HTTPException(400, "Ação de desktop indisponível em modo headless.")
        logs = cfgmod.data_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        try:
            await run_in_threadpool(open_folder, logs)
        except OSError as e:
            raise HTTPException(500, f"não foi possível abrir a pasta: {e}") from e
        return {"ok": True}

    @app.get("/api/backup/export")
    async def backup_export(request: Request, include_keys: int = 0):
        require_loopback(request)
        data = await run_in_threadpool(
            maintenance.build_backup, db, cfgmod.load_config(), version, bool(include_keys), cfgmod.data_dir() / "providers"
        )
        name = f"aiyori-hub-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

    @app.post("/api/backup/restore")
    async def backup_restore(request: Request):
        require_loopback(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > maintenance.MAX_BACKUP_BYTES:
            raise HTTPException(413, "backup grande demais")
        raw = await request.body()
        try:
            return await run_in_threadpool(maintenance.restore_backup, db, cfgmod.data_dir(), raw, cfgmod.save_config)
        except maintenance.BackupError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/maintenance/diagnostics")
    async def maintenance_diagnostics():
        tools = await run_in_threadpool(collect_tools_status)
        data = await run_in_threadpool(
            maintenance.build_diagnostics_zip,
            db=db,
            cfg=cfgmod.load_config(),
            version=version,
            data_dir=cfgmod.data_dir(),
            cache_dir=cfgmod.cache_dir(),
            tools=tools,
        )
        name = f"aiyori-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

    @app.get("/api/storage/stats")
    async def storage_stats_route(request: Request):
        require_loopback(request)
        return await asyncio.to_thread(maintenance.storage_stats, cfgmod.data_dir(), cfgmod.cache_dir())

    @app.get("/api/storage/watched/preview")
    async def storage_watched_preview(request: Request):
        require_loopback(request)
        root = download_root(cfgmod.load_config())
        bfids, bpaths = busy_media()
        return await asyncio.to_thread(maintenance.watched_cleanup_preview, db, root, bfids, bpaths)

    @app.post("/api/storage/watched/clear")
    async def storage_watched_clear(request: Request):
        require_loopback(request)
        root = download_root(cfgmod.load_config())
        bfids, bpaths = busy_media()
        return await asyncio.to_thread(maintenance.clean_watched_downloads, db, root, bfids, bpaths)

    @app.post("/api/storage/clear-cache")
    async def storage_clear_cache(request: Request, body: dict = Body(default={})):
        """Só caches regeneráveis (MP4 preparados e voz TTS). Nunca banco, progresso ou downloads."""
        require_loopback(request)
        targets = body.get("targets") or ["video", "tts"]
        if not isinstance(targets, list) or not set(targets) <= {"video", "tts"}:
            raise HTTPException(400, "targets inválido")
        if "video" in targets:
            await run_in_threadpool(jobs.clear)
        if "tts" in targets:
            await run_in_threadpool(tts.cache_clear)
        return await asyncio.to_thread(maintenance.storage_stats, cfgmod.data_dir(), cfgmod.cache_dir())

    @app.get("/api/update/check")
    async def update_check():
        return await maintenance.check_update(cfgmod.GITHUB_REPO, version, update_transport, update_cache)
