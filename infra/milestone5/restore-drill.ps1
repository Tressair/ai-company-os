# PostgreSQL restore drill (Milestone 5), Windows version of restore-drill.sh. Never touches the live
# database or the live container (ai-company-postgres). See restore-drill.sh for what it checks.
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\restore-drill.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\restore-drill.ps1 -FromBackup backups\aico_<stamp>.dump
# Exit code: 0 passed, 1 failed, 2 could not run.
param(
    [string]$FromBackup = "",
    [int]$Port = 5544
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$api = Join-Path $root 'services\api'
$name = 'aico-restore-drill'
$image = 'pgvector/pgvector:pg16'
$db = 'aico_drill'
$user = 'drill'
$pass = -join ((1..24) | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) })  # throwaway, not saved
$work = Join-Path ([IO.Path]::GetTempPath()) ("aico-drill-" + [guid]::NewGuid())
New-Item -ItemType Directory -Force $work | Out-Null

docker info *> $null
if ($LASTEXITCODE -ne 0) { Write-Output 'Docker is not running: drill not run'; exit 2 }
docker rm -f $name *> $null

$code = 1
try {
    Write-Output "1/7 start throwaway PostgreSQL ($image) on 127.0.0.1:$Port"
    docker run -d --name $name -e POSTGRES_USER=$user -e POSTGRES_PASSWORD=$pass -e POSTGRES_DB=$db `
        -p "127.0.0.1:${Port}:5432" $image | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'docker run failed' }
    Start-Sleep -Seconds 3
    for ($i = 0; $i -lt 60; $i++) {
        docker exec $name pg_isready -U $user -d $db *> $null
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Seconds 1
    }
    Start-Sleep -Seconds 2
    $url = "postgresql+psycopg://${user}:${pass}@127.0.0.1:${Port}/${db}"
    $env:DATABASE_URL = $url
    Push-Location $api
    try {
        Write-Output '2/7 migrate (alembic upgrade head)'
        uv run alembic upgrade head | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'migration failed' }

        Write-Output '3/7 seed known state'
        uv run python -m app.job_scheduler.drill seed --database-url $url --manifest "$work\manifest.json"
        if ($LASTEXITCODE -ne 0) { $code = $LASTEXITCODE; throw 'seed failed or queue not installed yet' }

        Write-Output '4/7 backup (pg_dump -Fc, as infra\backup.ps1)'
        docker exec $name pg_dump -U $user -d $db -Fc -f /tmp/drill.dump
        if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed' }

        Write-Output '5/7 disaster: drop and recreate the database'
        docker exec $name dropdb -U $user --force $db
        docker exec $name createdb -U $user $db

        Write-Output '6/7 restore (pg_restore, as infra\restore.ps1)'
        docker exec $name pg_restore -U $user -d $db --clean --if-exists /tmp/drill.dump

        Write-Output '7/7 verify'
        uv run python -m app.job_scheduler.drill verify --database-url $url --manifest "$work\manifest.json"
        $code = $LASTEXITCODE

        if ($FromBackup -ne '') {
            Write-Output "extra: restore the real backup $FromBackup into a second throwaway database"
            docker exec $name createdb -U $user aico_drill_backup
            docker cp $FromBackup "${name}:/tmp/real.dump"
            docker exec $name pg_restore -U $user -d aico_drill_backup --no-owner /tmp/real.dump
            docker exec $name psql -U $user -d aico_drill_backup -c "select relname as table, n_live_tup as rows from pg_stat_user_tables order by relname"
        }
    } finally {
        Pop-Location
        Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    }
} catch {
    Write-Output "restore drill stopped: $_"
} finally {
    docker rm -f $name *> $null
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
exit $code
