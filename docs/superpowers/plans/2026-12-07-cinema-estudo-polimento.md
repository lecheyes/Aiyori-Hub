# Cinema: espaçamento, Sistema de Estudo e check-up

> Execução inline (pedido do usuário: planejar em tópicos e implementar em seguida).

**Restrições:** Animes intocada; CSS novo só sob `html[data-app-mode="cinema"]`; CSP; paridade dos 4 idiomas; sem tocar `..\TradutorAnime`.

## 1. Espaçamento e animações (`web/styles.css`, `web/app.js: animateIn`)
- `.set-pane .panel > * + *` com 14px (mesmo ritmo de `.field`), lista de pastas + linha input+botão 12px, toolbar com select/pills alinhados.
- Pôster com o hover de `.card` (-6px, 1.02, título destacado); entrada em cascata `fade-up` para `.cinema-card/-ep/-rel/-addon-box/-row`; `prefers-reduced-motion`.

## 2. Estudo (`hub/db.py`, `hub/server.py`, `hub/cinema_routes.py`, `hub/media.py`, `web/player.js`, `web/cinema.js`)
- `origin` = `{vid, imdb_id, type, title, season, episode, poster}` (sessão de stream ou arquivo vinculado a `tt…`) em `GET /api/files/{id}`.
- Legendas de addon também para arquivo local vinculado (uma tentativa por execução); `GET /api/files/{id}/subtitles/{n}.vtt`.
- Tabela `cinema_progress` (chave `vid`, independe da fonte); `GET /api/cinema/continue`; `resume` em `/api/cinema/meta`.
- Caderno: campos `imdb_id`, `temporada`, `episodio`; rota `#/movies/notebook`.
- Embutidas: só em arquivo local (em stream exigiria baixar o arquivo inteiro).

## 3. Check-up
- Erros de addon como `addon:<codigo>[:arg]`, traduzidos por `window.tErr`.
- Rótulos fixos do filtro de idioma; `build/aiyori.spec`; `await` do reaper.

## Testes (`tests/test_hub.py`)
- VTT; progresso/caderno por `imdb_id`+episódio sem tocar anime; códigos de erro e paridade.
