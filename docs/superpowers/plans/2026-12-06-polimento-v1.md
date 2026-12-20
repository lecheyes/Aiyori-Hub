# Polimento pré-v1.0.0 — Plano

**Goal:** legendas (gap −8..40, Modo Spoiler, sparkle SVG), botão Sair no player, cor de destaque personalizada, remoção total da ponte Aiyori Desktop e `#/settings` em 5 abas.

**Execução:** nativa (sessão atual), sem bundler; CSP `script-src 'self'`; paridade em `web/lang/{pt-BR,en,es,ja}.js`.

## Global Constraints
- Nunca tocar `..\TradutorAnime`. Sem libs externas. Sem `style=`/`on*=`/script inline.
- `sub_gap`: inteiro par em `[-8, 40]` (padrão 8). `sub_blur_aux`: bool (padrão `false`).
- `appearance.accent`: id de preset (`sapphire|violet|emerald|rose|amber`) **ou** `^#[0-9a-fA-F]{6}$`.
- Config antigo com `aiyori`/`engine.mode` é ignorado sem erro.

## Tarefas
1. **Legendas** — `hub/config.py`, `hub/server.py` (`player_patch`), `web/prefs.js`, `web/player-menu.js`, `web/look.js`, `web/player.js` (`renderCue`, `renderCc`), `web/styles.css`, `web/player.css`, `web/lang/*`.
   - `#pl-subs` com `gap:0`; distância via `margin-bottom: var(--sub-gap)` no `#pl-support` (aceita negativo); zerar padding vertical das linhas.
   - `sub_blur_aux` → classe `.blur-aux` em `#pl-subs`; `:hover`/`.reveal` (toque) desembaça; `.reveal` limpa a cada fala nova.
   - `💡` → `<button class="bulb">` com SVG sparkle (createElementNS), `opacity:0`, visível em `.pl-subs:hover` ou player pausado.
2. **Sair** — `#pl-close` visível em todos os tamanhos, SVG ←, `aria-label`/`title` `p.exit`; `close()` salva progresso, pausa e libera o `src`; volta para `#/media/<anilist_id>` (ou `history.back()`, fallback `#/`). `Esc` só quando nenhum menu/painel aberto e fora de fullscreen.
3. **Accent custom** — `server.py` valida hex; `prefs.js` `applyAccent` deriva `--accent`, `--accent-hover`, `--brand`, `--accent-soft`, `--on-accent` (luminância WCAG); `theme-init.js` aplica do `localStorage` sem flash; chip "Personalizada" com `<input type=color>` + texto hex em `app.js`.
4. **Sem ponte** — apagar `hub/aiyori_client.py`; remover `AIYORI_URL`, `aiyori`, `engine.mode`, `ENGINE_MODES`, `bridge_health`, `aiyori_transport`, `/api/glossaries`, campos de status; `resolve_engine` → sempre motor próprio; limpar `maintenance.py`, UI e chaves i18n (`a.nb_bridge`, `eng.bridge_*`, `set.bridge*`, `set.mode*`, `p.saved_hub_warn`).
5. **Abas em `#/settings`** — `tabbar` + `role=tablist`, aba ativa em `sessionStorage['aiyori-hub-settab']`; mesmos IDs/controles; barra Salvar fixa abaixo.
   - Aparência: idioma da UI, tema, destaque, capa dinâmica, atalhos, refazer boas-vindas.
   - Player & Voz: player externo, TTS, idioma de estudo (`translate_to`), legendas.
   - Motor de IA: provedor, chave, modelo, testar.
   - Biblioteca & Rede: pastas, AniList, downloads, LAN/firewall.
   - Dados & Sistema: cache de vídeo, backup/espaço/logs/atualização.
6. **Testes** — remover `TestAiyoriClient`, `test_09_study_proxy`, `test_routing`, `test_bridge_mode_offline`, parâmetro `aiyori_transport`; adicionar `sub_gap` −8/40/−10/41/ímpar, `sub_blur_aux`, accent hex válido/ inválido/injeção, config antigo com `aiyori`, paridade das 4 línguas.

## Review Focus
- Config antigo com `aiyori.token` não quebra `GET/POST /api/config` nem backup.
- Accent `#ffff00` deixa texto dos botões primários escuro.
- `Esc` com menu aberto fecha só o menu.
- Celular: toque na linha borrada desembaça sem abrir explicação de palavra.
- Recarregar `#/settings` mantém a aba ativa.
