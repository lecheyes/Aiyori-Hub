@echo off
setlocal
cd /d "%~dp0"

if not exist "src-tauri\resources\sidecar" mkdir "src-tauri\resources\sidecar"

where cargo-tauri >nul 2>nul
if %errorlevel%==0 (
    pushd src-tauri
    cargo tauri dev
    popd
) else (
    cargo run --manifest-path src-tauri\Cargo.toml
)

endlocal
