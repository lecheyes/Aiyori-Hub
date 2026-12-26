"""Mediastream sob demanda (remux/transcode HLS + fMP4) com legendas separadas (sem burn-in).

Reaproveita `skip_times.ffprobe_exe()` e `media.ffmpeg_exe()` / `media.detect_encoder()` sem duplicar
lógica de descoberta de binários. Nenhum comando usa `shell=True`, nenhum filtro `subtitles=`/`ass=`
é aplicado, e nenhum caminho absoluto do disco é exposto nas respostas JSON.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterator

import pysubs2

from . import media as mediamod
from . import paths, platform_os, skip_times

log = logging.getLogger(__name__)

DIRECT_CONTAINERS = frozenset({".mp4", ".m4v", ".webm"})
DIRECT_VIDEO_CODECS = frozenset({"h264", "vp8", "vp9"})
DIRECT_PIX_FMTS = frozenset({"yuv420p", "yuvj420p", "nv12", ""})
DIRECT_AUDIO_CODECS = frozenset({"aac", "mp3", "opus", "vorbis"})
TEXT_SUB_CODECS = frozenset({"ass", "ssa", "subrip", "srt", "mov_text", "webvtt", "text"})

QUALITIES: dict[str, int | None] = {
    "source": None,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
}

VALID_MODES = frozenset({"auto", "remux", "transcode"})
VALID_SUB_FORMATS = frozenset({"ass", "vtt", "json"})

SEG_SECONDS = 4
LOOKAHEAD = 6
WAIT_SECONDS = 25.0
IDLE_TTL_SECONDS = 300.0
REAPER_INTERVAL_SECONDS = 60.0
MAX_DISK_BYTES = 2 * 1024 ** 3
ACTIVE_GRACE_SECONDS = 60.0  # acesso mais recente que isso = sessão em uso
PROBE_CACHE_MAX = 256

SID_RE = re.compile(r"^[0-9a-f]{16}$")
SAFE_SEG_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
HLS_SEG_RE = re.compile(r"^seg(\d{1,6})\.ts$")
_ASS_COLOR_RE = re.compile(r"\\(?:1?c|primarycolour)&H([0-9A-Fa-f]{6,8})&?", re.I)
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SIGN_STYLE_RE = re.compile(r"sign|song|(?<![a-z])(?:op|ed)\d*(?![a-z])|kara|title|note", re.I)
_ITALIC_ON_RE = re.compile(r"\\i1\b")
_ITALIC_OFF_RE = re.compile(r"\\i0\b")
_BOLD_ON_RE = re.compile(r"\\b(?:1|[5-9]\d{2})\b")
_BOLD_OFF_RE = re.compile(r"\\b0\b")

_probe_lock = threading.Lock()
_probe_cache: OrderedDict[tuple[str, int, int], dict] = OrderedDict()


def ffprobe_exe_safe() -> str | None:
    """Resolve `ffprobe` reaproveitando `skip_times.ffprobe_exe()`."""
    return skip_times.ffprobe_exe()


def ffmpeg_exe_safe() -> str | None:
    """Resolve `ffmpeg` sem levantar exceção quando ausente."""
    try:
        exe = mediamod.ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception:  # noqa: BLE001
        pass
    return platform_os.find_binary("ffmpeg", extra_dirs=(paths.bin_dir(), paths.user_bin_dir()))


def validate_segment_name(name: str) -> int | None:
    """Valida nome estrito de segmento HLS (`seg<N>.ts`), bloqueando path traversal."""
    if not name or not SAFE_SEG_NAME_RE.fullmatch(name):
        return None
    m = HLS_SEG_RE.fullmatch(name)
    return int(m.group(1)) if m else None


def dir_bytes(path: Path) -> int:
    """Soma os arquivos sob `path`; `scandir` reaproveita o stat da listagem."""
    total = 0
    pending = [path]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def clear_probe_cache() -> None:
    with _probe_lock:
        _probe_cache.clear()


def probe_media(path: Path, ffprobe_path: str | None = None) -> dict | None:
    """Executa `ffprobe` em JSON com cache LRU por `(path, mtime_ns, size)`."""
    exe = ffprobe_path if ffprobe_path is not None else ffprobe_exe_safe()
    if not exe:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _probe_lock:
        cached = _probe_cache.get(key)
        if cached is not None:
            _probe_cache.move_to_end(key)
            return cached
    cmd = [
        exe,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=20,
            stdin=subprocess.DEVNULL,
            **platform_os.subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("ffprobe falhou: %s", type(exc).__name__)
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    with _probe_lock:
        _probe_cache[key] = data
        _probe_cache.move_to_end(key)
        while len(_probe_cache) > PROBE_CACHE_MAX:
            _probe_cache.popitem(last=False)
    return data


def _channels_label(channels: int | None) -> str:
    if not channels:
        return ""
    return {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(channels, f"{channels}ch")


def _parse_streams(data: dict) -> tuple[float, list[dict], list[dict], list[dict]]:
    """Retorna `(duration, video_streams, audio_tracks, subtitle_tracks)`."""
    fmt = data.get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    videos: list[dict] = []
    audios: list[dict] = []
    subs: list[dict] = []
    for s in data.get("streams") or []:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("codec_type") or "").lower()
        codec = str(s.get("codec_name") or "").lower()
        tags = s.get("tags") or {}
        if not isinstance(tags, dict):
            tags = {}
        disp = s.get("disposition") or {}
        if not isinstance(disp, dict):
            disp = {}
        idx_raw = s.get("index")
        if not isinstance(idx_raw, int) or isinstance(idx_raw, bool) or idx_raw < 0:
            continue
        lang = str(tags.get("language") or tags.get("LANGUAGE") or "").strip().lower()
        title = str(tags.get("title") or tags.get("TITLE") or "").strip()
        is_default = bool(disp.get("default"))
        if stype == "video":
            if disp.get("attached_pic"):
                continue
            videos.append({
                "index": idx_raw,
                "codec": codec,
                "pix_fmt": str(s.get("pix_fmt") or "").lower(),
                "width": int(s.get("width") or 0),
                "height": int(s.get("height") or 0),
            })
        elif stype == "audio":
            ch_raw = s.get("channels")
            ch = int(ch_raw) if isinstance(ch_raw, int) and not isinstance(ch_raw, bool) else 0
            audios.append({
                "index": idx_raw,
                "lang": lang,
                "title": title,
                "codec": codec,
                "channels": _channels_label(ch),
                "default": is_default,
            })
        elif stype == "subtitle":
            subs.append({
                "index": idx_raw,
                "lang": lang,
                "title": title,
                "codec": codec,
                "text": codec in TEXT_SUB_CODECS,
                "default": is_default,
            })
    return duration, videos, audios, subs


def decide_playback(
    container_ext: str,
    video_codec: str,
    pix_fmt: str,
    audio_codec: str,
    *,
    audio_selected: bool = False,
    quality: str = "source",
    mode: str = "auto",
) -> tuple[str, str]:
    """Matriz de decisão: retorna `(direct | remux | transcode, reason)`."""
    ext = (container_ext or "").lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    vc = (video_codec or "").lower()
    pf = (pix_fmt or "").lower()
    ac = (audio_codec or "").lower()
    q = quality if quality in QUALITIES else "source"
    m = mode if mode in VALID_MODES else "auto"

    if q != "source":
        return "transcode", "requested_quality"
    if m == "transcode":
        return "transcode", "requested_transcode"
    if vc and vc not in DIRECT_VIDEO_CODECS:
        return "transcode", f"video_{vc}"
    if pf and pf not in DIRECT_PIX_FMTS:
        return "transcode", f"pix_fmt_{pf}"
    if m == "remux":
        return "remux", "requested_remux"
    if ext not in DIRECT_CONTAINERS:
        return "remux", f"container_{ext.lstrip('.') or 'unknown'}"
    if ac and ac not in DIRECT_AUDIO_CODECS:
        return "remux", f"audio_{ac}"
    if audio_selected:
        return "remux", "audio_track_selected"
    return "direct", "compatible"


def stream_info(
    path: Path,
    *,
    ffprobe_resolver: Callable[[], str | None] | None = None,
    ffmpeg_resolver: Callable[[], str | None] | None = None,
    audio_index: int | None = None,
) -> dict:
    """Inspeciona um arquivo local com `ffprobe` e devolve decisão sem expor caminhos absolutos."""
    fp = (ffprobe_resolver or ffprobe_exe_safe)()
    ff = (ffmpeg_resolver or ffmpeg_exe_safe)()
    container = path.suffix.lstrip(".").lower()
    if not fp or not ff:
        return {
            "available": False,
            "ffmpeg_available": bool(ff),
            "ffprobe_available": bool(fp),
            "decision": "direct",
            "reason": "ffmpeg_unavailable",
            "container": container,
            "video_codec": "",
            "audio_codec": "",
            "pix_fmt": "",
            "duration": 0.0,
            "audio_tracks": [],
            "subtitle_tracks": [],
        }
    data = probe_media(path, fp)
    if not data:
        return {
            "available": False,
            "ffmpeg_available": True,
            "ffprobe_available": True,
            "decision": "direct",
            "reason": "probe_failed",
            "container": container,
            "video_codec": "",
            "audio_codec": "",
            "pix_fmt": "",
            "duration": 0.0,
            "audio_tracks": [],
            "subtitle_tracks": [],
        }
    duration, videos, audios, subs = _parse_streams(data)
    v0 = videos[0] if videos else {}
    a_default = next((a for a in audios if a["default"]), audios[0] if audios else None)
    a_sel = next((a for a in audios if a["index"] == audio_index), a_default) if audio_index is not None else a_default
    audio_selected = bool(audio_index is not None and a_default and audio_index != a_default["index"])
    decision, reason = decide_playback(
        path.suffix,
        str(v0.get("codec") or ""),
        str(v0.get("pix_fmt") or ""),
        str((a_sel or {}).get("codec") or ""),
        audio_selected=audio_selected,
    )
    return {
        "available": True,
        "ffmpeg_available": True,
        "ffprobe_available": True,
        "decision": decision,
        "reason": reason,
        "container": container,
        "video_codec": str(v0.get("codec") or ""),
        "audio_codec": str((a_sel or {}).get("codec") or ""),
        "pix_fmt": str(v0.get("pix_fmt") or ""),
        "duration": round(duration, 3),
        "audio_tracks": audios,
        "subtitle_tracks": subs,
    }


def _ass_bgr_to_hex(raw: str) -> str | None:
    """Converte cor ASS `BBGGRR` ou `AABBGGRR` para `#RRGGBB` estritamente validado."""
    h = (raw or "").strip()
    if len(h) == 8:
        h = h[2:]
    if len(h) != 6 or not re.fullmatch(r"[0-9A-Fa-f]{6}", h):
        return None
    bb, gg, rr = h[0:2], h[2:4], h[4:6]
    out = f"#{rr}{gg}{bb}".upper()
    if out == "#FFFFFF":
        return None
    return out if _HEX_COLOR_RE.fullmatch(out) else None


def _style_color_hex(style) -> str | None:
    color = getattr(style, "primarycolor", None)
    if color is None:
        return None
    try:
        r, g, b = int(color.r), int(color.g), int(color.b)
    except (AttributeError, TypeError, ValueError):
        return None
    if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
        return None
    out = f"#{r:02X}{g:02X}{b:02X}"
    return None if out == "#FFFFFF" else out


def parse_ass_cues(raw_text: str) -> list[dict]:
    """Faz parsing seguro de legenda ASS/SSA/SRT preservando metadados básicos de estilo (sem HTML)."""
    subs = pysubs2.SSAFile.from_string(raw_text)
    cues: list[dict] = []
    for ev in sorted(subs.events, key=lambda e: e.start):
        if ev.is_comment:
            continue
        raw = ev.text or ""
        if re.search(r"\\p[1-9]", raw) or re.search(r"\\(pos|move)\(", raw):
            continue
        if ev.style and ev.style.lower() != "default" and _SIGN_STYLE_RE.search(ev.style):
            continue
        text = re.sub(r"\s*\n\s*", "\n", ev.plaintext or "").strip()
        if not text:
            continue
        st_obj = subs.styles.get(ev.style) if ev.style else None
        italic = bool(getattr(st_obj, "italic", False)) if st_obj else False
        if _ITALIC_OFF_RE.search(raw):
            italic = False
        elif _ITALIC_ON_RE.search(raw):
            italic = True
        bold = bool(getattr(st_obj, "bold", False)) if st_obj else False
        if _BOLD_OFF_RE.search(raw):
            bold = False
        elif _BOLD_ON_RE.search(raw):
            bold = True
        color_match = _ASS_COLOR_RE.search(raw)
        color = _ass_bgr_to_hex(color_match.group(1)) if color_match else (_style_color_hex(st_obj) if st_obj else None)
        top = bool(re.search(r"\\an[789]", raw))
        align = "top" if top else "bottom"
        style_meta = {
            "italic": italic,
            "bold": bold,
            "color": color,
            "align": align,
        }
        if cues and cues[-1]["text"] == text and abs(cues[-1]["end"] * 1000 - ev.start) < 50:
            cues[-1]["end"] = ev.end / 1000
            continue
        cues.append({
            "id": len(cues) + 1,
            "start": ev.start / 1000,
            "end": ev.end / 1000,
            "text": text,
            "top": top,
            "style": style_meta,
        })
    return cues


def extract_embedded_subtitle(
    path: Path,
    episode_id: str,
    stream_index: int,
    codec: str,
    fmt: str,
    cache_root: Path,
    ffmpeg_path: str,
    timeout: int = 60,
) -> tuple[Path, str]:
    """Extrai faixa de legenda embutida (sem burn-in) com cache por `(episode_id, stream_index, mtime_ns)`."""
    if fmt not in VALID_SUB_FORMATS:
        raise ValueError("formato de legenda inválido")
    if isinstance(stream_index, bool) or stream_index < 0:
        raise ValueError("índice de legenda inválido")
    if not re.fullmatch(r"[0-9a-f]{20}", episode_id or ""):
        raise ValueError("episode_id inválido")
    st = path.stat()
    c_low = (codec or "").lower()
    if fmt == "vtt":
        ext = "vtt"
        mux_args = ["-c:s", "webvtt", "-f", "webvtt"]
        out_fmt = "vtt"
    elif c_low in ("ass", "ssa"):
        ext = "ass"
        mux_args = ["-c:s", "copy", "-f", "ass"]
        out_fmt = "ass"
    else:
        ext = "srt"
        mux_args = ["-c:s", "srt", "-f", "srt"]
        out_fmt = "srt"

    out_dir = cache_root / "subs" / episode_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"s{stream_index}_{st.st_mtime_ns}.{ext}"
    if out.is_file() and out.stat().st_size > 0:
        return out, out_fmt
    part = out.with_suffix(f".{ext}.part")
    cmd = [
        ffmpeg_path,
        "-hide_banner", "-nostdin", "-v", "error", "-y",
        "-i", str(path),
        "-map", f"0:{stream_index}",
        *mux_args,
        str(part),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        **platform_os.subprocess_kwargs(),
    )
    if proc.returncode != 0 or not part.is_file():
        part.unlink(missing_ok=True)
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError(f"ffmpeg falhou ao extrair legenda {stream_index}: {tail[0]}")
    os.replace(part, out)
    return out, out_fmt


def _scale_filter(quality: str) -> str:
    max_h = QUALITIES.get(quality)
    if max_h:
        return f"scale=-2:min(ih\\,{max_h}),scale=trunc(iw/2)*2:trunc(ih/2)*2"
    return "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def _common_encode_args(
    src: Path,
    *,
    mode: str,
    codec: str,
    hw_decode: bool,
    audio_index: int | None,
    quality: str,
    start_seconds: float,
    output_ts_offset: float = 0.0,
) -> list[str]:
    """Argumentos comuns seguros: lista explícita, `-sn -dn`, nunca burn-in."""
    args: list[str] = ["-hide_banner", "-nostdin", "-v", "error", "-y"]
    if mode == "transcode":
        args.extend(mediamod.hwaccel_args(codec, hw_decode))
    if start_seconds > 0:
        args.extend(["-ss", f"{start_seconds:.3f}"])
    args.extend(["-i", str(src), "-map", "0:v:0"])
    args.extend(mediamod.audio_map_args(audio_index))
    args.extend(["-sn", "-dn"])
    if mode == "remux" and quality == "source":
        args.extend(["-c:v", "copy"])
    else:
        args.extend(["-vf", _scale_filter(quality)])
        args.extend(mediamod.encoder_args(codec))
        args.extend(["-force_key_frames", f"expr:gte(t,n_forced*{SEG_SECONDS})"])
        if codec in ("h264_nvenc", "h264_qsv", "h264_amf"):
            args.extend(["-forced-idr", "1"])
    args.extend(["-c:a", "aac", "-b:a", "160k", "-ac", "2"])
    if output_ts_offset > 0:
        args.extend(["-output_ts_offset", f"{output_ts_offset:.3f}"])
    return args


def build_hls_args(
    ffmpeg_path: str,
    src: Path,
    out_dir: Path,
    *,
    mode: str = "remux",
    codec: str = mediamod.CPU_ENCODER,
    hw_decode: bool = False,
    audio_index: int | None = None,
    quality: str = "source",
    start_seg: int = 0,
) -> list[str]:
    """Constrói comando FFmpeg seguro para segmentos HLS (sem `shell=True`, sem burn-in)."""
    t0 = max(0, int(start_seg)) * SEG_SECONDS
    effective_mode = "transcode" if quality != "source" else ("remux" if mode == "remux" else "transcode")
    args = _common_encode_args(
        src,
        mode=effective_mode,
        codec=codec,
        hw_decode=hw_decode,
        audio_index=audio_index,
        quality=quality,
        start_seconds=float(t0),
        output_ts_offset=float(t0),
    )
    return [
        ffmpeg_path,
        *args,
        "-f", "hls",
        "-hls_time", str(SEG_SECONDS),
        "-hls_list_size", "0",
        "-hls_flags", "independent_segments+temp_file",
        "-start_number", str(max(0, int(start_seg))),
        "-hls_segment_filename", str(out_dir / "seg%d.ts"),
        str(out_dir / "_ff.m3u8"),
    ]


def build_fmp4_args(
    ffmpeg_path: str,
    src: Path,
    *,
    mode: str = "remux",
    codec: str = mediamod.CPU_ENCODER,
    hw_decode: bool = False,
    audio_index: int | None = None,
    quality: str = "source",
    start_seconds: float = 0.0,
) -> list[str]:
    """Constrói comando FFmpeg seguro para stream fragmented MP4 em `pipe:1` (sem burn-in)."""
    effective_mode = "transcode" if quality != "source" else ("remux" if mode == "remux" else "transcode")
    args = _common_encode_args(
        src,
        mode=effective_mode,
        codec=codec,
        hw_decode=hw_decode,
        audio_index=audio_index,
        quality=quality,
        start_seconds=max(0.0, float(start_seconds)),
        output_ts_offset=0.0,
    )
    return [
        ffmpeg_path,
        *args,
        "-f", "mp4",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "pipe:1",
    ]


class MediastreamSession:
    def __init__(
        self,
        sid: str,
        episode_id: str,
        src: Path,
        root: Path,
        *,
        mode: str,
        decision: str,
        audio_index: int | None,
        start_seconds: float,
        duration: float,
        quality: str,
    ):
        self.sid = sid
        self.episode_id = episode_id
        self.src = src
        self.dir = root / sid
        self.mode = mode
        self.decision = decision
        self.audio_index = audio_index
        self.start_seconds = max(0.0, float(start_seconds))
        self.duration = max(0.0, float(duration))
        self.quality = quality
        self.total = max(1, math.ceil(self.duration / SEG_SECONDS)) if self.duration > 0 else 1
        self.start_seg = int(self.start_seconds // SEG_SECONDS) if self.duration > 0 else 0
        self.gen = 0
        self.proc: subprocess.Popen | None = None
        self.hls_started = False
        self.encoder = "COPY" if mode == "remux" else ""
        self.error = ""
        self.failed = False
        self.last_access = time.monotonic()

    def seg_path(self, n: int) -> Path:
        return self.dir / f"seg{n}.ts"

    def frontier(self) -> int:
        n = self.start_seg
        while n < self.total and self.seg_path(n).is_file():
            n += 1
        return n


class MediastreamManager:
    """Gerencia sessões sob demanda HLS/fMP4 com limite simultâneo, TTL e limpeza segura."""

    def __init__(
        self,
        root: Path,
        *,
        encoder_preference: Callable[[], str] | None = None,
        ffmpeg_resolver: Callable[[], str | None] | None = None,
        ffprobe_resolver: Callable[[], str | None] | None = None,
        max_sessions: int = 2,
        idle_ttl: float = IDLE_TTL_SECONDS,
        max_disk_bytes: int = MAX_DISK_BYTES,
    ):
        self.root = root
        self.encoder_preference = encoder_preference or (lambda: "auto")
        self.ffmpeg_resolver = ffmpeg_resolver or ffmpeg_exe_safe
        self.ffprobe_resolver = ffprobe_resolver or ffprobe_exe_safe
        self.max_sessions = max(1, int(max_sessions))
        self.idle_ttl = float(idle_ttl)
        self.max_disk_bytes = int(max_disk_bytes)
        self.sessions: dict[str, MediastreamSession] = {}
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()  # admissão de sessão: escolher quem sai + registrar
        self._closed = False
        self._stop_event = threading.Event()
        self._reaper_thread: threading.Thread | None = None

    def stream_info(self, path: Path, audio_index: int | None = None) -> dict:
        return stream_info(
            path,
            ffprobe_resolver=self.ffprobe_resolver,
            ffmpeg_resolver=self.ffmpeg_resolver,
            audio_index=audio_index,
        )

    def wipe_orphans(self) -> None:
        """Startup: remove restos de sessões de execuções anteriores."""
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def start_reaper(self, interval: float = REAPER_INTERVAL_SECONDS) -> None:
        with self._lock:
            if self._reaper_thread and self._reaper_thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(target=self._reaper_loop, args=(interval,), daemon=True)
            self._reaper_thread = t
            t.start()

    def _reaper_loop(self, interval: float) -> None:
        while not self._stop_event.wait(interval):
            try:
                self.reap_idle()
            except Exception:  # noqa: BLE001 — o reaper nunca morre, mas a falha fica no log
                log.warning("limpeza de sessões ociosas falhou", exc_info=True)

    def _enforce_disk_cap(self) -> None:
        """Libera espaço encerrando só sessões ociosas, da mais antiga para a mais nova."""
        if self.max_disk_bytes <= 0:
            return
        total = dir_bytes(self.root)
        if total <= self.max_disk_bytes:
            return
        limit = time.monotonic() - ACTIVE_GRACE_SECONDS
        with self._lock:
            idle = sorted((s for s in self.sessions.values() if s.last_access < limit), key=lambda x: x.last_access)
        for s in idle:
            size = dir_bytes(s.dir)
            if size and self.stop_session(s.sid):
                total -= size
                if total <= self.max_disk_bytes:
                    return

    def start_session(
        self,
        episode_id: str,
        src: Path,
        *,
        audio_index: int | None = None,
        start_seconds: float = 0.0,
        quality: str = "source",
        mode: str = "auto",
        duration: float = 0.0,
        video_codec: str = "",
        pix_fmt: str = "",
        audio_codec: str = "",
        audio_selected: bool = False,
    ) -> MediastreamSession:
        ff = self.ffmpeg_resolver()
        if not ff:
            raise RuntimeError("ffmpeg indisponível")
        q = quality if quality in QUALITIES else "source"
        req_mode = mode if mode in VALID_MODES else "auto"
        decision, _reason = decide_playback(
            src.suffix,
            video_codec,
            pix_fmt,
            audio_codec,
            audio_selected=audio_selected,
            quality=q,
            mode=req_mode,
        )
        effective_mode = "transcode" if (decision == "transcode" or req_mode == "transcode" or q != "source") else "remux"

        self.reap_idle()
        self._enforce_disk_cap()

        sid = secrets.token_hex(8)
        sess = MediastreamSession(
            sid,
            episode_id,
            src,
            self.root,
            mode=effective_mode,
            decision=decision,
            audio_index=audio_index,
            start_seconds=start_seconds,
            duration=duration,
            quality=q,
        )
        if effective_mode == "transcode":
            enc = mediamod.detect_encoder(self.encoder_preference())
            sess.encoder = mediamod.ENCODER_LABELS.get(enc, enc)
        else:
            sess.encoder = "COPY"
        with self._start_lock:
            with self._lock:
                same_ep = [s.sid for s in self.sessions.values() if s.episode_id == episode_id]
            for old_sid in same_ep:
                self.stop_session(old_sid)

            with self._lock:
                extra = len(self.sessions) - self.max_sessions + 1
                oldest = sorted(self.sessions.values(), key=lambda x: x.last_access)[:max(0, extra)]
            for old_s in oldest:
                self.stop_session(old_s.sid)

            with self._lock:
                sess.dir.mkdir(parents=True, exist_ok=True)
                self.sessions[sid] = sess
        return sess

    def get_session(self, sid: str) -> MediastreamSession | None:
        if not SID_RE.fullmatch(sid or ""):
            return None
        with self._lock:
            s = self.sessions.get(sid)
        if s:
            s.last_access = time.monotonic()
        return s

    def stop_session(self, sid: str) -> bool:
        with self._lock:
            s = self.sessions.pop(sid, None)
        if not s:
            return False
        self._kill_proc(s)
        shutil.rmtree(s.dir, ignore_errors=True)
        return True

    def reap_idle(self, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        with self._lock:
            expired = [s.sid for s in self.sessions.values() if ts - s.last_access > self.idle_ttl]
        removed = 0
        for sid in expired:
            if self.stop_session(sid):
                removed += 1
        # Diretórios órfãos dentro de self.root
        with self._lock:
            live = set(self.sessions)
        try:
            for p in self.root.iterdir():
                if p.is_dir() and not p.is_symlink() and p.name not in live:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
        except OSError:
            pass
        return removed

    def cleanup(self) -> dict:
        """Limpa sessões inativas e pastas órfãs + cache de legendas extraídas."""
        before = dir_bytes(self.root)
        with self._lock:
            active_ids = [s.sid for s in self.sessions.values()]
        removed = 0
        for sid in active_ids:
            if self.stop_session(sid):
                removed += 1
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            for p in self.root.iterdir():
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
        except OSError:
            pass
        after = dir_bytes(self.root)
        with self._lock:
            active_count = len(self.sessions)
        return {
            "freed_bytes": max(0, before - after),
            "removed_sessions": removed,
            "active_sessions": active_count,
        }

    def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        if self._reaper_thread and self._reaper_thread.is_alive():
            self._reaper_thread.join(timeout=2)
        for sid in list(self.sessions):
            self.stop_session(sid)

    def _kill_proc(self, s: MediastreamSession) -> None:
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

    def _ensure_hls(self, s: MediastreamSession, start_seg: int) -> None:
        with self._lock:
            running = s.proc is not None and s.proc.poll() is None and s.hls_started
            if running and start_seg >= s.start_seg and start_seg <= s.frontier() + LOOKAHEAD:
                return
        self._spawn_hls(s, start_seg)

    def _spawn_hls(self, s: MediastreamSession, start_seg: int) -> None:
        self._kill_proc(s)
        with self._lock:
            s.start_seg = start_seg
            s.hls_started = True
            s.failed = False
            s.error = ""
            gen = s.gen
        threading.Thread(target=self._hls_runner, args=(s, start_seg, gen), daemon=True).start()

    def _hls_runner(self, s: MediastreamSession, start_seg: int, gen: int) -> None:
        ff = self.ffmpeg_resolver()
        if not ff:
            s.error = "ffmpeg indisponível"
            s.failed = True
            return
        if s.mode == "remux" and s.quality == "source":
            attempts = [(mediamod.CPU_ENCODER, False)]
        else:
            attempts = mediamod.encode_attempts(mediamod.detect_encoder(self.encoder_preference()))
        for codec, hw in attempts:
            if self._closed or s.gen != gen:
                return
            s.encoder = "COPY" if (s.mode == "remux" and s.quality == "source") else mediamod.ENCODER_LABELS.get(codec, codec)
            cmd = build_hls_args(
                ff,
                s.src,
                s.dir,
                mode=s.mode,
                codec=codec,
                hw_decode=hw,
                audio_index=s.audio_index,
                quality=s.quality,
                start_seg=start_seg,
            )
            with tempfile.TemporaryFile() as err:
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=err,
                        stdin=subprocess.DEVNULL,
                        **platform_os.subprocess_kwargs(),
                    )
                except OSError as exc:
                    s.error = str(exc)[:200]
                    s.failed = True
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

    def get_playlist(self, s: MediastreamSession) -> str:
        """Sintetiza playlist HLS VOD e garante FFmpeg iniciado."""
        self._ensure_hls(s, s.start_seg)
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{SEG_SECONDS}",
            "#EXT-X-MEDIA-SEQUENCE:0",
            "#EXT-X-PLAYLIST-TYPE:VOD",
            "#EXT-X-INDEPENDENT-SEGMENTS",
        ]
        for n in range(s.total):
            dur = SEG_SECONDS if n < s.total - 1 else max(0.1, s.duration - SEG_SECONDS * (s.total - 1)) if s.duration > 0 else SEG_SECONDS
            lines.extend([f"#EXTINF:{dur:.3f},", f"seg{n}.ts"])
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"

    def get_segment(self, s: MediastreamSession, name: str) -> Path | None:
        """Retorna caminho do segmento validado dentro de `s.dir` (bloqueia traversal)."""
        n = validate_segment_name(name)
        if n is None or not (0 <= n < s.total):
            return None
        base_resolved = s.dir.resolve()
        path = (s.dir / f"seg{n}.ts").resolve()
        if not path.is_relative_to(base_resolved):
            return None
        if path.is_file() and path.stat().st_size > 0:
            return path
        self._ensure_hls(s, n)
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if path.is_file() and path.stat().st_size > 0:
                return path
            if s.failed or self._closed or s.sid not in self.sessions:
                return None
            time.sleep(0.1)
        return None

    def open_fmp4_stream(self, s: MediastreamSession, chunk_size: int = 65536) -> Iterator[bytes]:
        """Inicia stream fragmented MP4 em `pipe:1` e encerra FFmpeg no fim/desconexão."""
        ff = self.ffmpeg_resolver()
        if not ff:
            raise RuntimeError("ffmpeg indisponível")
        self._kill_proc(s)
        if s.mode == "remux" and s.quality == "source":
            codec, hw = mediamod.CPU_ENCODER, False
            s.encoder = "COPY"
        else:
            chosen = mediamod.detect_encoder(self.encoder_preference())
            codec, hw = chosen, False
            s.encoder = mediamod.ENCODER_LABELS.get(chosen, chosen)
        cmd = build_fmp4_args(
            ff,
            s.src,
            mode=s.mode,
            codec=codec,
            hw_decode=hw,
            audio_index=s.audio_index,
            quality=s.quality,
            start_seconds=s.start_seconds,
        )
        with self._lock:
            s.hls_started = False
            gen = s.gen
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            **platform_os.subprocess_kwargs(),
        )
        with self._lock:
            if self._closed or s.gen != gen:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                return iter(())
            s.proc = proc

        def _gen() -> Iterator[bytes]:
            try:
                assert proc.stdout is not None
                while True:
                    chunk = proc.stdout.read(chunk_size)
                    if not chunk:
                        break
                    s.last_access = time.monotonic()
                    yield chunk
            finally:
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except Exception:  # noqa: BLE001
                        pass
                if proc.poll() is None:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
                with self._lock:
                    if s.proc is proc:
                        s.proc = None

        return _gen()
