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
GITHUB_REPO = os.environ.get("AIYORI_HUB_REPO", "")

DEFAULTS: dict = {
    "host": "127.0.0.1",
    "port": HUB_PORT,
    "llm": {"provider": "gemini", "keys": {}, "models": {}},   # chave e modelo por provedor
    "library": {"paths": [], "default_added": False},   # default_added: data/downloads já foi oferecida
    "anilist": {"username": ""},
    "translation": {"source": "auto", "target": "pt-BR", "enabled": True},
    "player": {"student_mode": True, "invert": True, "auto_play": True, "auto_next": False,
               "skip_mode": "button",                          # off | button | auto (só capítulos OP/ED)
               "speed": 1.0, "visual_profile": "original",     # original | sharp | vivid | soft
               "sub_display": "dual",                          # single | dual
               "audio_pref": "original",                       # original | dub
               "sub_gap": 8,                                   # px entre a legenda de cima e a de baixo (-8–40, passo 2)
               "sub_blur_aux": False,                          # Modo Spoiler: legenda de auxílio borrada
               "migrated": False},                             # true após o 1º salvamento: ignora o LS antigo
    "appearance": {"accent": "sapphire", "theme": "aiyori", "dynamic_cover_accent": True},
    "ui_language": "pt-BR",                            # idioma da interface (pt-BR | en | es | ja); legendas/tradução são outra chave
    "onboardingCompleted": False,                      # config.json antigo sem a chave conta como concluído
    "downloads": {"dir": "", "pretranslate": True},     # dir vazio = 1ª pasta da biblioteca ou data/downloads
    "video_encoder": "auto",                            # auto (GPU se houver) | cpu
    "auto_transcode_after_download": False,
    "preprepare_next_episode": True,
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


def load_config() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    for legacy in LEGACY_KEYS:                          # config.json antigo: chaves da ponte removida são ignoradas
        raw.pop(legacy, None)
    if _path().exists():                                # mesmo vazio ou corrompido: não é instalação nova
        raw.setdefault("onboardingCompleted", True)
    return _merge(DEFAULTS, raw)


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
