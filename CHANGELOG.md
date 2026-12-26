# Changelog

All notable changes to **Aiyori Hub** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.0.0] - 2026-12-26

### Added
- **Command palette:** press `Ctrl+K` or `/` for a keyboard-driven palette that follows the Anime/Cinema mode.
- **System media controls:** title, cover and playback actions are exposed to the operating system's media keys.
- **Library upkeep:** the library is rescanned on startup and when its folders change (not in headless mode), and local cards show how many episodes are left to watch.
- **Spoiler-safe episode lists:** an option to blur episodes you have not watched.
- **Local Torznab indexers:** Prowlarr or Jackett on `127.0.0.1`/`localhost` can be installed from Plugins by ticking the local service option.
- **Remote Control protocol v2:** capability handshake and several controllers connected at the same time.
- Restored scroll position on back/forward, popover menus for every dropdown and new micro-animations.

### Changed
- The legacy `.bat` launchers and the Python tray app were removed; use the desktop installer, Docker or `python -m hub.server`.
- AniList rate limits are honored (`Retry-After`), with cached data served while blocked.
- Fewer requests while the app is idle or polling, and SRS cards are synced in batches.
- A crashed backend is restarted once automatically; if it fails again, the error is shown.
- Cancelling a download asks for confirmation.
- Larger touch targets for carousel indicators and a shorter search placeholder on phones.

### Fixed
- Remote Control no longer freezes after a reconnect or leaves the other side waiting after a disconnect.
- Cancelling a download could leave it marked as interrupted; the emptied download folder is now removed.
- Edits made with **Edit JSON** in Plugins were not saved.
- HTML entities shown literally in Cinema titles and synopses.
- A torrent stream at 0% now reads "Searching for peers" instead of looking stuck.
- Untranslated season and manga labels, raw byte counts in **Test search**, and sheets closing abruptly.
- Stability of adaptive streaming cleanup, the external mpv player, local database maintenance and app shutdown.
- The desktop shell only reuses port `18770` when the service there is Aiyori Hub.

### Upgrade Notes
- In-place upgrade from `v3.x` through the built-in updater; data and settings are preserved.
- Use `Aiyori Extension v2.3.0` for the Remote Control protocol v2.

## [3.1.0] - 2026-12-23

### Added
- **Unified Plugins hub (`#/plugins` & `#/movies/plugins`):** Full plugin management with **Edit JSON**, **Test search**, priority reordering (`↑`/`↓`), and interactive **Configure** modals for built-in templates.
- **Subtle header update indicator:** Compact update badge next to the logo when a newer release is available.
- **Automatic What's New modal:** Highlights version changes after updating, and remains accessible anytime from the Settings save bar.
- **Release Calendar manual refresh:** Added a manual **Refresh** button on the Release Calendar.

### Changed
- **Retired legacy Providers & Cinema Addons screens/tabs:** Replaced with automatic hash redirects (`#/providers` → `#/plugins`, `#/movies/addons` → `#/movies/plugins`) while keeping full backend API backward compatibility.
- **Consolidated Settings panels:** Merged `Streaming / Transcoding` and `Video and cache` for cleaner navigation.
- **Streamlined detail views:** Removed duplicate hero Glossary button, duplicate Ep. 1–3 strip, and empty thumbnail boxes on Anime detail pages, and compacted empty-stream actions in Cinema.

### Fixed
- Sticky Settings `Save` / `Save settings` bar overlapping controls and duplicate `What's New` button in `Data and backup`.
- `<select>` chevron spacing across Settings and modals.
- Blue slider accent leak in Cinema Mode.
- Mobile spacing on Home, Cinema, Plugins (`#/plugins`), and Remote Control.
- Genre scroll arrow (`>`) overlapping genre labels on Trending now (desktop and mobile).
- Raw `dl.st_done` i18n key displayed in Downloads and residual provider wording across all 4 locales (`pt-BR`, `en`, `es`, `ja`).
- Portuguese localization leaks in the English UI.

### Upgrade Notes
- Seamless in-place upgrade from `v3.0.0` and `v2.2.x` via the built-in updater.
- `Aiyori Extension v2.2.0` remains compatible.

## [3.0.0] - 2026-12-23

### Added
- **Multi-OS desktop builds & headless Docker:** Linux (`.AppImage`/`.deb`) and macOS (`.dmg`/`.app.tar.gz`) Tauri v2 builds alongside Windows NSIS, plus headless Docker support (`Dockerfile`, `docker-compose.yml`, `docs/DOCKER.md`).
- **Bidirectional AniList OAuth sync (opt-in):** Automatic progress sync at `>= 85%` watched, rewatch downgrade protection, and an offline retry queue.
- **On-demand FFmpeg/HLS & fMP4 Mediastream:** Adaptive streaming with separated `.ass`/`.srt` subtitle tracks (no burn-in, preserving Study and Spoiler modes).
- **Skip OP/ED & Filler/Recap badges:** Local AniSkip + MKV chapters integration (`Shift+S` shortcut) and Jikan Filler/Recap episode badges.
- **Unified Plugins tab:** Centralized `#/plugins` and `#/movies/plugins` interface for declarative Anime indexers and Stremio addons.
- **Open-source governance & docs:** Expanded `CONTRIBUTING.md`, `SECURITY.md`, GitHub Issue Forms, `docs/ARCHITECTURE.md`, and `docs/MIGRATION.md`.

### Fixed
- Stremio manifest ID normalization for addon resolution.
- RSS `<description>` magnet link and file size fallback parsing.
- ASS dialogue filter preserving styles whose names contain `op`/`ed`.
- fMP4 pipe file descriptor cleanup on stream shutdown/cancellation.
- Health-check payload limit adjusted for large provider feeds.
- SSRF redirect error wrapping for consistent handling across drivers.
- `<select>` caret alignment in Chromium-based webviews/browsers.

### Upgrade Notes
- Automatic non-destructive SQLite migration from `v2.2.x`.
- Exporting a backup ZIP before upgrading is recommended.
- `Aiyori Extension v2.2.0` remains compatible with `v3.0.0`.
- See [docs/MIGRATION.md](docs/MIGRATION.md) and [docs/DOCKER.md](docs/DOCKER.md) for details.

## [2.2.1] - 2026-12-23

### Fixed
- **Desktop external links:** External `http`/`https` links inside the Tauri desktop app now open directly in the system default browser.
- **Native desktop shell polish:** Blocked browser context menus (outside editable inputs) and browser-only shortcuts (`Ctrl+S`/`P`/`U`/`J`/`H`) in Tauri desktop mode.
- **Windows Volume Mixer identity:** Audio sessions from Aiyori's WebView2 subprocesses are now identified as **Aiyori Hub** via WASAPI.
- **Mobile Remote subtitle overlay:** Removed the distracting `"No speech right now"` pill flashing between subtitle cues in `#/remote` fullscreen/stream overlay.
- **Cross-platform CI & Rust checks:** Fixed cross-platform CI test failures on `windows-latest` and `ubuntu-latest` and added a `tauri-rust` CI job.
- **Auto-updater NSIS filename normalization:** Normalized NSIS installer filenames (`Aiyori.Hub_...`) in `release.yml` so `latest.json` never produces `404 Not Found` on in-app auto-updates.

## [2.2.0] - 2026-12-22

### Added
- **Official offline splash logo:** Replaced the generic SVG triangle in the Tauri v2 startup splash with the official Aiyori Hub `logo.png` bundled locally (`img-src 'self' data:`).
- **Unified search autocomplete:** Added debounced, race-safe autocomplete (`AbortController`, `spellcheck="false"`, full keyboard navigation `ArrowUp`/`ArrowDown`/`Enter`/`Escape`, and strict Anime vs. Cinema endpoint isolation) in the top search bar across all 4 UI locales (`en`, `pt-BR`, `es`, `ja`).
- **Crunchyroll language switching & Skip Intro `+1:30`:** Exposed audio version selection (`episode_versions` / `switch_audio_version`), source subtitle track switching (`select_track`), and AI target language switching (`set_target_lang`) from `#/remote`, alongside Skip Intro with safe Bitmovin `MAIN`-world `+1:30` fallback and end-of-episode clamping.
- **Refreshed English screenshot gallery:** Replaced legacy screenshots with 6 clean views covering Anime (Home, Discover, Calendar), Cinema (Movies & Series, Addons), and connected Mobile Remote (`390×844`).

### Fixed
- **Cinema ↔ Animes mode switching stability:** Added `AbortSignal` cancellation on in-flight catalog/Cinema requests, cleaned up view classes and drag-scroll listeners via `viewScope`, cleared Cinema backdrops cleanly on return, and prevented stale responses from overwriting the active view.
- **Long-session subtitle & control resilience:** Hardened `#/remote` subtitle rendering against transient empty updates and rapid reconnects (`seq=1` reset, `visibilitychange`, out-of-buffer Bitmovin seeks).
- **Cinema & Settings UI polish:** Removed the duplicate search bar inside Cinema's filter toolbar (keeping the top search bar synced with `?q=`), centered the genre `<select>` chevron vertically with `ui-polish` tokens, and added bottom padding to `.set-tabs-wrap` so the sticky Save bar never overlaps scrolling content. Updated Service Worker to `1.0.0-r25`.

## [2.1.0] - 2026-12-22

### Added
- In-app one-click Tauri v2 Updater with download progress and safe Python sidecar shutdown before NSIS installation (with manual download fallback in browser/LAN sessions).
- One-click `aria2c` installer in Settings, `#/downloads`, and Onboarding, saving to the writable `user_bin_dir` with HTTPS allowlist validation and anti-Zip-Slip / PE binary checks.
- Crunchyroll **Explore** catalog in `#/remote` with `Popular`, `New`, `Simulcast`, genre selector, and `Load more` pagination (Service Worker `1.0.0-r22`, offline store `aiyori-offline-v1` preserved).

### Fixed
- Fixed `Remote Control` sidebar icon alignment in collapsed/tablet states (`.rm-nav-dot`).
- Improved Settings / Data & Backup vertical spacing and `fetch` + Blob export UX with busy state and toast feedback.
- Removed legacy `.bat`/`venv` installation hints across all 4 UI locales (`pt-BR`, `en`, `es`, `ja`).

## [2.0.1] - 2026-12-22

### Added
- English open-source documentation (`README.md`, preserving `README.pt-BR.md`), `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates, and clean UI screenshots in `docs/screenshots/`.
- Repository `LICENSE` (MIT) aligned with the public release tree.

### Changed
- Service Worker updated to `1.0.0-r19` (offline cache store `aiyori-offline-v1` preserved).

### Fixed
- Hardened the remote controller `producerConnected` handshake on `/ws/remote` for reliable reconnects.
- Fixed portrait mobile fullscreen layout wrapping and sizing in `web/styles.css`.
- Fixed catalog search race condition, refined card layout, and removed duplicate native WebKit search-cancel buttons.
- Improved stress-test stability in `tests/test_remote.py` and `tests/test_web_sanity.mjs`.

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
- Para utilizar Controle Remoto, Catálogo Crunchyroll, Drawer da Extensão e Sync SRS, atualize também a extensão complementar **Aiyori Extension** para a versão compatível.

## [1.0.0]

- Lançamento inicial standalone com biblioteca local, descoberta AniList, Modo Cinema (TMDB / addons Stremio), Player de Estudo com legendas duplas, motor próprio de IA (Gemini, Groq, OpenRouter `:free`, xAI), Caderno/Mini-Anki (SRS), TTS Neural, downloads via aria2c, Modo Celular (LAN) com PWA offline e interface em 4 idiomas (`pt-BR`, `en`, `es`, `ja`).
