"""Integração de players externos (MPV, VLC, MPC-HC ou customizado) com exportação de legendas e IPC."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import platform_os

EXTERNAL_PLAYERS = ("mpv", "vlc", "mpchc", "custom")

_CANDIDATES: dict[str, tuple[tuple[str, ...], tuple[Path, ...]]] = {
    "mpv": (
        ("mpv.exe", "mpv"),
        (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "mpv" / "mpv.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "mpv" / "mpv.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "mpv" / "mpv.exe",
            Path.home() / "scoop" / "shims" / "mpv.exe",
            Path(r"C:\ProgramData\chocolatey\bin\mpv.exe"),
        ),
    ),
    "vlc": (
        ("vlc.exe", "vlc"),
        (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "VideoLAN" / "VLC" / "vlc.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "VideoLAN" / "VLC" / "vlc.exe",
        ),
    ),
    "mpchc": (
        ("mpc-hc64.exe", "mpc-hc.exe"),
        (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MPC-HC" / "mpc-hc64.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "MPC-HC" / "mpc-hc.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "K-Lite Codec Pack" / "MPC-HC64" / "mpc-hc64.exe",
        ),
    ),
}


def detect_players() -> dict[str, dict]:
    """Localiza players externos instalados sem executar nenhum binário."""
    out: dict[str, dict] = {}
    for kind, (names, paths) in _CANDIDATES.items():
        found: str = ""
        for name in names:
            hit = shutil.which(name)
            if hit and Path(hit).is_file():
                found = str(Path(hit).resolve())
                break
        if not found:
            for p in paths:
                if str(p) and p.is_file():
                    found = str(p.resolve())
                    break
        out[kind] = {"available": bool(found), "path": found}
    return out


def resolve_executable(kind: str, custom_path: str = "") -> Path:
    """Valida e retorna o executável do player externo."""
    if kind not in EXTERNAL_PLAYERS:
        raise ValueError("player externo inválido (use mpv, vlc, mpchc ou custom)")
    raw = (custom_path or "").strip()
    if raw:
        p = Path(raw)
        if not p.is_file():
            raise FileNotFoundError(f"Executável não encontrado: {raw}")
        return p
    if kind == "custom":
        raise ValueError("Informe o caminho completo do executável customizado.")
    info = detect_players().get(kind) or {}
    if not info.get("available"):
        raise FileNotFoundError(f"Player {kind.upper()} não encontrado automaticamente. Informe o caminho nas Configurações.")
    return Path(info["path"])


def _srt_ts(sec: float) -> str:
    ms = max(0, int(round(float(sec) * 1000)))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, rem = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"


def export_cues_to_srt(cues: list[dict], dest_dir: Path, fid: str) -> list[Path]:
    """Exporta legenda original e tradução (quando existir) em .srt UTF-8 para uso no player externo."""
    if not cues:
        return []
    dest_dir.mkdir(parents=True, exist_ok=True)
    orig_lines: list[str] = []
    tr_lines: list[str] = []
    for idx, c in enumerate(cues, 1):
        start, end = _srt_ts(c.get("start", 0)), _srt_ts(c.get("end", 0))
        text = str(c.get("text") or "").strip()
        if text:
            orig_lines.append(f"{idx}\n{start} --> {end}\n{text}\n")
        tr = str(c.get("tr") or "").strip()
        if tr:
            tr_lines.append(f"{idx}\n{start} --> {end}\n{tr}\n")
    out: list[Path] = []
    if orig_lines:
        p = dest_dir / f"{fid}.orig.srt"
        p.write_text("\n".join(orig_lines), encoding="utf-8")
        out.append(p)
    if tr_lines:
        p = dest_dir / f"{fid}.tr.srt"
        p.write_text("\n".join(tr_lines), encoding="utf-8")
        out.append(p)
    return out


def _split_extra_args(raw: str) -> list[str]:
    """Divide argumentos extras preservando trechos entre aspas e barras invertidas do Windows."""
    text = (raw or "").strip()
    if not text:
        return []
    out: list[str] = []
    cur: list[str] = []
    quote = ""
    has_tok = False
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
            else:
                cur.append(ch)
        elif ch in ('"', "'"):
            quote = ch
            has_tok = True
        elif ch.isspace():
            if has_tok or cur:
                out.append("".join(cur))
                cur = []
                has_tok = False
        else:
            cur.append(ch)
            has_tok = True
    if has_tok or cur:
        out.append("".join(cur))
    return out


def build_command(kind: str, exe: Path | str, video_path: Path | str, *,
                  sub_files: list[Path | str] | None = None, start_sec: float = 0.0,
                  extra_args: str = "", ipc_pipe: str = "") -> list[str]:
    """Monta argv seguro (lista de strings, sem shell=True) para MPV, VLC, MPC-HC ou customizado."""
    cmd = [str(exe)]
    subs = [str(s) for s in (sub_files or []) if s]
    start_i = max(0, int(start_sec or 0))
    extras = _split_extra_args(extra_args)

    if kind == "mpv":
        cmd.append(str(video_path))
        if ipc_pipe:
            cmd.append(f"--input-ipc-server={ipc_pipe}")
        if start_i > 5:
            cmd.append(f"--start={start_i}")
        if subs:
            cmd.append(f"--sub-file={subs[0]}")
        if len(subs) > 1:
            cmd.append(f"--secondary-sub-file={subs[1]}")
        cmd.extend(extras)
    elif kind == "vlc":
        cmd.append(str(video_path))
        if start_i > 5:
            cmd.append(f"--start-time={start_i}")
        if subs:
            cmd.append(f"--sub-file={subs[0]}")
        cmd.extend(extras)
    elif kind == "mpchc":
        cmd.append(str(video_path))
        if subs:
            cmd.extend(["/sub", subs[0]])
        if start_i > 5:
            cmd.extend(["/start", str(start_i * 1000)])
        cmd.extend(extras)
    else:
        cmd.extend(extras)
        cmd.append(str(video_path))
    return cmd


def parse_mpv_ipc_response(raw_line: str) -> float | None:
    """Extrai valor numérico de resposta JSON IPC do MPV (ex.: time-pos ou duration)."""
    try:
        data = json.loads(raw_line)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("error") != "success":
        return None
    val = data.get("data")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
        return float(val)
    return None


MPV_IPC_TIMEOUT = 1.5  # segundos por consulta (conectar já é imediato)


def _mpv_ipc_reply(pipe_path: str, payload: bytes, timeout: float = 0.0) -> str:
    """Envia `payload` ao named pipe do MPV e devolve a linha de resposta ("" se não vier a tempo).

    E/S sobreposta: um MPV travado não prende a thread nem na escrita nem na leitura.
    """
    import _winapi

    deadline = time.monotonic() + (timeout or MPV_IPC_TIMEOUT)

    def finish(ov) -> int:
        wait_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if _winapi.WaitForMultipleObjects([ov.event], False, wait_ms) != _winapi.WAIT_OBJECT_0:
            ov.cancel()
            ov.GetOverlappedResult(True)  # só libera o buffer depois do cancelamento
            raise TimeoutError("pipe do mpv sem resposta")
        return ov.GetOverlappedResult(True)[0]

    handle = _winapi.CreateFile(pipe_path, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                                _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)
    try:
        finish(_winapi.WriteFile(handle, payload, overlapped=True)[0])
        buf = b""
        while len(buf) < 65536:
            ov = _winapi.ReadFile(handle, 4096, overlapped=True)[0]
            size = finish(ov)
            if not size:
                break
            buf += ov.getbuffer()[:size]
            *lines, buf = buf.split(b"\n")
            for line in lines:
                if b'"event"' not in line:  # o MPV intercala eventos com as respostas
                    return line.decode("utf-8", "replace")
        return ""
    finally:
        _winapi.CloseHandle(handle)


class ExternalPlayerManager:
    """Lança player externo sem console extra e sincroniza progresso do MPV via JSON IPC."""

    def __init__(self, db, cache_dir: Path, *, discord_rpc=None):
        self.db = db
        self.cache_dir = Path(cache_dir)
        self.discord_rpc = discord_rpc
        self._lock = threading.Lock()
        self._stop = False
        self._proc: subprocess.Popen | None = None
        self._state: dict = {
            "running": False, "player": "", "file_id": "",
            "position": 0.0, "duration": 0.0, "ipc_synced": False, "error": "",
        }

    def status(self) -> dict:
        with self._lock:
            st = dict(self._state)
            proc = self._proc
        if proc is not None and proc.poll() is not None:
            with self._lock:
                self._state["running"] = False
                st["running"] = False
        return st

    def launch(self, file_row: dict, kind: str, *, custom_path: str = "", extra_args: str = "",
               start_sec: float = 0.0, sub_files: list[Path] | None = None,
               media_info: dict | None = None) -> dict:
        exe = resolve_executable(kind, custom_path)
        video_path = Path(file_row["path"])
        if not video_path.is_file():
            raise FileNotFoundError("Arquivo de vídeo não encontrado no disco.")
        ipc_pipe = rf"\\.\pipe\aiyori-mpv-{uuid.uuid4().hex[:10]}" if (kind == "mpv" and platform_os.is_windows()) else ""
        cmd = build_command(kind, exe, video_path, sub_files=sub_files,
                            start_sec=start_sec, extra_args=extra_args, ipc_pipe=ipc_pipe)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **platform_os.subprocess_kwargs(),
        )
        with self._lock:
            self._proc = proc
            self._state = {
                "running": True, "player": kind, "file_id": file_row["id"],
                "position": float(start_sec or 0), "duration": 0.0,
                "ipc_synced": False, "error": "",
            }
        if self.discord_rpc is not None and media_info:
            self.discord_rpc.update({
                **media_info,
                "position": float(start_sec or 0),
                "duration": float(media_info.get("duration") or 0),
                "paused": False,
            }, event="play")
        threading.Thread(target=self._watch, args=(proc, file_row["id"], kind, ipc_pipe, media_info), daemon=True).start()
        return self.status()

    def _query_mpv_pipe(self, pipe_path: str, prop: str) -> float | None:
        payload = (json.dumps({"command": ["get_property", prop]}) + "\n").encode("utf-8")
        try:
            return parse_mpv_ipc_response(_mpv_ipc_reply(pipe_path, payload))
        except OSError:
            return None

    def _query_mpv_bool(self, pipe_path: str, prop: str) -> bool | None:
        payload = (json.dumps({"command": ["get_property", prop]}) + "\n").encode("utf-8")
        try:
            data = json.loads(_mpv_ipc_reply(pipe_path, payload))
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and data.get("error") == "success" and isinstance(data.get("data"), bool):
            return data["data"]
        return None

    def _watch(self, proc: subprocess.Popen, fid: str, kind: str, ipc_pipe: str,
               media_info: dict | None = None) -> None:
        last_pos, last_dur = 0.0, 0.0
        last_paused: bool | None = None
        last_rpc_at = 0.0
        try:
            while not self._stop and proc.poll() is None:
                if kind == "mpv" and ipc_pipe:
                    pos = self._query_mpv_pipe(ipc_pipe, "time-pos")
                    dur = self._query_mpv_pipe(ipc_pipe, "duration")
                    paused = self._query_mpv_bool(ipc_pipe, "pause")
                    if pos is not None and dur is not None and dur > 0:
                        last_pos, last_dur = pos, dur
                        self.db.progress_put(fid, pos, dur)
                        with self._lock:
                            if self._proc is proc:
                                self._state.update(position=pos, duration=dur, ipc_synced=True)
                        if self.discord_rpc is not None and media_info:
                            is_paused = bool(paused) if paused is not None else False
                            now = time.monotonic()
                            if last_paused is None or is_paused != last_paused or (now - last_rpc_at) >= 15.0:
                                ev = "pause" if is_paused else "play"
                                self.discord_rpc.update({
                                    **media_info, "position": pos, "duration": dur, "paused": is_paused,
                                }, event=ev)
                                last_paused = is_paused
                                last_rpc_at = now
                time.sleep(2.0)
        finally:
            if last_dur > 0:
                self.db.progress_put(fid, last_pos, last_dur)
            if self.discord_rpc is not None and media_info:
                self.discord_rpc.clear()
            with self._lock:
                if self._proc is proc:
                    self._state["running"] = False

    def close(self) -> None:
        self._stop = True
