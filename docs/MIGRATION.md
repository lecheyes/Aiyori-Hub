# Migration Guide

How to upgrade Aiyori Hub safely between release lines. Full change lists are in [CHANGELOG.md](../CHANGELOG.md).

## Before Any Upgrade: Backup

1. Open **Settings > Data & Backup** and export a backup (`GET /api/backup/export`).
2. Keep the default **without keys** option unless you need to move API keys to another machine. A keyless ZIP contains the database, settings and provider configs with secrets stripped; you re-enter keys after restoring.
3. Store the ZIP outside the app data directory.

Restore through the same screen (`POST /api/backup/restore`). Machine-specific settings are never imported from a backup.

## v2.0.x -> v2.1.x

- **Install manually.** Download the NSIS installer from [Releases](https://github.com/lecheyes/Aiyori-Hub/releases) and run it over the existing installation. This is the last upgrade that requires a manual installer.
- User data in `%LocalAppData%\AiyoriHub\data` is preserved.
- v2.1.0 introduces the in-app one-click updater and the `aria2c` installer in Settings.
- Legacy `.bat` / `venv` hints were removed from the UI; source users run `python -m hub.server` inside a `venv` (or `cd src-tauri && cargo tauri dev`).

## v2.1.x -> v2.2.x

- **One-click update.** Use the in-app updater: it verifies the signed `latest.json`, shuts down the Python sidecar cleanly and launches the NSIS installer.
- If the in-app update fails (browser/LAN session or network error), download the installer manually and verify it against `SHA256SUMS.txt`.
- **Extension compatibility:** update the companion extension to `v2.2.0` ([lecheyes/aiyori-extension](https://github.com/lecheyes/aiyori-extension)). Mobile Remote features such as audio version switching, source track selection, target language switching and Skip Intro depend on it.
- After upgrading, installed PWAs (`#/remote`) refresh automatically because `SW_VERSION` changes; reload the page once if the old UI persists.

## v3.x -> v4.0.0

- The legacy `.bat` launchers and the Python tray app were removed. Run the desktop app, Docker, or `python -m hub.server` from source.
- No data migration is required; `data/` and `config.json` are kept as they are.
- Update the companion extension to `v2.3.0` to use the Remote Control protocol v2.

## v2.2.x -> v3.0.0

### Breaking changes

- Desktop-only endpoints (`/api/system/open-downloads`, `/api/system/open-logs`, and `/api/player/external/launch/*`) return HTTP `400` when `AIYORI_HEADLESS=1` is active (such as in Docker/NAS deployments).
- On Linux, packaged builds now store user data in `$XDG_DATA_HOME/aiyori-hub` (defaulting to `~/.local/share/aiyori-hub`) instead of `AiyoriHub/data`. Set `AIYORI_HUB_DATA` to keep an existing directory.

### Data and config migrations

- **Automatic SQLite migrations:** on startup, `hub.db` automatically creates and upgrades tables for OP/ED skip times and filler markers, AniList sync state, and the unified plugin registry. Existing library items, watch progress, and favorites are preserved.
- **Legacy providers and addons:** existing provider configs under `data/providers/` and Stremio/Cinema addon entries continue to work and are surfaced alongside the new plugin registry without manual re-entry.
- **Optional media tools:** `ffmpeg`/`ffprobe` are resolved from bundled `bin/`, `user_bin_dir`, `PATH`, `/opt/homebrew/bin` (macOS), and `/usr/bin` (Linux). If `ffprobe` is missing, MKV chapter parsing is skipped gracefully while playback and AniSkip keep working.

### Extension compatibility

- Keep the companion browser extension aligned with the current desktop release. Local API endpoints remain backwards-compatible for playback sync and remote control (`#/remote`).

### Upgrade steps

1. Export a keyless backup from **Settings > Data & Backup** (`GET /api/backup/export`).
2. **Windows:** install via the in-app updater or the NSIS installer (`*-setup.exe`) verified with `SHA256SUMS.txt`.
3. **Linux / macOS:** download the `.AppImage`/`.deb` or `.dmg`/`.app.tar.gz` artifact matching your architecture from GitHub Releases.
4. **Docker / NAS (headless):** follow [docs/DOCKER.md](DOCKER.md), mount your backup's `./data` directory at `/data`, mount your library at `/media`, and run `docker compose up -d`.
