"""HLS progressivo sob demanda: transcode H.264 que começa a tocar em poucos segundos.

A playlist é sintetizada (VOD, duração total conhecida, segmentos fixos de `SEG_SECONDS`), então o seek é livre:
se o navegador pede um segmento que o FFmpeg ainda não alcançou, ele é reiniciado a partir dele (`-ss`).
Tudo mora em `cache/hls/<sid>` (temporário, fora do cache LRU de MP4) e some ao sair do episódio.
"""
from __future__ import annotations

import math
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from . import media, platform_os

SEG_SECONDS = 4
READY_SEGMENTS = 2            # o player é liberado com 2 segmentos prontos (~3–5 s)
LOOKAHEAD = 6                 # pedido além disso à frente do FFmpeg → reinicia no ponto pedido
WAIT_SECONDS = 25.0
IDLE_SECONDS = 600.0
SID_RE = re.compile(r"[0-9a-f]{16}")
SEG_RE = re.compile(r"seg(\d{1,6})\.ts")


def segment_index(name: str) -> int | None:
    """Índice do segmento se `name` for exatamente `seg<N>.ts` (bloqueia `..`, barras e qualquer outro nome)."""
    m = SEG_RE.fullmatch(name or "")
    return int(m.group(1)) if m else None


def dir_bytes(path: Path) -> int:
    total = 0
    try:
        for p in path.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


class Session:
    def __init__(self, sid: str, fid: str, src: Path, audio: int | None, duration: float, source: str, root: Path,
                 *, audio_ordinal: int | None = None):
        self.sid, self.fid, self.src, self.audio = sid, fid, src, audio
        self.audio_ordinal = audio_ordinal
        self.duration, self.source = duration, source
        self.dir = root / sid
        self.total = max(1, math.ceil(duration / SEG_SECONDS))
        self.start_seg = 0
        self.gen = 0
        self.proc: subprocess.Popen | None = None
        self.encoder = ""
        self.error = ""
        self.failed = False
        self.used = time.monotonic()

    def seg(self, n: int) -> Path:
        return self.dir / f"seg{n}.ts"

    def frontier(self) -> int:
        """Primeiro segmento ausente a partir de `start_seg` (o FFmpeg grava em ordem)."""
        n = self.start_seg
        while n < self.total and self.seg(n).exists():
            n += 1
        return n


class HlsSessions:
    def __init__(self, root: Path, preference: Callable[[], str] | None = None, max_sessions: int = 2):
        self.root = root
        self.preference = preference or (lambda: "auto")
        self.max_sessions = max_sessions
        self.sessions: dict[str, Session] = {}
        self._closed = False
        self._lock = threading.Lock()

    # ---- ciclo de vida --------------------------------------------------------
    def wipe(self) -> None:
        """Início do Hub: restos de sessões anteriores (crash) não valem nada."""
        shutil.rmtree(self.root, ignore_errors=True)

    def create(self, fid: str, src: Path, audio: int | None, duration: float, source: str = "",
               *, audio_ordinal: int | None = None) -> Session:
        if duration <= 0:
            raise ValueError("duração desconhecida")
        self.reap()
        for s in self.for_file(fid):
            self.stop(s.sid)
        with self._lock:
            extra = len(self.sessions) - self.max_sessions + 1
            oldest = sorted(self.sessions.values(), key=lambda x: x.used)[:max(0, extra)]
        for s in oldest:
            self.stop(s.sid)
        s = Session(secrets.token_hex(8), fid, src, audio, duration, source, self.root, audio_ordinal=audio_ordinal)
        with self._lock:
            s.dir.mkdir(parents=True, exist_ok=True)
            self.sessions[s.sid] = s
        self._spawn(s, 0)
        return s

    def get(self, sid: str) -> Session | None:
        if not SID_RE.fullmatch(sid or ""):
            return None
        with self._lock:
            s = self.sessions.get(sid)
        if s:
            s.used = time.monotonic()
        return s

    def for_file(self, fid: str) -> list[Session]:
        with self._lock:
            return [s for s in self.sessions.values() if s.fid == fid]

    def reap(self) -> None:
        now = time.monotonic()
        with self._lock:
            idle = [s.sid for s in self.sessions.values() if now - s.used > IDLE_SECONDS]
        for sid in idle:
            self.stop(sid)

    def stop(self, sid: str) -> bool:
        with self._lock:
            s = self.sessions.pop(sid, None)
        if not s:
            return False
        self._kill(s)
        shutil.rmtree(s.dir, ignore_errors=True)
        return True

    def size(self) -> int:
        return dir_bytes(self.root)

    def clear_idle(self, min_idle: float = 0) -> int:
        """Para sessões ociosas sem transcode rodando e apaga pastas órfãs; devolve os bytes liberados."""
        now = time.monotonic()
        with self._lock:
            idle = [s for s in self.sessions.values()
                    if now - s.used > min_idle and not (s.proc and s.proc.poll() is None)]
        freed = 0
        for s in idle:
            n = dir_bytes(s.dir)
            if self.stop(s.sid):
                freed += n
        with self._lock:
            live = set(self.sessions)
            try:
                orphans = [p for p in self.root.iterdir() if p.is_dir() and not p.is_symlink() and p.name not in live]
            except OSError:
                orphans = []
            for p in orphans:
                n = dir_bytes(p)
                shutil.rmtree(p, ignore_errors=True)
                if not p.exists():
                    freed += n
        return freed

    def busy(self) -> bool:
        """Há transcode HLS rodando agora (o episódio atual ainda está sendo convertido)."""
        with self._lock:
            return any(s.proc and s.proc.poll() is None for s in self.sessions.values())

    def stop_file(self, fid: str) -> None:
        for s in self.for_file(fid):
            self.stop(s.sid)

    def close(self) -> None:
        """Encerra todo FFmpeg (o Hub não deixa processo órfão) e apaga os temporários."""
        self._closed = True
        for sid in list(self.sessions):
            self.stop(sid)

    def _kill(self, s: Session) -> None:
        with self._lock:
            s.gen += 1
            proc = s.proc
            s.proc = None
        if proc and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass

    # ---- FFmpeg ---------------------------------------------------------------
    def _args(self, s: Session, start: int, codec: str, hw_decode: bool) -> list[str]:
        t0 = start * SEG_SECONDS
        amap = media.audio_map_args(s.audio, audio_ordinal=s.audio_ordinal)
        return [media.ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-y",
                *media.hwaccel_args(codec, hw_decode),
                *(["-ss", f"{t0:.3f}"] if t0 else []), "-i", str(s.src),
                "-map", "0:v:0", *amap, "-sn", "-dn",
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", *media.encoder_args(codec),
                "-force_key_frames", f"expr:gte(t,n_forced*{SEG_SECONDS})",
                # encoder de GPU só corta o segmento se o quadro forçado for IDR (sem isso sai 1 segmento gigante)
                *{"h264_nvenc": ["-forced-idr", "1"], "h264_qsv": ["-forced_idr", "1"],
                  "h264_amf": ["-forced_idr", "1"]}.get(codec, []),
                "-c:a", "aac", "-b:a", "160k", "-ac", "2",
                *(["-output_ts_offset", f"{t0:.3f}"] if t0 else []),
                "-f", "hls", "-hls_time", str(SEG_SECONDS), "-hls_list_size", "0",
                "-hls_flags", "independent_segments+temp_file", "-start_number", str(start),
                "-hls_segment_filename", str(s.dir / "seg%d.ts"), str(s.dir / "_ff.m3u8")]

    def _spawn(self, s: Session, start: int) -> None:
        self._kill(s)
        with self._lock:
            s.start_seg = start
            s.failed = False
            s.error = ""
            gen = s.gen
        threading.Thread(target=self._runner, args=(s, start, gen), daemon=True).start()

    def _runner(self, s: Session, start: int, gen: int) -> None:
        attempts = media.encode_attempts(media.detect_encoder(self.preference()))
        for i, (codec, hw) in enumerate(attempts):
            if self._closed or s.gen != gen:
                return
            s.encoder = media.ENCODER_LABELS[codec]
            with tempfile.TemporaryFile() as err:
                try:
                    proc = subprocess.Popen(self._args(s, start, codec, hw), stdout=subprocess.DEVNULL, stderr=err,
                                            stdin=subprocess.DEVNULL, **platform_os.subprocess_kwargs())
                except OSError as e:
                    s.error, s.failed = str(e)[:200], True
                    return
                with self._lock:
                    stale = self._closed or s.gen != gen
                    if not stale:
                        s.proc = proc
                if stale:
                    proc.kill()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                    return
                code = proc.wait()
                if code == 0 or s.gen != gen or self._closed:
                    return
                err.seek(0)
                lines = err.read().decode("utf-8", "replace").strip().splitlines()
                s.error = (lines[-1] if lines else f"ffmpeg saiu com código {code}").replace(str(s.src), s.src.name)[:300]
        s.failed = True

    # ---- leitura --------------------------------------------------------------
    def view(self, s: Session) -> dict:
        need = min(READY_SEGMENTS, s.total)
        ready = all(s.seg(n).exists() for n in range(need))
        state = "ready" if ready else ("error" if s.failed else "working")
        done = s.frontier() if s.start_seg == 0 else sum(1 for n in range(s.total) if s.seg(n).exists())
        return {"state": state, "sid": s.sid, "percent": round(100 * min(done, s.total) / s.total, 1),
                "encoder": s.encoder, "error": s.error if state == "error" else "", "source": s.source}

    def playlist(self, s: Session) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SEG_SECONDS}",
                 "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
        for n in range(s.total):
            dur = SEG_SECONDS if n < s.total - 1 else max(0.1, s.duration - SEG_SECONDS * (s.total - 1))
            lines += [f"#EXTINF:{dur:.3f},", f"seg{n}.ts"]
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"

    def segment(self, s: Session, n: int) -> Path | None:
        """Caminho do segmento `n`, esperando o FFmpeg (ou reiniciando-o no ponto pedido). Bloqueante."""
        if not 0 <= n < s.total:
            return None
        path = s.seg(n)
        if path.exists():
            return path
        with self._lock:
            running = s.proc is not None and s.proc.poll() is None
            start_seg = s.start_seg
        if not running or n < start_seg or n > s.frontier() + LOOKAHEAD:
            self._spawn(s, n)
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if path.exists():
                return path
            if s.failed or self._closed or s.sid not in self.sessions:
                return None
            time.sleep(0.1)
        return None
