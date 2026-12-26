# Aiyori Hub (`v4.0.0`)

[English](README.md) · [Changelog](CHANGELOG.md) · [Contribuir](CONTRIBUTING.md) · [Segurança](SECURITY.md) · [Arquitetura](docs/ARCHITECTURE.md) · [Docker](docs/DOCKER.md) · [Migração](docs/MIGRATION.md)

Central local **100% standalone** para assistir animes, filmes e séries e **estudar idiomas** com seus vídeos:
biblioteca com capas e dados do AniList/TMDB, "Continuar assistindo", descoberta, downloads e um **Player de Estudo**
com legenda dupla (tradução de apoio em cima, original clicável embaixo), motor próprio de IA e síntese de voz neural.

Tudo roda no seu PC (`http://127.0.0.1:18770`). Sem conta, sem API paga.

## Capturas de Tela

| Animes — Início | Animes — Descobrir |
| :---: | :---: |
| ![Tela inicial de Animes do Aiyori Hub](docs/screenshots/animes-home.png) | ![Tela Descobrir de Animes do Aiyori Hub](docs/screenshots/animes-discover.png) |

| Animes — Calendário | Cinema — Filmes & Séries |
| :---: | :---: |
| ![Calendário semanal do Aiyori Hub](docs/screenshots/animes-calendar.png) | ![Modo Cinema do Aiyori Hub](docs/screenshots/cinema-movies.png) |

| Plugins Unificados | Controle Remoto Mobile (`390×844`) |
| :---: | :---: |
| ![Aba unificada de Plugins do Aiyori Hub](docs/screenshots/plugins.png) | ![Controle remoto mobile do Aiyori Hub](docs/screenshots/mobile-remote.png) |

## Começar

### Instalador Desktop (recomendado)
1. Baixe o instalador Tauri v2 mais recente para o seu sistema em [GitHub Releases](https://github.com/lecheyes/Aiyori-Hub/releases/latest) — Windows (NSIS), Linux (`.AppImage`/`.deb`) ou macOS (`.dmg`/`.app.tar.gz`) — e confira os checksums em `SHA256SUMS.txt`.
2. Execute o instalador e abra o **Aiyori Hub** pelo menu do sistema ou pela bandeja.
   Na primeira vez, `data\downloads` vira a pasta da biblioteca e um onboarding guiado ajuda na configuração.
3. (Opcional) Adicione uma chave **gratuita** de IA (**Gemini**, **Groq**, **OpenRouter `:free`** ou **xAI**) em
   **Configurações → Motor de IA** para traduções sob demanda e explicações no contexto.
4. (Opcional) Em **Configurações → Biblioteca & Rede**, adicione pastas de vídeos existentes ou gerencie fontes em **Plugins**.
5. (Opcional) Para controle remoto via celular, catálogo Crunchyroll e sync SRS com o navegador, instale a extensão complementar: [lecheyes/aiyori-extension](https://github.com/lecheyes/aiyori-extension) (`v2.3.0`).

### Docker (Headless / NAS)
Consulte [docs/DOCKER.md](docs/DOCKER.md) para mapeamento de volumes e acesso LAN:

```powershell
docker compose up -d
```

### Executar a partir do código-fonte
Pré-requisitos: Python `3.12`, Node.js `20+` e (para desenvolvimento desktop) Rust estável com pré-requisitos do Tauri v2.

```powershell
python -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python.exe -m hub.server
```

Para desenvolvimento do shell desktop Tauri v2:

```powershell
cd src-tauri && cargo tauri dev
```

## Principais Recursos (`v4.0.0`)

**Novo na v4.0:** paleta de comandos (`Ctrl+K` ou `/`), teclas de mídia do sistema, reescaneamento automático da biblioteca com contagem de não assistidos e desfoque anti-spoiler, controle remoto com protocolo v2 e vários controles, e indexadores Torznab locais opcionais. Veja o [Changelog](CHANGELOG.md).

- **App Desktop Nativo (Tauri v2) & Docker Headless:** builds multiplataforma para Windows (NSIS), Linux (`.AppImage`/`.deb`) e macOS (`.dmg`/`.app.tar.gz`) com sidecar Python empacotado (`--onedir`), splash com logo oficial offline, bandeja nativa, indicador sutil de atualização ao lado da logo, modal automático **"Novidades da versão"**, atualizador in-app com um clique (encerrando o sidecar com segurança via GitHub Releases), instalador one-click do `aria2c` e modo servidor headless via Docker (`Dockerfile` / `docker-compose.yml`).
- **Sync AniList OAuth Bidirecional (opt-in):** atualização automática de progresso ao atingir `>= 85%` assistido, proteção contra downgrade em rewatch e fila offline com retry.
- **Mediastream FFmpeg/HLS & fMP4 + Skip OP/ED & Fillers:** streaming sob demanda com legendas `.ass`/`.srt` separadas (sem burn-in, preservando Modo Estudo/Spoiler), Skip OP/ED local via AniSkip + capítulos MKV (`Shift+S`) e selos Filler/Recap via Jikan.
- **Aba Plugins Unificada (`#/plugins` e `#/movies/plugins`):** gerenciamento centralizado de indexadores declarativos de Anime e addons Stremio com **Editar JSON**, **Testar busca**, reordenação de prioridade (`↑`/`↓`) e modais interativos **Configurar**.
- **Controle Remoto Mobile (`#/remote`) & Integração Web:** streaming WebRTC até `1080p`, Catálogo Crunchyroll (*Continuar*, *Minha Lista*, **Explorar** com *Populares*, *Novos*, *Simulcast*, gêneros e *Carregar mais*, *Busca*, *Temporadas/Episódios*), troca de idioma de áudio/legenda/IA em reprodução, **Skip Intro** com fallback `+1:30` via Bitmovin, Drawer de Controle da Extensão (`ext_state` sanitizado), Modo Estudo com Spoiler estritamente na pausa (`0px` layout shift) e **Sync SRS bidirecional** (`POST /api/srs/sync`).
- **Busca com Autocomplete:** sugestões instantâneas isoladas por modo (Animes via AniList / Cinema via TMDB e addons), com proteção contra respostas fora de ordem (`AbortController`) e navegação por teclado.
- **IA Local (Ollama / OpenAI-compatible):** suporte a modelos locais além dos planos gratuitos em nuvem.
- **Biblioteca & Descoberta (Animes):** varredura recursiva, reconhecimento de releases (`[Grupo] Título - 02 (1080p).mkv`, `S01E02`…), match automático/manual no AniList, calendário semanal/mensal, listas públicas, favoritos e "Continuar assistindo".
- **Modo Cinema (Filmes & Séries):** alternador Animes ↔ Cinema no sidebar, metadados via **TMDB**, suporte a **addons Stremio** (escopos isolados `cinema`/`anime`), streaming via TorrServer local ou aria2 embutido e tema/configurações independentes.
- **Player de Estudo & Reprodução:** legendas duplas unificadas em `CC`, busca de legendas prontas (OpenSubtitles, SubDL, Jimaku), upload `.srt/.ass`, glossário por obra (com CSV), Modo Spoiler, HUD customizada, perfil visual CSS/SVG, capítulos OP/ED, **transcode/remux com GPU→CPU**, **HLS progressivo sob demanda** e suporte a **player externo** (mpv, VLC, MPC-HC).
- **Motor Próprio de IA & Fila Única:** tradução por lotes priorizada pela posição atual do player, tradução parcial progressiva, fallback automático entre modelos e explicação de palavras/expressões no contexto (sem dependência do Aiyori Desktop).
- **Caderno & Mini-Anki (SRS):** revisão espaçada SM-2 lite (`again`/`good`/`easy`), meta diária e exportação em `anki_tsv` e `markdown`.
- **TTS Neural:** pronúncia via `edge-tts` e `kokoro-onnx` (instalável sob demanda, cache LRU em disco) com fallback para `window.speechSynthesis`.
- **Provedores, Downloads & Auto-Next:** drivers genéricos (`json_feed`, `rss_xml`, `torznab`), botão one-click **Assistir**, preferência de áudio + modal **Escolher versão** com selos (`JP`, `Dual`, `EN Dub`, `PT-BR`), download automático do próximo episódio (`N+1`) com limite dinâmico de banda e escolha de arquivos em packs.
- **Modo Celular (LAN) & PWA Offline:** acesso opt-in na rede local (`lan_enabled: false` por padrão) com pareamento por QR Code / PIN de 6 dígitos (`/pair` sem JS), suporte opcional a HTTPS (`lan_https_url`), exportação MP4/MKV com legendas duplas, seletor de áudio, download em lote (**Baixar vários**) e **PWA offline** (OPFS/Cache API + sincronização ao reconectar).
- **4 Idiomas de Interface (i18n):** `pt-BR` (padrão), `en`, `es` e `ja` com paridade exata de chaves e placeholders.
- **Extras & Manutenção:** backup/restauração `.zip`, limpeza de episódios assistidos, stats de disco, verificação de atualizações e Discord Rich Presence opt-in.

| Atalho | Ação |
|---|---|
| `Espaço` | play/pausa |
| `Alt+←` / `Alt+→` | fala anterior / próxima |
| `Alt+R` | repetir a fala |
| `Alt+S` | salvar a frase no Caderno |
| `Alt+D` / `Alt+I` | Modo Estudante / inverter destaque |
| `Alt+L` | abrir menu de Legendas (`CC`) |
| `Alt+F` | tela cheia |
| `M` / `N` / `Shift+N` / `B` | mudo / próximo / próximo não assistido / fila |
| `Esc` | fechar painel ou sair do player |

## Provedores e Downloads
Os drivers de protocolo são genéricos; `hub/providers/catalog.json` é 100% neutro e contém apenas templates
(`json_feed`, `rss_xml`, `torznab`, Prowlarr/Jackett em `127.0.0.1`). Ao ativar ou importar, os perfis ficam em
`data/providers/*.json` (fora do Git).

| Driver | Campos do perfil |
|---|---|
| `json_feed` | `url` com `{query}` (e `{episode}` opcional); `items_path` até a lista; `fields` mapeia `title`, `size`, `seeders`, `leechers`, `magnet`, `link`, `info_hash`, `date`, `page`, `files` |
| `rss_xml` | `url` do feed RSS de busca (com `{query}`; sem ele vai em `?q=`; `filter_local: true` para filtro local); lê `<item>`, `<enclosure>`, `<link>` e tags de seeders/tamanho/hash |
| `torznab` | `url` do endpoint (Prowlarr/Jackett), `apikey` (nunca exposta ao navegador), `categories` (ex.: `5070`) |

Campos comuns: `id`, `name`, `driver`, `enabled`, `local`, `site_url`. Endereços da rede local só são aceitos com `"local": true`.

## Testes e Validação
```powershell
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
node --test tests\test_web_sanity.mjs
venv\Scripts\python.exe -W default tests\test_hub.py
venv\Scripts\python.exe -W default -m pytest tests\test_plugins.py tests\test_mediastream.py tests\test_anilist_sync.py tests\test_skip_and_fillers.py tests\test_cross_platform_release.py tests\test_remote.py tests\test_local_ai.py tests\test_platform_os.py tests\test_diagnostics.py tests\test_offline.py tests\test_audio.py -q
cargo test --manifest-path src-tauri\Cargo.toml
```
Suítes 100% offline: AniList, TMDB, addons, LLM, feeds e aria2c são simulados; os vídeos de teste são gerados pelo `ffmpeg`.
