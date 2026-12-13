# Start everything needed to play: Docker services, the game server, and the web app.
#
#   .\start.ps1            this machine only
#   .\start.ps1 -Lan       also reachable from other devices on your Wi-Fi (playtests)
#
# Stop with Ctrl+C in each window that opens. `docker compose down` stops the databases.

param([switch]$Lan)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

# 1. Postgres + Redis (optional: without Docker the server keeps games in memory).
# Docker writes warnings to stderr (e.g. "No blkio throttle" under WSL), which Windows
# PowerShell 5.1 turns into terminating errors under "Stop"; judge by exit code instead.
$ErrorActionPreference = "Continue"
docker info *> $null
$dockerUp = $LASTEXITCODE -eq 0
if ($dockerUp) {
    Write-Host "Starting Postgres and Redis..." -ForegroundColor Cyan
    Push-Location $root
    docker compose up -d *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "docker compose failed: games will be kept in memory only." -ForegroundColor Yellow
    }
    Pop-Location
} else {
    Write-Host "Docker is not running: games will be kept in memory only." -ForegroundColor Yellow
}
$ErrorActionPreference = "Stop"

# 2. Ollama, for the local suspect model.
try {
    Invoke-RestMethod http://localhost:11434/api/tags -TimeoutSec 2 | Out-Null
} catch {
    Write-Host "Ollama is not reachable on :11434. Start it (ollama serve) before playing." -ForegroundColor Yellow
}

$bindHost = if ($Lan) { "0.0.0.0" } else { "127.0.0.1" }

# 3. Game server, in its own window.
Write-Host "Starting the game server on :8000..." -ForegroundColor Cyan
Start-Process powershell -WorkingDirectory "$root\backend" -ArgumentList @(
    "-NoExit", "-Command", "uv run whodunit serve --host $bindHost --port 8000"
)

# 4. Web app, in its own window (builds first if there is no build yet).
Write-Host "Starting the web app on :3000..." -ForegroundColor Cyan
$web = "if (-not (Test-Path .next\BUILD_ID)) { npm run build }; npx next start -p 3000 -H $bindHost"
Start-Process powershell -WorkingDirectory "$root\frontend" -ArgumentList @("-NoExit", "-Command", $web)

Write-Host ""
Write-Host "Play at  http://localhost:3000" -ForegroundColor Green
if ($Lan) {
    $ips = Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)' -and $_.PrefixOrigin -ne 'WellKnown' } |
        Select-Object -ExpandProperty IPAddress
    foreach ($ip in $ips) { Write-Host "Friends on your Wi-Fi: http://${ip}:3000" -ForegroundColor Green }
    Write-Host "Windows may ask to allow Python and Node through the firewall: allow on Private networks." -ForegroundColor Yellow
}
Write-Host "Ratings from playtests: http://localhost:8000/ratings"
