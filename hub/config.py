"""Configuração persistida em data/config.json (deep-merge com os padrões)."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

from . import paths

ROOT = paths.bundle_root()
HUB_PORT = 18770
# "dono/repositório" no GitHub p/ checar releases; vazio = verificador desligado (env AIYORI_HUB_REPO sobrescreve)
GITHUB_REPO = os.environ.get("AIYORI_HUB_REPO", "lecheyes/Aiyori-Hub")

DEFAULTS: dict = {
    "host": "127.0.0.1",
    "port": HUB_PORT,
    "llm": {
        "provider": "gemini",
        "keys": {},
        "models": {},
        "local_ai_url": "http://127.0.0.1:11434/v1",
        "local_ai_model": "",
        "local_ai_api_key": "",
    },   # chave e modelo por provedor
    "library": {"paths": [], "default_added": False},   # default_added: data/downloads já foi oferecida
    "anilist": {"username": ""},
    "tmdb": {"api_key": ""},
    # Modo Cinema: aparência, fontes e pastas próprias (nada aqui muda a aba de Animes)
    "cinema": {"playback_mode": "stream",                  # stream | aria2 ("download" = nome antigo)
               "torrserver_url": "http://127.0.0.1:8090",   # só neste computador; vazio = aria2 embutido
               "theme": "crimson", "accent_color": "crimson", "hero_autoplay": True, "cover_accent": False,
               "preferred_quality": "any", "preferred_audio": "any", "auto_addon_subs": True,
               "metadata_lang": "",                         # vazio = idioma da interface
               "auto_next_enabled": False, "auto_next_stream_limit": "1500K",
               "library_folders": [], "downloads_dir": ""},
    "translation": {"source": "auto", "target": "pt-BR", "enabled": True},
    "player": {"student_mode": True, "invert": True, "auto_play": True, "auto_next": False, "prewarm_next": True,
               "skip_mode": "button",                          # off | button | auto (só capítulos OP/ED)
               "speed": 1.0, "visual_profile": "original",     # original | sharp | vivid | soft
               "sub_display": "dual",                          # single | dual
               "sub_off": False,                               # true = legendas desligadas no player
               "audio_pref": "original",                       # original | dub
               "sub_gap": 8,                                   # px entre a legenda de cima e a de baixo (-8–40, passo 2)
               "sub_blur_aux": False,                          # Modo Spoiler: legenda de auxílio borrada
               "video_mode": "auto",                           # auto | direct | hls
               "video_quality": "source",                      # source | 1080p | 720p | 480p
               "hide_episode_spoilers": False,                 # borra miniatura/título/sinopse dos não vistos
               "migrated": False},                             # true após o 1º salvamento: ignora o LS antigo
    "appearance": {"accent": "sapphire", "theme": "aiyori", "dynamic_cover_accent": True},
    "ui_language": "pt-BR",                            # idioma da interface (pt-BR | en | es | ja); legendas/tradução são outra chave
    "onboardingCompleted": False,                      # config.json antigo sem a chave conta como concluído
    "last_seen_version": "",                           # última versão vista no modal "Novidades da versão"
    "downloads": {"dir": "", "pretranslate": True,
                  "auto_next_enabled": False, "auto_next_stream_limit": "1500K",
                  "preferred_resolution": "1080p", "preferred_groups": []},     # dir vazio = 1ª pasta da biblioteca ou data/downloads
    "audio_preference": "any",                         # any | ja | dual | en | pt-br (ranking/busca de releases de anime)
    "video_encoder": "auto",                            # auto (GPU se houver) | cpu
    "mediastream_lan_quality": "720p",                  # source | 1080p | 720p | 480p
    "auto_transcode_after_download": False,
    "media_cache_max_gb": 10,                           # MP4 preparados em cache/play; 0 = ilimitado
    "tts": {"engine": "edge", "voices": {}, "speed": 1.0, "fallback": True, "cache_max_mb": 150},
    "playback_mode": "web",                            # web | external
    "external_player": "mpv",                          # mpv | vlc | mpchc | custom
    "external_player_path": "",
    "external_player_args": "",
    "shortcuts": {},
    # legendas prontas: chaves gratuitas opcionais (nunca saem do servidor) + faixa dupla antes da IA
    "subtitles": {"prefer_embedded": True, "opensubtitles_key": "", "subdl_key": "", "jimaku_key": ""},
    # Modo Celular (opt-in): escuta em 0.0.0.0 após reiniciar; token/PIN ficam em data/lan_pairing.json
    "lan_enabled": False,
    "lan_https_url": "",                               # opcional: https://pc.tailnet.ts.net (Tailscale Serve) p/ o PWA offline
    # Discord Rich Presence (Local IPC, opt-in)
    "discord_rpc": {
        "enabled": False,
        "client_id": "",
        "show_poster": True,
        "show_timestamps": True,
        "show_cinema": True,
        "hide_when_paused": False,
    },
}

LEGACY_KEYS = ("aiyori", "engine")                  # ponte Aiyori Desktop (removida na v1.0.0)

_lock = threading.Lock()


def data_dir() -> Path:
    """Pasta de dados do usuário (sobrescrevível por AIYORI_HUB_DATA; %LocalAppData%\\AiyoriHub\\data se congelado)."""
    return paths.user_data_dir()


def cache_dir() -> Path:
    d = data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_downloads_dir() -> Path:
    """Pasta padrão de downloads: em modo congelado usa ~/Downloads/AiyoriHub; em dev/testes usa data/downloads."""
    if paths.is_frozen() and not os.environ.get("AIYORI_HUB_DATA"):
        return Path.home() / "Downloads" / "AiyoriHub"
    return data_dir() / "downloads"


def ensure_default_library() -> list[str]:
    """1ª execução sem pastas: cria data/downloads e a usa como pasta da biblioteca (uma vez só)."""
    cfg = load_config()
    lib = cfg["library"]
    if lib.get("default_added"):
        return lib["paths"]
    patch: dict = {"default_added": True}
    if not lib.get("paths"):
        d = default_downloads_dir()
        d.mkdir(parents=True, exist_ok=True)
        patch["paths"] = [str(d)]
    return save_config({"library": patch})["library"]["paths"]


def _merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _path() -> Path:
    return data_dir() / "config.json"


def _sanitize_groups(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    out, seen = [], set()
    for g in raw:
        if not isinstance(g, str):
            continue
        s = g.strip()
        if s and len(s) <= 40 and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
            if len(out) == 10:
                break
    return out


def load_config() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    if raw.pop("preprepare_next_episode", True) is False:   # opção antiga virou player.prewarm_next
        player = raw.get("player") if isinstance(raw.get("player"), dict) else {}
        raw["player"] = {"prewarm_next": False, **player}
    for legacy in LEGACY_KEYS:                          # config.json antigo: chaves da ponte removida são ignoradas
        raw.pop(legacy, None)
    if _path().exists():                                # mesmo vazio ou corrompido: não é instalação nova
        raw.setdefault("onboardingCompleted", True)
    cfg = _merge(DEFAULTS, raw)
    dl = cfg["downloads"]
    if dl.get("preferred_resolution") not in ("2160p", "1080p", "720p", "480p"):
        dl["preferred_resolution"] = "1080p"
    dl["preferred_groups"] = _sanitize_groups(dl.get("preferred_groups"))
    from . import audio_rank
    cfg["audio_preference"] = audio_rank.normalize_preference(cfg.get("audio_preference"))
    return cfg


def save_config(patch: dict) -> dict:
    """Aplica `patch` (somente chaves conhecidas) e grava de forma atômica."""
    allowed = {k: v for k, v in (patch or {}).items() if k in DEFAULTS}
    with _lock:
        cfg = _merge(load_config(), allowed)
        paths = cfg["library"].get("paths") or []
        cfg["library"]["paths"] = [str(p).strip() for p in paths if str(p).strip()]
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, _path())
    return cfg
