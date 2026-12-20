"""Fila única de tradução por episódio: um lote por vez, priorizado pelo ponto que o usuário assiste."""
from __future__ import annotations

import asyncio
import bisect
import itertools
import logging
from typing import Any, Callable

from .standalone_engine import BATCH, CONTEXT, EngineError

log = logging.getLogger("aiyori.hub.queue")

Key = tuple[str, str, str]
UNUSABLE = "o provedor não devolveu uma tradução utilizável; tente outro modelo."
CANCELLED = "cancelado"


class TranslationJob:
    def __init__(self, key: Key, texts: list[str], source: str, target: str, engine: Any,
                 glossary: list[tuple[str, str]] | None, foreground: bool):
        self.key = key
        self.texts = list(texts)
        self.source, self.target = source, target
        self.engine, self.glossary = engine, glossary
        self.foreground = foreground
        self.touched = 0
        self.focus = 0
        # Mesma partição de StandaloneEngine.translate(): o memo do motor continua valendo.
        todo = [i for i, t in enumerate(self.texts) if str(t).strip()]
        starts = range(0, len(todo), BATCH)
        self.batches = [todo[s:s + BATCH] for s in starts]
        self.contexts = [[self.texts[i] for i in todo[max(0, s - CONTEXT):s]] for s in starts]
        self._firsts = [b[0] for b in self.batches]
        self.status = ["pending"] * len(self.batches)
        self.tr = [""] * len(self.texts)
        self.state = "running"
        self.error: str | None = None
        self.missing = 0
        self.executed = 0
        self.cancelled = False
        self._changed = asyncio.Event()

    def batch_of(self, index: int) -> int:
        return max(0, bisect.bisect_right(self._firsts, index) - 1)

    def has_pending(self) -> bool:
        return self.state == "running" and "pending" in self.status

    def next_batch(self) -> int:
        f = min(self.batch_of(self.focus), len(self.batches) - 1)
        ahead = [b for b in range(f, len(self.batches)) if self.status[b] == "pending"]
        behind = [b for b in range(f - 1, -1, -1) if self.status[b] == "pending"]
        return (ahead + behind)[0]

    def notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def snapshot(self) -> dict:
        return {"tr": list(self.tr), "done": self.status.count("done"), "total": len(self.batches),
                "state": self.state, "error": self.error, "missing": self.missing}


class TranslationQueue:
    def __init__(self, on_complete: Callable[[Key, list[str]], None]):
        self.on_complete = on_complete
        self.jobs: dict[Key, TranslationJob] = {}
        self._tick = itertools.count(1)
        self._wake: asyncio.Event | None = None
        self._runner: asyncio.Task | None = None

    def ensure(self, key: Key, texts: list[str], source: str, target: str, engine: Any,
               glossary: list[tuple[str, str]] | None, *, focus: int = 0,
               foreground: bool = True) -> TranslationJob:
        job = self.jobs.get(key)
        if job is None:
            job = TranslationJob(key, texts, source, target, engine, glossary, foreground)
            if not job.batches:
                job.state = "done"
                self._complete(job)
                return job
            self.jobs[key] = job
        job.foreground = job.foreground or foreground
        job.focus = focus
        job.touched = next(self._tick)
        self._start()
        self._wake.set()
        return job

    async def wait_index(self, job: TranslationJob, index: int, timeout: float) -> dict:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while job.state == "running" and job.batches and job.status[job.batch_of(index)] != "done":
            remaining = deadline - loop.time()
            if remaining <= 0 or not await self._wait_change(job, remaining):
                break
        return job.snapshot()

    async def wait_done(self, job: TranslationJob) -> dict:
        while job.state == "running":
            await self._wait_change(job, None)
        return job.snapshot()

    def cancel(self, key: Key) -> None:
        job = self.jobs.pop(key, None)
        if job is not None:
            self._abort(job)

    def close(self) -> None:
        for job in list(self.jobs.values()):
            self._abort(job)
        self.jobs.clear()
        if self._runner is not None and not self._runner.done():
            self._runner.cancel()
        self._runner = None

    # ---- interno -------------------------------------------------------
    @staticmethod
    async def _wait_change(job: TranslationJob, timeout: float | None) -> bool:
        try:
            await asyncio.wait_for(job._changed.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def _start(self) -> None:
        if self._runner is None or self._runner.done():
            self._wake = asyncio.Event()
            self._runner = asyncio.get_running_loop().create_task(self._run())

    @staticmethod
    def _abort(job: TranslationJob) -> None:
        job.cancelled = True
        if job.state == "running":
            job.state, job.error = "error", CANCELLED
        job.notify()

    def _pick(self) -> TranslationJob | None:
        ready = [j for j in self.jobs.values() if j.has_pending()]
        return max(ready, key=lambda j: (j.foreground, j.touched), default=None)

    async def _run(self) -> None:
        while True:
            job = self._pick()
            if job is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            b = job.next_batch()
            job.status[b] = "running"
            idx = job.batches[b]
            try:
                part = await job.engine.translate_batch([job.texts[i] for i in idx], job.contexts[b],
                                                        job.source, job.target, job.glossary)
                raw_part = list(part)
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as e:  # noqa: BLE001 — o runner não pode morrer por um provedor
                if not job.cancelled:
                    if not isinstance(e, EngineError):
                        log.warning("lote falhou: %s", e)
                    self._finish(job, str(e) or type(e).__name__)
                continue
            if job.cancelled:
                continue
            values = [str(v or "") for v in raw_part[:len(idx)]]
            values += [""] * (len(idx) - len(values))
            job.executed += 1
            if job.executed == 1 and not any(v.strip() for v in values):
                self._finish(job, UNUSABLE)
                continue
            for i, v in zip(idx, values):
                job.tr[i] = v
            job.missing += sum(1 for v in values if not v.strip())
            job.status[b] = "done"
            if "pending" not in job.status:
                job.state = "done"
                self._finish(job, None)
            else:
                job.notify()

    def _finish(self, job: TranslationJob, error: str | None) -> None:
        if error is not None:
            job.state, job.error = "error", error
        if self.jobs.get(job.key) is job:
            del self.jobs[job.key]
        if error is None and job.missing == 0:
            self._complete(job)
        job.notify()

    def _complete(self, job: TranslationJob) -> None:
        try:
            self.on_complete(job.key, list(job.tr))
        except Exception:  # noqa: BLE001
            log.exception("on_complete falhou para %s", job.key)
