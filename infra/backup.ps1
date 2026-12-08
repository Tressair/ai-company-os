# Nightly backup of the local PostgreSQL database.
# Writes a compressed pg_dump to <project>\backups\ and keeps the last 14 days.
# Run manually:   powershell -NoProfile -ExecutionPolicy Bypass -File infra\backup.ps1
# Schedule it with Windows Task Scheduler (daily) once Phase 1 is accepted.
param(
    [int]$KeepDays = 14
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { throw ".env not found at $envFile" }

$vars = @{}
Get-Content $envFile | Where-Object { $_ -match '^\s*([A-Z_]+)=(.*)$' } | ForEach-Object {
    $vars[$Matches[1]] = $Matches[2].Trim()
}
$user = if ($vars['POSTGRES_USER']) { $vars['POSTGRES_USER'] } else { 'aico' }
$dbName = if ($vars['POSTGRES_DB']) { $vars['POSTGRES_DB'] } else { 'aico' }

$backupDir = Join-Path $root 'backups'
New-Item -ItemType Directory -Force $backupDir | Out-Null
$stamp = Get-Date -Format 'yyyy-MM-dd_HHmmss'
$target = Join-Path $backupDir "aico_$stamp.dump"
# Copied under a temporary name first and renamed only when complete: the watchdog's off-site sync,
# the health check and the restore test all look for aico_*.dump and must never see a half-written file.
$partial = "$target.partial"

# Leftovers of a run that died half-way are never valid backups.
Get-ChildItem $backupDir -Filter 'aico_*.dump.partial' |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddHours(-1) } |
    Remove-Item -Force

# Custom format (-Fc) is compressed and restorable with pg_restore.
docker exec ai-company-postgres pg_dump -U $user -d $dbName -Fc -f /tmp/backup.dump
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (exit $LASTEXITCODE)" }
try {
    docker cp ai-company-postgres:/tmp/backup.dump $partial
    if ($LASTEXITCODE -ne 0) { throw "docker cp failed (exit $LASTEXITCODE)" }
    $size = (Get-Item $partial).Length
    if ($size -lt 1024) { throw "backup looks too small ($size bytes): $partial" }
    Move-Item -LiteralPath $partial -Destination $target
} catch {
    Remove-Item -LiteralPath $partial -Force -ErrorAction SilentlyContinue
    throw
} finally {
    docker exec ai-company-postgres rm -f /tmp/backup.dump | Out-Null
}

Get-ChildItem $backupDir -Filter 'aico_*.dump' |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepDays) } |
    Remove-Item -Force

Write-Output "Backup written: $target ($size bytes)"
