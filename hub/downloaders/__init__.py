"""Motores de download (Fase 3: aria2c RPC / qBittorrent Web API). Só a interface nesta fase."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass


@dataclass
class DownloadJob:
    id: str
    name: str
    state: str = "queued"        # queued | downloading | paused | done | error
    progress: float = 0.0        # 0..1
    speed: int = 0               # bytes/s
    dest: str = ""
    error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


class Downloader(ABC):
    id: str = ""
    name: str = ""

    @abstractmethod
    async def available(self) -> bool:
        """O motor está instalado/acessível?"""

    @abstractmethod
    async def add(self, uri: str, dest: str) -> DownloadJob: ...

    @abstractmethod
    async def jobs(self) -> list[DownloadJob]: ...

    @abstractmethod
    async def cancel(self, job_id: str) -> bool: ...


_REGISTRY: dict[str, Downloader] = {}


def register(dl: Downloader) -> None:
    if not dl.id:
        raise ValueError("downloader sem id")
    _REGISTRY[dl.id] = dl


def get(dl_id: str) -> Downloader | None:
    return _REGISTRY.get(dl_id)


def available() -> list[dict]:
    return [{"id": d.id, "name": d.name} for d in _REGISTRY.values()]
