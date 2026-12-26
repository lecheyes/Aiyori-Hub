"""Fila de downloads (tabela `downloads`) sobre o aria2c + pipeline pós-download.

Estados: metadata → (choose) → downloading → registering → translating → (converting) → ready | downloaded,
além de paused, error, canceled e interrupted (Hub reiniciado no meio do download).
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable, Iterable

from ..scanner import VIDEO_EXT, parse_release
from .aria2 import Aria2Error, Aria2RPC, Aria2Unreachable
from .torrent import TorrentError, describe_aria2, short_names

log = logging.getLogger("aiyori.downloads")

POLLED = ("metadata", "downloading")
ACTIVE = (*POLLED, "registering", "translating", "converting")
CLEARABLE = ("ready", "downloaded", "canceled")
RESTARTABLE = ("interrupted", "error", "canceled")
MAX_RPC_FAILS = 6        # ~1,5 min sem resposta (timeout de 15 s) antes de desistir de um aria2c vivo
REATTACH = ("active", "waiting", "paused", "complete")

RpcProvider = Callable[[], Awaitable[Aria2RPC]]
# resolver(url) -> ("torrent", bytes) | ("magnet", uri) | ("direct", url); None = tudo vai direto ao aria2c
Resolver = Callable[[str], Awaitable[tuple]]
# finisher(row, paths, set_status(status, **campos)) -> campos finais (status, file_path, file_id, error)
Finisher = Callable[[dict, list[Path], Callable[..., None]], Awaitable[dict]]


EXTRA_RE = re.compile(r"(?i)\b(NC(OP|ED)\d*|OP\d*|ED\d*|creditless|preview|PV\d*|trailer|menu|extras?|specials|special(?=\s*(?:\d|[\]\)]|$))|bonus|SP\d*)\b")


def _rel_parts(p: Path, root: str | None) -> tuple[str, ...]:
    if root:
        try:
            return p.relative_to(root).parts
        except ValueError:
            pass
    return (p.name,) if p.is_absolute() else p.parts


def file_list(raw: list[dict], root: str | None = None) -> list[dict]:
    """Arquivos do aria2 → [{index, name, length, video, episode, extra}] (sem caminho absoluto)."""
    out = []
    for f in raw or []:
        p = Path(str(f.get("path") or ""))
        if not p.name or p.name.startswith("[METADATA]"):
            continue
        parts = _rel_parts(p, root)
        check = (*parts[:-1], Path(parts[-1]).stem) if parts else ()
        out.append({"index": int(f.get("index") or 0), "name": p.name, "length": int(f.get("length") or 0),
                    "video": p.suffix.lower() in VIDEO_EXT, "episode": parse_release(p.name).episode,
                    "extra": any(EXTRA_RE.search(part) for part in check)})
    return out


def source_key(uri: str) -> str:
    """Identidade de um release: o infohash do magnet (trackers e `dn` variam) ou a própria URL."""
    if uri.startswith("magnet:?"):
        hit = re.search(r"xt=urn:btih:([0-9a-z]+)", uri, re.I)
        if hit:
            return "btih:" + hit.group(1).lower()
    return uri


def choose_files(files: list[dict], episode: int | None, mode: str = "auto",
                 judge: Callable[[str], object] | None = None) -> list[int] | None:
    """Índices a baixar, ou None quando o usuário precisa escolher."""
    if not files:
        return None
    videos = [f for f in files if f["video"]]
    if mode == "choose" and len(files) > 1:
        return None
    if not videos:
        return [f["index"] for f in files]
    cands = [f for f in videos if not f.get("extra")] or videos
    if len(cands) == 1:
        return [cands[0]["index"]]
    if episode is None:
        return [f["index"] for f in cands]
    eps = []
    for f in cands:
        ep = judge(f["name"]).episode if judge else None
        eps.append(ep if ep is not None else f["episode"])
    hit = [f for f, ep in zip(cands, eps) if ep == episode]
    if len(hit) == 1:
        return [hit[0]["index"]]
    if hit:
        return None
    known = sorted((ep, f) for f, ep in zip(cands, eps) if ep is not None)
    nums = [ep for ep, _ in known]
    if len(known) == len(cands) and len(set(nums)) == len(nums) and nums[-1] - nums[0] == len(nums) - 1 \
            and nums[0] > len(cands) \
            and 1 <= episode <= len(cands):
        return [known[episode - 1][1]["index"]]
    return None


class DownloadManager:
    def __init__(self, db, rpc: RpcProvider, finisher: Finisher, interval: float = 1.0,
                 resolver: Resolver | None = None, alive: Callable[[], bool] | None = None,
                 on_complete: Callable[[dict], Awaitable[None] | None] | None = None,
                 judge_for: Callable[[int | None], Callable[[str], object] | None] | None = None,
                 keep_dirs: Callable[[], Iterable[Path]] | None = None):
        self.db = db
        self.keep_dirs = keep_dirs    # raízes de download/biblioteca: nunca apagadas, só subpastas vazias delas
        self.judge_for = judge_for
        self.alive = alive            # None = sem processo próprio (testes/RPC externo)
        self.on_complete = on_complete
        self._fails: dict[str, int] = {}
        self._options: dict[str, dict[str, str]] = {}
        self.resolver = resolver
        self._add_lock = asyncio.Lock()   # duplo clique não cria dois registros
        self.rpc = rpc
        self.finisher = finisher
        self.interval = interval
        self._task: asyncio.Task | None = None
        self._post: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()
        for row in db.dl_list():   # gids de uma execução anterior não valem mais
            if row["status"] == "converting":   # o vídeo já está registrado; o player converte ao abrir
                db.dl_update(row["id"], status="downloaded", progress=1.0, error=None)
            elif row["status"] in (*ACTIVE, "paused", "choose"):
                db.dl_update(row["id"], status="interrupted", speed_bps=0, eta_seconds=None,
                             error="Interrompido ao reiniciar o Hub. Use Retomar.")

    # ---- consulta ----------------------------------------------------------------
    def items(self) -> list[dict]:
        return self.db.dl_list()

    def active_count(self, rows: list[dict] | None = None) -> int:
        rows = self.db.dl_list() if rows is None else rows
        return sum(1 for r in rows if r["status"] in (*ACTIVE, "paused", "choose"))

    def _has_active(self, rows: list[dict] | None = None) -> bool:
        rows = self.db.dl_list() if rows is None else rows
        return any(r["status"] in ACTIVE for r in rows)

    # ---- ações -------------------------------------------------------------------
    async def add(self, uri: str, *, title: str, anilist_id: int | None, episode: int | None,
                  dest_dir: Path, mode: str = "auto", tmdb_key: str | None = None,
                  season_number: int | None = None, selected: list[int] | None = None,
                  aria2_options: dict[str, str] | None = None) -> dict:
        """Enfileira; um release já na fila (ou com erro) reaproveita o mesmo registro (`reused`)."""
        async with self._add_lock:
            old = self._same_release(uri, episode)
            if old and old["status"] in (*ACTIVE, "paused", "choose"):
                if old["episode_number"] not in (None, episode) and episode is not None:
                    raise ValueError("este pacote já está na fila para outro episódio; aguarde ou cancele-o")
                if aria2_options:
                    self._options[old["id"]] = {k: str(v) for k, v in aria2_options.items()}
                return {**old, "reused": "active"}
            rpc = await self.rpc()
            dest_path = Path(dest_dir).resolve()
            dest_path.mkdir(parents=True, exist_ok=True)
            if old:
                if aria2_options:
                    self._options[old["id"]] = {k: str(v) for k, v in aria2_options.items()}
                changed = {"episode_number": episode, "anilist_id": anilist_id, "mode": mode,
                           "source_uri": uri, "dest_dir": str(dest_path),
                           "tmdb_key": tmdb_key, "season_number": season_number}
                if old["episode_number"] != episode:
                    changed["selected_files"] = []
                self.db.dl_update(old["id"], **changed)
                return {**await self._restart(old["id"], rpc), "reused": "retried"}
            row = self.db.dl_insert({"gid": None, "anilist_id": anilist_id, "episode_number": episode,
                                     "title": title, "source_uri": uri, "dest_dir": str(dest_path), "mode": mode,
                                     "tmdb_key": tmdb_key, "season_number": season_number, "status": "metadata",
                                     "selected_files": selected or []})
            if aria2_options:
                self._options[row["id"]] = {k: str(v) for k, v in aria2_options.items()}
            try:
                row = await self._launch(row, rpc)
            except Aria2Error:
                self._options.pop(row["id"], None)
                self.db.dl_delete(row["id"])
                raise
        self.ensure_loop()
        return row

    def _same_release(self, uri: str, episode: int | None) -> dict | None:
        key = source_key(uri)
        rows = [r for r in self.db.dl_list() if source_key(r["source_uri"]) == key]
        for r in rows:
            if r["status"] in (*ACTIVE, "paused", "choose"):
                return r
        return next((r for r in rows if r["status"] in RESTARTABLE
                     and (r["episode_number"] == episode or episode is None)), None)

    async def _launch(self, row: dict, rpc: Aria2RPC) -> dict:
        """Cria um GID novo no aria2c para o registro (que precisa estar sem GID)."""
        uri, dl_id = row["source_uri"], row["id"]
        kind, payload = "magnet" if uri.startswith("magnet:") else "direct", uri
        self.db.dl_update(dl_id, gid=None, status="metadata", progress=0, speed_bps=0, eta_seconds=None,
                          error=None, error_code=None, error_detail=None)
        if kind == "direct" and self.resolver:
            try:
                kind, payload = await self.resolver(uri)
            except TorrentError as e:
                log.warning("download %s: %s", dl_id, e)
                return self.db.dl_update(dl_id, status="error", error=str(e), error_detail=str(e.__cause__ or ""))
        if self.db.dl_get(dl_id)["status"] != "metadata":   # cancelado enquanto o .torrent vinha
            return self.db.dl_get(dl_id)
        # check-integrity: num novo GID, o que já está no disco é conferido e aproveitado (sem erro 13)
        try:
            dest_dir = Path(row["dest_dir"]).resolve()
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return self.db.dl_update(dl_id, status="error", error=f"pasta de downloads inválida: {e.strerror or e}")
        extra_opts = self._options.get(dl_id) or {}
        options = {**extra_opts, "dir": str(dest_dir), "check-integrity": "true"}
        async with self._lock:   # o monitor não pode ver o GID pausado antes da seleção dos arquivos
            current = self.db.dl_get(dl_id)
            if current["status"] != "metadata":   # cancelado enquanto esperava o lock
                return current
            if kind == "torrent":
                gid = await rpc.call("aria2.addTorrent", base64.b64encode(payload).decode(), [],
                                     {**options, "pause": "true"})
                try:
                    await self._on_metadata(rpc, self.db.dl_get(dl_id), gid)
                except Aria2Error:
                    await self._drop(rpc, gid)
                    raise
                return self.db.dl_get(dl_id)
            gid = await rpc.add_uri([payload], options)
            return self.db.dl_update(dl_id, gid=gid, status="metadata" if kind == "magnet" else "downloading")

    async def _restart(self, dl_id: str, rpc: Aria2RPC) -> dict:
        """GID em `error`/`removed` não aceita unpause: descarta o antigo e enfileira outro."""
        row = self._row(dl_id)
        self._fails.pop(dl_id, None)
        if row["gid"]:
            try:   # o GID antigo ainda vive no aria2c (ex.: só o RPC demorou)? reaproveita em vez de duplicar
                st = await rpc.tell_status(row["gid"])
            except Aria2Error:
                st = {}
            if st.get("status") in REATTACH:
                if st["status"] == "paused" and (row["files"] or not row["source_uri"].startswith("magnet:")):
                    await rpc.unpause(row["gid"])
                row = self.db.dl_update(dl_id, status="downloading" if row["files"] or st.get("followedBy") is None
                                        else "metadata", error=None, error_code=None, error_detail=None)
                self.ensure_loop()
                return row
            await self._drop(rpc, row["gid"])
        try:
            row = await self._launch(row, rpc)
        except Aria2Error as e:
            self.db.dl_update(dl_id, status="error", error=f"aria2c: {e}")
            raise
        self.ensure_loop()
        return row

    async def _drop(self, rpc: Aria2RPC, gid: str) -> None:
        for call in (rpc.remove, rpc.remove_result):   # o primeiro falha se o GID já parou: tudo bem
            try:
                await call(gid)
            except Aria2Error:
                pass

    async def pause(self, dl_id: str) -> dict:
        row = self._row(dl_id)
        if row["status"] not in POLLED or not row["gid"]:
            raise ValueError("só dá para pausar um download em andamento")
        await (await self.rpc()).pause(row["gid"])
        return self.db.dl_update(dl_id, status="paused", speed_bps=0, eta_seconds=None)

    async def resume(self, dl_id: str) -> dict:
        async with self._add_lock:
            row = self._row(dl_id)
            if row["status"] == "paused":
                await (await self.rpc()).unpause(row["gid"])
                st = "downloading" if row["files"] or not row["source_uri"].startswith("magnet:") else "metadata"
                row = self.db.dl_update(dl_id, status=st, error=None)
            elif row["status"] in RESTARTABLE:
                row = await self._restart(dl_id, await self.rpc())
            else:
                raise ValueError("este download não está pausado nem interrompido")
        self.ensure_loop()
        return row

    async def set_options(self, dl_id: str, options: dict[str, str]) -> bool:
        """Atualiza opções dinâmicas no aria2 para o download (e persiste para reaplicar pós-metadados)."""
        clean = {k: str(v) for k, v in (options or {}).items()}
        if not clean:
            return False
        self._options.setdefault(dl_id, {}).update(clean)
        row = self.db.dl_get(dl_id)
        if not row or not row.get("gid") or row["status"] not in (*POLLED, "paused"):
            return False
        await (await self.rpc()).change_option(row["gid"], clean)
        return True

    async def pause_auto(self, dl_id: str) -> bool:
        row = self.db.dl_get(dl_id)
        if not row or not row.get("gid") or row["status"] not in POLLED:
            return False
        await (await self.rpc()).pause_gid(row["gid"])
        self.db.dl_update(dl_id, status="paused", speed_bps=0, eta_seconds=None)
        return True

    async def resume_auto(self, dl_id: str) -> bool:
        row = self.db.dl_get(dl_id)
        if not row or not row.get("gid") or row["status"] not in (*POLLED, "paused"):
            return False
        await (await self.rpc()).unpause(row["gid"])
        st = "downloading" if row["files"] or not row["source_uri"].startswith("magnet:") else "metadata"
        self.db.dl_update(dl_id, status=st, error=None)
        self.ensure_loop()
        return True

    async def cancel(self, dl_id: str) -> dict:
        # mesmo lock do monitor: sem ele, um refresh em andamento vê o GID removido e grava "interrompido"
        async with self._lock:
            row = await self._cancel_locked(dl_id)
        self._prune_dest(row)
        return row

    async def _cancel_locked(self, dl_id: str) -> dict:
        row = self._row(dl_id)
        if row["status"] in ("ready", "downloaded", "canceled"):
            return row
        if row["gid"] and row["status"] in (*POLLED, "paused", "choose"):
            try:
                rpc = await self.rpc()
            except Aria2Error:
                rpc = None            # aria2c parado: nada vivo para cancelar
            partial: list[str] = []
            try:
                if rpc is None:
                    raise Aria2Error("sem aria2c")
                partial = [f["path"] for f in await rpc.get_files(row["gid"])
                           if f.get("path") and int(f.get("completedLength") or 0) < int(f.get("length") or 0)]
            except (Aria2Error, ValueError, TypeError):
                pass
            try:
                if rpc is None:
                    raise Aria2Error("sem aria2c")
                await rpc.remove(row["gid"])
            except Aria2Error as e:
                if rpc is None:
                    return self.db.dl_update(dl_id, status="canceled", speed_bps=0, eta_seconds=None)
                # "GID não encontrado" = já parou; qualquer outra coisa com o item ainda vivo NÃO pode virar "cancelado"
                try:
                    alive = (await rpc.tell_status(row["gid"])).get("status") in ("active", "waiting", "paused")
                except Aria2Error:
                    alive = False
                if alive:
                    raise Aria2Error(f"não foi possível cancelar no aria2c: {e}") from e
            try:
                await rpc.remove_result(row["gid"])
            except Aria2Error:
                pass
            self._discard_partial(row, partial)
        return self.db.dl_update(dl_id, status="canceled", speed_bps=0, eta_seconds=None)

    def _prune_dest(self, row: dict) -> None:
        """Remove a pasta de destino de um download cancelado se ficou vazia e é subpasta de uma raiz."""
        base = row.get("dest_dir")
        if not base or row["status"] != "canceled" or not self.keep_dirs:
            return
        try:
            target = Path(base).resolve()
            roots = [Path(r).resolve() for r in self.keep_dirs()]
            if target in roots or not any(r in target.parents for r in roots):
                return
            target.rmdir()      # só apaga pasta vazia
        except OSError:
            return

    @staticmethod
    def _discard_partial(row: dict, paths: list[str]) -> None:
        """Apaga só os arquivos incompletos (e o .aria2) deste download, e só dentro da pasta de destino dele."""
        base = row.get("dest_dir")
        if not base:
            return
        try:
            root = Path(base).resolve()
        except OSError:
            return
        for raw in paths:
            for suffix in ("", ".aria2"):
                try:
                    p = Path(raw + suffix).resolve()
                    if p != root and root in p.parents and p.is_file():
                        p.unlink()
                except OSError:
                    continue

    async def select(self, dl_id: str, indexes: list[int]) -> dict:
        row = self._row(dl_id)
        if row["status"] != "choose":
            raise ValueError("este download não está aguardando a escolha de arquivos")
        valid = {f["index"] for f in row["files"]}
        pick = sorted({int(i) for i in indexes if int(i) in valid})
        if not pick:
            raise ValueError("escolha ao menos um arquivo")
        await self._start_selected(row, row["gid"], pick)
        self.ensure_loop()
        return self.db.dl_get(dl_id)

    async def remove(self, dl_id: str) -> bool:
        self._row(dl_id)
        await self.cancel(dl_id)
        return self.db.dl_delete(dl_id)

    def clear(self) -> int:
        return self.db.dl_clear(CLEARABLE)

    def _row(self, dl_id: str) -> dict:
        row = self.db.dl_get(dl_id)
        if not row:
            raise KeyError(dl_id)
        return row

    # ---- monitoramento -----------------------------------------------------------
    def ensure_loop(self, rows: list[dict] | None = None) -> None:
        if self._task and not self._task.done():
            return
        if self._has_active(rows):
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception:  # noqa: BLE001 — o laço não pode morrer por um item
                log.exception("falha ao atualizar downloads")
            if not self._has_active():
                return
            await asyncio.sleep(self.interval)

    async def refresh(self) -> None:
        async with self._lock:
            rows = [r for r in self.db.dl_list() if r["status"] in POLLED and r["gid"]]
            if not rows:
                return
            try:
                rpc = await self.rpc()
            except Aria2Error as e:
                for r in rows:
                    self.db.dl_update(r["id"], status="error", error=str(e), speed_bps=0)
                return
            for row in rows:
                await self._refresh_one(rpc, row)

    async def _refresh_one(self, rpc: Aria2RPC, row: dict) -> None:
        try:
            st = await rpc.tell_status(row["gid"])
        except Aria2Unreachable as e:
            await self._rpc_hiccup(row, e)
            return
        except Aria2Error as e:
            if "not found" in str(e).lower():   # o aria2c foi reiniciado: o GID antigo não existe mais
                self.db.dl_update(row["id"], status="interrupted", speed_bps=0, eta_seconds=None,
                                  error="O aria2c foi reiniciado durante o download. Use Retomar.")
            else:
                self.db.dl_update(row["id"], status="error", error=f"aria2c: {e}", speed_bps=0)
            return
        self._fails.pop(row["id"], None)
        state = st.get("status")
        followed = st.get("followedBy") or []
        if state == "complete" and followed:        # metadados do torrent/magnet prontos
            await self._on_metadata(rpc, row, followed[0])
            return
        total, done = int(st.get("totalLength") or 0), int(st.get("completedLength") or 0)
        speed = int(st.get("downloadSpeed") or 0)
        prog = {"progress": round(done / total, 4) if total else 0.0, "speed_bps": speed, "total_bytes": total,
                "eta_seconds": int((total - done) / speed) if speed and total else None}
        if state == "complete":
            self.db.dl_update(row["id"], **{**prog, "progress": 1.0, "speed_bps": 0, "eta_seconds": 0})
            files = st.get("files") or await rpc.get_files(row["gid"])
            self._spawn_post(row["id"], files)
            try:
                await rpc.remove_result(row["gid"])
            except Aria2Error:
                pass
        elif state == "error":
            code, detail = int(st.get("errorCode") or 0), str(st.get("errorMessage") or "")
            log.warning("download %s falhou: aria2c errorCode=%s %s", row["id"], code, detail)
            self.db.dl_update(row["id"], status="error", speed_bps=0, eta_seconds=None, error_code=code,
                              error_detail=detail, error=describe_aria2(st, row["dest_dir"]))
        elif state == "removed":
            self.db.dl_update(row["id"], status="canceled", speed_bps=0)
        elif state == "paused":
            self.db.dl_update(row["id"], status="paused", speed_bps=0)
        else:
            self.db.dl_update(row["id"], **prog)

    async def _rpc_hiccup(self, row: dict, e: Exception) -> None:
        """Um timeout isolado não derruba o download: conta falhas seguidas e confere se o processo caiu."""
        n = self._fails[row["id"]] = self._fails.get(row["id"], 0) + 1
        dead = self.alive is not None and not self.alive()
        log.warning("download %s: RPC do aria2c falhou (%s), tentativa %s, processo %s",
                    row["id"], e, n, "parado" if dead else "vivo")
        if dead:
            self._fails.pop(row["id"], None)
            self.db.dl_update(row["id"], status="interrupted", speed_bps=0, eta_seconds=None,
                              error="O aria2c parou inesperadamente. Use Retomar.")
        elif n >= MAX_RPC_FAILS:
            self._fails.pop(row["id"], None)
            self.db.dl_update(row["id"], status="error", speed_bps=0, eta_seconds=None,
                              error=f"O aria2c não respondeu após {n} tentativas ({e}). Use Tentar novamente.")
        else:
            self.db.dl_update(row["id"], speed_bps=0)

    async def _on_metadata(self, rpc: Aria2RPC, row: dict, gid: str) -> None:
        files = file_list(await rpc.get_files(gid), row.get("dest_dir"))
        self.db.dl_update(row["id"], gid=gid, files=files, status="downloading", progress=0)
        prev = [i for i in (row["selected_files"] or []) if i in {f["index"] for f in files}]
        judge = self.judge_for(row.get("anilist_id")) if self.judge_for else None
        pick = prev or choose_files(files, row["episode_number"], row["mode"] or "auto", judge)
        if pick is None:
            self.db.dl_update(row["id"], status="choose", speed_bps=0)
            return
        await self._start_selected(row, gid, pick)

    async def _start_selected(self, row: dict, gid: str, pick: list[int]) -> None:
        rpc = await self.rpc()
        extra_opts = self._options.get(row["id"]) or {}
        options = {**extra_opts, "select-file": ",".join(map(str, pick)), "bt-remove-unselected-file": "true"}
        try:
            renamed = short_names(await rpc.get_files(gid), pick, row["dest_dir"])
        except ValueError as e:
            await self._drop(rpc, gid)
            self.db.dl_update(row["id"], gid=None, selected_files=pick, status="error", error=str(e))
            return
        if renamed:
            options["index-out"] = renamed
        await rpc.change_option(gid, options)
        await rpc.unpause(gid)
        self.db.dl_update(row["id"], gid=gid, selected_files=pick, status="downloading", error=None)

    def _spawn_post(self, dl_id: str, files: list[dict]) -> None:
        self.db.dl_update(dl_id, status="registering")
        task = asyncio.get_running_loop().create_task(self._post_process(dl_id, files))
        self._post.add(task)
        task.add_done_callback(self._post.discard)

    async def _post_process(self, dl_id: str, files: list[dict]) -> None:
        row = self.db.dl_get(dl_id)
        selected = [f for f in files if str(f.get("selected", "true")) == "true"]
        paths = [Path(f["path"]) for f in selected
                 if Path(str(f.get("path") or "")).suffix.lower() in VIDEO_EXT and Path(f["path"]).is_file()]
        try:
            fields = await self.finisher(row, paths, lambda s, **f: self.db.dl_update(dl_id, status=s, **f))
        except Exception as e:  # noqa: BLE001
            log.exception("pós-processamento falhou")
            fields = {"status": "error", "error": f"pós-processamento falhou: {e}"}
        self.db.dl_update(dl_id, **fields)
        self._options.pop(dl_id, None)
        if self.on_complete:
            try:
                res = self.on_complete(self.db.dl_get(dl_id))
                if asyncio.iscoroutine(res):
                    await res
            except Exception:  # noqa: BLE001 — callback pós-conclusão nunca derruba a fila
                log.warning("callback on_complete falhou", exc_info=True)

    async def close(self) -> None:
        for t in [self._task, *self._post]:
            if t and not t.done():
                t.cancel()
        for t in [self._task, *self._post]:
            if t:
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
