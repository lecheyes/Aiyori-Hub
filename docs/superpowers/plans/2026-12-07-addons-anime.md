# Addons Stremio como fonte extra na aba de Animes

**Restrições:** catálogo 100% AniList; tema de Animes intocado; zero URL de addon no código.

- **Escopo:** reconstrução idempotente de `stremio_addons` com `scope` (padrão `cinema`) e `UNIQUE(url, scope)`; todo método de lista/remoção filtra por escopo. Addon de anime exige `stream` ou `subtitles`; `catalog`/`meta` nunca são pedidos.
- **`hub/anime_ids.py`:** Fribb `anime-list-mini.json` em tabela SQLite, 7 dias, stale-while-revalidate; `idMal` como apoio. Ordem `kitsu` → `mal` → `anilist` → `tt` (só se 1 entrada por IMDb, temporada 1 e ≤26 episódios).
- **Fontes:** `/api/media/{id}/sources` ganha `addons` (grupos separados dos Providers); tokens compartilhados com `/api/cinema/play|download`.
- **Streaming:** `info["anime"]`; mantém faixas embutidas (extração lê o arquivo inteiro, então legenda de addon tem preferência); `anime_progress` alimenta Continuar; download vai para a pasta de Animes com `anilist_id`.
- **UI:** seção em `#/providers`, bloco de addons sob os releases, só classes existentes.
- **Fora do escopo:** "Assistir agora" em magnets dos Providers (era opcional).
- **Testes:** escopo, mapeamento/cache/sem rede, agregação com addon quebrado, play/download, paridade.
