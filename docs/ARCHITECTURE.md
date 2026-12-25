# Architecture

Aiyori Hub is a local-first desktop app composed of three layers that run on the user's machine, plus an optional companion browser extension and an optional paired phone.

```mermaid
flowchart LR
    EXT["Aiyori Extension (browser)"]
    PHONE["Phone PWA (#/remote)"]
    subgraph PC["Local machine"]
        SHELL["src-tauri: Tauri v2 shell"]
        HUB["hub: FastAPI sidecar 127.0.0.1:18770"]
        WEB["web: SPA + PWA"]
        DB[("SQLite WAL + local data dir")]
        SHELL -->|spawns and supervises| HUB
        SHELL -->|webview loads| WEB
        WEB -->|REST| HUB
        HUB <--> DB
    end
    EXT <-->|"/ws/remote role=producer + POST /api/srs/sync"| HUB
    PHONE <-->|"/ws/remote role=controller (LAN opt-in, /pair)"| HUB
```

## Desktop Shell (`src-tauri/`)

Rust crate built with Tauri v2 and packaged for cross-platform desktop distribution: Windows (NSIS), Linux (`.AppImage`/`.deb`), and macOS (`.dmg`/`.app.tar.gz`).

| File | Responsibility |
| --- | --- |
| [`lib.rs`](../src-tauri/src/lib.rs) | App entry: window, plugins, IPC command registration, lifecycle. |
| [`sidecar.rs`](../src-tauri/src/sidecar.rs) | Starts the bundled Python sidecar (`--onedir`), waits for health, restarts and shuts it down. |
| [`win_job.rs`](../src-tauri/src/win_job.rs) | Windows Job Object so the sidecar tree dies with the shell; dark title bar. |
| [`updater.rs`](../src-tauri/src/updater.rs) | `check_app_update` / `install_app_update` commands (signed `latest.json`), loopback-origin guard, sidecar shutdown before NSIS runs. |
| [`audio_identity.rs`](../src-tauri/src/audio_identity.rs) | WASAPI worker that renames WebView2 audio sessions to "Aiyori Hub" in the Windows Volume Mixer. |
| [`shell.rs`](../src-tauri/src/shell.rs) | `open_external_url` (public `http`/`https` only) and native webview hardening (context menu, browser shortcuts). |
| [`tray.rs`](../src-tauri/src/tray.rs) | System tray menu localized in the four UI languages. |

IPC permissions are declared in [`capabilities/default.json`](../src-tauri/capabilities/default.json) and only granted to `http://127.0.0.1:*` and `http://localhost:*`. The shell CSP lives in [`tauri.conf.json`](../src-tauri/tauri.conf.json).

## Sidecar (`hub/`)

Python 3.12 + FastAPI + SQLite (WAL). [`server.py`](../hub/server.py) builds the app, applies host/LAN middleware and registers route modules.

| Area | Modules |
| --- | --- |
| Core | `server.py`, `sidecar.py`, `config.py`, `db.py`, `paths.py`, `platform_os.py`, `network.py`, `httpclient.py` |
| Anime metadata | `anilist.py` (public GraphQL), `anilist_sync.py`, `anizip.py`, `anime_ids.py`, `anime_routes.py`, `skip_times.py`, `fillers.py` |
| Cinema | `cinema_routes.py`, `cinema_stream.py`, `cinema_settings.py`, `cinema_extras.py`, `stremio.py`, `tmdb.py`, `standalone_engine.py` |
| Library and playback | `scanner.py`, `media.py`, `mediastream.py`, `hls.py`, `player_routes.py`, `subtitles.py`, `auto_next.py`, `prewarm.py`, `external_player.py` |
| Plugins & Providers | `plugins.py`, `plugin_routes.py`, `providers/` (generic drivers; domains only in `providers/catalog.json`) |
| Downloads | `downloaders/` (`aria2.py`, `aria2_installer.py`, `torrent.py`, `pipeline.py`) |
| Study / AI | `study_routes.py` (vocabulary, SRS sync, TTS), `translate_queue.py`, `tts.py` |
| Remote broker | `remote_routes.py` (`/ws/remote`) |
| Maintenance | `maintenance.py`, `maintenance_routes.py` (backup ZIP, storage, `/api/update/check`, `/api/maintenance/diagnostics`) |
| Offline | `offline.py`, `offline_routes.py` |

User data lives in `data/` when running from source, or `%LocalAppData%\AiyoriHub\data` in installed builds (overridable with `AIYORI_HUB_DATA`). Local files are exposed only as `/api/files/{id}/...` with `id = sha1(path)[:20]`.

## Frontend (`web/`)

Vanilla HTML/CSS/JS, no bundler. `index.html` loads classic scripts; views live in `app.js`, `cinema.js`, `movies.js`, `calendar.js`, `downloads.js` and `web/modules/` (`catalog-views.js`, `plugins-view.js`, `settings-view.js`, `remote-view.js`, `player-subs.js`, `player-study.js`). The player stack is `player.js`, `playerbar.js`, `player-menu.js`, `look.js`, `study.js`.

- **Modes:** Anime and Cinema are isolated by `document.documentElement.dataset.appMode`; Cinema only calls `/api/cinema/*`.
- **i18n:** `i18n.js` + `web/lang/{pt-BR,en,es,ja}.js` with exact key parity.
- **PWA:** `manifest.json` + `sw.js` (versioned shell cache `SW_VERSION`). The phone uses the same SPA at `#/remote` after pairing via `/pair` (`pair.html`, no JS).

## Extension Contract

The companion extension ([lecheyes/aiyori-extension](https://github.com/lecheyes/aiyori-extension)) talks to the Hub over two channels:

- **`/ws/remote`** - JSON broker with two roles:
  - `role=producer`: the extension. Accepted only from loopback with an allowed extension origin.
  - `role=controller`: the phone or desktop `#/remote` view. Loopback, or LAN with `lan_enabled` plus a valid `aiyori_lan` pairing cookie.
  - Messages are size-capped and validated against allowlists (actions, providers, target languages, qualities). The broker relays playback state, subtitles and WebRTC signaling; API keys and tokens are never sent.
- **`POST /api/srs/sync`** - vocabulary/SRS sync. Loopback-only, CORS limited to loopback and extension origins, payload size and item count capped.

## Security Boundaries

| Boundary | Enforcement |
| --- | --- |
| Network | Bind `127.0.0.1:18770`; LAN opt-in with `TrustedHostMiddleware` (never `*`) and `/pair`; admin routes loopback-only. |
| IPC | Tauri capabilities restricted to loopback origins; updater commands re-check origin. |
| Web | CSP `script-src 'self'`, no inline script/style, DOM via `textContent`. |
| Outbound | `check_url` anti-SSRF on every redirect; HTTPS allowlists for tool downloads. |
| Secrets | Local data dir only, masked in `GET /api/config`, excluded from backups by default. |
| Updates | Signed Tauri updater artifacts + `SHA256SUMS.txt`. |

See [SECURITY.md](../SECURITY.md) for the reporting policy and [CONTRIBUTING.md](../CONTRIBUTING.md) for the invariants that protect these boundaries.
