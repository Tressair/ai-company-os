# Restore a backup made by backup.ps1 into the local PostgreSQL container.
# WARNING: replaces the current database contents. Make a fresh backup first.
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\restore.ps1 -File backups\aico_<stamp>.dump
param(
    [Parameter(Mandatory = $true)][string]$File
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$vars = @{}
Get-Content (Join-Path $root '.env') | Where-Object { $_ -match '^\s*([A-Z_]+)=(.*)$' } | ForEach-Object {
    $vars[$Matches[1]] = $Matches[2].Trim()
}
$user = if ($vars['POSTGRES_USER']) { $vars['POSTGRES_USER'] } else { 'aico' }
$dbName = if ($vars['POSTGRES_DB']) { $vars['POSTGRES_DB'] } else { 'aico' }
if (-not (Test-Path $File)) { throw "backup file not found: $File" }

docker cp $File ai-company-postgres:/tmp/restore.dump
if ($LASTEXITCODE -ne 0) { throw "docker cp failed" }
# --clean drops existing objects first; triggers on audit_log are restored with the schema.
docker exec ai-company-postgres pg_restore -U $user -d $dbName --clean --if-exists /tmp/restore.dump
$code = $LASTEXITCODE
docker exec ai-company-postgres rm -f /tmp/restore.dump | Out-Null
if ($code -ne 0) { throw "pg_restore failed (exit $code)" }
Write-Output "Restored $File into $dbName"
