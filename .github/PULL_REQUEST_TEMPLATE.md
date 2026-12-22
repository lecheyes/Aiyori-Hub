## Summary

<!-- Briefly describe what changed and why. Link the related issue if applicable. -->

## Type of Change

- [ ] Bug fix (`fix`)
- [ ] New feature (`feat`)
- [ ] Refactor / performance (`refactor` / `perf`)
- [ ] Documentation / governance (`docs`)
- [ ] Maintenance / release (`chore`)

## Checklist

- [ ] `Get-ChildItem web -Recurse -Filter *.js | ForEach-Object { node --check $_.FullName }`
- [ ] `node --test tests/test_web_sanity.mjs`
- [ ] `venv\Scripts\python.exe -m pytest tests/test_remote.py tests/test_local_ai.py tests/test_platform_os.py tests/test_diagnostics.py tests/test_offline.py tests/test_audio.py tests/test_tray.py -q`
- [ ] `venv\Scripts\python.exe tests/test_hub.py`
- [ ] `cargo check` and `cargo test` in `src-tauri/` (if Rust or Tauri config changed)
- [ ] Maintained i18n key and placeholder parity across `pt-BR`, `en`, `es`, and `ja` (if UI text changed)
- [ ] No inline `<script>`, `style=`, or `on*=` attributes added; strict CSP (`script-src 'self'`) preserved
- [ ] No API keys, tokens, cookies, personal filesystem paths, or third-party provider domains committed
