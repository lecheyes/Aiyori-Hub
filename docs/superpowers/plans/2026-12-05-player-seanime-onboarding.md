# Player estilo Seanime + Onboarding — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** HUD próprio e minimalista no player (barra por capítulos, menu Settings) e wizard de 5 passos no primeiro acesso, ambos sobre as mesmas preferências persistidas.

**Architecture:** `config.json` guarda as preferências; `web/prefs.js` é a única leitura/escrita no navegador. O player atual (`player.js`) mantém mídia e estudo; barra e menu saem em arquivos próprios. Backend só ganha capítulos, fila de episódios e validação.

**Tech Stack:** FastAPI, ffmpeg (`imageio-ffmpeg`), HTML/CSS/JS puro, unittest. Sem dependências novas (context7 desnecessário).

**Spec:** pedido do usuário na sessão de 2026-12-05 (a referência visual citada não chegou anexada).

## Global Constraints
- CSP `script-src 'self'`: sem script inline, sem `style=`/`on*=` no HTML; DOM via `h()`/`put()`.
- Caminho local nunca vai ao navegador; chaves de API nunca saem do servidor.
- Dispositivo pareado (LAN) não faz `POST /api/config`.
- UI em pt-BR ("Episódio X", "Velocidade", "Avanço automático"...).
- Testes offline: `venv\Scripts\python.exe tests\test_hub.py 2>&1 | Select-Object -Last 40` (base: 82 OK).

## Schema (acréscimos a `config.DEFAULTS`)
```json
{"onboardingCompleted": false,
 "player": {"student_mode": true, "invert": true, "auto_play": true, "auto_next": false,
            "skip_mode": "button", "speed": 1.0, "visual_profile": "original",
            "sub_display": "dual", "audio_pref": "original"},
 "appearance": {"accent": "sapphire"}}
```
- `skip_mode`: `off|button|auto`; `speed`: 0.25–2; `visual_profile`: `original|sharp|vivid|soft`; `sub_display`: `single|dual`; `audio_pref`: `original|dub`; `accent`: `sapphire|violet|emerald|rose|amber`.
- Já existentes, reutilizados: idioma nativo = `translation.target`; idioma de estudo = `translation.source`; pastas = `library.paths`; rede = `lan_enabled`; GPU = `video_encoder`.
- Instalação existente (`config.json` presente sem a chave) → `onboardingCompleted = true`. Instalação nova → `false`.
- `student_mode`/`invert` salvos hoje em `localStorage['aiyori-hub-player']` são migrados uma vez para o servidor.

## Fallbacks
- **Sem capítulos:** barra única contínua; hover mostra só `MM:SS`; Skip OP/ED aparece desativado ("Sem capítulos neste vídeo").
- **Capítulos sem nome OP/ED:** barra segmentada, sem pulo. Nunca adivinhar por tempo.
- **Preview no hover:** segundo `<video>` oculto no mesmo stream, só com mouse e em loopback; se não houver quadro em 400 ms ou der erro, fica o badge capítulo + `MM:SS`.
- **Shaders:** o motor não tem shaders. Item "Perfil visual" com `filter` CSS/SVG no `<video>` (custo de GPU no navegador, sem Anime4K); encoder `auto|cpu` fica em Preferências.
- **PiP:** botão oculto sem `document.pictureInPictureEnabled`; legendas HTML não aparecem na janela PiP (aviso na primeira vez).
- **Fila:** só arquivos locais da mesma obra; sem vizinho, botão desativado.
- **LAN:** sem wizard; preferências ficam só no `localStorage` do aparelho.

## Riscos
- 12 arquivos já modificados e não commitados: o diff novo se mistura ao anterior.
- Remover os controles nativos (`vid.controls`) afeta toque, teclado e o sheet de explicação.
- `audio_pref=dub` pode exigir remux ao abrir.
- `onboardingCard` descrito no `CLAUDE.md` não existe no código; o wizard o substitui e o texto é corrigido.
- Auto Play com som pode ser bloqueado pelo navegador: mostrar o botão Play.

## Review Focus
1. `config.json` antigo/parcial: sem wizard e sem perder chaves.
2. Capítulos fora de ordem, sobrepostos ou além da duração: normalizados, barra soma 100%.
3. Skip automático após o usuário voltar para dentro do OP: não pula de novo na mesma sessão.
4. `ended` com Auto Next no último episódio: para, sem laço.
5. POST de preferências falhando (LAN/offline): UI continua e guarda localmente.

---

### Task 1: Config e migração
**Files:** Modify `hub/config.py`, `hub/server.py` (`set_config`, `public_cfg`), `tests/test_hub.py`
**Produces:** schema acima; `GET /api/config` inclui `is_local: bool`; `player_patch(patch)` responde 400 fora dos domínios.
- [ ] Testes: `test_onboarding_default_new_install` (False), `test_onboarding_existing_config_is_completed` (True, `library.paths` preservado), `test_player_prefs_validation` (`speed=9` → 400; `skip_mode="auto"` → 200)
- [ ] Rodar e ver falhar; implementar; suíte verde

### Task 2: Capítulos e fila
**Files:** Modify `hub/media.py`, `hub/server.py` (`file_info`), `tests/test_hub.py`
**Produces:** `Probe.chapters: list[dict]` = `{start, end, title, kind}` com `kind` `op|ed|episode`; `GET /api/files/{id}` ganha `chapters` e `queue: [{id, episode, season, name, current}]` ordenada.
- [ ] Testes: `test_parse_probe_chapters` (stderr com OP/Episode/ED; títulos não vazam para trilhas), `test_chapters_normalized`, `test_file_info_queue`
- [ ] Rodar e ver falhar; implementar; suíte verde

### Task 3: Preferências no navegador
**Files:** Create `web/prefs.js`; Modify `web/index.html`, `web/app.js` (boot), `web/styles.css`
**Produces:** `window.AiyoriPrefs = {load(): Promise<cfg>, get(): prefs, set(patch): Promise, applyAccent(id), isLocal(): bool, onChange(fn)}`
- [ ] Implementar (servidor em loopback; `localStorage` como override na LAN), migração única e destaque via `documentElement.style.setProperty`

### Task 4: HUD e barra
**Files:** Create `web/playerbar.js`, `web/player.css`; Modify `web/index.html` (`#player`), `web/player.js`
**Produces:** `window.AiyoriBar = {init(video, {onWake}), setChapters(list, duration), destroy()}`; `AiyoriPlayer` expõe `next()`, `prev()`, `openQueue()`.
- [ ] Vídeo 100%, gradientes, cabeçalho (obra / **Episódio X** + título via `/api/media/{id}`, sem bloquear), recolher/tela cheia
- [ ] Rodapé: play, anterior `<`, volume/mudo, `atual / total`; gaveta `^`, CC, PiP, Settings, tela cheia
- [ ] Barra segmentada, hover, botão/auto Skip, Auto Next; auto-hide sem controles nativos (menus abertos seguram o HUD)
- [ ] Seletores de legenda/áudio e botões 🎓 ⇅ Aa ? saem do topo para o Settings; atalhos atuais preservados, mais `m` (mudo), `n`/`b` (próximo/anterior)

### Task 5: Menu Settings
**Files:** Create `web/player-menu.js`; Modify `web/player.js`, `web/look.js`, `web/player.css`
**Produces:** `window.AiyoriMenu = {init(ctx), open(), close(), isOpen()}`
- [ ] Submenus `>` com valor ativo: Velocidade, Reprodução automática, Próximo automático, Pular OP/ED, Perfil visual, Atraso da legenda, Estilo das legendas (faixa original, simples/dupla, Modo Estudante, inverter, painel Aa), Aparência do player (destaque), Preferências (áudio, encoder, atalhos, refazer boas-vindas)
- [ ] `Esc` volta um nível; no mobile vira bottom sheet

### Task 6: Wizard
**Files:** Create `web/onboarding.js`, `web/onboarding.css`; Modify `web/index.html`, `web/app.js` (boot, `viewSettings`)
**Produces:** `window.AiyoriOnboarding = {maybeShow(cfg), open()}`
- [ ] `<dialog>` com progresso e 5 passos em cards: modo de uso; idiomas/legendas/áudio; fontes (pasta local grava em `library.paths`; provedores leva a `#/providers` ao concluir); player; destaque + rede local (avisa reinício)
- [ ] **Pular** e `Esc`: grava só `onboardingCompleted: true` (defaults/valores atuais intactos)
- [ ] Botão "Refazer boas-vindas" em Configurações, pré-preenchido
- [ ] Teste: `test_onboarding_assets_served_without_inline_script`

### Task 7: Validação e docs
**Files:** Modify `CLAUDE.md`
- [ ] Suíte completa; `node --check` nos JS se houver node (não há build/typecheck no projeto)
- [ ] Hub isolado: `AIYORI_HUB_DATA` no scratchpad, porta 18771, 2 episódios sintéticos com capítulos
- [ ] Playwright (accessibility tree): wizard completo, Pular + reload sem reaparecer, abrir Settings e cada submenu, Próximo episódio
- [ ] Atualizar `CLAUDE.md`
