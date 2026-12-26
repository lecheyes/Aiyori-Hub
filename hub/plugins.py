"""Motor declarativo unificado de Plugins (Animes e Cinema) — zero execução arbitrária de código.

Suporta:
- Aiyori Plugin Manifest v1 (rss_nyaa, torznab, json_search)
- Stremio Addon manifest.json nativo (auto-detectado -> cinema_addon / scope=cinema)
- Catálogo built-in neutro em 1 clique + registros JSON comunitários externos
- Ponte transparente com ProviderRegistry (data/providers) e stremio_addons (SQLite)
- Anti-SSRF estrito via check_url em toda URL e em cada redirecionamento (follow_redirects=False)
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from .httpclient import async_client
from .providers.base import BaseProvider, check_url
from .providers.drivers import DRIVERS, JSON_FIELDS
from .providers.registry import MASK, ProviderRegistry, _is_loopback, fill_query, slug
from .stremio import (
    CINEMETA_MANIFEST,
    CINEMETA_URL,
    StremioClient,
    addon_id as stremio_addon_id,
    normalize_manifest_url,
    validate_manifest as validate_stremio_manifest,
)

MAX_MANIFEST_BYTES = 128 * 1024
MAX_HEALTH_BYTES = 2 * 1024 * 1024
MAX_CATALOG_BYTES = 512 * 1024
MAX_CATALOG_ITEMS = 100
MAX_PLUGINS = 100
MAX_REGISTRIES = 20
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 10.0
HEALTH_TIMEOUT = 5.0

PLUGIN_ID_RX = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
HEADER_NAME_RX = re.compile(r"^[A-Za-z0-9\-]{1,60}$")
CAT_RX = re.compile(r"^[A-Za-z0-9_, -]{0,100}$")
APIKEY_RX = re.compile(r"^[!-~]{1,200}$")
VER_NUM_RX = re.compile(r"\d+")

VALID_KINDS = ("anime_indexer", "cinema_addon", "subtitle_provider")
VALID_SCOPES = ("anime", "cinema", "both")
VALID_ADAPTERS = ("rss_nyaa", "torznab", "json_search", "stremio")
ADAPTER_TO_DRIVER = {"rss_nyaa": "rss_xml", "torznab": "torznab", "json_search": "json_feed"}
DRIVER_TO_ADAPTER = {"rss_xml": "rss_nyaa", "torznab": "torznab", "json_feed": "json_search"}

FORBIDDEN_EXEC_KEYS = ("script", "code", "eval", "exec", "js", "python", "command", "shell", "wasm")
SECRET_KEYS = ("apikey", "token", "secret", "password", "auth")
HEADERS = {"User-Agent": "AiyoriHub/3.0", "Accept": "application/json, application/xml, */*"}


class PluginError(ValueError):
    """Erro de validação, SSRF ou contrato declarativo de plugin."""


# Templates neutros do catálogo interno (zero domínios de trackers).
BUILTIN_CATALOG: tuple[dict, ...] = (
    {
        "id": "anime-rss-standard",
        "name": "RSS Indexer (Anime)",
        "version": "1.0.0",
        "kind": "anime_indexer",
        "scope": "anime",
        "adapter": "rss_nyaa",
        "base_url": "https://feed.example",
        "search_template": "https://feed.example/rss?q={query}",
        "categories": "",
        "nsfw": False,
        "description": "Declarative RSS/XML template for anime indexers.",
        "tags": ["rss", "anime"],
        "source": "builtin",
        "is_template": True,
    },
    {
        "id": "anime-json-api",
        "name": "JSON Indexer (Anime)",
        "version": "1.0.0",
        "kind": "anime_indexer",
        "scope": "anime",
        "adapter": "json_search",
        "base_url": "https://feed.example",
        "search_template": "https://feed.example/api/search?q={query}",
        "categories": "",
        "nsfw": False,
        "description": "Declarative JSON template for release search APIs.",
        "tags": ["json", "anime"],
        "source": "builtin",
        "is_template": True,
    },
    {
        "id": "anime-torznab",
        "name": "Torznab Indexer (Anime)",
        "version": "1.0.0",
        "kind": "anime_indexer",
        "scope": "anime",
        "adapter": "torznab",
        "base_url": "https://indexer.example",
        "search_template": "https://indexer.example/api",
        "categories": "5070",
        "nsfw": False,
        "description": "Declarative Torznab template compatible with Prowlarr, Jackett and anime indexers.",
        "tags": ["torznab", "anime"],
        "source": "builtin",
        "is_template": True,
    },
    {
        "id": "com.linvo.cinemeta",
        "name": "Cinemeta",
        "version": str(CINEMETA_MANIFEST.get("version") or "3.0.0"),
        "kind": "cinema_addon",
        "scope": "cinema",
        "adapter": "stremio",
        "manifest_url": CINEMETA_URL,
        "official": True,
        "manifest": copy.deepcopy(CINEMETA_MANIFEST),
        "description": "Official movie and series metadata and catalogs (Stremio).",
        "tags": ["stremio", "catalog", "meta"],
        "source": "builtin",
    },
    {
        "id": "subs-json-provider",
        "name": "Subtitle Provider (JSON)",
        "version": "1.0.0",
        "kind": "subtitle_provider",
        "scope": "both",
        "adapter": "json_search",
        "base_url": "https://subs.example",
        "search_template": "https://subs.example/api/search?q={query}",
        "categories": "",
        "nsfw": False,
        "description": "Declarative template for external subtitle sources.",
        "tags": ["subtitles"],
        "source": "builtin",
        "is_template": True,
    },
)


def _version_tuple(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in VER_NUM_RX.findall(str(ver or ""))[:4]]
    return tuple(nums) if nums else (0,)


def _is_newer(candidate: str, current: str) -> bool:
    if not candidate or candidate == current:
        return False
    return _version_tuple(candidate) > _version_tuple(current)


def _check_safe_id(raw_id: str) -> str:
    pid = str(raw_id or "").strip().lower()
    if not pid or ".." in pid or not PLUGIN_ID_RX.fullmatch(pid):
        raise PluginError("id de plugin inválido (use 2–80 caracteres: a-z, 0-9, ., _, -)")
    return pid


def _normalize_id_from_name(raw_id: str, fallback: str) -> str:
    cand = str(raw_id or "").strip().lower()
    cand = re.sub(r"[^a-z0-9._-]+", "-", cand).strip("._-")
    cand = re.sub(r"\.{2,}", ".", cand)[:80]
    if cand and len(cand) >= 2 and PLUGIN_ID_RX.fullmatch(cand):
        return cand
    s = slug(fallback)
    if len(s) >= 2 and PLUGIN_ID_RX.fullmatch(s):
        return s
    return "plugin-" + re.sub(r"[^a-z0-9]+", "", str(abs(hash(fallback))))[:8]


def _check_public_url(url: str, *, allow_local: bool = False, resolve: bool = False,
                      allow_template: bool = False) -> str:
    clean = str(url or "").strip()
    if not clean:
        raise PluginError("URL obrigatória")
    if len(clean) > 2000:
        raise PluginError("URL longa demais")
    cand = clean
    if allow_template:
        cand = cand.replace("{query}", "x").replace("{episode}", "1")
    try:
        check_url(cand, allow_local=allow_local, resolve=resolve)
    except ValueError as e:
        raise PluginError(f"URL bloqueada: {e}") from e
    return clean


def _origin_of(url: str) -> str:
    try:
        u = urlsplit(str(url or "").replace("{query}", "x").replace("{episode}", "1"))
        if u.scheme in ("http", "https") and u.hostname:
            host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
            port = f":{u.port}" if u.port else ""
            return f"{u.scheme}://{host}{port}"
    except ValueError:
        pass
    return ""


def _host_of(url: str) -> str:
    try:
        return urlsplit(str(url or "").replace("{query}", "x")).hostname or ""
    except ValueError:
        return ""


def _clean_headers(raw) -> dict[str, str]:
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise PluginError("headers precisa ser um objeto JSON")
    out: dict[str, str] = {}
    for k, v in list(raw.items())[:10]:
        ks = str(k).strip()
        vs = str(v or "").strip()
        if not HEADER_NAME_RX.fullmatch(ks) or "\n" in vs or "\r" in vs:
            raise PluginError("header inválido no manifesto")
        if ks.lower() in ("host", "content-length", "connection"):
            continue
        if len(vs) > 500:
            raise PluginError("valor de header longo demais")
        out[ks] = vs
    return out


def _clean_apikey(raw) -> str:
    if raw is None or raw == MASK:
        return ""
    key = str(raw).strip()
    if not key:
        return ""
    if "•" in key:
        return ""
    if not APIKEY_RX.fullmatch(key):
        raise PluginError("apikey com formato inválido")
    return key


def _clean_tags(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(t).strip()[:24] for t in raw if isinstance(t, (str, int)) and str(t).strip()][:8]


def _clean_categories(raw) -> str:
    if raw is None:
        return ""
    if isinstance(raw, list):
        val = ",".join(str(x).strip() for x in raw if str(x).strip())
    else:
        val = str(raw).strip()
    val = val.replace(" ", "")
    if not CAT_RX.fullmatch(val):
        raise PluginError("categorias inválidas")
    return val


def is_tokenized_url(url: str, adapter: str = "") -> bool:
    """True se a URL pode carregar token embutido (query ou caminho customizado de addon Stremio)."""
    u = str(url or "").strip()
    if not u:
        return False
    try:
        parts = urlsplit(u)
    except ValueError:
        return True
    if parts.query:
        return True
    if adapter == "stremio" and parts.path != "/manifest.json":
        return True
    return False


def strip_manifest_secrets(manifest: dict) -> dict:
    """Remove credenciais, headers e segredos do manifesto (para backups sem chaves e diagnósticos)."""
    out = copy.deepcopy(manifest) if isinstance(manifest, dict) else {}
    for k in SECRET_KEYS:
        out.pop(k, None)
    out.pop("headers", None)
    murl = str(out.get("manifest_url") or "")
    if murl and is_tokenized_url(murl, str(out.get("adapter") or "")):
        out["manifest_url"] = ""
    return out


def extract_manifest_secrets(manifest: dict) -> list[str]:
    """Extrai valores sensíveis de um manifesto de plugin para redação em logs/diagnósticos."""
    found: list[str] = []
    if not isinstance(manifest, dict):
        return found
    for k in SECRET_KEYS:
        val = manifest.get(k)
        if isinstance(val, str) and len(val.strip()) >= 4:
            found.append(val.strip())
    headers = manifest.get("headers")
    if isinstance(headers, dict):
        for v in headers.values():
            if isinstance(v, str) and len(v.strip()) >= 4:
                found.append(v.strip())
    murl = str(manifest.get("manifest_url") or "").strip()
    if murl and len(murl) >= 8 and is_tokenized_url(murl, str(manifest.get("adapter") or "")):
        found.append(murl)
        parts = urlsplit(murl)
        if parts.path and parts.path != "/manifest.json":
            prefix = parts.path.rsplit("/manifest.json", 1)[0].strip("/")
            if len(prefix) >= 8:
                found.append(prefix)
    return found


def _redact_text(text: str, manifest: dict) -> str:
    out = str(text or "")
    for sec in sorted(set(extract_manifest_secrets(manifest)), key=len, reverse=True):
        out = out.replace(sec, "<REDACTED>")
    return out


async def safe_fetch_bytes(
    url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = FETCH_TIMEOUT,
    max_bytes: int = MAX_MANIFEST_BYTES,
    headers: dict[str, str] | None = None,
    allow_local: bool = False,
) -> tuple[httpx.Response, str]:
    """GET seguro com anti-SSRF a cada salto de redirecionamento e teto estrito de bytes."""
    cur = str(url or "").strip()
    if cur.lower().startswith("stremio://"):
        cur = "https://" + cur[len("stremio://"):]
    req_headers = {**HEADERS, **(headers or {})}
    async with async_client(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        headers=req_headers,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                if transport is None:
                    await asyncio.to_thread(check_url, cur, allow_local, True)
                else:
                    check_url(cur, allow_local, False)
            except ValueError as e:
                raise PluginError(f"URL bloqueada: {e}") from e
            try:
                resp = await client.get(cur)
            except httpx.TimeoutException as e:
                raise PluginError(f"tempo esgotado ({e.__class__.__name__})") from e
            except httpx.HTTPError as e:
                raise PluginError(f"falha de rede ({e.__class__.__name__})") from e
            if resp.is_redirect and resp.headers.get("location"):
                cur = urljoin(str(resp.url), resp.headers["location"])
                continue
            if len(resp.content) > max_bytes:
                raise PluginError(f"resposta excede o limite de {max_bytes // 1024} KB")
            return resp, cur
    raise PluginError("redirecionamentos demais")


def detect_and_validate_manifest(
    raw: dict,
    *,
    manifest_url: str = "",
    scope_override: str | None = None,
    allow_local: bool = False,
    apikey: str = "",
    headers: dict | None = None,
) -> dict:
    """Auto-detecta e valida Aiyori Plugin Manifest v1 ou Stremio manifest.json."""
    if not isinstance(raw, dict):
        raise PluginError("manifesto precisa ser um objeto JSON")
    raw_bytes = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    if len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise PluginError("manifesto excede o limite máximo de 128 KB")

    for bad_key in FORBIDDEN_EXEC_KEYS:
        val = raw.get(bad_key)
        if val not in (None, "", False, [], {}):
            raise PluginError(f"campo executável não permitido no manifesto: {bad_key}")

    raw_adapter = str(raw.get("adapter") or "").strip().lower()
    is_stremio = raw_adapter == "stremio" or (
        not raw_adapter and ("resources" in raw or "catalogs" in raw)
    )

    if scope_override is not None and scope_override != "":
        sc_ov = str(scope_override).strip().lower()
        if sc_ov not in VALID_SCOPES:
            raise PluginError("escopo inválido (use anime, cinema ou both)")
    else:
        sc_ov = None

    clean_hdrs = _clean_headers(headers if headers is not None else raw.get("headers"))
    clean_key = _clean_apikey(apikey if apikey else raw.get("apikey"))

    if is_stremio:
        stremio_src = raw.get("stremio_manifest") if isinstance(raw.get("stremio_manifest"), dict) else raw
        try:
            sm = validate_stremio_manifest(stremio_src)
        except ValueError as e:
            raise PluginError(str(e)) from e

        murl = str(manifest_url or raw.get("manifest_url") or "").strip()
        if murl:
            try:
                murl = normalize_manifest_url(murl)
            except ValueError as e:
                raise PluginError(f"URL de manifesto bloqueada: {e}") from e

        raw_stremio_id = str(raw.get("id") or sm["id"]).strip()
        if not raw_stremio_id or ".." in raw_stremio_id:
            raise PluginError("id de plugin inválido (use 2–80 caracteres: a-z, 0-9, ., _, -)")
        pid = _normalize_id_from_name(raw_stremio_id, sm["name"])
        scope = sc_ov or str(raw.get("scope") or "cinema").strip().lower()
        if scope not in VALID_SCOPES:
            raise PluginError("escopo inválido (use anime, cinema ou both)")
        kind = str(raw.get("kind") or "cinema_addon").strip().lower()
        if kind not in VALID_KINDS:
            raise PluginError("tipo de plugin inválido")
        out: dict = {
            "id": pid,
            "name": str(raw.get("name") or sm["name"]).strip()[:80],
            "version": str(raw.get("version") or sm.get("version") or "1.0.0").strip()[:32] or "1.0.0",
            "description": str(raw.get("description") or sm.get("description") or "").strip()[:300],
            "kind": kind,
            "scope": scope,
            "adapter": "stremio",
            "manifest_url": murl,
            "base_url": _origin_of(murl) if murl else "",
            "official": murl == CINEMETA_URL or bool(raw.get("official", False)),
            "nsfw": bool(raw.get("nsfw", False)),
            "tags": _clean_tags(raw.get("tags")) or ["stremio"],
            "stremio_manifest": sm,
        }
        if clean_key:
            out["apikey"] = clean_key
        if clean_hdrs:
            out["headers"] = clean_hdrs
        return out

    # Aiyori Plugin Manifest v1
    pid = _check_safe_id(str(raw.get("id") or "").lower())
    name = str(raw.get("name") or "").strip()[:80]
    if not name:
        raise PluginError("informe o nome do plugin")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in VALID_KINDS:
        raise PluginError(f"tipo inválido (use {', '.join(VALID_KINDS)})")
    if raw_adapter not in ADAPTER_TO_DRIVER:
        raise PluginError(f"adapter inválido (use {', '.join(VALID_ADAPTERS)})")

    default_scope = "anime" if kind == "anime_indexer" else "cinema" if kind == "cinema_addon" else "both"
    scope = sc_ov or str(raw.get("scope") or default_scope).strip().lower()
    if scope not in VALID_SCOPES:
        raise PluginError("escopo inválido (use anime, cinema ou both)")

    version = str(raw.get("version") or "1.0.0").strip()[:32] or "1.0.0"
    search_tpl = fill_query(str(raw.get("search_template") or raw.get("url") or "").strip())
    base_url = str(raw.get("base_url") or "").strip()
    if not search_tpl and base_url:
        search_tpl = base_url
    if not base_url and search_tpl:
        base_url = _origin_of(search_tpl)
    if not search_tpl:
        raise PluginError("informe base_url ou search_template")

    effective_local = bool(allow_local and raw.get("local", False))
    _check_public_url(search_tpl, allow_local=effective_local, allow_template=True)
    if base_url:
        _check_public_url(base_url, allow_local=effective_local, allow_template=False)

    murl = str(manifest_url or raw.get("manifest_url") or "").strip()
    if murl:
        _check_public_url(murl, allow_local=False)

    site_url = str(raw.get("site_url") or "").strip()
    if site_url:
        _check_public_url(site_url, allow_local=effective_local)

    out = {
        "id": pid,
        "name": name,
        "version": version,
        "description": str(raw.get("description") or "").strip()[:300],
        "kind": kind,
        "scope": scope,
        "adapter": raw_adapter,
        "manifest_url": murl,
        "base_url": base_url,
        "search_template": search_tpl,
        "site_url": site_url or base_url,
        "categories": _clean_categories(raw.get("categories")),
        "nsfw": bool(raw.get("nsfw", False)),
        "local": effective_local,
        "filter_local": bool(raw.get("filter_local", False)),
        "tags": _clean_tags(raw.get("tags")) or [raw_adapter],
    }
    if raw_adapter == "json_search":
        items_path = str(raw.get("items_path") or "").strip()
        if len(items_path) > 200:
            raise PluginError("items_path longo demais")
        fields = raw.get("fields") or {}
        if not isinstance(fields, dict):
            raise PluginError("fields precisa ser um objeto")
        clean_fields: dict[str, str] = {}
        for k, v in fields.items():
            if k not in JSON_FIELDS:
                raise PluginError(f"campo desconhecido em fields: {k}")
            if not isinstance(v, str) or len(v) > 100:
                raise PluginError(f"fields.{k} precisa ser texto curto")
            clean_fields[k] = v.strip()
        out["items_path"] = items_path
        out["fields"] = clean_fields
    if clean_key:
        out["apikey"] = clean_key
    if clean_hdrs:
        out["headers"] = clean_hdrs
    return out


def public_plugin(rec: dict) -> dict:
    """Visão sanitizada de um plugin para a API/navegador (sem credenciais nem URLs com token)."""
    m = rec.get("manifest") if isinstance(rec.get("manifest"), dict) else {}
    adapter = str(m.get("adapter") or ("stremio" if rec.get("kind") == "cinema_addon" else "rss_nyaa"))
    murl = str(rec.get("manifest_url") or m.get("manifest_url") or "")
    target_for_host = murl or str(m.get("base_url") or m.get("search_template") or "")
    sm = m.get("stremio_manifest") if isinstance(m.get("stremio_manifest"), dict) else {}
    resources = [
        r if isinstance(r, str) else str(r.get("name") or "")
        for r in (sm.get("resources") or [])
    ]
    types = [str(t) for t in (sm.get("types") or [])]
    has_key = bool(m.get("apikey"))
    has_headers = bool(m.get("headers"))
    has_token_url = is_tokenized_url(murl, adapter)
    return {
        "id": rec["id"],
        "name": rec["name"],
        "version": rec.get("version") or "1.0.0",
        "description": str(m.get("description") or "")[:300],
        "kind": rec["kind"],
        "scope": rec["scope"],
        "adapter": adapter,
        "enabled": bool(rec.get("enabled")),
        "health_status": rec.get("health_status") or "unknown",
        "health_checked_at": rec.get("health_checked_at"),
        "installed_at": rec.get("installed_at"),
        "updated_at": rec.get("updated_at"),
        "host": _host_of(target_for_host),
        "official": bool(m.get("official") or murl == CINEMETA_URL),
        "nsfw": bool(m.get("nsfw", False)),
        "local": bool(m.get("local", False)),
        "categories": str(m.get("categories") or ""),
        "tags": _clean_tags(m.get("tags")),
        "resources": [r for r in resources if r],
        "types": types,
        "has_apikey": has_key,
        "has_credentials": bool(has_key or has_headers or has_token_url),
        "has_manifest_url": bool(murl),
        "registry_url": str(rec.get("registry_url") or ""),
        "source": "registry" if rec.get("registry_url") else (
            "builtin" if any(b["id"] == rec["id"] for b in BUILTIN_CATALOG) else (
                "legacy" if m.get("legacy_provider") else "custom"
            )
        ),
        "legacy_provider": bool(m.get("legacy_provider", False)),
        "can_test_search": bool(adapter in ADAPTER_TO_DRIVER and rec["kind"] == "anime_indexer"),
        "sort_order": int(rec.get("sort_order") or 0),
    }


def _scope_matches(item_scope: str, filter_scope: str) -> bool:
    fs = (filter_scope or "all").strip().lower()
    if fs in ("", "all"):
        return True
    sc = (item_scope or "both").strip().lower()
    return sc == fs or sc == "both"


class PluginManager:
    """Gerencia instalação, catálogo, registros externos, saúde e bridge com Animes/Cinema."""

    def __init__(
        self,
        *,
        db,
        provider_registry: ProviderRegistry,
        stremio: StremioClient,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.db = db
        self.registry = provider_registry
        self.stremio = stremio
        self.transport = transport

    # ---- migração / sincronia transparente com provedores/addons legados ------
    def sync_legacy(self) -> None:
        existing = {r["id"]: r for r in self.db.plugins_list()}

        # 1) Addons de Cinema (stremio_addons scope='cinema')
        cinema_addons = self.stremio.addons(enabled_only=False, scope="cinema")
        live_stremio_aids = {a["id"] for a in cinema_addons}
        for a in cinema_addons:
            aid = a["id"]
            sm = a["manifest"]
            pid = None
            for cur_id, cur_rec in existing.items():
                if (cur_rec["manifest"] or {}).get("stremio_aid") == aid:
                    pid = cur_id
                    break
            if pid is None:
                pid = _normalize_id_from_name(str(sm.get("id") or ""), f"stremio-{aid}")
                if pid in existing and existing[pid]["manifest"].get("adapter") != "stremio":
                    pid = _normalize_id_from_name(f"stremio-{aid}", f"stremio-{aid}")
            cur = existing.get(pid)
            murl = str(a.get("url") or "")
            if cur is None:
                manifest = {
                    "id": pid,
                    "name": str(sm.get("name") or pid)[:80],
                    "version": str(sm.get("version") or "1.0.0")[:32] or "1.0.0",
                    "description": str(sm.get("description") or "")[:300],
                    "kind": "cinema_addon",
                    "scope": "cinema",
                    "adapter": "stremio",
                    "manifest_url": murl,
                    "base_url": _origin_of(murl),
                    "official": murl == CINEMETA_URL,
                    "tags": ["stremio"],
                    "stremio_manifest": sm,
                    "stremio_aid": aid,
                }
                saved = self.db.plugin_upsert({
                    "id": pid,
                    "name": manifest["name"],
                    "version": manifest["version"],
                    "kind": "cinema_addon",
                    "scope": "cinema",
                    "manifest_url": murl,
                    "registry_url": "",
                    "manifest": manifest,
                    "enabled": bool(a["enabled"]),
                })
                existing[pid] = saved
            else:
                if bool(cur["enabled"]) != bool(a["enabled"]):
                    self.db.plugin_set_enabled(pid, bool(a["enabled"]))
                    cur["enabled"] = bool(a["enabled"])
                if (cur["manifest"] or {}).get("stremio_aid") != aid:
                    m = dict(cur["manifest"] or {})
                    m["stremio_aid"] = aid
                    m["stremio_manifest"] = sm
                    m["manifest_url"] = murl
                    saved = self.db.plugin_upsert({**cur, "manifest": m, "manifest_url": murl})
                    existing[pid] = saved

        for cur_id, cur_rec in list(existing.items()):
            m = cur_rec.get("manifest") or {}
            aid = m.get("stremio_aid")
            if m.get("adapter") == "stremio" and aid and cur_rec.get("scope") == "cinema" and aid not in live_stremio_aids:
                self.db.plugin_delete(cur_id)
                existing.pop(cur_id, None)

        # 2) Provedores legados em data/providers/*.json
        legacy_profs = self.registry.profiles()
        live_legacy_ids: set[str] = set()
        for p in legacy_profs:
            pid = _normalize_id_from_name(str(p.get("id") or ""), str(p.get("name") or "provider"))
            live_legacy_ids.add(pid)
            adapter = DRIVER_TO_ADAPTER.get(str(p.get("driver") or ""), "rss_nyaa")
            manifest = {
                "id": pid,
                "name": str(p.get("name") or pid)[:80],
                "version": "1.0.0",
                "description": str(p.get("description") or "")[:300],
                "kind": "anime_indexer",
                "scope": "anime",
                "adapter": adapter,
                "manifest_url": "",
                "base_url": _origin_of(p.get("url") or ""),
                "search_template": str(p.get("url") or ""),
                "site_url": str(p.get("site_url") or ""),
                "categories": str(p.get("categories") or ""),
                "nsfw": False,
                "local": bool(p.get("local", False)),
                "filter_local": bool(p.get("filter_local", False)),
                "tags": [adapter, "legacy"],
                "legacy_provider": True,
            }
            if p.get("apikey"):
                manifest["apikey"] = p["apikey"]
            if p.get("driver") == "json_feed":
                manifest["items_path"] = str(p.get("items_path") or "")
                manifest["fields"] = dict(p.get("fields") or {})
            cur = existing.get(pid)
            if cur is None:
                saved = self.db.plugin_upsert({
                    "id": pid,
                    "name": manifest["name"],
                    "version": "1.0.0",
                    "kind": "anime_indexer",
                    "scope": "anime",
                    "manifest_url": "",
                    "registry_url": "",
                    "manifest": manifest,
                    "enabled": bool(p.get("enabled", True)),
                })
                existing[pid] = saved
            elif (cur.get("manifest") or {}).get("legacy_provider"):
                manifest["description"] = manifest["description"] or str(cur["manifest"].get("description") or "")
                if (bool(cur["enabled"]) != bool(p.get("enabled", True)) or cur["name"] != manifest["name"]
                        or str(cur["manifest"].get("description") or "") != manifest["description"]):
                    saved = self.db.plugin_upsert({
                        **cur,
                        "name": manifest["name"],
                        "manifest": manifest,
                        "enabled": bool(p.get("enabled", True)),
                    })
                    existing[pid] = saved

        for cur_id, cur_rec in list(existing.items()):
            if (cur_rec.get("manifest") or {}).get("legacy_provider") and cur_id not in live_legacy_ids:
                self.db.plugin_delete(cur_id)
                existing.pop(cur_id, None)

    # ---- listagem & catálogo --------------------------------------------------
    def list_installed(self, scope: str = "all") -> dict:
        self.sync_legacy()
        rows = self.db.plugins_list(scope=scope)
        items = [public_plugin(r) for r in rows]
        summary = {
            "total": len(items),
            "enabled": sum(1 for x in items if x["enabled"]),
            "healthy": sum(1 for x in items if x["health_status"] == "ok"),
            "error": sum(1 for x in items if x["health_status"] == "error"),
        }
        return {"plugins": items, "summary": summary}

    def _catalog_entries_all(self) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for item in BUILTIN_CATALOG:
            entry = {**copy.deepcopy(item), "source": "builtin", "registry_url": "", "registry_name": "Aiyori"}
            out.append(entry)
            seen.add(entry["id"])
        for reg in self.db.registries_list(enabled_only=True):
            rurl = reg["url"]
            rname = reg.get("name") or _host_of(rurl)
            for raw in reg.get("cached_catalog") or []:
                if not isinstance(raw, dict):
                    continue
                rid = str(raw.get("id") or "").strip().lower()
                if not rid or rid in seen:
                    continue
                out.append({
                    **copy.deepcopy(raw),
                    "id": rid,
                    "source": "registry",
                    "registry_url": rurl,
                    "registry_name": rname,
                })
                seen.add(rid)
        return out

    def catalog(self, scope: str = "all") -> dict:
        self.sync_legacy()
        installed = {r["id"]: r for r in self.db.plugins_list()}
        items = []
        for entry in self._catalog_entries_all():
            if not _scope_matches(str(entry.get("scope") or "both"), scope):
                continue
            cur = installed.get(entry["id"])
            cur_ver = str((cur or {}).get("version") or "")
            cat_ver = str(entry.get("version") or "1.0.0")
            host = _host_of(str(entry.get("manifest_url") or entry.get("base_url") or entry.get("search_template") or ""))
            is_tpl = bool(entry.get("is_template") or host.endswith(".example"))
            items.append({
                "id": entry["id"],
                "name": str(entry.get("name") or entry["id"])[:80],
                "version": cat_ver,
                "description": str(entry.get("description") or "")[:300],
                "kind": str(entry.get("kind") or "anime_indexer"),
                "scope": str(entry.get("scope") or "anime"),
                "adapter": str(entry.get("adapter") or "rss_nyaa"),
                "official": bool(entry.get("official", False)),
                "nsfw": bool(entry.get("nsfw", False)),
                "tags": _clean_tags(entry.get("tags")),
                "host": host,
                "is_template": is_tpl,
                "base_url": str(entry.get("base_url") or ""),
                "search_template": str(entry.get("search_template") or ""),
                "categories": str(entry.get("categories") or ""),
                "source": entry.get("source") or "builtin",
                "registry_url": str(entry.get("registry_url") or ""),
                "registry_name": str(entry.get("registry_name") or ""),
                "installed": bool(cur),
                "enabled": bool(cur and cur["enabled"]),
                "installed_version": cur_ver,
                "update_available": bool(cur and _is_newer(cat_ver, cur_ver)),
            })
        return {"items": items, "registries": self.list_registries()}

    # ---- instalação / toggle / atualização / saúde / remoção ------------------
    async def _fetch_manifest_json(self, url: str, headers: dict | None = None) -> tuple[dict, str]:
        clean = str(url or "").strip()
        if clean.lower().startswith("stremio://"):
            clean = "https://" + clean[len("stremio://"):]
        _check_public_url(clean, allow_local=False)
        resp, final_url = await safe_fetch_bytes(
            clean,
            transport=self.transport,
            timeout=FETCH_TIMEOUT,
            max_bytes=MAX_MANIFEST_BYTES,
            headers=headers,
            allow_local=False,
        )
        if resp.status_code >= 400:
            raise PluginError(f"servidor respondeu HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as e:
            raise PluginError("a URL não retornou um JSON válido") from e
        if not isinstance(data, dict):
            raise PluginError("o manifesto JSON precisa ser um objeto")
        return data, final_url

    async def install(
        self,
        *,
        catalog_id: str = "",
        manifest_url: str = "",
        manifest: dict | None = None,
        scope: str | None = None,
        apikey: str = "",
        headers: dict | None = None,
        local: bool = False,
    ) -> tuple[dict, bool]:
        self.sync_legacy()
        registry_url = ""
        raw: dict | None = None
        final_url = str(manifest_url or "").strip()
        effective_scope = scope

        if catalog_id:
            entry = next((e for e in self._catalog_entries_all() if e["id"] == str(catalog_id).strip().lower()), None)
            if not entry:
                raise KeyError(catalog_id)
            registry_url = str(entry.get("registry_url") or "")
            if isinstance(entry.get("manifest"), dict):
                raw = {**entry, "stremio_manifest": entry["manifest"]} if entry.get("adapter") == "stremio" else copy.deepcopy(entry["manifest"])
                final_url = str(entry.get("manifest_url") or final_url)
            elif entry.get("adapter") == "stremio" and entry.get("manifest_url"):
                raw, final_url = await self._fetch_manifest_json(str(entry["manifest_url"]), headers=headers)
            elif entry.get("search_template") or entry.get("base_url"):
                raw = copy.deepcopy(entry)
                final_url = str(entry.get("manifest_url") or "")
            elif entry.get("manifest_url"):
                raw, final_url = await self._fetch_manifest_json(str(entry["manifest_url"]), headers=headers)
            else:
                raise PluginError("item de catálogo incompleto")
            if not effective_scope:
                effective_scope = str(entry.get("scope") or "") or None
        elif manifest_url:
            raw, final_url = await self._fetch_manifest_json(manifest_url, headers=headers)
        elif isinstance(manifest, dict):
            raw = manifest
        else:
            raise PluginError("informe catalog_id, manifest_url ou manifest")

        # Serviço local só para manifesto digitado pelo usuário (nunca URL/catálogo remoto) e só em loopback.
        allow_local = bool(local) and not catalog_id and not manifest_url
        if allow_local:
            urls = [str(raw.get(k) or "").strip() for k in ("search_template", "url", "base_url", "site_url")]
            if any(u and not _is_loopback(u) for u in urls):
                raise PluginError("URL bloqueada: serviço local aceita apenas 127.0.0.1 ou localhost")
            raw = {**raw, "local": True}

        validated = detect_and_validate_manifest(
            raw,
            manifest_url=final_url,
            scope_override=effective_scope,
            allow_local=allow_local,
            apikey=apikey,
            headers=headers,
        )
        prev = self.db.plugin_get(validated["id"])
        if prev is None and len(self.db.plugins_list()) >= MAX_PLUGINS:
            raise PluginError(f"limite máximo de {MAX_PLUGINS} plugins atingido")

        # Preserva credenciais anteriores se a reinstalação não enviou novas
        if prev and isinstance(prev.get("manifest"), dict):
            if not validated.get("apikey") and prev["manifest"].get("apikey"):
                validated["apikey"] = prev["manifest"]["apikey"]
            if not validated.get("headers") and prev["manifest"].get("headers"):
                validated["headers"] = prev["manifest"]["headers"]

        created = prev is None
        if validated["adapter"] == "stremio":
            murl = validated.get("manifest_url") or f"https://plugin.local/{validated['id']}/manifest.json"
            if validated["scope"] in ("cinema", "both"):
                aid = stremio_addon_id(murl)
                self.db.stremio_upsert(aid, murl, validated["stremio_manifest"], scope="cinema")
                self.db.stremio_set_enabled(aid, True)
                validated["stremio_aid"] = aid
            elif validated["scope"] == "anime":
                aid = stremio_addon_id(f"anime|{murl}")
                self.db.stremio_upsert(aid, murl, validated["stremio_manifest"], scope="anime")
                self.db.stremio_set_enabled(aid, True)
                validated["stremio_aid"] = aid

        saved = self.db.plugin_upsert({
            "id": validated["id"],
            "name": validated["name"],
            "version": validated["version"],
            "kind": validated["kind"],
            "scope": validated["scope"],
            "manifest_url": validated.get("manifest_url") or "",
            "registry_url": registry_url or str((prev or {}).get("registry_url") or ""),
            "manifest": validated,
            "enabled": True,
        })
        return public_plugin(saved), created

    def toggle(self, plugin_id: str, enabled: bool | None = None) -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        target = (not rec["enabled"]) if enabled is None else bool(enabled)
        self.db.plugin_set_enabled(plugin_id, target)
        m = rec.get("manifest") or {}
        if m.get("stremio_aid"):
            self.db.stremio_set_enabled(str(m["stremio_aid"]), target)
        if m.get("legacy_provider") and self.registry.get(plugin_id):
            self.registry.save({"id": plugin_id, "enabled": target}, update=True)
        return public_plugin(self.db.plugin_get(plugin_id) or {**rec, "enabled": target})

    async def update(self, plugin_id: str) -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        prev_ver = str(rec.get("version") or "1.0.0")
        m = rec.get("manifest") or {}
        murl = str(rec.get("manifest_url") or m.get("manifest_url") or "")
        raw: dict | None = None
        final_url = murl

        if murl:
            raw, final_url = await self._fetch_manifest_json(murl, headers=m.get("headers"))
        else:
            cat_entry = next((e for e in self._catalog_entries_all() if e["id"] == plugin_id), None)
            if not cat_entry:
                raise PluginError("plugin sem URL de manifesto ou entrada de catálogo para atualizar")
            if isinstance(cat_entry.get("manifest"), dict):
                raw = copy.deepcopy(cat_entry["manifest"])
            elif cat_entry.get("manifest_url"):
                raw, final_url = await self._fetch_manifest_json(str(cat_entry["manifest_url"]), headers=m.get("headers"))
            else:
                raw = copy.deepcopy(cat_entry)

        validated = detect_and_validate_manifest(
            raw,
            manifest_url=final_url,
            scope_override=rec["scope"],
            allow_local=bool(m.get("local", False)),
            apikey=str(m.get("apikey") or ""),
            headers=m.get("headers"),
        )
        if m.get("stremio_aid"):
            validated["stremio_aid"] = m["stremio_aid"]
            if validated.get("adapter") == "stremio":
                scope_target = "anime" if rec["scope"] == "anime" else "cinema"
                self.db.stremio_upsert(
                    str(m["stremio_aid"]),
                    final_url or str(m.get("manifest_url") or ""),
                    validated["stremio_manifest"],
                    scope=scope_target,
                )
                self.db.stremio_set_enabled(str(m["stremio_aid"]), bool(rec["enabled"]))
        saved = self.db.plugin_upsert({
            **rec,
            "name": validated["name"],
            "version": validated["version"],
            "manifest_url": final_url or murl,
            "manifest": validated,
            "enabled": bool(rec["enabled"]),
        })
        new_ver = str(saved.get("version") or prev_ver)
        return {
            "plugin": public_plugin(saved),
            "updated": new_ver != prev_ver,
            "previous_version": prev_ver,
            "version": new_ver,
        }

    async def health(self, plugin_id: str) -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        m = rec.get("manifest") or {}
        adapter = str(m.get("adapter") or "")
        allow_local = bool(m.get("local", False))
        if adapter == "stremio":
            target = str(rec.get("manifest_url") or m.get("manifest_url") or "")
        elif adapter == "torznab":
            base = str(m.get("search_template") or m.get("base_url") or "").replace("{query}", "anime")
            params = {"t": "caps"}
            if m.get("apikey"):
                params["apikey"] = m["apikey"]
            sep = "&" if "?" in base else "?"
            target = f"{base}{sep}{urlencode(params)}"
        else:
            target = (
                str(m.get("search_template") or m.get("base_url") or "")
                .replace("{query}", "anime")
                .replace("{episode}", "1")
            )

        if not target:
            self.db.plugin_set_health(plugin_id, "error")
            return {"ok": False, "status": "error", "latency_ms": 0, "http_status": None,
                    "error": "URL missing", "error_code": "url_missing"}

        t0 = time.monotonic()
        try:
            _check_public_url(target, allow_local=allow_local)
            resp, _ = await safe_fetch_bytes(
                target,
                transport=self.transport,
                timeout=HEALTH_TIMEOUT,
                max_bytes=MAX_MANIFEST_BYTES if adapter == "stremio" else MAX_HEALTH_BYTES,
                headers=m.get("headers"),
                allow_local=allow_local,
            )
            latency = int(round((time.monotonic() - t0) * 1000))
            ok = 200 <= resp.status_code < 400
            status = "ok" if ok else "error"
            self.db.plugin_set_health(plugin_id, status)
            return {
                "ok": ok,
                "status": status,
                "latency_ms": latency,
                "http_status": resp.status_code,
                "error": "" if ok else f"HTTP {resp.status_code}",
                "error_code": "" if ok else "http_error",
            }
        except (PluginError, ValueError) as e:
            latency = int(round((time.monotonic() - t0) * 1000))
            self.db.plugin_set_health(plugin_id, "error")
            raw_err = _redact_text(str(e), m)
            code = "url_blocked" if "URL bloqueada" in raw_err or "blocked" in raw_err.lower() else "network_error"
            return {
                "ok": False,
                "status": "error",
                "latency_ms": latency,
                "http_status": None,
                "error": raw_err,
                "error_code": code,
            }

    def get_editable_manifest(self, plugin_id: str) -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        m = copy.deepcopy(rec.get("manifest") or {})
        has_apikey = bool(str(m.get("apikey") or "").strip())
        m.pop("apikey", None)
        m.pop("headers", None)
        return {"id": rec["id"], "manifest": m, "has_apikey": has_apikey}

    def save_manifest(self, plugin_id: str, manifest: dict, apikey: str = "") -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        if not isinstance(manifest, dict):
            raise PluginError("manifesto JSON inválido")
        prev_m = rec.get("manifest") or {}
        merged_raw = {**manifest, "id": rec["id"]}
        eff_apikey = str(apikey or "").strip() or str(prev_m.get("apikey") or "")
        validated = detect_and_validate_manifest(
            merged_raw,
            manifest_url=str(merged_raw.get("manifest_url") or rec.get("manifest_url") or ""),
            scope_override=str(merged_raw.get("scope") or rec["scope"]),
            allow_local=bool(merged_raw.get("local", prev_m.get("local", False))),
            apikey=eff_apikey,
            headers=prev_m.get("headers"),
        )
        if prev_m.get("stremio_aid"):
            validated["stremio_aid"] = prev_m["stremio_aid"]
            if validated.get("adapter") == "stremio":
                scope_target = "anime" if validated["scope"] == "anime" else "cinema"
                self.db.stremio_upsert(
                    str(prev_m["stremio_aid"]),
                    str(validated.get("manifest_url") or rec.get("manifest_url") or ""),
                    validated["stremio_manifest"],
                    scope=scope_target,
                )
        if prev_m.get("legacy_provider") and self.registry.get(plugin_id):
            validated["legacy_provider"] = True
            self.registry.save({
                "id": plugin_id,
                "name": validated["name"],
                "url": str(validated.get("search_template") or validated.get("base_url") or ""),
                "categories": str(validated.get("categories") or ""),
                "description": validated["description"],
                "apikey": eff_apikey,
            }, update=True)
        saved = self.db.plugin_upsert({
            **rec,
            "name": validated["name"],
            "version": validated["version"],
            "kind": validated["kind"],
            "scope": validated["scope"],
            "manifest_url": str(validated.get("manifest_url") or rec.get("manifest_url") or ""),
            "manifest": validated,
            "enabled": bool(rec["enabled"]),
        })
        return public_plugin(saved)

    def reorder(self, plugin_id: str, direction: int, scope: str = "all") -> dict:
        self.sync_legacy()
        if direction not in (-1, 1):
            raise PluginError("direction deve ser -1 ou 1")
        all_rows = self.db.plugins_list(scope="all")
        scoped = [r for r in all_rows if _scope_matches(r["scope"], scope)]
        idx = next((i for i, r in enumerate(scoped) if r["id"] == plugin_id), -1)
        if idx < 0:
            raise KeyError(plugin_id)
        target = idx + direction
        if 0 <= target < len(scoped):
            a_id, b_id = scoped[idx]["id"], scoped[target]["id"]
            all_ids = [r["id"] for r in all_rows]
            ia, ib = all_ids.index(a_id), all_ids.index(b_id)
            all_ids[ia], all_ids[ib] = all_ids[ib], all_ids[ia]
            self.db.plugin_reorder(all_ids)
            # Sincroniza prioridade dos addons Stremio no Cinema/Animes
            for sc_target in ("cinema", "anime"):
                st_ids = [
                    str((r.get("manifest") or {}).get("stremio_aid"))
                    for r in self.db.plugins_list(scope=sc_target)
                    if (r.get("manifest") or {}).get("stremio_aid")
                ]
                if st_ids:
                    self.db.stremio_reorder(st_ids)
        return self.list_installed(scope=scope)

    async def test_search(self, plugin_id: str, query: str) -> dict:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            raise KeyError(plugin_id)
        q = str(query or "").strip()
        if not q:
            raise PluginError("query obrigatória")
        prov = self._build_provider(rec)
        if not prov:
            raise PluginError("teste de busca disponível apenas para indexadores declarativos")
        m = rec.get("manifest") or {}
        t0 = time.monotonic()
        try:
            items = await prov.search(q)
            latency = int(round((time.monotonic() - t0) * 1000))
            preview = []
            for it in (items or [])[:5]:
                if isinstance(it, dict):
                    t_val, s_val, sd_val = it.get("title"), it.get("size"), it.get("seeders")
                else:
                    t_val = getattr(it, "title", "")
                    s_val = getattr(it, "size", "")
                    sd_val = getattr(it, "seeders", None)
                preview.append({
                    "title": str(t_val or "")[:180],
                    "size": str(s_val or ""),
                    "seeders": sd_val,
                })
            return {
                "ok": True,
                "count": len(items or []),
                "latency_ms": latency,
                "items": preview,
                "error": "",
                "error_code": "",
            }
        except Exception as e:  # noqa: BLE001
            latency = int(round((time.monotonic() - t0) * 1000))
            raw_err = _redact_text(str(e), m)
            code = "url_blocked" if "URL bloqueada" in raw_err or "blocked" in raw_err.lower() else "network_error"
            return {
                "ok": False,
                "count": 0,
                "latency_ms": latency,
                "items": [],
                "error": raw_err,
                "error_code": code,
            }

    def delete(self, plugin_id: str) -> bool:
        self.sync_legacy()
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            return False
        m = rec.get("manifest") or {}
        if m.get("stremio_aid"):
            aid = str(m["stremio_aid"])
            self.db.stremio_delete(aid, "cinema")
            self.db.stremio_delete(aid, "anime")
        if m.get("legacy_provider"):
            self.registry.remove(plugin_id)
        return self.db.plugin_delete(plugin_id)

    # ---- ponte de resolução com isolamento estrito de escopo ------------------
    def _build_provider(self, rec: dict) -> BaseProvider | None:
        m = rec.get("manifest") or {}
        adapter = str(m.get("adapter") or "")
        driver = ADAPTER_TO_DRIVER.get(adapter)
        if not driver:
            return None
        profile = {
            "id": rec["id"],
            "name": rec["name"],
            "driver": driver,
            "url": str(m.get("search_template") or m.get("base_url") or ""),
            "enabled": bool(rec.get("enabled")),
            "local": bool(m.get("local", False)),
            "site_url": str(m.get("site_url") or m.get("base_url") or ""),
            "filter_local": bool(m.get("filter_local", False)),
            "categories": str(m.get("categories") or ""),
            "apikey": str(m.get("apikey") or ""),
            "items_path": str(m.get("items_path") or ""),
            "fields": dict(m.get("fields") or {}),
        }
        return DRIVERS[driver](profile, transport=self.transport)

    def enabled_anime_providers(self, exclude_ids: set[str] | None = None) -> list[BaseProvider]:
        skip = exclude_ids or set()
        out: list[BaseProvider] = []
        for rec in self.db.plugins_list(scope="anime", enabled_only=True):
            if rec["id"] in skip:
                continue
            if rec.get("kind") != "anime_indexer":
                continue
            if (rec.get("manifest") or {}).get("adapter") not in ADAPTER_TO_DRIVER:
                continue
            prov = self._build_provider(rec)
            if prov:
                out.append(prov)
        return out

    def enabled_cinema_indexers(self, exclude_ids: set[str] | None = None) -> list[BaseProvider]:
        skip = exclude_ids or set()
        out: list[BaseProvider] = []
        for rec in self.db.plugins_list(scope="cinema", enabled_only=True):
            if rec["id"] in skip:
                continue
            if rec.get("kind") != "anime_indexer":
                continue
            if rec.get("scope") not in ("cinema", "both"):
                continue
            if (rec.get("manifest") or {}).get("adapter") not in ADAPTER_TO_DRIVER:
                continue
            prov = self._build_provider(rec)
            if prov:
                out.append(prov)
        return out

    def get_apikey(self, plugin_id: str) -> str:
        rec = self.db.plugin_get(plugin_id)
        if not rec:
            return ""
        return str((rec.get("manifest") or {}).get("apikey") or "")

    # ---- registros JSON externos (estilo marketplace comunitário) -------------
    def list_registries(self) -> list[dict]:
        return [
            {
                "url": r["url"],
                "name": r.get("name") or _host_of(r["url"]),
                "enabled": bool(r.get("enabled")),
                "last_fetched_at": r.get("last_fetched_at"),
                "count": len(r.get("cached_catalog") or []),
            }
            for r in self.db.registries_list()
        ]

    async def _fetch_registry_catalog(self, url: str) -> tuple[str, list[dict]]:
        _check_public_url(url, allow_local=False)
        resp, _ = await safe_fetch_bytes(
            url,
            transport=self.transport,
            timeout=FETCH_TIMEOUT,
            max_bytes=MAX_CATALOG_BYTES,
            allow_local=False,
        )
        if resp.status_code >= 400:
            raise PluginError(f"registro respondeu HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as e:
            raise PluginError("o registro não retornou JSON válido") from e
        reg_name = ""
        if isinstance(data, dict):
            reg_name = str(data.get("name") or "")[:80]
            raw_items = data.get("plugins") if isinstance(data.get("plugins"), list) else data.get("items")
        elif isinstance(data, list):
            raw_items = data
        else:
            raw_items = None
        if not isinstance(raw_items, list):
            raise PluginError("registro inválido: esperado lista em 'plugins' ou 'items'")

        valid: list[dict] = []
        for raw in raw_items[:MAX_CATALOG_ITEMS]:
            if not isinstance(raw, dict):
                continue
            try:
                if raw.get("adapter") == "stremio" and not raw.get("resources") and not raw.get("catalogs"):
                    murl = normalize_manifest_url(str(raw.get("manifest_url") or ""))
                    pid = _check_safe_id(str(raw.get("id") or ""))
                    valid.append({
                        "id": pid,
                        "name": str(raw.get("name") or pid)[:80],
                        "version": str(raw.get("version") or "1.0.0")[:32],
                        "description": str(raw.get("description") or "")[:300],
                        "kind": str(raw.get("kind") or "cinema_addon"),
                        "scope": str(raw.get("scope") or "cinema"),
                        "adapter": "stremio",
                        "manifest_url": murl,
                        "nsfw": bool(raw.get("nsfw", False)),
                        "tags": _clean_tags(raw.get("tags")) or ["stremio"],
                    })
                else:
                    clean = detect_and_validate_manifest(raw, allow_local=False)
                    # Registro remoto nunca carrega credenciais ou modo local
                    clean = strip_manifest_secrets(clean)
                    clean["local"] = False
                    valid.append(clean)
            except (PluginError, ValueError):
                continue
        return reg_name, valid

    async def add_registry(self, url: str, name: str = "") -> dict:
        clean_url = _check_public_url(url, allow_local=False)
        existing = self.db.registry_get(clean_url)
        if existing is None and len(self.db.registries_list()) >= MAX_REGISTRIES:
            raise PluginError(f"limite máximo de {MAX_REGISTRIES} registros atingido")
        fetched_name, items = await self._fetch_registry_catalog(clean_url)
        final_name = str(name or fetched_name or _host_of(clean_url))[:120]
        self.db.registry_upsert(
            clean_url,
            name=final_name,
            enabled=True,
            last_fetched_at=time.time(),
            cached_catalog=items,
        )
        return {
            "url": clean_url,
            "name": final_name,
            "enabled": True,
            "count": len(items),
            "last_fetched_at": time.time(),
        }

    async def refresh_registries(self, url: str = "") -> dict:
        targets = (
            [self.db.registry_get(url)]
            if url
            else self.db.registries_list(enabled_only=True)
        )
        targets = [t for t in targets if t]
        if url and not targets:
            raise KeyError(url)
        refreshed = 0
        errors: list[dict] = []
        for reg in targets:
            try:
                fetched_name, items = await self._fetch_registry_catalog(reg["url"])
                self.db.registry_upsert(
                    reg["url"],
                    name=reg.get("name") or fetched_name or _host_of(reg["url"]),
                    enabled=bool(reg.get("enabled", True)),
                    last_fetched_at=time.time(),
                    cached_catalog=items,
                )
                refreshed += 1
            except (PluginError, ValueError) as e:
                errors.append({"url": reg["url"], "error": str(e)})
        return {"refreshed": refreshed, "errors": errors, "registries": self.list_registries()}

    def delete_registry(self, url: str) -> bool:
        return self.db.registry_delete(str(url or "").strip())
