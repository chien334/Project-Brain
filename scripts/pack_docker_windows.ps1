<#
.SYNOPSIS
    Pull, build, export, and ZIP all 5 Project-Brain v3.2.0 production Docker images on Windows.

.EXAMPLE
    .\scripts\pack_docker_windows.ps1
    .\scripts\pack_docker_windows.ps1 -OutputZip "projectbrain-prod-docker.zip"
#>
param(
    [string]$BundleDir = "pb-docker-bundle",
    [string]$OutputZip = "projectbrain-prod-docker.zip"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

if (-not (Test-Path ".env")) {
    Copy-Item ".env.prod.example" ".env"
    Write-Host "[1/5] Created temporary .env from .env.prod.example"
}

Write-Host "[2/5] Pulling external production Docker images..."
docker compose -f docker-compose.prod.yml pull

Write-Host "[3/5] Building projectbrain-app:3.2.0..."
docker compose -f docker-compose.prod.yml build

if (Test-Path $BundleDir) {
    Remove-Item -Recurse -Force $BundleDir
}
New-Item -ItemType Directory -Path $BundleDir | Out-Null

$ImagesTar = Join-Path $BundleDir "projectbrain-images.tar"
Write-Host "[4/5] Exporting all 5 Docker images to $ImagesTar..."
docker save -o $ImagesTar `
    pgvector/pgvector:pg16 `
    ollama/ollama:latest `
    projectbrain-app:3.2.0 `
    nginx:1.27-alpine `
    prodrigestivill/postgres-backup-local:16-alpine

Copy-Item "docker-compose.prod.yml" $BundleDir
Copy-Item ".env.prod.example" $BundleDir
Copy-Item -Recurse "postgres-init" (Join-Path $BundleDir "postgres-init")
Copy-Item -Recurse "nginx" (Join-Path $BundleDir "nginx")

$RestoreScript = @"
# Run inside extracted folder on target server / Windows Docker Desktop
if (-not (Test-Path ".env")) {
    Copy-Item ".env.prod.example" ".env"
    Write-Host "Edit .env (POSTGRES_PASSWORD & PB_SECRET_KEY) before starting!"
}
docker load -i projectbrain-images.tar
docker compose -f docker-compose.prod.yml up -d
"@
Set-Content -Path (Join-Path $BundleDir "restore_and_start.ps1") -Value $RestoreScript -Encoding UTF8

if (Test-Path $OutputZip) {
    Remove-Item -Force $OutputZip
}
Write-Host "[5/5] Compressing bundle to $OutputZip..."
Compress-Archive -Path (Join-Path $BundleDir "*") -DestinationPath $OutputZip -Force
Write-Host "Done! Offline Docker bundle ready: $OutputZip"
