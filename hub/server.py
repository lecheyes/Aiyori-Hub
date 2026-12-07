"""FastAPI do Aiyori Hub: API REST /api/*, streaming com Range e o SPA de web/."""
from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__, downloaders, providers
from . import config as cfgmod
from . import external_player as extmod
from . import hls as hlsmod
from . import maintenance
from . import media as mediamod
from . import network as netmod
from . import paths as pathmod
from . import scanner
from . import subtitles as submod
from . import tts as ttsmod
from .tts_voices import list_catalog as tts_catalog
from .tts_voices import normalize_lang as tts_lang
from .anilist import (
    DISCOVER_FORMATS,
    DISCOVER_SEASONS,
    DISCOVER_SORTS,
    DISCOVER_STATUSES,
    AniList,
    AniListError,
)
from .anizip import AniZip
from .db import Database, file_id
from .imghosts import csp_img_src, safe_img
from .downloaders.aria2 import INSTALL_HINT, Aria2Error, Aria2Process, Aria2RPC, find_aria2
from .downloaders.pipeline import DownloadManager
from .downloaders.torrent import MAX_PATH, resolve_source
from .providers import ProviderError
from .providers import search as provsearch
from .providers.base import check_url
from .providers.drivers import APIKEY_MARK, DRIVERS, TEMPLATES
from .providers.registry import ProviderRegistry
from .providers.registry import public as provider_public
from .standalone_engine import LANG_NAMES, PROVIDERS, EngineError, StandaloneEngine, default_model, valid_model

WEB_DIR = pathmod.web_dir()
MAX_MATCH_GROUPS = 60
SIDE_SUB_EXT = (".ass", ".ssa", ".srt", ".vtt")

CSP = (f"default-src 'self'; script-src 'self'; style-src 'self'; {csp_img_src()}; "
       "media-src 'self' blob:; connect-src 'self'; font-src 'self'; object-src 'none'; "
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


def anki_field(text) -> str:
    """Campo TSV do Anki: sem tab/quebra de linha; aspas no padrão CSV."""
    s = re.sub(r"\s*[\r\n]+\s*", " / ", str(text or "")).replace("\t", " ").strip()
    return f'"{s.replace(chr(34), chr(34) * 2)}"' if '"' in s else s


def notebook_markdown(items: list[dict]) -> str:
    """Caderno → Markdown legível (um bloco por item)."""
    def one(s) -> str:
        return re.sub(r"\s*[\r\n]+\s*", " ", str(s or "")).strip()
    out = ["# Caderno — Aiyori Hub", ""]
    for it in items:
        term = one(it.get("termo") or it.get("frase"))
        if not term:
            continue
        out.append(f"## {term}")
        for label, key in (("Tradução", "traducao"), ("Pronúncia", "pronunciacao"), ("Literal", "literal"),
                           ("Nota", "nota"), ("Exemplo", "exemplo"), ("Exemplo (tradução)", "exemplo_traducao"),
                           ("Frase", "frase"), ("Frase (tradução)", "traducao_frase"), ("Momento", "tempo")):
            if it.get(key) and (key != "frase" or one(it[key]) != term):
                out.append(f"- **{label}:** {one(it[key])}")
        out.append("")
    return "\n".join(out)


def glossary_csv(items: list[dict]) -> str:
    """Glossário → CSV UTF-8 (BOM p/ o Excel): original, tradução, nota."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["source_term", "target_term", "note"])
    for g in items:
        w.writerow([g["source_term"], g["target_term"], g.get("note") or ""])
    return "﻿" + buf.getvalue()


def parse_glossary_csv(text: str) -> list[tuple[str, str, str]]:
    """CSV (vírgula, ponto e vírgula ou tab) → [(origem, tradução, nota)]; ignora cabeçalho e linhas incompletas."""
    import csv
    import io
    text = text.lstrip("﻿")
    first = text.split("\n", 1)[0]
    delim = max(",;\t", key=first.count) if any(d in first for d in ",;\t") else ","
    rows = []
    for r in csv.reader(io.StringIO(text), delimiter=delim):
        r = [c.strip() for c in r]
        if len(r) < 2 or not r[0] or not r[1]:
            continue
        if not rows and r[0].lower() in ("source_term", "original", "termo", "source") and r[1].lower() in (
                "target_term", "traducao", "tradução", "target", "translation"):
            continue
        rows.append((r[0][:200], r[1][:200], (r[2] if len(r) > 2 else "")[:500]))
    return rows


def anki_tsv(items: list[dict]) -> str:
    """Caderno → TSV UTF-8 importável no Anki (Termo, Explicação, Contexto, Tags)."""
    lines = ["#separator:tab", "#html:false", "#columns:Termo\tExplicação\tContexto\tTags", "#tags column:4"]
    for it in items:
        term = it.get("termo") or it.get("frase") or ""
        expl = " — ".join(x for x in (
            it.get("traducao"), f"[{it['pronunciacao']}]" if it.get("pronunciacao") else "",
            f"literal: {it['literal']}" if it.get("literal") else "", it.get("nota"),
            f"ex.: {it['exemplo']}" + (f" = {it['exemplo_traducao']}" if it.get("exemplo_traducao") else "")
            if it.get("exemplo") else "") if x)
        ctx = " — ".join(x for x in (it.get("frase") if it.get("frase") != term else "",
                                     it.get("traducao_frase"), it.get("tempo")) if x)
        work = re.sub(r"[^\w-]+", "_", it.get("titulo") or "").strip("_")[:60]
        tags = " ".join(x for x in ("aiyori", work, re.sub(r"[^\w-]+", "", it.get("idioma_origem") or "")) if x)
        lines.append("\t".join(anki_field(x) for x in (term, expl, ctx, tags)))
    return "\n".join(lines) + "\n"


def create_app(anilist_transport: httpx.AsyncBaseTransport | None = None,
               allowed_hosts: list[str] | None = None,
               llm_transport: httpx.AsyncBaseTransport | None = None,
               provider_transport: httpx.AsyncBaseTransport | None = None,
               aria2_rpc: Aria2RPC | None = None,
               subtitle_transport: httpx.AsyncBaseTransport | None = None,
               anizip_transport: httpx.AsyncBaseTransport | None = None,
               tts_service: ttsmod.TTSService | None = None,
               update_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    db = Database(cfgmod.data_dir() / "hub.db")
    update_cache: dict = {}
    cfgmod.ensure_default_library()      # pega-e-usa: data/downloads vira a pasta padrão na 1ª execução
    registry = ProviderRegistry(cfgmod.data_dir() / "providers", transport=provider_transport)
    aria2_state: dict = {"proc": None}
    aria2_lock = asyncio.Lock()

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
            proc = aria2_state["proc"] = Aria2Process(exe, cfgmod.data_dir() / "aria2")
            return await proc.start()

    def aria2_status() -> dict:
        proc = aria2_state["proc"]
        available = aria2_rpc is not None or find_aria2() is not None
        return {"available": available, "running": aria2_rpc is not None or bool(proc and proc.running),
                "hint": "" if available else INSTALL_HINT}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        manager.ensure_loop()
        await run_in_threadpool(jobs.enforce_limit)
        await run_in_threadpool(hls.wipe)
        warmup_task: asyncio.Task | None = None
        if anilist_transport is None:
            async def _warmup():
                try:
                    await asyncio.sleep(1.5)
                    now = datetime.now(timezone.utc)
                    await anilist.schedule(now.year, now.month)
                except (asyncio.CancelledError, AniListError, Exception):  # noqa: BLE001
                    pass
            warmup_task = asyncio.create_task(_warmup())
        yield
        if warmup_task and not warmup_task.done():
            warmup_task.cancel()
            try:
                await warmup_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await anilist.close()
        await manager.close()
        jobs.close()
        hls.close()
        tts.close()
        ext_player.close()
        if aria2_state["proc"]:
            await aria2_state["proc"].stop()
        db.close()

    app = FastAPI(title="Aiyori Hub", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    anilist = AniList(db, transport=anilist_transport)
    anizip = AniZip(transport=anizip_transport)
    def cache_limit() -> int:
        try:
            return int(float(cfgmod.load_config()["media_cache_max_gb"]) * 1024 ** 3)
        except (TypeError, ValueError, OverflowError):
            return 0

    jobs = mediamod.PrepareJobs(cfgmod.cache_dir() / "play",
                                preference=lambda: cfgmod.load_config()["video_encoder"], limit_bytes=cache_limit)
    hls = hlsmod.HlsSessions(cfgmod.cache_dir() / "hls", preference=lambda: cfgmod.load_config()["video_encoder"])
    tts = tts_service or ttsmod.TTSService(cfgmod.cache_dir() / "tts", cfgmod.data_dir() / "models" / "kokoro",
                                           cfgmod.load_config)
    ext_player = extmod.ExternalPlayerManager(db, cfgmod.cache_dir() / "ext_subs")
    probes: dict[str, tuple[float, mediamod.Probe]] = {}
    scan_lock = asyncio.Lock()
    app.state.db = db
    app.state.jobs = jobs
    app.state.hls = hls
    app.state.tts = tts
    app.state.ext_player = ext_player

    pairing = netmod.Pairing(cfgmod.data_dir() / "lan_pairing.json")
    app.state.pairing = pairing
    app.state.bind_host = "127.0.0.1"          # main() troca para 0.0.0.0 com lan_enabled
    base_hosts = {h.lower() for h in (allowed_hosts or ["127.0.0.1", "localhost", "testserver"])} | {"::1"}
    lan_host_cache: dict = {"at": 0.0, "ips": set()}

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
        if not cfgmod.load_config().get("lan_enabled"):
            return False
        now = time.monotonic()
        if now - lan_host_cache["at"] > 5.0:
            # nunca "*": loopback é livre, então um Host arbitrário abriria espaço p/ DNS rebinding
            lan_host_cache["ips"] = {ip.lower() for ip in netmod.lan_ips()}
            lan_host_cache["at"] = now
        return hostname in lan_host_cache["ips"]

    LAN_OPEN = ("/pair", "/styles.css", "/fonts/", "/logo.png", "/favicon.ico", "/manifest.json", "/icon-192.png", "/icon-512.png")
    LAN_LOCAL_ONLY = ("/api/network/qr", "/api/network/rotate-token", "/api/system/", "/api/tts/kokoro/install", "/api/player/external/",
                      "/api/backup/", "/api/storage/")

    @app.middleware("http")
    async def lan_guard(request: Request, call_next):
        """Loopback livre; LAN só com lan_enabled + cookie de pareamento; admin só no computador."""
        client = request.client.host if request.client else ""
        if netmod.is_local_client(client):
            return await call_next(request)
        path = request.url.path
        if not cfgmod.load_config().get("lan_enabled"):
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

    llm_memo: OrderedDict = OrderedDict()

    def own_engine(cfg: dict) -> StandaloneEngine:
        llm = cfg["llm"]
        provider = llm.get("provider") if llm.get("provider") in PROVIDERS else "gemini"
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
        f = db.file_get(fid)
        if not f:
            raise HTTPException(404, "arquivo desconhecido")
        p = Path(f["path"])
        if not p.is_file():
            raise HTTPException(404, "arquivo não encontrado no disco")
        return f, p

    async def get_probe(fid: str, p: Path) -> mediamod.Probe:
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

    # ---- status / config ------------------------------------------------------
    @app.get("/api/status")
    async def status():
        cfg = cfgmod.load_config()
        own = own_engine(cfg)
        engine = {"active": "standalone", "ready": own.ready, "label": own.label}
        return {"app": "Aiyori Hub", "version": __version__, "engine": engine,
                "providers": [provider_public(p) for p in registry.profiles()],
                "downloaders": downloader_list()}

    def downloader_list() -> list[dict]:
        return [*downloaders.available(), {"id": "aria2", "name": "aria2c", **aria2_status()}]

    def public_cfg(cfg: dict) -> dict:
        out = {**cfg}
        llm = cfg["llm"]
        own = own_engine(cfg)
        keys, models = llm.get("keys") or {}, llm.get("models") or {}
        # lista branca: nenhuma chave de API sai do servidor, só o indicador de que existe
        out["llm"] = {"provider": own.provider, "model": own.model, "has_api_key": own.ready,
                      "providers": [{"id": pid, "label": p["label"], "default_model": default_model(pid),
                                     "model": models.get(pid) or "", "has_api_key": bool(keys.get(pid))}
                                    for pid, p in PROVIDERS.items()]}
        subs = cfg.get("subtitles") or {}
        out["subtitles"] = {"prefer_embedded": bool(subs.get("prefer_embedded", True)),
                            "providers": [{"id": pid, "label": sp["label"], "has_key": bool(subs.get(sp["key"]))}
                                          for pid, sp in submod.PROVIDERS.items()]}
        return out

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
        """Converte {provider, api_key, model, clear_api_key} no formato salvo (por provedor)."""
        if "llm" not in patch:
            return
        raw = patch["llm"]
        if not isinstance(raw, dict):
            raise HTTPException(400, "configuração do provedor inválida")
        provider = raw.get("provider") or own_engine(cfgmod.load_config()).provider
        if provider not in PROVIDERS:
            raise HTTPException(400, "provedor desconhecido")
        out: dict = {"provider": provider}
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

    @app.post("/api/config")
    async def set_config(patch: dict = Body(...)):
        for k in ("port", "host", *cfgmod.LEGACY_KEYS):   # chaves da ponte removida: ignoradas
            patch.pop(k, None)
        if "lan_enabled" in patch:
            patch["lan_enabled"] = bool(patch["lan_enabled"])
        if "downloads" in patch:
            dl = patch["downloads"]
            if not isinstance(dl, dict):
                raise HTTPException(400, "configuração de downloads inválida")
            folder = str(dl.get("dir") or "").strip()
            if folder and not Path(folder).is_absolute():
                raise HTTPException(400, "A pasta de downloads precisa ser um caminho completo (ex.: D:\\Animes).")
            patch["downloads"] = {"dir": folder, "pretranslate": bool(dl.get("pretranslate", True))}
        video_patch(patch)
        subs_patch(patch)
        llm_patch(patch)
        player_patch(patch)
        tts_patch(patch)
        external_player_patch(patch)
        saved = cfgmod.save_config(patch)
        if "media_cache_max_gb" in patch:
            await run_in_threadpool(jobs.enforce_limit)
        return {**public_cfg(saved), "is_local": True}         # só o próprio computador faz POST

    PLAYER_CHOICES = {"skip_mode": ("off", "button", "auto"), "visual_profile": ("original", "sharp", "vivid", "soft"),
                      "sub_display": ("single", "dual"), "audio_pref": ("original", "dub")}
    PLAYER_FLAGS = ("student_mode", "invert", "auto_play", "auto_next", "sub_blur_aux", "migrated")
    ACCENTS = ("sapphire", "violet", "emerald", "rose", "amber")
    THEMES = ("aiyori", "dark", "light")
    UI_LANGUAGES = ("pt-BR", "en", "es", "ja")

    def player_patch(patch: dict) -> None:
        if "onboardingCompleted" in patch:
            patch["onboardingCompleted"] = bool(patch["onboardingCompleted"])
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
        if "auto_transcode_after_download" in patch:
            patch["auto_transcode_after_download"] = bool(patch["auto_transcode_after_download"])
        if "preprepare_next_episode" in patch:
            patch["preprepare_next_episode"] = bool(patch["preprepare_next_episode"])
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
        return {"media": m, "files": files, "offline": bool(err)}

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
        total = m.get("episodes") or max([*zip_eps, *streaming, *local, 0])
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

    # ---- Biblioteca -----------------------------------------------------------
    @app.post("/api/library/scan")
    async def scan():
        if scan_lock.locked():
            raise HTTPException(409, "varredura já em andamento")
        async with scan_lock:
            paths = cfgmod.load_config()["library"]["paths"]
            found = await run_in_threadpool(scanner.scan_paths, paths)
            groups: dict[tuple, list[tuple[str, scanner.Release]]] = {}
            keep = set()
            for p in found:
                rel = scanner.parse_path(p)
                fid = db.file_upsert(p, {"title": rel.title, "episode": rel.episode, "season": rel.season,
                                         "group": rel.group, "resolution": rel.resolution})
                keep.add(fid)
                f = db.file_get(fid)
                if not f["locked"] and not f["media_id"]:
                    groups.setdefault((scanner.normalize_title(rel.title), rel.season), []).append((fid, rel))
            removed = db.files_prune(keep)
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
            total = len(found)
            unmatched = sum(1 for f in db.files_all() if not f["media_id"])
            return {"files": total, "matched_now": matched, "unmatched": unmatched,
                    "removed": removed, "offline": offline}

    @app.get("/api/library")
    async def library():
        entries: dict[int, dict] = {}
        unmatched = []
        for f in db.files_all():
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
            out.append({"file": file_view(f), "media": db.media_get(f["media_id"]) if f["media_id"] else None})
        return {"items": out}

    # ---- cache de vídeo preparado ---------------------------------------------
    async def cache_view() -> dict:
        cfg = cfgmod.load_config()
        detected = await run_in_threadpool(mediamod.detect_encoder)
        active = "libx264" if cfg["video_encoder"] == "cpu" else detected
        return {**jobs.stats(), "limit_bytes": cache_limit(), "limit_gb": cfg["media_cache_max_gb"],
                "encoder": mediamod.ENCODER_LABELS[active], "detected": mediamod.ENCODER_LABELS[detected],
                "preference": cfg["video_encoder"]}

    @app.get("/api/cache/stats")
    async def cache_stats():
        return await cache_view()

    @app.post("/api/cache/clear")
    async def cache_clear():
        result = await run_in_threadpool(jobs.clear)
        return {**result, **(await cache_view())}

    # ---- Arquivo / player -----------------------------------------------------
    @app.get("/api/files/{fid}")
    async def file_info(fid: str):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        cfg = cfgmod.load_config()
        subs = await sub_tracks(fid, p)
        target = cfg["translation"]["target"]
        original, aux = pick_tracks(subs, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
        audio = [{"index": a.index, "label": a.title or a.lang or f"Áudio {a.index}", "lang": a.lang,
                  "codec": a.codec, "default": a.default} for a in pr.audio]
        return {"file": file_view(f), "duration": pr.duration, "subtitles": subs, "audio": audio,
                "chapters": pr.chapters, "queue": await run_in_threadpool(episode_queue, f),   # stats em disco lento
                "mode": mediamod.play_mode(p, pr),
                "media": db.media_get(f["media_id"]) if f["media_id"] else None,
                "target": target, "original": original, "aux": aux,
                "subtitle_providers": sub_client().enabled()}

    def episode_queue(cur: dict) -> list[dict]:
        """Arquivos locais da mesma obra, um por episódio (o atual e o mesmo grupo têm preferência)."""
        same = db.files_siblings(cur["media_id"], cur["parsed_title"])
        same.sort(key=lambda f: (f["id"] != cur["id"], f["grp"] != cur["grp"], Path(f["path"]).name))
        picked: dict = {}
        for f in same:
            key = (f["season"] or 0, f["episode"]) if f["episode"] is not None else f["id"]
            if key not in picked and (f["id"] == cur["id"] or Path(f["path"]).is_file()):
                picked[key] = f
        rows = sorted(picked.values(), key=lambda f: (f["season"] or 0, f["episode"] if f["episode"] is not None else 1e9,
                                                      Path(f["path"]).name))
        def watched(f: dict) -> bool:
            pg = db.progress_get(f["id"]) or {}
            dur, pos = pg.get("duration") or 0, pg.get("position") or 0
            return dur > 0 and pos / dur >= 0.9
        return [{"id": f["id"], "episode": f["episode"], "season": f["season"], "name": Path(f["path"]).name,
                 "current": f["id"] == cur["id"], "watched": watched(f)} for f in rows]

    # ---- trilhas de legenda: embutida (s), arquivo ao lado (x), pronta/upload (u) --------
    async def sub_tracks(fid: str, p: Path) -> list[dict]:
        pr = await get_probe(fid, p)
        out = [{"key": f"s{t.index}", "label": t.title or t.lang or "", "lang": t.lang,
                "code": lang_code(t.lang, ""), "codec": t.codec, "text": t.text, "default": t.default,
                "kind": "embedded"} for t in pr.subtitles]
        for i, sc in enumerate(sidecars(p)):
            parts = sc.stem.split(".")
            lang = parts[-1] if len(parts) > 1 and len(parts[-1]) <= 5 else ""
            out.append({"key": f"x{i}", "label": sc.name, "lang": lang, "code": lang_code(lang, ""),
                        "codec": sc.suffix[1:].lower(), "text": True, "default": False, "kind": "sidecar"})
        for s in db.sub_list(fid):
            kind = "upload" if s["source"] == "upload" else "external"
            out.append({"key": f"u{s['id']}", "label": s['label'],
                        "lang": s["lang"] or "", "code": s["lang"] or "", "codec": "srt", "text": True,
                        "default": False, "kind": kind})
        return out

    def auto_aux(tracks: list[dict], orig: str | None, target: str, choice: dict, prefer: bool) -> str:
        """Trilha de tradução: escolha salva → faixa no idioma alvo (se preferida) → IA."""
        keys = {t["key"]: t for t in tracks if t["text"]}
        want = choice.get("aux")
        if want in ("ai", "none") or (want in keys and want != orig):
            return want
        if prefer:
            tb = submod.base_lang(target)
            for kinds in (("embedded", "sidecar"), ("external", "upload")):
                hit = next((t for t in keys.values() if t["kind"] in kinds and t["key"] != orig
                            and submod.base_lang(t["code"]) == tb), None)
                if hit:
                    return hit["key"]
        return "ai"

    def pick_tracks(tracks: list[dict], target: str, choice: dict, prefer: bool) -> tuple[str | None, str]:
        """(original, tradução) sugeridos: o original é a faixa texto em outro idioma (a padrão primeiro)."""
        keys = {t["key"]: t for t in tracks if t["text"]}
        orig = choice.get("original") if choice.get("original") in keys else None
        if not orig:
            tb = submod.base_lang(target)
            pool = [t for t in keys.values() if submod.base_lang(t["code"]) != tb] or list(keys.values())
            pool.sort(key=lambda t: (t["kind"] in ("external", "upload"), not t["default"]))
            orig = pool[0]["key"] if pool else None
        return orig, auto_aux(tracks, orig, target, choice, prefer)

    def sub_client() -> submod.SubtitleClient:
        return submod.SubtitleClient(cfgmod.load_config()["subtitles"], transport=subtitle_transport)

    def job_key(fid: str, audio: int | None, pr: mediamod.Probe, mode: str = "") -> str:
        default = pr.audio[0].index if pr.audio else None     # pedir a faixa padrão = não pedir faixa
        # remux com vídeo copiado (AV1/HEVC) tem chave própria: nunca vira resposta para quem só toca H.264
        copy = mode == "remux" and bool(pr.video) and pr.video[0].codec not in mediamod.BROWSER_VIDEO
        return f"{fid}-a{audio if audio not in (None, default) else 'd'}{'-cp' if copy else ''}"

    def start_prepare(fid: str, p: Path, pr: mediamod.Probe, audio: int | None, mode: str) -> dict:
        return jobs.start(job_key(fid, audio, pr, mode), p, mode, audio, duration=pr.duration,
                          source=pr.video[0].codec if pr.video else "")

    def mode_for(p: Path, pr: mediamod.Probe, audio: int | None, caps: str | None) -> str:
        return mediamod.play_mode(p, pr, audio, mediamod.parse_caps(caps))

    @app.post("/api/files/{fid}/prepare")
    async def prepare(fid: str, audio: int | None = None, caps: str | None = None):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        if audio is not None and audio not in {a.index for a in pr.audio}:
            raise HTTPException(400, "faixa de áudio inválida")
        mode = mode_for(p, pr, audio, caps)
        if mode == "direct":
            return {"state": "ready", "mode": "direct"}
        st = start_prepare(fid, p, pr, audio, mode)
        view = mediamod.job_view(st)
        return {**view, "state": st["state"], "phase": view["state"], "mode": st["mode"]}

    # ---- HLS progressivo (transcode obrigatório): toca em ~3–5 s enquanto o resto é gerado ----
    @app.post("/api/files/{fid}/hls/start")
    async def hls_start(fid: str, audio: int | None = None, caps: str | None = None):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        if audio is not None and audio not in {a.index for a in pr.audio}:
            raise HTTPException(400, "faixa de áudio inválida")
        if mode_for(p, pr, audio, caps) != "transcode":
            raise HTTPException(409, "este arquivo não precisa de HLS")
        try:
            s = await run_in_threadpool(hls.create, fid, p, audio, pr.duration,
                                        pr.video[0].codec if pr.video else "")
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return hls.view(s)

    def hls_session(fid: str, sid: str) -> hlsmod.Session:
        s = hls.get(sid)
        if not s or s.fid != fid:
            raise HTTPException(404, "sessão HLS inexistente")
        return s

    @app.get("/api/files/{fid}/hls/{sid}/status")
    async def hls_status(fid: str, sid: str):
        return hls.view(hls_session(fid, sid))

    @app.post("/api/files/{fid}/hls/{sid}/stop")
    async def hls_stop(fid: str, sid: str):
        hls_session(fid, sid)
        await run_in_threadpool(hls.stop, sid)
        return {"ok": True}

    @app.get("/api/files/{fid}/hls/{sid}/index.m3u8")
    async def hls_playlist(fid: str, sid: str):
        s = hls_session(fid, sid)
        return Response(hls.playlist(s), media_type="application/vnd.apple.mpegurl")

    @app.get("/api/files/{fid}/hls/{sid}/{name}")
    async def hls_segment(fid: str, sid: str, name: str):
        s = hls_session(fid, sid)
        n = hlsmod.segment_index(name)
        if n is None:
            raise HTTPException(404, "segmento inválido")
        path = await run_in_threadpool(hls.segment, s, n)
        if path is None:
            raise HTTPException(404, "segmento indisponível")
        return FileResponse(path, media_type="video/mp2t")

    @app.post("/api/files/{fid}/preprepare-next")
    async def preprepare_next(fid: str):
        cfg = cfgmod.load_config()
        if not cfg.get("preprepare_next_episode", True):
            return {"state": "disabled"}
        f, _ = get_file(fid)
        q = await run_in_threadpool(episode_queue, f)
        cur_idx = next((i for i, item in enumerate(q) if item.get("current")), -1)
        if cur_idx < 0 or cur_idx + 1 >= len(q):
            return {"state": "none"}
        nxt_id = q[cur_idx + 1]["id"]
        _, nxt_p = get_file(nxt_id)
        nxt_pr = await get_probe(nxt_id, nxt_p)
        mode = mediamod.play_mode(nxt_p, nxt_pr, None)
        if mode == "direct":
            return {"state": "direct", "next_id": nxt_id}
        st = jobs.start_background(job_key(nxt_id, None, nxt_pr), nxt_p, mode, None, duration=nxt_pr.duration,
                                   source=nxt_pr.video[0].codec if nxt_pr.video else "")
        return {"state": st.get("state"), "next_id": nxt_id}

    @app.get("/api/files/{fid}/prepare/status")
    async def prepare_status(fid: str, audio: int | None = None, caps: str | None = None):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        mode = mode_for(p, pr, audio, caps)
        if mode == "direct":
            return {**mediamod.job_view(None), "state": "ready", "percent": 100}
        return mediamod.job_view(jobs.status(job_key(fid, audio, pr, mode)))

    @app.get("/api/files/{fid}/stream")
    async def stream(fid: str, request: Request, audio: int | None = None, caps: str | None = None):
        f, p = get_file(fid)
        pr = await get_probe(fid, p)
        target = p
        mode = mode_for(p, pr, audio, caps)
        if mode != "direct":
            key = job_key(fid, audio, pr, mode)
            st = jobs.status(key)
            if not st or st["state"] != "ready":
                raise HTTPException(409, "vídeo ainda em preparo")
            jobs.touch(key)
            target = Path(st["path"])
        return range_response(target, request.headers.get("range"))

    @app.get("/api/files/{fid}/cues")
    async def cues(fid: str, track: str, translate: bool = True, target: str | None = None, aux: str | None = None):
        return await build_cues(fid, track, translate, target, aux)

    async def load_track(fid: str, p: Path, track: str) -> tuple[list[dict], str]:
        """(cues, idioma) de uma trilha; embutidas/ao lado ficam no cache `cues` com target "orig"."""
        if not re.fullmatch(r"[sx]\d{1,3}|u\d{1,9}", track or ""):
            raise HTTPException(400, "faixa inválida")
        if track[0] == "u":
            hit = db.sub_cues(fid, int(track[1:]))
            if not hit:
                raise HTTPException(404, "legenda não encontrada")
            return hit[1], hit[0]["lang"] or "en"
        orig = db.cues_get(fid, track, "orig")
        src_lang = "en"
        out_dir = cfgmod.cache_dir() / "subs" / fid
        if track[0] == "s":
            pr = await get_probe(fid, p)
            t = next((t for t in pr.subtitles if t.index == int(track[1:])), None)
            if not t:
                raise HTTPException(404, "faixa não encontrada")
            if not t.text:
                raise HTTPException(422, "faixa de legenda em imagem (PGS/VobSub) não suportada")
            src_lang = lang_code(t.lang)
            if orig is None:
                try:
                    sub = await run_in_threadpool(mediamod.extract_subtitle, p, t.index, out_dir, t.codec)
                except (RuntimeError, OSError) as e:
                    raise HTTPException(500, str(e)) from e
        else:
            side = sidecars(p)
            i = int(track[1:])
            if i >= len(side):
                raise HTTPException(404, "legenda externa não encontrada")
            sub = side[i]
            parts = sub.stem.split(".")
            src_lang = lang_code(parts[-1] if len(parts) > 1 else "", "en")
        if orig is None:
            try:
                orig = await run_in_threadpool(mediamod.load_cues, sub)
            except Exception as e:  # noqa: BLE001 — legenda ilegível
                raise HTTPException(422, f"legenda ilegível: {e}") from e
            db.cues_put(fid, track, "orig", orig)
        return orig, src_lang

    async def build_cues(fid: str, track: str, translate: bool = True, target: str | None = None,
                         aux: str | None = None, fresh: bool = False) -> dict:
        """Original + tradução em 3 níveis: faixa no idioma alvo (embutida/ao lado) → pronta/upload → IA.

        `cues` mantém o formato antigo (com `tr` quando a IA traduz); trilhas independentes vêm em
        `aux_cues`, com tempos próprios. `fresh` ignora o cache da IA (Retraduzir) e o sobrescreve."""
        f, p = get_file(fid)
        cfg = cfgmod.load_config()
        target = target or cfg["translation"]["target"]
        orig, src_lang = await load_track(fid, p, track)
        result = {"cues": orig, "source": src_lang, "target": target, "translated": False, "warning": None,
                  "track": track, "aux_track": None, "aux_source": None, "aux_label": "", "aux_lang": "",
                  "aux_cues": None}
        if not translate or not orig or submod.base_lang(src_lang) == submod.base_lang(target):
            return result
        tracks = await sub_tracks(fid, p)
        if aux is None:
            aux = auto_aux(tracks, track, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
        meta = next((t for t in tracks if t["key"] == aux and t["text"] and aux != track), None)
        if meta:
            try:
                aux_cues, aux_lang = await load_track(fid, p, aux)
            except HTTPException as e:
                result["warning"] = f"trilha de tradução indisponível ({e.detail}); usando a IA"
            else:
                result.update(aux_track=aux, aux_source=AUX_SOURCE[meta["kind"]], aux_label=meta["label"],
                              aux_lang=meta["code"] or aux_lang, aux_cues=aux_cues, translated=True)
                return result
        if aux == "none":
            result["aux_track"] = "none"
            return result
        result.update(aux_track="ai", aux_source="ai", aux_label="IA")
        tr = None if fresh else db.cues_get(fid, track, target)
        if tr is None:
            own = own_engine(cfg)
            texts = [c["text"] for c in orig]
            try:
                tr = await own.translate(texts, src_lang, target, glossary=db.glossary_pairs(f["media_id"]))
            except EngineError as e:
                result["warning"] = str(e)
                return result
            missing = sum(1 for src, out in zip(texts, tr) if src.strip() and not out)
            if missing:
                result["warning"] = f"{missing} fala(s) ficaram sem tradução; reabra a legenda para tentar de novo."
            else:
                db.cues_put(fid, track, target, tr)
        result["cues"] = [{**c, "tr": tr[i] if i < len(tr) else ""} for i, c in enumerate(orig)]
        result["translated"] = True
        return result

    # ---- legendas: escolha de trilhas, busca pronta, upload e retradução ----------------
    def sub_role(body: dict) -> str:
        role = str(body.get("role") or "aux")
        if role not in SUB_ROLES:
            raise HTTPException(400, "role inválido (aux ou original)")
        return role

    def sub_lang(raw, default: str) -> str:
        lang = str(raw or default)
        if lang not in LANG_NAMES:
            raise HTTPException(400, "idioma não suportado")
        return lang

    def store_sub(fid: str, name: str, text: str, lang: str, source: str, role: str) -> dict:
        try:
            cues = mediamod.cues_from_text(text)
        except Exception as e:  # noqa: BLE001 — legenda ilegível
            raise HTTPException(422, f"legenda ilegível: {str(e)[:200]}") from e
        if not cues:
            raise HTTPException(422, "a legenda não tem falas")
        label = (Path(name).stem or "legenda")[:80]
        key = f"u{db.sub_add(fid, lang, source, label, cues)}"
        db.choice_set(fid, **{role: key})
        return {"track": key, "role": role, "count": len(cues), "label": label, "lang": lang, "source": source}

    @app.post("/api/files/{fid}/subtitles/select")
    async def subs_select(fid: str, body: dict = Body(...)):
        f, p = get_file(fid)
        keys = {t["key"] for t in await sub_tracks(fid, p) if t["text"]}
        patch = {}
        if "original" in body:
            if body["original"] not in keys:
                raise HTTPException(400, "faixa original inválida")
            patch["original"] = body["original"]
        if "aux" in body:
            if body["aux"] not in keys | {"ai", "none"}:
                raise HTTPException(400, "trilha de tradução inválida")
            patch["aux"] = body["aux"]
        return db.choice_set(fid, **patch)

    sub_results: OrderedDict[str, tuple[str, submod.SubResult]] = OrderedDict()

    @app.get("/api/files/{fid}/subtitles/search")
    async def subs_search(fid: str, lang: str | None = None, q: str | None = None):
        f, p = get_file(fid)
        lang = sub_lang(lang, cfgmod.load_config()["translation"]["target"])
        m = db.media_get(f["media_id"]) if f["media_id"] else None
        t = (m or {}).get("title") or {}
        title = (q or "").strip()[:200] or t.get("romaji") or t.get("english") or f["parsed_title"] or p.stem
        client = sub_client()
        info = {"title": title, "episode": f["episode"], "lang": lang}
        if not client.enabled(lang):
            return {"results": [], "errors": [], "providers": [], "query": info,
                    "hint": "Cadastre uma chave gratuita (SubDL, OpenSubtitles ou Jimaku) em Configurações → Legendas prontas."}
        mh = await run_in_threadpool(submod.moviehash, p)
        query = submod.SubQuery(title, lang, f["episode"], f["season"], f["media_id"], mh, p.name,
                                f["grp"] or "", f["resolution"] or "")
        results, errors = await client.search(query)
        out = []
        for r in results[:40]:
            token = secrets.token_hex(8)
            sub_results[token] = (fid, r)
            out.append(r.public(token))
        while len(sub_results) > 500:
            sub_results.popitem(last=False)
        return {"results": out, "errors": errors, "providers": client.enabled(lang), "query": info}

    @app.post("/api/files/{fid}/subtitles/apply")
    async def subs_apply(fid: str, body: dict = Body(...)):
        f, p = get_file(fid)
        role = sub_role(body)
        hit = sub_results.get(str(body.get("token") or ""))
        if not hit or hit[0] != fid:
            raise HTTPException(404, "resultado de busca expirado; busque de novo")
        r = hit[1]
        try:
            name, text = await sub_client().download(r, f["episode"])
        except submod.SubtitleError as e:
            raise HTTPException(502, f"{submod.PROVIDERS[r.provider]['label']}: {e}") from e
        return store_sub(fid, name, text, lang_code(r.lang, r.lang), "external", role)

    @app.post("/api/files/{fid}/subtitles/upload")
    async def subs_upload(fid: str, body: dict = Body(...)):
        get_file(fid)
        role = sub_role(body)
        content, name = body.get("content"), str(body.get("name") or "legenda.srt")[:200]
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(400, "arquivo de legenda vazio")
        if len(content.encode("utf-8")) > submod.MAX_SUB_BYTES:
            raise HTTPException(413, "legenda grande demais (máx. 5 MB)")
        if Path(name).suffix.lower() not in submod.SUB_EXT:
            raise HTTPException(400, "envie um arquivo .srt, .ass, .ssa ou .vtt")
        lang = sub_lang(body.get("lang"), cfgmod.load_config()["translation"]["target"] if role == "aux" else "en")
        return store_sub(fid, Path(name.replace("\\", "/")).name, content, lang, "upload", role)

    @app.post("/api/files/{fid}/subtitles/retranslate")
    async def subs_retranslate(fid: str, body: dict = Body(...)):
        """Nova tradução por IA (com o glossário atual); só sobrescreve o cache se vier completa."""
        get_file(fid)
        track = str(body.get("track") or "")
        llm_memo.clear()
        db.choice_set(fid, aux="ai")
        return await build_cues(fid, track, True, None, aux="ai", fresh=True)

    # ---- glossário por obra ---------------------------------------------------------
    @app.get("/api/anime/{anilist_id}/glossary")
    async def glossary_get(anilist_id: int):
        return {"items": db.glossary_list(anilist_id)}

    @app.post("/api/anime/{anilist_id}/glossary")
    async def glossary_add(anilist_id: int, body: dict = Body(...)):
        src = str(body.get("source_term") or "").strip()
        tgt = str(body.get("target_term") or "").strip()
        note = str(body.get("note") or "").strip()
        if anilist_id <= 0 or not src or not tgt:
            raise HTTPException(400, "informe o termo original e a tradução")
        if len(src) > 200 or len(tgt) > 200 or len(note) > 500:
            raise HTTPException(400, "termo longo demais (máx. 200 caracteres; nota 500)")
        items = db.glossary_list(anilist_id)
        if len(items) >= 500 and src.casefold() not in {g["source_term"].casefold() for g in items}:
            raise HTTPException(400, "glossário cheio (máx. 500 termos por obra)")
        return {"item": db.glossary_save(anilist_id, src, tgt, note)}

    @app.get("/api/anime/{anilist_id}/glossary/export")
    async def glossary_export(anilist_id: int):
        return Response(content=glossary_csv(db.glossary_list(anilist_id)).encode("utf-8"),
                        media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="aiyori-glossario-{int(anilist_id)}.csv"'})

    @app.post("/api/anime/{anilist_id}/glossary/import")
    async def glossary_import(anilist_id: int, body: dict = Body(...)):
        text = body.get("csv")
        if anilist_id <= 0 or not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "envie o conteúdo do CSV")
        if len(text) > 500_000:
            raise HTTPException(400, "arquivo grande demais (máx. 500 KB)")
        known = {g["source_term"].casefold() for g in db.glossary_list(anilist_id)}
        added = updated = skipped = 0
        for src, tgt, note in parse_glossary_csv(text):
            new = src.casefold() not in known
            if new and len(known) >= 500:
                skipped += 1
                continue
            db.glossary_save(anilist_id, src, tgt, note)
            known.add(src.casefold())
            added, updated = (added + 1, updated) if new else (added, updated + 1)
        return {"added": added, "updated": updated, "skipped": skipped, "items": db.glossary_list(anilist_id)}

    @app.delete("/api/anime/{anilist_id}/glossary/{item_id}")
    async def glossary_remove(anilist_id: int, item_id: int):
        if not db.glossary_delete(anilist_id, item_id):
            raise HTTPException(404, "termo não encontrado")
        return {"ok": True}

    @app.post("/api/progress")
    async def progress(body: dict = Body(...)):
        fid = str(body.get("file_id") or "")
        get_file(fid)
        try:
            pos, dur = float(body.get("position") or 0), float(body.get("duration") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "progresso inválido")
        db.progress_put(fid, max(0.0, pos), max(0.0, dur))
        jobs.touch_file(fid)   # player aberto: o MP4 em uso não é limpo
        return {"ok": True}

    # ---- Estudo (motor próprio do Hub) ---------------------------------------------
    @app.post("/api/explain")
    async def explain(body: dict = Body(...)):
        word = str(body.get("word") or "").strip()
        if not word:
            raise HTTPException(400, "palavra vazia")
        engine = own_engine(cfgmod.load_config())
        try:
            return await engine.explain(word[:500], str(body.get("sentence") or "")[:2000],
                                        str(body.get("translation") or "")[:2000],
                                        str(body.get("source") or "en"), str(body.get("target") or "pt-BR"))
        except EngineError as e:
            raise HTTPException(503, f"Explicação indisponível: {e}") from e

    @app.get("/api/vocab")
    async def vocab_list():
        return {"items": db.vocab_list()}

    @app.post("/api/vocab")
    async def vocab_save(body: dict = Body(...)):
        if not str(body.get("termo") or "").strip() and not str(body.get("frase") or "").strip():
            raise HTTPException(400, "nada para salvar")
        return {"ok": True, "item": db.vocab_save(body), "saved_to": "hub"}

    @app.get("/api/vocab/due")
    async def vocab_due(limit: int = 100):
        items, total = db.vocab_due(limit)
        stats = db.vocab_stats()
        return {"items": items, "count": total, "reviewed_today": stats["reviewed_today"], "stats": stats}

    @app.get("/api/vocab/stats")
    async def vocab_stats():
        return db.vocab_stats()

    @app.get("/api/vocab/export")
    async def vocab_export(format: str = "anki_tsv"):  # noqa: A002 — nome do parâmetro da rota
        if format == "markdown":
            return Response(content=notebook_markdown(db.vocab_list()).encode("utf-8"),
                            media_type="text/markdown; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="aiyori-caderno.md"'})
        if format != "anki_tsv":
            raise HTTPException(400, "formato não suportado (use anki_tsv ou markdown)")
        return Response(content=anki_tsv(db.vocab_list()).encode("utf-8"),
                        media_type="text/tab-separated-values; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="aiyori-caderno.tsv"'})

    @app.post("/api/vocab/{vocab_id}/review")
    async def vocab_review(vocab_id: str, body: dict = Body(...)):
        try:
            item = db.vocab_review(vocab_id, str(body.get("rating") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if not item:
            raise HTTPException(404, "item não encontrado")
        return {"item": item}

    @app.delete("/api/vocab/{vocab_id}")
    async def vocab_delete(vocab_id: str):
        if not db.vocab_delete(vocab_id):
            raise HTTPException(404, "item não encontrado")
        return {"ok": True}

    # ---- TTS (Vozes Neurais + Kokoro Offline opcional) ------------------------
    @app.get("/api/tts/voices")
    async def tts_voices(lang: str | None = None):
        cfg = cfgmod.load_config()
        kokoro, cache = await asyncio.gather(
            run_in_threadpool(tts.kokoro_status),
            run_in_threadpool(tts.cache_stats),
        )
        return {"catalog": tts_catalog(lang), "config": cfg.get("tts") or {},
                "kokoro": kokoro, "cache": cache}

    @app.post("/api/tts/speak")
    async def tts_speak(body: dict = Body(...)):
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "texto vazio")
        try:
            audio, media_type, meta = await tts.synthesize(
                text, lang=body.get("lang"), voice=body.get("voice"),
                speed=body.get("speed"), engine=body.get("engine"))
            return Response(content=audio, media_type=media_type,
                            headers={"X-TTS-Engine": meta["engine"], "X-TTS-Voice": meta["voice"]})
        except ttsmod.TTSFallbackRequired as e:
            return JSONResponse({"fallback": "browser", "reason": str(e)}, status_code=503)

    @app.post("/api/tts/preview")
    async def tts_preview(body: dict = Body(...)):
        from .tts_voices import find_voice
        norm, _, v = find_voice(body.get("lang"), body.get("voice"))
        sample = str(body.get("text") or "").strip() or v["sample_text"]
        try:
            audio, media_type, meta = await tts.synthesize(
                sample, lang=norm, voice=v["id"],
                speed=body.get("speed"), engine=body.get("engine"))
            return Response(content=audio, media_type=media_type,
                            headers={"X-TTS-Engine": meta["engine"], "X-TTS-Voice": meta["voice"]})
        except ttsmod.TTSFallbackRequired as e:
            return JSONResponse({"fallback": "browser", "reason": str(e), "sample": sample}, status_code=503)

    @app.get("/api/tts/kokoro/status")
    async def tts_kokoro_status():
        kokoro, cache = await asyncio.gather(
            run_in_threadpool(tts.kokoro_status),
            run_in_threadpool(tts.cache_stats),
        )
        return {**kokoro, "cache": cache}

    @app.post("/api/tts/kokoro/install")
    async def tts_kokoro_install():
        return await run_in_threadpool(tts.start_kokoro_install)

    @app.delete("/api/tts/kokoro")
    async def tts_kokoro_delete():
        return await run_in_threadpool(tts.remove_kokoro)

    @app.delete("/api/tts/cache")
    async def tts_cache_clear():
        res = await run_in_threadpool(tts.cache_clear)
        cache = await run_in_threadpool(tts.cache_stats)
        return {**res, "cache": cache}

    # ---- Favoritos e avisos de lançamento -------------------------------------
    def _latest_aired_episode(aid: int, sched_rows: list[dict], now_ts: float) -> tuple[int, int | None]:
        best_ep, best_at = 0, None
        for row in sched_rows:
            m = row.get("media") or {}
            if int(m.get("id") or 0) != aid:
                continue
            ep = int(row.get("episode") or 0)
            at = int(row.get("airingAt") or 0)
            if ep > 0 and at <= now_ts and ep > best_ep:
                best_ep, best_at = ep, at
        m = db.media_get(aid) or {}
        nxt = m.get("nextAiringEpisode") or {}
        if nxt.get("episode"):
            nep, nat = int(nxt["episode"]), int(nxt.get("airingAt") or 0)
            aired = nep if (nat and nat <= now_ts) else (nep - 1 if nep > 1 else 0)
            if aired > best_ep:
                best_ep, best_at = aired, nat or best_at
        return best_ep, best_at

    @app.get("/api/favorites")
    async def favorites_list():
        return {"items": db.fav_list()}

    @app.post("/api/favorites/{anilist_id}")
    async def favorites_add(anilist_id: int, body: dict = Body(default={})):
        m = db.media_get(anilist_id) or {}
        t = m.get("title") or {}
        title_str = str(body.get("title") or t.get("english") or t.get("romaji") or t.get("native") or "").strip()
        cov = m.get("coverImage") or {}
        cover_str = str(body.get("cover") or cov.get("large") or cov.get("extraLarge") or "").strip()
        seen = body.get("last_seen_ep")
        if seen is None:
            ep, _ = _latest_aired_episode(anilist_id, db.cached_schedule_entries(), time.time())
            seen = ep
        return {"item": db.fav_add(anilist_id, title_str, cover_str, int(seen or 0))}

    @app.delete("/api/favorites/{anilist_id}")
    async def favorites_remove(anilist_id: int):
        db.fav_remove(anilist_id)
        return {"ok": True}

    @app.get("/api/favorites/notifications")
    async def favorites_notifications():
        favs = db.fav_list()
        if not favs:
            return {"items": [], "count": 0}
        sched = db.cached_schedule_entries()
        now_ts = time.time()
        notes = []
        for fav in favs:
            aid = int(fav["anilist_id"])
            latest_ep, air_at = _latest_aired_episode(aid, sched, now_ts)
            if latest_ep > int(fav.get("last_seen_ep") or 0):
                notes.append({
                    "anilist_id": aid,
                    "title": fav.get("title") or f"#{aid}",
                    "cover": fav.get("cover") or "",
                    "episode": latest_ep,
                    "airing_at": air_at,
                })
        return {"items": notes, "count": len(notes)}

    @app.post("/api/favorites/{anilist_id}/seen")
    async def favorites_seen(anilist_id: int, body: dict = Body(default={})):
        ep = body.get("episode")
        if ep is None:
            ep, _ = _latest_aired_episode(anilist_id, db.cached_schedule_entries(), time.time())
        item = db.fav_mark_seen(anilist_id, int(ep or 0))
        if not item:
            raise HTTPException(404, "favorito não encontrado")
        return {"item": item}

    # ---- Player Externo (MPV / VLC / MPC-HC / Custom) -------------------------
    @app.get("/api/player/external/detect")
    async def external_detect():
        return {"players": await run_in_threadpool(extmod.detect_players)}

    @app.get("/api/player/external/status")
    async def external_status():
        return ext_player.status()

    @app.post("/api/player/external/launch/{fid}")
    async def external_launch(fid: str, body: dict = Body(default={})):
        f, p = get_file(fid)
        cfg = cfgmod.load_config()
        kind = str(body.get("player") or cfg.get("external_player") or "mpv")
        custom_path = str(body.get("path") if "path" in body else (cfg.get("external_player_path") or ""))
        extra_args = str(body.get("args") if "args" in body else (cfg.get("external_player_args") or ""))
        sub_files: list[Path] = []
        try:
            subs = await sub_tracks(fid, p)
            target = cfg["translation"]["target"]
            orig, _ = pick_tracks(subs, target, db.choice_get(fid), cfg["subtitles"].get("prefer_embedded", True))
            if orig:
                built = await build_cues(fid, orig, translate=True, target=target)
                sub_files = extmod.export_cues_to_srt(built.get("cues") or [], cfgmod.cache_dir() / "ext_subs", fid)
        except Exception:
            sub_files = []
        prog = db.progress_get(fid) or {}
        pos, dur = float(prog.get("position") or 0), float(prog.get("duration") or 0)
        start_sec = pos if (pos > 5 and (not dur or pos / dur < 0.92)) else 0.0
        try:
            st = ext_player.launch(f, kind, custom_path=custom_path, extra_args=extra_args,
                                   start_sec=start_sec, sub_files=sub_files)
            return {"ok": True, **st}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except FileNotFoundError as e:
            raise HTTPException(404, str(e)) from e
        except OSError as e:
            raise HTTPException(500, f"Falha ao iniciar player externo: {e}") from e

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

    # ---- Provedores de busca (perfis em data/providers) -------------------------------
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

    @app.get("/api/media/{media_id}/sources")
    async def media_sources(media_id: int, episode: int | None = None, provider: str = ""):
        m = db.media_get(media_id)
        if not m or "relations" not in m:      # relações (prequel) e sinônimos só vêm no details completo
            fresh, _, err = await al_call(anilist.details(media_id))
            m = fresh or m
            if not m:
                raise HTTPException(503 if err else 404, err or "obra não encontrada")
        provs = registry.enabled()
        if provider:
            provs = [p for p in provs if p.id in set(provider.split(","))]
        if not provs:
            return {"results": [], "errors": [], "queries": [], "providers": 0}
        out = await provsearch.aggregate(provs, m, episode)
        return {**out, "providers": len(provs)}

    # ---- Downloads (aria2c) + pipeline pós-download -----------------------------------
    def download_root(cfg: dict) -> Path:
        folder = (cfg.get("downloads") or {}).get("dir") or ""
        if folder:
            root = Path(folder)
        else:
            paths = cfg["library"]["paths"]
            if paths:
                cand = Path(paths[0])
                stale_appdata = "appdata\\local\\aiyorihub" in str(cand).lower() and not cand.exists()
                too_long = os.name == "nt" and len(str(cand)) > 160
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
        paths = cfgmod.load_config()["library"]["paths"]
        target = root.resolve()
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
        primary: tuple[str, Path] | None = None
        for p in paths:
            rel = scanner.parse_path(p)
            ep = want if len(paths) == 1 and want is not None else rel.episode
            fid = db.file_upsert(p, {"title": rel.title, "episode": ep, "season": rel.season,
                                     "group": rel.group, "resolution": rel.resolution})
            if media_id:
                db.set_match(fid, int(media_id), locked=True, score=1.0)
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
                set_status("translating")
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
        set_status("translating")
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

    manager = DownloadManager(db, aria2, finish_download, resolver=resolve_download,
                              alive=None if aria2_rpc is not None else aria2_alive)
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

    @app.get("/api/downloads")
    async def downloads_list():
        manager.ensure_loop()
        return {"items": [dl_view(r) for r in manager.items()], "active": manager.active_count(),
                "aria2": aria2_status()}

    def to_int(v) -> int | None:
        try:
            return None if v in (None, "") else int(v)
        except (TypeError, ValueError):
            raise HTTPException(400, "número inválido") from None

    def _prepare_download_item(body: dict, root: Path, media_id: int | None, media: dict | None,
                               default_mode: str = "auto") -> tuple[str, str, int | None, Path, str]:
        """Valida URI (anti-SSRF), resolve chave Torznab e calcula pasta/título seguros."""
        uri = str(body.get("uri") or "").strip()
        if APIKEY_MARK in uri:   # link de indexador Torznab: repõe a apikey só aqui, no servidor
            prof = registry.get(str(body.get("provider") or ""))
            if not prof or not prof.get("apikey"):
                raise ValueError("link do indexador sem provedor/apikey correspondente")
            uri = uri.replace(APIKEY_MARK, quote(prof["apikey"], safe=""))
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
        folder = safe_name(t.get("english") or t.get("romaji") or raw_title,
                           max(24, min(80, MAX_PATH - len(str(root)) - 122)))
        return uri, (raw_title or folder)[:300], episode, root / folder, mode

    @app.post("/api/downloads")
    async def downloads_add(body: dict = Body(...)):
        media_id = to_int(body.get("media_id"))
        media = db.media_get(media_id) if media_id else None
        root = download_root(cfgmod.load_config())
        try:
            uri, title, episode, dest, mode = _prepare_download_item(body, root, media_id, media)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        try:
            row = await manager.add(uri, title=title, anilist_id=media_id,
                                    episode=episode, dest_dir=dest, mode=mode)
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
        root = download_root(cfgmod.load_config())
        local_eps: set[int] = set()
        if media_id:
            local_eps = {f["episode"] for f in db.files_all()
                         if f.get("media_id") == media_id and f.get("episode") is not None}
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
            try:
                uri, title, episode, dest, mode = _prepare_download_item(raw, root, media_id, media)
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
                                        episode=episode, dest_dir=dest, mode=mode)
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

    @app.post("/api/system/open-downloads")
    async def system_open_downloads(request: Request):
        client = request.client.host if request.client else ""
        if not netmod.is_local_client(client):
            raise HTTPException(403, "Disponível só no computador onde o Hub roda.")
        root = download_root(cfgmod.load_config())
        root.mkdir(parents=True, exist_ok=True)
        try:
            await run_in_threadpool(open_folder_native, root)
        except OSError as e:
            raise HTTPException(500, f"não foi possível abrir a pasta: {e}") from e
        return {"ok": True}

    @app.post("/api/system/open-logs")
    async def system_open_logs(request: Request):
        require_loopback(request)
        logs = cfgmod.data_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        try:
            await run_in_threadpool(open_folder_native, logs)
        except OSError as e:
            raise HTTPException(500, f"não foi possível abrir a pasta: {e}") from e
        return {"ok": True}

    # ---- Backup / restauração, espaço em disco e atualização (v1.0.0) -----------
    def require_loopback(request: Request) -> None:
        if not netmod.is_local_client(request.client.host if request.client else ""):
            raise HTTPException(403, "Disponível só no computador onde o Hub roda.")

    @app.get("/api/backup/export")
    async def backup_export(request: Request, include_keys: int = 0):
        require_loopback(request)
        data = await run_in_threadpool(maintenance.build_backup, db, cfgmod.load_config(), __version__, bool(include_keys))
        name = f"aiyori-hub-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/backup/restore")
    async def backup_restore(request: Request):
        require_loopback(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > maintenance.MAX_BACKUP_BYTES:
            raise HTTPException(413, "backup grande demais")
        raw = await request.body()
        try:
            return await run_in_threadpool(maintenance.restore_backup, db, cfgmod.data_dir(), raw, cfgmod.save_config)
        except maintenance.BackupError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/storage/stats")
    async def storage_stats_route(request: Request):
        require_loopback(request)
        return await asyncio.to_thread(maintenance.storage_stats, cfgmod.data_dir(), cfgmod.cache_dir())

    @app.post("/api/storage/clear-cache")
    async def storage_clear_cache(request: Request, body: dict = Body(default={})):
        """Só caches regeneráveis (MP4 preparados e voz TTS). Nunca banco, progresso ou downloads."""
        require_loopback(request)
        targets = body.get("targets") or ["video", "tts"]
        if not isinstance(targets, list) or not set(targets) <= {"video", "tts"}:
            raise HTTPException(400, "targets inválido")
        if "video" in targets:
            await run_in_threadpool(jobs.clear)
        if "tts" in targets:
            await run_in_threadpool(tts.cache_clear)
        return await asyncio.to_thread(maintenance.storage_stats, cfgmod.data_dir(), cfgmod.cache_dir())

    @app.get("/api/update/check")
    async def update_check():
        return await maintenance.check_update(cfgmod.GITHUB_REPO, __version__, update_transport, update_cache)

    # ------------------------------------------------------------ Modo Celular (Wi-Fi local)
    def pair_cookie(resp: Response) -> Response:
        resp.set_cookie(netmod.COOKIE, pairing.session_value(), max_age=netmod.COOKIE_MAX_AGE,
                        httponly=True, samesite="lax", path="/")
        return resp

    def pair_url() -> str:
        ips = netmod.lan_ips()
        port = getattr(app.state, "port", None) or cfgmod.load_config().get("port") or cfgmod.HUB_PORT
        return f"http://{ips[0] if ips else '127.0.0.1'}:{port}/pair?token={pairing.load()['token']}"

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
        if local:
            tok = pairing.load()["token"]
            out.update(pair_url=pair_url() if ips else "", pin=pairing.load()["pin"],
                       lan_urls=[f"http://{ip}:{port}/pair?token={tok}" for ip in ips])
        return out

    @app.get("/api/network/qr")
    async def network_qr():
        svg = await run_in_threadpool(netmod.qr_svg, pair_url())
        return Response(svg, media_type="image/svg+xml")

    @app.post("/api/network/rotate-token")
    async def network_rotate():
        pairing.rotate()
        return {"ok": True, "pin": pairing.load()["pin"]}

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
    if os.name == "nt":
        if hasattr(os, "startfile"):
            os.startfile(str(path))
        else:
            subprocess.Popen(["explorer", str(path)], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _launch_browser(url: str, app_exe: str = "") -> None:
    import webbrowser

    if app_exe and Path(app_exe).is_file():
        try:
            subprocess.Popen([app_exe, f"--app={url}"],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> None:
    import argparse
    import threading

    import uvicorn

    cfg = cfgmod.load_config()
    ap = argparse.ArgumentParser(description="Aiyori Hub")
    ap.add_argument("--port", type=int, default=int(cfg.get("port") or cfgmod.HUB_PORT))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser-app", default="")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}/"
    host = "0.0.0.0" if cfg.get("lan_enabled") else "127.0.0.1"
    if host == "0.0.0.0":
        ips = netmod.lan_ips()
        print(f"[Aiyori Hub] Modo Celular ativo: http://{ips[0] if ips else '<IP da rede>'}:{args.port}/ "
              "(pareie pelo QR em Configurações)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: _launch_browser(url, args.browser_app)).start()
    app = create_app()
    app.state.bind_host = host
    app.state.port = args.port
    uvicorn.run(app, host=host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
