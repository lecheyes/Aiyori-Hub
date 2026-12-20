"""Exportação para o celular: `.ass` duplo, MP4 com legendas gravadas, MKV instantâneo e vídeo do PWA offline.

Tudo fica em `cache/offline/` com nomes fixos derivados do id do arquivo (nunca do caminho local).
Jobs assíncronos por (arquivo, formato): chamadas concorrentes reaproveitam o mesmo job.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Awaitable, Callable

from . import media as mediamod
from . import platform_os

KINDS = {"mp4": "-dual.mp4", "mkv": "-dual.mkv", "video": "-pwa.mp4"}
MODE_ALIASES = {
    "mp4": "mp4",
    "mp4_burn": "mp4",
    "mkv": "mkv",
    "mkv_soft": "mkv",
    "video": "video",
    "pwa": "video",
}
FILE_RE = re.compile(
    r"[0-9a-f]{20}(?:-a(?:\d+|d))?(?:-[a-z0-9]{2,10}-[a-z0-9]{2,10})?"
    r"(?:-dual\.mp4|-dual\.mkv|-pwa\.mp4|\.ass|-orig\.srt|-tr\.srt)(?:\.part)?(?:\.sig)?"
)
FID_RE = re.compile(r"[0-9a-f]{20}")
ACTIVE = ("queued", "translating", "rendering")
BATCH_ACTIVE = ("queued", "running")
PLAY_W, PLAY_H = 1920, 1080
FONT_LATIN = "Arial"
# Fontes com japonês/chinês/coreano + acentos latinos que já vêm no sistema (Arial vira "tofu" em CJK).
FONT_CJK = "Yu Gothic UI" if platform_os.is_windows() else "Noto Sans CJK JP"
_CJK = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\uac00-\ud7af]")


def normalize_kind(kind: str | None) -> str:
    """Normaliza ``mp4_burn``/``mkv_soft``/``pwa`` para ``mp4``/``mkv``/``video``."""
    raw = str(kind or "").strip().lower()
    norm = MODE_ALIASES.get(raw)
    if norm is None:
        raise OfflineError("arquivo ou formato inválido")
    return norm


def sanitize_lang_pair(lang_pair: str | None) -> str:
    """Normaliza um par de idiomas para uso seguro em nome de arquivo (ex.: ``ja-ptbr``)."""
    raw = str(lang_pair or "").strip().lower()
    if not raw:
        return ""
    parts = [re.sub(r"[^a-z0-9]", "", p)[:10] for p in raw.split("-")]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return ""
    if len(parts) > 2:
        parts = [parts[0], "".join(parts[1:])[:10]]
    res = f"{parts[0]}-{parts[1]}"
    return res if re.fullmatch(r"[a-z0-9]{2,10}-[a-z0-9]{2,10}", res) else ""


def _srt_time(sec: float) -> str:
    ms = max(0, int(round(float(sec) * 1000)))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(cues: list[dict]) -> str:
    """Gera legenda SRT UTF-8 simples para embutir como softsub no MKV."""
    blocks: list[str] = []
    idx = 1
    for c in cues or []:
        text = "\n".join(ln.strip() for ln in str(c.get("text") or "").replace("\r\n", "\n").splitlines() if ln.strip())
        if not text:
            continue
        start = float(c.get("start") or 0.0)
        end = max(float(c.get("end") or 0.0), start + 0.05)
        blocks.append(f"{idx}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
        idx += 1
    return "\n".join(blocks)


def pick_font(*groups: list[dict]) -> str:
    """Fonte do `.ass`: a de CJK se qualquer fala tiver japonês/chinês/coreano; senão Arial."""
    return FONT_CJK if any(_CJK.search(str(c.get("text") or "")) for g in groups for c in g) else FONT_LATIN


class OfflineError(Exception):
    """Falha legível: vira `state: error` no job."""


# ---- .ass duplo ---------------------------------------------------------------
def ass_escape(text: str) -> str:
    """Texto seguro para um evento ASS: sem blocos de override nem `\\` soltos; quebras viram `\\N`."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch)[0] != "C")
    text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    lines = [ln.strip() for ln in text.split("\n")]
    return "\\N".join(ln for ln in lines if ln)


def ass_time(sec: float) -> str:
    cs = max(0, int(round(float(sec) * 100)))
    h, rest = divmod(cs, 360000)
    m, rest = divmod(rest, 6000)
    s, c = divmod(rest, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _text_width(line: str, fs: float) -> float:
    return sum(fs if unicodedata.east_asian_width(ch) in "WF" else fs * 0.55 for ch in line)


def line_count(text: str, fs: float, width: float) -> int:
    """Estimativa de linhas na tela (quebras explícitas + quebra automática do libass)."""
    total = 0
    for ln in str(text or "").split("\\N"):
        total += max(1, -(-int(_text_width(ln, fs)) // max(1, int(width))))
    return max(1, total)


def translation_cues(data: dict) -> list[dict]:
    """Tradução com tempos: trilha auxiliar independente ou o `tr` da IA nas falas originais."""
    if data.get("aux_cues"):
        return [{"start": c["start"], "end": c["end"], "text": c.get("text", "")} for c in data["aux_cues"]]
    return [{"start": c["start"], "end": c["end"], "text": c.get("tr", "")} for c in data.get("cues") or [] if c.get("tr")]


def build_dual_ass(original: list[dict], translated: list[dict], *, invert: bool = True, size_pct: float = 4.0,
                   sub_gap: float = 8, bottom_pct: float = 6.0, title: str = "Aiyori Hub") -> str:
    """Um `.ass` com as duas legendas empilhadas, igual ao player do Hub.

    `invert=True` (padrão do Hub): tradução em cima, original embaixo. `sub_gap` em px do player (720p de
    referência), aceita negativo. A linha de cima sobe conforme as linhas reais da de baixo naquele instante."""
    fs = max(18, round(float(size_pct) / 100 * PLAY_H))
    fs_top = max(16, round(fs * 0.8))
    gap = round(float(sub_gap) * PLAY_H / 720)
    margin_lr = 60
    base_v = max(10, round(float(bottom_pct) / 100 * PLAY_H))
    width = PLAY_W - 2 * margin_lr
    bottom, top = (original, translated) if invert else (translated, original)
    bottom = [c for c in bottom if ass_escape(c.get("text", ""))]
    top = [c for c in top if ass_escape(c.get("text", ""))]

    font = pick_font(bottom, top)

    def style(name: str, size: int, colour: str) -> str:
        return (f"Style: {name},{font},{size},{colour},&H000000FF,&H00000000,&H64000000,"
                f"-1,0,0,0,100,100,0,0,1,{max(2, round(size / 14))},1,2,{margin_lr},{margin_lr},{base_v},1")

    white, cream = "&H00FFFFFF", "&H00A8E9FF"
    out = ["[Script Info]", f"Title: {ass_escape(title)[:120]}", "ScriptType: v4.00+", "WrapStyle: 0",
           "ScaledBorderAndShadow: yes", f"PlayResX: {PLAY_W}", f"PlayResY: {PLAY_H}", "YCbCr Matrix: None", "",
           "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
           "MarginL, MarginR, MarginV, Encoding",
           style("Bottom", fs, white if invert else cream), style("Top", fs_top, cream if invert else white), "",
           "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    events = []
    for c in bottom:
        s, e = float(c["start"]), max(float(c["end"]), float(c["start"]) + 0.05)
        events.append((s, f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Bottom,,0,0,0,,{ass_escape(c['text'])}"))
    for c in top:
        s, e = float(c["start"]), max(float(c["end"]), float(c["start"]) + 0.05)
        under = [line_count(ass_escape(b["text"]), fs, width) for b in bottom
                 if float(b["start"]) < e and float(b["end"]) > s]
        lines = max(under) if under else 0
        mv = base_v + (round(lines * fs * 1.2) + gap if lines else 0)
        events.append((s, f"Dialogue: 1,{ass_time(s)},{ass_time(e)},Top,,0,0,{max(0, mv)},,{ass_escape(c['text'])}"))
    events.sort(key=lambda ev: ev[0])
    out.extend(ev[1] for ev in events)
    return "\n".join(out) + "\n"


# ---- ffmpeg -------------------------------------------------------------------
def encoder_chain(preference: str = "auto", detect: Callable[[str], str] = mediamod.detect_encoder) -> list[str]:
    """GPU detectada primeiro (NVENC → QSV → AMF) e sempre `libx264 -preset veryfast` no fim."""
    first = detect(preference or "auto")
    return [first] if first == mediamod.CPU_ENCODER else [first, mediamod.CPU_ENCODER]


def video_args(codec: str) -> list[str]:
    return mediamod.encoder_args(codec)


def audio_args(probe: mediamod.Probe, allow_copy: bool, audio_ordinal: int | None = None) -> list[str]:
    if not probe.audio:
        return ["-an"]
    if audio_ordinal is not None and 0 <= audio_ordinal < len(probe.audio):
        a = probe.audio[audio_ordinal]
    else:
        a = probe.audio[0]
    if allow_copy and a.codec == "aac":
        return ["-c:a", "copy"]
    return ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]


def build_args(
    kind: str,
    src: Path,
    out: Path,
    ass_name: str,
    probe: mediamod.Probe,
    codec: str | None,
    *,
    audio_ordinal: int | None = None,
    orig_sub_name: str | None = None,
    tr_sub_name: str | None = None,
    orig_lang: str = "",
    tr_lang: str = "",
) -> list[str]:
    """Argumentos (após `ffmpeg -hide_banner -nostdin`). `ass_name` é relativo ao `cwd` = pasta de saída:
    evita escapar `C:` no filtro `subtitles`."""
    norm = normalize_kind(kind)
    if not probe.audio:
        amap: list[str] = []
    elif audio_ordinal is not None:
        amap = mediamod.audio_map_args(audio_ordinal=audio_ordinal)
    else:
        amap = ["-map", "0:a?"] if norm == "mkv" else ["-map", "0:a:0?"]

    if norm == "mkv":
        args = ["-y", "-i", str(src), "-i", ass_name]
        extra_subs: list[tuple[str, str, str]] = []
        if orig_sub_name:
            extra_subs.append((orig_sub_name, "Aiyori (original)", orig_lang))
        if tr_sub_name:
            extra_subs.append((tr_sub_name, "Aiyori (tradução)", tr_lang))
        for fname, _, _ in extra_subs:
            args.extend(["-i", fname])
        args.extend(["-map", "0:v:0", *amap, "-map", "1:0"])
        for idx in range(len(extra_subs)):
            args.extend(["-map", f"{idx + 2}:0"])
        args.extend(["-c:v", "copy", "-c:a", "copy"])
        if extra_subs:
            args.extend(["-c:s:0", "ass"])
            for idx in range(len(extra_subs)):
                args.extend([f"-c:s:{idx + 1}", "srt"])
        else:
            args.extend(["-c:s", "ass"])
        args.extend(["-disposition:s:0", "default", "-metadata:s:s:0", "title=Aiyori (dual)"])
        for idx, (_, label, lang) in enumerate(extra_subs, start=1):
            args.extend([f"-metadata:s:s:{idx}", f"title={label}"])
            if lang:
                args.extend([f"-metadata:s:s:{idx}", f"language={lang[:3]}"])
        args.extend(["-f", "matroska", str(out)])
        return args
    if norm == "mp4":
        vf = f"subtitles=filename={ass_name},format=yuv420p"
        return ["-y", "-i", str(src), "-map", "0:v:0", *amap, "-vf", vf, *video_args(codec or mediamod.CPU_ENCODER),
                *audio_args(probe, False, audio_ordinal), "-sn", "-movflags", "+faststart", "-f", "mp4", str(out)]
    if norm == "video":
        v = probe.video[0] if probe.video else None
        copy_ok = bool(v and v.codec == "h264" and not v.ten_bit and not v.odd_pix)
        vargs = ["-c:v", "copy"] if codec is None and copy_ok else video_args(codec or mediamod.CPU_ENCODER)
        return ["-y", "-i", str(src), "-map", "0:v:0", *amap, *vargs, *audio_args(probe, True, audio_ordinal), "-sn",
                "-movflags", "+faststart", "-f", "mp4", str(out)]
    raise ValueError(kind)


def needs_encode(kind: str, probe: mediamod.Probe) -> bool:
    norm = normalize_kind(kind)
    if norm == "mkv":
        return False
    if norm == "mp4":
        return True
    v = probe.video[0] if probe.video else None
    return not (v and v.codec == "h264" and not v.ten_bit and not v.odd_pix)


def estimate_bytes(src: Path, probe: mediamod.Probe, kind: str) -> int:
    """Estimativa rápida de tamanho do arquivo offline antes de iniciar o preparo."""
    norm = normalize_kind(kind)
    try:
        src_size = src.stat().st_size if src.is_file() else 0
    except OSError:
        src_size = 0
    dur = max(0.0, float(probe.duration or 0.0))
    if norm == "mkv":
        return src_size + 262_144 if src_size > 0 else int(dur * 3_000_000 / 8)
    if norm == "video" and not needs_encode("video", probe) and src_size > 0:
        return src_size
    if dur > 0:
        bitrate = 2_560_000 if norm == "mp4" else 2_360_000
        return max(1_048_576, int(dur * bitrate / 8))
    return src_size


Runner = Callable[[list[str], Path, float, Callable[[float, str], None], threading.Event], bool]


_procs_lock = threading.Lock()
_active_procs: set[subprocess.Popen] = set()
_procs_by_cancel: dict[int, set[subprocess.Popen]] = {}


def kill_for_cancel(cancel: threading.Event | None) -> None:
    """Encerra imediatamente os FFmpeg ligados ao evento de cancelamento informado."""
    if cancel is None:
        return
    with _procs_lock:
        procs = list(_procs_by_cancel.get(id(cancel), ()))
    for proc in procs:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()


def kill_active() -> None:
    """Encerra todos os FFmpeg de exportação offline ainda em execução."""
    with _procs_lock:
        procs = list(_active_procs)
    for proc in procs:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=3)


def run_ffmpeg(args: list[str], cwd: Path, duration: float, on_progress: Callable[[float, str], None],
               cancel: threading.Event) -> bool:
    """FFmpeg sem janela, com `-progress pipe:1`; mata o processo em cancelamento ou estouro de tempo."""
    cmd = [mediamod.ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-progress", "pipe:1", "-nostats", *args]
    deadline = time.monotonic() + max(900.0, duration * 8)
    prog = mediamod.Progress(duration)
    proc = subprocess.Popen(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, text=True, errors="replace",
                            **platform_os.subprocess_kwargs())
    with _procs_lock:
        _active_procs.add(proc)
        _procs_by_cancel.setdefault(id(cancel), set()).add(proc)
    if cancel.is_set():
        with contextlib.suppress(OSError):
            proc.kill()
    try:
        for line in proc.stdout:   # type: ignore[union-attr]
            prog.feed(line)
            on_progress(prog.percent, prog.speed)
            if cancel.is_set() or time.monotonic() > deadline:
                proc.kill()
                break
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=30)
    finally:
        with _procs_lock:
            _active_procs.discard(proc)
            bucket = _procs_by_cancel.get(id(cancel))
            if bucket is not None:
                bucket.discard(proc)
                if not bucket:
                    _procs_by_cancel.pop(id(cancel), None)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=5)
        if proc.stdout is not None:
            with contextlib.suppress(OSError):
                proc.stdout.close()
    return proc.returncode == 0 and not cancel.is_set()


def encode_with_fallback(make_args: Callable[[str | None], list[str]], encoders: list[str | None],
                         run: Callable[[list[str]], bool], out: Path,
                         cancel: threading.Event | None = None) -> str:
    """Tenta cada encoder em ordem; uma falha limpa o `.part` e passa ao próximo. Devolve o que funcionou."""
    for enc in encoders:
        if cancel is not None and cancel.is_set():
            out.unlink(missing_ok=True)
            return "canceled"
        if run(make_args(enc)):
            return enc or "copy"
        out.unlink(missing_ok=True)
        if cancel is not None and cancel.is_set():
            return "canceled"
    raise OfflineError("ffmpeg falhou em todos os encoders")


def render(
    kind: str,
    src: Path,
    probe: mediamod.Probe,
    out: Path,
    ass_text: str,
    preference: str,
    job: dict,
    cancel: threading.Event,
    runner: Runner = run_ffmpeg,
    detect: Callable[[str], str] = mediamod.detect_encoder,
    *,
    audio_ordinal: int | None = None,
    orig_srt: str = "",
    tr_srt: str = "",
    orig_lang: str = "",
    tr_lang: str = "",
) -> str:
    """Gera `out` (via `.part` + rename). Devolve o encoder usado."""
    norm = normalize_kind(kind)
    cwd = out.parent
    stem = out.name.split("-dual.", 1)[0].split("-pwa.", 1)[0]
    ass_name = f"{stem}.ass"
    orig_sub_name: str | None = None
    tr_sub_name: str | None = None
    if norm != "video":
        (cwd / ass_name).write_text(ass_text, encoding="utf-8-sig")
    if norm == "mkv":
        if orig_srt.strip():
            orig_sub_name = f"{stem}-orig.srt"
            (cwd / orig_sub_name).write_text(orig_srt, encoding="utf-8")
        if tr_srt.strip():
            tr_sub_name = f"{stem}-tr.srt"
            (cwd / tr_sub_name).write_text(tr_srt, encoding="utf-8")
    part = out.with_name(out.name + ".part")

    def progress(pct: float, speed: str) -> None:
        job.update(percent=pct, speed=speed)

    def run(args: list[str]) -> bool:
        return runner(args, cwd, probe.duration, progress, cancel)

    if not needs_encode(norm, probe):
        encoders: list[str | None] = [None]
        if norm == "video":
            encoders += encoder_chain(preference, detect)   # cópia falhou: transcode leve
    else:
        encoders = list(encoder_chain(preference, detect))
    try:
        used = encode_with_fallback(
            lambda enc: build_args(
                norm, src, part, ass_name, probe, enc,
                audio_ordinal=audio_ordinal,
                orig_sub_name=orig_sub_name,
                tr_sub_name=tr_sub_name,
                orig_lang=orig_lang,
                tr_lang=tr_lang,
            ),
            encoders,
            run,
            part,
            cancel=cancel,
        )
        if cancel.is_set() or used == "canceled":
            part.unlink(missing_ok=True)
            return "canceled"
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)
    job["encoder"] = mediamod.ENCODER_LABELS.get(used, used.upper())
    return used


def signature(
    src: Path,
    kind: str,
    ass_text: str,
    *,
    audio_ordinal: int | None = None,
    lang_pair: str = "",
    auto_translate: bool = True,
) -> str:
    norm = normalize_kind(kind)
    st = src.stat()
    lp = sanitize_lang_pair(lang_pair)
    meta = f"{norm}|{audio_ordinal if audio_ordinal is not None else 'd'}|{lp}|{int(auto_translate)}|{st.st_size}|{int(st.st_mtime)}|"
    h = hashlib.sha1(meta.encode())
    h.update(ass_text.encode("utf-8"))
    return h.hexdigest()


# ---- jobs + cache ---------------------------------------------------------------
class OfflineJobs:
    """Jobs por (arquivo, formato, áudio, idioma) + fila sequencial em lote; dona de `cache/offline`."""

    def __init__(self, out_dir: Path, limit_bytes: Callable[[], int] | None = None):
        self.out_dir = Path(out_dir)
        self.limit_bytes = limit_bytes or (lambda: 0)
        self.jobs: dict[tuple, dict] = {}
        self.tasks: dict[tuple, asyncio.Task] = {}
        self.cancels: dict[tuple, threading.Event] = {}
        self.batches: dict[str, dict] = {}
        self._batch_tasks: dict[str, asyncio.Task] = {}
        self._batch_cancels: dict[str, threading.Event] = {}
        self._render_lock: asyncio.Lock | None = None
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_temps()

    @property
    def render_lock(self) -> asyncio.Lock:
        if self._render_lock is None:
            self._render_lock = asyncio.Lock()
        return self._render_lock

    @staticmethod
    def _key(fid: str, kind: str, audio_ordinal: int | None = None, lang_pair: str = "") -> tuple:
        return (fid, normalize_kind(kind), audio_ordinal, sanitize_lang_pair(lang_pair))

    def path(self, fid: str, kind: str, *, audio_ordinal: int | None = None, lang_pair: str = "") -> Path:
        """Caminho do arquivo de saída; recusa id/formato fora do padrão (sem path traversal)."""
        if not FID_RE.fullmatch(str(fid or "")):
            raise OfflineError("arquivo ou formato inválido")
        if audio_ordinal is not None and (isinstance(audio_ordinal, bool) or int(audio_ordinal) < 0):
            raise OfflineError("faixa de áudio inválida")
        norm = normalize_kind(kind)
        a_part = f"-a{audio_ordinal}" if audio_ordinal is not None else ""
        lp = sanitize_lang_pair(lang_pair)
        l_part = f"-{lp}" if lp else ""
        p = (self.out_dir / f"{fid}{a_part}{l_part}{KINDS[norm]}").resolve()
        if p.parent != self.out_dir.resolve():
            raise OfflineError("caminho inválido")
        return p

    def is_current(self, out: Path, sig: str) -> bool:
        s = out.with_name(out.name + ".sig")
        try:
            return out.is_file() and s.read_text(encoding="utf-8").strip() == sig
        except OSError:
            return False

    def mark(self, out: Path, sig: str) -> None:
        out.with_name(out.name + ".sig").write_text(sig, encoding="utf-8")

    def view(self, fid: str, kind: str, *, audio_ordinal: int | None = None, lang_pair: str = "") -> dict:
        norm = normalize_kind(kind)
        lp = sanitize_lang_pair(lang_pair)
        out = self.path(fid, norm, audio_ordinal=audio_ordinal, lang_pair=lp)
        job = self.jobs.get(self._key(fid, norm, audio_ordinal, lp))
        if job is None:
            job = {"state": "ready" if out.is_file() else "idle"}
        view = {
            "kind": norm,
            "state": job["state"],
            "percent": round(float(job.get("percent") or 0), 1),
            "done": job.get("done", 0),
            "total": job.get("total", 0),
            "encoder": job.get("encoder", ""),
            "speed": job.get("speed", ""),
            "error": job.get("error", ""),
            "warning": job.get("warning", ""),
            "audio_index": audio_ordinal,
            "lang_pair": lp,
        }
        if view["state"] == "ready":
            view["size"] = out.stat().st_size if out.is_file() else int(job.get("size") or 0)
        return view

    def active(self, fid: str, kind: str, *, audio_ordinal: int | None = None, lang_pair: str = "") -> bool:
        job = self.jobs.get(self._key(fid, kind, audio_ordinal, lang_pair))
        return bool(job and job["state"] in ACTIVE)

    def start(
        self,
        fid: str,
        kind: str,
        work: Callable[[dict, threading.Event], Awaitable[None]],
        *,
        audio_ordinal: int | None = None,
        lang_pair: str = "",
    ) -> dict:
        """Dispara `work(job, cancel)`; se já há um job ativo para a mesma chave, só devolve o estado dele."""
        norm = normalize_kind(kind)
        lp = sanitize_lang_pair(lang_pair)
        self.path(fid, norm, audio_ordinal=audio_ordinal, lang_pair=lp)
        key = self._key(fid, norm, audio_ordinal, lp)
        if self.active(fid, norm, audio_ordinal=audio_ordinal, lang_pair=lp):
            return self.view(fid, norm, audio_ordinal=audio_ordinal, lang_pair=lp)
        job = {"state": "queued", "percent": 0, "started": time.time()}
        cancel = threading.Event()
        self.jobs[key], self.cancels[key] = job, cancel

        async def runner() -> None:
            try:
                await work(job, cancel)
                if cancel.is_set():
                    job.update(state="canceled", error="cancelado")
                elif job["state"] != "error":
                    job.update(state="ready", percent=100)
            except asyncio.CancelledError:
                job.update(state="canceled" if cancel.is_set() else "error", error="cancelado")
                raise
            except OfflineError as e:
                job.update(state="error", error=str(e))
            except Exception as e:   # noqa: BLE001 — erro inesperado vira estado, nunca derruba o Hub
                job.update(state="error", error=f"{type(e).__name__}: {e}"[:300])
            finally:
                self.tasks.pop(key, None)
                self.enforce_limit()

        self.tasks[key] = asyncio.get_running_loop().create_task(runner())
        return self.view(fid, norm, audio_ordinal=audio_ordinal, lang_pair=lp)

    def cancel(self, fid: str, kind: str, *, audio_ordinal: int | None = None, lang_pair: str = "") -> bool:
        """Cancela um job offline em andamento para a chave informada."""
        key = self._key(fid, kind, audio_ordinal, lang_pair)
        ev = self.cancels.get(key)
        task = self.tasks.get(key)
        job = self.jobs.get(key)
        if ev is not None:
            ev.set()
            kill_for_cancel(ev)
        if job is not None and job.get("state") in ACTIVE:
            job.update(state="canceled", error="cancelado")
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    def batch_view(self, batch_id: str) -> dict | None:
        b = self.batches.get(batch_id)
        if not b:
            return None
        return {
            "id": b["id"],
            "kind": b["kind"],
            "state": b["state"],
            "total": b["total"],
            "done": b["done"],
            "current_file_id": b["current_file_id"],
            "error": b["error"],
            "items": [dict(it) for it in b["items"]],
        }

    def start_batch(
        self,
        items: list[dict],
        kind: str,
        worker: Callable[[dict, threading.Event], Awaitable[None]],
    ) -> dict:
        """Enfileira múltiplos episódios para preparo estritamente sequencial (1 por vez)."""
        norm = normalize_kind(kind)
        bid = secrets.token_hex(6)
        entries = [
            {
                "file_id": it["file_id"],
                "audio_index": it.get("audio_index"),
                "lang_pair": sanitize_lang_pair(it.get("lang_pair")),
                "state": "queued",
                "percent": 0.0,
                "done": 0,
                "total": 0,
                "size": 0,
                "encoder": "",
                "speed": "",
                "error": "",
                "warning": "",
            }
            for it in items
        ]
        batch = {
            "id": bid,
            "kind": norm,
            "state": "queued",
            "total": len(entries),
            "done": 0,
            "current_file_id": None,
            "error": "",
            "items": entries,
        }
        cancel = threading.Event()
        self.batches[bid] = batch
        self._batch_cancels[bid] = cancel

        async def run_batch() -> None:
            ok_count = 0
            try:
                batch["state"] = "running"
                for entry in entries:
                    if cancel.is_set():
                        entry.update(state="canceled", error="cancelado")
                        continue
                    batch["current_file_id"] = entry["file_id"]
                    try:
                        await worker(entry, cancel)
                        if cancel.is_set():
                            entry.update(state="canceled", error="cancelado")
                        elif entry.get("state") != "error":
                            entry.update(state="ready", percent=100.0)
                            ok_count += 1
                    except asyncio.CancelledError:
                        entry.update(state="canceled", error="cancelado")
                        raise
                    except OfflineError as e:
                        entry.update(state="error", error=str(e))
                    except Exception as e:  # noqa: BLE001 — falha em 1 episódio não trava os demais
                        entry.update(state="error", error=f"{type(e).__name__}: {e}"[:300])
                    finally:
                        batch["done"] += 1
                if cancel.is_set():
                    batch["state"] = "canceled"
                elif ok_count == 0 and entries:
                    batch["state"] = "error"
                else:
                    batch["state"] = "ready"
            except asyncio.CancelledError:
                for entry in entries:
                    if entry["state"] in ACTIVE:
                        entry.update(state="canceled", error="cancelado")
                batch["state"] = "canceled"
                raise
            finally:
                batch["current_file_id"] = None
                self._batch_tasks.pop(bid, None)
                self.enforce_limit()
                if len(self.batches) > 30:
                    for old_id in list(self.batches):
                        if old_id != bid and self.batches[old_id]["state"] not in BATCH_ACTIVE:
                            self.batches.pop(old_id, None)
                            self._batch_cancels.pop(old_id, None)
                            if len(self.batches) <= 30:
                                break

        self._batch_tasks[bid] = asyncio.get_running_loop().create_task(run_batch())
        return self.batch_view(bid)  # type: ignore[return-value]

    def cancel_batch(self, batch_id: str) -> dict | None:
        batch = self.batches.get(batch_id)
        if not batch:
            return None
        ev = self._batch_cancels.get(batch_id)
        if ev is not None:
            ev.set()
            kill_for_cancel(ev)
        for entry in batch["items"]:
            if entry["state"] in ACTIVE:
                entry.update(state="canceled", error="cancelado")
        batch["state"] = "canceled"
        batch["current_file_id"] = None
        task = self._batch_tasks.get(batch_id)
        if task is not None and not task.done():
            task.cancel()
        return self.batch_view(batch_id)

    def touch(self, path: Path) -> None:
        try:
            path.touch(exist_ok=True)
        except OSError:
            pass

    def busy_paths(self) -> set[Path]:
        out: set[Path] = set()
        for (fid, kind, audio_ordinal, lang_pair), job in self.jobs.items():
            if job["state"] in ACTIVE:
                out.add(self.path(fid, kind, audio_ordinal=audio_ordinal, lang_pair=lang_pair))
        for b in self.batches.values():
            if b["state"] in BATCH_ACTIVE:
                for entry in b["items"]:
                    if entry["state"] in ACTIVE:
                        out.add(self.path(
                            entry["file_id"],
                            b["kind"],
                            audio_ordinal=entry.get("audio_index"),
                            lang_pair=entry.get("lang_pair") or "",
                        ))
        return out

    def stats(self) -> dict:
        files = [p for p in self.out_dir.iterdir() if p.is_file() and FILE_RE.fullmatch(p.name)]
        return {"bytes": sum(p.stat().st_size for p in files), "files": len(files)}

    def enforce_limit(self) -> None:
        """Apaga os vídeos menos usados até caber no teto (só nomes do padrão; nunca jobs ativos)."""
        limit = self.limit_bytes()
        if limit <= 0:
            return
        busy = self.busy_paths()
        vids = sorted((p for p in self.out_dir.iterdir() if p.is_file() and FILE_RE.fullmatch(p.name)
                       and p.suffix in (".mp4", ".mkv") and p not in busy), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in vids)
        for p in vids:
            if total <= limit:
                break
            total -= p.stat().st_size
            p.unlink(missing_ok=True)
            p.with_name(p.name + ".sig").unlink(missing_ok=True)

    def cleanup_temps(self) -> None:
        for p in self.out_dir.glob("*.part"):
            if FILE_RE.fullmatch(p.name):
                p.unlink(missing_ok=True)

    async def close(self) -> None:
        for ev in self.cancels.values():
            ev.set()
        for ev in self._batch_cancels.values():
            ev.set()
        kill_active()
        for t in [*list(self.tasks.values()), *list(self._batch_tasks.values())]:
            t.cancel()
        for t in [*list(self.tasks.values()), *list(self._batch_tasks.values())]:
            try:
                await t
            except BaseException:   # noqa: BLE001
                pass
