"""Hosts de imagem confiáveis (AniList/AniZip): fonte única para o CSP `img-src` e para o filtro de URLs."""
from __future__ import annotations

from urllib.parse import urlsplit

IMG_HOSTS = (
    "s4.anilist.co",
    "image.tmdb.org",
    "thetvdb.com",
    "www.thetvdb.com",
    "artworks.thetvdb.com",
    "media.kitsu.app",
    "media.kitsu.io",
    "cdn.myanimelist.net",
    "img1.ak.crunchyroll.com",
    "imgsrv.crunchyroll.com",
    "static.crunchyroll.com",
    "www.crunchyroll.com",
    "simkl.in",
    "m.media-amazon.com",
    "images.metahub.space",      # pôsteres/backdrops do Cinemeta
    "live.metahub.space",
    "episodes.metahub.space",
)
# o CDN artworks.thetvdb.com não conecta em algumas redes/VPNs; o mesmo arquivo é servido em thetvdb.com/banners/
_MIRRORS = {"artworks.thetvdb.com": "thetvdb.com"}


def normalize_img(url):
    """http→https para hosts da lista e espelho alcançável do TheTVDB; o resto passa igual (o filtro decide)."""
    if not isinstance(url, str):
        return url
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url
    host = (p.hostname or "").lower()
    if host not in IMG_HOSTS or p.username or p.password or p.port:
        return url
    if host in _MIRRORS and p.path.startswith("/banners/"):
        host = _MIRRORS[host]
    return p._replace(scheme="https", netloc=host).geturl()


def safe_img(url) -> str | None:
    """Devolve a URL só se for https, sem credenciais e de um host da lista; senão None."""
    if not isinstance(url, str) or len(url) > 500:
        return None
    url = normalize_img(url)
    try:
        p = urlsplit(url.strip())
        port = p.port
    except ValueError:
        return None
    if p.scheme != "https" or p.username or p.password or port or (p.hostname or "").lower() not in IMG_HOSTS:
        return None
    return p.geturl()


def csp_img_src() -> str:
    return "img-src 'self' data: " + " ".join(f"https://{h}" for h in IMG_HOSTS)
