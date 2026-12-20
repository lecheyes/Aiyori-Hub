"""Assistir na hora: sessões de streaming (HTTP direto, TorrServer local ou aria2) com HTTP Range.

A sessão tem um id no formato de arquivo (20 hex), então o player, as legendas e o HLS existentes a tratam
como um vídeo. Parar a sessão remove o torrent do motor e apaga os dados temporários."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
from .httpclient import async_client
from fastapi.responses import Response, StreamingResponse

from . import media as mediamod
from .downloaders.aria2 import Aria2Error
from .media import parse_range
from .stremio import StremioError, magnet_for, safe_request

log = logging.getLogger(__name__)
VIDEO_EXT = (".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".ts")
IDLE_SECONDS = 150          # o player grava o progresso a cada 10 s
HEAD_BYTES = 6 * 1024 * 1024
WAIT_SECONDS = 60
METADATA_SECONDS = 45
ZERO_PEERS_SECONDS = 25
CHUNK = 1 << 20
STATUS_KEYS = ["status", "followedBy", "bitfield", "pieceLength", "completedLength", "totalLength",
               "downloadSpeed", "errorMessage", "connections", "numSeeders"]


class UrlSrc:
    """Entrada do FFmpeg que é uma URL de loopback, com o pouco de `Path` que o preparo usa."""
    name = "stream"

    def __init__(self, url: str, suffix: str):
        self.url, self.suffix = url, suffix

    def __str__(self) -> str:
        return self.url

    def stat(self):
        return SimpleNamespace(st_mtime=0.0, st_size=0)


def session_id(vid: str, stream: dict) -> str:
    raw = f"{vid}|{stream.get('infoHash')}|{stream.get('fileIdx')}|{stream.get('url')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def has_pieces(bitfield: str, first: int, last: int) -> bool:
    """`bitfield` hexadecimal do aria2: o bit mais alto do primeiro dígito é a peça 0."""
    for i in range(first, last + 1):
        nibble = i // 4
        if nibble >= len(bitfield) or not int(bitfield[nibble], 16) & (8 >> (i % 4)):
            return False
    return True


def pick_file(files: list[dict], file_idx: int | None) -> int:
    """Índice (base 1) no torrent: o `fileIdx` do addon ou o maior vídeo."""
    if file_idx is not None and file_idx < len(files):
        return file_idx + 1
    videos = [i for i, f in enumerate(files) if f.get("path", "").lower().endswith(VIDEO_EXT)] or range(len(files))
    return max(videos, key=lambda i: int(files[i].get("length") or 0)) + 1


class Session:
    def __init__(self, sid: str, info: dict):
        self.sid = sid
        self.info = info                     # stream, title, key, season, episode, addon, mtype, vid
        self.stream: dict = info["stream"]
        self.state, self.error, self.error_code, self.engine = "connecting", "", "", ""
        self.percent, self.speed, self.peers, self.seeders = 0.0, 0, 0, 0
        self.upstream, self.headers, self.trusted = "", {}, False
        self.gid = self.meta_gid = None
        self.path: Path | None = None
        self.offset = self.length = self.piece = 0
        self.status: dict = {}
        self.probe: mediamod.Probe | None = None
        self.filename = self.stream.get("filename") or ""
        self.raw_url = ""
        self.task: asyncio.Task | None = None
        self.used = time.monotonic()

    @property
    def suffix(self) -> str:
        ext = Path(self.filename).suffix.lower()
        return ext if ext in VIDEO_EXT else ".mkv"

    def available(self, start: int, end: int) -> bool:
        if self.status.get("status") == "complete":
            return True
        if not self.piece:
            return False
        return has_pieces(self.status.get("bitfield") or "", (self.offset + start) // self.piece,
                          (self.offset + end) // self.piece)

    def download_ratio(self) -> float:
        """Proporção baixada [0.0..1.0] para streaming aria2, ou -1.0 para HTTP/TorrServer."""
        if self.engine == "aria2":
            if self.status.get("status") == "complete":
                return 1.0
            total = int(self.status.get("totalLength") or 0)
            done = int(self.status.get("completedLength") or 0)
            if total > 0:
                return min(1.0, max(0.0, done / total))
            return 0.0
        return -1.0

    def view(self) -> dict:
        return {"sid": self.sid, "state": self.state, "error": self.error, "error_code": self.error_code,
                "engine": self.engine, "percent": round(self.percent, 1),
                "progress": round(self.percent / 100.0, 4), "speed": self.speed,
                "download_speed": self.speed, "peers": self.peers, "seeders": self.seeders,
                "title": self.info["title"]}


class CinemaStreams:
    def __init__(self, root: Path, aria2, torrserver_url, transport: httpx.AsyncBaseTransport | None = None,
                 on_stop=None):
        self.root = root
        self.aria2 = aria2                    # corrotina que devolve o Aria2RPC
        self.torrserver_url = torrserver_url  # () -> str
        self.transport = transport
        self.on_stop = on_stop                # encerra FFmpeg (HLS/preparo) da sessão
        self.sessions: dict[str, Session] = {}
        self._reaper: asyncio.Task | None = None
        self._start_lock = asyncio.Lock()   # dois start() simultâneos não criam sessões/gids órfãos
        shutil.rmtree(root, ignore_errors=True)   # restos de uma execução anterior

    def get(self, sid: str) -> Session | None:
        s = self.sessions.get(sid)
        if s:
            s.used = time.monotonic()
        return s

    async def stream_download_ratio(self, sid: str) -> float:
        s = self.sessions.get(sid)
        if not s:
            return 1.0
        if s.engine == "aria2" and s.gid and s.status.get("status") != "complete":
            with contextlib.suppress(Aria2Error):
                await self._refresh(s)
        return s.download_ratio()

    def _http(self, timeout: float = 30.0) -> httpx.AsyncClient:
        return async_client(transport=self.transport, follow_redirects=False,
                                 timeout=httpx.Timeout(timeout, connect=10.0), headers={"User-Agent": "AiyoriHub"})

    async def start(self, info: dict, base_url: str) -> Session:
        sid = session_id(info["vid"], info["stream"])
        async with self._start_lock:          # o 2º chamador espera e reaproveita a sessão do 1º
            old = self.sessions.get(sid)
            if old and old.state != "error":
                old.used = time.monotonic()
                return old
            if old:
                await self.stop(sid)
            for other in list(self.sessions):     # um player por vez: a sessão anterior não fica baixando
                await self.stop(other)
            s = self.sessions[sid] = Session(sid, info)
            s.task = asyncio.create_task(self._prepare(s, f"{base_url}/api/cinema/play/{sid}/raw"))
            if not self._reaper or self._reaper.done():
                self._reaper = asyncio.create_task(self._reap())
            return s

    async def _prepare(self, s: Session, raw_url: str) -> None:
        try:
            if s.stream["kind"] == "http":
                s.engine, s.upstream, s.headers = "http", s.stream["url"], dict(s.stream.get("headers") or {})
                if not s.filename:
                    s.filename = s.stream["url"].split("?")[0].rsplit("/", 1)[-1][:200]
            elif not await self._torrserver(s):
                await self._aria2(s)
            s.state = "buffering"
            pr = await asyncio.to_thread(mediamod.probe, UrlSrc(raw_url, s.suffix))
            if not pr.video or pr.duration <= 0:
                raise StremioError("addon:no_video")
            if not s.info.get("anime"):
                pr.subtitles = []   # extrair faixa embutida exigiria baixar o arquivo inteiro
            s.raw_url = raw_url     # anime: as faixas embutidas do .mkv são extraídas daqui, sob demanda
            s.probe, s.state, s.percent = pr, "ready", 100.0
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — o estado vai para a UI; nunca expõe a URL
            log.warning("streaming %s falhou: %s", s.sid, type(e).__name__)
            if isinstance(e, Aria2Error):
                s.error_code, s.error = "addon:aria2_unavailable", str(e)[:300]
            elif isinstance(e, StremioError):
                msg = str(e)[:300]
                s.error_code = msg if msg.startswith("addon:") else "addon:stream_failed"
                s.error = msg
            else:
                s.error_code, s.error = "addon:stream_failed", type(e).__name__
            s.state = "error"

    async def _torrserver(self, s: Session) -> bool:
        base = (self.torrserver_url() or "").rstrip("/")
        if not base:
            return False
        try:
            async with self._http(2.0) as client:
                if (await client.get(f"{base}/echo")).status_code != 200:
                    return False
        except httpx.HTTPError:
            return False
        index = (s.stream.get("fileIdx") or 0) + 1
        magnet = magnet_for(s.stream, s.info["title"])
        s.engine, s.trusted = "torrserver", True
        s.upstream = f"{base}/stream/video?link={quote(magnet, safe='')}&index={index}&play"
        return True

    async def _status(self, rpc, gid: str) -> dict:
        return await rpc.call("aria2.tellStatus", gid, STATUS_KEYS)

    async def _aria2(self, s: Session) -> None:
        rpc = await self.aria2()
        s.engine = "aria2"
        folder = self.root / s.sid
        folder.mkdir(parents=True, exist_ok=True)
        options = {"dir": str(folder.resolve()), "bt-prioritize-piece": "head=10M,tail=10M",
                   "file-allocation": "none", "seed-time": "0"}
        s.gid = await rpc.add_uri([magnet_for(s.stream, s.info["title"])], options)
        s.state = "connecting"
        now = time.monotonic()
        deadline = now + METADATA_SECONDS
        last_peer_at = now
        while True:   # metadados do magnet → o aria2 cria o download real, pausado
            st = await self._status(rpc, s.gid)
            s.status = st
            s.peers = int(st.get("connections") or 0)
            s.seeders = int(st.get("numSeeders") or 0)
            s.speed = int(st.get("downloadSpeed") or 0)
            now = time.monotonic()
            if s.peers > 0 or s.speed > 0:
                last_peer_at = now
            if st.get("followedBy"):
                s.meta_gid, s.gid = s.gid, st["followedBy"][0]
                break
            if st.get("status") in ("error", "removed"):
                raise StremioError(st.get("errorMessage") or "addon:no_metadata")
            if s.peers == 0 and now - last_peer_at > ZERO_PEERS_SECONDS:
                raise StremioError("addon:no_peers")
            if now > deadline:
                raise StremioError("addon:no_metadata")
            await asyncio.sleep(0.5)
        files = await rpc.get_files(s.gid)
        index = pick_file(files, s.stream.get("fileIdx"))
        await rpc.change_option(s.gid, {"select-file": str(index), "bt-prioritize-piece": "head=10M,tail=10M"})
        await rpc.unpause(s.gid)
        chosen = files[index - 1]
        s.offset = sum(int(f.get("length") or 0) for f in files[:index - 1])
        s.length = int(chosen.get("length") or 0)
        s.path = Path(chosen["path"]).resolve()
        if not s.path.is_relative_to(folder.resolve()) or s.length <= 0:
            raise StremioError("addon:bad_torrent")
        s.filename = s.path.name
        need = min(HEAD_BYTES, s.length)
        s.state = "buffering"
        stalled = last_peer_at = time.monotonic()
        done = 0
        while True:
            await self._refresh(s)
            if s.available(0, need - 1) and s.path.exists():
                return
            got = int(s.status.get("completedLength") or 0)
            s.percent = min(99.0, 100.0 * got / need)
            now = time.monotonic()
            if got > done:
                done, stalled = got, now
            if s.peers > 0 or s.speed > 0 or got > 0:
                last_peer_at = now
            if s.status.get("status") in ("error", "removed"):
                raise StremioError(s.status.get("errorMessage") or "addon:no_peers")
            if got == 0 and s.peers == 0 and now - last_peer_at > ZERO_PEERS_SECONDS:
                raise StremioError("addon:no_peers")
            if now - stalled > WAIT_SECONDS:
                raise StremioError(s.status.get("errorMessage") or "addon:no_peers")
            await asyncio.sleep(0.5)

    async def _refresh(self, s: Session) -> None:
        rpc = await self.aria2()
        s.status = await self._status(rpc, s.gid)
        s.piece = int(s.status.get("pieceLength") or 0)
        s.speed = int(s.status.get("downloadSpeed") or 0)
        s.peers = int(s.status.get("connections") or 0)
        s.seeders = int(s.status.get("numSeeders") or 0)

    # ---- HTTP Range ----------------------------------------------------------
    async def raw(self, s: Session, range_header: str | None) -> Response:
        s.used = time.monotonic()
        if s.engine == "aria2":
            return self._file_response(s, range_header)
        if not s.upstream:
            return Response(status_code=409)
        return await self._proxy(s, range_header)

    def _file_response(self, s: Session, range_header: str | None) -> Response:
        rng = parse_range(range_header, s.length)
        if range_header and not rng:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{s.length}"})
        start, end = rng or (0, s.length - 1)

        async def body():
            pos = start
            waited = time.monotonic()
            while pos <= end and s.sid in self.sessions:
                last = min(end, pos + CHUNK - 1)
                if s.piece:   # lê só até o fim da peça atual, para não esperar a seguinte à toa
                    last = min(last, ((s.offset + pos) // s.piece + 1) * s.piece - s.offset - 1)
                data = b""
                if s.available(pos, last) and s.path.exists():
                    with open(s.path, "rb") as f:
                        f.seek(pos)
                        data = f.read(last - pos + 1)
                if data:
                    pos += len(data)
                    waited = s.used = time.monotonic()
                    yield data
                    continue
                if time.monotonic() - waited > WAIT_SECONDS:
                    return
                await asyncio.sleep(0.4)
                try:
                    await self._refresh(s)
                except Aria2Error:
                    return

        headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1)}
        if rng:
            headers["Content-Range"] = f"bytes {start}-{end}/{s.length}"
        media_type = "video/mp4" if s.suffix in (".mp4", ".m4v") else "video/x-matroska"
        return StreamingResponse(body(), status_code=206 if rng else 200, headers=headers, media_type=media_type)

    async def _proxy(self, s: Session, range_header: str | None) -> Response:
        client = self._http()
        headers = {**s.headers, "Accept-Encoding": "identity"}   # Content-Length precisa bater com os bytes
        if range_header:
            headers["Range"] = range_header
        try:
            if s.trusted:    # TorrServer: endereço de loopback configurado pelo próprio usuário
                resp = await client.send(client.build_request("GET", s.upstream, headers=headers), stream=True)
            else:
                resp = await safe_request(client, s.upstream, self.transport is None, headers, stream=True)
        except (StremioError, httpx.HTTPError):
            await client.aclose()
            return Response(status_code=502)
        kind = resp.headers.get("content-type", "").lower()

        async def close():
            await resp.aclose()
            await client.aclose()

        if resp.status_code >= 400 or "mpegurl" in kind or kind.startswith("text/"):
            await close()
            return Response(status_code=502)
        chunks = resp.aiter_bytes(CHUNK)
        try:
            first = await anext(chunks, b"")
        except httpx.HTTPError:
            await close()
            return Response(status_code=502)
        if first.lstrip().startswith(b"#EXTM3U"):   # playlist faria o FFmpeg buscar URLs sem o anti-SSRF
            await close()
            return Response(status_code=502)

        async def body():
            try:
                yield first
                async for chunk in chunks:
                    s.used = time.monotonic()
                    yield chunk
            except httpx.HTTPError:
                return
            finally:
                await close()

        out = {k: resp.headers[k] for k in ("content-length", "content-range", "accept-ranges") if k in resp.headers}
        return StreamingResponse(body(), status_code=resp.status_code, headers=out,
                                 media_type=kind or "video/mp4")

    # ---- fim de sessão -----------------------------------------------------------
    async def stop(self, sid: str, keep_files: bool = False) -> Session | None:
        s = self.sessions.pop(sid, None)
        if not s:
            return None
        if s.task and not s.task.done():
            s.task.cancel()
            try:
                await s.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self.on_stop:
            await asyncio.to_thread(self.on_stop, sid)
        if s.gid:
            try:
                rpc = await self.aria2()
                for gid in (s.gid, s.meta_gid):
                    if not gid:
                        continue
                    for call in (rpc.remove, rpc.remove_result):
                        try:
                            await call(gid)
                        except Aria2Error:
                            pass
                        await asyncio.sleep(0.1)
            except Aria2Error:
                pass
        if s.engine == "torrserver":
            try:
                async with self._http(3.0) as client:
                    await client.post(f"{self.torrserver_url().rstrip('/')}/torrents",
                                      json={"action": "drop", "hash": s.stream["infoHash"]})
            except httpx.HTTPError:
                pass
        if not keep_files:
            await asyncio.to_thread(shutil.rmtree, self.root / sid, True)
        return s

    async def _reap(self) -> None:
        while self.sessions:
            await asyncio.sleep(20)
            now = time.monotonic()
            for sid, s in list(self.sessions.items()):
                if now - s.used > IDLE_SECONDS:
                    await self.stop(sid)

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
        for sid in list(self.sessions):
            await self.stop(sid)
