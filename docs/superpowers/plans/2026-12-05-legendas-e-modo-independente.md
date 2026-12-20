# Legendas proporcionais + Modo independente — Plano

> Execução nativa na própria sessão (o pedido já autoriza implementar; sem pausa para revisão).

**Goal:** legendas com escala/aparência da extensão Aiyori e Hub utilizável sem o Aiyori Desktop.
**Constraints:** só editar `AiyoriHub`; `httpx` apenas; CSP intacto; chaves só em `data/`, nunca devolvidas; testes offline.
**Referência:** `..\TradutorAnime\extension` e `..\TradutorAnime\app\llm_client.py` (o Aiyori fica em `TradutorAnime`).

## Bloco A — `web/`
- [ ] `web/look.js` (novo): `window.AiyoriLook = {init, offset, closePanel, isOpen}`; palco `#pl-stage` = retângulo renderizado do vídeo (`videoWidth/Height`, `ResizeObserver`, `loadedmetadata`, `resize`, `fullscreenchange`).
- [ ] `fontSize = max(12, size/100 * h)`; auxílio `0.7em`/600/`#D4D4DC`; `line-height 1.28`; `max-width 84%` (92% ≤768px); contorno = 16 `text-shadow`; fundo `rgba(0,0,0,bg)`.
- [ ] Padrões: Google Sans, negrito, `#FFFFFF`, `#000000`, 4% (2–10/0.25), 3px (0–6/0.5), 0% (0–90/5), 6% (0–85/1), 0s (−5..5/0.1). Offset positivo atrasa (`t - offset`). `localStorage['aiyori-hub-look']`.
- [ ] `web/fonts/GoogleSans.ttf` + `OFL.txt` (cópia; `local()` primeiro).
- [ ] `player.js`: offset em `tick/jump/repeat/vocab`, Esc fecha painel, Alt+* funciona com foco nos sliders, botão ⛶ (fullscreen nativo do `<video>` esconderia o overlay).

## Bloco B — `hub/` + `web/`
- [ ] `hub/standalone_engine.py`: `StandaloneEngine(cfg_llm, transport)` → `translate(texts, source, target) -> list[str]` ("" nas falas irrecuperáveis), `explain(word, sentence, translation, source, target) -> dict`, `EngineError`. Lotes ≤50 por ID; subdivide se desalinhar; memo de lotes; fallback de modelos; sem chave na mensagem de erro.
- [ ] `config.py`: `engine.mode` (auto|standalone|bridge), `llm {provider, keys{}, models{}}`. Chave por provedor (trocar provedor não vaza chave).
- [ ] `server.py`: `auto` = chave → Hub; sem chave → ponte se online, senão Hub. `/api/status.engine`; `GET/POST/DELETE /api/vocab`; `POST /api/engine/test`; config mascarada (`has_api_key`); OpenRouter só `:free`.
- [ ] `db.py`: tabela `vocab` (dedupe termo+frase).
- [ ] `app.js`/`index.html`/`styles.css`: Caderno, Configurações, status lateral.
- [ ] `CLAUDE.md`, `tests/test_hub.py`.

## Riscos
- Limite de taxa dos planos gratuitos em episódios longos → memo de lotes concluídos.
- Tradução parcial não pode ir para o cache SQLite.
- Controles nativos do vídeo cobrindo a legenda → elevar só quando visíveis.
- xAI não tem plano gratuito garantido (depende de créditos da conta).
