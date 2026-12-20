@echo off
setlocal
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" call "%~dp01_Instalar.bat" /nopause

set "NO_PAUSE=0"
set "FORCE_BROWSER=0"
for %%A in (%*) do (
    if /i "%%~A"=="/nopause" set "NO_PAUSE=1"
    if /i "%%~A"=="/navegador" set "FORCE_BROWSER=1"
)

rem Uma instancia antiga (AiyoriHub.exe, "hub.server" ou "hub.tray") segurando a porta faria o .bat reabrir o codigo antigo.
rem Encerra so esses processos; qualquer outro programa na porta e deixado em paz.
set "HUB_PORT=18770"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$p=18770; if (Test-Path 'data\config.json') { try { $c = Get-Content 'data\config.json' -Raw | ConvertFrom-Json; if ($c.port -as [int]) { $p = [int]$c.port } } catch {} }; Write-Output $p"`) do set "HUB_PORT=%%P"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort %HUB_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; foreach ($p in $c) { $w = Get-CimInstance Win32_Process -Filter \"ProcessId=$p\"; if ($w.Name -eq 'AiyoriHub.exe' -or $w.CommandLine -match 'hub\.(server|tray)') { Write-Host \"[Aiyori Hub] Encerrando instancia antiga (PID $p)\"; Stop-Process -Id $p -Force; Start-Sleep -Seconds 1 } else { Write-Host \"[Aiyori Hub] Porta %HUB_PORT% ocupada por outro programa (PID $p)\" } }"

set "APP_BROWSER="
if "%FORCE_BROWSER%"=="0" (
    for %%B in (
        "%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe"
        "%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe"
        "%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe"
        "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
        "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
        "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
        "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
        "%LocalAppData%\Google\Chrome\Application\chrome.exe"
    ) do (
        if not defined APP_BROWSER if exist %%B set "APP_BROWSER=%%~B"
    )
)

echo [Aiyori Hub - Debug] http://127.0.0.1:%HUB_PORT%/  (Ctrl+C para encerrar)
echo [Aiyori Hub - Debug] Modo Celular: ative em Configuracoes ^> Acesso no Celular e reinicie; o Hub passa a escutar no Wi-Fi (porta %HUB_PORT%).
if defined APP_BROWSER (
    echo [Aiyori Hub - Debug] Janela Desktop App: "%APP_BROWSER%" ^(use /navegador para abrir em aba normal^)
    "venv\Scripts\python.exe" -m hub.server --browser-app "%APP_BROWSER%"
) else (
    "venv\Scripts\python.exe" -m hub.server
)
if "%NO_PAUSE%"=="0" pause
endlocal
