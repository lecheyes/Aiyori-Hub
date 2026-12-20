"""Cliente Discord Rich Presence (Local IPC) em Python puro, sem dependências externas."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import urllib.parse
import uuid
from typing import Any, Callable

# Client ID padrão opcional (pode ser sobrescrito em config.json -> discord_rpc.client_id)
DEFAULT_DISCORD_CLIENT_ID = ""
DEFAULT_ASSET_KEY = "aiyori_logo"

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

SEEK_DEBOUNCE_SEC = 3.0
BACKOFF_STEPS = (5.0, 15.0, 30.0)
_CLIENT_ID_RE = re.compile(r"^\d{17,22}$")


def valid_client_id(value: str) -> bool:
    return bool(_CLIENT_ID_RE.fullmatch((value or "").strip()))


def effective_client_id(cfg: dict) -> str:
    rpc = (cfg or {}).get("discord_rpc") or {}
    cid = str(rpc.get("client_id") or "").strip()
    if cid:
        return cid
    return DEFAULT_DISCORD_CLIENT_ID.strip()


def encode_frame(op: int, payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack("<II", op, len(body)) + body


def decode_frame(raw: bytes) -> tuple[int, dict]:
    if len(raw) < 8:
        raise ValueError("frame IPC incompleto")
    op, length = struct.unpack("<II", raw[:8])
    body = raw[8:8 + length]
    if len(body) < length:
        raise ValueError("payload IPC truncado")
    return op, json.loads(body.decode("utf-8", "replace"))


def _clip(text: str, limit: int = 128) -> str:
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return ""
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _safe_https_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw or len(raw) > 512:
        return ""
    try:
        p = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if p.scheme.lower() != "https" or not p.netloc:
        return ""
    return raw


def build_activity(payload: dict, rpc_cfg: dict, *, now: float | None = None) -> dict | None:
    """Monta o objeto `activity` (type=3 Watching) ou retorna None para limpar."""
    if not isinstance(payload, dict):
        return None
    paused = bool(payload.get("paused"))
    if paused and bool(rpc_cfg.get("hide_when_paused", False)):
        return None

    kind = str(payload.get("kind") or "anime").strip().lower()
    title = _clip(payload.get("title") or "Aiyori Hub", 128) or "Aiyori Hub"
    year = payload.get("year")
    season = payload.get("season")
    episode = payload.get("episode")
    ep_title = _clip(payload.get("episode_title") or "", 64)

    details = title
    state = ""

    if kind == "movie":
        if year is not None and str(year).isdigit():
            details = _clip(f"{title} ({year})", 128)
        state = "Pausado" if paused else "Filme"
    elif kind == "series":
        code = ""
        try:
            if season is not None and episode is not None:
                code = f"S{int(season):02d}E{int(episode):02d}"
            elif episode is not None:
                code = f"E{int(episode):02d}"
        except (TypeError, ValueError):
            code = ""
        if paused:
            state = f"{code} · Pausado" if code else "Pausado"
        elif code and ep_title and len(ep_title) <= 44:
            state = _clip(f"{code} · {ep_title}", 128)
        elif code:
            state = code
        else:
            state = ep_title or "Assistindo"
    else:
        # anime (padrão)
        ep_label = ""
        if episode is not None and str(episode).strip() != "":
            ep_label = f"Episódio {episode}"
        if paused:
            state = f"{ep_label} · Pausado" if ep_label else "Pausado"
        else:
            state = ep_label or "Assistindo"

    # Discord exige strings com pelo menos 2 caracteres em details/state
    if len(details) < 2:
        details = f"{details} " if details else "Aiyori Hub"
    if len(state) < 2:
        state = "Assistindo"

    activity: dict[str, Any] = {
        "type": 3,
        "details": _clip(details, 128),
        "state": _clip(state, 128),
    }

    if not paused and bool(rpc_cfg.get("show_timestamps", True)):
        try:
            pos = float(payload.get("position") or 0.0)
            dur = float(payload.get("duration") or 0.0)
        except (TypeError, ValueError):
            pos, dur = 0.0, 0.0
        if dur > 0 and pos >= 0:
            clamped = min(pos, dur)
            ts_now = float(time.time() if now is None else now)
            start = int(ts_now - clamped)
            end = int(ts_now + max(0.0, dur - clamped))
            activity["timestamps"] = {"start": start, "end": end}

    show_poster = bool(rpc_cfg.get("show_poster", True))
    poster = _safe_https_url(payload.get("poster_url") or "") if show_poster else ""
    activity["assets"] = {
        "large_image": poster or DEFAULT_ASSET_KEY,
        "large_text": _clip(title, 128) or "Aiyori Hub",
    }
    return activity


class _WindowsPipeTransport:
    def __init__(self, path: str):
        self.path = path
        self._fh = open(path, "r+b", buffering=0)

    def write(self, data: bytes) -> None:
        self._fh.write(data)

    def read_exact(self, n: int) -> bytes:
        chunks: list[bytes] = []
        remaining = n
        while remaining > 0:
            part = self._fh.read(remaining)
            if not part:
                raise EOFError("pipe IPC fechado pelo Discord")
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks)

    def close(self) -> None:
        try:
            self._fh.close()
        except OSError:
            pass


class _UnixSocketTransport:
    def __init__(self, path: str, timeout: float = 2.0):
        self.path = path
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        self._sock.connect(path)

    def write(self, data: bytes) -> None:
        self._sock.sendall(data)

    def read_exact(self, n: int) -> bytes:
        chunks: list[bytes] = []
        remaining = n
        while remaining > 0:
            part = self._sock.recv(remaining)
            if not part:
                raise EOFError("socket IPC fechado pelo Discord")
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def _candidate_ipc_paths() -> list[str]:
    if sys.platform == "win32":
        return [rf"\\.\pipe\discord-ipc-{i}" for i in range(10)]
    roots: list[str] = []
    for var in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"):
        val = os.environ.get(var)
        if val and val not in roots:
            roots.append(val)
    if "/tmp" not in roots:
        roots.append("/tmp")
    paths: list[str] = []
    for root in roots:
        for sub in ("", "app/com.discordapp.Discord", "snap.discord"):
            base = os.path.join(root, sub) if sub else root
            for i in range(10):
                paths.append(os.path.join(base, f"discord-ipc-{i}"))
    return paths


def default_transport_factory() -> Any | None:
    """Tenta abrir o primeiro pipe/socket Discord IPC disponível (0..9)."""
    for path in _candidate_ipc_paths():
        try:
            if sys.platform == "win32":
                return _WindowsPipeTransport(path)
            if os.path.exists(path):
                return _UnixSocketTransport(path)
        except OSError:
            continue
    return None


class DiscordRPCManager:
    """Gerencia conexão local IPC com o Discord de forma resiliente e não-bloqueante."""

    def __init__(
        self,
        config_loader: Callable[[], dict],
        *,
        transport_factory: Callable[[], Any | None] | None = None,
        debounce_sec: float = SEEK_DEBOUNCE_SEC,
        clock: Callable[[], float] | None = None,
    ):
        self._load_config = config_loader
        self._transport_factory = transport_factory or default_transport_factory
        self._debounce_sec = float(debounce_sec)
        self._clock = clock or time.monotonic

        self._lock = threading.Lock()
        self._transport: Any | None = None
        self._connected_client_id = ""
        self._connected = False
        self._fail_count = 0
        self._next_retry_at = 0.0
        self._closed = False

        self._debounce_timer: threading.Timer | None = None
        self._pending_payload: dict | None = None
        self._last_payload: dict | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aiyori-discord")

    def status(self) -> dict:
        cfg = self._load_config() or {}
        rpc = cfg.get("discord_rpc") or {}
        enabled = bool(rpc.get("enabled", False))
        cid = effective_client_id(cfg)
        has_cid = valid_client_id(cid)
        with self._lock:
            connected = self._connected and self._transport is not None
        if not enabled:
            state = "disabled"
        elif not has_cid:
            state = "missing_client_id"
        elif connected:
            state = "connected"
        else:
            state = "disconnected"
        return {
            "enabled": enabled,
            "connected": bool(enabled and has_cid and connected),
            "has_client_id": has_cid,
            "state": state,
        }

    def update(self, payload: dict, *, event: str = "play") -> bool:
        """Agenda atualização de presença. `seek` aplica debounce; demais eventos são imediatos."""
        if self._closed:
            return False
        cfg = self._load_config() or {}
        rpc = cfg.get("discord_rpc") or {}
        if not rpc.get("enabled"):
            return False
        if payload.get("is_cinema") and not rpc.get("show_cinema", True):
            return False
        if not valid_client_id(effective_client_id(cfg)):
            return False

        ev = str(event or "play").strip().lower()
        data = dict(payload)
        with self._lock:
            self._last_payload = data
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
            if ev == "seek" and self._debounce_sec > 0:
                self._pending_payload = data
                timer = threading.Timer(self._debounce_sec, self._flush_debounced)
                timer.daemon = True
                self._debounce_timer = timer
                timer.start()
                return True
            self._pending_payload = None
        self._submit(self._send_presence_sync, data)
        return True

    def clear(self) -> None:
        """Limpa a atividade imediatamente (ex.: ao fechar player ou desativar RPC)."""
        with self._lock:
            self._last_payload = None
            self._pending_payload = None
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
            if self._closed:
                return
        self._submit(self._send_clear_sync)

    def on_config_changed(self) -> None:
        """Reage a alterações em config.json: desconecta se desligado ou se o Client ID mudou."""
        cfg = self._load_config() or {}
        rpc = cfg.get("discord_rpc") or {}
        enabled = bool(rpc.get("enabled", False))
        cid = effective_client_id(cfg)
        with self._lock:
            self._fail_count = 0
            self._next_retry_at = 0.0
            last = dict(self._last_payload) if self._last_payload else None
            need_reset = (not enabled) or (self._connected_client_id and self._connected_client_id != cid)
        if not enabled:
            self.clear()
            self._submit(self._disconnect_sync)
            return
        if need_reset:
            self._submit(self._disconnect_sync)
        if last and valid_client_id(cid):
            if last.get("is_cinema") and not rpc.get("show_cinema", True):
                self.clear()
            else:
                self._submit(self._send_presence_sync, last)

    def probe_connection(self) -> dict:
        """Tenta conectar (respeitando backoff) para atualizar o status exibido nas configurações."""
        cfg = self._load_config() or {}
        rpc = cfg.get("discord_rpc") or {}
        if rpc.get("enabled") and valid_client_id(effective_client_id(cfg)) and not self._closed:
            with self._lock:
                already = self._connected and self._transport is not None
            if not already:
                fut = self._submit(self._ensure_connected_sync, effective_client_id(cfg))
                if fut is not None:
                    try:
                        fut.result(timeout=1.5)
                    except Exception:  # noqa: BLE001
                        pass
        return self.status()

    def close(self) -> None:
        """Limpa presença, fecha o pipe/socket e encerra o executor de I/O."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._pending_payload = None
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
        try:
            fut = self._executor.submit(self._shutdown_sync)
            fut.result(timeout=2.0)
        except Exception:  # noqa: BLE001
            self._disconnect_sync()
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)

    # ---- execução em thread isolada -------------------------------------------

    def _submit(self, fn: Callable[..., Any], *args: Any):
        try:
            return self._executor.submit(fn, *args)
        except RuntimeError:
            return None

    def _flush_debounced(self) -> None:
        with self._lock:
            self._debounce_timer = None
            data = self._pending_payload
            self._pending_payload = None
            if self._closed or data is None:
                return
        self._submit(self._send_presence_sync, data)

    def _read_frame(self, transport: Any) -> tuple[int, dict]:
        header = transport.read_exact(8)
        op, length = struct.unpack("<II", header)
        if length > 1_048_576:
            raise ValueError("resposta IPC excede limite seguro")
        body = transport.read_exact(length) if length else b"{}"
        return op, json.loads(body.decode("utf-8", "replace"))

    def _disconnect_sync(self) -> None:
        with self._lock:
            tr = self._transport
            self._transport = None
            self._connected = False
            self._connected_client_id = ""
        if tr is not None:
            try:
                tr.close()
            except Exception:  # noqa: BLE001
                pass

    def _mark_failure(self) -> None:
        with self._lock:
            idx = min(self._fail_count, len(BACKOFF_STEPS) - 1)
            self._fail_count += 1
            self._next_retry_at = self._clock() + BACKOFF_STEPS[idx]

    def _ensure_connected_sync(self, client_id: str) -> bool:
        with self._lock:
            if self._transport is not None and self._connected and self._connected_client_id == client_id:
                return True
            if self._clock() < self._next_retry_at:
                return False

        self._disconnect_sync()
        try:
            tr = self._transport_factory()
            if tr is None:
                self._mark_failure()
                return False
            tr.write(encode_frame(OP_HANDSHAKE, {"v": 1, "client_id": client_id}))
            op, _resp = self._read_frame(tr)
            if op == OP_CLOSE:
                tr.close()
                self._mark_failure()
                return False
            with self._lock:
                self._transport = tr
                self._connected = True
                self._connected_client_id = client_id
                self._fail_count = 0
                self._next_retry_at = 0.0
            return True
        except Exception:  # noqa: BLE001
            self._disconnect_sync()
            self._mark_failure()
            return False

    def _send_activity_frame(self, activity: dict | None, client_id: str) -> bool:
        if not self._ensure_connected_sync(client_id):
            return False
        frame = encode_frame(OP_FRAME, {
            "cmd": "SET_ACTIVITY",
            "args": {"pid": os.getpid(), "activity": activity},
            "nonce": uuid.uuid4().hex,
        })
        with self._lock:
            tr = self._transport
        if tr is None:
            return False
        try:
            tr.write(frame)
            op, _resp = self._read_frame(tr)
            if op == OP_CLOSE:
                self._disconnect_sync()
                self._mark_failure()
                return False
            return True
        except Exception:  # noqa: BLE001
            self._disconnect_sync()
            self._mark_failure()
            return False

    def _send_presence_sync(self, payload: dict) -> bool:
        cfg = self._load_config() or {}
        rpc = cfg.get("discord_rpc") or {}
        if not rpc.get("enabled"):
            return False
        if payload.get("is_cinema") and not rpc.get("show_cinema", True):
            return False
        cid = effective_client_id(cfg)
        if not valid_client_id(cid):
            return False
        activity = build_activity(payload, rpc)
        return self._send_activity_frame(activity, cid)

    def _send_clear_sync(self) -> bool:
        with self._lock:
            connected = self._connected and self._transport is not None
            cid = self._connected_client_id
        if not connected or not cid:
            return False
        return self._send_activity_frame(None, cid)

    def _shutdown_sync(self) -> None:
        self._send_clear_sync()
        self._disconnect_sync()
