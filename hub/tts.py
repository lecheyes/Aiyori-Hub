"""Síntese de voz neural (edge-tts + kokoro-onnx sob demanda) com cache LRU em disco e fallback automático."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Callable

import httpx

from . import platform_os
from . import paths
from .tts_voices import find_voice, normalize_lang

NO_WINDOW = platform_os.subprocess_kwargs().get("creationflags", 0)
EDGE_TIMEOUT = 6.0
KOKORO_TIMEOUT = 10.0
DEFAULT_CACHE_MB = 150
MIN_SPEED, MAX_SPEED = 0.7, 1.35

# URLs fixas e imutáveis dos artefatos oficiais do kokoro-onnx v1.0 (zero SSRF).
KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"
KOKORO_MODEL_NAME = "kokoro-v1.0.onnx"
KOKORO_VOICES_NAME = "voices-v1.0.bin"


class TTSFallbackRequired(Exception):
    """Sinaliza ao endpoint que o cliente deve usar window.speechSynthesis."""


def _clamp_speed(raw) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return 1.0
    return max(MIN_SPEED, min(MAX_SPEED, round(v, 2)))


def _samples_to_wav(samples, sample_rate: int) -> bytes:
    """Converte amostras float [-1, 1] em WAV PCM 16-bit usando apenas stdlib (sem soundfile)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        if hasattr(samples, "clip") and hasattr(samples, "astype"):
            pcm = (samples.clip(-1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        else:
            pcm = b"".join(struct.pack("<h", max(-32767, min(32767, int(float(s) * 32767.0)))) for s in samples)
        wf.writeframes(pcm)
    return buf.getvalue()


class TTSService:
    """Orquestra cache LRU, edge-tts, kokoro-onnx opcional e download/remoção do Kokoro."""

    def __init__(self, cache_dir: Path, models_dir: Path, config_getter: Callable[[], dict]):
        self.cache_dir = Path(cache_dir)
        self.models_dir = Path(models_dir)
        self.config_getter = config_getter
        self._lock = threading.RLock()
        self._kokoro_inst = None
        self._install_proc: subprocess.Popen | None = None
        self._cancel_install = False
        self._install_state: dict = {
            "state": "idle",       # idle | downloading | installing | ready | error
            "stage": "",
            "percent": 0,
            "error": "",
        }

    # ---- configuração e helpers ---------------------------------------------
    def _cfg(self) -> dict:
        cfg = self.config_getter() or {}
        tts = cfg.get("tts") or {}
        return {
            "engine": tts.get("engine") if tts.get("engine") in ("edge", "kokoro", "browser") else "edge",
            "voices": tts.get("voices") if isinstance(tts.get("voices"), dict) else {},
            "speed": _clamp_speed(tts.get("speed", 1.0)),
            "fallback": bool(tts.get("fallback", True)),
            "cache_max_mb": max(10, int(tts.get("cache_max_mb") or DEFAULT_CACHE_MB)),
        }

    def _model_paths(self) -> tuple[Path, Path]:
        return self.models_dir / KOKORO_MODEL_NAME, self.models_dir / KOKORO_VOICES_NAME

    @staticmethod
    def kokoro_pkg_installed() -> bool:
        return importlib.util.find_spec("kokoro_onnx") is not None

    def kokoro_models_ready(self) -> bool:
        m, v = self._model_paths()
        return m.is_file() and m.stat().st_size > 0 and v.is_file() and v.stat().st_size > 0

    def kokoro_ready(self) -> bool:
        return self.kokoro_pkg_installed() and self.kokoro_models_ready()

    def kokoro_status(self) -> dict:
        m, v = self._model_paths()
        total = sum(p.stat().st_size for p in (m, v) if p.is_file())
        with self._lock:
            st = dict(self._install_state)
        ready = self.kokoro_ready()
        if ready and st["state"] == "idle":
            st["state"] = "ready"
            st["percent"] = 100
        return {
            "pkg_installed": self.kokoro_pkg_installed(),
            "models_ready": self.kokoro_models_ready(),
            "ready": ready,
            "bytes": total,
            **st,
        }

    # ---- cache LRU em disco -------------------------------------------------
    def _cache_key(self, engine: str, voice: str, speed: float, text: str) -> str:
        raw = f"{engine}|{voice}|{speed:.2f}|{text}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _cache_path(self, key: str, engine: str) -> Path:
        ext = "wav" if engine == "kokoro" else "mp3"
        return self.cache_dir / f"{key}.{ext}"

    def _cache_get(self, engine: str, voice: str, speed: float, text: str) -> tuple[bytes, str] | None:
        key = self._cache_key(engine, voice, speed, text)
        p = self._cache_path(key, engine)
        if not p.is_file():
            return None
        try:
            data = p.read_bytes()
            now = time.time()
            os.utime(p, (now, now))
            media_type = "audio/wav" if engine == "kokoro" else "audio/mpeg"
            return data, media_type
        except OSError:
            return None

    def _cache_put(self, engine: str, voice: str, speed: float, text: str, data: bytes) -> None:
        if not data:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            key = self._cache_key(engine, voice, speed, text)
            p = self._cache_path(key, engine)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, p)
            self._enforce_cache_limit()
        except OSError:
            pass

    def _cache_entries(self) -> list[tuple[Path, os.stat_result]]:
        out = []
        try:
            for p in self.cache_dir.iterdir():
                if p.is_file() and p.suffix in (".mp3", ".wav") and not p.is_symlink():
                    out.append((p, p.stat()))
        except OSError:
            pass
        return out

    def _enforce_cache_limit(self) -> None:
        limit = self._cfg()["cache_max_mb"] * 1024 * 1024
        entries = self._cache_entries()
        total = sum(st.st_size for _, st in entries)
        if total <= limit:
            return
        # Remove os acessados/modificados há mais tempo primeiro (LRU).
        entries.sort(key=lambda item: (item[1].st_atime, item[1].st_mtime))
        for p, st in entries:
            if total <= limit:
                break
            try:
                p.unlink()
                total -= st.st_size
            except OSError:
                continue

    def cache_stats(self) -> dict:
        entries = self._cache_entries()
        return {"files": len(entries), "bytes": sum(st.st_size for _, st in entries)}

    def cache_clear(self) -> dict:
        removed = freed = 0
        for p, st in self._cache_entries():
            try:
                p.unlink()
                removed += 1
                freed += st.st_size
            except OSError:
                continue
        return {"removed": removed, "freed_bytes": freed}

    # ---- motores ------------------------------------------------------------
    async def _synth_edge(self, text: str, voice_id: str, speed: float) -> bytes:
        import edge_tts

        rate_pct = round((speed - 1.0) * 100)
        rate = f"{rate_pct:+d}%"
        comm = edge_tts.Communicate(text, voice_id, rate=rate)

        async def _collect() -> bytes:
            chunks: list[bytes] = []
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    chunks.append(chunk["data"])
            return b"".join(chunks)

        data = await asyncio.wait_for(_collect(), timeout=EDGE_TIMEOUT)
        if not data:
            raise RuntimeError("edge-tts retornou áudio vazio")
        return data

    def _load_kokoro(self):
        with self._lock:
            if self._kokoro_inst is not None:
                return self._kokoro_inst
            from kokoro_onnx import Kokoro
            m, v = self._model_paths()
            self._kokoro_inst = Kokoro(str(m), str(v))
            return self._kokoro_inst

    def _synth_kokoro_sync(self, text: str, kokoro_voice: str, kokoro_lang: str, speed: float) -> bytes:
        kokoro = self._load_kokoro()
        samples, sr = kokoro.create(text, voice=kokoro_voice, speed=speed, lang=kokoro_lang)
        return _samples_to_wav(samples, sr)

    async def _run_engine(self, engine: str, text: str, lang_entry: dict, voice_entry: dict, speed: float) -> tuple[bytes, str]:
        voice_key = voice_entry["kokoro_voice"] if engine == "kokoro" else voice_entry["id"]
        if not voice_key:
            raise RuntimeError(f"idioma sem suporte no motor {engine}")
        hit = await asyncio.to_thread(self._cache_get, engine, voice_key, speed, text)
        if hit is not None:
            return hit
        if engine == "edge":
            data = await self._synth_edge(text, voice_key, speed)
            await asyncio.to_thread(self._cache_put, engine, voice_key, speed, text, data)
            return data, "audio/mpeg"
        if engine == "kokoro":
            if not await asyncio.to_thread(self.kokoro_ready):
                raise RuntimeError("kokoro-onnx não está pronto")
            klang = lang_entry.get("kokoro_lang") or "en-us"
            data = await asyncio.wait_for(
                asyncio.to_thread(self._synth_kokoro_sync, text, voice_key, klang, speed),
                timeout=KOKORO_TIMEOUT,
            )
            await asyncio.to_thread(self._cache_put, engine, voice_key, speed, text, data)
            return data, "audio/wav"
        raise RuntimeError(f"motor desconhecido: {engine}")

    async def synthesize(self, text: str, lang: str | None = None, voice: str | None = None,
                         speed: float | None = None, engine: str | None = None) -> tuple[bytes, str, dict]:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("texto vazio")
        if len(clean) > 600:
            clean = clean[:600]
        cfg = self._cfg()
        chosen_engine = engine if engine in ("edge", "kokoro", "browser") else cfg["engine"]
        if chosen_engine == "browser":
            raise TTSFallbackRequired("browser_selected")

        norm_lang = normalize_lang(lang)
        configured_voice = voice or cfg["voices"].get(norm_lang)
        norm_lang, lang_entry, voice_entry = find_voice(norm_lang, configured_voice)
        eff_speed = _clamp_speed(cfg["speed"] if speed is None else speed)

        order = [chosen_engine]
        if cfg["fallback"]:
            alt = "kokoro" if chosen_engine == "edge" else "edge"
            if alt == "edge" or await asyncio.to_thread(self.kokoro_ready):
                order.append(alt)

        errors: list[str] = []
        for eng in order:
            if eng == "kokoro" and not lang_entry.get("kokoro_supported"):
                errors.append("kokoro_unsupported_lang")
                continue
            try:
                audio, media_type = await self._run_engine(eng, clean, lang_entry, voice_entry, eff_speed)
                meta = {"engine": eng, "voice": voice_entry["id"], "lang": norm_lang}
                return audio, media_type, meta
            except Exception as exc:  # noqa: BLE001 — fallback controlado
                errors.append(f"{eng}: {exc}")
        raise TTSFallbackRequired("; ".join(errors) or "tts_unavailable")

    # ---- instalação / remoção sob demanda do Kokoro -------------------------
    def _set_install(self, **fields) -> None:
        with self._lock:
            self._install_state.update(fields)

    def start_kokoro_install(self) -> dict:
        with self._lock:
            if self._install_state["state"] in ("downloading", "installing"):
                return self.kokoro_status()
            if self.kokoro_ready():
                self._install_state = {"state": "ready", "stage": "ready", "percent": 100, "error": ""}
                return self.kokoro_status()
            self._cancel_install = False
            self._install_state = {"state": "downloading", "stage": "models", "percent": 0, "error": ""}
        threading.Thread(target=self._install_worker, daemon=True).start()
        return self.kokoro_status()

    MIN_VOICES_BYTES = 5_000_000
    PIP_TIMEOUT = 600                   # s; no estouro o pip é encerrado (kill + wait)
    MIN_MODEL_BYTES = 50_000_000

    def _download_fixed(self, url: str, dest: Path, pct_start: int, pct_end: int, min_bytes: int = 1) -> None:
        if dest.is_file() and dest.stat().st_size >= min_bytes:
            self._set_install(percent=pct_end)
            return
        self.models_dir.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        with httpx.Client(follow_redirects=True, timeout=120.0) as cli:
            with cli.stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                with open(part, "wb") as fh:
                    for chunk in resp.iter_bytes(65536):
                        if self._cancel_install:
                            raise RuntimeError("instalação cancelada")
                        fh.write(chunk)
                        done += len(chunk)
                        if total > 0:
                            pct = pct_start + int((done / total) * (pct_end - pct_start))
                            self._set_install(percent=min(pct_end, pct))
        if part.stat().st_size < min_bytes:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"arquivo incompleto ou corrompido: {dest.name}")
        os.replace(part, dest)

    def _install_worker(self) -> None:
        model_path, voices_path = self._model_paths()
        try:
            if not self.kokoro_pkg_installed():
                if paths.is_frozen():
                    raise RuntimeError("kokoro-onnx não está embutido neste executável")
                self._set_install(state="installing", stage="package", percent=5)
                proc = subprocess.Popen(
                    [sys.executable, "-m", "pip", "install", "--quiet", "kokoro-onnx"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    **platform_os.subprocess_kwargs(),
                )
                with self._lock:
                    self._install_proc = proc
                try:
                    _, stderr = proc.communicate(timeout=self.PIP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    proc.kill()                  # sem isso o pip seguia órfão e o close() não o achava
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=10)
                    raise RuntimeError("tempo esgotado ao instalar kokoro-onnx") from None
                finally:
                    with self._lock:
                        self._install_proc = None
                if self._cancel_install:
                    raise RuntimeError("instalação cancelada")
                if proc.returncode != 0:
                    err = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
                    raise RuntimeError(err[-1] if err else "falha ao instalar kokoro-onnx")
            self._set_install(state="downloading", stage="voices", percent=20)
            self._download_fixed(KOKORO_VOICES_URL, voices_path, 20, 35, self.MIN_VOICES_BYTES)
            self._set_install(state="downloading", stage="model", percent=35)
            self._download_fixed(KOKORO_MODEL_URL, model_path, 35, 99, self.MIN_MODEL_BYTES)
            self._set_install(state="ready", stage="ready", percent=100, error="")
        except Exception as exc:  # noqa: BLE001
            for part in (model_path.with_suffix(".onnx.part"), voices_path.with_suffix(".bin.part")):
                part.unlink(missing_ok=True)
            self._set_install(state="error", stage="", percent=0, error=str(exc)[:240])

    def remove_kokoro(self) -> dict:
        self.close()
        with self._lock:
            self._kokoro_inst = None
            self._install_state = {"state": "idle", "stage": "", "percent": 0, "error": ""}
        if self.models_dir.exists():
            shutil.rmtree(self.models_dir, ignore_errors=True)
        return self.kokoro_status()

    def close(self) -> None:
        self._cancel_install = True
        with self._lock:
            proc = self._install_proc
        if proc and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
