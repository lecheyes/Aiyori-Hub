@echo off
setlocal
cd /d "%~dp0"
echo [Aiyori Hub] Criando ambiente virtual (Python 3.12)...
if not exist "venv\Scripts\python.exe" (
    py -3.12 -m venv venv || (echo ERRO: Python 3.12 nao encontrado. Instale em python.org & goto :fim)
)
"venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
"venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (echo ERRO ao instalar dependencias & goto :fim)
set "NOPAUSE="
set "SEMARIA2="
for %%A in (%*) do (
    if /i "%%~A"=="/nopause" set "NOPAUSE=1"
    if /i "%%~A"=="/sem-aria2" set "SEMARIA2=1"
)
rem aria2c (motor da aba Downloads): instalado por padrao em bin\; "/sem-aria2" pula. Sem internet so avisa.
if defined SEMARIA2 (
    echo [Aiyori Hub] aria2c ignorado ^(/sem-aria2^). Os downloads ficam indisponiveis ate instalar.
) else (
    echo [Aiyori Hub] Instalando o aria2c para os downloads...
    "venv\Scripts\python.exe" tools\instalar_aria2.py || echo AVISO: aria2c nao instalado agora. O Hub funciona; rode 1_Instalar.bat de novo quando tiver internet.
)
echo [Aiyori Hub] Pronto. Rode 2_Iniciar_Hub.bat
:fim
if /i not "%~1"=="/nopause" if not defined NOPAUSE pause
endlocal
