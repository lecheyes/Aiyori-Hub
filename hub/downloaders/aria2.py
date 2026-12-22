"""aria2c sob demanda: processo local (127.0.0.1, porta livre, segredo aleatório) + cliente JSON-RPC."""
from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import uuid
from pathlib import Path

import httpx

from .. import config as cfgmod, platform_os

NO_WINDOW = platform_os.subprocess_kwargs().get("creationflags", 0)
MISSING_CODE = "aria2_missing"
INSTALL_HINT = "aria2c is not installed. Install it from Downloads or Settings."


class Aria2Error(Exception):
    pass


class Aria2Unreachable(Aria2Error):
    """Falha de transporte (timeout/conexão): o aria2c pode só estar ocupado, não necessariamente morto."""


RPC_TIMEOUT = httpx.Timeout(15.0, connect=3.0)   # picos de E/S em disco atrasam a thread única do aria2c
READ_ONLY = ("aria2.tellStatus", "aria2.getFiles", "aria2.getVersion", "aria2.getGlobalStat")


def find_aria2() -> Path | None:
    from .. import paths
    name = "aria2c.exe" if platform_os.is_windows() else "aria2c"
    for candidate in (paths.user_bin_dir() / name, paths.bin_dir() / name, cfgmod.ROOT / "bin" / name):
        if candidate.is_file():
            return candidate
    found = shutil.which("aria2c")
    return Path(found) if found else None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Aria2RPC:
    def __init__(self, url: str, secret: str, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: httpx.Timeout | float = RPC_TIMEOUT, retries: int = 1):
        self.url = url
        self._secret = secret
        self.retries = retries
        # trust_env=False: 127.0.0.1 nunca passa por proxy/VPN configurado no sistema
        self._client = httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False)

    async def call(self, method: str, *params):
        body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method,
                "params": [f"token:{self._secret}", *params]}
        tries = 1 + (self.retries if method in READ_ONLY else 0)   # só repete o que não muda estado
        for attempt in range(tries):
            try:
                resp = await self._client.post(self.url, json=body)
                data = resp.json()
                break
            except (httpx.TransportError, ValueError) as e:
                if attempt + 1 < tries and isinstance(e, httpx.TransportError):
                    await asyncio.sleep(0.5)
                    continue
                raise Aria2Unreachable(f"aria2c inacessível ({e.__class__.__name__})") from e
            except httpx.HTTPError as e:
                raise Aria2Error(f"aria2c inacessível ({e.__class__.__name__})") from e
        if data.get("error"):
            raise Aria2Error(str(data["error"].get("message") or data["error"]))
        return data.get("result")

    async def add_uri(self, uris: list[str], options: dict | None = None) -> str:
        return await self.call("aria2.addUri", uris, options or {})

    async def tell_status(self, gid: str) -> dict:
        return await self.call("aria2.tellStatus", gid)

    async def get_files(self, gid: str) -> list[dict]:
        return await self.call("aria2.getFiles", gid)

    async def pause(self, gid: str):
        return await self.call("aria2.forcePause", gid)

    async def pause_gid(self, gid: str):
        return await self.call("aria2.pause", gid)

    async def unpause(self, gid: str):
        return await self.call("aria2.unpause", gid)

    async def remove(self, gid: str):
        return await self.call("aria2.forceRemove", gid)

    async def remove_result(self, gid: str):
        return await self.call("aria2.removeDownloadResult", gid)

    async def change_option(self, gid: str, options: dict):
        return await self.call("aria2.changeOption", gid, options)

    async def version(self) -> dict:
        return await self.call("aria2.getVersion")

    async def shutdown(self):
        return await self.call("aria2.forceShutdown")

    async def aclose(self) -> None:
        await self._client.aclose()


class Aria2Process:
    """Sobe o aria2c na primeira necessidade e o encerra no shutdown do Hub."""

    def __init__(self, exe: Path, work_dir: Path):
        self.exe = Path(exe)
        self.work_dir = Path(work_dir)
        self.proc: subprocess.Popen | None = None
        self.rpc: Aria2RPC | None = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def start(self, timeout: float = 8.0) -> Aria2RPC:
        if self.running and self.rpc:
            return self.rpc
        self.work_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.work_dir / "aria2.log"
        port, secret = free_port(), secrets.token_hex(16)
        args = [str(self.exe), "--enable-rpc=true", "--rpc-listen-all=false", f"--rpc-listen-port={port}",
                f"--rpc-secret={secret}", "--rpc-allow-origin-all=false", "--bt-save-metadata=true",
                "--bt-load-saved-metadata=true", "--pause-metadata=true", "--seed-time=0", "--continue=true",
                "--file-allocation=none", "--max-concurrent-downloads=5", "--follow-torrent=true",
                "--auto-file-renaming=false", "--allow-overwrite=false", "--enable-dht=true",
                "--bt-enable-lpd=true", "--enable-peer-exchange=true",
                f"--dht-file-path={self.work_dir / 'dht.dat'}", "--dht-entry-point=router.bittorrent.com:6881",
                "--bt-prioritize-piece=head=10M,tail=10M", "--console-log-level=warn", "--summary-interval=0",
                "--enable-color=false", f"--log={log_path}", "--log-level=warn",
                f"--dir={self.work_dir}", f"--stop-with-process={os.getpid()}"]
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, cwd=str(self.work_dir),
                                     **platform_os.subprocess_kwargs())
        rpc = Aria2RPC(f"http://127.0.0.1:{port}/jsonrpc", secret)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                await rpc.version()
                self.rpc = rpc
                return rpc
            except Aria2Error:
                await asyncio.sleep(0.2)
        await rpc.aclose()
        await self.stop()
        detail = ""
        try:
            detail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-300:]
        except OSError:
            pass
        raise Aria2Error(f"o aria2c não iniciou{f': {detail}' if detail else ''}")

    async def stop(self) -> None:
        if self.rpc:
            try:
                await self.rpc.shutdown()
            except Aria2Error:
                pass
            await self.rpc.aclose()
            self.rpc = None
        if self.proc is not None:
            try:
                await asyncio.to_thread(self.proc.wait, 3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    await asyncio.to_thread(self.proc.wait, 2)
            self.proc = None
