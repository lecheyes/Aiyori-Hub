"""Drivers genéricos de protocolo: json_feed, rss_xml e torznab.

Nenhum endereço de site aqui: a URL, os campos e a apikey vêm do perfil do usuário.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

from ..scanner import normalize_title
from .base import BaseProvider, ProviderError, ProviderResult, describe, magnet_hash, norm_hash, parse_size, to_int

APIKEY_MARK = "{apikey}"
_DESC_MAGNET_RX = re.compile(r'magnet:\?[^\s"\'<>]+', re.I)
_DESC_SIZE_RX = re.compile(r'(?:size|tamanho)\s*:\s*([\d.,]+\s*[KMGT]?i?B)', re.I)
JSON_FIELDS = {"title": "title", "size": "total_size", "seeders": "seeders", "leechers": "leechers",
               "magnet": "magnet_uri", "link": "torrent_url", "info_hash": "info_hash",
               "date": "timestamp", "page": "link", "files": "files"}


def _fill(url: str, query: str, episode: int | None) -> tuple[str, dict | None]:
    """Preenche `{query}`/`{episode}`; sem `{query}`, a busca vai em `q` (mesclado à query existente
    por `merge_query`, que também completa um `q=` vazio)."""
    if "{query}" in url:
        return (url.replace("{query}", quote_plus(query))
                   .replace("{episode}", "" if episode is None else str(episode))), None
    return url, {"q": query}


def pick(obj, path: str):
    """`a.b.0.c` dentro de dicts/listas; None se não existir."""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _date(v) -> str:
    if v in (None, ""):
        return ""
    n = to_int(v)
    if n is not None and n > 10_000_000:
        return dt.datetime.fromtimestamp(n, dt.timezone.utc).isoformat(timespec="minutes")
    return str(v)[:40]


def _result(title, magnet, link, *, size=0, seeders=None, leechers=None, info_hash="", date="", page="",
            provider="", extra=None) -> ProviderResult | None:
    title = str(title or "").strip()
    magnet = str(magnet or "").strip()
    link = str(link or "").strip()
    uri = magnet if magnet.startswith("magnet:?") else link if link.startswith(("http://", "https://")) else ""
    if not title or not uri:
        return None
    return ProviderResult(title=title[:500], uri=uri, size=parse_size(size), seeders=to_int(seeders),
                          leechers=to_int(leechers), info_hash=norm_hash(str(info_hash or "")) or magnet_hash(magnet),
                          published=_date(date), link=page if str(page).startswith(("http://", "https://")) else "",
                          provider=provider, extra=extra or {})


class JsonFeedDriver(BaseProvider):
    """Feed JSON (lista de itens) com mapeamento de campos configurável em `fields`."""
    driver = "json_feed"

    async def search(self, query: str, episode: int | None = None) -> list[ProviderResult]:
        url, params = _fill(self.profile["url"], query, episode)
        resp = await self.fetch(url, params)
        try:
            data = resp.json()
        except ValueError as e:
            raise ProviderError(f"resposta não é JSON ({describe(resp)})") from e
        items = pick(data, self.profile.get("items_path") or "")
        if not isinstance(items, list):
            raise ProviderError("o caminho dos itens não aponta para uma lista")
        f = {**JSON_FIELDS, **(self.profile.get("fields") or {})}
        out = []
        for it in items[:500]:
            if not isinstance(it, dict):
                continue
            files = pick(it, f["files"])
            r = _result(pick(it, f["title"]), pick(it, f["magnet"]), pick(it, f["link"]),
                        size=pick(it, f["size"]), seeders=pick(it, f["seeders"]), leechers=pick(it, f["leechers"]),
                        info_hash=pick(it, f["info_hash"]), date=pick(it, f["date"]), page=pick(it, f["page"]) or "",
                        provider=self.id, extra={"files": len(files)} if isinstance(files, list) else {})
            if r:
                out.append(r)
        return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_rss(content: bytes, provider: str = "", meta: str = "") -> list[ProviderResult]:
    """RSS 2.0 com extensões (nyaa:*, torznab:attr, enclosure). `meta` = `describe(resp)` para o erro."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise ProviderError(f"XML inválido ({meta})" if meta else "XML inválido") from e
    if _local(root.tag) == "error":
        raise ProviderError(f"o servidor respondeu erro: {root.get('description') or root.get('code') or '?'}")
    if _local(root.tag) not in ("rss", "rdf", "feed", "channel"):   # ex.: página HTML bem formada
        raise ProviderError(f"a resposta não é um feed RSS ({meta or 'raiz <' + _local(root.tag) + '>'})")
    out = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        v: dict[str, str] = {}
        enclosure = ""
        for ch in item:
            name = _local(ch.tag)
            if name == "attr" and ch.get("name"):
                v.setdefault(ch.get("name", "").lower(), ch.get("value") or "")
            elif name == "enclosure":
                enclosure = ch.get("url") or ""
                v.setdefault("enclosure_length", ch.get("length") or "")
            else:
                v.setdefault(name, (ch.text or "").strip())
        link = enclosure or v.get("link", "")
        if not link.startswith(("http://", "https://")) and v.get("guid", "").startswith(("http://", "https://")):
            link = v["guid"]
        magnet = v.get("magneturl") or v.get("magneturi") or ""
        if not magnet and link.startswith("magnet:?"):
            magnet = link
        desc_raw = v.get("description") or ""
        if desc_raw:
            if not magnet:
                dm = _DESC_MAGNET_RX.search(desc_raw)
                if dm:
                    magnet = html.unescape(dm.group(0))
            if not v.get("size") and not v.get("enclosure_length"):
                ds = _DESC_SIZE_RX.search(desc_raw)
                if ds:
                    v["size"] = ds.group(1)
        seeders = v.get("seeders")
        leechers = v.get("leechers")
        if leechers is None and v.get("peers") and seeders is not None:
            p, s = to_int(v["peers"]), to_int(seeders)
            leechers = max(0, p - s) if p is not None and s is not None else None
        page = v.get("comments") or (v.get("guid") if v.get("guid", "").startswith("http") else "")
        r = _result(v.get("title"), magnet, link, size=v.get("size") or v.get("enclosure_length"),
                    seeders=seeders, leechers=leechers, info_hash=v.get("infohash", ""),
                    date=v.get("pubdate", ""), page=page, provider=provider)
        if r:
            out.append(r)
    return out


class RssXmlDriver(BaseProvider):
    """Feed RSS XML de busca."""
    driver = "rss_xml"

    async def search(self, query: str, episode: int | None = None) -> list[ProviderResult]:
        if self.profile.get("filter_local"):   # feed sem busca (lançamentos recentes): filtra aqui
            resp = await self.fetch(self.profile["url"])
            items = parse_rss(resp.content, self.id, describe(resp))
            terms = normalize_title(query).split()
            return [r for r in items if all(t in normalize_title(r.title).split() for t in terms)]
        url, params = _fill(self.profile["url"], query, episode)
        resp = await self.fetch(url, params)
        return parse_rss(resp.content, self.id, describe(resp))

    async def test(self, query: str = "") -> dict:
        if self.profile.get("filter_local") and not query:
            query = " "      # feed de lançamentos: o teste lista os itens sem filtrar
        return await super().test(query)


class TorznabDriver(BaseProvider):
    """API Torznab (Prowlarr/Jackett): `<url>?t=search&q=...&apikey=...&cat=...`."""
    driver = "torznab"

    def _params(self, **extra) -> dict:
        p = {k: v for k, v in extra.items() if v not in (None, "")}
        if self.profile.get("apikey"):
            p["apikey"] = self.profile["apikey"]
        return p

    async def search(self, query: str, episode: int | None = None, *, imdb_id: str | None = None,
                     season: int | None = None, categories: str | None = None,
                     search_type: str | None = None) -> list[ProviderResult]:
        if imdb_id:
            clean_imdb = str(imdb_id).strip().lstrip("t")
            stype = search_type or "search"
            extra = {"t": stype, "imdbid": clean_imdb,
                     "cat": categories or self.profile.get("categories") or "", "limit": "100"}
            if stype == "tvsearch":
                if season is not None:
                    extra["season"] = str(season)
                if episode is not None:
                    extra["ep"] = str(episode)
            params = self._params(**extra)
        else:
            params = self._params(t="search", q=query, cat=categories or self.profile.get("categories") or "",
                                  limit="100")
        resp = await self.fetch(self.profile["url"], params)
        out = parse_rss(resp.content, self.id, describe(resp))
        key = self.profile.get("apikey") or ""
        if key:   # links do indexador trazem a apikey: o navegador só vê o marcador
            for r in out:
                r.uri, r.link = r.uri.replace(key, APIKEY_MARK), r.link.replace(key, APIKEY_MARK)
        return out

    async def test(self, query: str = "") -> dict:
        try:
            resp = await self.fetch(self.profile["url"], self._params(t="caps"))
            root = ET.fromstring(resp.content)
        except ProviderError as e:
            return {"ok": False, "error": self._redact(str(e))}
        except ET.ParseError:
            return {"ok": False, "error": f"XML inválido ({describe(resp)})"}
        if _local(root.tag) == "error":
            return {"ok": False, "error": self._redact(root.get("description") or "erro do indexador")}
        if _local(root.tag) != "caps":
            return {"ok": False, "error": "a resposta não parece Torznab (sem <caps>)"}
        res = await super().test(query)
        return res


DRIVERS: dict[str, type[BaseProvider]] = {d.driver: d for d in (JsonFeedDriver, RssXmlDriver, TorznabDriver)}

# Modelos vazios (sem domínios): o usuário completa a URL do serviço que já usa.
TEMPLATES = {
    "json_feed": {"id": "meu-feed-json", "name": "Meu feed JSON", "driver": "json_feed", "enabled": True,
                  "url": "https://SEU-SERVIDOR/caminho/json?q={query}", "items_path": "",
                  "fields": dict(JSON_FIELDS)},
    "rss_xml": {"id": "meu-feed-rss", "name": "Meu feed RSS", "driver": "rss_xml", "enabled": True,
                "url": "https://SEU-SERVIDOR/caminho?page=rss&q={query}"},
    "torznab": {"id": "meu-indexador", "name": "Prowlarr/Jackett local", "driver": "torznab", "enabled": True,
                "local": True, "url": "http://127.0.0.1:9696/1/api", "apikey": "", "categories": "5070"},
}
