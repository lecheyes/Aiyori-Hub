# Build de Release do Aiyori Hub v1.0.0 (PyInstaller --onedir + Inno Setup + Defender Scan)
param(
    [string]$PythonExe = ""
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = if ($PythonExe) { $PythonExe } elseif ($env:AIYORI_PYTHON) { $env:AIYORI_PYTHON } else { Join-Path $Root "venv\Scripts\python.exe" }
if (-not (Test-Path $Py)) { throw "Python nao encontrado em $Py" }

# 1. Garantir ffmpeg.exe em bin\ a partir do imageio-ffmpeg (build essentials)
$BinDir = Join-Path $Root "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$FfmpegDst = Join-Path $BinDir "ffmpeg.exe"
if (-not (Test-Path $FfmpegDst)) {
    $FfmpegSrc = (& $Py -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())" | Select-Object -Last 1)
    if ($LASTEXITCODE -ne 0 -or -not $FfmpegSrc -or -not (Test-Path $FfmpegSrc)) { throw "ffmpeg nao encontrado via imageio-ffmpeg" }
    Copy-Item $FfmpegSrc $FfmpegDst -Force
    Write-Host "[build] Copiado ffmpeg essentials para bin\ffmpeg.exe"
}
if (-not (Test-Path (Join-Path $BinDir "aria2c.exe"))) { throw "bin\aria2c.exe ausente: rode 1_Instalar.bat /nopause (ou tools\instalar_aria2.py)" }

# 2. Garantir icones PWA em web\
& $Py -c "from PIL import Image; src = Image.open('web/logo.png').convert('RGBA'); [((lambda b, f, p: (b.paste(f, (p, p), f), b.save(f'web/icon-{sz}.png', 'PNG')))(Image.new('RGBA', (sz, sz), (14, 17, 27, 255)), src.resize((sz - 2*int(sz*0.12), sz - 2*int(sz*0.12)), Image.Resampling.LANCZOS), int(sz*0.12))) for sz in (192, 512)]"
if ($LASTEXITCODE -ne 0) { throw "falha ao gerar icones PWA (Pillow instalado?)" }

# 3. PyInstaller (--onedir, upx=False)
Write-Host "[build] Executando PyInstaller (--onedir)..."
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $Py -m PyInstaller --noconfirm --clean (Join-Path $Root "build\aiyori.spec") 2>&1 | Select-Object -Last 30
$pyiCode = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($pyiCode -ne 0) { throw "PyInstaller falhou com codigo $pyiCode" }

$AppExe = Join-Path $Root "dist\AiyoriHub\AiyoriHub.exe"
if (-not (Test-Path $AppExe)) { throw "Executavel nao gerado em $AppExe" }

# 4. Inno Setup (ISCC.exe) se disponivel
$Iscc = (Get-Command "iscc.exe" -ErrorAction SilentlyContinue).Source
if (-not $Iscc) {
    foreach ($p in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )) { if (Test-Path $p) { $Iscc = $p; break } }
}

$Targets = @($AppExe)
$SetupExe = Join-Path $Root "dist\AiyoriHub-Setup-1.0.0.exe"
if ($Iscc) {
    Write-Host "[build] Compilando instalador Inno Setup: $Iscc"
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Iscc (Join-Path $Root "build\installer.iss") 2>&1 | Select-Object -Last 25
    $isccCode = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($isccCode -ne 0) { throw "ISCC.exe falhou com codigo $isccCode" }
    if (Test-Path $SetupExe) { $Targets += $SetupExe }
} else {
    Write-Warning "[build] ISCC.exe (Inno Setup 6) nao encontrado. Instale com: winget install JRSoftware.InnoSetup"
}

# 5. SHA256SUMS.txt
$SumsPath = Join-Path $Root "dist\SHA256SUMS.txt"
$Sums = foreach ($t in $Targets) {
    $h = Get-FileHash -Path $t -Algorithm SHA256
    "$($h.Hash.ToLowerInvariant())  $(Split-Path -Leaf $t)"
}
$Sums | Set-Content -Path $SumsPath -Encoding ASCII
Write-Host "[build] SHA256SUMS.txt gerado:"
$Sums | ForEach-Object { Write-Host "  $_" }

# 6. Scan local do Windows Defender
$Mp = Join-Path $env:ProgramFiles "Windows Defender\MpCmdRun.exe"
if (Test-Path $Mp) {
    foreach ($t in $Targets) {
        Write-Host "[defender] Escaneando $t ..."
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $Mp -Scan -ScanType 3 -File $t 2>&1 | Select-Object -Last 20
        $mpCode = $LASTEXITCODE
        $ErrorActionPreference = $prevEap
        if ($mpCode -ne 0) { throw "Windows Defender detectou problema ou falhou em $t (codigo $mpCode)" }
    }
    Write-Host "[defender] Scan concluido sem deteccoes."
} else {
    Write-Warning "[defender] MpCmdRun.exe nao encontrado; scan local ignorado."
}
