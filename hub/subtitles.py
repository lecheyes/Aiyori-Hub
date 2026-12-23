"""Legendas prontas: busca gratuita (OpenSubtitles REST, SubDL, Jimaku) + extração segura.

Nada é gravado em disco a partir do conteúdo baixado: .zip é lido em memória (sem zip-slip)
e as URLs de download são conferidas contra SSRF a cada redirecionamento.
"""
from __future__ import annotations

import asyncio
import io
import math
import os
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import urljoin

import httpx
from .httpclient import async_client

from .providers.base import check_url
from .scanner import parse_release

TIMEOUT = httpx.Timeout(20.0, connect=8.0)
MAX_DOWNLOAD = 5 << 20          # arquivo baixado (zip ou legenda)
MAX_SUB_BYTES = 5 << 20         # legenda descompactada
MAX_ZIP_MEMBERS = 300
MAX_RATIO = 200                 # compressão acima disso = zip bomb
MAX_REDIRECTS = 3
SUB_EXT = (".srt", ".ass", ".ssa", ".vtt")
HEADERS = {"User-Agent": "AiyoriHub v0.1", "Accept": "application/json"}

OS_API = "https://api.opensubtitles.com/api/v1"
SUBDL_API = "https://api.subdl.com/api/v1/subtitles"
SUBDL_DL = "https://dl.subdl.com"
JIMAKU_API = "https://jimaku.cc/api"

PROVIDERS = {
    "opensubtitles": {"label": "OpenSubtitles", "key": "opensubtitles_key"},
    "subdl": {"label": "SubDL", "key": "subdl_key"},
    "jimaku": {"label": "Jimaku (Japanese)", "key": "jimaku_key"},
}
SUBDL_LANGS = {"pt-BR": "BR_PT", "en": "EN", "es": "ES", "ja": "JA", "fr": "FR", "de": "DE", "it": "IT",
               "ko": "KO", "zh-CN": "ZH", "ru": "RU"}


class SubtitleError(RuntimeError):
    pass


def base_lang(code: str | None) -> str:
    return (code or "").split("-")[0].split("_")[0].lower()


def moviehash(path) -> str:
    """Hash do OpenSubtitles: tamanho + soma (uint64) dos primeiros e últimos 64 KiB."""
    size = os.path.getsize(path)
    if size < 131072:
        return ""
    h = size
    with open(path, "rb") as fh:
        for off in (0, size - 65536):
            fh.seek(off)
            for (x,) in struct.iter_unpack("<Q", fh.read(65536)):
                h = (h + x) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


@dataclass
class SubQuery:
    title: str
    lang: str = "pt-BR"
    episode: int | None = None
    season: int | None = None
    anilist_id: int | None = None
    hash: str = ""
    release: str = ""
    group: str = ""
    resolution: str = ""


@dataclass
class SubResult:
    provider: str
    name: str
    lang: str
    ref: dict = field(default_factory=dict)      # dados de download: ficam só no servidor
    hash_match: bool = False
    downloads: int = 0
    episode: int | None = None
    score: float = 0.0

    def public(self, token: str) -> dict:
        return {"token": token, "provider": self.provider, "provider_label": PROVIDERS[self.provider]["label"],
                "name": self.name, "lang": self.lang, "hash_match": self.hash_match,
                "downloads": self.downloads, "episode": self.episode, "score": round(self.score, 1)}


def rank(results: list[SubResult], q: SubQuery) -> list[SubResult]:
    for r in results:
        s = 100.0 if r.hash_match else 0.0
        if base_lang(r.lang) == base_lang(q.lang):
            s += 40
        name = r.name.lower()
        if q.group and q.group.lower() in name:
            s += 30
        if q.resolution and q.resolution.lower() in name:
            s += 5
        ep = r.episode if r.episode is not None else parse_release(r.name).episode
        if q.episode is not None and ep is not None:
            s += 20 if ep == q.episode else -40
        s += min(10.0, math.log10(r.downloads + 1) * 3)
        r.score = s
    return sorted(results, key=lambda r: -r.score)


# ---- extração ------------------------------------------------------------------
def decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def extract_subtitle(name: str, data: bytes, episode: int | None = None) -> tuple[str, str]:
    """(nome da legenda, texto) a partir de um .srt/.ass/.vtt ou de um .zip — tudo em memória."""
    if data[:4] == b"PK\x03\x04" or name.lower().endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
            infos = zf.infolist()
        except (zipfile.BadZipFile, ValueError) as e:
            raise SubtitleError("arquivo .zip inválido") from e
        if len(infos) > MAX_ZIP_MEMBERS:
            raise SubtitleError("o .zip tem arquivos demais")
        subs = [i for i in infos if not i.is_dir()
                and PurePosixPath(i.filename.replace("\\", "/")).suffix.lower() in SUB_EXT]
        if not subs:
            raise SubtitleError("o .zip não contém legenda .srt/.ass/.vtt")
        base = lambda i: PurePosixPath(i.filename.replace("\\", "/")).name  # noqa: E731 — nunca o caminho
        subs.sort(key=lambda i: base(i).lower())
        hit = [i for i in subs if episode is not None and parse_release(base(i)).episode == episode]
        info = (hit or subs)[0]
        if info.file_size > MAX_SUB_BYTES or info.file_size > MAX_RATIO * max(1, info.compress_size):
            raise SubtitleError("legenda compactada grande demais")
        with zf.open(info) as fh:
            raw = fh.read(MAX_SUB_BYTES + 1)
        if len(raw) > MAX_SUB_BYTES:
            raise SubtitleError("legenda grande demais")
        return base(info), decode_text(raw)
    if len(data) > MAX_SUB_BYTES:
        raise SubtitleError("legenda grande demais")
    return PurePosixPath(name.replace("\\", "/")).name or "legenda.srt", decode_text(data)


# ---- cliente -------------------------------------------------------------------
class SubtitleClient:
    def __init__(self, keys: dict[str, str], transport: httpx.AsyncBaseTransport | None = None):
        self.keys = {pid: (keys.get(p["key"]) or "").strip() for pid, p in PROVIDERS.items()}
        self.transport = transport

    def enabled(self, lang: str = "") -> list[str]:
        out = [pid for pid, key in self.keys.items() if key]
        if lang and base_lang(lang) != "ja":
            out = [p for p in out if p != "jimaku"]
        return out

    def _redact(self, text: str) -> str:
        for key in self.keys.values():
            if key:
                text = text.replace(key, "••••")
        return text

    async def _request(self, method: str, url: str, **kw) -> httpx.Response:
        """Requisição com anti-SSRF a cada salto e limite de tamanho."""
        async with async_client(transport=self.transport, timeout=TIMEOUT, follow_redirects=False,
                                     headers=HEADERS) as client:
            for _ in range(MAX_REDIRECTS + 1):
                try:
                    if self.transport is None:
                        await asyncio.to_thread(check_url, url, False, True)
                    else:
                        check_url(url)
                except ValueError as e:
                    raise SubtitleError(f"endereço recusado: {e}") from e
                resp = await client.request(method, url, **kw)
                if resp.is_redirect and resp.headers.get("location"):
                    url = urljoin(str(resp.url), resp.headers["location"])
                    method, kw = "GET", {"headers": kw.get("headers")}
                    continue
                if resp.status_code >= 400:
                    raise SubtitleError(f"HTTP {resp.status_code}")
                if len(resp.content) > MAX_DOWNLOAD:
                    raise SubtitleError("arquivo grande demais")
                return resp
        raise SubtitleError("redirecionamentos demais")

    async def _json(self, method: str, url: str, **kw):
        resp = await self._request(method, url, **kw)
        try:
            return resp.json()
        except ValueError as e:
            raise SubtitleError("resposta inválida do serviço de legendas") from e

    # ---- provedores -----------------------------------------------------------
    async def _opensubtitles(self, q: SubQuery) -> list[SubResult]:
        lang = q.lang.lower() if q.lang.lower() in ("pt-br", "pt-pt", "zh-cn", "zh-tw") else base_lang(q.lang)
        params = {"query": q.title, "languages": lang}
        if q.episode is not None:
            params["episode_number"] = q.episode
        if q.season:
            params["season_number"] = q.season
        if q.hash:
            params["moviehash"] = q.hash
        data = await self._json("GET", f"{OS_API}/subtitles", params=params,
                                headers={**HEADERS, "Api-Key": self.keys["opensubtitles"]})
        out = []
        for item in (data or {}).get("data") or []:
            a = item.get("attributes") or {}
            files = a.get("files") or []
            if not files or not files[0].get("file_id"):
                continue
            ep = (a.get("feature_details") or {}).get("episode_number")
            out.append(SubResult("opensubtitles", str(a.get("release") or files[0].get("file_name") or ""),
                                 str(a.get("language") or lang), {"file_id": int(files[0]["file_id"])},
                                 bool(a.get("moviehash_match")), int(a.get("download_count") or 0),
                                 ep if isinstance(ep, int) else None))
        return out

    async def _subdl(self, q: SubQuery) -> list[SubResult]:
        params = {"api_key": self.keys["subdl"], "film_name": q.title, "type": "tv", "subs_per_page": 30,
                  "languages": SUBDL_LANGS.get(q.lang, base_lang(q.lang).upper())}
        if q.episode is not None:
            params["episode_number"] = q.episode
        if q.season:
            params["season_number"] = q.season
        data = await self._json("GET", SUBDL_API, params=params)
        if isinstance(data, dict) and data.get("status") is False:
            raise SubtitleError(str(data.get("error") or "SubDL recusou a busca"))
        out = []
        for s in (data or {}).get("subtitles") or []:
            url = str(s.get("url") or "")
            if not url.startswith("/"):
                continue
            ep = s.get("episode")
            out.append(SubResult("subdl", str(s.get("release_name") or s.get("name") or ""),
                                 q.lang, {"url": SUBDL_DL + url}, episode=ep if isinstance(ep, int) else None))
        return out

    async def _jimaku(self, q: SubQuery) -> list[SubResult]:
        if not q.anilist_id:
            return []
        auth = {**HEADERS, "Authorization": self.keys["jimaku"]}
        entries = await self._json("GET", f"{JIMAKU_API}/entries/search",
                                   params={"anilist_id": q.anilist_id, "anime": "true"}, headers=auth)
        if not entries:
            return []
        params = {"episode": q.episode} if q.episode is not None else {}
        files = await self._json("GET", f"{JIMAKU_API}/entries/{int(entries[0]['id'])}/files",
                                 params=params, headers=auth)
        return [SubResult("jimaku", str(f.get("name") or ""), "ja", {"url": str(f.get("url") or "")})
                for f in files or [] if f.get("url")]

    async def search(self, q: SubQuery) -> tuple[list[SubResult], list[dict]]:
        pids = self.enabled(q.lang)
        calls = {"opensubtitles": self._opensubtitles, "subdl": self._subdl, "jimaku": self._jimaku}
        got = await asyncio.gather(*(calls[p](q) for p in pids), return_exceptions=True)
        results, errors = [], []
        for pid, res in zip(pids, got):
            if isinstance(res, BaseException):
                msg = str(res) if isinstance(res, SubtitleError) else f"{res.__class__.__name__}: {res}"
                errors.append({"provider": pid, "error": self._redact(msg)[:300]})
            else:
                results.extend(res)
        return rank(results, q), errors

    async def download(self, r: SubResult, episode: int | None = None) -> tuple[str, str]:
        """(nome, texto) da legenda escolhida."""
        try:
            if r.provider == "opensubtitles":
                info = await self._json("POST", f"{OS_API}/download", json={"file_id": r.ref["file_id"]},
                                        headers={**HEADERS, "Api-Key": self.keys["opensubtitles"]})
                link = str((info or {}).get("link") or "")
                if not link:
                    raise SubtitleError("o OpenSubtitles não devolveu o link (cota diária?)")
                name = str(info.get("file_name") or "legenda.srt")
                resp = await self._request("GET", link)
            else:
                url = r.ref["url"]
                headers = {**HEADERS, "Authorization": self.keys["jimaku"]} if r.provider == "jimaku" else HEADERS
                resp = await self._request("GET", url, headers=headers)
                name = PurePosixPath(httpx.URL(url).path).name or "legenda.zip"
        except httpx.HTTPError as e:
            raise SubtitleError(self._redact(f"falha de rede: {e.__class__.__name__}")) from e
        except SubtitleError as e:
            raise SubtitleError(self._redact(str(e))) from e
        return extract_subtitle(name, resp.content, episode)
