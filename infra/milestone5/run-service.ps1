<#
.SYNOPSIS
  Runs one AI Company OS process for a Windows scheduled task, with its output in logs\<Name>.log
  (written and rolled over by services\api\app\log_writer.py).
  Started by the tasks that install-tasks.ps1 registers; not meant to be run by hand (but it works).

.PARAMETER Name
  api | worker | scheduler | watchdog | dashboard
#>
param(
    [Parameter(Mandatory)][ValidateSet('api', 'worker', 'scheduler', 'watchdog', 'dashboard')][string]$Name,
    [string]$Uv = 'uv',
    [string]$Npm = 'npm'
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$logs = Join-Path $repo 'logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$log = Join-Path $logs "$Name.log"

$api = Join-Path $repo 'services\api'
switch ($Name) {
    'api'       { $dir = $api; $exe = $Uv; $argv = @('run', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8010') }
    'worker'    { $dir = $api; $exe = $Uv; $argv = @('run', 'python', '-m', 'app.worker_runtime') }
    'scheduler' { $dir = $api; $exe = $Uv; $argv = @('run', 'python', '-m', 'app.job_scheduler') }
    'watchdog'  { $dir = $api; $exe = $Uv; $argv = @('run', 'python', '-m', 'app.watchdog') }
    # Production build, built fresh on every start so a restart after `git pull` serves the new code.
    # The phone app's offline page needs it (the service worker only registers in a production build).
    'dashboard' { $dir = Join-Path $repo 'apps\web'; $exe = $Npm; $argv = @('run', 'serve') }
}
Set-Location $api
# The watchdog ends this whole process tree (taskkill /T) when the process hangs.
$pidFile = Join-Path $logs "$Name.pid"
Set-Content -Path $pidFile -Value $PID -Encoding ascii
# Output goes through app.log_writer, which starts the program with its stdout and stderr on a pipe, owns
# logs\<Name>.log and rolls it over itself past 20 MB (.1 to .3). Not cmd.exe's `>> log`: cmd.exe holds the file
# without write sharing, so the watchdog could never empty a running service's log (2026-12-08). Not
# `& $exe @argv *>> $log` either: in Windows PowerShell 5.1 with ErrorActionPreference 'Stop' the program's
# first stderr line (Python logs to stderr) becomes a terminating error, so nothing reached the log and the
# program was left writing to a pipe nobody read; the API then stopped answering (2026-12-07).
# The log writer exits with the program's own exit code, so a crash still counts as a failed task.
$env:PYTHONUNBUFFERED = '1'        # lines reach the log as they are written
$env:PYTHONIOENCODING = 'utf-8'    # the log stays UTF-8 (only the standard streams; the app is unchanged)
# One argument as Windows programs read their command line (spaces: the project lives in "MY AI Company").
function Format-Arg([string]$s) { if ($s -eq '' -or $s -match '[\s"]') { '"' + ($s -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"' } else { $s } }
$banner = "==== $(Get-Date -Format o) start $Name (runner pid $PID) ===="
$writer = @('run', 'python', '-m', 'app.log_writer', '--log', $log, '--cwd', $dir, '--banner', $banner, '--', $exe) + $argv
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $Uv
$psi.Arguments = ($writer | ForEach-Object { Format-Arg $_ }) -join ' '
$psi.WorkingDirectory = $api
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
try {
    $proc = [System.Diagnostics.Process]::Start($psi)
    $proc.WaitForExit()
    $code = $proc.ExitCode
} finally {
    if ((Get-Content $pidFile -ErrorAction SilentlyContinue) -eq "$PID") { Remove-Item $pidFile -ErrorAction SilentlyContinue }
}
"==== $(Get-Date -Format o) $Name exited with code $code ====" | Out-File -Append -Encoding utf8 $log
exit $code
