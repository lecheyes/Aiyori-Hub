# Contributing to Aiyori Hub

Thank you for your interest in contributing. Aiyori Hub is a local-first desktop app built with Python/FastAPI, vanilla HTML/CSS/JS, SQLite (WAL), and Tauri v2.

## Local Setup (Windows)

Prerequisites:
- **Python 3.12**
- **Node.js 20+** (for JS syntax and sanity tests; there is no `npm` build step)
- **Rust stable** + [Tauri v2 prerequisites](https://v2.tauri.app/start/prerequisites/) (only needed when working on `src-tauri/`)

```powershell
git clone https://github.com/lecheyes/Aiyori-Hub.git
cd Aiyori-Hub

python -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python.exe -m hub.server --no-browser
```

To run inside the Tauri v2 desktop shell during development, use `.\dev_tauri.bat` (or ensure `src-tauri/resources/sidecar` exists when running `cargo check` / `cargo test`).

## Running Tests

All suites run offline with mocks and synthetic fixtures:

```powershell
# JavaScript syntax & sanity
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }
node --test tests/test_web_sanity.mjs

# Python unit & integration suites
venv\Scripts\python.exe -m pytest tests/test_remote.py tests/test_local_ai.py tests/test_platform_os.py tests/test_diagnostics.py tests/test_offline.py tests/test_audio.py tests/test_tray.py -q
venv\Scripts\python.exe tests/test_hub.py

# Tauri / Rust shell
cd src-tauri
cargo check
cargo test
```

## Coding Conventions

- **Frontend (`web/`):** Plain HTML, CSS, and ES/classic JavaScript with no bundler or `npm` dependencies.
- **Content Security Policy:** Strict `script-src 'self'`. Do not add inline `<script>` tags, `style=` attributes, or `on*=` event handlers in HTML. Build DOM nodes with `h()` / `put()` (`textContent`) rather than interpolating untrusted strings into `innerHTML`. Dynamic styles must go through `el.style.*` or CSS classes.
- **Internationalization (`web/lang/`):** Keep exact key and placeholder parity across all four locales: `pt-BR`, `en`, `es`, and `ja`. Do not conflate `config.ui_language` with subtitle/translation language settings.
- **Security & Privacy:** Keep provider drivers generic (do not hardcode third-party provider domains in drivers, UI, tests, or docs). Preserve `check_url` SSRF guards on redirects. Never expose local filesystem paths in URLs or send API keys/tokens over `/ws/remote`.
- **Windows Subprocesses:** Always pass `CREATE_NO_WINDOW` and explicit timeouts, and ensure clean shutdown inside the FastAPI `lifespan`.
- **Minimal Dependencies:** Avoid adding heavy Python or JS dependencies unless clearly justified and discussed in an issue first.

## Pull Requests & Commits

- Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`).
- Keep pull requests focused on a single concern and include a brief summary of what changed and how you verified it.
- Do not commit local data directories (`data/`), databases (`*.db`), logs, keys (`*.key`), or personal filesystem paths.
- Before opening a PR, run the relevant test suites above and check the PR checklist.
