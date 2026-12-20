"""Provedores de busca (Fase 2).

O código só traz drivers genéricos de protocolo (`json_feed`, `rss_xml`, `torznab`, em
`drivers.py`). Os provedores reais são perfis JSON do usuário em `data/providers/*.json`
(`registry.py`). Nenhuma URL de site fica no código-fonte.
"""
from __future__ import annotations

from .base import BaseProvider, ProviderError, ProviderResult

SearchProvider = BaseProvider      # nome antigo da interface (Fase 1)


_REGISTRY: dict[str, SearchProvider] = {}


def register(provider: SearchProvider) -> None:
    if not provider.id:
        raise ValueError("provedor sem id")
    _REGISTRY[provider.id] = provider


def get(provider_id: str) -> SearchProvider | None:
    return _REGISTRY.get(provider_id)


def available() -> list[dict]:
    return [{"id": p.id, "name": p.name, "kind": p.kind} for p in _REGISTRY.values()]
