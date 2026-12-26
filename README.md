# Aiyori Hub

Local-first desktop hub for watching anime, movies, and series with dual subtitles, immersion study tools, and a LAN mobile remote control. Built with a Tauri v2 shell and a local Python/FastAPI sidecar backed by SQLite (WAL) — no accounts and no paid APIs.

[![Latest Release](https://img.shields.io/github/v/release/lecheyes/Aiyori-Hub)](https://github.com/lecheyes/Aiyori-Hub/releases/latest)
[![CI](https://github.com/lecheyes/Aiyori-Hub/actions/workflows/ci.yml/badge.svg)](https://github.com/lecheyes/Aiyori-Hub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Tauri v2](https://img.shields.io/badge/Desktop-Tauri%20v2-24C8DB?logo=tauri&logoColor=white)](https://v2.tauri.app/)
[![Python 3.12 / FastAPI](https://img.shields.io/badge/Backend-Python%203.12%20%7C%20FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)

[Português (BR)](README.pt-BR.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Architecture](docs/ARCHITECTURE.md) · [Docker](docs/DOCKER.md) · [Migration](docs/MIGRATION.md)

## Screenshots

| Animes — Home | Animes — Discover |
| :---: | :---: |
| ![Aiyori Hub Anime home screen](docs/screenshots/animes-home.png) | ![Aiyori Hub Anime discover view](docs/screenshots/animes-discover.png) |

| Animes — Calendar | Cinema — Movies & Series |
| :---: | :---: |
| ![Aiyori Hub weekly release calendar](docs/screenshots/animes-calendar.png) | ![Aiyori Hub Cinema mode home screen](docs/screenshots/cinema-movies.png) |

| Unified Plugins | Mobile Remote (`390×844`) |
| :---: | :---: |
| ![Aiyori Hub unified Plugins manager](docs/screenshots/plugins.png) | ![Aiyori Hub mobile remote control](docs/screenshots/mobile-remote.png) |

## Key Features

**New in v4.0:** command palette (`Ctrl+K` or `/`), system media keys, automatic library rescans with unwatched counts and spoiler blur, Remote Control protocol v2 with multiple controllers, and opt-in local Torznab indexers. See the [Changelog](CHANGELOG.md).

- **Desktop App (Tauri v2 + Python sidecar) & Headless Docker:** Cross-platform desktop builds (Windows NSIS, Linux `.AppImage`/`.deb`, macOS `.dmg`/`.app.tar.gz`) with native system tray, managed sidecar lifecycle (`--onedir`), subtle header update indicator, automatic *What's New* modal, in-app one-click signed auto-updater (`latest.json` + `SHA256SUMS.txt`), one-click `aria2c` installer, and headless Docker support (`Dockerfile` / `docker-compose.yml`).
- **Bidirectional AniList OAuth Sync (opt-in):** Automatic progress sync at `>= 85%` watched, rewatch downgrade protection, and an offline retry queue.
- **On-Demand Mediastream & Smart Playback:** FFmpeg/HLS & fMP4 mediastream with separated `.ass`/`.srt` subtitles (no burn-in, preserving Study/Spoiler mode), local AniSkip + MKV chapters Skip OP/ED (`Shift+S`), and Jikan Filler/Recap badges.
- **Unified Plugins Tab (`#/plugins` & `#/movies/plugins`):** Declarative Anime indexers and Stremio addons managed in one place with **Edit JSON**, **Test search**, priority reordering (`↑`/`↓`), and interactive **Configure** modals.
- **LAN Mobile Remote (`#/remote`):** Opt-in local-network PWA paired via QR code or 6-digit PIN (`/pair`). Streams live video from the browser companion over WebRTC up to `1080p` (`1080p | 720p | 480p`), syncs dual subtitles in real time, and sends playback/episode commands over `/ws/remote`.
- **Crunchyroll Catalog & Playback Controls on Mobile:** Browse *Continue Watching*, *My List*, **Explore** (*Popular*, *New*, *Simulcast*, genre selector, and *Load more*), *Search*, and *Seasons → Episodes* drill-down from your phone. Switch audio versions, source subtitle tracks, and AI target languages directly from `#/remote`, plus **Skip Intro** with automatic `+1:30` Bitmovin fallback.
- **Unified Search Autocomplete:** Instant, race-safe search suggestions in both Anime (AniList) and Cinema (TMDB / addons) modes with full keyboard navigation (`ArrowUp`/`ArrowDown`/`Enter`/`Escape`) and strict mode isolation.
- **Immersion Study Mode & Pause-Only Spoiler:** Interactive dual subtitles (study language primary, support translation secondary), word lookup in context, shadowing controls, and a Spoiler mode that reveals translations strictly on pause with zero layout shift.
- **Bidirectional SRS Sync (`POST /api/srs/sync`):** Keeps vocabulary and sentence notes synchronized between the browser extension and local SQLite with `(word, lang)` deduplication, deterministic `updatedAt` resolution, and tombstone deletions (`deletedAt`). Export decks as Anki TSV or Markdown.
- **Local Player & Cinema Mode:** Recursive library scanner, AniList/TMDB metadata matching, weekly/monthly airing calendar, GPU-to-CPU remux/transcode with progressive HLS, external player support (`mpv`, `VLC`, `MPC-HC`), and an isolated Cinema Mode for movies and series.
- **Local & Free-Tier AI:** Bring your own free-tier API key or run local Ollama / OpenAI-compatible models for batch translation and contextual explanations, plus neural TTS (`edge-tts`, optional `kokoro-onnx`).
- **Four UI Languages & Strict Local Security:** Interface available in `en`, `pt-BR`, `es`, and `ja` with full key/placeholder parity. Strict CSP (`script-src 'self'`), anti-SSRF redirect validation, and masked config secrets kept solely in your local data directory.

## Architecture

```mermaid
flowchart LR
    EXT["Browser Extension<br/>(companion)"]
    subgraph PC["Local Windows PC"]
        TAURI["Tauri v2 Shell<br/>(tray + updater)"]
        HUB["FastAPI Hub<br/>127.0.0.1:18770"]
        DB[("SQLite (WAL)<br/>+ local data/")]
        TAURI -->|manages sidecar| HUB
        HUB <--> DB
    end
    PHONE["Mobile PWA (#/remote)<br/>LAN opt-in via /pair"]

    EXT <-->|"WebSocket /ws/remote + REST /api/srs/sync"| HUB
    HUB <-->|"WebSocket + WebRTC signaling (up to 1080p)"| PHONE
```

The Hub binds to `127.0.0.1:18770` by default. LAN access is disabled until explicitly enabled and enforces host validation plus cookie-backed pairing. API keys, tokens, and local filesystem paths are never exposed over `/ws/remote` or in browser URLs (media uses opaque `/api/files/{id}/...` IDs).

## Quick Start

### Desktop Installer (recommended)
1. Download the latest Tauri v2 installer for your platform from [GitHub Releases](https://github.com/lecheyes/Aiyori-Hub/releases/latest) — Windows (NSIS), Linux (`.AppImage`/`.deb`), or macOS (`.dmg`/`.app.tar.gz`) — and verify checksums with `SHA256SUMS.txt`.
2. Run the installer and launch **Aiyori Hub** from your app menu or system tray.
3. For browser playback, WebRTC remote streaming, Crunchyroll catalog browsing, and SRS sync, install the companion extension: [lecheyes/aiyori-extension](https://github.com/lecheyes/aiyori-extension) (`v2.3.0`).

### Docker (Headless / NAS)
See [docs/DOCKER.md](docs/DOCKER.md) for persistent volume mappings and LAN settings:

```powershell
docker compose up -d
```

### Run from Source
Prerequisites: Python `3.12`, Node.js `20+`, and (for Tauri builds) Rust stable with Tauri v2 prerequisites.

```powershell
python -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python.exe -m hub.server
```

For Tauri desktop development:

```powershell
cd src-tauri && cargo tauri dev
```

### Privacy & Cost
Aiyori Hub runs locally on your machine with no telemetry and no paid API requirements. Public AniList metadata works out of the box; optional LLM features accept your own free-tier cloud keys or a local model server.

## Testing & Contributing

Run the same checks executed in CI:

```powershell
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
node --test tests/test_web_sanity.mjs
venv\Scripts\python.exe -m pytest tests/test_plugins.py tests/test_mediastream.py tests/test_anilist_sync.py tests/test_skip_and_fillers.py tests/test_cross_platform_release.py tests/test_remote.py tests/test_local_ai.py tests/test_platform_os.py tests/test_diagnostics.py tests/test_offline.py tests/test_audio.py -q
venv\Scripts\python.exe tests/test_hub.py
cd src-tauri
cargo check
cargo test
```

All test suites run offline using mocks and synthetic fixtures. See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidelines, [SECURITY.md](SECURITY.md) for vulnerability reporting, and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations.

## License

Released under the [MIT License](LICENSE). Third-party notices are listed in `licenses/THIRD_PARTY_LICENSES.txt`.
