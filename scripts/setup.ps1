#Requires -Version 5.1

$ErrorActionPreference = "Stop"

if ($env:OS -ne "Windows_NT") {
    throw "Este script e exclusivo do Windows. Use scripts/setup.sh em Linux/macOS."
}

function Refresh-Path {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = (@($machinePath, $userPath) | Where-Object { $_ }) -join ";"
}

function Has-Command([string]$Name) {
    return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Ensure-WingetCommand {
    param(
        [Parameter(Mandatory = $true)] [string]$CommandName,
        [Parameter(Mandatory = $true)] [string]$PackageId,
        [Parameter(Mandatory = $true)] [string]$Description
    )

    Refresh-Path
    if (Has-Command $CommandName) {
        return
    }

    if (-not (Has-Command "winget")) {
        throw "winget nao encontrado. Instale o App Installer da Microsoft antes de continuar."
    }

    Write-Host "Instalando $Description via winget..."
    & winget install `
        --id $PackageId `
        --exact `
        --accept-source-agreements `
        --accept-package-agreements
    $installExit = $LASTEXITCODE

    Refresh-Path
    if (Has-Command $CommandName) {
        return
    }
    if ($installExit -ne 0) {
        throw "Falha ao instalar $Description via winget (exit code $installExit)."
    }
    throw "$CommandName foi instalado, mas nao esta disponivel no PATH. Feche e abra o PowerShell e execute o setup novamente."
}

Ensure-WingetCommand "uv" "astral-sh.uv" "uv"
Ensure-WingetCommand "bun" "Oven-sh.Bun" "Bun"
Ensure-WingetCommand "ffmpeg" "Gyan.FFmpeg.Shared" "FFmpeg"
Ensure-WingetCommand "ffprobe" "Gyan.FFmpeg.Shared" "FFprobe"

Write-Host "Sincronizando dependencias Python..."
& uv sync --group dev
if ($LASTEXITCODE -ne 0) {
    throw "uv sync falhou (exit code $LASTEXITCODE)."
}

$frontend = Join-Path $PSScriptRoot "..\frontend"
Push-Location $frontend
try {
    Write-Host "Instalando dependencias frontend..."
    & bun install
    if ($LASTEXITCODE -ne 0) {
        throw "bun install falhou (exit code $LASTEXITCODE)."
    }

    Write-Host "Gerando frontend..."
    & bun run build
    if ($LASTEXITCODE -ne 0) {
        throw "bun run build falhou (exit code $LASTEXITCODE)."
    }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "Setup concluido. Inicie com: uv run meet"
