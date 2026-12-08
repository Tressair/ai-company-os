<#
.SYNOPSIS
  Runs one AI Company OS process for a Windows scheduled task, with its output in logs\<Name>.log.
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
# Keep each log under ~10 MB: roll the old one over once.
if ((Test-Path $log) -and (Get-Item $log).Length -gt 10MB) { Move-Item -Force $log "$log.1" }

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
Set-Location $dir
# The watchdog ends this whole process tree (taskkill /T) when the process hangs.
$pidFile = Join-Path $logs "$Name.pid"
Set-Content -Path $pidFile -Value $PID -Encoding ascii
"==== $(Get-Date -Format o) start $Name (runner pid $PID) ====" | Out-File -Append -Encoding utf8 $log
# Output goes straight to the log file through cmd.exe's own redirection. Not `& $exe @argv *>> $log`:
# in Windows PowerShell 5.1 with ErrorActionPreference 'Stop' the program's first stderr line (Python
# logs to stderr) becomes a terminating error, so nothing reached the log and the program was left
# writing to a pipe nobody read; the API then stopped answering (2026-12-07).
$env:PYTHONUNBUFFERED = '1'        # lines reach the log as they are written
$env:PYTHONIOENCODING = 'utf-8'    # the log stays UTF-8 (only the standard streams; the app is unchanged)
function Format-CmdArg([string]$s) { if ($s -match '[\s&|<>^"]') { '"' + ($s -replace '"', '""') + '"' } else { $s } }
$line = ((@($exe) + $argv) | ForEach-Object { Format-CmdArg $_ }) -join ' '
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
$psi.Arguments = '/d /s /c "' + $line + ' >> "' + $log + '" 2>&1"'
$psi.WorkingDirectory = $dir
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
