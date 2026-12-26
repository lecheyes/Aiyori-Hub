"""Broker WebSocket em tempo real (`/ws/remote`) para Controle Remoto Mobile (Fase 1 MVP)."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import anyio
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from . import __version__
from . import network as netmod

ALLOWED_ACTIONS = frozenset({
    "play",
    "pause",
    "toggle",
    "seek",
    "seek_relative",
    "set_rate",
    "set_volume",
    "toggle_mute",
    "skip_intro",
    "next_episode",
    "open_episode",
    "retranslate",
    "clear_sub_cache",
    "set_provider",
    "select_track",
    "sync_srs",
    "switch_audio_version",
    "set_target_lang",
})

ALLOWED_EXT_PROVIDERS = frozenset({"gemini", "groq", "openrouter", "xai", "offline"})
ALLOWED_TARGET_LANGS = frozenset({"pt-BR", "en", "es", "ja", "fr", "de", "it", "ko", "zh-CN", "ru"})

# Protocolo do produtor: 1 = extensão sem `hello`; 2 = `hello` com capabilities.
PROTOCOL_VERSION = 2
ALLOWED_EXT_CLIENTS = frozenset({"aiyori-extension"})
ALLOWED_EXT_FEATURES = frozenset({
    "cues_sync", "subtitle_state", "rtc", "cr_catalog", "srs_sync",
    "srs_incremental", "shared_glossary",
})
LEGACY_EXT_FEATURES = ("cues_sync", "subtitle_state", "rtc", "cr_catalog", "srs_sync")
HUB_FEATURES: tuple[str, ...] = ()  # `srs_incremental`/`shared_glossary` entram aqui quando existirem
MAX_CAPABILITY_ITEMS = 64
_EXT_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$")
SEND_TIMEOUT_S = 2.5
_CR_GUID_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")
MAX_EXT_PROVIDERS = 16
MAX_EXT_TRACKS = 32
MAX_EXT_TRACK_ID_LEN = 128
MAX_EXT_ERR_MSG_LEN = 240
_SECRET_SCRUB_RE = re.compile(
    r"(AIza[0-9A-Za-z_-]{10,}|gsk_[0-9A-Za-z_-]{10,}|sk-[0-9A-Za-z_-]{10,}|Bearer\s+[0-9A-Za-z._-]{8,})",
    re.I,
)

ALLOWED_CR_OPS = frozenset({
    "continue_watching",
    "watchlist",
    "search",
    "series_seasons",
    "season_episodes",
    "browse",
    "categories",
    "episode_versions",
})
ALLOWED_CR_BROWSE_SORTS = frozenset({"popular", "new", "simulcast"})
MAX_CR_BROWSE_START = 2000
MAX_CR_BROWSE_N = 24
_CR_CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9 -]{0,31}$")
MAX_CR_REQ_ID_LEN = 64
MAX_CR_PARAMS_BYTES = 4096
MAX_CR_RESPONSE_BYTES = 256 * 1024
MAX_CR_ERROR_LEN = 64
_CR_WATCH_URL_RE = re.compile(
    r"^https://www\.crunchyroll\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?watch/[A-Za-z0-9]{4,32}(?:/[A-Za-z0-9._-]+)?$"
)

ALLOWED_SUB_STATUSES = frozenset({"waiting_track", "translating", "ready"})

LOCAL_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})
MAX_TITLE_LEN = 300
MAX_URL_LEN = 2000
MAX_NOTICE_CODE_LEN = 64
MAX_NOTICE_MSG_LEN = 500
DETACH_TIMEOUT_S = 5.0
MAX_WS_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_CUES = 5000
MAX_EPISODE_ID_LEN = 200
MAX_CUE_TEXT_LEN = 1000
MAX_LANG_LEN = 32
MAX_SDP_LEN = 64 * 1024
MAX_ICE_BYTES = 64 * 1024
MAX_REASON_LEN = 128
ALLOWED_RTC_CONTROL_ACTIONS = frozenset({"set_quality", "set_pc_audio"})
ALLOWED_QUALITIES = frozenset({"1080p", "720p", "480p"})


def _finite_float(val: Any, default: float = 0.0, *, lo: float | None = None, hi: float | None = None) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    if lo is not None and num < lo:
        num = lo
    if hi is not None and num > hi:
        num = hi
    return num


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_str(val: Any, max_len: int) -> str:
    if not isinstance(val, str):
        return ""
    return val[:max_len]


def _normalize_state_sync(msg: dict[str, Any]) -> dict[str, Any]:
    raw_ts = msg.get("timestamp")
    ts = _safe_int(raw_ts, int(time.time() * 1000)) if raw_ts is not None else int(time.time() * 1000)
    raw_url = _safe_str(msg.get("episodeUrl"), MAX_URL_LEN).strip()
    if raw_url:
        scheme = urlsplit(raw_url).scheme.lower()
        if scheme not in ("http", "https"):
            raw_url = ""
    return {
        "type": "state_sync",
        "playing": bool(msg.get("playing")),
        "currentTime": _finite_float(msg.get("currentTime"), 0.0, lo=0.0),
        "duration": _finite_float(msg.get("duration"), 0.0, lo=0.0),
        "playbackRate": _finite_float(msg.get("playbackRate"), 1.0, lo=0.25, hi=4.0),
        "volume": _finite_float(msg.get("volume"), 1.0, lo=0.0, hi=1.0),
        "muted": bool(msg.get("muted")),
        "title": _safe_str(msg.get("title"), MAX_TITLE_LEN),
        "episodeUrl": raw_url,
        "hasSkipButton": bool(msg.get("hasSkipButton")),
        "hasNextEpisode": bool(msg.get("hasNextEpisode")),
        "lastCommandSeq": _safe_int(msg.get("lastCommandSeq"), 0),
        "timestamp": ts,
    }


def _normalize_notice(msg: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "notice",
        "code": _safe_str(msg.get("code"), MAX_NOTICE_CODE_LEN),
        "message": _safe_str(msg.get("message"), MAX_NOTICE_MSG_LEN),
    }


def _is_valid_cr_watch_url(raw: Any) -> bool:
    if not isinstance(raw, str):
        return False
    trimmed = raw.strip()
    return bool(trimmed and len(trimmed) <= 300 and _CR_WATCH_URL_RE.match(trimmed))


def _normalize_command(msg: dict[str, Any]) -> dict[str, Any] | None:
    action = msg.get("action")
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        return None
    raw_seq = msg.get("seq")
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int):
        return None
    value = msg.get("value")
    if action == "open_episode":
        if not isinstance(value, dict):
            return None
        raw_url = value.get("url")
        if not _is_valid_cr_watch_url(raw_url):
            return None
        value = {"url": raw_url.strip()}
    elif action == "set_provider":
        if not isinstance(value, dict):
            return None
        prov = value.get("provider")
        if not isinstance(prov, str) or prov not in ALLOWED_EXT_PROVIDERS:
            return None
        value = {"provider": prov}
    elif action == "select_track":
        if not isinstance(value, dict):
            return None
        tid = value.get("trackId")
        if not isinstance(tid, str):
            return None
        tid = tid.strip()
        if not (1 <= len(tid) <= MAX_EXT_TRACK_ID_LEN):
            return None
        value = {"trackId": tid}
    elif action == "switch_audio_version":
        if not isinstance(value, dict):
            return None
        raw_url = value.get("url")
        if not _is_valid_cr_watch_url(raw_url):
            return None
        clean_val: dict[str, Any] = {"url": raw_url.strip()}
        raw_guid = value.get("guid")
        if isinstance(raw_guid, str) and raw_guid.strip():
            g = raw_guid.strip()
            if not _CR_GUID_RE.match(g):
                return None
            clean_val["guid"] = g
        raw_loc = value.get("audioLocale")
        if isinstance(raw_loc, str) and raw_loc.strip():
            clean_val["audioLocale"] = raw_loc.strip()[:MAX_LANG_LEN]
        value = clean_val
    elif action == "set_target_lang":
        if not isinstance(value, dict):
            return None
        lang = value.get("targetLang")
        if not isinstance(lang, str) or lang not in ALLOWED_TARGET_LANGS:
            return None
        value = {"targetLang": lang}
    elif action in ("retranslate", "clear_sub_cache", "sync_srs"):
        value = None
    return {
        "type": "command",
        "seq": raw_seq,
        "action": action,
        "value": value,
    }


def _normalize_cue(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    raw_id = item.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 0:
        return None
    start = _finite_float(item.get("start"), 0.0, lo=0.0)
    end = _finite_float(item.get("end"), start, lo=start)
    return {
        "id": raw_id,
        "start": start,
        "end": end,
        "orig": _safe_str(item.get("orig"), MAX_CUE_TEXT_LEN),
        "tr": _safe_str(item.get("tr"), MAX_CUE_TEXT_LEN),
    }


def _normalize_cues_sync(msg: dict[str, Any]) -> dict[str, Any] | None:
    mode = msg.get("mode")
    if mode not in ("full", "patch"):
        return None
    episode_id = _safe_str(msg.get("episodeId"), MAX_EPISODE_ID_LEN).strip()
    if not episode_id:
        return None
    raw_cues = msg.get("cues")
    if not isinstance(raw_cues, list):
        return None
    dedup: dict[int, dict[str, Any]] = {}
    for item in raw_cues:
        cue = _normalize_cue(item)
        if cue is not None:
            dedup[cue["id"]] = cue
    cues_sorted = sorted(dedup.values(), key=lambda c: (c["start"], c["id"]))[:MAX_CUES]
    out: dict[str, Any] = {
        "type": "cues_sync",
        "episodeId": episode_id,
        "mode": mode,
        "version": _safe_int(msg.get("version"), 0),
        "cues": cues_sorted,
    }
    if msg.get("forceClear"):
        out["forceClear"] = True
    return out


def _normalize_subtitle_state(msg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "subtitle_state",
        "episodeId": _safe_str(msg.get("episodeId"), MAX_EPISODE_ID_LEN).strip(),
        "active": bool(msg.get("active")),
        "studentMode": bool(msg.get("studentMode")),
        "swapEmphasis": bool(msg.get("swapEmphasis")),
        "srcLang": _safe_str(msg.get("srcLang"), MAX_LANG_LEN).strip(),
        "targetLang": _safe_str(msg.get("targetLang"), MAX_LANG_LEN).strip(),
        "offset": _finite_float(msg.get("offset"), 0.0, lo=-30.0, hi=30.0),
    }
    raw_status = msg.get("status")
    if isinstance(raw_status, str) and raw_status in ALLOWED_SUB_STATUSES:
        out["status"] = raw_status
    if "translatedCount" in msg:
        out["translatedCount"] = max(0, _safe_int(msg.get("translatedCount"), 0))
    if "totalCount" in msg:
        out["totalCount"] = max(0, _safe_int(msg.get("totalCount"), 0))
    return out


def _default_rtc_state(reason: str = "") -> dict[str, Any]:
    return {
        "type": "rtc_state",
        "streaming": False,
        "width": 0,
        "height": 0,
        "fps": 0,
        "pcAudioMuted": False,
        "reason": _safe_str(reason, MAX_REASON_LEN),
    }


def _normalize_rtc_state(msg: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "rtc_state",
        "streaming": bool(msg.get("streaming")),
        "width": max(0, min(7680, _safe_int(msg.get("width"), 0))),
        "height": max(0, min(4320, _safe_int(msg.get("height"), 0))),
        "fps": max(0, min(120, _safe_int(msg.get("fps"), 0))),
        "pcAudioMuted": bool(msg.get("pcAudioMuted")),
        "reason": _safe_str(msg.get("reason"), MAX_REASON_LEN),
    }


def _stream_meta(rtc_state: dict[str, Any]) -> dict[str, Any]:
    return {
        "width": int(rtc_state.get("width") or 0),
        "height": int(rtc_state.get("height") or 0),
        "fps": int(rtc_state.get("fps") or 0),
        "pcAudioMuted": bool(rtc_state.get("pcAudioMuted")),
        "reason": str(rtc_state.get("reason") or ""),
    }


def _valid_sdp(val: Any) -> str | None:
    if not isinstance(val, str) or not val or len(val) > MAX_SDP_LEN:
        return None
    if len(val.encode("utf-8")) > MAX_SDP_LEN:
        return None
    return val


def _valid_ice_candidate(val: Any) -> tuple[bool, dict[str, Any] | None]:
    if val is None:
        return True, None
    if not isinstance(val, dict):
        return False, None
    try:
        encoded = json.dumps(val, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return False, None
    if len(encoded) > MAX_ICE_BYTES:
        return False, None
    return True, val


def _normalize_rtc_control(msg: dict[str, Any]) -> dict[str, Any] | None:
    action = msg.get("action")
    if not isinstance(action, str) or action not in ALLOWED_RTC_CONTROL_ACTIONS:
        return None
    value = msg.get("value")
    if action == "set_quality":
        if not isinstance(value, str) or value not in ALLOWED_QUALITIES:
            return None
        return {"type": "rtc_control", "action": action, "value": value}
    if action == "set_pc_audio":
        if not isinstance(value, bool):
            return None
        return {"type": "rtc_control", "action": action, "value": value}
    return None


def _strict_int(value: Any, lo: int, hi: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if lo <= value <= hi else None


def _sanitize_cr_params(op: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """Reconstrói params dos ops de catálogo navegável a partir de chaves permitidas."""
    if op == "categories":
        return {}
    if op == "episode_versions":
        ep_id = params.get("episodeId")
        if not isinstance(ep_id, str) or not _CR_GUID_RE.match(ep_id.strip()):
            return None
        clean_ep: dict[str, Any] = {"episodeId": ep_id.strip()}
        raw_loc = params.get("locale")
        if isinstance(raw_loc, str) and raw_loc.strip():
            clean_ep["locale"] = raw_loc.strip()[:MAX_LANG_LEN]
        return clean_ep
    if op != "browse":
        return params
    allowed_keys = {"sort", "category", "start", "n"}
    if set(params) - allowed_keys:
        return None
    sort = params.get("sort", "popular")
    if not isinstance(sort, str) or sort not in ALLOWED_CR_BROWSE_SORTS:
        return None
    start = _strict_int(params.get("start", 0), 0, MAX_CR_BROWSE_START)
    n = _strict_int(params.get("n", MAX_CR_BROWSE_N), 1, MAX_CR_BROWSE_N)
    if start is None or n is None:
        return None
    clean: dict[str, Any] = {"sort": sort, "start": start, "n": n}
    category = params.get("category", "")
    if category not in ("", None):
        if not isinstance(category, str) or not _CR_CATEGORY_RE.match(category):
            return None
        clean["category"] = category
    return clean


def _normalize_cr_request(msg: dict[str, Any], cid: str) -> dict[str, Any] | None:
    if not cid:
        return None
    req_id = msg.get("reqId")
    if not isinstance(req_id, str) or not (1 <= len(req_id) <= MAX_CR_REQ_ID_LEN):
        return None
    op = msg.get("op")
    if not isinstance(op, str) or op not in ALLOWED_CR_OPS:
        return None
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return None
    try:
        encoded = json.dumps(params, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return None
    if len(encoded) > MAX_CR_PARAMS_BYTES:
        return None
    params = _sanitize_cr_params(op, params)
    if params is None:
        return None
    return {
        "type": "cr_request",
        "controllerId": cid,
        "reqId": req_id,
        "op": op,
        "params": params,
    }


def _normalize_cr_response(msg: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    target_id = msg.get("controllerId")
    req_id = msg.get("reqId")
    if not isinstance(target_id, str) or not (1 <= len(target_id) <= MAX_CR_REQ_ID_LEN):
        return None
    if not isinstance(req_id, str) or not (1 <= len(req_id) <= MAX_CR_REQ_ID_LEN):
        return None
    raw_data = msg.get("data")
    data = raw_data if isinstance(raw_data, dict) else {}
    ok = bool(msg.get("ok"))
    err = _safe_str(msg.get("error"), MAX_CR_ERROR_LEN)
    payload = {
        "type": "cr_response",
        "controllerId": target_id,
        "reqId": req_id,
        "ok": ok,
        "data": data,
        "error": err,
    }
    try:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return target_id, {
            "type": "cr_response",
            "controllerId": target_id,
            "reqId": req_id,
            "ok": False,
            "data": {},
            "error": "invalid_payload",
        }
    if len(encoded) > MAX_CR_RESPONSE_BYTES:
        return target_id, {
            "type": "cr_response",
            "controllerId": target_id,
            "reqId": req_id,
            "ok": False,
            "data": {},
            "error": "payload_too_large",
        }
    return target_id, payload


def _normalize_ext_error(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    code = _safe_str(raw.get("code"), 64).strip() or "unknown"
    msg = _SECRET_SCRUB_RE.sub("[redacted]", _safe_str(raw.get("message"), MAX_EXT_ERR_MSG_LEN)).strip()
    raw_at = raw.get("at")
    at = _safe_int(raw_at, int(time.time() * 1000)) if raw_at is not None else int(time.time() * 1000)
    return {"code": code, "message": msg, "at": max(0, at)}


def _normalize_ext_state(msg: dict[str, Any]) -> dict[str, Any]:
    raw_provider = msg.get("provider")
    provider = raw_provider if isinstance(raw_provider, str) and raw_provider in ALLOWED_EXT_PROVIDERS else "offline"

    providers: list[dict[str, Any]] = []
    raw_providers = msg.get("providers")
    if isinstance(raw_providers, list):
        for item in raw_providers:
            if len(providers) >= MAX_EXT_PROVIDERS:
                break
            if not isinstance(item, dict):
                continue
            pid = item.get("id")
            if not isinstance(pid, str) or pid not in ALLOWED_EXT_PROVIDERS:
                continue
            providers.append({
                "id": pid,
                "label": _safe_str(item.get("label"), 80).strip() or pid,
                "configured": bool(item.get("configured")),
                "model": _safe_str(item.get("model"), 120).strip(),
            })

    tracks: list[dict[str, Any]] = []
    raw_tracks = msg.get("tracks")
    if isinstance(raw_tracks, list):
        for item in raw_tracks:
            if len(tracks) >= MAX_EXT_TRACKS:
                break
            if not isinstance(item, dict):
                continue
            tid = _safe_str(item.get("id"), MAX_EXT_TRACK_ID_LEN).strip()
            if not tid:
                continue
            tracks.append({
                "id": tid,
                "lang": _safe_str(item.get("lang"), MAX_LANG_LEN).strip(),
                "kind": _safe_str(item.get("kind"), 32).strip() or "subtitles",
                "label": _safe_str(item.get("label"), 120).strip() or tid,
                "active": bool(item.get("active")),
            })

    raw_srs = msg.get("srsSync")
    srs_sync = {"lastSyncAt": 0, "total": 0, "status": "idle"}
    if isinstance(raw_srs, dict):
        st = raw_srs.get("status")
        srs_sync = {
            "lastSyncAt": max(0, _safe_int(raw_srs.get("lastSyncAt"), 0)),
            "total": max(0, _safe_int(raw_srs.get("total"), 0)),
            "status": st if isinstance(st, str) and st in ("idle", "syncing", "ok", "error") else "idle",
        }

    raw_target_lang = msg.get("targetLang")
    target_lang = raw_target_lang if isinstance(raw_target_lang, str) and raw_target_lang in ALLOWED_TARGET_LANGS else "pt-BR"

    return {
        "type": "ext_state",
        "provider": provider,
        "providers": providers,
        "targetLang": target_lang,
        "tracks": tracks,
        "cacheHit": bool(msg.get("cacheHit")),
        "keepalive": bool(msg.get("keepalive")),
        "lastError": _normalize_ext_error(msg.get("lastError")),
        "srsSync": srs_sync,
    }


def _capability_list(raw: Any, allowed: frozenset[str], default: Any) -> list[str]:
    """Interseção com a allowlist; ausente ou malformada cai no padrão do protocolo 1."""
    if not isinstance(raw, list):
        return sorted(default)
    return sorted({item for item in raw[:MAX_CAPABILITY_ITEMS] if isinstance(item, str) and item in allowed})


def _producer_info(hello: dict[str, Any] | None = None) -> dict[str, Any]:
    msg = hello or {}
    raw_caps = msg.get("capabilities")
    caps = raw_caps if isinstance(raw_caps, dict) else {}
    client = msg.get("client")
    version = msg.get("version")
    return {
        "protocol": PROTOCOL_VERSION if hello else 1,
        "client": client if isinstance(client, str) and client in ALLOWED_EXT_CLIENTS else "",
        "version": version if isinstance(version, str) and _EXT_VERSION_RE.match(version) else "",
        "capabilities": {
            "actions": _capability_list(caps.get("actions"), ALLOWED_ACTIONS, ALLOWED_ACTIONS),
            "providers": _capability_list(caps.get("providers"), ALLOWED_EXT_PROVIDERS, ALLOWED_EXT_PROVIDERS),
            "target_langs": _capability_list(caps.get("target_langs"), ALLOWED_TARGET_LANGS, ALLOWED_TARGET_LANGS),
            "features": _capability_list(caps.get("features"), ALLOWED_EXT_FEATURES, LEGACY_EXT_FEATURES),
        },
        "has_key": None,
    }


def _active_has_key(ext_state: dict[str, Any]) -> bool:
    """Só um booleano: o provedor ativo está pronto (offline não precisa de chave)."""
    active = ext_state.get("provider")
    if active == "offline":
        return True
    return any(p["id"] == active and p["configured"] for p in ext_state.get("providers") or [])


async def _close_quietly(ws: WebSocket) -> None:
    try:
        await asyncio.wait_for(ws.close(code=1011), SEND_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        pass


def _extract_hostname(netloc: str) -> str:
    h = (netloc or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else ""
    return h.split(":", 1)[0]


def _allowed_producer_origin(origin: str) -> bool:
    if not origin:
        return True
    parsed = urlsplit(origin.strip())
    scheme = parsed.scheme.lower()
    if scheme == "chrome-extension":
        return bool(parsed.netloc)
    if scheme in ("http", "https"):
        return _extract_hostname(parsed.netloc) in LOCAL_ORIGIN_HOSTS
    return False


def _allowed_controller_origin(origin: str, allowed_host: Callable[[str], bool]) -> bool:
    if not origin:
        return True
    parsed = urlsplit(origin.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    return bool(parsed.netloc) and bool(allowed_host(parsed.netloc))


async def _finish_detach(detach: Callable[[WebSocket], Any], ws: WebSocket) -> None:
    """Conclui a desconexão mesmo com o handler cancelado: sem o shield, o cancelamento
    interrompe o aviso ao outro lado (`rtc_leave`/`producer_disconnected`), que esperaria para sempre."""
    with anyio.move_on_after(DETACH_TIMEOUT_S, shield=True):
        await detach(ws)


class RemoteBroker:
    """Coordena 1 produtor local (extensão) e N controladores autenticados em memória."""

    def __init__(self) -> None:
        self._producer: WebSocket | None = None
        self._producer_info: dict[str, Any] = _producer_info()
        self._controllers_by_id: dict[str, WebSocket] = {}
        self._controller_ids: dict[WebSocket, str] = {}
        self._last_state: dict[str, Any] | None = None
        self._subtitle_state: dict[str, Any] | None = None
        self._ext_state: dict[str, Any] | None = None
        self._rtc_state: dict[str, Any] = _default_rtc_state()
        self._cues_episode_id: str = ""
        self._cues_version: int = 0
        self._cues_by_id: dict[int, dict[str, Any]] = {}
        self._cues_sorted: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        self._closed = False
        # Dispatch extensível (Fase 2: legendas; Fase 4: sinalização WebRTC)
        self._producer_handlers: dict[str, Callable[[WebSocket, dict[str, Any]], Any]] = {
            "ping": self._handle_ping,
            "hello": self._handle_hello,
            "state_sync": self._handle_state_sync,
            "notice": self._handle_notice,
            "cues_sync": self._handle_cues_sync,
            "subtitle_state": self._handle_subtitle_state,
            "rtc_state": self._handle_rtc_state,
            "rtc_offer": self._handle_rtc_offer,
            "rtc_ice": self._handle_producer_rtc_ice,
            "cr_response": self._handle_cr_response,
            "ext_state": self._handle_ext_state,
        }
        self._controller_handlers: dict[str, Callable[[WebSocket, dict[str, Any]], Any]] = {
            "ping": self._handle_ping,
            "command": self._handle_command,
            "rtc_join": self._handle_rtc_join,
            "rtc_leave": self._handle_rtc_leave,
            "rtc_answer": self._handle_rtc_answer,
            "rtc_ice": self._handle_controller_rtc_ice,
            "rtc_control": self._handle_rtc_control,
            "cr_request": self._handle_cr_request,
        }

    def stats(self) -> dict[str, Any]:
        return {
            "producer": self._producer is not None,
            "controllers": len(self._controllers_by_id),
            "has_state": self._last_state is not None,
        }

    def subtitle_stats(self) -> dict[str, Any]:
        return {
            "episode_id": self._cues_episode_id,
            "version": self._cues_version,
            "cues": len(self._cues_sorted),
            "has_subtitle_state": self._subtitle_state is not None,
        }

    def status_payload(self) -> dict[str, Any]:
        has_producer = self._producer is not None
        last = self._last_state if has_producer else None
        return {
            "producer_connected": has_producer,
            "controllers": len(self._controllers_by_id),
            "title": str((last or {}).get("title") or ""),
            "playing": bool((last or {}).get("playing")) if has_producer else False,
            "cues_count": len(self._cues_sorted),
            "streaming": bool(self._rtc_state.get("streaming")) if has_producer else False,
        }

    def _clear_subtitle_cache(self) -> None:
        self._subtitle_state = None
        self._cues_episode_id = ""
        self._cues_version = 0
        self._cues_by_id.clear()
        self._cues_sorted.clear()

    async def attach_producer(self, ws: WebSocket) -> bool:
        old: WebSocket | None = None
        async with self._lock:
            if self._closed:
                return False
            if self._producer is not None and self._producer is not ws:
                old = self._producer
            if self._producer is not ws:
                self._producer_info = _producer_info()
            self._producer = ws
        if old is not None:
            try:
                await old.close(code=1000, reason="replaced")
            except Exception:  # noqa: BLE001
                pass
        return True

    async def detach_producer(self, ws: WebSocket) -> None:
        notify = False
        rtc_down: dict[str, Any] | None = None
        async with self._lock:
            if self._producer is ws:
                self._producer = None
                self._producer_info = _producer_info()
                self._last_state = None
                self._ext_state = None
                self._clear_subtitle_cache()
                if self._rtc_state.get("streaming"):
                    rtc_down = _default_rtc_state("producer_disconnected")
                self._rtc_state = _default_rtc_state("producer_disconnected")
                notify = not self._closed
        if notify:
            if rtc_down is not None:
                await self.broadcast_controllers(rtc_down)
            await self.broadcast_controllers({
                "type": "notice",
                "code": "producer_disconnected",
                "message": "",
            })

    async def attach_controller(self, ws: WebSocket) -> bool:
        async with self._lock:
            if self._closed:
                return False
            cid = uuid.uuid4().hex[:12]
            while cid in self._controllers_by_id:
                cid = uuid.uuid4().hex[:12]
            self._controllers_by_id[cid] = ws
            self._controller_ids[ws] = cid
            has_producer = self._producer is not None
            producer_info = dict(self._producer_info) if has_producer else None
            rtc_snap = dict(self._rtc_state) if has_producer else _default_rtc_state()
            state = dict(self._last_state) if self._last_state is not None else None
            sub_state = dict(self._subtitle_state) if self._subtitle_state is not None else None
            ext_state = dict(self._ext_state) if self._ext_state is not None else None
            cues_snapshot: dict[str, Any] | None = None
            if self._cues_episode_id and self._cues_sorted:
                cues_snapshot = {
                    "type": "cues_sync",
                    "episodeId": self._cues_episode_id,
                    "mode": "full",
                    "version": self._cues_version,
                    "cues": [dict(c) for c in self._cues_sorted],
                }
        try:
            await ws.send_json({
                "type": "welcome",
                "controllerId": cid,
                "producerConnected": has_producer,
                "streaming": bool(rtc_snap.get("streaming")),
                "streamMeta": _stream_meta(rtc_snap),
                "producer": producer_info,
            })
            sent_any = False
            if state is not None:
                await ws.send_json(state)
                sent_any = True
            if sub_state is not None:
                await ws.send_json(sub_state)
                sent_any = True
            if cues_snapshot is not None:
                await ws.send_json(cues_snapshot)
                sent_any = True
            if ext_state is not None:
                await ws.send_json(ext_state)
                sent_any = True
            if not sent_any and not has_producer:
                await ws.send_json({
                    "type": "notice",
                    "code": "producer_offline",
                    "message": "",
                })
        except Exception:  # noqa: BLE001
            await self.detach_controller(ws)
            return False
        return True

    async def detach_controller(self, ws: WebSocket) -> None:
        cid: str | None = None
        notify_producer = False
        async with self._lock:
            cid = self._controller_ids.pop(ws, None)
            if cid is not None and self._controllers_by_id.get(cid) is ws:
                self._controllers_by_id.pop(cid, None)
            notify_producer = bool(cid) and self._producer is not None and not self._closed
        if notify_producer and cid:
            await self.send_to_producer({"type": "rtc_leave", "controllerId": cid})

    async def _send_or_drop(self, ws: WebSocket, payload: dict[str, Any]) -> bool:
        """Envio com prazo: quem travar ou falhar é desconectado (um envio cancelado não é retomável)."""
        try:
            await asyncio.wait_for(ws.send_json(payload), SEND_TIMEOUT_S)
            return True
        except Exception:  # noqa: BLE001
            await self.detach_controller(ws)
            await _close_quietly(ws)
            return False

    async def broadcast_controllers(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._controllers_by_id.values())
        await asyncio.gather(*(self._send_or_drop(ctl, payload) for ctl in targets))

    async def send_to_controller(self, controller_id: str, payload: dict[str, Any]) -> bool:
        async with self._lock:
            ctl = self._controllers_by_id.get(controller_id)
        if ctl is None:
            return False
        return await self._send_or_drop(ctl, payload)

    async def send_to_producer(self, payload: dict[str, Any]) -> bool:
        async with self._lock:
            prod = self._producer
        if prod is None:
            return False
        try:
            await prod.send_json(payload)
            return True
        except Exception:  # noqa: BLE001
            await self.detach_producer(prod)
            return False

    async def _handle_ping(self, ws: WebSocket, _msg: dict[str, Any]) -> None:
        try:
            await ws.send_json({"type": "pong", "ts": int(time.time() * 1000)})
        except Exception:  # noqa: BLE001
            pass

    async def _handle_state_sync(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        normalized = _normalize_state_sync(msg)
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            self._last_state = normalized
        await self.broadcast_controllers(normalized)

    async def _handle_notice(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
        await self.broadcast_controllers(_normalize_notice(msg))

    async def _handle_subtitle_state(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        normalized = _normalize_subtitle_state(msg)
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            self._subtitle_state = normalized
        await self.broadcast_controllers(normalized)

    async def _handle_cues_sync(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        normalized = _normalize_cues_sync(msg)
        if normalized is None:
            return
        ep_id = normalized["episodeId"]
        mode = normalized["mode"]
        version = normalized["version"]
        incoming = normalized["cues"]
        broadcast_payload: dict[str, Any] | None = None

        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            if mode == "full":
                force_clear = bool(normalized.get("forceClear"))
                if (
                    not incoming
                    and not force_clear
                    and self._cues_episode_id == ep_id
                    and self._cues_sorted
                ):
                    return
                if self._cues_episode_id and self._cues_episode_id != ep_id:
                    if self._subtitle_state and self._subtitle_state.get("episodeId") != ep_id:
                        self._subtitle_state = None
                self._cues_episode_id = ep_id
                self._cues_version = version
                self._cues_by_id = {c["id"]: c for c in incoming}
                self._cues_sorted = list(incoming)
                broadcast_payload = {
                    "type": "cues_sync",
                    "episodeId": ep_id,
                    "mode": "full",
                    "version": version,
                    "cues": [dict(c) for c in self._cues_sorted],
                }
                if force_clear:
                    broadcast_payload["forceClear"] = True
            else:
                if self._cues_episode_id and self._cues_episode_id != ep_id:
                    return
                if not self._cues_episode_id:
                    self._cues_episode_id = ep_id
                for cue in incoming:
                    self._cues_by_id[cue["id"]] = cue
                merged = sorted(self._cues_by_id.values(), key=lambda c: (c["start"], c["id"]))
                if len(merged) > MAX_CUES:
                    merged = merged[:MAX_CUES]
                kept_ids = {c["id"] for c in merged}
                self._cues_by_id = {c["id"]: c for c in merged}
                self._cues_sorted = merged
                self._cues_version = max(self._cues_version, version)
                accepted = [dict(c) for c in incoming if c["id"] in kept_ids]
                broadcast_payload = {
                    "type": "cues_sync",
                    "episodeId": ep_id,
                    "mode": "patch",
                    "version": self._cues_version,
                    "cues": accepted,
                }

        if broadcast_payload is not None:
            await self.broadcast_controllers(broadcast_payload)

    async def _reply_invalid(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        """Avisa quem enviou em vez de descartar em silêncio; devolve o `seq` quando houver."""
        reply: dict[str, Any] = {"type": "notice", "code": "invalid_command", "message": ""}
        seq = msg.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            reply["seq"] = seq
        try:
            await ws.send_json(reply)
        except Exception:  # noqa: BLE001
            pass

    async def _handle_command(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        cmd = _normalize_command(msg)
        if cmd is None:
            await self._reply_invalid(ws, msg)
            return
        async with self._lock:
            cid = self._controller_ids.get(ws)
        if cid:
            cmd["controllerId"] = cid
        sent = await self.send_to_producer(cmd)
        if not sent:
            try:
                await ws.send_json({
                    "type": "notice",
                    "code": "producer_offline",
                    "message": "",
                })
            except Exception:  # noqa: BLE001
                pass

    async def _handle_rtc_state(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        normalized = _normalize_rtc_state(msg)
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            self._rtc_state = normalized
        await self.broadcast_controllers(normalized)

    async def _handle_rtc_offer(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
        target_id = msg.get("controllerId")
        sdp = _valid_sdp(msg.get("sdp"))
        if not isinstance(target_id, str) or not target_id or sdp is None:
            return
        await self.send_to_controller(target_id, {
            "type": "rtc_offer",
            "controllerId": target_id,
            "sdp": sdp,
        })

    async def _handle_producer_rtc_ice(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
        target_id = msg.get("controllerId")
        ok, candidate = _valid_ice_candidate(msg.get("candidate"))
        if not isinstance(target_id, str) or not target_id or not ok:
            return
        await self.send_to_controller(target_id, {
            "type": "rtc_ice",
            "controllerId": target_id,
            "candidate": candidate,
        })

    async def _handle_rtc_join(self, ws: WebSocket, _msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        if not cid:
            return
        await self.send_to_producer({"type": "rtc_join", "controllerId": cid})

    async def _handle_rtc_leave(self, ws: WebSocket, _msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        if not cid:
            return
        await self.send_to_producer({"type": "rtc_leave", "controllerId": cid})

    async def _handle_rtc_answer(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        sdp = _valid_sdp(msg.get("sdp"))
        if not cid or sdp is None:
            return
        await self.send_to_producer({
            "type": "rtc_answer",
            "controllerId": cid,
            "sdp": sdp,
        })

    async def _handle_controller_rtc_ice(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        ok, candidate = _valid_ice_candidate(msg.get("candidate"))
        if not cid or not ok:
            return
        await self.send_to_producer({
            "type": "rtc_ice",
            "controllerId": cid,
            "candidate": candidate,
        })

    async def _handle_rtc_control(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        ctrl = _normalize_rtc_control(msg)
        if not cid or ctrl is None:
            return
        ctrl["controllerId"] = cid
        await self.send_to_producer(ctrl)

    async def _handle_cr_request(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            cid = self._controller_ids.get(ws)
        if not cid:
            return
        req = _normalize_cr_request(msg, cid)
        if req is None:
            req_id = msg.get("reqId")
            if isinstance(req_id, str) and 1 <= len(req_id) <= MAX_CR_REQ_ID_LEN:
                try:
                    await ws.send_json({"type": "cr_response", "controllerId": cid, "reqId": req_id,
                                        "ok": False, "data": {}, "error": "invalid_request"})
                except Exception:  # noqa: BLE001
                    pass
            else:
                await self._reply_invalid(ws, msg)
            return
        sent = await self.send_to_producer(req)
        if not sent:
            try:
                await ws.send_json({
                    "type": "cr_response",
                    "controllerId": cid,
                    "reqId": req["reqId"],
                    "ok": False,
                    "data": {},
                    "error": "producer_offline",
                })
            except Exception:  # noqa: BLE001
                pass

    async def _handle_cr_response(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
        normalized = _normalize_cr_response(msg)
        if normalized is None:
            return
        target_id, payload = normalized
        await self.send_to_controller(target_id, payload)

    async def _handle_ext_state(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        normalized = _normalize_ext_state(msg)
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            self._ext_state = normalized
            has_key = _active_has_key(normalized)
            key_changed = self._producer_info["has_key"] is not has_key
            if key_changed:
                self._producer_info = {**self._producer_info, "has_key": has_key}
            info = dict(self._producer_info)
        await self.broadcast_controllers(normalized)
        if key_changed:
            await self.broadcast_controllers({"type": "producer_capabilities", **info})

    async def _handle_hello(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        proto = msg.get("protocol")
        if isinstance(proto, bool) or not isinstance(proto, int) or proto < PROTOCOL_VERSION:
            return
        info = _producer_info(msg)
        async with self._lock:
            if self._producer is not ws or self._closed:
                return
            info["has_key"] = self._producer_info["has_key"]
            self._producer_info = info
        try:
            await asyncio.wait_for(ws.send_json({
                "type": "hello_ack",
                "protocol": PROTOCOL_VERSION,
                "hub_version": __version__,
                "features": list(HUB_FEATURES),
            }), SEND_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            return
        await self.broadcast_controllers({"type": "producer_capabilities", **info})

    async def handle_producer_message(self, ws: WebSocket, data: dict[str, Any]) -> None:
        handler = self._producer_handlers.get(str(data.get("type") or ""))
        if handler is not None:
            await handler(ws, data)

    async def handle_controller_message(self, ws: WebSocket, data: dict[str, Any]) -> None:
        handler = self._controller_handlers.get(str(data.get("type") or ""))
        if handler is not None:
            await handler(ws, data)

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            prod = self._producer
            ctls = list(self._controllers_by_id.values())
            was_streaming = bool(self._rtc_state.get("streaming"))
            self._producer = None
            self._producer_info = _producer_info()
            self._controllers_by_id.clear()
            self._controller_ids.clear()
            self._last_state = None
            self._ext_state = None
            self._rtc_state = _default_rtc_state("server_shutdown")
            self._clear_subtitle_cache()
        if was_streaming and ctls:
            down_msg = _default_rtc_state("server_shutdown")
            for ctl in ctls:
                try:
                    await ctl.send_json(down_msg)
                except Exception:  # noqa: BLE001
                    pass
        for sock in ([prod] if prod is not None else []) + ctls:
            try:
                await sock.close(code=1001)
            except Exception:  # noqa: BLE001
                pass


def register(
    app: FastAPI,
    *,
    pairing: netmod.Pairing,
    allowed_host: Callable[[str], bool],
    is_proxied: Callable[[Any, dict[str, Any]], bool],
    https_host: Callable[[dict[str, Any]], str],
    load_config: Callable[[], dict[str, Any]],
) -> RemoteBroker:
    broker = RemoteBroker()

    @app.get("/api/remote/status")
    async def remote_status() -> dict[str, Any]:
        return broker.status_payload()

    @app.websocket("/ws/remote")
    async def remote_ws(ws: WebSocket) -> None:
        role = (ws.query_params.get("role") or "").strip().lower()
        if role not in ("producer", "controller"):
            await ws.close(code=1008)
            return

        if not allowed_host(ws.headers.get("host", "")):
            await ws.close(code=1008)
            return

        client_host = ws.client.host if ws.client else ""
        cfg = load_config()
        via_proxy = netmod.is_local_client(client_host) and bool(is_proxied(ws, cfg))
        is_loopback = netmod.is_local_client(client_host) and not via_proxy
        origin = ws.headers.get("origin", "")

        if role == "producer":
            if not is_loopback or not _allowed_producer_origin(origin):
                await ws.close(code=1008)
                return
        else:
            if not _allowed_controller_origin(origin, allowed_host):
                await ws.close(code=1008)
                return
            if not is_loopback:
                if not (cfg.get("lan_enabled") or (via_proxy and https_host(cfg))):
                    await ws.close(code=1008)
                    return
                if not pairing.valid_session(ws.cookies.get(netmod.COOKIE)):
                    await ws.close(code=1008)
                    return

        await ws.accept()
        if role == "producer":
            try:
                if not await broker.attach_producer(ws):
                    try:
                        await ws.close(code=1001)
                    except Exception:  # noqa: BLE001
                        pass
                    return
                while True:
                    raw = await ws.receive_text()
                    if len(raw) > MAX_WS_PAYLOAD_BYTES or len(raw.encode("utf-8")) > MAX_WS_PAYLOAD_BYTES:
                        continue
                    try:
                        data = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    await broker.handle_producer_message(ws, data)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                await _finish_detach(broker.detach_producer, ws)
        else:
            try:
                if not await broker.attach_controller(ws):
                    try:
                        await ws.close(code=1001)
                    except Exception:  # noqa: BLE001
                        pass
                    return
                while True:
                    raw = await ws.receive_text()
                    if len(raw) > MAX_WS_PAYLOAD_BYTES or len(raw.encode("utf-8")) > MAX_WS_PAYLOAD_BYTES:
                        continue
                    try:
                        data = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    await broker.handle_controller_message(ws, data)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                await _finish_detach(broker.detach_controller, ws)

    return broker
