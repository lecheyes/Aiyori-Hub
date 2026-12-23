"""FFmpeg (imageio-ffmpeg, sem ffprobe): faixas, extração de legenda, preparo MP4 e Range."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import pysubs2

from . import platform_os

NO_WINDOW = platform_os.subprocess_kwargs().get("creationflags", 0)
TEXT_SUB_CODECS = {"ass", "ssa", "subrip", "srt", "mov_text", "webvtt", "text"}
BROWSER_VIDEO = {"h264", "vp8", "vp9"}   # AV1/HEVC são convertidos para H.264
BROWSER_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}
DIRECT_EXT = {".mp4", ".m4v", ".webm"}

_STREAM = re.compile(
    r"Stream #0:(\d+)(?:\[0x[0-9a-fA-F]+\])?(?:\(([\w-]+)\))?: (Video|Audio|Subtitle): ([\w-]+)(.*)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_TITLE = re.compile(r"^\s+title\s*:\s*(.+)$")
_CHANNELS = re.compile(r"\b(mono|stereo|2\.1|5\.1(?:\(side\))?|7\.1|\d+\s+channels)\b", re.I)
_CHAPTER = re.compile(r"^\s+Chapter #\d+:\d+: start (-?[\d.]+), end (-?[\d.]+)")
# "Intro"/"Outro" ficam de fora: em muitos lançamentos são cena de verdade
_OP = re.compile(r"\b(op\d*|opening|abertura)\b", re.I)
_ED = re.compile(r"\b(ed\d*|ending|encerramento|(end )?credits)\b", re.I)


def ffmpeg_exe() -> str:
    from . import paths
    found = platform_os.find_binary("ffmpeg", extra_dirs=(paths.bin_dir(), paths.user_bin_dir()))
    if found:
        return found
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


LOW_FLAGS = platform_os.subprocess_kwargs(low_priority=True).get("creationflags", 0)
LOW_PRIORITY: ContextVar[bool] = ContextVar("aiyori_low_priority", default=False)   # ligado no pré-preparo
_FFMPEG_JOB: ContextVar[dict | None] = ContextVar("aiyori_ffmpeg_job", default=None)
_low_procs: set[subprocess.Popen] = set()
_sub_locks: dict[str, threading.Lock] = {}


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", *args]
    if not LOW_PRIORITY.get():
        return subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              **platform_os.subprocess_kwargs())
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            **platform_os.subprocess_kwargs(low_priority=True))
    _low_procs.add(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        _low_procs.discard(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def kill_low() -> None:
    """Encerra os FFmpeg curtos (probe/legenda) do pré-preparo."""
    for proc in list(_low_procs):
        if proc.poll() is None:
            proc.kill()


def _set_normal_priority(proc: subprocess.Popen) -> None:
    platform_os.set_normal_priority(proc)


@dataclass
class Track:
    index: int
    kind: str          # video | audio | subtitle
    codec: str
    lang: str = ""
    title: str = ""
    default: bool = False
    text: bool = False  # legenda em texto (extraível)
    ten_bit: bool = False
    odd_pix: bool = False  # 4:2:2, 4:4:4 ou RGB: perfil que o navegador não toca
    channels: str = ""
    audio_index: int | None = None

    @property
    def stream_index(self) -> int:
        return self.index


@dataclass
class Probe:
    duration: float = 0.0
    video: list[Track] = field(default_factory=list)
    audio: list[Track] = field(default_factory=list)
    subtitles: list[Track] = field(default_factory=list)
    chapters: list[dict] = field(default_factory=list)   # {start, end, title, kind}

    def as_dict(self) -> dict:
        return asdict(self)


def chapter_kind(title: str) -> str:
    """op | ed | episode, só pelo nome do capítulo (nunca pelo tempo)."""
    return "op" if _OP.search(title) else "ed" if _ED.search(title) else "episode"


def normalize_chapters(raw: list[dict], duration: float) -> list[dict]:
    """Ordena, corta na duração e remove sobreposição; menos de 2 capítulos não segmenta nada."""
    if duration <= 0:
        return []
    items = sorted((c for c in raw if c["start"] < duration), key=lambda c: c["start"])
    out = []
    for i, c in enumerate(items):
        start = max(0.0, c["start"])
        end = min(c["end"], duration, items[i + 1]["start"] if i + 1 < len(items) else duration)
        if end - start >= 1:
            out.append({"start": start, "end": end, "title": c["title"], "kind": chapter_kind(c["title"])})
    return out if len(out) > 1 else []


def parse_probe(stderr: str) -> Probe:
    pr = Probe()
    m = _DURATION.search(stderr)
    if m:
        pr.duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    last: Track | None = None
    chapters: list[dict] = []
    chapter: dict | None = None
    for line in stderr.splitlines():
        cm = _CHAPTER.match(line)
        if cm:
            chapter = {"start": float(cm.group(1)), "end": float(cm.group(2)), "title": ""}
            chapters.append(chapter)
            last = None
            continue
        sm = _STREAM.search(line)
        if sm:
            chapter = None
            idx, lang, kind, codec, rest = sm.groups()
            kind = kind.lower()
            ch_m = _CHANNELS.search(rest) if kind == "audio" else None
            channels = ch_m.group(1).lower().replace("(side)", "") if ch_m else ""
            audio_idx = len(pr.audio) if kind == "audio" else None
            t = Track(index=int(idx), kind=kind, codec=codec.lower(),
                      lang="" if (lang or "und") == "und" else lang,
                      default="(default)" in rest, text=codec.lower() in TEXT_SUB_CODECS,
                      ten_bit=bool(re.search(r"p10|10le|p12", rest)),
                      odd_pix=bool(re.search(r"\b(yuvj?4(22|44|40)p|gbrp|rgb24|bgr0)", rest)),
                      channels=channels, audio_index=audio_idx)
            {"video": pr.video, "audio": pr.audio, "subtitle": pr.subtitles}[kind].append(t)
            last = t
            continue
        tm = _TITLE.match(line)
        if tm and chapter is not None and not chapter["title"]:
            chapter["title"] = tm.group(1).strip()
        elif tm and last and not last.title:
            last.title = tm.group(1).strip()
        elif line.startswith("  Stream") or line.startswith("Input #1"):
            last = None
    pr.chapters = normalize_chapters(chapters, pr.duration)
    return pr


def probe(path: str | Path) -> Probe:
    r = _run(["-i", str(path)], timeout=30)
    return parse_probe(r.stderr.decode("utf-8", "replace"))


def extract_subtitle(path: str | Path, index: int, out_dir: Path, codec: str, timeout: int = 120) -> Path:
    """Extrai a faixa `index` como .ass (ass/ssa) ou .srt (demais textos)."""
    with _sub_locks.setdefault(f"{out_dir}/{index}", threading.Lock()):   # player e pré-preparo não colidem
        return _extract_subtitle(path, index, out_dir, codec, timeout)


def _extract_subtitle(path: str | Path, index: int, out_dir: Path, codec: str, timeout: int) -> Path:
    ext = ".ass" if codec in {"ass", "ssa"} else ".srt"
    out = out_dir / f"track{index}{ext}"
    if out.exists() and out.stat().st_size > 0:
        return out
    out_dir.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(out.suffix + ".part")
    args = ["-y", "-i", str(path), "-map", f"0:{index}",
            "-c:s", "copy" if ext == ".ass" else "srt", "-f", "ass" if ext == ".ass" else "srt", str(part)]
    r = _run(args, timeout=timeout)
    if r.returncode != 0 or not part.exists():
        part.unlink(missing_ok=True)
        tail = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise RuntimeError(f"ffmpeg falhou ao extrair a faixa {index}: {tail[0]}")
    os.replace(part, out)
    return out


_SIGN_STYLE = re.compile(r"sign|song|op|ed|kara|title|note", re.I)


def load_cues(sub_path: str | Path) -> list[dict]:
    """Só falas: [{id, start, end, text, top}] em segundos; placas/desenhos/karaokê ficam fora."""
    return cues_from_subs(pysubs2.load(str(sub_path), encoding="utf-8"))


def cues_from_text(text: str) -> list[dict]:
    """Mesmo filtro de `load_cues`, para legendas baixadas/enviadas (SRT, ASS/SSA ou VTT)."""
    return cues_from_subs(pysubs2.SSAFile.from_string(text))


def cues_from_subs(subs: pysubs2.SSAFile) -> list[dict]:
    from . import mediastream as _ms

    cues: list[dict] = []
    for ev in sorted(subs.events, key=lambda e: e.start):
        if ev.is_comment:
            continue
        raw = ev.text or ""
        if re.search(r"\\p[1-9]", raw) or re.search(r"\\(pos|move)\(", raw):
            continue
        if ev.style and ev.style.lower() != "default" and _SIGN_STYLE.search(ev.style):
            continue
        text = re.sub(r"\s*\n\s*", "\n", ev.plaintext).strip()
        if not text:
            continue
        top = bool(re.search(r"\\an[789]", raw))
        st_obj = subs.styles.get(ev.style) if ev.style else None
        italic = bool(getattr(st_obj, "italic", False)) if st_obj else False
        if _ms._ITALIC_OFF_RE.search(raw):
            italic = False
        elif _ms._ITALIC_ON_RE.search(raw):
            italic = True
        bold = bool(getattr(st_obj, "bold", False)) if st_obj else False
        if _ms._BOLD_OFF_RE.search(raw):
            bold = False
        elif _ms._BOLD_ON_RE.search(raw):
            bold = True
        color_match = _ms._ASS_COLOR_RE.search(raw)
        color = _ms._ass_bgr_to_hex(color_match.group(1)) if color_match else (_ms._style_color_hex(st_obj) if st_obj else None)
        style_meta = {"italic": italic, "bold": bold, "color": color, "align": "top" if top else "bottom"}
        if cues and cues[-1]["text"] == text and abs(cues[-1]["end"] * 1000 - ev.start) < 50:
            cues[-1]["end"] = ev.end / 1000
            continue
        cues.append({"id": len(cues) + 1, "start": ev.start / 1000, "end": ev.end / 1000,
                     "text": text, "top": top, "style": style_meta})
    return cues


def cues_to_vtt(cues: list[dict]) -> str:
    """WebVTT das falas guardadas (as legendas de addon chegam em SRT/ASS e são normalizadas)."""
    def ts(sec: float) -> str:
        ms = max(0, int(round(float(sec) * 1000)))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"

    blocks = []
    for c in cues:
        text = "\n".join(line for line in str(c.get("text") or "").splitlines() if line.strip())
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if text:
            blocks.append(f"{ts(c['start'])} --> {ts(c['end'])}\n{text}\n")
    return "WEBVTT\n\n" + "\n".join(blocks)


# ---- preparo para o navegador -------------------------------------------------
COPY_CODECS = {"av1": "av1", "hevc": "hevc"}      # codec do arquivo → token de capacidade do cliente


def parse_caps(raw: str | None) -> frozenset[str]:
    """`caps` do cliente (`h264,av1,av1_10,hevc,hevc_10`): só tokens conhecidos; vazio = só o padrão."""
    ok = {"h264", "av1", "av1_10", "hevc", "hevc_10"}
    return frozenset(t for t in (raw or "").lower().split(",") if t in ok)


def can_copy_video(v: Track | None, caps: frozenset[str] | None) -> bool:
    """O cliente declarou que toca este codec (AV1/HEVC) → remux com `-c:v copy`, sem reencodar."""
    if v is None or not caps or v.odd_pix or v.codec not in COPY_CODECS:
        return False
    token = COPY_CODECS[v.codec] + ("_10" if v.ten_bit else "")
    return token in caps


def audio_map_args(audio_index: int | None = None, *, audio_ordinal: int | None = None) -> list[str]:
    """Argumentos ``-map`` para áudio: prefere ``0:a:<ordinal>`` quando explícito, senão ``0:<stream_index>``."""
    if audio_ordinal is not None:
        if isinstance(audio_ordinal, bool) or int(audio_ordinal) < 0:
            raise ValueError("faixa de áudio inválida")
        return ["-map", f"0:a:{audio_ordinal}"]
    if audio_index is not None:
        if isinstance(audio_index, bool) or int(audio_index) < 0:
            raise ValueError("faixa de áudio inválida")
        return ["-map", f"0:{audio_index}"]
    return ["-map", "0:a:0?"]


def cache_key(fid: str, audio_index: int | None, pr: Probe, mode: str = "") -> str:
    """Chave de cache isolada por arquivo, faixa de áudio e modo de cópia de vídeo."""
    default = pr.audio[0].index if pr.audio else None     # pedir a faixa padrão = não pedir faixa
    # remux com vídeo copiado (AV1/HEVC) tem chave própria: nunca vira resposta para quem só toca H.264
    copy = mode == "remux" and bool(pr.video) and pr.video[0].codec not in BROWSER_VIDEO
    return f"{fid}-a{audio_index if audio_index not in (None, default) else 'd'}{'-cp' if copy else ''}"


def play_mode(path: Path, pr: Probe, audio_index: int | None = None, caps: frozenset[str] | None = None) -> str:
    """direct | remux | transcode. `caps` (opcional) libera remux de AV1/HEVC quando o navegador os toca."""
    v = pr.video[0] if pr.video else None
    a_default = pr.audio[0].index if pr.audio else None
    audio = next((a for a in pr.audio if a.index == audio_index), pr.audio[0] if pr.audio else None)
    if can_copy_video(v, caps):
        return "remux"
    video_ok = v is None or (v.codec in BROWSER_VIDEO and not v.ten_bit and not v.odd_pix)
    audio_ok = audio is None or audio.codec in BROWSER_AUDIO
    if not video_ok:
        return "transcode"
    if path.suffix.lower() in DIRECT_EXT and audio_ok and (audio_index in (None, a_default)):
        return "direct"
    return "remux"


# ---- encoder H.264 (GPU com fallback para CPU) ---------------------------------
CPU_ENCODER = "libx264"
HW_ENCODERS = (("h264_videotoolbox",) if sys.platform == "darwin" else ()) + ("h264_nvenc", "h264_qsv", "h264_amf")
ENCODER_LABELS = {
    "h264_nvenc": "NVENC",
    "h264_qsv": "QSV",
    "h264_amf": "AMF",
    "h264_videotoolbox": "VideoToolbox",
    CPU_ENCODER: "CPU",
    "copy": "COPY",
}
VIDEO_ARGS = {
    # p2 + ll: velocidade de streaming (múltiplos do tempo real) com qualidade ainda boa em CQ 24
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p2", "-tune", "ll", "-rc", "vbr", "-cq", "24", "-b:v", "0"],
    "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "23", "-qp_p", "23"],
    "h264_videotoolbox": ["-c:v", "h264_videotoolbox", "-q:v", "65"],
    CPU_ENCODER: ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22"],
}
HWACCEL = {"h264_nvenc": "cuda", "h264_qsv": "d3d11va", "h264_amf": "d3d11va"}   # decode por GPU (opcional)
_hw_lock = threading.Lock()
_hw_cache: list[str] = []


def encode_attempts(chosen: str) -> list[tuple[str, bool]]:
    """Cascata (codec, decode_por_gpu): GPU/GPU → GPU encode + CPU decode → CPU/CPU. Cada falha limpa passa à próxima."""
    if chosen == CPU_ENCODER:
        return [(CPU_ENCODER, False)]
    out = [(chosen, False), (CPU_ENCODER, False)]
    if chosen in HWACCEL:
        out.insert(0, (chosen, True))
    return out


def hwaccel_args(codec: str, hw_decode: bool) -> list[str]:
    return ["-hwaccel", HWACCEL[codec]] if hw_decode and codec in HWACCEL else []


def encoder_args(codec: str) -> list[str]:
    # o QSV converte yuv420p → nv12 sozinho; o H.264 gravado continua 4:2:0 8-bit
    return [*VIDEO_ARGS[codec], "-pix_fmt", "yuv420p"]


def encoder_works(codec: str) -> bool:
    """Encode real de 1 quadro para `null`: `-encoders` lista GPUs mesmo sem driver."""
    try:
        r = _run(["-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=1", "-frames:v", "1",
                  *encoder_args(codec), "-f", "null", "-"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def detect_encoder(preference: str = "auto") -> str:
    """Codec a usar. A detecção de hardware roda uma vez por processo."""
    if preference == "cpu":
        return CPU_ENCODER
    with _hw_lock:
        if not _hw_cache:
            _hw_cache.append(next((c for c in HW_ENCODERS if encoder_works(c)), CPU_ENCODER))
        return _hw_cache[0]


def reset_encoder_cache() -> None:
    with _hw_lock:
        _hw_cache.clear()


# ---- progresso (-progress pipe:1) ---------------------------------------------
class Progress:
    """Acumula as linhas `chave=valor` do FFmpeg em percentual e velocidade."""

    def __init__(self, duration: float):
        self.duration = duration
        self.percent = 0.0
        self.speed = ""

    def feed(self, line: str) -> None:
        key, _, value = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and self.duration > 0:   # ambos em microssegundos
            try:
                done = int(value) / 1_000_000
            except ValueError:
                return
            self.percent = round(max(self.percent, min(99.9, max(0.0, done / self.duration * 100))), 1)
        elif key == "speed":
            m = re.fullmatch(r"\s*([\d.]+(?:e\+?\d+)?)x\s*", value)
            if m:
                x = float(m.group(1))
                self.speed = f"{x:.1f}x" if x < 100 else f"{x:.0f}x"
        elif key == "progress" and value == "end":
            self.percent = 100.0


# ---- preparo + cache de vídeo -------------------------------------------------
CACHE_FILE = re.compile(r"[0-9a-f]{20}-a(\d+|d)(-cp)?(\.part)?\.mp4")   # `-cp` = remux com vídeo copiado (AV1/HEVC)
IN_USE_SECONDS = 120.0
JOIN_PERCENT, JOIN_SECONDS = 80.0, 15.0      # pré-preparo quase pronto: vale esperar o MP4 em vez do HLS


def job_view(job: dict | None) -> dict:
    """Estado detalhado (sem caminho local): idle | remuxing | transcoding | ready | error."""
    job = job or {"state": "idle"}
    state = job["state"]
    if state == "working":
        state = "remuxing" if job["mode"] == "remux" else "transcoding"
    return {"state": state, "percent": job.get("percent", 0), "encoder": job.get("encoder", ""),
            "speed": job.get("speed", ""), "error": job.get("error", ""), "source": job.get("source", "")}


class PrepareJobs:
    """Remux/transcode em thread, um por (arquivo, áudio); dona do cache `cache/play` (LRU)."""

    def __init__(self, out_dir: Path, preference: Callable[[], str] | None = None,
                 limit_bytes: Callable[[], int] | None = None):
        self.out_dir = out_dir
        self.preference = preference or (lambda: "auto")
        self.limit_bytes = limit_bytes or (lambda: 0)          # 0 = ilimitado
        self.lease_seconds = IN_USE_SECONDS
        self.jobs: dict[str, dict] = {}
        self._held: dict[str, float] = {}                      # chave → protegido até (monotonic)
        self._procs: dict[str, subprocess.Popen] = {}
        self._bg_key: str | None = None
        self._closed = False
        self._lock = threading.Lock()

    def status(self, key: str) -> dict | None:
        with self._lock:
            j = self.jobs.get(key)
            if j and j["state"] == "ready" and not Path(j["path"]).exists():
                del self.jobs[key]                             # apagado pela limpeza do cache
                return None
            return dict(j) if j else None

    def _cancel_key(self, key: str | None) -> None:
        if not key:
            return
        with self._lock:
            proc = self._procs.get(key)
            job = self.jobs.get(key)
            if job and job.get("state") == "working":
                self.jobs.pop(key, None)
        if proc and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        (self.out_dir / f"{key}.part.mp4").unlink(missing_ok=True)

    def cancel_background(self, key: str) -> None:
        """Cancela o job só se ele ainda for de segundo plano (o player não assumiu)."""
        with self._lock:
            if not key or self._bg_key != key:
                return
            self._bg_key = None
        self._cancel_key(key)

    def discard_slow_background(self, key: str, duration: float) -> bool:
        """Transcode de fundo ainda longe do fim: descarta o MP4 para o player tocar já por HLS."""
        with self._lock:
            j = self.jobs.get(key)
            if self._bg_key != key or not j or j["state"] != "working" or j["mode"] != "transcode":
                return False
            percent = j.get("percent", 0)
            try:
                left = duration * (1 - percent / 100) / float(j.get("speed", "").rstrip("x"))
            except (ValueError, ZeroDivisionError):
                left = float("inf")                            # FFmpeg ainda não informou a velocidade
            if percent >= JOIN_PERCENT or left <= JOIN_SECONDS:
                return False
        self.cancel_background(key)
        return True

    def working(self) -> bool:
        with self._lock:
            return any(v.get("state") == "working" for v in self.jobs.values())

    def available(self, key: str, src: Path) -> bool:
        """Já existe (ou está saindo) o MP4 desta chave: melhor que abrir outra conversão."""
        job = self.status(key)
        if job and job["state"] in ("working", "ready"):
            return True
        out = self.out_dir / f"{key}.mp4"
        try:
            return out.exists() and out.stat().st_mtime >= src.stat().st_mtime
        except (OSError, AttributeError):
            return False

    def cancel_file_jobs(self, fid: str, *, except_key: str | None = None) -> int:
        """Encerra conversões ativas de outras faixas de áudio do mesmo arquivo."""
        prefix = f"{fid}-a"
        with self._lock:
            keys = [
                k for k in set(self.jobs) | set(self._procs)
                if k.startswith(prefix) and k != except_key
                and (k in self._procs or (self.jobs.get(k) or {}).get("state") == "working")
            ]
        for k in keys:
            self._cancel_key(k)
        return len(keys)

    def build_args(
        self,
        src: Path,
        part: Path,
        mode: str,
        audio_index: int | None,
        codec: str,
        hw_dec: bool,
        *,
        audio_ordinal: int | None = None,
    ) -> list[str]:
        amap = audio_map_args(audio_index, audio_ordinal=audio_ordinal)
        video = ["-c:v", "copy", *(["-tag:v", "hvc1"] if mode == "remux" and self._is_hevc(src) else [])] if codec == "copy" else [
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", *encoder_args(codec)]
        return ["-y", *hwaccel_args(codec, hw_dec), "-i", str(src), "-map", "0:v:0", *amap, *video,
                "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-sn", "-dn",
                "-movflags", "+faststart", str(part)]

    def start(self, key: str, src: Path, mode: str, audio_index: int | None,
              duration: float = 0.0, source: str = "", low: bool = False,
              *, audio_ordinal: int | None = None) -> dict:
        out = self.out_dir / f"{key}.mp4"
        drop, promote = None, None
        with self._lock:
            if not low and self._bg_key:
                if self._bg_key == key:
                    promote = self._procs.get(key)       # join: o player assume o job em andamento
                else:
                    drop = self._bg_key
                self._bg_key = None
        if drop:
            self._cancel_key(drop)
        if not low and "-a" in key:
            self.cancel_file_jobs(key.split("-a", 1)[0], except_key=key)
        if promote:
            _set_normal_priority(promote)
        with self._lock:
            j = self.jobs.get(key)
            if j and (j["state"] == "working" or (j["state"] == "ready" and out.exists())):
                return dict(j)
            base = {"mode": mode, "path": str(out), "source": source, "speed": ""}
            if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
                self.jobs[key] = {**base, "state": "ready", "percent": 100, "encoder": ""}
                self._hold(key)
                return dict(self.jobs[key])
            if low:
                self._bg_key = key
            job = self.jobs[key] = {**base, "state": "working", "percent": 0,
                                    "encoder": ENCODER_LABELS["copy"] if mode == "remux" else ""}
            snapshot = dict(job)
        threading.Thread(
            target=self._work,
            args=(key, src, out, mode, audio_index, duration, audio_ordinal),
            daemon=True,
        ).start()
        return snapshot

    def _update(self, key: str, job: dict | None = None, **fields) -> None:
        with self._lock:
            if key in self.jobs and (job is None or self.jobs[key] is job):
                self.jobs[key].update(fields)

    def _work(self, key: str, src: Path, out: Path, mode: str, audio_index: int | None,
              duration: float, audio_ordinal: int | None = None) -> None:
        part = out.with_suffix(".part.mp4")
        with self._lock:
            job = self.jobs.get(key)
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            duration = duration or probe(src).duration
            if mode == "remux":
                attempts = [("copy", False)]
            else:
                attempts = encode_attempts(detect_encoder(self.preference()))
            for n, (codec, hw_dec) in enumerate(attempts):
                self._update(key, job, encoder=ENCODER_LABELS[codec], percent=0, speed="")
                args = self.build_args(src, part, mode, audio_index, codec, hw_dec, audio_ordinal=audio_ordinal)
                try:
                    token = _FFMPEG_JOB.set(job)
                    try:
                        self._ffmpeg(key, args, duration)
                    finally:
                        _FFMPEG_JOB.reset(token)
                    break
                except Exception:
                    part.unlink(missing_ok=True)
                    # GPU recusou este arquivo → próxima etapa da cascata (nunca depois de um cancelamento)
                    if n + 1 >= len(attempts) or self._closed or self.jobs.get(key) is not job:
                        raise
            with self._lock:
                if self._closed or self.jobs.get(key) is not job:
                    part.unlink(missing_ok=True)
                    return
                os.replace(part, out)
            result = {"state": "ready", "percent": 100}
        except Exception as e:  # noqa: BLE001 — estado vai para a UI
            part.unlink(missing_ok=True)
            msg = str(e).replace(str(src), src.name).replace(str(part), part.name)
            result = {"state": "error", "error": msg[:300]}
        with self._lock:
            if self.jobs.get(key) is not job:                      # cancelado: não mexe no job que veio depois
                return
            if result["state"] == "ready":
                self._hold(key)
            if key in self.jobs:
                self.jobs[key].update(result)
        if result["state"] == "ready":
            self.enforce_limit()

    @staticmethod
    def _is_hevc(src: Path) -> bool:
        try:
            pr = probe(src)
        except Exception:  # noqa: BLE001
            return False
        return bool(pr.video and pr.video[0].codec == "hevc")

    def _ffmpeg(self, key: str, args: list[str], duration: float, timeout: float = 6 * 3600,
                *, job: dict | None = None) -> None:
        """Roda o FFmpeg publicando o progresso; stderr vai para arquivo para o pipe nunca travar."""
        if job is None:
            job = _FFMPEG_JOB.get()
        with self._lock:
            if self._closed or key not in self.jobs or (job is not None and self.jobs.get(key) is not job):
                raise RuntimeError("cancelado")
        progress = Progress(duration)
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-nostats", "-progress", "pipe:1", *args],
                stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL,
                **platform_os.subprocess_kwargs(low_priority=(key == self._bg_key)))
            stale = False
            with self._lock:
                if self._closed or key not in self.jobs or (job is not None and self.jobs.get(key) is not job):
                    stale = True
                    proc.kill()
                else:
                    self._procs[key] = proc
            if stale:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                if proc.stdout is not None:
                    proc.stdout.close()
                raise RuntimeError("cancelado")
            killer = threading.Timer(timeout, proc.kill)
            killer.daemon = True
            killer.start()
            try:
                for raw in proc.stdout:
                    progress.feed(raw.decode("utf-8", "replace"))
                    self._update(key, job, percent=progress.percent, speed=progress.speed)
                code = proc.wait()
            finally:
                killer.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                with self._lock:
                    if self._procs.get(key) is proc:
                        self._procs.pop(key, None)
            if code != 0:
                err.seek(0)
                lines = err.read().decode("utf-8", "replace").strip().splitlines()
                raise RuntimeError(lines[-1] if lines else f"ffmpeg saiu com código {code}")

    def close(self) -> None:
        """Encerra conversões em andamento (o FFmpeg não pode sobreviver ao Hub)."""
        self._closed = True
        with self._lock:
            procs = list(self._procs.values())
        for p in procs:
            try:
                p.kill()
                p.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        kill_low()

    # ---- cache ----------------------------------------------------------------
    def _hold(self, key: str) -> None:
        self._held[key] = time.monotonic() + self.lease_seconds

    def touch(self, key: str) -> None:
        """Marca uso (reprodução): protege da limpeza e vai para o fim da fila LRU."""
        path = self.out_dir / f"{key}.mp4"
        with self._lock:
            self._hold(key)
            try:
                os.utime(path, (time.time(), path.stat().st_mtime))   # só o atime; o mtime valida a origem
            except OSError:
                pass

    def touch_file(self, fid: str) -> None:
        for path, _ in self._entries():
            if path.name.startswith(f"{fid}-a") and not path.name.endswith(".part.mp4"):
                self.touch(path.stem)

    def _entries(self) -> list[tuple[Path, os.stat_result]]:
        """Só os MP4 gerados pelo Hub, direto em `cache/play`."""
        out = []
        try:
            for p in self.out_dir.iterdir():
                if CACHE_FILE.fullmatch(p.name) and p.is_file() and not p.is_symlink():
                    out.append((p, p.stat()))
        except OSError:
            pass
        return out

    def _busy(self, path: Path) -> bool:
        key = path.name.split(".")[0]
        job = self.jobs.get(key)
        return bool(job and job["state"] == "working") or self._held.get(key, 0) > time.monotonic()

    def file_in_use(self, fid: str) -> bool:
        """Conversão ativa ou lease de reprodução para algum áudio deste arquivo."""
        now = time.monotonic()
        with self._lock:
            prefix = f"{fid}-a"
            return (any(k.startswith(prefix) and until > now for k, until in self._held.items())
                    or any(k.startswith(prefix) and j["state"] == "working" for k, j in self.jobs.items()))

    def _delete(self, path: Path) -> bool:
        try:
            path.unlink()
        except OSError:                                        # aberto por um stream no Windows
            return False
        if not path.name.endswith(".part.mp4"):
            self.jobs.pop(path.stem, None)
        return True

    def stats(self) -> dict:
        entries = self._entries()
        return {"files": sum(1 for p, _ in entries if not p.name.endswith(".part.mp4")),
                "bytes": sum(s.st_size for _, s in entries)}

    def clear(self) -> dict:
        """Apaga todos os MP4 preparados ociosos."""
        removed = freed = kept = 0
        with self._lock:
            for path, st in self._entries():
                if not self._busy(path) and self._delete(path):
                    removed, freed = removed + 1, freed + st.st_size
                else:
                    kept += 1
        return {"removed": removed, "freed_bytes": freed, "kept": kept}

    def enforce_limit(self) -> int:
        """LRU: remove os preparados menos usados até caber no teto. Devolve quantos saíram."""
        limit = self.limit_bytes()
        if limit <= 0:
            return 0
        removed = 0
        with self._lock:
            entries = self._entries()
            total = sum(s.st_size for _, s in entries)
            for path, st in sorted(entries, key=lambda e: max(e[1].st_atime, e[1].st_mtime)):
                if total <= limit:
                    break
                if not self._busy(path) and self._delete(path):
                    total, removed = total - st.st_size, removed + 1
        return removed


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """`bytes=a-b` → (a, b) inclusivo. None = sem Range. ValueError = 416."""
    if not header:
        return None
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header)
    if not m or (m.group(1) == "" and m.group(2) == ""):
        raise ValueError("range inválido")
    if m.group(1) == "":
        n = int(m.group(2))
        if n == 0:
            raise ValueError("range vazio")
        start, end = max(0, size - n), size - 1
    else:
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
        end = min(end, size - 1)
    if start >= size or start > end:
        raise ValueError("fora do arquivo")
    return start, end
