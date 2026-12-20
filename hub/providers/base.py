"""Interface dos provedores de busca + HTTP com proteção básica contra SSRF."""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import re
import socket
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from ..httpclient import async_client

MAX_BYTES = 8 << 20
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
HEADERS = {"User-Agent": "AiyoriHub/1.0",
           "Accept": "application/rss+xml, application/xml, application/json, */*"}
_UNITS = {"b": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30, "t": 1 << 40}


class ProviderError(Exception):
    pass


@dataclass
class ProviderResult:
    title: str
    uri: str                       # magnet ou link http(s) do .torrent/arquivo
    size: int = 0
    seeders: int | None = None
    leechers: int | None = None
    info_hash: str = ""
    published: str = ""
    link: str = ""                 # página do item (só exibida)
    provider: str = ""
    episode: int | None = None
    resolution: str | None = None
    group: str | None = None
    clean_title: str = ""
    is_batch: bool = False
    audio_tags: list[str] = field(default_factory=list)
    audio_badge: str = "JP"
    release_id: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# ---- utilitários de parsing ------------------------------------------------------
def to_int(v) -> int | None:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def parse_size(v) -> int:
    """`123456`, `"1.2 GiB"`, `"700 MB"` → bytes."""
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        return max(0, int(v))
    m = re.match(r"^\s*([\d.,]+)\s*([kmgt]?)i?b?\s*$", str(v), re.I)
    if not m:
        return 0
    try:
        num = float(m.group(1).replace(",", ""))
    except ValueError:
        return 0
    return int(num * _UNITS[(m.group(2) or "b").lower()])


def norm_hash(h: str) -> str:
    h = (h or "").strip()
    if re.fullmatch(r"[0-9a-fA-F]{40}", h):
        return h.lower()
    if re.fullmatch(r"[A-Za-z2-7]{32}", h):
        return base64.b32decode(h.upper()).hex()
    return ""


def merge_query(url: str, params: dict | None) -> str:
    """Acrescenta/atualiza `params` sem apagar a query já presente na URL.

    (O httpx 0.28+ troca a query inteira quando recebe `params=`: `?page=rss&q=` virava só `?q=...`.)
    """
    if not params:
        return url
    u = urlsplit(url)
    pairs = parse_qsl(u.query, keep_blank_values=True)
    for k, v in params.items():
        if any(pk == k for pk, _ in pairs):
            pairs = [(pk, str(v) if pk == k else pv) for pk, pv in pairs]
        else:
            pairs.append((k, str(v)))
    return urlunsplit((u.scheme, u.netloc, u.path, urlencode(pairs), u.fragment))


def describe(resp: httpx.Response) -> str:
    """`HTTP 200, text/html` — vai nas mensagens de erro de parse."""
    ctype = (resp.headers.get("content-type") or "sem Content-Type").split(";")[0].strip()
    return f"HTTP {resp.status_code}, {ctype}"


def magnet_hash(uri: str) -> str:
    if not (uri or "").startswith("magnet:?"):
        return ""
    for xt in parse_qs(uri[8:]).get("xt", []):
        if xt.lower().startswith("urn:btih:"):
            return norm_hash(xt[9:])
    return ""


# ---- SSRF ----------------------------------------------------------------------
def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified)


def check_url(url: str, allow_local: bool = False, resolve: bool = False) -> None:
    """ValueError se a URL não for http(s) ou apontar para a rede local sem `local: true`."""
    try:
        u = urlsplit(str(url or "").strip())
        host = u.hostname
        _ = u.port
    except ValueError as e:
        raise ValueError("URL inválida") from e
    if u.scheme not in ("http", "https") or not host:
        raise ValueError("a URL precisa começar com http:// ou https://")
    if u.username or u.password:
        raise ValueError("não use usuário/senha na URL (use o campo apikey)")
    if allow_local:
        return
    host = host.strip("[]").lower()
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home")):
            raise ValueError("endereço local: marque o provedor como serviço local (\"local\": true)") from None
        addrs = []
        if resolve:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            except OSError as e:
                raise ValueError(f"não foi possível resolver {host}") from e
            addrs = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if any(_blocked(a) for a in addrs):
        raise ValueError("endereço de rede local/privada: marque o provedor como serviço local (\"local\": true)")


# ---- interface -----------------------------------------------------------------
class BaseProvider(ABC):
    """Instância de um driver configurada por um perfil (dict validado pelo registro)."""
    driver: str = ""
    kind: str = "torrent"

    def __init__(self, profile: dict, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: httpx.Timeout = TIMEOUT):
        self.profile = profile
        self.id: str = profile.get("id", "")
        self.name: str = profile.get("name") or self.id
        self.transport = transport
        self.timeout = timeout

    def _redact(self, text: str) -> str:
        key = self.profile.get("apikey") or ""
        return text.replace(key, "••••") if key else text

    async def _get(self, transport: httpx.AsyncBaseTransport | None, url: str) -> httpx.Response:
        allow_local = bool(self.profile.get("local"))
        async with async_client(transport=transport, timeout=self.timeout, follow_redirects=False,
                                     headers=HEADERS) as client:
            for _ in range(MAX_REDIRECTS + 1):
                if self.transport is None:   # rede real: confere também os IPs (v4 e v6) resolvidos
                    await asyncio.to_thread(check_url, url, allow_local, True)
                else:
                    check_url(url, allow_local)
                resp = await client.get(url)
                if resp.is_redirect and resp.headers.get("location"):
                    url = urljoin(str(resp.url), resp.headers["location"])
                    continue
                if resp.status_code >= 400:
                    raise ProviderError(describe(resp))
                if len(resp.content) > MAX_BYTES:
                    raise ProviderError("resposta grande demais")
                return resp
        raise ProviderError("redirecionamentos demais")

    async def fetch(self, url: str, params: dict | None = None) -> httpx.Response:
        url = merge_query(url, params)
        try:
            try:
                return await self._get(self.transport, url)
            except (httpx.ConnectTimeout, httpx.ConnectError):
                if self.transport is not None:
                    raise
                # 2ª tentativa só por IPv4 (rota IPv6 quebrada ou falha momentânea de conexão no Windows)
                return await self._get(httpx.AsyncHTTPTransport(local_address="0.0.0.0"), url)
        except ValueError as e:
            raise ProviderError(str(e)) from e
        except httpx.TimeoutException as e:
            what = "conectar" if isinstance(e, httpx.ConnectTimeout) else "responder"
            raise ProviderError(f"o servidor demorou demais para {what} ({e.__class__.__name__})") from e
        except httpx.HTTPError as e:
            raise ProviderError(self._redact(f"falha de rede: {e.__class__.__name__}")) from e

    @abstractmethod
    async def search(self, query: str, episode: int | None = None) -> list[ProviderResult]:
        """Busca releases."""

    async def test(self, query: str = "") -> dict:
        try:
            items = await self.search(query or "anime")
        except ProviderError as e:
            return {"ok": False, "error": self._redact(str(e))}
        return {"ok": True, "count": len(items), "sample": [r.title for r in items[:5]]}
