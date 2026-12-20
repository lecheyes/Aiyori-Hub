# Abas em #/providers, filtros de streams e seções extras do Cinema

- **Abas:** `settingsTabs` com `?tab=providers|addons`; escopo `anime` e `hub/anime_ids.py` já existem; modo padrão (assistir/baixar) em `localStorage`.
- **Filtros:** `hub/stream_tags.py` classifica áudio/legenda (palavras e bandeiras; "Multi Subs" na linha → bandeiras são legenda) e remove emojis no servidor. `/api/cinema/streams` devolve `tags`, `addon_subs`, `preferred_audio`; filtragem no navegador.
- **Extras:** `GET /api/cinema/extras/{type}/{id}` (`hub/cinema_extras.py`). TMDB: `find` → `credits,recommendations,similar` + coleção. Sem TMDB: elenco do Cinemeta, franquia por título (`Nome: …`, `Nome 2`), recomendações por gênero. Itens só com id TMDB abrem via `/api/cinema/resolve`.
- **Visual:** classes `.media-sec`/`.char-*` de Animes (cores vêm do tema ativo), recomendações em `createCarousel`.
