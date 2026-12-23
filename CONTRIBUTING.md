# Contributing to Aiyori Hub

Aiyori Hub is a local-first desktop app: a Tauri v2 shell (`src-tauri/`), a Python/FastAPI + SQLite (WAL) sidecar (`hub/`), and a vanilla HTML/CSS/JS SPA (`web/`). Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before making non-trivial changes.

## Local Setup (Windows)

Prerequisites:

- **Python 3.12**
- **Node.js 20+** (syntax and sanity tests only; there is no `npm` install or bundler)
- **Rust stable** + [Tauri v2 prerequisites](https://v2.tauri.app/start/prerequisites/) (only for `src-tauri/` work)

```powershell
git clone https://github.com/lecheyes/Aiyori-Hub.git
cd Aiyori-Hub

# 1. Python sidecar
python -m venv venv
venv\Scripts\pip install -r requirements.txt pytest
venv\Scripts\python.exe -m hub.server        # serves http://127.0.0.1:18770

# 2. Desktop shell (optional)
.\dev_tauri.bat
```

`1_Instalar.bat` / `2_Iniciar_Hub.bat` automate the same Python setup.

## Project Invariants

PRs that break any of these will not be merged:

- **No `innerHTML` / `eval`.** Build DOM with `h()` / `put()` (`textContent`). No inline `<script>`, `style=` or `on*=` in HTML; the CSP is `script-src 'self'`. Dynamic styles go through `el.style.*` or CSS classes.
- **CSS tokens only.** Colors in `web/*.css` must use the existing theme tokens (`--bg`, `--paper`, `--brand`, `--accent`, ...) defined in `web/styles.css` for the `aiyori` / `dark` / `light` themes. No hardcoded one-off colors.
- **No emojis in the UI.** Use text labels or the existing icon set.
- **i18n parity.** Every key and placeholder must exist in all four locales: `web/lang/pt-BR.js`, `web/lang/en.js`, `web/lang/es.js`, `web/lang/ja.js`. `config.ui_language` (UI) is separate from `translation.*` (subtitles).
- **Bump `SW_VERSION`.** Any change under `web/` requires incrementing `SW_VERSION` in `web/sw.js` so installed PWAs refresh their cache.
- **Mode isolation.** Anime and Cinema modes (`document.documentElement.dataset.appMode`) must not leak requests, state or endpoints into each other; Cinema calls stay under `/api/cinema/*`.
- **Network boundaries.** The Hub binds to `127.0.0.1` by default; LAN is opt-in (`lan_enabled`) with `/pair` cookie pairing. Admin routes stay loopback-only. Tauri IPC is restricted to loopback origins (`src-tauri/capabilities/default.json`). Keep `check_url` (anti-SSRF) on every outbound redirect and HTTPS allowlists on downloads.
- **Generic providers.** Provider domains live only in `hub/providers/catalog.json`; drivers, UI, tests and docs stay generic.
- **No secrets or paths.** API keys and tokens stay in the local data directory, are masked in `GET /api/config`, and never travel over `/ws/remote`. Local file paths are never exposed to the browser (use `/api/files/{id}/...`).
- **Windows subprocesses** use `CREATE_NO_WINDOW` and explicit timeouts, and are cleaned up in the FastAPI `lifespan`.
- **Lean dependencies.** Discuss new Python/Rust dependencies in an issue first. No JS dependencies.

## Running Tests

All suites run offline with mocks and synthetic fixtures.

```powershell
# JavaScript syntax + frontend sanity
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
node --test tests/test_web_sanity.mjs

# Python: focused suites, then the full CI set and the main hub suite
venv\Scripts\python.exe -m pytest tests/test_remote.py tests/test_platform_os.py tests/test_diagnostics.py -q
venv\Scripts\python.exe -m pytest tests/test_remote.py tests/test_local_ai.py tests/test_platform_os.py tests/test_diagnostics.py tests/test_offline.py tests/test_audio.py tests/test_tray.py -q
venv\Scripts\python.exe tests/test_hub.py

# Rust / Tauri shell (the sidecar resource dir must exist for the build script)
New-Item -ItemType Directory -Force -Path src-tauri/resources/sidecar | Out-Null
cd src-tauri
cargo check
cargo test
```

CI (`.github/workflows/ci.yml`) runs the JS and Python suites on `windows-latest` and `ubuntu-latest`, plus a `tauri-rust` job on Windows.

## Pull Request Flow

1. Open or reference an issue for anything beyond a small fix.
2. Keep commits focused and use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`).
3. Add a regression test for every bug fix (`tests/test_hub.py`, the relevant `tests/test_*.py`, `tests/test_web_sanity.mjs` or a Rust `#[test]`).
4. Attach before/after screenshots for any visual change (desktop and, if affected, the 390px mobile layout).
5. Fill in the PR checklist. Never commit `data/`, `*.db`, logs, keys or personal filesystem paths.

Security issues must not be reported through PRs or public issues; see [SECURITY.md](SECURITY.md).
