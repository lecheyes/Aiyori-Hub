"""Cliente do Stremio Addon Protocol: manifesto, catálogo, meta, streams e legendas.

Só o Cinemeta (metadados oficiais) vem pré-instalado; os demais são colados pelo usuário. Toda URL passa pelo
anti-SSRF a cada redirecionamento, e a URL de um addon (pode carregar token) nunca é devolvida ao navegador."""
from __future__ import annotations

import asyncio
import hashlib
import html
import re
from urllib.parse import quote, urljoin, urlsplit

import httpx
from .httpclient import async_client

from .imghosts import safe_img
from .providers.base import check_url

CINEMETA_URL = "https://v3-cinemeta.strem.io/manifest.json"
# manifesto mínimo: a aba Cinema funciona antes da primeira atualização pela rede
CINEMETA_MANIFEST = {
    "id": "com.linvo.cinemeta", "name": "Cinemeta", "version": "3.0.0", "types": ["movie", "series"],
    "resources": ["catalog", "meta"], "idPrefixes": ["tt"],
    "catalogs": [{"type": t, "id": "top", "name": "Popular",
                  "extra": [{"name": "genre"}, {"name": "search"}, {"name": "skip"}]} for t in ("movie", "series")],
}
TYPES = ("movie", "series")
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 4
TIMEOUT = 7.0
MAX_ADDONS = 40
MAX_ROWS = 12
TTL = {"manifest": 86400, "catalog": 3600, "meta": 21600, "stream": 300, "subtitles": 3600}
HEADERS = {"User-Agent": "AiyoriHub", "Accept": "application/json"}
ID_RE = re.compile(r"[A-Za-z0-9_.\-]{1,80}(?::\d{1,4}){0,2}")
HASH_RE = re.compile(r"[0-9a-fA-F]{40}")
# usados quando o catálogo aceita `genre` mas o manifesto guardado não lista as opções (Cinemeta mínimo)
DEFAULT_GENRES = ("Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
                  "Fantasy", "History", "Horror", "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War", "Western")
DEFAULT_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.moeking.me:6969/announce",
    "udp://explodie.org:6969/announce",
    "https://tracker.tamersunion.org:443/announce",
    "https://tracker.loligirl.cn:443/announce",
)


class StremioError(Exception):
    pass


async def safe_request(client: httpx.AsyncClient, url: str, resolve: bool, headers: dict | None = None,
                       stream: bool = False) -> httpx.Response:
    """GET seguindo redirecionamentos à mão, com o anti-SSRF em cada salto."""
    for _ in range(MAX_REDIRECTS + 1):
        try:
            if resolve:
                await asyncio.to_thread(check_url, url, False, True)
            else:
                check_url(url)
        except ValueError as e:
            raise StremioError("addon:blocked_url") from e
        try:
            resp = await client.send(client.build_request("GET", url, headers=headers or {}), stream=stream)
        except httpx.HTTPError as e:
            raise StremioError(f"addon:no_response:{type(e).__name__}") from e
        if resp.is_redirect and resp.headers.get("location"):
            url = urljoin(str(resp.url), resp.headers["location"])
            await resp.aclose()
            continue
        return resp
    raise StremioError("addon:redirects")


def normalize_manifest_url(raw: str) -> str:
    """`stremio://host/.../manifest.json` → `https://...`; ValueError se não for um manifesto público."""
    url = str(raw or "").strip()
    if url.lower().startswith("stremio://"):
        url = "https://" + url[len("stremio://"):]
    if len(url) > 2000:
        raise ValueError("addon:url_too_long")
    try:
        check_url(url)
    except ValueError as e:
        raise ValueError("addon:blocked_url") from e
    url = url.split("#")[0]
    if not urlsplit(url).path.endswith("/manifest.json"):
        raise ValueError("addon:manifest_suffix")
    return url


def validate_manifest(m) -> dict:
    """Só os campos usados, com tipos conferidos."""
    if not isinstance(m, dict):
        raise ValueError("addon:bad_manifest")
    if not all(isinstance(m.get(k), str) and m[k].strip() for k in ("id", "name")):
        raise ValueError("addon:bad_manifest")
    resources = [r for r in m.get("resources") or []
                 if isinstance(r, str) or (isinstance(r, dict) and isinstance(r.get("name"), str))]
    catalogs = [c for c in m.get("catalogs") or []
                if isinstance(c, dict) and isinstance(c.get("type"), str) and isinstance(c.get("id"), str)]
    if not resources and not catalogs:
        raise ValueError("addon:no_resources")

    def strs(v):
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    return {"id": m["id"][:120], "name": m["name"][:80], "version": str(m.get("version") or "")[:20],
            "description": str(m.get("description") or "")[:300], "types": strs(m.get("types")),
            "resources": resources, "catalogs": catalogs[:60], "idPrefixes": strs(m.get("idPrefixes"))}


def addon_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def supports(manifest: dict, resource: str, mtype: str, vid: str) -> bool:
    for r in manifest.get("resources") or []:
        if r == resource:
            types, prefixes = manifest.get("types"), manifest.get("idPrefixes")
        elif isinstance(r, dict) and r.get("name") == resource:
            types = r.get("types") or manifest.get("types")
            prefixes = r.get("idPrefixes") or manifest.get("idPrefixes")
        else:
            continue
        if types and mtype not in types:
            continue
        if prefixes and not any(vid.startswith(p) for p in prefixes):
            continue
        return True
    return False


def extra_names(catalog: dict, required_only: bool = False) -> set[str]:
    out = {e.get("name") for e in catalog.get("extra") or []
           if isinstance(e, dict) and (not required_only or e.get("isRequired"))}
    legacy = catalog.get("extraRequired" if required_only else "extraSupported")
    return out | set(legacy or [])


def genre_options(catalog: dict) -> list[str]:
    for e in catalog.get("extra") or []:
        if isinstance(e, dict) and e.get("name") == "genre" and isinstance(e.get("options"), list):
            return [str(o)[:40] for o in e["options"] if isinstance(o, str)][:100]
    legacy = catalog.get("genres")
    if isinstance(legacy, list):
        return [str(o)[:40] for o in legacy if isinstance(o, str)][:100]
    return list(DEFAULT_GENRES) if "genre" in extra_names(catalog) else []


# ---- normalização do que vem dos addons ------------------------------------
def _year(v) -> int | None:
    m = re.search(r"(19|20)\d{2}", str(v or ""))
    return int(m.group(0)) if m else None


def _text(v, limit: int = 300) -> str:
    return html.unescape(str(v or ""))[:limit] if isinstance(v, (str, int, float)) else ""


def _names(v, limit: int = 8) -> list[str]:
    return [_text(x, 80) for x in v if isinstance(x, str)][:limit] if isinstance(v, list) else []


def norm_item(raw, fallback_type: str = "movie") -> dict | None:
    if not isinstance(raw, dict):
        return None
    vid = str(raw.get("id") or "")
    mtype = raw.get("type") if raw.get("type") in TYPES else fallback_type
    if not ID_RE.fullmatch(vid) or not raw.get("name"):
        return None
    return {"id": vid, "type": mtype, "title": _text(raw["name"]),
            "year": _year(raw.get("year") or raw.get("releaseInfo")),
            "poster": safe_img(raw.get("poster")), "backdrop": safe_img(raw.get("background")),
            "overview": _text(raw.get("description") or raw.get("overview") or raw.get("plot"), 2000), "rating": _text(raw.get("imdbRating"), 6),
            "genres": _names(raw.get("genres") or raw.get("genre"))}


def norm_meta(raw, mtype: str) -> dict | None:
    item = norm_item(raw, mtype)
    if not item:
        return None
    videos = []
    for v in raw.get("videos") or []:
        if not isinstance(v, dict) or not ID_RE.fullmatch(str(v.get("id") or "")):
            continue
        season, episode = v.get("season"), v.get("episode") or v.get("number")
        if not isinstance(season, int) or not isinstance(episode, int):
            continue
        videos.append({"id": v["id"], "season": season, "episode": episode,
                       "name": _text(v.get("name") or v.get("title")), "still": safe_img(v.get("thumbnail")),
                       "overview": _text(v.get("overview") or v.get("description"), 600),
                       "released": _text(v.get("released"), 10)})
    imdb = str(raw.get("imdb_id") or item["id"])
    credits = []
    for i, c in enumerate(raw.get("credits_cast") if isinstance(raw.get("credits_cast"), list) else []):
        if isinstance(c, dict) and isinstance(c.get("name"), str) and len(credits) < 20:
            path = c.get("profile_path")
            image = safe_img(f"https://image.tmdb.org/t/p/w185{path}") if isinstance(path, str) and path.startswith("/") else None
            credits.append({"name": _text(c["name"], 80), "character": _text(c.get("character"), 80),
                            "image": image or "", "role": "MAIN" if i < 5 else "SUPPORTING"})
    return {**item, "original_title": _text(raw.get("originalTitle") or raw.get("original_title")),
            "release_info": _text(raw.get("releaseInfo"), 20), "credits": credits, "imdb_id": imdb if re.fullmatch(r"tt\d{5,10}", imdb) else "", "cast": _names(raw.get("cast"), 12),
            "director": _names(raw.get("director"), 4), "runtime": _text(raw.get("runtime"), 20),
            "videos": sorted(videos, key=lambda v: (v["season"], v["episode"]))}


def norm_stream(raw) -> dict | None:
    """Fonte tocável. `url`/`infoHash` ficam só no servidor (o navegador recebe um token)."""
    if not isinstance(raw, dict):
        return None
    hints = raw.get("behaviorHints") if isinstance(raw.get("behaviorHints"), dict) else {}
    proxy = hints.get("proxyHeaders") if isinstance(hints.get("proxyHeaders"), dict) else {}
    request = proxy.get("request") if isinstance(proxy.get("request"), dict) else {}
    headers = {str(k): str(v) for k, v in request.items()
               if re.fullmatch(r"[A-Za-z0-9\-]{1,60}", str(k)) and "\n" not in str(v) and "\r" not in str(v)
               and str(k).lower() not in ("host", "content-length", "connection", "range")}
    idx = raw.get("fileIdx")
    out = {"name": _text(raw.get("name"), 120), "title": _text(raw.get("title") or raw.get("description"), 600),
           "filename": _text(hints.get("filename"), 250), "headers": headers,
           "size": hints.get("videoSize") if isinstance(hints.get("videoSize"), int) else None,
           "fileIdx": idx if isinstance(idx, int) and 0 <= idx < 100000 else None,
           "url": "", "infoHash": "", "trackers": []}
    if isinstance(raw.get("infoHash"), str) and HASH_RE.fullmatch(raw["infoHash"]):
        out["kind"], out["infoHash"] = "torrent", raw["infoHash"].lower()
        out["trackers"] = [s[8:] for s in raw.get("sources") or []
                           if isinstance(s, str) and s.startswith("tracker:")
                           and re.match(r"(udp|https?|wss?)://", s[8:])][:30]
    elif isinstance(raw.get("url"), str) and raw["url"].startswith(("http://", "https://")):
        out["kind"], out["url"] = "http", raw["url"]
    else:
        return None   # youtube/externalUrl: o player do Hub não toca
    return out


def magnet_for(stream: dict, title: str) -> str:
    parts = [f"magnet:?xt=urn:btih:{stream['infoHash']}", f"dn={quote(title[:150], safe='')}"]
    trackers = list(dict.fromkeys([*(stream.get("trackers") or []), *DEFAULT_TRACKERS]))[:35]
    parts += [f"tr={quote(t, safe='')}" for t in trackers]
    return "&".join(parts)


class StremioClient:
    def __init__(self, db, transport: httpx.AsyncBaseTransport | None = None, timeout: float = TIMEOUT):
        self.db = db
        self.transport = transport
        self.timeout = timeout
        db.stremio_seed(addon_id(CINEMETA_URL), CINEMETA_URL, CINEMETA_MANIFEST)

    def client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return async_client(transport=self.transport, timeout=timeout or self.timeout,
                                 follow_redirects=False, headers=HEADERS)

    async def _fetch(self, url: str) -> dict:
        async with self.client() as client:
            resp = await safe_request(client, url, self.transport is None)
            if resp.status_code >= 400:
                raise StremioError(f"addon:http:{resp.status_code}")
            if len(resp.content) > MAX_BYTES:
                raise StremioError("addon:too_big")
            try:
                data = resp.json()
            except ValueError as e:
                raise StremioError("addon:not_json") from e
        if not isinstance(data, dict):
            raise StremioError("addon:not_json")
        return data

    async def get_json(self, url: str, kind: str) -> tuple[dict, bool]:
        """(dados, veio_do_cache_velho). Cache fresco → rede → cache velho → StremioError."""
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        hit = self.db.stremio_cache_get(key, TTL[kind])
        if hit is not None:
            return hit, False
        try:
            data = await asyncio.wait_for(self._fetch(url), self.timeout + 1)
        except (StremioError, asyncio.TimeoutError) as e:
            old = self.db.stremio_cache_get(key)
            if old is not None:
                return old, True
            raise StremioError(str(e) or "addon:timeout") from e
        self.db.stremio_cache_put(key, data)
        return data, False

    def resource_url(self, addon: dict, resource: str, mtype: str, vid: str, extra: dict | None = None) -> str:
        base = addon["url"].split("?")[0][: -len("/manifest.json")]
        path = f"{base}/{resource}/{quote(mtype, safe='')}/{quote(vid, safe=':')}"
        if extra:
            path += "/" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in extra.items())
        return path + ".json"

    # ---- addons ---------------------------------------------------------------
    def addons(self, enabled_only: bool = False, scope: str = "cinema") -> list[dict]:
        return [a for a in self.db.stremio_addons(scope) if a["enabled"] or not enabled_only]

    def public(self, a: dict) -> dict:
        m = a["manifest"]
        return {"id": a["id"], "name": m["name"], "version": m.get("version", ""),
                "description": m.get("description", ""), "host": urlsplit(a["url"]).hostname or "",
                "enabled": bool(a["enabled"]), "official": a["url"] == CINEMETA_URL, "types": m.get("types") or [],
                "resources": [r if isinstance(r, str) else r["name"] for r in m.get("resources") or []]}

    async def install(self, raw_url: str, scope: str = "cinema") -> dict:
        url = normalize_manifest_url(raw_url)
        if len(self.addons(scope=scope)) >= MAX_ADDONS:
            raise ValueError("addon:limit")
        manifest = validate_manifest(await self._fetch(url))
        if scope == "anime":
            names = {r if isinstance(r, str) else r["name"] for r in manifest.get("resources") or []}
            if not names & {"stream", "subtitles"}:
                raise ValueError("addon:no_stream")
        aid = addon_id(url if scope == "cinema" else f"{scope}|{url}")
        self.db.stremio_upsert(aid, url, manifest, scope)
        return self.public(next(a for a in self.addons(scope=scope) if a["id"] == aid))

    # ---- agregação -------------------------------------------------------------
    async def _each(self, jobs: list[tuple[dict, str, str]]) -> list[tuple[dict, dict | None, str, bool]]:
        """Pedidos em paralelo; falha de um addon vira mensagem dele, nunca derruba os demais."""
        async def one(addon: dict, url: str, kind: str):
            try:
                data, stale = await self.get_json(url, kind)
                return addon, data, "", stale
            except StremioError as e:
                return addon, None, str(e), False
        return await asyncio.gather(*(one(*j) for j in jobs))

    async def home(self, mtype: str = "", genre: str = "") -> dict:
        jobs, catalogs = [], []
        for a in self.addons(True):
            for c in a["manifest"].get("catalogs") or []:
                if c["type"] not in TYPES or (mtype and c["type"] != mtype) or extra_names(c, True):
                    continue
                if genre and "genre" not in extra_names(c):
                    continue
                if len(jobs) < MAX_ROWS:
                    jobs.append((a, self.resource_url(a, "catalog", c["type"], c["id"],
                                                      {"genre": genre} if genre else None), "catalog"))
                    catalogs.append(c)
        rows = []
        for c, (a, data, error, stale) in zip(catalogs, await self._each(jobs)):
            items = [i for i in (norm_item(x, c["type"]) for x in (data or {}).get("metas") or []) if i][:40]
            rows.append({"addon": a["manifest"]["name"], "official": a["url"] == CINEMETA_URL, "type": c["type"],
                         "id": c["id"], "name": str(c.get("name") or c["id"])[:60], "items": items,
                         "error": error, "stale": stale})
        return {"rows": rows}

    def restore_official(self) -> None:
        self.db.stremio_upsert(addon_id(CINEMETA_URL), CINEMETA_URL, CINEMETA_MANIFEST)

    async def _catalogs(self, mtype: str) -> list[tuple[dict, dict]]:
        """(addon, catálogo) do tipo. O manifesto do Cinemeta é atualizado pela rede (com cache) para trazer os gêneros."""
        out = []
        for a in self.addons(True):
            catalogs = a["manifest"].get("catalogs") or []
            if a["url"] == CINEMETA_URL:
                try:
                    fresh = validate_manifest((await self.get_json(CINEMETA_URL, "manifest"))[0])
                    catalogs = fresh["catalogs"] or catalogs
                except (ValueError, StremioError):
                    pass
            out += [(a, c) for c in catalogs if c.get("type") == mtype and isinstance(c.get("id"), str)]
        return out

    @staticmethod
    def _catalog_view(a: dict, c: dict) -> dict:
        names = extra_names(c)
        return {"key": f"{a['id']}:{c['id']}", "id": c["id"], "name": str(c.get("name") or c["id"])[:60],
                "addon": a["manifest"]["name"], "official": a["url"] == CINEMETA_URL, "genres": genre_options(c),
                "skip": "skip" in names, "search": "search" in names}

    async def catalogs(self, mtype: str) -> dict:
        """Catálogos navegáveis (sem extra obrigatório) e seus gêneros."""
        return {"catalogs": [self._catalog_view(a, c) for a, c in await self._catalogs(mtype)
                             if not extra_names(c, True)]}

    async def discover(self, mtype: str, key: str = "", genre: str = "", year: int = 0, q: str = "",
                       skip: int = 0) -> dict:
        every = await self._catalogs(mtype)
        usable = [(a, c) for a, c in every if not extra_names(c, True)]
        if q:
            usable = [(a, c) for a, c in usable if "search" in extra_names(c)]
        elif genre:
            usable = [(a, c) for a, c in usable if "genre" in extra_names(c)]
        pick = next(((a, c) for a, c in usable if f"{a['id']}:{c['id']}" == key), usable[0] if usable else None)
        if pick is None:
            return {"items": [], "skip_next": 0, "has_more": False, "error": "", "stale": False}
        a, c = pick
        extra = {}
        # o Cinemeta tem um catálogo próprio por ano, que recebe o ano no parâmetro `genre`
        by_year = None
        if year and not genre and not q and a["url"] == CINEMETA_URL:
            by_year = next((y for x, y in every if x["id"] == a["id"] and y["id"] == "year"), None)
        if by_year:
            c, extra = by_year, {"genre": year}
        if genre and "genre" in extra_names(c):
            extra["genre"] = genre
        if q:
            extra["search"] = q
        pages = "skip" in extra_names(c)
        if skip and pages:
            extra["skip"] = skip
        _, data, error, stale = (await self._each(
            [(a, self.resource_url(a, "catalog", mtype, c["id"], extra or None), "catalog")]))[0]
        raw = (data or {}).get("metas") or []
        items = [i for i in (norm_item(x, mtype) for x in raw) if i and (not year or i["year"] == year)]
        return {"items": items[:200], "skip_next": skip + len(raw), "has_more": pages and bool(raw),
                "error": error, "stale": stale}

    async def search(self, q: str, mtype: str = "") -> dict:
        q = q.strip()[:120]
        if not q:
            return {"items": [], "errors": []}
        jobs, types = [], []
        for a in self.addons(True):
            for c in a["manifest"].get("catalogs") or []:
                if c["type"] in TYPES and (not mtype or c["type"] == mtype) and "search" in extra_names(c) \
                        and len(jobs) < MAX_ROWS:
                    jobs.append((a, self.resource_url(a, "catalog", c["type"], c["id"], {"search": q}), "catalog"))
                    types.append(c["type"])
        items, errors, seen = [], [], set()
        for t, (a, data, error, _) in zip(types, await self._each(jobs)):
            if error:
                errors.append({"addon": a["manifest"]["name"], "error": error})
            for x in (data or {}).get("metas") or []:
                i = norm_item(x, t)
                if i and (i["type"], i["id"]) not in seen:
                    seen.add((i["type"], i["id"]))
                    items.append(i)
        return {"items": items[:80], "errors": errors}

    def _jobs_for(self, resource: str, mtype: str, vid: str) -> list[tuple[dict, str, str]]:
        return [(a, self.resource_url(a, resource, mtype, vid), resource) for a in self.addons(True)
                if supports(a["manifest"], resource, mtype, vid)]

    async def meta(self, mtype: str, vid: str) -> dict:
        errors = []
        for a, data, error, stale in await self._each(self._jobs_for("meta", mtype, vid)):
            item = norm_meta((data or {}).get("meta"), mtype)
            if item:
                return {"item": item, "stale": stale, "errors": errors}
            if error:
                errors.append({"addon": a["manifest"]["name"], "error": error})
        return {"item": None, "stale": False, "errors": errors}

    async def streams(self, mtype: str, vid: str) -> list[dict]:
        """Um grupo por addon: {addon, streams, error}."""
        out = []
        for a, data, error, _ in await self._each(self._jobs_for("stream", mtype, vid)):
            found = [s for s in (norm_stream(x) for x in (data or {}).get("streams") or []) if s][:80]
            out.append({"addon": a["manifest"]["name"], "streams": found, "error": error})
        return out

    async def subtitles(self, mtype: str, vid: str) -> list[dict]:
        out = []
        for a, data, _, _ in await self._each(self._jobs_for("subtitles", mtype, vid)):
            for s in (data or {}).get("subtitles") or []:
                if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"].startswith("http"):
                    out.append({"url": s["url"], "lang": _text(s.get("lang"), 12), "addon": a["manifest"]["name"]})
        return out

    async def download_text(self, url: str) -> str:
        async with self.client() as client:
            resp = await safe_request(client, url, self.transport is None)
            if resp.status_code >= 400 or len(resp.content) > MAX_BYTES:
                raise StremioError("addon:subtitle")
            raw = resp.content
        for enc in ("utf-8-sig", "cp1252"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")
