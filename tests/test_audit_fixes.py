"""Regressões da auditoria prática: cancelar download (corrida e pasta vazia) e entidades HTML do Cinemeta."""
from __future__ import annotations

import asyncio
from pathlib import Path

from hub.db import Database
from hub.downloaders.aria2 import Aria2Error
from hub.downloaders.pipeline import DownloadManager
from hub.stremio import norm_meta


class SlowAria2:
    """RPC em memória com latência, para o monitor e o cancelamento se cruzarem."""

    def __init__(self):
        self.live: dict[str, Path] = {}
        self.seq = 0

    async def add_uri(self, uris, options):
        self.seq += 1
        gid = f"g{self.seq}"
        part = Path(options["dir"]) / "video.mkv"
        part.write_bytes(b"0" * 10)
        self.live[gid] = part
        return gid

    async def tell_status(self, gid):
        await asyncio.sleep(0.02)
        if gid not in self.live:
            raise Aria2Error(f"GID {gid} is not found")
        return {"status": "active", "totalLength": "100", "completedLength": "10", "downloadSpeed": "1"}

    async def get_files(self, gid):
        return [{"index": "1", "path": str(self.live[gid]), "length": "100", "completedLength": "10"}]

    async def remove(self, gid):
        self.live.pop(gid, None)

    async def remove_result(self, gid):
        return None


def _manager(tmp_path: Path, rpc: SlowAria2, keep: list[Path]) -> DownloadManager:
    async def provider():
        return rpc

    async def finisher(row):
        return None

    return DownloadManager(Database(tmp_path / "hub.db"), provider, finisher, interval=3600,
                           keep_dirs=lambda: keep)


async def _add(manager: DownloadManager, dest: Path, n: int) -> dict:
    return await manager.add(f"https://feed.example/{n}.mkv", title=f"t{n}", anilist_id=None,
                             episode=None, dest_dir=dest)


def test_cancel_never_loses_the_race_against_the_monitor(tmp_path: Path):
    async def run():
        rpc, root = SlowAria2(), tmp_path / "lib"
        manager = _manager(tmp_path, rpc, [root])
        for n in range(10):
            row = await _add(manager, root / f"t{n}", n)
            poll = asyncio.create_task(manager.refresh())
            await asyncio.sleep(0.005)          # o monitor já leu a linha e espera o aria2c
            await manager.cancel(row["id"])
            await poll
            assert manager.db.dl_get(row["id"])["status"] == "canceled"

    asyncio.run(run())


def test_cancel_removes_only_the_emptied_subfolder(tmp_path: Path):
    async def run():
        rpc, root = SlowAria2(), tmp_path / "lib"
        manager = _manager(tmp_path, rpc, [root])

        sub = await _add(manager, root / "Show", 1)
        await manager.cancel(sub["id"])
        assert not (root / "Show").exists() and root.is_dir()

        keeps = await _add(manager, root / "Kept", 2)
        (root / "Kept" / "other.mkv").write_bytes(b"x")
        await manager.cancel(keeps["id"])
        assert (root / "Kept" / "other.mkv").is_file()

        at_root = await _add(manager, root, 3)
        await manager.cancel(at_root["id"])
        assert root.is_dir()

        outside = await _add(manager, tmp_path / "elsewhere", 4)
        await manager.cancel(outside["id"])
        assert (tmp_path / "elsewhere").is_dir()

    asyncio.run(run())


def test_cinemeta_html_entities_are_decoded():
    meta = norm_meta({"id": "tt0063350", "type": "movie", "name": "Tom &amp; Jerry",
                      "description": "It&#39;s here", "cast": ["Judith O&apos;Dea"],
                      "director": ["Jos&eacute;"]}, "movie")
    assert meta["title"] == "Tom & Jerry"
    assert meta["overview"] == "It's here"
    assert meta["cast"] == ["Judith O'Dea"]
    assert meta["director"] == ["José"]
