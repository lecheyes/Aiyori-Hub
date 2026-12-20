@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
if not exist "venv\Scripts\pythonw.exe" call "%~dp01_Instalar.bat" /nopause

set "EXTRA_ARGS="
for %%A in (%*) do (
    if /i "%%~A"=="/navegador" (
        set "EXTRA_ARGS=!EXTRA_ARGS! --browser"
    ) else if /i not "%%~A"=="/nopause" (
        set "EXTRA_ARGS=!EXTRA_ARGS! %%A"
    )
)

start "" /D "%~dp0" "%~dp0venv\Scripts\pythonw.exe" -m hub.tray!EXTRA_ARGS!
endlocal
