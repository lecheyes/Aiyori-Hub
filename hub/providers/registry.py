"""Perfis de provedores do usuário em data/providers/<id>.json (CRUD + validação)."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .base import BaseProvider, ProviderError, check_url, describe
from .drivers import DRIVERS, JSON_FIELDS

ID_RX = re.compile(r"[a-z0-9][a-z0-9_-]{1,39}")
MASK = "••••••••"
CATALOG_PATH = Path(__file__).with_name("catalog.json")
CATALOG_FIELDS = ("id", "name", "driver", "url", "site_url", "local", "categories", "filter_local")
MAX_IMPORT = 50


def slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9_-]+", "-", plain.lower()).strip("-_")
    return s[:40]


def detect_driver(url: str) -> str:
    """Palpite pelo formato da URL: API Torznab, feed JSON ou (padrão) RSS."""
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return "rss_xml"
    path, query = u.path.lower(), u.query.lower()
    if ("torznab" in path or path.rstrip("/").endswith("/api") or "t=search" in query or "t=caps" in query
            or "apikey=" in query):
        return "torznab"
    if path.endswith(".json") or "/json" in path or "format=json" in query or "type=json" in query:
        return "json_feed"
    return "rss_xml"


def fill_query(url: str) -> str:
    """`...&q=` (vazio) vira `...&q={query}`; URL com `{query}` fica como está."""
    if "{query}" in url:
        return url
    return re.sub(r"([?&](?:q|query|search|term)=)(?=&|#|$)", r"\1{query}", url, count=1)


def _is_loopback(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").strip("[]").lower()
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def site_url_for(profile: dict) -> str:
    """Página do site para o botão “Abrir site ↗”: `site_url` do perfil ou a origem da URL do feed."""
    site = str(profile.get("site_url") or "")
    if site.startswith(("https://", "http://")):
        return site
    try:
        u = urlsplit(str(profile.get("url") or "").replace("{query}", "x"))
        if u.scheme in ("http", "https") and u.hostname:
            port = f":{u.port}" if u.port else ""
            host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
            return f"{u.scheme}://{host}{port}/"
    except ValueError:
        pass
    return ""


def load_catalog() -> list[dict]:
    try:
        items = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [c for c in items if isinstance(c, dict) and ID_RX.fullmatch(str(c.get("id") or ""))]


def validate_profile(raw: dict, prev: dict | None = None) -> dict:
    """Perfil limpo (só campos conhecidos) ou ValueError com a mensagem para o usuário."""
    if not isinstance(raw, dict):
        raise ValueError("perfil precisa ser um objeto JSON")
    pid = str(raw.get("id") or (prev or {}).get("id") or slug(raw.get("name") or "")).strip()
    if not ID_RX.fullmatch(pid):
        raise ValueError("id inválido (use 2–40 letras minúsculas, números, - ou _)")
    url = fill_query(str(raw.get("url") or (prev or {}).get("url") or "").strip())
    if not url:
        raise ValueError("informe a URL do feed")
    if len(url) > 2000:
        raise ValueError("URL longa demais")
    driver = raw.get("driver") or (prev or {}).get("driver") or detect_driver(url)
    if driver not in DRIVERS:
        raise ValueError(f"driver desconhecido (use {', '.join(DRIVERS)})")
    name = str(raw.get("name") or (prev or {}).get("name") or pid).strip()[:80]
    if "local" in raw or prev:
        local = bool(raw.get("local", (prev or {}).get("local", False)))
    else:   # Prowlarr/Jackett na própria máquina: local implícito (só loopback)
        local = driver == "torznab" and _is_loopback(url)
    check_url(url.replace("{query}", "x").replace("{episode}", "1"), allow_local=local)
    site = str(raw.get("site_url") if raw.get("site_url") is not None else (prev or {}).get("site_url", "")).strip()
    if site and (not site.startswith(("https://", "http://")) or len(site) > 500 or re.search(r"\s", site)):
        raise ValueError("site_url precisa ser um link http(s)")
    out = {"id": pid, "name": name, "driver": driver, "url": url, "enabled": bool(raw.get("enabled", True)),
           "local": local, "site_url": site,
           "filter_local": bool(raw.get("filter_local", (prev or {}).get("filter_local", False)))}
    description = str(raw.get("description") if raw.get("description") is not None
                      else (prev or {}).get("description", "")).strip()[:300]
    if description:
        out["description"] = description
    if driver == "torznab":
        key = raw.get("apikey")
        if key is None or key == MASK or (isinstance(key, str) and "•" in key):
            key = (prev or {}).get("apikey", "")
        key = str(key or "").strip()
        if key and not re.fullmatch(r"[!-~]{1,200}", key):
            raise ValueError("apikey com formato inválido")
        cats = str(raw.get("categories") if raw.get("categories") is not None else (prev or {}).get("categories", ""))
        if not re.fullmatch(r"[\d,]{0,100}", cats.replace(" ", "")):
            raise ValueError("categorias devem ser números separados por vírgula")
        out.update(apikey=key, categories=cats.replace(" ", ""))
    if driver == "json_feed":
        items_path = str(raw.get("items_path") or "").strip()
        if len(items_path) > 200:
            raise ValueError("items_path longo demais")
        fields = raw.get("fields") or {}
        if not isinstance(fields, dict):
            raise ValueError("fields precisa ser um objeto")
        clean = {}
        for k, v in fields.items():
            if k not in JSON_FIELDS:
                raise ValueError(f"campo desconhecido em fields: {k} (use {', '.join(JSON_FIELDS)})")
            if not isinstance(v, str) or len(v) > 100:
                raise ValueError(f"fields.{k} precisa ser texto curto")
            clean[k] = v.strip()
        out.update(items_path=items_path, fields=clean)
    return out


def public(profile: dict) -> dict:
    """Visão para o navegador: a apikey nunca sai, só `has_apikey`."""
    out = {k: v for k, v in profile.items() if k != "apikey"}
    if profile.get("driver") == "torznab":
        out["has_apikey"] = bool(profile.get("apikey"))
    out["site_url"] = site_url_for(profile)
    return out


class _Fetcher(BaseProvider):
    """Só reaproveita `fetch` (anti-SSRF, limites, timeouts) para baixar listas de perfis."""

    async def search(self, query: str, episode: int | None = None):
        return []


class ProviderRegistry:
    def __init__(self, folder: Path, transport: httpx.AsyncBaseTransport | None = None):
        self.folder = Path(folder)
        self.transport = transport
        self._lock = threading.Lock()

    def _dir(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder

    def _load_all(self) -> tuple[list[dict], list[dict]]:
        ok, broken = [], []
        for p in sorted(self._dir().glob("*.json")):
            try:
                ok.append(validate_profile(json.loads(p.read_text(encoding="utf-8"))))
            except (OSError, ValueError) as e:
                broken.append({"id": p.stem, "name": p.name, "invalid": True, "error": str(e)})
        return ok, broken

    def profiles(self) -> list[dict]:
        return self._load_all()[0]

    def list_public(self) -> list[dict]:
        ok, broken = self._load_all()
        return [public(p) for p in ok] + broken

    def get(self, pid: str) -> dict | None:
        if not ID_RX.fullmatch(pid or ""):
            return None
        p = self._dir() / f"{pid}.json"
        try:
            return validate_profile(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def save(self, raw: dict, update: bool = False) -> dict:
        """Cria (ou, com `update`, mescla sobre o existente) e grava de forma atômica."""
        pid = str((raw or {}).get("id") or "")
        prev = self.get(pid) if pid else None
        if update and not prev:
            raise KeyError(pid)
        if not pid and isinstance(raw, dict):    # formulário simples: id a partir do nome, sem sobrescrever
            base = slug(raw.get("name") or "") or "provedor"
            base = base if len(base) >= 2 else f"provedor-{base}"
            pid, n = base, 2
            while (self._dir() / f"{pid}.json").exists():
                pid, n = f"{base[:36]}-{n}", n + 1
            raw = {**raw, "id": pid}
        merged = {**(prev or {}), **raw} if update else raw
        prof = validate_profile(merged, prev)
        with self._lock:
            path = self._dir() / f"{prof['id']}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        return prof

    # ---- catálogo e importação ---------------------------------------------------
    def catalog(self) -> list[dict]:
        mine = {p["id"]: p for p in self.profiles()}
        out = []
        for c in load_catalog():
            p = mine.get(c["id"])
            out.append({**c, "installed": bool(p), "enabled": bool(p and p["enabled"]),
                        "site_url": site_url_for(c)})
        return out

    def install(self, cid: str) -> tuple[dict, bool]:
        """Ativa um item do catálogo. Já instalado → só reativa (nunca duplica)."""
        entry = next((c for c in load_catalog() if c["id"] == cid), None)
        if not entry:
            raise KeyError(cid)
        prev = self.get(cid)
        if prev:
            return (prev if prev["enabled"] else self.save({"id": cid, "enabled": True}, update=True)), False
        if entry.get("requires_setup"):
            raise ValueError("este provedor precisa de configuração: complete o formulário (URL e chave API)")
        return self.save({**{k: entry[k] for k in CATALOG_FIELDS if k in entry}, "enabled": True}), True

    async def fetch_profiles(self, url: str) -> list[dict]:
        """Baixa uma lista de perfis (JSON) de uma URL pública — mesma proteção anti-SSRF dos feeds."""
        resp = await _Fetcher({"id": "importar", "local": False}, transport=self.transport).fetch(url)
        try:
            data = resp.json()
        except ValueError as e:
            raise ProviderError(f"a URL não devolveu JSON ({describe(resp)})") from e
        items = data.get("profiles") if isinstance(data, dict) and "profiles" in data else data
        items = items if isinstance(items, list) else [items]
        if not items or len(items) > MAX_IMPORT:
            raise ProviderError(f"a lista precisa ter de 1 a {MAX_IMPORT} perfis")
        return items

    def remove(self, pid: str) -> bool:
        if not self.get(pid) and not (ID_RX.fullmatch(pid or "") and (self._dir() / f"{pid}.json").exists()):
            return False
        (self._dir() / f"{pid}.json").unlink(missing_ok=True)
        return True

    def build(self, prof: dict | str) -> BaseProvider:
        prof = self.get(prof) if isinstance(prof, str) else prof
        if not prof:
            raise KeyError("provedor desconhecido")
        return DRIVERS[prof["driver"]](prof, transport=self.transport)

    def enabled(self) -> list[BaseProvider]:
        return [self.build(p) for p in self.profiles() if p["enabled"]]

    def uri_allowed(self, uri: str, resolve: bool = False) -> bool:
        """magnet, link público ou link de um serviço local cadastrado (ex.: download do Prowlarr)."""
        if uri.startswith("magnet:?"):
            return "xt=urn:btih:" in uri.lower()
        try:
            check_url(uri, False, resolve)
            return True
        except ValueError:
            pass
        try:
            u = urlsplit(uri)
            if u.scheme not in ("http", "https"):
                return False
            target = (u.hostname, u.port)
        except ValueError:
            return False
        for p in self.profiles():
            if p["local"] and p["enabled"]:
                pu = urlsplit(p["url"])
                if (pu.hostname, pu.port) == target:
                    return True
        return False
