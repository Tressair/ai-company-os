# 24-hour reliability test (Milestone 5) on the founder's PC. See docs/RELIABILITY_TEST_24H.md.
# Never touches the live database: it uses a separate `aico_reliability` database in the same PostgreSQL
# container, mock agents only ($0), and the API under test on 127.0.0.1:8030.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Prepare
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Mode dry
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Mode full
#   powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Check reliability\full-<stamp>
#
# -Prepare creates the test database (add -Reset to empty it before a second run).
# While a run is going the PC is kept awake (the setting is released when the script ends; nothing is
# changed in Windows' power options). Stop early with Ctrl+C: everything is shut down cleanly.
# Exit code: 0 passed / finished, 1 failed, 2 could not run, 3 aborted.
param(
    [ValidateSet('full', 'dry')] [string]$Mode = 'full',
    [switch]$Prepare,
    [switch]$Reset,
    [string]$Check = '',
    [string]$DbRestartCmd = 'docker restart ai-company-postgres',
    [switch]$NoDbRestart,
    [int]$Port = 8030
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$api = Join-Path $root 'services\api'

docker info *> $null
if ($LASTEXITCODE -ne 0) { Write-Output 'Docker is not running: start Docker Desktop first'; exit 2 }

Push-Location $api
try {
    if ($Prepare) {
        $uvArgs = @('run', '--locked', 'python', '-m', 'app.reliability', 'prepare')
        if ($Reset) { $uvArgs += '--reset' }
        & uv @uvArgs
        exit $LASTEXITCODE
    }
    if ($Check) {
        & uv run --locked python -m app.reliability check --out (Resolve-Path (Join-Path $root $Check))
        exit $LASTEXITCODE
    }

    # Keep the PC awake for as long as this script runs (ES_CONTINUOUS | ES_SYSTEM_REQUIRED).
    Add-Type -Namespace Aico -Name Power -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern uint SetThreadExecutionState(uint esFlags);
'@
    [Aico.Power]::SetThreadExecutionState([uint32]'0x80000001') | Out-Null

    $stamp = Get-Date -Format 'yyyyMMdd-HHmm'
    $out = Join-Path $root "reliability\$Mode-$stamp"
    $uvArgs = @('run', '--locked', 'python', '-m', 'app.reliability', 'run', '--profile', $Mode,
              '--out', $out, '--port', $Port)
    if (-not $NoDbRestart) { $uvArgs += @('--db-restart-cmd', $DbRestartCmd) }
    Write-Output "Run folder: $out"
    & uv @uvArgs
    $code = $LASTEXITCODE
    [Aico.Power]::SetThreadExecutionState([uint32]'0x80000000') | Out-Null
    if ($code -ne 0) { Write-Output "run ended with code $code (3 = aborted); checking anyway" }
    & uv run --locked python -m app.reliability check --out $out
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
