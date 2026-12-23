## Summary

<!-- What changed and why. Link the related issue (e.g. "Closes #123"). -->

## Type of Change

- [ ] Bug fix (`fix`)
- [ ] New feature (`feat`)
- [ ] Refactor / performance (`refactor` / `perf`)
- [ ] Documentation / governance (`docs`)
- [ ] Maintenance / release (`chore`)

## Test Suites

- [ ] JS: `node --check` on `web/**/*.js` and `node --test tests/test_web_sanity.mjs`
- [ ] Python: `pytest tests/test_remote.py tests/test_platform_os.py tests/test_diagnostics.py -q` and `tests/test_hub.py`
- [ ] Rust: `cargo check` and `cargo test` in `src-tauri/` (if Rust or Tauri config changed)
- [ ] Regression test added for bug fixes

## Invariants

- [ ] i18n key and placeholder parity across `pt-BR`, `en`, `es`, `ja` (if UI text changed)
- [ ] No `innerHTML` / `eval`, no inline `<script>`, `style=` or `on*=`; CSP preserved
- [ ] No emojis in the UI; CSS uses existing theme tokens only
- [ ] `SW_VERSION` bumped in `web/sw.js` (if anything under `web/` changed)
- [ ] Anime / Cinema mode isolation and loopback / allowlist boundaries preserved
- [ ] No API keys, tokens, cookies, personal paths or provider domains committed

## Visual Evidence

<!-- Required for UI changes: before/after screenshots (desktop, and 390px mobile if affected). -->
