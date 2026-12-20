"""Pré-preparo do próximo episódio: um por vez, em baixa prioridade, sem competir com a reprodução."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from . import media

log = logging.getLogger(__name__)


class Prewarm:
    def __init__(self, jobs: media.PrepareJobs, busy: Callable[[], bool],
                 video: Callable[[str, dict], Awaitable[tuple | None]],
                 subtitles: Callable[[str, dict], Awaitable[None]], poll: float = 1.0):
        self.jobs, self.busy, self.video, self.subtitles, self.poll = jobs, busy, video, subtitles, poll
        self.fid = ""
        self.key = ""
        self.state = "idle"
        self.percent = 0.0
        self._skip_video = False
        self._task: asyncio.Task | None = None

    def view(self, fid: str = "") -> dict:
        if fid and fid != self.fid:
            return {"file_id": fid, "state": "idle", "percent": 0}
        return {"file_id": self.fid, "state": self.state, "percent": self.percent}

    async def request(self, fid: str, options: dict) -> dict:
        if fid == self.fid and self._task and not self._task.done():
            return self.view()
        await self.cancel()
        self.fid, self.key, self.state, self.percent, self._skip_video = fid, "", "waiting", 0.0, False
        self._task = asyncio.create_task(self._run(fid, options))
        return self.view()

    def claim(self, fid: str) -> None:
        """O player abriu este arquivo: o vídeo passa a ser dele (as legendas continuam sendo aquecidas)."""
        if fid == self.fid:
            self._skip_video = True

    async def cancel(self, fid: str = "") -> bool:
        task = self._task
        if not task or task.done() or (fid and fid != self.fid):
            return False
        task.cancel()
        await asyncio.to_thread(self.jobs.cancel_background, self.key)   # job já promovido pelo player continua
        media.kill_low()
        try:
            await task
        except asyncio.CancelledError:
            pass
        self.state = "idle"
        return True

    async def _run(self, fid: str, options: dict) -> None:
        media.LOW_PRIORITY.set(True)          # vale para esta task e para as threads que ela abre
        try:
            spec = await self.video(fid, options)
            if spec:
                key, src, mode, audio, duration, source = spec
                self.key = key
                while not self._skip_video:
                    st = self.jobs.status(key)
                    if st and st["state"] == "ready":
                        break
                    if st and st["state"] == "error":
                        self.state = "error"
                        return
                    if st:
                        self.state, self.percent = "video", st.get("percent", 0)
                    elif self.busy():
                        self.state = "waiting"
                    else:
                        self.jobs.start(key, src, mode, audio, duration=duration, source=source, low=True)
                        continue
                    await asyncio.sleep(self.poll)
            self.state = "subtitles"
            await self.subtitles(fid, options)
            self.state, self.percent = "ready", 100
        except Exception:  # noqa: BLE001 — pré-preparo é oportunista: o player prepara normalmente
            log.warning("pré-preparo falhou", exc_info=True)
            self.state = "error"
