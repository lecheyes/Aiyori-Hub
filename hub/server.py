"""FastAPI do Aiyori Hub: API REST /api/*, streaming com Range e o SPA de web/."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx
import contextlib

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__, downloaders, httpclient, providers
from .auto_next import AutoNextManager
from . import anime_ids as idsmod
from . import anime_routes
from . import audio_rank
from . import cinema_routes
from . import cinema_settings
from . import maintenance_routes
from . import offline_routes
from . import player_routes
from . import plugin_routes
from . import remote_routes
from . import study_routes
from . import stream_tags
from .cinema_stream import CinemaStreams
from .plugins import PluginManager
from .stremio import StremioClient, magnet_for
from . import config as cfgmod
from . import discord_rpc as discordmod
from . import external_player as extmod
from . import fillers as fillermod
from . import hls as hlsmod
from . import offline as offmod
from . import media as mediamod
from . import mediastream as mediastream_mod
from . import network as netmod
from . import paths as pathmod
from . import platform_os
from . import scanner
from . import skip_times as skipmod
from . import subtitles as submod
from . import tts as ttsmod
from .tts_voices import normalize_lang as tts_lang
from .anilist import (
    DISCOVER_FORMATS,
    DISCOVER_SEASONS,
    DISCOVER_SORTS,
    DISCOVER_STATUSES,
    AniList,
    AniListError,
)
from .anilist_sync import AniListAuthError, AniListSyncError, AniListSyncService
from .anizip import AniZip
from .db import Database, file_id
from .imghosts import csp_img_src, safe_img
from .downloaders.aria2 import INSTALL_HINT, Aria2Error, Aria2Process, Aria2RPC, find_aria2
from .downloaders.aria2_installer import Aria2Installer
from .downloaders.pipeline import DownloadManager
from .downloaders.torrent import MAX_PATH, resolve_source
from .providers import ProviderError
from .providers import matcher as provmatcher
from .providers import media_matcher
from .providers import search as provsearch
from .providers.base import check_url
from .providers.drivers import APIKEY_MARK, DRIVERS, TEMPLATES
from .providers.registry import ProviderRegistry
from .providers.registry import public as provider_public
from .standalone_engine import (
    DEFAULT_LOCAL_AI_URL,
    LANG_NAMES,
    PROVIDERS,
    EngineError,
    StandaloneEngine,
    default_model,
    list_local_models,
    normalize_local_url,
    valid_model,
)
from .translate_queue import TranslationQueue
from .tmdb import TMDBClient, TMDBError

WEB_DIR = pathmod.web_dir()
MAX_MATCH_GROUPS = 60
LIBRARY_WATCH_SECS = 60.0       # intervalo do vigia por mtime
BOOT_SCAN_DELAY = 2.0            # o scan do boot não disputa com a primeira tela
SIDE_SUB_EXT = (".ass", ".ssa", ".srt", ".vtt")
MAX_AT = 86400.0
WINDOW_WAIT = 25.0


def focus_index(cues: list[dict], at: float) -> int:
    """Primeira fala que ainda não terminou em `at`; a última se o ponto passou do fim."""
    return next((i for i, c in enumerate(cues) if c["end"] >= at), max(0, len(cues) - 1))


CSP = (f"default-src 'self'; script-src 'self'; style-src 'self'; {csp_img_src()}; "
       "media-src 'self' blob: mediastream:; connect-src 'self' ws: wss: ipc: http://ipc.localhost; font-src 'self'; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")

LANG3 = {"eng": "en", "en": "en", "jpn": "ja", "ja": "ja", "spa": "es", "es": "es", "por": "pt-BR", "pob": "pt-BR",
         "pt": "pt-BR", "fre": "fr", "fra": "fr", "fr": "fr", "ger": "de", "deu": "de", "de": "de",
         "ita": "it", "it": "it", "kor": "ko", "ko": "ko", "chi": "zh-CN", "zho": "zh-CN", "zh": "zh-CN",
         "rus": "ru", "ru": "ru"}


def lang_code(raw: str | None, default: str = "en") -> str:
    return LANG3.get((raw or "").lower().split("-")[0].split("_")[0], default)


PAIR_TEXT = {
    "pt-BR": {"title": "Parear celular", "h1": "Parear com o Aiyori Hub",
              "intro": "Escaneie o QR Code em <b>Configurações → Acesso no Celular</b> no computador, ou digite o PIN de 6 dígitos mostrado lá.",
              "pin": "PIN de pareamento", "button": "Parear",
              "hint": "Código inválido ou expirado? Gere um QR novo no computador e tente de novo. Após 5 erros o PIN fica bloqueado por 5 minutos.",
              "error": "PIN incorreto, expirado ou bloqueado. Confira o código no computador e tente de novo."},
    "en": {"title": "Pair phone", "h1": "Pair with Aiyori Hub",
           "intro": "Scan the QR Code in <b>Settings → Phone Access</b> on the computer, or type the 6-digit PIN shown there.",
           "pin": "Pairing PIN", "button": "Pair",
           "hint": "Invalid or expired code? Generate a new QR on the computer and try again. After 5 wrong attempts the PIN is locked for 5 minutes.",
           "error": "Wrong, expired or locked PIN. Check the code on the computer and try again."},
    "es": {"title": "Vincular teléfono", "h1": "Vincular con Aiyori Hub",
           "intro": "Escanea el código QR en <b>Configuración → Acceso en el móvil</b> en la computadora o escribe el PIN de 6 dígitos que aparece allí.",
           "pin": "PIN de vinculación", "button": "Vincular",
           "hint": "¿Código inválido o caducado? Genera un QR nuevo en la computadora e inténtalo de nuevo. Tras 5 intentos fallidos, el PIN se bloquea 5 minutos.",
           "error": "PIN incorrecto, caducado o bloqueado. Comprueba el código en la computadora e inténtalo de nuevo."},
    "ja": {"title": "スマホを連携", "h1": "Aiyori Hub と連携",
           "intro": "パソコンの <b>設定 → スマホアクセス</b> に表示されている QR コードを読み取るか、6桁の PIN を入力してください。",
           "pin": "連携 PIN", "button": "連携する",
           "hint": "コードが無効または期限切れの場合は、パソコンで新しい QR を生成してください。5回連続で間違えると PIN は5分間ロックされます。",
           "error": "PIN が正しくないか、期限切れまたはロック中です。パソコンのコードを確認してください。"},
}


def render_pair_page(lang: str | None, error: bool = False) -> str:
    """/pair não carrega JS (nem i18n.js): o servidor escolhe o idioma da interface salvo no config."""
    lang = lang if lang in PAIR_TEXT else "pt-BR"
    html = (WEB_DIR / "pair.html").read_text(encoding="utf-8").replace("{{lang}}", lang)
    texts = PAIR_TEXT[lang]
    html = html.replace("{{error}}", f'<p class="pair-error" role="alert">{texts["error"]}</p>' if error else "")
    for key, text in texts.items():
        html = html.replace("{{" + key + "}}", text)
    return html


SUB_ROLES = ("aux", "original")
AUX_SOURCE = {"embedded": "embedded", "sidecar": "embedded", "external": "external", "upload": "upload"}


from .study_routes import (  # noqa: E402,F401 — re-exportados para compatibilidade
    anki_field,
    anki_tsv,
    glossary_csv,
    notebook_markdown,
    parse_glossary_csv,
)


def create_app(anilist_transport: httpx.AsyncBaseTransport | None = None,
               allowed_hosts: list[str] | None = None,
               llm_transport: httpx.AsyncBaseTransport | None = None,
               provider_transport: httpx.AsyncBaseTransport | None = None,
               aria2_rpc: Aria2RPC | None = None,
               subtitle_transport: httpx.AsyncBaseTransport | None = None,
               anizip_transport: httpx.AsyncBaseTransport | None = None,
               tmdb_transport: httpx.AsyncBaseTransport | None = None,
               tts_service: ttsmod.TTSService | None = None,
               update_transport: httpx.AsyncBaseTransport | None = None,
               stremio_transport: httpx.AsyncBaseTransport | None = None, anime_ids_transport: httpx.AsyncBaseTransport | None = None,
               discord_transport=None,
               aria2_installer: Aria2Installer | None = None,
               aniskip_transport: httpx.AsyncBaseTransport | None = None,
               jikan_transport: httpx.AsyncBaseTransport | None = None,
               anilist_sync_transport: httpx.AsyncBaseTransport | None = None,
               ffprobe_resolver=None,
               ffmpeg_resolver=None,
               plugin_transport: httpx.AsyncBaseTransport | None = None,
               auto_scan: bool | None = None,
               library_watch_secs: float = LIBRARY_WATCH_SECS) -> FastAPI:
    db = Database(cfgmod.data_dir() / "hub.db")
    update_cache: dict = {}
    cfgmod.ensure_default_library()      # pega-e-usa: data/downloads vira a pasta padrão na 1ª execução
    registry = ProviderRegistry(cfgmod.data_dir() / "providers", transport=provider_transport)
    aria2_state: dict = {"proc": None}
    aria2_lock = asyncio.Lock()
    aria2_inst = aria2_installer if aria2_installer is not None else Aria2Installer()

    async def aria2() -> Aria2RPC:
        """RPC do aria2c; sobe o processo na primeira necessidade."""
        if aria2_rpc is not None:
            return aria2_rpc
        async with aria2_lock:
            proc = aria2_state["proc"]
            if proc and proc.running and proc.rpc:
                return proc.rpc
            exe = find_aria2()
            if not exe:
                raise Aria2Error(INSTALL_HINT)
            if proc and proc.rpc:              # processo anterior morreu: fecha o cliente RPC dele
                await proc.rpc.aclose()
            proc = aria2_state["proc"] = Aria2Process(exe, cfgmod.data_dir() / "aria2")
            return await proc.start()

    def aria2_status() -> dict:
        proc = aria2_state["proc"]
        return aria2_inst.status(
            running=aria2_rpc is not None or bool(proc and proc.running),
            available_override=aria2_rpc is not None,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        manager.ensure_loop()
        await run_in_threadpool(jobs.enforce_limit)
        await run_in_threadpool(hls.wipe)
        await run_in_threadpool(mediastream.wipe_orphans)
        mediastream.start_reaper()
        await run_in_threadpool(httpclient.warm)   # SSLContext único, criado fora do event loop
        warmup_task: asyncio.Task | None = None
        sync_flush_task: asyncio.Task | None = None
        if anilist_transport is None:
            async def _warmup():
                try:
                    await asyncio.sleep(1.5)
                    now = datetime.now(timezone.utc)
                    await anilist.schedule(now.year, now.month)
                except (asyncio.CancelledError, AniListError, Exception):  # noqa: BLE001
                    pass
            warmup_task = asyncio.create_task(_warmup())
        if anilist_sync.status()["connected"] and db.anilist_queue_count() > 0:
            async def _flush_startup():
                try:
                    await anilist_sync.flush_queue()
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            sync_flush_task = asyncio.create_task(_flush_startup())
        # como o warm-up: ligado no app real, desligado quando os testes injetam transporte; nunca headless
        watch_task: asyncio.Task | None = None
        if (anilist_transport is None if auto_scan is None else auto_scan) and not platform_os.is_headless():
            watch_task = asyncio.create_task(watch_library())
        yield
        for bg_task in (watch_task, warmup_task, sync_flush_task):
            if bg_task and not bg_task.done():
                bg_task.cancel()
                try:
                    await bg_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        await streams.close()
        await anime_ids.close()          # antes do aria2: remove os torrents de streaming
        await anilist.close()
        await tmdb.close()
        await app.state.auto_next.close()
        await manager.close()
        await app.state.prewarm.cancel()
        app.state.tq.close()
        await offline.close()
        jobs.close()
        hls.close()
        mediastream.close()
        tts.close()
        aria2_inst.close()
        ext_player.close()
        discord_rpc.close()
        if aria2_state["proc"]:
            await aria2_state["proc"].stop()
        await remote_broker.close()
        db.close()

    app = FastAPI(title="Aiyori Hub", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    anilist = AniList(db, transport=anilist_transport)
    anilist_sync = AniListSyncService(db, transport=anilist_sync_transport or anilist_transport)
    app.state.anilist_sync = anilist_sync
    anizip = AniZip(transport=anizip_transport)
    tmdb = TMDBClient(db, lambda: (cfgmod.load_config().get("tmdb") or {}).get("api_key") or "",
                      transport=tmdb_transport)
    def cache_limit() -> int:
        try:
            return int(float(cfgmod.load_config()["media_cache_max_gb"]) * 1024 ** 3)
        except (TypeError, ValueError, OverflowError):
            return 0

    jobs = mediamod.PrepareJobs(cfgmod.cache_dir() / "play",
                                preference=lambda: cfgmod.load_config()["video_encoder"], limit_bytes=cache_limit)
    offline = offmod.OfflineJobs(cfgmod.cache_dir() / "offline", limit_bytes=cache_limit)
    hls = hlsmod.HlsSessions(cfgmod.cache_dir() / "hls", preference=lambda: cfgmod.load_config()["video_encoder"])
    mediastream = mediastream_mod.MediastreamManager(
        cfgmod.cache_dir() / "mediastream",
        encoder_preference=lambda: cfgmod.load_config()["video_encoder"],
        ffmpeg_resolver=ffmpeg_resolver,
        ffprobe_resolver=ffprobe_resolver,
    )
    app.state.mediastream = mediastream
    tts = tts_service or ttsmod.TTSService(cfgmod.cache_dir() / "tts", cfgmod.data_dir() / "models" / "kokoro",
                                           cfgmod.load_config)
    discord_rpc = discordmod.DiscordRPCManager(cfgmod.load_config, transport_factory=discord_transport)
    ext_player = extmod.ExternalPlayerManager(db, cfgmod.cache_dir() / "ext_subs", discord_rpc=discord_rpc)
    def release_session(sid: str) -> None:
        """Fim de uma sessão do Cinema: nenhum FFmpeg fica para trás."""
        hls.stop_file(sid)
        for key in [k for k in list(jobs.jobs) if k.startswith(f"{sid}-")]:
            jobs._cancel_key(key)

    stremio = StremioClient(db, transport=stremio_transport)
    plugin_manager = PluginManager(
        db=db,
        provider_registry=registry,
        stremio=stremio,
        transport=plugin_transport or provider_transport,
    )
    app.state.plugins = plugin_manager
    anime_ids = idsmod.AnimeIds(db, transport=anime_ids_transport)
    skip_service = skipmod.SkipTimesService(db, transport=aniskip_transport, ffprobe_resolver=ffprobe_resolver)
    filler_service = fillermod.FillerService(
        db,
        transport=jikan_transport,
        page_delay=0.0 if jikan_transport is not None else fillermod.PAGE_DELAY,
        retry_delay=0.0 if jikan_transport is not None else fillermod.RETRY_429_DELAY,
    )
    play_tokens: OrderedDict[str, dict] = OrderedDict()
    streams = CinemaStreams(cfgmod.cache_dir() / "cinema", aria2,
                            lambda: cfgmod.load_config()["cinema"].get("torrserver_url") or "",
                            transport=stremio_transport, on_stop=release_session)
    app.state.streams = streams
    probes: dict[str, tuple[float, mediamod.Probe]] = {}
    scan_lock = asyncio.Lock()
    app.state.db = db
    app.state.jobs = jobs
    app.state.hls = hls
    app.state.offline = offline
    app.state.tts = tts
    app.state.ext_player = ext_player
    app.state.discord_rpc = discord_rpc

    pairing = netmod.Pairing(cfgmod.data_dir() / "lan_pairing.json")
    app.state.pairing = pairing
    app.state.bind_host = "127.0.0.1"          # main() troca para 0.0.0.0 com lan_enabled
    base_hosts = {h.lower() for h in (allowed_hosts or ["127.0.0.1", "localhost", "testserver"])} | {"::1"}
    env_allowed = os.environ.get("AIYORI_ALLOWED_HOSTS") or ""
    for raw_item in env_allowed.split(","):
        item = raw_item.strip().lower()
        if item and item != "*":
            base_hosts.add(item)
    lan_host_cache: dict = {"at": 0.0, "ips": set()}

    def https_host(cfg: dict) -> str:
        """Host do endereço HTTPS opcional (ex.: Tailscale Serve), em minúsculas; vazio se não houver."""
        url = str(cfg.get("lan_https_url") or "")
        m = re.fullmatch(r"https://([a-z0-9.-]+)(?::\d{1,5})?/?", url.lower())
        return m.group(1) if m else ""

    def proxied(request: Request, cfg: dict) -> bool:
        """Loopback que na verdade veio de um proxy HTTPS (Tailscale Serve etc.): tratado como celular."""
        hdr = request.headers
        if hdr.get("x-forwarded-for") or any(k.lower().startswith("tailscale-") for k in hdr.keys()):
            return True
        host = (hdr.get("host") or "").split(":", 1)[0].lower()
        return bool(host) and host == https_host(cfg)

    def _allowed_host(raw_host: str) -> bool:
        h = (raw_host or "").strip().lower()
        if not h:
            return False
        if h.startswith("["):
            end = h.find("]")
            hostname = h[1:end] if end != -1 else ""
        else:
            hostname = h.split(":", 1)[0]
        if hostname in base_hosts:
            return True
        cfg_now = cfgmod.load_config()
        if hostname and hostname == https_host(cfg_now):
            return True
        if not cfg_now.get("lan_enabled"):
            return False
        now = time.monotonic()
        if now - lan_host_cache["at"] > 5.0:
            # nunca "*": loopback é livre, então um Host arbitrário abriria espaço p/ DNS rebinding
            lan_host_cache["ips"] = {ip.lower() for ip in netmod.lan_ips()}
            lan_host_cache["at"] = now
        return hostname in lan_host_cache["ips"]

    LAN_OPEN = ("/pair", "/styles.css", "/fonts/", "/logo.png", "/favicon.ico", "/manifest.json", "/icon-192.png", "/icon-512.png")
    LAN_LOCAL_ONLY = ("/api/network/qr", "/api/network/rotate-token", "/api/system/", "/api/tts/kokoro/install", "/api/tools/aria2/install", "/api/player/external/",
                      "/api/backup/", "/api/storage/", "/api/cinema/addons", "/api/anime/addons",
                      "/api/cinema/cache", "/api/cinema/engine", "/api/cinema/library", "/api/ai/local/", "/api/srs/sync",
                      "/api/anilist/connect", "/api/anilist/disconnect", "/api/anilist/settings",
                      "/api/mediastream/cleanup",
                      "/api/plugins/install", "/api/plugins/registries/refresh")

    @app.middleware("http")
    async def lan_guard(request: Request, call_next):
        """Loopback livre; LAN só com lan_enabled + cookie de pareamento; admin só no computador."""
        if request.url.path == "/api/health":
            return await call_next(request)
        client = request.client.host if request.client else ""
        cfg = cfgmod.load_config()
        via_proxy = netmod.is_local_client(client) and proxied(request, cfg)
        if netmod.is_local_client(client) and not via_proxy:
            return await call_next(request)
        if via_proxy:   # o resto do app (is_local, PIN, require_loopback) passa a ver um cliente remoto
            fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            request.scope["client"] = (fwd if fwd and not netmod.is_local_client(fwd) else "proxy", 0)
        path = request.url.path
        if not (cfg.get("lan_enabled") or (via_proxy and https_host(cfg))):
            return JSONResponse({"detail": "Acesso pela rede desativado (Configurações → Acesso no Celular)."},
                                status_code=403)
        if path == "/pair" or path.startswith(LAN_OPEN[1:]):
            return await call_next(request)
        if not pairing.valid_session(request.cookies.get(netmod.COOKIE)):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Aparelho não pareado: escaneie o QR Code no computador."},
                                    status_code=401)
            return Response(status_code=303, headers={"Location": "/pair"})
        if path.startswith(LAN_LOCAL_ONLY) or (path == "/api/config" and request.method != "GET") \
                or (path.startswith("/api/plugins") and request.method != "GET") \
                or (path in ("/api/tts/kokoro", "/api/tts/cache") and request.method == "DELETE"):
            return JSONResponse({"detail": "Disponível só no computador onde o Hub roda."}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        else:  # web/: revalida por ETag, para atualizações do app aparecerem sem Ctrl+F5
            resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    @app.middleware("http")
    async def host_guard(request: Request, call_next):
        """Valida Host contra loopback e, com LAN ativa, os IPs IPv4 privados reais desta máquina."""
        if not _allowed_host(request.headers.get("host", "")):
            return PlainTextResponse("Invalid host header", status_code=400)
        return await call_next(request)

    remote_broker = remote_routes.register(
        app,
        pairing=pairing,
        allowed_host=_allowed_host,
        is_proxied=proxied,
        https_host=https_host,
        load_config=cfgmod.load_config,
    )
    app.state.remote_broker = remote_broker

    llm_memo: OrderedDict = OrderedDict()
    tq = app.state.tq = TranslationQueue(lambda key, tr: db.cues_put(key[0], key[1], key[2], tr))

    def own_engine(cfg: dict) -> StandaloneEngine:
        llm = cfg["llm"]
        provider = llm.get("provider") if llm.get("provider") in PROVIDERS else "gemini"
        if provider == "local":
            return StandaloneEngine(
                "local",
                str(llm.get("local_ai_api_key") or "").strip(),
                str(llm.get("local_ai_model") or (llm.get("models") or {}).get("local") or "").strip(),
                base_url=str(llm.get("local_ai_url") or "").strip(),
                transport=llm_transport,
                memo=llm_memo,
            )
        return StandaloneEngine(provider, (llm.get("keys") or {}).get(provider) or "",
                                (llm.get("models") or {}).get(provider) or "",
                                transport=llm_transport, memo=llm_memo)

    async def al_call(coro):
        try:
            data, stale = await coro
            return data, stale, None
        except AniListError as e:
            return None, True, str(e)

    def get_file(fid: str) -> tuple[dict, Path]:
        if not re.fullmatch(r"[0-9a-f]{20}", fid or ""):
            raise HTTPException(404, "arquivo desconhecido")
        s = streams.get(fid)
        if s:   # sessão de streaming do Cinema: se comporta como um arquivo
            return cinema_routes.session_row(s), cinema_routes.session_path(s)
        f = db.file_get(fid)
        if not f:
            raise HTTPException(404, "arquivo desconhecido")
        p = Path(f["path"])
        if not p.is_file():
            raise HTTPException(404, "arquivo não encontrado no disco")
        return f, p

    async def get_probe(fid: str, p: Path) -> mediamod.Probe:
        s = streams.get(fid)
        if s:
            if not s.probe:
                raise HTTPException(409, s.error or "vídeo ainda em preparo")
            return s.probe
        mtime = p.stat().st_mtime
        hit = probes.get(fid)
        if hit and hit[0] == mtime:
            return hit[1]
        pr = await run_in_threadpool(mediamod.probe, p)
        probes[fid] = (mtime, pr)
        return pr

    def sidecars(p: Path) -> list[Path]:
        stem = p.stem.lower()
        try:
            return sorted(x for x in p.parent.iterdir()
                          if x.suffix.lower() in SIDE_SUB_EXT and x.name.lower().startswith(stem))
        except OSError:
            return []

    def file_view(f: dict) -> dict:
        prog = db.progress_get(f["id"]) or {}
        return {"id": f["id"], "name": Path(f["path"]).name, "title": f["parsed_title"],
                "episode": f["episode"], "season": f["season"], "group": f["grp"],
                "resolution": f["resolution"], "size": f["size"], "media_id": f["media_id"],
                "locked": bool(f["locked"]), "score": f["score"],
                "position": prog.get("position") or 0, "duration": prog.get("duration") or 0}

    subs_tried: set[str] = set()   # arquivo local do Cinema: busca legenda nos addons uma vez por execução
    subs_lock = threading.Lock()
    subs_busy: dict[str, int] = {}

    def cinema_origin(fid: str) -> dict | None:
        """De que filme/episódio é este arquivo (sessão de streaming ou arquivo vinculado). Anime → None."""
        s = streams.get(fid)
        if s and s.info.get("anime"):
            return None
        if s:
            key, season, episode = s.info["key"], s.info["season"], s.info["episode"]
            mtype, base = s.info["mtype"], s.info["vid"].split(":")[0]
            fallback = re.sub(r" S\d+E\d+$", "", s.info["title"])
        else:
            link = db.tmdb_link_get(fid)
            if not link:
                return None
            key, season, episode = link["tmdb_key"], link["season"], link["episode"]
            mtype, base, fallback = ("series" if key.startswith("tv:") else "movie"), "", ""
        meta = db.tmdb_media_get(key) or {}
        if not base:
            base = str(meta.get("imdb_id") or key.split(":", 1)[-1])
            if not re.fullmatch(r"tt\d+", base):
                return None
        if mtype != "series":
            season = episode = None
        elif season is None or episode is None:
            return None
        return {"vid": base if season is None else f"{base}:{season}:{episode}", "type": mtype,
                "imdb_id": base if base.startswith("tt") else "", "season": season, "episode": episode,
                "title": meta.get("title") or fallback or base, "year": meta.get("year"),
                "poster": meta.get("poster") or ""}

    # ---- status / config ------------------------------------------------------
    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "app": "Aiyori Hub",
            "version": __version__,
            "headless": platform_os.is_headless(),
        }

    @app.get("/api/status")
    async def status(probe: int = 0):
        cfg = cfgmod.load_config()
        own = own_engine(cfg)
        engine = {"active": "standalone", "ready": own.ready, "label": own.label}
        ffmpeg_ok = False
        try:
            ffmpeg_ok = bool(mediamod.ffmpeg_exe())
        except Exception:  # noqa: BLE001
            ffmpeg_ok = False
        enc = ""
        if ffmpeg_ok:
            if probe:
                enc = await run_in_threadpool(mediamod.detect_encoder, cfg.get("video_encoder") or "auto")
            elif mediamod._hw_cache:
                enc = mediamod._hw_cache[0] if (cfg.get("video_encoder") or "auto") != "cpu" else mediamod.CPU_ENCODER
        media_info = {
            "ffmpeg": ffmpeg_ok,
            "encoder": enc,
            "encoder_label": mediamod.ENCODER_LABELS.get(enc, enc) if enc else "",
        }
        return {"app": "Aiyori Hub", "version": __version__, "engine": engine,
                "media": media_info,
                "providers": [provider_public(p) for p in registry.profiles()],
                "downloaders": downloader_list()}

    def downloader_list() -> list[dict]:
        return [*downloaders.available(), {"id": "aria2", "name": "aria2c", **aria2_status()}]

    def public_cfg(cfg: dict) -> dict:
        out = {**cfg}
        llm = cfg["llm"]
        own = own_engine(cfg)
        keys, models = llm.get("keys") or {}, llm.get("models") or {}
        local_url = str(llm.get("local_ai_url") or DEFAULT_LOCAL_AI_URL).strip()
        local_model = str(llm.get("local_ai_model") or models.get("local") or "").strip()
        local_has_key = bool(str(llm.get("local_ai_api_key") or "").strip())
        # lista branca: nenhuma chave de API sai do servidor, só o indicador de que existe
        out["llm"] = {
            "provider": own.provider,
            "model": own.model,
            "has_api_key": own.ready,
            "ready": own.ready,
            "local_ai_url": local_url,
            "local_ai_model": local_model,
            "has_local_api_key": local_has_key,
            "providers": [
                {
                    "id": pid,
                    "label": p["label"],
                    "default_model": default_model(pid),
                    "model": local_model if pid == "local" else (models.get(pid) or ""),
                    "has_api_key": local_has_key if pid == "local" else bool(keys.get(pid)),
                    "requires_api_key": pid != "local",
                    **({"base_url": local_url} if pid == "local" else {}),
                }
                for pid, p in PROVIDERS.items()
            ],
        }
        subs = cfg.get("subtitles") or {}
        out["subtitles"] = {"prefer_embedded": bool(subs.get("prefer_embedded", True)),
                            "providers": [{"id": pid, "label": sp["label"], "has_key": bool(subs.get(sp["key"]))}
                                          for pid, sp in submod.PROVIDERS.items()]}
        tmdb_cfg = cfg.get("tmdb") or {}
        out["tmdb"] = {"has_api_key": bool((tmdb_cfg.get("api_key") or "").strip())}
        out["cinema"] = {**cfg["cinema"]}
        rpc_cfg = cfg.get("discord_rpc") or {}
        cid = discordmod.effective_client_id(cfg)
        out["discord_rpc"] = {
            "enabled": bool(rpc_cfg.get("enabled", False)),
            "client_id": str(rpc_cfg.get("client_id") or "").strip(),
            "has_client_id": discordmod.valid_client_id(cid),
            "show_poster": bool(rpc_cfg.get("show_poster", True)),
            "show_timestamps": bool(rpc_cfg.get("show_timestamps", True)),
            "show_cinema": bool(rpc_cfg.get("show_cinema", True)),
            "hide_when_paused": bool(rpc_cfg.get("hide_when_paused", False)),
        }
        return out

    def discord_rpc_patch(patch: dict) -> None:
        if "discord_rpc" not in patch:
            return
        raw = patch["discord_rpc"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração do Discord Rich Presence inválida")
        cur = cfgmod.load_config().get("discord_rpc") or {}
        out: dict = {}
        for flag in ("enabled", "show_poster", "show_timestamps", "show_cinema", "hide_when_paused"):
            if flag in raw:
                out[flag] = bool(raw[flag])
            elif flag in cur:
                out[flag] = bool(cur[flag])
        if "client_id" in raw:
            cid = str(raw.get("client_id") or "").strip()
            if cid and not discordmod.valid_client_id(cid):
                raise HTTPException(400, "Discord Client ID inválido (use apenas os 17–22 dígitos do Application ID).")
            out["client_id"] = cid
        elif "client_id" in cur:
            out["client_id"] = str(cur.get("client_id") or "").strip()
        patch["discord_rpc"] = out

    def cinema_patch(patch: dict) -> None:
        if "cinema" in patch:
            patch["cinema"] = cinema_settings.patch(patch["cinema"])

    def tmdb_patch(patch: dict) -> None:
        if "tmdb" not in patch:
            return
        raw = patch["tmdb"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração do TMDB inválida")
        out: dict = {}
        if raw.get("clear_api_key"):
            out["api_key"] = ""
        key = str(raw.get("api_key") or "").strip()
        if key and "•" not in key:
            if not re.fullmatch(r"[!-~]{8,600}", key):
                raise HTTPException(400, "chave do TMDB com formato inválido")
            out["api_key"] = key
        patch["tmdb"] = out

    def subs_patch(patch: dict) -> None:
        """Chaves de legenda: vazio ou máscara mantém a salva; `clear_keys` apaga todas."""
        if "subtitles" not in patch:
            return
        raw = patch["subtitles"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração de legendas inválida")
        out: dict = {}
        if "prefer_embedded" in raw:
            out["prefer_embedded"] = bool(raw["prefer_embedded"])
        for sp in submod.PROVIDERS.values():
            k = sp["key"]
            if raw.get("clear_keys"):
                out[k] = ""
            value = str(raw.get(k) or "").strip()
            if value and "•" not in value:
                if not re.fullmatch(r"[!-~]{8,400}", value):
                    raise HTTPException(400, f"chave do {sp['label']} com formato inválido")
                out[k] = value
        patch["subtitles"] = out

    def llm_patch(patch: dict) -> None:
        """Converte {provider, api_key, model, clear_api_key, local_ai_*} no formato salvo (por provedor)."""
        top_local = {k: patch.pop(k) for k in ("local_ai_url", "local_ai_model", "local_ai_api_key") if k in patch}
        if "llm" not in patch and not top_local:
            return
        raw = patch.get("llm")
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração do provedor inválida")
        raw = {**top_local, **raw}
        provider = raw.get("provider") or own_engine(cfgmod.load_config()).provider
        if provider not in PROVIDERS:
            raise HTTPException(400, "provedor desconhecido")
        out: dict = {"provider": provider}
        if "local_ai_url" in raw or (provider == "local" and "base_url" in raw):
            raw_url = str(raw.get("local_ai_url") if "local_ai_url" in raw else (raw.get("base_url") or "")).strip()
            if raw_url:
                norm_url = normalize_local_url(raw_url)
                if not norm_url:
                    raise HTTPException(400, "URL da IA local inválida (use http:// ou https://)")
                out["local_ai_url"] = norm_url
            else:
                out["local_ai_url"] = ""
        if "local_ai_model" in raw:
            lmodel = str(raw.get("local_ai_model") or "").strip()
            if not valid_model("local", lmodel):
                raise HTTPException(400, "modelo local inválido")
            out["local_ai_model"] = lmodel
            out.setdefault("models", {})["local"] = lmodel
        if "local_ai_api_key" in raw:
            lkey = str(raw.get("local_ai_api_key") or "").strip()
            if lkey and "•" not in lkey:
                if not re.fullmatch(r"[!-~]{1,400}", lkey):
                    raise HTTPException(400, "chave de API local com formato inválido")
                out["local_ai_api_key"] = lkey
        if provider == "local":
            if raw.get("clear_api_key"):
                out["local_ai_api_key"] = ""
            if "api_key" in raw:
                key = str(raw.get("api_key") or "").strip()
                if key and "•" not in key:
                    if not re.fullmatch(r"[!-~]{1,400}", key):
                        raise HTTPException(400, "chave de API local com formato inválido")
                    out["local_ai_api_key"] = key
            if "model" in raw:
                model = str(raw.get("model") or "").strip()
                if not valid_model("local", model):
                    raise HTTPException(400, "modelo local inválido")
                out["local_ai_model"] = model
                out.setdefault("models", {})["local"] = model
        else:
            if raw.get("clear_api_key"):
                out["keys"] = {provider: ""}
            key = str(raw.get("api_key") or "").strip()
            if key and "•" not in key:
                if not re.fullmatch(r"[!-~]{8,400}", key):
                    raise HTTPException(400, "chave de API com formato inválido")
                out["keys"] = {provider: key}
            if "model" in raw:
                model = str(raw.get("model") or "").strip()
                if not valid_model(provider, model):
                    raise HTTPException(400, "modelo inválido (no OpenRouter, apenas modelos terminados em :free)")
                out["models"] = {provider: model}
        patch["llm"] = out

    @app.get("/api/config")
    async def get_config(request: Request):
        local = netmod.is_local_client(request.client.host if request.client else "")
        return {**public_cfg(cfgmod.load_config()), "is_local": local}

    STREAM_BANDWIDTH_LIMITS = ("1500K", "3000K", "5000K", "0")

    @app.post("/api/config")
    async def set_config(patch: dict = Body(...)):
        for k in ("port", "host", *cfgmod.LEGACY_KEYS):   # chaves da ponte removida: ignoradas
            patch.pop(k, None)
        if "lan_enabled" in patch:
            patch["lan_enabled"] = bool(patch["lan_enabled"])
        if "lan_https_url" in patch:
            url = str(patch["lan_https_url"] or "").strip().rstrip("/")
            if url and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?", url):
                raise HTTPException(400, "Use um endereço https:// só com o host (ex.: https://pc.tailnet.ts.net).")
            patch["lan_https_url"] = url
        if "audio_preference" in patch:
            apref = str(patch.get("audio_preference") or "").strip().lower().replace("_", "-")
            if apref not in audio_rank.AUDIO_PREFERENCES:
                raise HTTPException(400, "preferência de áudio inválida")
            patch["audio_preference"] = apref
        if "downloads" in patch:
            dl = patch["downloads"]
            if not isinstance(dl, dict):
                raise HTTPException(400, "configuração de downloads inválida")
            if "audio_preference" in dl and "audio_preference" not in patch:
                apref = str(dl.get("audio_preference") or "").strip().lower().replace("_", "-")
                if apref not in audio_rank.AUDIO_PREFERENCES:
                    raise HTTPException(400, "preferência de áudio inválida")
                patch["audio_preference"] = apref
            cur_dl = cfgmod.load_config().get("downloads") or {}
            folder = str(dl["dir"] if "dir" in dl else (cur_dl.get("dir") or "")).strip()
            if folder and not Path(folder).is_absolute():
                raise HTTPException(400, "A pasta de downloads precisa ser um caminho completo (ex.: D:\\Animes).")
            limit = str(dl.get("auto_next_stream_limit", cur_dl.get("auto_next_stream_limit", "1500K")))
            if limit not in STREAM_BANDWIDTH_LIMITS:
                raise HTTPException(400, "limite de banda inválido")
            pref_res = dl.get("preferred_resolution", cur_dl.get("preferred_resolution", "1080p"))
            if pref_res not in ("2160p", "1080p", "720p", "480p"):
                raise HTTPException(400, "resolução preferida inválida")
            raw_groups = dl.get("preferred_groups", cur_dl.get("preferred_groups", []))
            if not isinstance(raw_groups, list) or len(raw_groups) > 10:
                raise HTTPException(400, "grupos preferidos inválidos (máximo 10)")
            groups, seen = [], set()
            for g in raw_groups:
                if not isinstance(g, str) or len(g.strip()) > 40:
                    raise HTTPException(400, "grupo preferido inválido")
                s = g.strip()
                if s and s.casefold() not in seen:
                    seen.add(s.casefold())
                    groups.append(s)
            patch["downloads"] = {
                "dir": folder,
                "preferred_resolution": pref_res,
                "preferred_groups": groups,
                "pretranslate": bool(dl.get("pretranslate", cur_dl.get("pretranslate", True))),
                "auto_next_enabled": bool(dl.get("auto_next_enabled", cur_dl.get("auto_next_enabled", False))),
                "auto_next_stream_limit": limit,
            }
        video_patch(patch)
        subs_patch(patch)
        tmdb_patch(patch)
        cinema_patch(patch)
        llm_patch(patch)
        player_patch(patch)
        tts_patch(patch)
        external_player_patch(patch)
        discord_rpc_patch(patch)
        saved = cfgmod.save_config(patch)
        if "discord_rpc" in patch:
            discord_rpc.on_config_changed()
        if "media_cache_max_gb" in patch:
            await run_in_threadpool(jobs.enforce_limit)
        return {**public_cfg(saved), "is_local": True}         # só o próprio computador faz POST

    PLAYER_CHOICES = {"skip_mode": ("off", "button", "auto"), "visual_profile": ("original", "sharp", "vivid", "soft"),
                      "sub_display": ("single", "dual"), "audio_pref": ("original", "dub"),
                      "video_mode": ("auto", "direct", "hls"),
                      "video_quality": ("source", "1080p", "720p", "480p")}
    PLAYER_FLAGS = ("student_mode", "invert", "auto_play", "auto_next", "prewarm_next", "sub_blur_aux", "sub_off", "migrated",
                    "hide_episode_spoilers")
    ACCENTS = ("sapphire", "violet", "emerald", "rose", "amber")
    THEMES = ("aiyori", "dark", "light")
    UI_LANGUAGES = ("pt-BR", "en", "es", "ja")

    def player_patch(patch: dict) -> None:
        if "onboardingCompleted" in patch:
            patch["onboardingCompleted"] = bool(patch["onboardingCompleted"])
        if "last_seen_version" in patch:
            raw_ver = patch["last_seen_version"]
            patch["last_seen_version"] = str(raw_ver or "").strip()[:32] if isinstance(raw_ver, str) else ""
        if "ui_language" in patch and patch["ui_language"] not in UI_LANGUAGES:
            raise HTTPException(400, f"idioma da interface inválido (use {' ou '.join(UI_LANGUAGES)})")
        if "appearance" in patch:
            ap = patch["appearance"]
            if not isinstance(ap, dict):
                raise HTTPException(400, "configuração de aparência inválida")
            cur_ap = cfgmod.load_config().get("appearance") or {}
            accent = ap.get("accent", cur_ap.get("accent", "sapphire"))
            if not isinstance(accent, str) or (accent not in ACCENTS
                                                and not re.fullmatch(r"#[0-9a-fA-F]{6}", accent)):
                raise HTTPException(400, "cor de destaque inválida (preset ou #RRGGBB)")
            if accent.startswith("#"):
                accent = accent.upper()
            theme = ap.get("theme", cur_ap.get("theme", "aiyori"))
            if theme not in THEMES:
                raise HTTPException(400, "tema inválido (use aiyori, dark ou light)")
            dyn = ap.get("dynamic_cover_accent", cur_ap.get("dynamic_cover_accent", True))
            patch["appearance"] = {"accent": accent, "theme": theme, "dynamic_cover_accent": bool(dyn)}
        if "shortcuts" in patch:
            sc = patch["shortcuts"]
            if not isinstance(sc, dict) or len(sc) > 40:
                raise HTTPException(400, "mapa de atalhos inválido")
            clean_sc: dict[str, str] = {}
            for k, v in sc.items():
                ks, vs = str(k).strip(), str(v).strip()
                if not re.fullmatch(r"[a-z0-9_]{1,32}", ks) or len(vs) > 32:
                    raise HTTPException(400, "atalho inválido")
                if vs:
                    clean_sc[ks] = vs
            patch["shortcuts"] = clean_sc
        if "player" not in patch:
            return
        raw = patch["player"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "preferências do player inválidas")
        out: dict = {}
        for key, value in raw.items():
            if key in PLAYER_FLAGS:
                out[key] = bool(value)
            elif key in PLAYER_CHOICES:
                if value not in PLAYER_CHOICES[key]:
                    raise HTTPException(400, f"preferência inválida: {key}")
                out[key] = value
            elif key == "sub_gap":
                if isinstance(value, bool) or not isinstance(value, int) or not -8 <= value <= 40 or value % 2:
                    raise HTTPException(400, "espaçamento das legendas inválido (-8 a 40 px, passo 2)")
                out[key] = value
            elif key == "speed":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.25 <= value <= 2:
                    raise HTTPException(400, "velocidade inválida (0,25 a 2)")
                out[key] = value
        if out:
            out["migrated"] = True              # a partir daqui o servidor manda, não o localStorage antigo
        patch["player"] = out

    def tts_patch(patch: dict) -> None:
        if "tts" not in patch:
            return
        raw = patch["tts"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração de voz inválida")
        out: dict = {}
        if "engine" in raw:
            if raw["engine"] not in ("edge", "kokoro", "browser"):
                raise HTTPException(400, "motor de voz inválido (edge, kokoro ou browser)")
            out["engine"] = raw["engine"]
        if "voices" in raw:
            if not isinstance(raw["voices"], dict) or len(raw["voices"]) > 30:
                raise HTTPException(400, "mapa de vozes inválido")
            out["voices"] = {tts_lang(str(k)): str(v).strip()[:80]
                             for k, v in raw["voices"].items() if str(v).strip()}
        if "speed" in raw:
            sp = raw["speed"]
            if isinstance(sp, bool) or not isinstance(sp, (int, float)) or not 0.7 <= sp <= 1.35:
                raise HTTPException(400, "velocidade de voz inválida (0,7 a 1,35)")
            out["speed"] = round(float(sp), 2)
        if "fallback" in raw:
            out["fallback"] = bool(raw["fallback"])
        if "cache_max_mb" in raw:
            mb = raw["cache_max_mb"]
            if isinstance(mb, bool) or not isinstance(mb, (int, float)) or not 10 <= mb <= 2000:
                raise HTTPException(400, "limite de cache de voz inválido (10 a 2000 MB)")
            out["cache_max_mb"] = int(mb)
        patch["tts"] = out

    def external_player_patch(patch: dict) -> None:
        if "playback_mode" in patch and patch["playback_mode"] not in ("web", "external"):
            raise HTTPException(400, "modo de reprodução inválido (web ou external)")
        if "external_player" in patch and patch["external_player"] not in extmod.EXTERNAL_PLAYERS:
            raise HTTPException(400, "player externo inválido (mpv, vlc, mpchc ou custom)")
        if "external_player_path" in patch:
            raw_p = str(patch["external_player_path"] or "").strip()
            if raw_p and not Path(raw_p).is_absolute():
                raise HTTPException(400, "O caminho do player externo precisa ser absoluto.")
            patch["external_player_path"] = raw_p[:400]
        if "external_player_args" in patch:
            patch["external_player_args"] = str(patch["external_player_args"] or "").strip()[:400]

    def video_patch(patch: dict) -> None:
        if "video_encoder" in patch and patch["video_encoder"] not in ("auto", "cpu"):
            raise HTTPException(400, "encoder de vídeo inválido (auto ou cpu)")
        if "mediastream_lan_quality" in patch and patch["mediastream_lan_quality"] not in ("source", "1080p", "720p", "480p"):
            raise HTTPException(400, "qualidade padrão LAN inválida (source, 1080p, 720p ou 480p)")
        if "auto_transcode_after_download" in patch:
            patch["auto_transcode_after_download"] = bool(patch["auto_transcode_after_download"])
        if "media_cache_max_gb" in patch:
            gb = patch["media_cache_max_gb"]
            if isinstance(gb, bool) or not isinstance(gb, (int, float)) or not 0 <= gb <= 100_000:
                raise HTTPException(400, "limite do cache inválido (GB, de 0 a 100000; 0 = ilimitado)")

    # ---- AniList / Descobrir -------------------------------------------------
    @app.get("/api/discover")
    async def discover():
        trending, stale, err = await al_call(anilist.trending())
        return {"trending": trending or [], "offline": bool(err), "stale": stale, "error": err}

    @app.get("/api/search")
    async def search(q: str = ""):
        items, stale, err = await al_call(anilist.search(q))
        return {"results": items or [], "offline": bool(err), "stale": stale, "error": err}

    @app.get("/api/anilist/user")
    async def user_list(name: str = ""):
        name = name or cfgmod.load_config()["anilist"].get("username") or ""
        lists, stale, err = await al_call(anilist.user_list(name))
        return {"name": name, "lists": lists or [], "offline": bool(err), "error": err}

    # ---- AniList OAuth Sync (opcional, bidirecional, fila offline) ----------
    @app.get("/api/anilist/status")
    async def anilist_sync_status():
        return anilist_sync.status()

    @app.post("/api/anilist/connect")
    async def anilist_sync_connect(body: dict = Body(...)):
        if not isinstance(body, dict):
            raise HTTPException(400, "payload inválido")
        token = str(body.get("token") or "").strip()
        client_id = body.get("client_id")
        auto_sync = body.get("auto_sync") if "auto_sync" in body else None
        allow_downgrade = body.get("allow_downgrade") if "allow_downgrade" in body else None
        try:
            return await anilist_sync.connect(
                token,
                client_id=str(client_id).strip() if client_id is not None else None,
                auto_sync=bool(auto_sync) if auto_sync is not None else None,
                allow_downgrade=bool(allow_downgrade) if allow_downgrade is not None else None,
            )
        except AniListAuthError as e:
            raise HTTPException(401, str(e)) from None
        except AniListSyncError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/anilist/disconnect")
    async def anilist_sync_disconnect(body: dict = Body(default={})):
        clear_cache = bool(body.get("clear_cache")) if isinstance(body, dict) else False
        return anilist_sync.disconnect(clear_cache=clear_cache)

    @app.post("/api/anilist/settings")
    async def anilist_sync_settings(body: dict = Body(...)):
        if not isinstance(body, dict):
            raise HTTPException(400, "payload inválido")
        try:
            return anilist_sync.update_settings(
                auto_sync=bool(body["auto_sync"]) if "auto_sync" in body else None,
                allow_downgrade=bool(body["allow_downgrade"]) if "allow_downgrade" in body else None,
                client_id=str(body["client_id"]) if "client_id" in body else None,
            )
        except AniListSyncError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/anilist/sync")
    async def anilist_sync_now():
        try:
            return await anilist_sync.sync_now()
        except AniListSyncError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/anilist/list")
    async def anilist_sync_list():
        return anilist_sync.list_payload()

    @app.get("/api/anilist/entry/{anilist_id}")
    async def anilist_sync_entry_get(anilist_id: int):
        if anilist_id <= 0:
            raise HTTPException(400, "anilist_id inválido")
        return anilist_sync.entry_payload(anilist_id)

    @app.post("/api/anilist/entry/{anilist_id}")
    async def anilist_sync_entry_post(anilist_id: int, body: dict = Body(...)):
        if anilist_id <= 0:
            raise HTTPException(400, "anilist_id inválido")
        if not isinstance(body, dict):
            raise HTTPException(400, "payload inválido")
        prog = None
        if "progress" in body and body["progress"] is not None:
            try:
                prog = int(body["progress"])
            except (TypeError, ValueError):
                raise HTTPException(400, "progresso inválido") from None
        score = None
        if "score" in body and body["score"] is not None:
            try:
                score = int(body["score"])
            except (TypeError, ValueError):
                raise HTTPException(400, "nota inválida") from None
        status_val = str(body["status"]).strip().upper() if body.get("status") is not None else None
        try:
            return await anilist_sync.update_entry_manual(
                anilist_id,
                progress=prog,
                status=status_val,
                score=score,
            )
        except AniListSyncError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/anilist/schedule")
    async def anilist_schedule(year: int | None = None, month: int | None = None, scope: str = "all"):
        now = datetime.now(timezone.utc)
        y = now.year if year is None else year
        m = now.month if month is None else month
        if not (1970 <= y <= 2100 and 1 <= m <= 12):
            raise HTTPException(400, "ano/mês inválido")
        if scope not in ("all", "list"):
            raise HTTPException(400, "scope inválido (use all ou list)")
        items, cached, err = [], False, None
        try:
            items, cached = await anilist.schedule(y, m)
        except AniListError as e:
            err = str(e)
        if scope == "list" and items:
            allowed: set[int] = {int(f["media_id"]) for f in db.files_all() if f.get("media_id")}
            uname = cfgmod.load_config()["anilist"].get("username") or ""
            if uname:
                lists, _, _ = await al_call(anilist.user_list(uname))
                for lst in lists or []:
                    for entry in lst.get("entries") or []:
                        mid = (entry.get("media") or {}).get("id")
                        if mid:
                            allowed.add(int(mid))
            items = [it for it in items if int((it.get("media") or {}).get("id") or 0) in allowed]
        days: dict[str, list[dict]] = {}
        for it in sorted(items, key=lambda x: x.get("airingAt") or 0):
            ts = it.get("airingAt")
            if not ts:
                continue
            dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
            if dt.year == y and dt.month == m:
                days.setdefault(dt.strftime("%Y-%m-%d"), []).append(it)
        return {"year": y, "month": m, "scope": scope, "days": days, "items": items,
                "cached": cached, "offline": bool(err), "error": err}

    @app.get("/api/anilist/discover")
    async def anilist_discover(q: str = "", sort: str = "TRENDING_DESC", genre: str = "",
                               format: str = "", season: str = "", year: int | None = None,
                               status: str = "", min_score: int | None = None,
                               adult: bool = False, page: int = 1, per_page: int = 24):
        sort_u = (sort or "TRENDING_DESC").upper()
        fmt_u = (format or "").upper()
        season_u = (season or "").upper()
        status_u = (status or "").upper()
        if sort_u not in DISCOVER_SORTS:
            raise HTTPException(400, "ordenação inválida")
        if fmt_u and fmt_u not in DISCOVER_FORMATS:
            raise HTTPException(400, "formato inválido")
        if season_u and season_u not in DISCOVER_SEASONS:
            raise HTTPException(400, "temporada inválida")
        if status_u and status_u not in DISCOVER_STATUSES:
            raise HTTPException(400, "status inválido")
        if not (1 <= page <= 50) or not (1 <= per_page <= 50):
            raise HTTPException(400, "paginação inválida")
        if year is not None and not (1950 <= year <= 2100):
            raise HTTPException(400, "ano inválido")
        if min_score is not None and not (0 <= min_score <= 100):
            raise HTTPException(400, "nota mínima inválida")
        try:
            res, cached, stale = await anilist.discover_filtered(
                q=q, sort=sort_u, genre=genre, fmt=fmt_u, season=season_u, year=year,
                status=status_u, min_score=min_score, adult=adult, page=page, per_page=per_page)
            return {**res, "cached": cached, "offline": False, "stale": stale, "error": None}
        except AniListError as e:
            return {"items": [], "page": page, "has_next": False, "total": 0,
                    "cached": False, "offline": True, "stale": True, "error": str(e)}

    @app.get("/api/media/{media_id}")
    async def media_details(media_id: int):
        m, stale, err = await al_call(anilist.details(media_id))
        m = m or db.media_get(media_id)
        if not m:
            raise HTTPException(503 if err else 404, err or "obra não encontrada")
        files = [file_view(f) for f in db.files_all() if f["media_id"] == media_id]
        files.sort(key=lambda f: (f["season"] or 0, f["episode"] if f["episode"] is not None else 1e9, f["name"]))
        return {"media": m, "files": files, "watched_episodes": db.watched_episodes(media_id), "offline": bool(err)}

    @app.get("/api/media/{media_id}/episodes")
    async def media_episodes(media_id: int):
        """Episódios enriquecidos: AniZip → streamingEpisodes do AniList → capa/banner. Nunca falha por falta de metadado."""
        m, _, err = await al_call(anilist.details(media_id))
        m = m or db.media_get(media_id)
        if not m:
            raise HTTPException(503 if err else 404, err or "obra não encontrada")
        zip_eps = await anizip.episodes(media_id)
        streaming: dict[int, dict] = {}
        for s in m.get("streamingEpisodes") or []:
            mt = re.search(r"(?:episode|ep\.?|episódio)\s*(\d{1,4})\s*[-–:]?\s*(.*)", s.get("title") or "", re.I)
            if mt and int(mt.group(1)) not in streaming:
                streaming[int(mt.group(1))] = {"title": mt.group(2).strip(), "image": safe_img(s.get("thumbnail"))}
        local = [f["episode"] for f in db.files_all() if f["media_id"] == media_id and f["episode"] is not None]
        # em exibição (episodes = null) sem AniZip: o último lançado vem de nextAiringEpisode
        aired = int(((m.get("nextAiringEpisode") or {}).get("episode") or 1)) - 1
        total = m.get("episodes") or max([*zip_eps, *streaming, *local, aired, 0])
        total = min(int(total or 0), 500)
        art = safe_img((m.get("bannerImage") or "")) or safe_img((m.get("coverImage") or {}).get("extraLarge")) \
            or safe_img((m.get("coverImage") or {}).get("large"))
        default_len = m.get("duration") or None
        items = []
        for n in range(1, total + 1):
            z, s = zip_eps.get(n) or {}, streaming.get(n) or {}
            # cascata: AniZip → espelho original → streamingEpisodes do AniList → banner/capa da obra
            images = list(dict.fromkeys(x for x in (z.get("image"), z.get("image_alt"), s.get("image"), art) if x))
            items.append({
                "number": n,
                "title": z.get("title") or s.get("title") or "",
                "summary": z.get("summary") or "",
                "image": images[0] if images else None,
                "images": images,
                "duration": z.get("duration") or default_len,
                "air_date": z.get("air_date"),
                "source": "anizip" if z else ("streaming" if s else "fallback"),
            })
        return {"items": items, "total": total, "anizip": bool(zip_eps)}

    async def _resolve_mal_id(anilist_id: int, media: dict | None = None) -> tuple[int | None, dict | None]:
        cur = media or db.media_get(anilist_id)
        if not cur:
            m_fetched, _, _ = await al_call(anilist.details(anilist_id))
            if m_fetched:
                cur = m_fetched
        raw_mal = (cur or {}).get("idMal")
        mal_id = int(raw_mal) if isinstance(raw_mal, int) and raw_mal > 0 else None
        if not mal_id:
            row = db.anime_ids_get(anilist_id)
            if row and row.get("mal"):
                mal_id = int(row["mal"])
            else:
                with contextlib.suppress(Exception):
                    resolved = await anime_ids.resolve(anilist_id, mal_id)
                    if resolved and resolved.get("mal"):
                        mal_id = int(resolved["mal"])
        return (mal_id, cur)

    @app.get("/api/anime/{anilist_id}/episode-flags")
    async def anime_episode_flags(anilist_id: int):
        if anilist_id <= 0:
            raise HTTPException(400, "anilist_id inválido")
        mal_id, media = await _resolve_mal_id(anilist_id)
        status = str((media or {}).get("status") or "")
        return await filler_service.get_episode_flags(anilist_id, mal_id=mal_id, status=status)

    @app.get("/api/episodes/{episode_id}/skip-times")
    async def episode_skip_times(episode_id: str):
        f = db.file_get(episode_id)
        if not f:
            raise HTTPException(404, "arquivo não encontrado")
        # Isolamento total do modo Cinema: arquivos TMDB / streams não-anime retornam vazio sem chamar ffprobe/AniSkip.
        session = streams.get(episode_id)
        if db.tmdb_link_get(episode_id) or (session and not session.info.get("anime")):
            return {"file_id": episode_id, "mal_id": None, "episode": None, "segments": [], "sources": []}
        file_path = Path(f["path"])
        try:
            file_mtime = file_path.stat().st_mtime if file_path.is_file() else f.get("mtime")
        except OSError:
            file_mtime = f.get("mtime")
        duration = 0.0
        cached_pr = probes.get(episode_id)
        if cached_pr:
            duration = float(cached_pr[1].duration or 0.0)
        if duration <= 0:
            prog = db.progress_get(episode_id)
            if prog and prog.get("duration"):
                duration = float(prog["duration"])
        mal_id: int | None = None
        if f.get("media_id"):
            mal_id, _ = await _resolve_mal_id(int(f["media_id"]))
        return await skip_service.get_skip_times(
            file_id=episode_id,
            file_path=file_path,
            file_mtime=file_mtime,
            mal_id=mal_id,
            episode=f.get("episode"),
            duration=duration,
        )

    # ---- TMDB (Filmes & Séries) -----------------------------------------------
    def _tmdb_lang(lang: str = "") -> str:
        conf = cfgmod.load_config()
        return (lang or "").strip() or conf["cinema"].get("metadata_lang") or conf.get("ui_language") or "pt-BR"

    def _tmdb_files_for(tmdb_key: str) -> list[dict]:
        out: list[dict] = []
        for link in db.tmdb_links_for(tmdb_key):
            f = db.file_get(link["file_id"])
            if not f:
                continue
            fv = file_view(f)
            fv["tmdb_key"] = tmdb_key
            fv["season"] = link.get("season") if link.get("season") is not None else fv.get("season")
            fv["episode"] = link.get("episode") if link.get("episode") is not None else fv.get("episode")
            out.append(fv)
        return out

    @app.post("/api/tmdb/test")
    async def tmdb_test(body: dict = Body(default={})):
        raw_key = str((body or {}).get("api_key") or "").strip()
        if raw_key and "•" not in raw_key:
            return await tmdb.test_key(raw_key)
        return await tmdb.test_key()

    @app.get("/api/tmdb/trending")
    async def tmdb_trending(media_type: str = "all", page: int = 1, lang: str = ""):
        try:
            return await tmdb.trending(media_type=media_type, page=page, lang=_tmdb_lang(lang))
        except TMDBError as e:
            raise HTTPException(502, str(e)) from e

    @app.get("/api/tmdb/search")
    async def tmdb_search(q: str = "", media_type: str = "multi", page: int = 1, lang: str = ""):
        try:
            return await tmdb.search(query=q, media_type=media_type, page=page, lang=_tmdb_lang(lang))
        except TMDBError as e:
            raise HTTPException(502, str(e)) from e

    @app.get("/api/tmdb/library")
    async def tmdb_library():
        medias = {m["tmdb_key"]: m for m in db.tmdb_media_all() if m.get("tmdb_key")}
        links = db.tmdb_links_all()
        linked_ids = {l["file_id"] for l in links}
        by_key: dict[str, list[dict]] = {}
        for l in links:
            f = db.file_get(l["file_id"])
            if not f:
                continue
            fv = file_view(f)
            fv["tmdb_key"] = l["tmdb_key"]
            fv["season"] = l.get("season") if l.get("season") is not None else fv.get("season")
            fv["episode"] = l.get("episode") if l.get("episode") is not None else fv.get("episode")
            by_key.setdefault(l["tmdb_key"], []).append(fv)
        entries = [{"media": medias[k], "files": files} for k, files in by_key.items() if k in medias]
        conf = cfgmod.load_config()
        own = bool(conf["cinema"]["library_folders"])      # com pastas próprias, Animes não aparecem aqui
        unlinked = [file_view(f) for f in db.files_all()
                    if f["id"] not in linked_ids and (not own or cinema_settings.is_cinema_path(f["path"], conf))]
        return {"entries": entries, "unlinked_files": unlinked}

    @app.post("/api/tmdb/link")
    async def tmdb_link(body: dict = Body(...)):
        fid = str(body.get("file_id") or "").strip()
        mtype = str(body.get("media_type") or "").strip()
        raw_id = str(body.get("tmdb_id") or "")
        # título do Cinemeta (tt…): os metadados já foram guardados ao abrir os detalhes
        tid = raw_id if re.fullmatch(r"tt\d+", raw_id) and db.tmdb_media_get(f"{mtype}:{raw_id}") \
            else to_int(body.get("tmdb_id"))
        if mtype not in ("movie", "tv") or not tid:
            raise HTTPException(400, "media_type (movie/tv) e tmdb_id são obrigatórios")
        f = db.file_get(fid)
        if not f:
            raise HTTPException(404, "arquivo não encontrado")
        tkey = f"{mtype}:{tid}"
        if not db.tmdb_media_get(tkey):
            try:
                det = await tmdb.details(mtype, tid, lang=_tmdb_lang())
                if not det.get("item"):
                    db.tmdb_media_upsert({
                        "id": tid, "tmdb_key": tkey, "media_type": mtype,
                        "title": str(body.get("title") or f.get("parsed_title") or tkey),
                        "year": to_int(body.get("year")), "poster": safe_img(body.get("poster")),
                    })
            except TMDBError:
                db.tmdb_media_upsert({
                    "id": tid, "tmdb_key": tkey, "media_type": mtype,
                    "title": str(body.get("title") or f.get("parsed_title") or tkey),
                    "year": to_int(body.get("year")), "poster": safe_img(body.get("poster")),
                })
        season = to_int(body.get("season"))
        episode = to_int(body.get("episode"))
        db.tmdb_link_file(fid, tkey, season=season, episode=episode)
        return {"ok": True, "files": _tmdb_files_for(tkey)}

    @app.delete("/api/tmdb/link/{fid}")
    async def tmdb_unlink(fid: str):
        if not re.fullmatch(r"[0-9a-f]{20}", fid or ""):
            raise HTTPException(404, "arquivo desconhecido")
        return {"ok": db.tmdb_unlink_file(fid)}

    @app.get("/api/tmdb/tv/{tmdb_id}/season/{season}")
    async def tmdb_season(tmdb_id: int, season: int, lang: str = ""):
        try:
            res = await tmdb.season_details(tmdb_id, season, lang=_tmdb_lang(lang))
        except TMDBError as e:
            raise HTTPException(502, str(e)) from e
        files = _tmdb_files_for(f"tv:{tmdb_id}")
        s_files = [f for f in files if f.get("season") == season]
        return {**res, "files": s_files}

    @app.get("/api/tmdb/{media_type}/{tmdb_id}")
    async def tmdb_details(media_type: str, tmdb_id: int, lang: str = ""):
        if media_type not in ("movie", "tv"):
            raise HTTPException(404, "tipo inválido")
        try:
            res = await tmdb.details(media_type, tmdb_id, lang=_tmdb_lang(lang))
        except TMDBError as e:
            cached = db.tmdb_media_get(f"{media_type}:{tmdb_id}")
            if cached:
                res = {"configured": tmdb.is_configured(), "item": cached, "stale": True}
            else:
                raise HTTPException(502, str(e)) from e
        return {**res, "files": _tmdb_files_for(f"{media_type}:{tmdb_id}")}

    @app.get("/api/tmdb/{media_type}/{tmdb_id}/sources")
    async def tmdb_sources(media_type: str, tmdb_id: int, season: int | None = None,
                           episode: int | None = None, allow_pack: bool = True, provider: str = ""):
        if media_type not in ("movie", "tv"):
            raise HTTPException(404, "tipo inválido")
        tkey = f"{media_type}:{tmdb_id}"
        meta = db.tmdb_media_get(tkey)
        if not meta or "alternative_titles" not in meta:
            try:
                res = await tmdb.details(media_type, tmdb_id, lang=_tmdb_lang())
                meta = res.get("item") or meta
            except TMDBError as e:
                if not meta:
                    raise HTTPException(502, str(e)) from e
        if not meta:
            raise HTTPException(404, "título não encontrado")
        provs = registry.enabled()
        have = {p.id for p in provs}
        provs = provs + plugin_manager.enabled_cinema_indexers(exclude_ids=have)
        if provider:
            provs = [p for p in provs if p.id in set(provider.split(","))]
        if not provs:
            return {"results": [], "errors": [], "queries": [], "providers": 0}
        out = await media_matcher.aggregate_media(provs, meta, season=season, episode=episode,
                                                    allow_pack=allow_pack)
        return {**out, "providers": len(provs)}

    # ---- Biblioteca -----------------------------------------------------------
    def index_library(conf: dict, auto: bool) -> tuple[int, dict, int]:
        """Registra os vídeos das pastas e remove os sumidos. `auto` (sem ninguém olhando) é conservador:
        pula downloads em andamento e não remove nada se alguma pasta estiver indisponível."""
        paths = conf["library"]["paths"]
        found = [p for p in scanner.scan_paths(paths) if not cinema_settings.is_cinema_path(p, conf)]
        groups: dict[tuple, list[tuple[str, scanner.Release]]] = {}
        keep: set[str] = set()
        total = 0
        for p in found:
            if auto and scanner.is_incomplete(p):
                keep.add(file_id(p))
                continue
            rel = scanner.parse_path(p)
            try:
                fid = db.file_upsert(p, {"title": rel.title, "episode": rel.episode, "season": rel.season,
                                         "group": rel.group, "resolution": rel.resolution})
            except OSError:                  # sumiu entre a listagem e a leitura
                continue
            keep.add(fid)
            total += 1
            f = db.file_get(fid)
            if not f["locked"] and not f["media_id"]:
                groups.setdefault((scanner.normalize_title(rel.title), rel.season), []).append((fid, rel))
        if auto and not all(Path(r).expanduser().is_dir() for r in paths):
            return total, groups, 0          # HD externo/rede fora do ar não apaga a biblioteca
        keep |= {f["id"] for f in db.files_all() if cinema_settings.is_cinema_path(f["path"], conf)}
        return total, groups, db.files_prune(keep)

    async def run_library_scan(auto: bool = False) -> dict:
        """Uma varredura completa; quem chama já viu `scan_lock` livre (ou aceita esperar)."""
        async with scan_lock:
            conf = cfgmod.load_config()
            total, groups, removed = await run_in_threadpool(index_library, conf, auto)
            offline, matched = False, 0
            for (_, _), items in list(groups.items())[:MAX_MATCH_GROUPS]:
                rel = items[0][1]
                if not rel.title:
                    continue
                try:
                    cands, _ = await anilist.search(scanner.search_query(rel), per=10)
                except AniListError:
                    offline = True
                    break
                m, score = scanner.best_match(rel.title, cands, rel.season)
                if m:
                    for fid, _ in items:
                        db.set_match(fid, int(m["id"]), locked=False, score=round(score, 3))
                        matched += 1
            unmatched = sum(1 for f in db.files_all()
                            if not f["media_id"] and not cinema_settings.is_cinema_path(f["path"], conf))
            return {"files": total, "matched_now": matched, "unmatched": unmatched,
                    "removed": removed, "offline": offline}

    def library_videos(paths: list[str]) -> tuple:
        return tuple(p for p in scanner.scan_paths(paths) if not scanner.is_incomplete(p))

    async def watch_library() -> None:
        """Scan no boot e, depois, só quando o conjunto de vídeos muda (mtime das pastas como filtro barato)."""
        seen_sig: tuple | None = None
        seen_videos: tuple | None = None
        while True:
            await asyncio.sleep(min(library_watch_secs, BOOT_SCAN_DELAY) if seen_sig is None else library_watch_secs)
            try:
                paths = cfgmod.load_config()["library"]["paths"]
                sig = (tuple(paths), await asyncio.to_thread(scanner.dir_signature, paths))
                if sig == seen_sig:
                    continue
                videos = (tuple(paths), await asyncio.to_thread(library_videos, paths))
                if videos != seen_videos:
                    if scan_lock.locked():       # varredura manual em curso: tenta no próximo ciclo
                        continue
                    await run_library_scan(auto=True)
                seen_sig, seen_videos = sig, videos
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — uma falha não pode matar o vigia
                logging.getLogger("aiyori.library").warning("varredura automática falhou", exc_info=True)

    @app.post("/api/library/scan")
    async def scan():
        if scan_lock.locked():
            raise HTTPException(409, "varredura já em andamento")
        return await run_library_scan()

    @app.get("/api/library")
    async def library():
        entries: dict[int, dict] = {}
        unmatched = []
        conf = cfgmod.load_config()
        for f in db.files_all():
            if cinema_settings.is_cinema_path(f["path"], conf):
                continue
            v = file_view(f)
            if not f["media_id"]:
                unmatched.append(v)
                continue
            e = entries.setdefault(f["media_id"], {"media": db.media_get(f["media_id"]) or {"id": f["media_id"]},
                                                   "files": []})
            e["files"].append(v)
        out = sorted(entries.values(), key=lambda e: scanner.normalize_title(
            ((e["media"].get("title") or {}).get("english") or (e["media"].get("title") or {}).get("romaji") or "")))
        return {"entries": out, "unmatched": unmatched,
                "paths": cfgmod.load_config()["library"]["paths"]}

    @app.post("/api/library/match")
    async def manual_match(body: dict = Body(...)):
        ids = body.get("file_ids") or []
        media_id = body.get("media_id")
        if media_id is not None:
            media_id = int(media_id)
            if not db.media_get(media_id):
                m, _, err = await al_call(anilist.details(media_id))
                if not m:
                    raise HTTPException(400, err or "obra inválida")
        ok = sum(1 for fid in ids if isinstance(fid, str) and db.set_match(fid, media_id, locked=True, score=1.0))
        return {"updated": ok}

    @app.get("/api/continue")
    async def continue_watching():
        out = []
        for row in db.continue_watching():
            f = db.file_get(row["file_id"])
            if not f:
                continue
            out.append((row["updated_at"], {"file": file_view(f),
                                            "media": db.media_get(f["media_id"]) if f["media_id"] else None}))
        for row in db.anime_continue():   # assistido por streaming: não há arquivo, o cartão leva à obra
            m = db.media_get(row["anilist_id"])
            local = [t for t, i in out if i["media"] and i["media"].get("id") == row["anilist_id"]]
            if not m or (local and max(local) >= row["updated_at"]):
                continue
            out = [(t, i) for t, i in out if not (i["media"] and i["media"].get("id") == row["anilist_id"])]
            out.append((row["updated_at"], {"stream": True, "media": m, "file": {
                "id": None, "episode": row["episode"] or None, "position": row["position"], "duration": row["duration"]}}))
        return {"items": [i for _, i in sorted(out, key=lambda x: x[0], reverse=True)]}

    # ---- cache de vídeo preparado ---------------------------------------------
    async def cache_view() -> dict:
        cfg = cfgmod.load_config()
        detected = await run_in_threadpool(mediamod.detect_encoder)
        active = "libx264" if cfg["video_encoder"] == "cpu" else detected
        return {**jobs.stats(), "limit_bytes": cache_limit(), "limit_gb": cfg["media_cache_max_gb"],
                "encoder": mediamod.ENCODER_LABELS[active], "detected": mediamod.ENCODER_LABELS[detected],
                "preference": cfg["video_encoder"],
                "hls_bytes": await run_in_threadpool(hls.size),
                "subs_bytes": await run_in_threadpool(hlsmod.dir_bytes, cfgmod.cache_dir() / "subs")}

    def clear_subs() -> int:
        """Apaga `cache/subs/<fid>` sem uso; as falas originais ficam no banco e são reextraídas sob demanda."""
        root = cfgmod.cache_dir() / "subs"
        freed = 0
        try:
            dirs = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink()]
        except OSError:
            return 0
        for p in dirs:
            with subs_lock:
                busy = subs_busy.get(p.name, 0) > 0
            if busy or hls.for_file(p.name) or jobs.file_in_use(p.name):
                continue
            n = hlsmod.dir_bytes(p)
            shutil.rmtree(p, ignore_errors=True)
            if not p.exists():
                freed += n
        return freed

    @app.get("/api/cache/stats")
    async def cache_stats():
        return await cache_view()

    @app.post("/api/cache/clear")
    async def cache_clear():
        result = await run_in_threadpool(jobs.clear)
        freed_hls = await run_in_threadpool(hls.clear_idle, 60)
        freed_subs = await run_in_threadpool(clear_subs)
        return {**result, "freed_hls": freed_hls, "freed_subs": freed_subs, **(await cache_view())}

    # ---- Arquivo / player -----------------------------------------------------
    _cinema_subs: dict = {"fn": None}

    async def _attach_addon_subs(fid: str, meta: dict):
        fn = _cinema_subs["fn"]
        if fn is not None:
            return await fn(fid, meta)
        return None

    _player = player_routes.register(
        app,
        db=db,
        jobs=jobs,
        hls=hls,
        mediastream=mediastream,
        streams=streams,
        tq=tq,
        ext_player=ext_player,
        discord_rpc=discord_rpc,
        subs_lock=subs_lock,
        subs_busy=subs_busy,
        subs_tried=subs_tried,
        get_file=get_file,
        get_probe=get_probe,
        sidecars=sidecars,
        file_view=file_view,
        cinema_origin=cinema_origin,
        own_engine=own_engine,
        lang_code=lang_code,
        focus_index=focus_index,
        range_response=range_response,
        subtitle_transport=subtitle_transport,
        llm_memo=llm_memo,
        attach_addon_subs=_attach_addon_subs,
        web_dir=WEB_DIR,
        max_at=MAX_AT,
        window_wait=WINDOW_WAIT,
    )
    file_info = _player["file_info"]
    sub_tracks = _player["sub_tracks"]
    auto_aux = _player["auto_aux"]
    pick_tracks = _player["pick_tracks"]
    load_track = _player["load_track"]
    build_cues = _player["build_cues"]
    prewarm = _player["prewarm"]
    start_prepare = _player["start_prepare"]
    job_key = _player["job_key"]

    study_routes.register(
        app,
        db=db,
        jobs=jobs,
        tts=tts,
        streams=streams,
        own_engine=own_engine,
        get_file=get_file,
        cinema_origin=cinema_origin,
        anilist_sync=anilist_sync,
    )

    @app.post("/api/engine/test")
    async def engine_test():
        cfg = cfgmod.load_config()
        target = cfg["translation"]["target"]
        source = "ja" if target.startswith("en") else "en"
        sample = "今日はいい天気ですね。" if source == "ja" else "How have you been lately?"
        own = own_engine(cfg)
        active, label, provider_id = "standalone", own.label, own.provider
        model_id = own.model or default_model(own.provider)
        t0 = time.perf_counter()
        try:
            out = (await own.translate([sample], source, target))[0]
        except EngineError as e:
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            return {"ok": False, "active": active, "provider": provider_id, "model": model_id,
                    "label": label, "latency_ms": latency_ms, "error": str(e)}
        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        return {"ok": True, "active": active, "provider": provider_id, "model": model_id,
                "label": label, "latency_ms": latency_ms, "sample": sample, "translation": out}

    @app.post("/api/ai/local/models")
    async def local_ai_models(body: dict = Body(default={})):
        if not isinstance(body, dict):
            raise HTTPException(400, "corpo inválido")
        cfg = cfgmod.load_config()
        llm = cfg.get("llm") or {}
        raw_url = body.get("url") if "url" in body else body.get("local_ai_url")
        if raw_url is None:
            raw_url = llm.get("local_ai_url") or DEFAULT_LOCAL_AI_URL
        raw_key = body.get("api_key") if "api_key" in body else body.get("local_ai_api_key")
        if body.get("clear_api_key"):
            api_key = ""
        elif raw_key is None or not str(raw_key).strip() or "•" in str(raw_key):
            api_key = str(llm.get("local_ai_api_key") or "").strip()
        else:
            api_key = str(raw_key).strip()
        return await list_local_models(str(raw_url or "").strip(), api_key, transport=llm_transport)

    # ---- Fase 2: provedores de busca (perfis em data/providers) ---------------------
    @app.get("/api/providers")
    async def list_providers():
        return {"providers": registry.list_public(), "templates": TEMPLATES, "drivers": list(DRIVERS),
                "code_providers": providers.available(), "phase": 2}

    @app.post("/api/providers")
    async def add_providers(body: dict | list = Body(...)):
        """Cria/importa um perfil, uma lista de perfis ou {"profiles": [...]}."""
        if isinstance(body, dict) and isinstance(body.get("profiles"), list):
            items = body["profiles"]
        else:
            items = body if isinstance(body, list) else [body]
        if not items or len(items) > 50:
            raise HTTPException(400, "envie de 1 a 50 perfis")
        saved, errors = [], []
        for raw in items:
            try:
                saved.append(provider_public(registry.save(raw)))
            except ValueError as e:
                errors.append({"id": raw.get("id") if isinstance(raw, dict) else None, "error": str(e)})
        if not saved:
            raise HTTPException(400, errors[0]["error"])
        return {"saved": saved, "errors": errors}

    @app.get("/api/providers/catalog")
    async def providers_catalog():
        return {"items": registry.catalog()}

    @app.post("/api/providers/catalog/{cid}/install")
    async def providers_install(cid: str):
        try:
            prof, created = registry.install(cid)
        except KeyError:
            raise HTTPException(404, "item do catálogo não encontrado") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"provider": provider_public(prof), "created": created}

    @app.post("/api/providers/import-url")
    async def providers_import_url(body: dict = Body(...)):
        url = str(body.get("url") or "").strip()
        try:
            check_url(url)               # recusa já aqui: rede local/privada, esquema estranho
            items = await registry.fetch_profiles(url)
            # lista remota nunca habilita rede local: "local": true só vale em perfil criado aqui
            items = [{**it, "local": False} if isinstance(it, dict) else it for it in items]
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except ProviderError as e:
            raise HTTPException(400, f"não foi possível importar: {e}") from e
        return await add_providers(items)

    @app.patch("/api/providers/{pid}")
    async def update_provider(pid: str, patch: dict = Body(...)):
        try:
            return {"provider": provider_public(registry.save({**patch, "id": pid}, update=True))}
        except KeyError:
            raise HTTPException(404, "provedor não encontrado") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/providers/{pid}")
    async def delete_provider(pid: str):
        if not registry.remove(pid):
            raise HTTPException(404, "provedor não encontrado")
        return {"ok": True}

    @app.post("/api/providers/{pid}/test")
    async def test_provider(pid: str, body: dict | None = Body(None)):
        try:
            prov = registry.build(pid)
        except KeyError:
            raise HTTPException(404, "provedor não encontrado") from None
        return await prov.test(str((body or {}).get("query") or "")[:200])

    async def media_full(media_id: int) -> dict:
        m = db.media_get(media_id)
        if not m or "relations" not in m:      # relações (prequel) e sinônimos só vêm no details completo
            fresh, _, err = await al_call(anilist.details(media_id))
            m = fresh or m
            if not m:
                raise HTTPException(503 if err else 404, err or "obra não encontrada")
        return m

    def enabled_providers(provider: str = "") -> list:
        provs = registry.enabled()
        have = {p.id for p in provs}
        provs = provs + plugin_manager.enabled_anime_providers(exclude_ids=have)
        if provider:
            provs = [p for p in provs if p.id in set(provider.split(","))]
        return provs

    release_cache: OrderedDict[str, dict] = OrderedDict()

    def parse_audio_filter(raw: str | None) -> str | None:
        if raw is None or not str(raw).strip():
            return None
        val = str(raw).strip().lower().replace("_", "-")
        if val not in audio_rank.AUDIO_PREFERENCES:
            raise HTTPException(400, "preferência de áudio inválida")
        return val

    def effective_dl_prefs(audio: str | None = None) -> dict:
        cfg = cfgmod.load_config()
        pref = audio if audio is not None else audio_rank.normalize_preference(cfg.get("audio_preference"))
        return {**(cfg.get("downloads") or {}), "audio_preference": pref}

    async def search_providers(provs: list, m: dict, episode: int | None, audio: str | None = None) -> dict:
        prefs = effective_dl_prefs(audio)
        if not provs:
            return {"results": [], "errors": [], "queries": [],
                    "audio_preference": prefs["audio_preference"], "audio_fallback": False}
        out = await provsearch.aggregate(provs, m, episode, prefs)
        for r in out.get("results") or []:
            r.setdefault("source", r.get("provider") or "")
            rid = r.get("release_id")
            if rid:
                release_cache[rid] = r
                release_cache.move_to_end(rid)
        while len(release_cache) > 400:
            release_cache.popitem(last=False)
        return out

    def _release_summary(rel: dict) -> dict:
        ainfo = audio_rank.classify_audio(rel.get("title") or "")
        return {
            "release_id": rel.get("release_id") or "",
            "title": rel.get("title") or "",
            "resolution": rel.get("resolution"),
            "group": rel.get("group"),
            "seeders": rel.get("seeders"),
            "provider": rel.get("provider") or "",
            "source": rel.get("source") or rel.get("provider") or "",
            "audio_badge": rel.get("audio_badge") or ainfo["audio_badge"],
            "audio_tags": rel.get("audio_tags") or ainfo["audio_tags"],
        }

    @app.get("/api/media/{media_id}/sources")
    async def media_sources(media_id: int, episode: int | None = None, provider: str = "", audio: str | None = None):
        audio_opt = parse_audio_filter(audio)
        effective_pref = audio_opt if audio_opt is not None else audio_rank.normalize_preference(
            cfgmod.load_config().get("audio_preference")
        )
        m = await media_full(media_id)
        provs = enabled_providers(provider)
        out, extra = await asyncio.gather(
            search_providers(provs, m, episode, audio_opt),
            anime_sources(m, episode, audio_pref=effective_pref),
        )
        addon_matched = any(
            audio_rank.matches_preference(s.get("audio_tags") or [], effective_pref)
            for g in (extra.get("addons") or [])
            for s in (g.get("streams") or [])
        )
        prov_matched = any(
            audio_rank.matches_preference(r.get("audio_tags") or [], effective_pref)
            for r in (out.get("results") or [])
        )
        has_any = bool(out.get("results")) or any(g.get("streams") for g in (extra.get("addons") or []))
        combined_fallback = bool(effective_pref != "any" and has_any and not (prov_matched or addon_matched))
        return {**out, "providers": len(provs), **extra,
                "audio_preference": effective_pref, "audio_fallback": combined_fallback}

    @app.post("/api/media/{media_id}/watch")
    async def media_watch(media_id: int, body: dict = Body(...)):
        ep = body.get("episode")
        if isinstance(ep, bool) or not isinstance(ep, int) or not 0 <= ep <= 9999:
            raise HTTPException(400, "episódio inválido")
        audio_opt = parse_audio_filter(body.get("audio"))
        release_id = str(body.get("release_id") or "").strip()
        explicit_uri = str(body.get("uri") or body.get("magnet") or body.get("stream_url") or "").strip()
        manual = bool(release_id or explicit_uri)

        if not manual:
            local = db.file_for_episode(media_id, ep)
            if local:
                return {"action": "play", "file_id": local["id"]}

        m = await media_full(media_id)
        provs = enabled_providers(str(body.get("provider") or ""))
        audio_fallback = False

        if manual:
            chosen = release_cache.get(release_id) if release_id else None
            if not chosen and explicit_uri:
                title_raw = str(body.get("title") or m.get("title", {}).get("romaji") or f"Ep {ep}")
                ainfo = audio_rank.classify_audio(title_raw)
                chosen = {
                    "uri": explicit_uri,
                    "provider": str(body.get("provider") or ""),
                    "title": title_raw,
                    "resolution": body.get("resolution"),
                    "group": body.get("group"),
                    "seeders": body.get("seeders"),
                    "release_id": release_id,
                    "audio_badge": ainfo["audio_badge"],
                    "audio_tags": ainfo["audio_tags"],
                }
            elif not chosen and release_id:
                if provs:
                    out = await search_providers(provs, m, ep, audio_opt)
                    chosen = next((r for r in out["results"] if r.get("release_id") == release_id), None)
                if not chosen:
                    raise HTTPException(404, "release não encontrada")
            best = chosen
        else:
            if not provs:
                return {"action": "choose", "reason": "no_providers", "count": 0}
            out = await search_providers(provs, m, ep, audio_opt)
            results = out["results"]
            audio_fallback = bool(out.get("audio_fallback", False))
            if not results:
                return {"action": "choose", "reason": "no_results", "count": 0}
            best = provsearch.pick_best(results, ep, effective_dl_prefs(audio_opt))
            if not best:
                return {"action": "choose", "reason": "no_candidate", "count": len(results)}

        root = download_root(cfgmod.load_config())
        try:
            uri, title, episode, dest, mode = _prepare_download_item(
                {"uri": best["uri"], "provider": best.get("provider") or "", "title": best["title"], "episode": ep,
                 "mode": "auto"}, root, media_id, m)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        try:
            row = await manager.add(uri, title=title, anilist_id=media_id, episode=episode,
                                    dest_dir=dest, mode=mode)
        except Aria2Error as e:
            raise HTTPException(503, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        except OSError as e:
            raise HTTPException(400, f"pasta de downloads inválida: {e.strerror or e}") from e
        ensure_in_library(root)
        return {"action": "download", "item": dl_view(row), "reused": bool(row.get("reused")),
                "release": _release_summary(best), "audio_fallback": audio_fallback}

    # ---- Fase 3: downloads (aria2c) + pipeline pós-download ---------------------------
    def download_keep_dirs(cfg: dict) -> list[Path]:
        return [download_root(cfg), *(Path(p) for p in cfg["library"]["paths"])]

    def download_root(cfg: dict) -> Path:
        folder = (cfg.get("downloads") or {}).get("dir") or ""
        if folder:
            root = Path(folder)
        else:
            paths = cfg["library"]["paths"]
            if paths:
                cand = Path(paths[0])
                stale_appdata = "appdata/local/aiyorihub" in str(cand).replace("\\", "/").lower() and not cand.exists()
                too_long = platform_os.is_windows() and len(str(cand)) > 160
                if stale_appdata or too_long:
                    root = cfgmod.default_downloads_dir()
                else:
                    try:
                        cand.mkdir(parents=True, exist_ok=True)
                        root = cand
                    except OSError:
                        root = cfgmod.default_downloads_dir()
            else:
                root = cfgmod.default_downloads_dir()
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve()

    def ensure_in_library(root: Path) -> None:
        """A pasta de downloads precisa estar na biblioteca, senão a varredura poda os arquivos."""
        conf = cfgmod.load_config()
        paths = conf["library"]["paths"]
        target = root.resolve()
        if cinema_settings.is_cinema_path(target / "_", conf):
            return
        for p in paths:
            try:
                target.relative_to(Path(p).resolve())
                return
            except (ValueError, OSError):
                continue
        cfgmod.save_config({"library": {"paths": [*paths, str(root)]}})

    def safe_name(text: str, limit: int = 80) -> str:
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text or "").strip(" .")[:limit].rstrip(" .") or "Downloads"

    async def default_text_track(fid: str, p: Path) -> str | None:
        cfg = cfgmod.load_config()
        return pick_tracks(await sub_tracks(fid, p), cfg["translation"]["target"], db.choice_get(fid),
                           cfg["subtitles"].get("prefer_embedded", True))[0]

    async def preconvert(paths: list[Path], set_status, done: dict) -> list[str]:
        """Prepara de antemão só os vídeos que exigiriam transcodificação; devolve as falhas."""
        pending, failed = [], []
        for p in paths:
            fid = file_id(p)
            try:
                pr = await get_probe(fid, p)
                if mediamod.play_mode(p, pr) == "transcode":
                    pending.append((fid, p, pr))
            except Exception as e:  # noqa: BLE001 — a conversão é opcional
                failed.append(f"{p.name}: {e}")
        for n, (fid, p, pr) in enumerate(pending):
            set_status("converting", progress=round(n / len(pending), 4), speed_bps=0, **done)
            st = start_prepare(fid, p, pr, None, "transcode")
            while st and st["state"] == "working":
                await asyncio.sleep(0.3)
                st = jobs.status(job_key(fid, None, pr))
                if st:
                    set_status("converting", progress=round((n + st.get("percent", 0) / 100) / len(pending), 4))
            if st and st["state"] == "error":
                failed.append(st["error"])
        return failed

    async def finish_download(row: dict, paths: list[Path], set_status) -> dict:
        """Registra os vídeos baixados, pré-traduz e, se ligado, pré-converte os incompatíveis."""
        result = await register_download(row, paths, set_status)
        if result["status"] == "error" or not cfgmod.load_config()["auto_transcode_after_download"]:
            return result
        failed = await preconvert(paths, set_status, {k: result[k] for k in ("file_path", "file_id")})
        if failed:
            result["error"] = " · ".join(filter(None, [result.get("error"), f"pré-conversão: {failed[0]}"]))
        return {**result, "progress": 1.0}

    async def register_download(row: dict, paths: list[Path], set_status) -> dict:
        """Registra os vídeos já vinculados à obra e pré-traduz a legenda texto (se houver motor)."""
        if not paths:
            return {"status": "error", "error": "nenhum arquivo de vídeo encontrado no download"}
        media_id, want = row["anilist_id"], row["episode_number"]
        tmdb_key, want_season = row.get("tmdb_key"), row.get("season_number")
        primary: tuple[str, Path] | None = None
        for p in paths:
            rel = scanner.parse_path(p)
            ep = want if len(paths) == 1 and want is not None else rel.episode
            sn = want_season if want_season is not None else rel.season
            fid = db.file_upsert(p, {"title": rel.title, "episode": ep, "season": sn,
                                     "group": rel.group, "resolution": rel.resolution})
            if media_id:
                db.set_match(fid, int(media_id), locked=True, score=1.0)
            if tmdb_key:
                db.tmdb_link_file(fid, str(tmdb_key), season=sn, episode=ep)
            if primary is None or (want is not None and ep == want):
                primary = (fid, p)
        fid, p = primary
        done = {"file_path": str(p), "file_id": fid, "error": None}
        cfg = cfgmod.load_config()
        if not cfg["downloads"].get("pretranslate", True):
            return {**done, "status": "downloaded"}
        track = await default_text_track(fid, p)
        if track:   # faixa dupla (original + idioma alvo): pronto na hora, sem IA
            tracks = await sub_tracks(fid, p)
            aux = auto_aux(tracks, track, cfg["translation"]["target"], db.choice_get(fid),
                           cfg["subtitles"].get("prefer_embedded", True))
            if aux not in ("ai", "none"):
                set_status("translating", file_id=fid, file_path=str(p))
                try:
                    res = await build_cues(fid, track, True, None, aux)
                except HTTPException as e:
                    return {**done, "status": "downloaded", "error": f"legendas: {e.detail}"}
                if res["aux_cues"]:
                    return {**done, "status": "ready"}
        if not own_engine(cfg).ready:
            return {**done, "status": "downloaded"}
        track = await default_text_track(fid, p)
        if not track:
            return {**done, "status": "downloaded", "error": "sem faixa de legenda em texto para pré-traduzir"}
        set_status("translating", file_id=fid, file_path=str(p))
        try:
            res = await build_cues(fid, track, True, None)
        except HTTPException as e:
            return {**done, "status": "downloaded", "error": f"pré-tradução: {e.detail}"}
        if res["translated"] and not res["warning"]:
            return {**done, "status": "ready"}
        return {**done, "status": "downloaded", "error": res["warning"]}

    async def resolve_download(url: str):
        return await resolve_source(url, registry.uri_allowed, provider_transport)

    def aria2_alive() -> bool:
        proc = aria2_state["proc"]
        return proc is not None and proc.running

    def judge_for(aid):
        m = db.media_get(aid) if aid else None
        return provmatcher.ActiveWork(m).judge if m else None

    manager = DownloadManager(db, aria2, finish_download, resolver=resolve_download, judge_for=judge_for,
                              alive=None if aria2_rpc is not None else aria2_alive,
                              keep_dirs=lambda: download_keep_dirs(cfgmod.load_config()))
    app.state.downloads = manager

    def dl_view(r: dict) -> dict:
        """Sem caminhos locais nem a URI completa (só o tipo da origem)."""
        hidden = ("dest_dir", "file_path", "source_uri", "gid", "error_detail", "reused")
        return {**{k: v for k, v in r.items() if k not in hidden},
                "source": "magnet" if r["source_uri"].startswith("magnet:") else "link",
                "file_name": Path(r["file_path"]).name if r["file_path"] else ""}

    @app.get("/api/downloaders")
    async def list_downloaders():
        return {"downloaders": downloader_list(), "phase": 3}

    @app.get("/api/tools/aria2/status")
    async def tools_aria2_status():
        return await run_in_threadpool(aria2_status)

    @app.post("/api/tools/aria2/install")
    async def tools_aria2_install(request: Request):
        require_loopback(request)
        return await run_in_threadpool(aria2_inst.start_install)

    @app.get("/api/downloads")
    async def downloads_list():
        rows = manager.items()
        manager.ensure_loop(rows)
        return {"items": [dl_view(r) for r in rows], "active": manager.active_count(rows),
                "aria2": aria2_status()}

    def to_int(v) -> int | None:
        try:
            return None if v in (None, "") else int(v)
        except (TypeError, ValueError):
            raise HTTPException(400, "número inválido") from None

    def _prepare_download_item(body: dict, root: Path, media_id: int | None, media: dict | None,
                               default_mode: str = "auto", tmdb_meta: dict | None = None,
                               season: int | None = None) -> tuple[str, str, int | None, Path, str]:
        """Valida URI (anti-SSRF), resolve chave Torznab e calcula pasta/título seguros."""
        uri = str(body.get("uri") or "").strip()
        if APIKEY_MARK in uri:   # link de indexador Torznab: repõe a apikey só aqui, no servidor
            prov_id = str(body.get("provider") or "")
            prof = registry.get(prov_id)
            apikey = (prof.get("apikey") if prof else "") or plugin_manager.get_apikey(prov_id)
            if not apikey:
                raise ValueError("link do indexador sem provedor/apikey correspondente")
            uri = uri.replace(APIKEY_MARK, quote(apikey, safe=""))
        if not uri or len(uri) > 8000 or not registry.uri_allowed(uri):
            raise ValueError("link de download inválido (aceito: magnet ou http(s) público/de um serviço local cadastrado)")
        mode = body.get("mode") or default_mode
        if mode not in ("auto", "choose"):
            raise ValueError("modo inválido")
        episode = to_int(body.get("episode"))
        t = (media or {}).get("title") or {}
        raw_title = str(body.get("title") or "").strip()
        if not raw_title and uri.startswith("magnet:?"):
            dn = (parse_qs(urlsplit(uri).query).get("dn") or [""])[0].strip()
            raw_title = unquote(dn)
        elif not raw_title and uri.startswith(("http://", "https://")):
            raw_title = Path(unquote(urlsplit(uri).path)).stem
        # sobra ~120 caracteres para o nome do arquivo dentro do limite de caminho do Windows
        if tmdb_meta:
            tname = tmdb_meta.get("title") or tmdb_meta.get("original_title") or raw_title
            if tmdb_meta.get("year") and str(tmdb_meta["year"]) not in tname:
                tname = f"{tname} ({tmdb_meta['year']})"
            folder = safe_name(tname, max(24, min(72, MAX_PATH - len(str(root)) - 135)))
            dest = root / folder / (f"Season {season:02d}" if season is not None else "")
            if season is None:
                dest = root / folder
        else:
            folder = safe_name(t.get("english") or t.get("romaji") or raw_title,
                               max(24, min(80, MAX_PATH - len(str(root)) - 122)))
            dest = root / folder
        return uri, (raw_title or folder)[:300], episode, dest, mode

    def _tmdb_meta_for(raw_key: str | None) -> tuple[str | None, dict | None]:
        k = str(raw_key or "").strip()
        if not k or not re.fullmatch(r"(movie|tv):(tt)?\d+", k):
            return None, None
        return k, db.tmdb_media_get(k)

    @app.post("/api/downloads")
    async def downloads_add(body: dict = Body(...)):
        media_id = to_int(body.get("media_id"))
        media = db.media_get(media_id) if media_id else None
        tmdb_key, tmdb_meta = _tmdb_meta_for(body.get("tmdb_key"))
        season = to_int(body.get("season"))
        root = download_root(cfgmod.load_config())
        try:
            uri, title, episode, dest, mode = _prepare_download_item(
                body, root, media_id, media, tmdb_meta=tmdb_meta, season=season)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        try:
            row = await manager.add(uri, title=title, anilist_id=media_id,
                                    episode=episode, dest_dir=dest, mode=mode,
                                    tmdb_key=tmdb_key, season_number=season)
        except Aria2Error as e:
            raise HTTPException(503, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        except OSError as e:
            raise HTTPException(400, f"pasta de downloads inválida: {e.strerror or e}") from e
        ensure_in_library(root)
        return {"item": dl_view(row), "reused": row.get("reused")}

    @app.post("/api/downloads/batch")
    async def downloads_batch(body: dict = Body(...)):
        """Enfileira vários episódios de uma vez com deduplicação local/fila e validação anti-SSRF por item."""
        items = body.get("items")
        if not isinstance(items, list) or not items or len(items) > 200:
            raise HTTPException(400, "envie de 1 a 200 itens em items")
        media_id = to_int(body.get("media_id"))
        media = db.media_get(media_id) if media_id else None
        tmdb_key, tmdb_meta = _tmdb_meta_for(body.get("tmdb_key"))
        batch_season = to_int(body.get("season"))
        root = download_root(cfgmod.load_config())
        local_eps: set[int] = set()
        if media_id:
            local_eps = {f["episode"] for f in db.files_all()
                         if f.get("media_id") == media_id and f.get("episode") is not None}
        elif tmdb_key:
            local_eps = {l["episode"] for l in db.tmdb_links_for(tmdb_key)
                         if l.get("episode") is not None and (batch_season is None or l.get("season") == batch_season)}
        seen_eps: set[int] = set()
        queued: list[dict] = []
        errors: list[dict] = []
        added = 0
        skipped_local = 0
        skipped_active = 0
        for idx, raw in enumerate(items):
            if not isinstance(raw, dict):
                errors.append({"index": idx, "title": "", "error": "item inválido"})
                continue
            item_season = to_int(raw.get("season")) if raw.get("season") not in (None, "") else batch_season
            try:
                uri, title, episode, dest, mode = _prepare_download_item(
                    raw, root, media_id, media, tmdb_meta=tmdb_meta, season=item_season)
            except (HTTPException, ValueError) as e:
                err_msg = e.detail if isinstance(e, HTTPException) else str(e)
                errors.append({"index": idx, "title": str(raw.get("title") or "")[:120], "error": err_msg})
                continue
            if episode is not None and episode in local_eps:
                skipped_local += 1
                continue
            if episode is not None and episode in seen_eps:
                skipped_active += 1
                continue
            try:
                row = await manager.add(uri, title=title, anilist_id=media_id,
                                        episode=episode, dest_dir=dest, mode=mode,
                                        tmdb_key=tmdb_key, season_number=item_season)
            except Aria2Error as e:
                raise HTTPException(503, str(e)) from e
            except ValueError as e:
                errors.append({"index": idx, "title": title, "error": str(e)})
                continue
            except OSError as e:
                errors.append({"index": idx, "title": title, "error": f"pasta de downloads inválida: {e.strerror or e}"})
                continue
            if row.get("reused") == "active":
                skipped_active += 1
            else:
                added += 1
                queued.append(dl_view(row))
            if episode is not None:
                seen_eps.add(episode)
        if added > 0:
            ensure_in_library(root)
        if added == 0 and skipped_local == 0 and skipped_active == 0 and errors:
            raise HTTPException(400, errors[0]["error"])
        return {"added": added, "skipped_local": skipped_local, "skipped_active": skipped_active,
                "errors": errors, "items": queued}

    @app.post("/api/downloads/clear")
    async def downloads_clear():
        return {"removed": manager.clear()}

    @app.post("/api/downloads/{dl_id}/{action}")
    async def downloads_action(dl_id: str, action: str, body: dict | None = Body(None)):
        acts = {"pause": manager.pause, "resume": manager.resume, "cancel": manager.cancel}
        try:
            if action == "select":
                idx = (body or {}).get("indexes")
                if not isinstance(idx, list):
                    raise ValueError("envie a lista de arquivos (indexes)")
                row = await manager.select(dl_id, idx)
            elif action in acts:
                row = await acts[action](dl_id)
            else:
                raise HTTPException(404, "ação desconhecida")
        except KeyError:
            raise HTTPException(404, "download não encontrado") from None
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e)) from e
        except Aria2Error as e:
            raise HTTPException(503, str(e)) from e
        return {"item": dl_view(row)}

    @app.delete("/api/downloads/{dl_id}")
    async def downloads_remove(dl_id: str):
        try:
            await manager.remove(dl_id)
        except KeyError:
            raise HTTPException(404, "download não encontrado") from None
        return {"ok": True}

    def require_loopback(request: Request) -> None:
        if not netmod.is_local_client(request.client.host if request.client else ""):
            raise HTTPException(403, "Disponível só no computador onde o Hub roda.")

    maintenance_routes.register(
        app,
        db=db,
        jobs=jobs,
        hls=hls,
        streams=streams,
        tts=tts,
        subs_lock=subs_lock,
        subs_busy=subs_busy,
        download_root=download_root,
        require_loopback=require_loopback,
        open_folder=lambda p: open_folder_native(p),
        update_transport=update_transport,
        update_cache=update_cache,
        version=__version__,
    )

    async def cinema_provider_search(meta: dict, season: int | None, episode: int | None) -> dict:
        """Provedores RSS/Torznab do usuário, para um título do Cinemeta (isolado de plugins anime-only)."""
        provs = registry.enabled()
        have = {p.id for p in provs}
        provs = provs + plugin_manager.enabled_cinema_indexers(exclude_ids=have)
        if not provs:
            return {"results": [], "errors": [], "queries": [], "providers": 0}
        out = await media_matcher.aggregate_media(provs, meta, season=season, episode=episode, allow_pack=True)
        return {**out, "providers": len(provs)}

    _cinema_subs["fn"] = cinema_routes.register(
        app, db=db, cfg=cfgmod.load_config, stremio=stremio, streams=streams, manager=manager,
        download_dir=lambda: cinema_settings.download_root(cfgmod.load_config(), download_root), safe_name=safe_name,
        ensure_in_library=lambda root: cinema_settings.adopt_download_dir(root) or ensure_in_library(root), dl_view=dl_view, files_for=_tmdb_files_for,
        require_loopback=require_loopback, provider_sources=cinema_provider_search, tokens=play_tokens,
        anime_dir=lambda: download_root(cfgmod.load_config()), anime_library=ensure_in_library, tmdb=tmdb)
    anime_sources = anime_routes.register(
        app, db=db, cfg=cfgmod.load_config, stremio=stremio, ids=anime_ids, tokens=play_tokens,
        max_tokens=cinema_routes.MAX_TOKENS, require_loopback=require_loopback)

    plugin_routes.register(app, manager=plugin_manager, require_loopback=require_loopback)
    cinema_settings.register(app, db=db, scan_lock=scan_lock, require_loopback=require_loopback,
                             transport=stremio_transport)

    async def search_anime_next(media: dict, next_ep: int) -> list[dict]:
        cands: list[dict] = []
        provs = enabled_providers()
        if provs:
            agg = await provsearch.aggregate(provs, media, next_ep, cfgmod.load_config().get("downloads"))
            for item in agg.get("results") or []:
                uri = str(item.get("uri") or "").strip()
                if not uri:
                    continue
                if APIKEY_MARK in uri:
                    prov_id = str(item.get("provider") or "")
                    prof = registry.get(prov_id)
                    apikey = (prof.get("apikey") if prof else "") or plugin_manager.get_apikey(prov_id)
                    if not apikey:
                        continue
                    uri = uri.replace(APIKEY_MARK, quote(apikey, safe=""))
                if not registry.uri_allowed(uri):
                    continue
                cands.append({
                    "uri": uri,
                    "title": item.get("title") or "",
                    "filename": item.get("title") or "",
                    "group": item.get("group") or "",
                    "resolution": item.get("resolution") or "",
                    "seeders": item.get("seeders") or 0,
                    "episode": item.get("episode"),
                    "is_batch": bool(item.get("is_batch")),
                    "match": (item.get("extra") or {}).get("match") or 0.0,
                    "is_cinema": False,
                })
        extra = await anime_sources(media, next_ep)
        for grp in extra.get("addons") or []:
            for v in grp.get("streams") or []:
                tok = play_tokens.get(v.get("token") or "")
                if not tok:
                    continue
                s = tok["stream"]
                if s["kind"] == "torrent":
                    uri = magnet_for(s, tok["title"])
                    file_idx = s.get("fileIdx")
                elif s["kind"] == "http" and not s.get("headers"):
                    try:
                        await asyncio.to_thread(check_url, s["url"], False, stremio.transport is None)
                    except ValueError:
                        continue
                    uri = s["url"]
                    file_idx = None
                else:
                    continue
                tags = stream_tags.classify(s)
                cands.append({
                    "uri": uri,
                    "kind": s["kind"],
                    "title": s.get("title") or "",
                    "filename": s.get("filename") or s.get("title") or "",
                    "resolution": tags.get("quality") or "",
                    "audio": tags.get("audio") or [],
                    "episode": next_ep,
                    "is_batch": False,
                    "file_idx": file_idx,
                    "seeders": 1 if s["kind"] == "torrent" else 0,
                    "is_cinema": False,
                })
        return cands

    async def search_cinema_next(vid_base: str, season: int, next_ep: int) -> list[dict]:
        cands: list[dict] = []
        vid = f"{vid_base}:{season}:{next_ep}"
        answers = await stremio.streams("series", vid)
        title_base = f"{vid_base} S{season:02d}E{next_ep:02d}"
        for grp in answers:
            for s in cinema_settings.sort_streams(grp.get("streams") or [], cfgmod.load_config()["cinema"]):
                if s["kind"] == "torrent":
                    uri = magnet_for(s, title_base)
                    file_idx = s.get("fileIdx")
                elif s["kind"] == "http" and not s.get("headers"):
                    try:
                        await asyncio.to_thread(check_url, s["url"], False, stremio.transport is None)
                    except ValueError:
                        continue
                    uri = s["url"]
                    file_idx = None
                else:
                    continue
                raw_name = s.get("filename") or s.get("title") or ""
                mr = media_matcher.parse_media_release(raw_name)
                if mr.is_pack or (mr.episode is not None and mr.episode != next_ep):
                    continue
                tags = stream_tags.classify(s)
                cands.append({
                    "uri": uri,
                    "kind": s["kind"],
                    "title": s.get("title") or "",
                    "filename": raw_name,
                    "group": mr.group or "",
                    "resolution": mr.quality or tags.get("quality") or "",
                    "audio": tags.get("audio") or [],
                    "episode": next_ep,
                    "is_batch": False,
                    "file_idx": file_idx,
                    "seeders": 1 if s["kind"] == "torrent" else 0,
                    "is_cinema": True,
                })
        return cands

    auto_next = app.state.auto_next = AutoNextManager(
        db=db,
        cfg_loader=cfgmod.load_config,
        manager=manager,
        streams=streams,
        prewarm=prewarm,
        search_anime_next=search_anime_next,
        search_cinema_next=search_cinema_next,
        anime_download_root=download_root,
        cinema_download_root=lambda c: cinema_settings.download_root(c, download_root),
        ensure_in_library=ensure_in_library,
        cinema_adopt_dir=lambda root: cinema_settings.adopt_download_dir(root) or ensure_in_library(root),
    )
    manager.on_complete = auto_next.on_download_complete

    @app.post("/api/player/auto-next/trigger")
    async def auto_next_trigger(body: dict = Body(...)):
        fid = str(body.get("file_id") or "")
        get_file(fid)
        try:
            progress = float(body.get("progress") or 0.0)
            buffered_ahead = float(body.get("buffered_ahead") or 0.0)
        except (TypeError, ValueError):
            raise HTTPException(400, "progresso inválido") from None
        target = str(body.get("target") or "")
        opts = {
            "caps": str(body.get("caps") or "")[:100],
            "audio_pref": str(body.get("audio_pref") or ""),
            "target": target if target in LANG_NAMES else "",
        }
        return await auto_next.trigger(fid, progress, buffered_ahead=buffered_ahead, prewarm_opts=opts)

    @app.get("/api/player/auto-next/status")
    async def auto_next_status(file_id: str = ""):
        return auto_next.view(file_id)

    @app.post("/api/player/auto-next/stall")
    async def auto_next_stall(body: dict = Body(...)):
        fid = str(body.get("file_id") or "")
        get_file(fid)
        return await auto_next.set_stall(fid, bool(body.get("stalled")))

    @app.post("/api/player/auto-next/cancel")
    async def auto_next_cancel(file_id: str = ""):
        return await auto_next.cancel(file_id)

    # ------------------------------------------------------------ Modo Celular (Wi-Fi local)
    def pair_cookie(resp: Response) -> Response:
        resp.set_cookie(netmod.COOKIE, pairing.session_value(), max_age=netmod.COOKIE_MAX_AGE,
                        httponly=True, samesite="lax", path="/")
        return resp

    def pair_url() -> str:
        ips = netmod.lan_ips()
        port = getattr(app.state, "port", None) or cfgmod.load_config().get("port") or cfgmod.HUB_PORT
        return f"http://{ips[0] if ips else '127.0.0.1'}:{port}/pair?token={pairing.load()['token']}"

    def https_pair_url() -> str:
        base = str(cfgmod.load_config().get("lan_https_url") or "").rstrip("/")
        return f"{base}/pair?token={pairing.load()['token']}" if base else ""

    @app.get("/pair")
    async def pair_get(token: str = "", erro: str = ""):
        if token:
            if pairing.check_token(token):
                return pair_cookie(Response(status_code=303, headers={"Location": "/#/library"}))
            return Response(status_code=303, headers={"Location": "/pair?erro=1"})
        return HTMLResponse(render_pair_page(cfgmod.load_config().get("ui_language"), bool(erro)))

    @app.post("/pair")
    async def pair_post(request: Request):
        from urllib.parse import parse_qs
        body = (await request.body())[:2048].decode("utf-8", "replace")
        pin = (parse_qs(body).get("pin") or [""])[0]
        client = request.client.host if request.client else ""
        if pairing.check_pin(client, pin):
            return pair_cookie(Response(status_code=303, headers={"Location": "/#/library"}))
        return Response(status_code=303, headers={"Location": "/pair?erro=1"})

    @app.get("/api/network/info")
    async def network_info(request: Request):
        cfg = cfgmod.load_config()
        enabled = bool(cfg.get("lan_enabled"))
        bind = getattr(app.state, "bind_host", "127.0.0.1")
        listening = bind == "0.0.0.0"
        local = netmod.is_local_client(request.client.host if request.client else "")
        ips = await run_in_threadpool(netmod.lan_ips)
        port = getattr(app.state, "port", None) or cfg.get("port") or cfgmod.HUB_PORT
        out = {"lan_enabled": enabled, "bind_host": bind, "listening_host": bind, "listening_lan": listening,
               "restart_required": enabled != listening, "ips": ips, "port": port,
               "base_url": f"http://{ips[0]}:{port}/" if ips else "", "local": local,
               "firewall_cmd": f'netsh advfirewall firewall add rule name="Aiyori Hub" dir=in action=allow protocol=TCP localport={port}',
               "firewall_hint": f"Se o celular não abrir, libere a porta TCP {port} (rede privada) "
                                "no Firewall do Windows e use a mesma rede Wi-Fi."}
        out["https_url"] = cfg.get("lan_https_url") or ""
        if local:
            tok = pairing.load()["token"]
            out["https_pair_url"] = https_pair_url()
            out.update(pair_url=pair_url() if ips else "", pin=pairing.load()["pin"],
                       lan_urls=[f"http://{ip}:{port}/pair?token={tok}" for ip in ips])
        return out

    @app.get("/api/network/qr")
    async def network_qr(mode: str = "lan"):
        url = https_pair_url() if mode == "https" else pair_url()
        if not url:
            raise HTTPException(404, "endereço HTTPS não configurado")
        svg = await run_in_threadpool(netmod.qr_svg, url)
        return Response(svg, media_type="image/svg+xml")

    @app.post("/api/network/rotate-token")
    async def network_rotate():
        pairing.rotate()
        return {"ok": True, "pin": pairing.load()["pin"]}

    offline_routes.register(
        app,
        db=db,
        offline=offline,
        tq=tq,
        get_file=get_file,
        get_probe=get_probe,
        sub_tracks=sub_tracks,
        pick_tracks=pick_tracks,
        load_track=load_track,
        build_cues=build_cues,
        own_engine=own_engine,
        file_info=file_info,
        range_response=range_response,
    )

    @app.exception_handler(HTTPException)
    async def http_error(_req: Request, exc: HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.get("/manifest.json")
    async def pwa_manifest():
        return FileResponse(WEB_DIR / "manifest.json", media_type="application/manifest+json")

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app


def range_response(path: Path, range_header: str | None) -> Response:
    size = path.stat().st_size
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.suffix.lower() == ".mkv":
        ctype = "video/x-matroska"
    try:
        rng = mediamod.parse_range(range_header, size)
    except ValueError:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    if rng is None:
        return FileResponse(path, media_type=ctype, headers={"Accept-Ranges": "bytes"})
    start, end = rng

    def chunks(chunk: int = 1 << 20):
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                data = fh.read(min(chunk, left))
                if not data:
                    break
                left -= len(data)
                yield data

    return StreamingResponse(chunks(), status_code=206, media_type=ctype, headers={
        "Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1)})


def open_folder_native(path: Path) -> None:
    """Abre a pasta no gerenciador de arquivos do sistema (somente chamadas loopback)."""
    if not platform_os.open_folder(path):
        raise OSError(f"não foi possível abrir a pasta: {path}")


def _launch_browser(url: str, app_exe: str = "") -> None:
    if platform_os.is_headless():
        return
    import webbrowser

    if app_exe and Path(app_exe).is_file():
        try:
            subprocess.Popen([app_exe, f"--app={url}"], **platform_os.subprocess_kwargs())
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> None:
    import argparse
    import threading

    import uvicorn

    cfg = cfgmod.load_config()
    env_port = (os.environ.get("AIYORI_HUB_PORT") or "").strip()
    default_port = int(env_port) if env_port.isdigit() and 1 <= int(env_port) <= 65535 else int(cfg.get("port") or cfgmod.HUB_PORT)
    env_host = (os.environ.get("AIYORI_HUB_HOST") or "").strip()
    ap = argparse.ArgumentParser(description="Aiyori Hub")
    ap.add_argument("--port", type=int, default=default_port)
    ap.add_argument("--host", default=env_host)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser-app", default="")
    ap.add_argument("--sidecar", action="store_true", help="Executa em modo sidecar (Tauri v2)")
    ap.add_argument("--parent-pid", type=int, default=None)
    ap.add_argument("--log-file", default="")
    args = ap.parse_args()
    if args.sidecar:
        from . import sidecar

        raise SystemExit(
            sidecar.run_sidecar(
                host=args.host or env_host or "127.0.0.1",
                port=args.port,
                parent_pid=args.parent_pid,
                log_file=Path(args.log_file) if args.log_file else None,
            )
        )
    url = f"http://127.0.0.1:{args.port}/"
    host = args.host or env_host or ("0.0.0.0" if cfg.get("lan_enabled") else "127.0.0.1")
    if host == "0.0.0.0":
        ips = netmod.lan_ips()
        print(f"[Aiyori Hub] Modo Celular ativo: http://{ips[0] if ips else '<IP da rede>'}:{args.port}/ "
              "(pareie pelo QR em Configurações)")
    if not args.no_browser and not platform_os.is_headless():
        threading.Timer(1.2, lambda: _launch_browser(url, args.browser_app)).start()
    app = create_app()
    app.state.bind_host = host
    app.state.port = args.port
    uvicorn.run(app, host=host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
