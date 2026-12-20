"""Preferências do Modo Cinema: validação, pastas próprias, ordem das fontes e rotas de manutenção."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx
from .httpclient import async_client
from fastapi import Body, FastAPI, HTTPException, Request

from . import config as cfgmod
from . import scanner

CHOICES = {"theme": ("crimson", "obsidian", "midnight"),
           "playback_mode": ("stream", "aria2", "download"),   # download = nome antigo de aria2
           "preferred_quality": ("any", "2160p", "1080p", "720p"),
           "preferred_audio": ("any", "pt-BR", "en", "original"),
           "metadata_lang": ("", "pt-BR", "en", "es", "ja"),
           "auto_next_stream_limit": ("1500K", "3000K", "5000K", "0")}
FLAGS = ("hero_autoplay", "cover_accent", "auto_addon_subs", "auto_next_enabled")
ACCENTS = ("crimson", "ruby", "amber_gold", "platinum")
HEX = re.compile(r"#[0-9a-fA-F]{6}")
LOCAL_URL = re.compile(r"http://(127\.0\.0\.1|localhost):\d{2,5}")
MAX_FOLDERS = 20

QUALITY = {"2160p": r"2160p|\b4k\b|\buhd\b", "1080p": r"1080p", "720p": r"720p"}
AUDIO = {"pt-BR": r"pt[-_. ]?br|dublado|portugu|\U0001F1E7\U0001F1F7",
         "en": r"\beng(lish)?\b|\U0001F1EC\U0001F1E7|\U0001F1FA\U0001F1F8"}
DUBBED = r"dublado|\bdubbed\b|\bdub\b"


def _folder(value) -> str:
    text = str(value or "").strip()
    if text and (not Path(text).is_absolute() or "\x00" in text):
        raise HTTPException(400, "A pasta precisa ser um caminho completo (ex.: D:\\Filmes).")
    return text


def torr_url(value) -> str:
    url = str(value or "").strip().rstrip("/")
    if url and not LOCAL_URL.fullmatch(url):
        raise HTTPException(400, "o TorrServer precisa estar neste computador (http://127.0.0.1:porta)")
    return url


def patch(raw) -> dict:
    """Só chaves conhecidas e válidas; qualquer valor fora da lista é 400."""
    if not isinstance(raw, dict):
        raise HTTPException(400, "configuração do Cinema inválida")
    out: dict = {}
    for key, allowed in CHOICES.items():
        if key in raw:
            if raw[key] not in allowed:
                raise HTTPException(400, f"valor inválido para cinema.{key}")
            out[key] = raw[key]
    for key in FLAGS:
        if key in raw:
            out[key] = bool(raw[key])
    if "accent_color" in raw:
        accent = str(raw["accent_color"] or "")
        if accent not in ACCENTS:
            if not HEX.fullmatch(accent):
                raise HTTPException(400, "cor de destaque do Cinema inválida (use #RRGGBB)")
            accent = accent.upper()
        out["accent_color"] = accent
    if "torrserver_url" in raw:
        out["torrserver_url"] = torr_url(raw["torrserver_url"])
    if "library_folders" in raw:
        folders = raw["library_folders"]
        if not isinstance(folders, list) or len(folders) > MAX_FOLDERS:
            raise HTTPException(400, "lista de pastas do Cinema inválida")
        out["library_folders"] = list(dict.fromkeys(f for f in map(_folder, folders) if f))
    if "downloads_dir" in raw:
        out["downloads_dir"] = _folder(raw["downloads_dir"])
    return out


# ---- pastas próprias --------------------------------------------------------
def _depth(path: Path, roots: list[str]) -> int:
    """Tamanho da raiz mais específica que contém o caminho (0 = nenhuma)."""
    best = 0
    for raw in roots:
        try:
            root = Path(raw).expanduser().resolve()
            path.relative_to(root)
        except (ValueError, OSError):
            continue
        best = max(best, len(root.parts))
    return best


def is_cinema_path(path, cfg: dict) -> bool:
    folders = (cfg.get("cinema") or {}).get("library_folders") or []
    if not folders:
        return False
    target = Path(path)
    return _depth(target, folders) > _depth(target, cfg["library"]["paths"])


def download_root(cfg: dict, fallback) -> Path:
    folder = (cfg.get("cinema") or {}).get("downloads_dir") or ""
    if not folder:
        return fallback(cfg)
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def adopt_download_dir(root: Path) -> bool:
    """Download na pasta própria do Cinema: entra nas pastas do Cinema, nunca nas de Animes."""
    cinema = cfgmod.load_config()["cinema"]
    own = cinema.get("downloads_dir") or ""
    if not own or Path(own).resolve() != root.resolve():
        return False
    folders = cinema.get("library_folders") or []
    if not _depth(root.resolve(), folders):
        cfgmod.save_config({"cinema": {"library_folders": [*folders, str(root)]}})
    return True


# ---- preferência de fontes ---------------------------------------------------
def sort_streams(streams: list[dict], cinema: dict) -> list[dict]:
    """Preferidas primeiro, sem esconder nenhuma; empate mantém a ordem do addon."""
    quality = QUALITY.get(cinema.get("preferred_quality") or "")
    audio = cinema.get("preferred_audio") or "any"

    def score(s: dict) -> tuple[bool, bool]:
        text = f"{s.get('name', '')} {s.get('title', '')} {s.get('filename', '')}".lower()
        q = bool(quality and re.search(quality, text))
        if audio == "original":
            a = not re.search(DUBBED, text)
        else:
            a = bool(audio in AUDIO and re.search(AUDIO[audio], text))
        return (not a, not q)

    return sorted(streams, key=score)


# ---- rotas (só no próprio computador) ----------------------------------------
def register(app: FastAPI, *, db, scan_lock, require_loopback, transport) -> None:
    @app.post("/api/cinema/cache/clear")
    async def cache_clear(request: Request):
        require_loopback(request)
        return {"ok": True, "removed": db.cinema_cache_clear()}

    @app.post("/api/cinema/engine/test")
    async def engine_test(request: Request, body: dict = Body(default={})):
        require_loopback(request)
        url = torr_url(body.get("torrserver_url", cfgmod.load_config()["cinema"].get("torrserver_url")))
        if not url:
            return {"ok": True, "engine": "aria2"}
        try:
            async with async_client(transport=transport, timeout=4, follow_redirects=False) as client:
                res = await client.get(f"{url}/echo")
                res.raise_for_status()
        except httpx.HTTPError as e:
            return {"ok": False, "engine": "torrserver", "error": type(e).__name__}
        return {"ok": True, "engine": "torrserver", "version": res.text.strip()[:60]}

    @app.post("/api/cinema/library/scan")
    async def library_scan(request: Request):
        require_loopback(request)
        if scan_lock.locked():
            raise HTTPException(409, "varredura já em andamento")
        async with scan_lock:
            cfg = cfgmod.load_config()
            folders = cfg["cinema"]["library_folders"]
            found = await asyncio.to_thread(scanner.scan_paths, folders)
            keep = set()
            for p in found:
                if not is_cinema_path(p, cfg):
                    continue
                rel = scanner.parse_path(p)
                keep.add(db.file_upsert(p, {"title": rel.title, "episode": rel.episode, "season": rel.season,
                                            "group": rel.group, "resolution": rel.resolution}))
            online = [f for f in folders if Path(f).is_dir()]     # pasta desconectada não apaga nada
            everything = {f["id"]: f["path"] for f in db.files_all()}
            gone = {fid for fid, path in everything.items()
                    if fid not in keep and is_cinema_path(path, cfg) and _depth(Path(path), online)}
            if gone:
                db.files_prune(set(everything) - gone)
            return {"files": len(keep), "removed": len(gone)}
