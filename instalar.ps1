# AutoClip - instalador para Windows / Windows installer
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Update-SessionPath {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Install-Tool($Command, $WingetId, $Name) {
    if (Get-Command $Command -ErrorAction SilentlyContinue) { Write-Host "  OK  $Name"; return }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "Falta $Name e o winget nao esta disponivel. Instale $Name manualmente. / $Name is missing and winget is not available."
    }
    Write-Host "  Instalando / Installing: $Name ..."
    winget install --id $WingetId --exact --source winget --accept-package-agreements --accept-source-agreements
    Update-SessionPath
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) {
        throw "$Name instalado, mas ainda nao encontrado. Feche esta janela e rode o instalador de novo. / Close this window and run the installer again."
    }
}

function Find-Python {
    foreach ($cmd in @(@('py', '-3'), @('python'), @('python3'))) {
        $exe = $cmd[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $extra = @($cmd | Select-Object -Skip 1)
        try { & $exe @extra -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null } catch { continue }
        if ($LASTEXITCODE -eq 0) { return ,$cmd }
    }
    return $null
}

Write-Host ''
Write-Host 'AutoClip - instalacao / setup'
Write-Host ''

$python = Find-Python
if (-not $python) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw 'Instale o Python 3.10+ em https://www.python.org/downloads/ e rode de novo. / Install Python 3.10+ and run again.'
    }
    Write-Host '  Instalando / Installing: Python 3.12 ...'
    winget install --id Python.Python.3.12 --exact --source winget --accept-package-agreements --accept-source-agreements
    Update-SessionPath
    $python = Find-Python
    if (-not $python) { throw 'Python instalado. Feche esta janela e rode o instalador de novo. / Close this window and run the installer again.' }
}
Write-Host '  OK  Python'
Install-Tool 'ffmpeg' 'Gyan.FFmpeg' 'FFmpeg'
Install-Tool 'deno' 'DenoLand.Deno' 'Deno'

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Host '  Criando o ambiente / Creating the environment (.venv) ...'
    $exe = $python[0]
    $extra = @($python | Select-Object -Skip 1)
    & $exe @extra -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Nao consegui criar o ambiente. / Could not create the environment.' }
}
Write-Host '  Instalando bibliotecas / Installing libraries ...'
& '.venv\Scripts\python.exe' -m pip install --quiet --disable-pip-version-check --upgrade -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'A instalacao das bibliotecas falhou. Confira a internet. / Library installation failed.' }

& '.venv\Scripts\python.exe' configurar.py
Write-Host ''
Write-Host 'Para usar / To use it:'
Write-Host '  .\autoclip.bat demo'
Write-Host '  .\autoclip.bat "https://www.youtube.com/watch?v=..."'
