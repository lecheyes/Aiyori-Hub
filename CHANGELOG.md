# Changelog

Todas as alterações relevantes do **Aiyori Hub** são documentadas neste arquivo.

O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e o projeto adota [Semantic Versioning](https://semver.org/lang/pt-BR/).

## [2.0.0] - 2026-12-20

### Novidades
- **App Desktop Nativo (Tauri v2):** instalador Windows (NSIS), bandeja nativa, gerenciamento de ciclo de vida do sidecar Python (`--onedir` via Job Object) e auto-updater assinado via GitHub Releases (`latest.json` + `SHA256SUMS.txt`).
- **Controle Remoto Mobile (`#/remote`):** servidor WebSocket `/ws/remote`, player de vídeo ao vivo via WebRTC até **`1080p`** (`1080p | 720p | 480p`), sincronização em tempo real de legendas (`cues_sync`), modo `tabfill` automático no navegador do PC e navegação entre falas e episódios (`next_episode`).
- **Catálogo Crunchyroll no Celular:** abas *Continuar Assistindo*, *Minha Lista*, *Busca* e drill-down *Temporadas → Episódios* com comando `open_episode` protegido por allowlist estrita de `/watch/` e sem tráfego de tokens ou cookies pelo WebSocket.
- **Drawer de Controle da Extensão no `#/remote`:** painel com `ext_state` sanitizado (provedores configurados sem expor chaves de API, trilhas disponíveis, indicador de cache hit, keepalive MV3 e erros explícitos), permitindo trocar provedor/trilha, retraduzir e limpar cache pelo celular.
- **Sincronização SRS Bidirecional (`POST /api/srs/sync`):** unificação do vocabulário/Caderno entre a extensão complementar e o SQLite local do Aiyori Hub com deduplicação por `(word, lang)`, resolução determinística por `updatedAt` e suporte a exclusões com tombstone (`deletedAt`).
- **IA Local & Packs de Glossário:** suporte a provedores locais compatíveis com Ollama/OpenAI e importação/exportação de glossários em JSON.

### Melhorias
- **Modo Estudo refinado no `#/remote`:** língua de estudo como linha principal (maior) e tradução como apoio (menor), **Modo Spoiler** revelando estritamente ao pausar (pausa manual, consulta de palavra ou Shadowing) com `0px` de layout shift, caixa de legenda compacta em paisagem e remoção de dicas visuais redundantes.
- **Arquitetura & Diagnóstico:** modularização do backend (`hub/*_routes.py`, `hub/platform_os.py`, `hub/sidecar.py`), CI multi-OS (`windows-latest` + `ubuntu-latest`), Service Worker `1.0.0-r16` (`OFF = 'aiyori-offline-v1'`) e paridade completa de chaves/placeholders nos 4 idiomas (`pt-BR`, `en`, `es`, `ja`).

### Correções
- Estabilidade da legenda dupla e continuidade automática após `next_episode`, com preservação de `volume`, `muted` e `playbackRate`.
- Proteção reforçada contra vazamento de segredos e CSP estrita (`img-src` restrito apenas ao host oficial de capas da Crunchyroll).

### Notas de Atualização
- Compatível com bancos `hub.db` da `v1.0.0`: colunas de sincronização SRS (`updated_at` e `deleted_at`) são adicionadas automaticamente na inicialização.
- Para utilizar Controle Remoto, Catálogo Crunchyroll, Drawer da Extensão e Sync SRS, atualize também a extensão complementar **Aiyori / TradutorAnime** para a versão compatível.

## [1.0.0]

- Lançamento inicial standalone com biblioteca local, descoberta AniList, Modo Cinema (TMDB / addons Stremio), Player de Estudo com legendas duplas, motor próprio de IA (Gemini, Groq, OpenRouter `:free`, xAI), Caderno/Mini-Anki (SRS), TTS Neural, downloads via aria2c, Modo Celular (LAN) com PWA offline e interface em 4 idiomas (`pt-BR`, `en`, `es`, `ja`).
