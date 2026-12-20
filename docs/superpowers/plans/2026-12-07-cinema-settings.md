# Configurações do Modo Cinema — plano curto

**Spec:** pedido do usuário (2026-12-07). Animes (`#/settings`, tema, accent, layout) não muda.

## Chaves novas em `config.cinema` (deep-merge mantém `config.json` antigo)
`theme` crimson|obsidian|midnight · `accent_color` crimson|ruby|amber_gold|platinum|#RRGGBB · `hero_autoplay` true ·
`cover_accent` false · `playback_mode` stream|aria2 (`download` antigo continua aceito) · `preferred_quality` any|2160p|1080p|720p ·
`preferred_audio` any|pt-BR|en|original · `auto_addon_subs` true · `torrserver_url` (só loopback; vazio = aria2) ·
`metadata_lang` ""(segue a interface)|pt-BR|en|es|ja · `library_folders` [] · `downloads_dir` "".

## Abas de `#/movies/settings?tab=`
`cinema` (aparência) · `streaming` · `addons` · `library` · `system`. Chave de sessão própria da aba ativa.

## Isolamento
`theme-init.js`: `data-cinema-theme` + variáveis inline só com `data-app-mode="cinema"`; saem ao voltar para Animes.
Pastas do Cinema: classificadas pela raiz mais específica (empate = Animes); varredura própria; fora de `/api/library`.

## Arquivos
Novos: `hub/cinema_settings.py`, `web/cinema-settings.js`.
Editados: `hub/config.py`, `hub/server.py`, `hub/cinema_routes.py`, `web/{app,cinema,movies,prefs,theme-init}.js`,
`web/styles.css`, `web/index.html`, `web/lang/*.js`, `tests/test_hub.py`.

## Testes
Persistência/validação sem tocar `appearance`; limpeza de cache + bloqueio LAN; pastas separadas; paridade i18n (já existe).

## Review Focus
Pasta repetida nas duas bibliotecas · config antigo com `download` · prefs.load na tela do Cinema apagando o accent ·
trocar de modo com preview de cor aberto · aparelho pareado (somente leitura).
