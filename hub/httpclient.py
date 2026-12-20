"""Cliente HTTP de saída com SSLContext único.

Cada ``httpx.AsyncClient()`` sem ``verify`` monta um SSLContext novo e carrega o
bundle do certifi de forma SÍNCRONA (~150–230 ms no Windows), travando o event loop
inteiro a cada chamada externa. Aqui o contexto é criado uma única vez (aquecido no
startup, fora do loop) e reaproveitado; o resto da configuração de cada chamador
(timeouts, ``follow_redirects=False``, transport de teste, ``check_url`` por salto)
continua exatamente igual.
"""
from __future__ import annotations

import ssl
import threading

import certifi
import httpx

_ctx: ssl.SSLContext | None = None
_lock = threading.Lock()


def ssl_context() -> ssl.SSLContext:
    """SSLContext compartilhado (verificação padrão do httpx: certifi)."""
    global _ctx
    if _ctx is None:
        with _lock:
            if _ctx is None:
                _ctx = ssl.create_default_context(cafile=certifi.where())
    return _ctx


def async_client(**kwargs) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` com o SSLContext compartilhado (``verify`` explícito prevalece)."""
    kwargs.setdefault("verify", ssl_context())
    return httpx.AsyncClient(**kwargs)


def warm() -> None:
    """Cria o contexto antecipadamente (chamar via ``asyncio.to_thread`` no startup)."""
    ssl_context()
