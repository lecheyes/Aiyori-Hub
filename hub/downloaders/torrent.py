"""Preparo de uma origem de download antes do aria2c.

No Windows o aria2c não abre caminhos acima de 260 caracteres (falha com o código 16, "Download aborted.").
Por isso o Hub baixa ele mesmo o `.torrent` (sem depender do nome que o servidor manda em
Content-Disposition) e encurta os nomes de arquivo que estourariam o limite.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path, PureWindowsPath
from typing import Callable
from urllib.parse import urljoin, urlsplit

import httpx
from ..httpclient import async_client

from ..scanner import parse_release

MAX_TORRENT = 10 << 20
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
HEADERS = {"User-Agent": "AiyoriHub/1.0", "Accept": "application/x-bittorrent, */*"}
MAX_PATH = 259
CONTROL_SUFFIX = len(".aria2")

# códigos de saída do aria2c (manual, seção EXIT STATUS)
ARIA2_ERRORS = {
    1: "Erro desconhecido no aria2c", 2: "Tempo esgotado: o servidor ou os peers não responderam",
    3: "Arquivo não encontrado no servidor", 4: "Arquivo não encontrado no servidor",
    5: "Sem peers/sementes no tempo limite (velocidade baixa demais)", 6: "Problema de rede",
    7: "Download interrompido antes de terminar", 9: "Espaço em disco insuficiente",
    11: "Este arquivo já está sendo baixado", 12: "Este torrent já está na fila",
    13: "Já existe um arquivo com esse nome na pasta; apague-o ou mova-o e tente de novo",
    15: "Não foi possível abrir o arquivo no disco",
    16: "Não foi possível criar o arquivo (caminho longo demais ou sem permissão)",
    17: "Erro de leitura/escrita no disco", 18: "Não foi possível criar a pasta de destino",
    19: "Falha ao resolver o endereço (DNS)", 22: "Resposta inválida do servidor",
    23: "Redirecionamentos demais", 24: "O servidor recusou o acesso", 25: "Arquivo .torrent inválido",
    26: "Arquivo .torrent corrompido", 27: "Link magnet inválido",
    29: "Servidor sobrecarregado ou em manutenção",
}


class TorrentError(Exception):
    """Falha ao obter o `.torrent`; a mensagem já vem pronta para a interface."""


def describe_aria2(st: dict, dest_dir: str = "") -> str:
    """errorCode + errorMessage do tellStatus → frase em português, sem caminho local."""
    code = int(st.get("errorCode") or 0)
    detail = str(st.get("errorMessage") or "")
    d = str(dest_dir or "")
    for variant in (d, d.replace("\\", "/")):
        if variant:
            detail = detail.replace(variant, "<pasta>")
    detail = re.sub(r"(?<![:\w])/(?:[^\s,;'\"()]+/)+[^\s,;'\"()]*", "<pasta>", detail)
    if ":/" in detail.replace("://", "") or ":\\" in detail:   # sobrou algum caminho local
        detail = detail.split(",")[0].split(":")[0]
    text = ARIA2_ERRORS.get(code, "O aria2c não conseguiu concluir o download")
    tail = f"aria2c código {code}" + (f": {detail.strip()[:200]}" if detail.strip() else "")
    return f"{text} ({tail})"


async def resolve_source(url: str, allowed: Callable[[str, bool], bool],
                         transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, bytes | str]:
    """Link http(s) → ("torrent", bytes) | ("magnet", uri) | ("direct", url).

    `allowed(url, resolve)` é conferido a cada redirecionamento (anti-SSRF)."""
    wants_torrent = urlsplit(url).path.lower().endswith(".torrent")

    def fail(msg: str, cause: Exception | None = None):
        if wants_torrent:
            raise TorrentError(f"Falha ao baixar o arquivo .torrent ({msg})") from cause
        return "direct", url

    current = url
    try:
        async with async_client(transport=transport, timeout=TIMEOUT, follow_redirects=False,
                                     headers=HEADERS) as client:
            for _ in range(MAX_REDIRECTS + 1):
                if not await asyncio.to_thread(allowed, current, transport is None):
                    raise TorrentError("Falha ao baixar o arquivo .torrent (endereço bloqueado)")
                async with client.stream("GET", current) as resp:
                    location = resp.headers.get("location")
                    if resp.is_redirect and location:
                        if location.startswith("magnet:?"):
                            if not await asyncio.to_thread(allowed, location, False):
                                raise TorrentError("Falha ao baixar o arquivo .torrent (magnet inválido)")
                            return "magnet", location
                        current = urljoin(current, location)
                        continue
                    if resp.status_code >= 400:
                        return fail(f"HTTP {resp.status_code}")
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data += chunk
                        if not data.startswith(b"d") or len(data) > MAX_TORRENT:
                            break
                    if data.startswith(b"d") and len(data) <= MAX_TORRENT and b"4:info" in data:
                        return "torrent", bytes(data)
                    return fail("a resposta não é um .torrent")
            return fail("redirecionamentos demais")
    except httpx.TimeoutException as e:
        return fail("o servidor demorou demais para responder", e)
    except httpx.HTTPError as e:
        return fail(f"falha de rede: {e.__class__.__name__}", e)


def short_names(files: list[dict], pick: list[int], dest_dir: str, limit: int = MAX_PATH) -> list[str]:
    """Opções `index-out` ("índice=nome") para os arquivos escolhidos cujo caminho estouraria o limite."""
    avail = limit - len(str(dest_dir)) - 1 - CONTROL_SUFFIX
    out, used = [], set()
    for f in files or []:
        index, raw = int(f.get("index") or 0), str(f.get("path") or "")
        if index not in pick or not raw or len(raw) + CONTROL_SUFFIX <= limit:
            continue
        name = PureWindowsPath(raw).name
        ext = Path(name).suffix[:10]
        stem = name[:len(name) - len(ext)]
        room = avail - len(ext)
        if room < 16:
            raise ValueError("A pasta de downloads tem um caminho longo demais; escolha uma pasta mais curta")
        new = stem[:room].rstrip(" .")
        episode = parse_release(name).episode
        if episode is not None and parse_release(new + ext).episode != episode:
            suffix = f" - {episode:02d}"
            new = stem[:room - len(suffix)].rstrip(" .-") + suffix
        if (new + ext).lower() in used:
            suffix = f"~{index}"
            new = new[:room - len(suffix)] + suffix
        used.add((new + ext).lower())
        out.append(f"{index}={new}{ext}")
    return out
