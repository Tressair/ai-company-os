<#
.SYNOPSIS
  Registers the AI Company OS processes as Windows scheduled tasks, so they start at log-on, restart when
  they crash, and are repaired by the watchdog every 5 minutes (plan steps C1 and C3).

.DESCRIPTION
  Tasks (all run as the signed-in user, hidden, only on 127.0.0.1):
    AI Company OS - API         uvicorn on 127.0.0.1:8010
    AI Company OS - worker      python -m app.worker_runtime
    AI Company OS - scheduler   python -m app.job_scheduler
    AI Company OS - watchdog    python -m app.watchdog, every 5 minutes
    AI Company OS - dashboard   npm run serve (build, then next start) on 127.0.0.1:3000 (only with -Dashboard)
  Every task runs at priority 4 (normal). Task Scheduler's default, 7, also lowers disk and memory priority:
  on a busy PC the API then took minutes to answer and the watchdog restarted it in a loop.
  Long-running tasks: start at log-on, no time limit, restart every minute after a crash (up to 999 times),
  a second copy is never started. Logs go to logs\<name>.log in the repository (git-ignored).
  The nightly backup task ("AI Company OS - nightly DB backup") is not touched.

  Before the first install, stop the copies running in terminals (Ctrl+C), otherwise the API task finds
  port 8010 taken. Nothing is installed: Task Scheduler is part of Windows.

.EXAMPLE
  .\infra\milestone5\install-tasks.ps1 -WhatIf      # show what would be registered
  .\infra\milestone5\install-tasks.ps1 -Start       # register and start now
  .\infra\milestone5\install-tasks.ps1 -Uninstall   # stop and remove the tasks
#>
[CmdletBinding(SupportsShouldProcess)]
param([switch]$Start, [switch]$Dashboard, [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$prefix = 'AI Company OS - '
$names = @('API', 'worker', 'scheduler', 'watchdog') + $(if ($Dashboard) { @('dashboard') } else { @() })

if ($Uninstall) {
    foreach ($n in @('API', 'worker', 'scheduler', 'watchdog', 'dashboard')) {
        $t = Get-ScheduledTask -TaskName "$prefix$n" -ErrorAction SilentlyContinue
        if ($t -and $PSCmdlet.ShouldProcess("$prefix$n", 'stop and remove')) {
            Stop-ScheduledTask -TaskName "$prefix$n" -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName "$prefix$n" -Confirm:$false
            Write-Host "removed $prefix$n"
        }
    }
    return
}

$runner = Join-Path $PSScriptRoot 'run-service.ps1'
$uv = (Get-Command uv -ErrorAction Stop).Source
$npm = if ($Dashboard) { (Get-Command npm.cmd -ErrorAction Stop).Source } else { 'npm' }
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

foreach ($n in $names) {
    $arg = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`" " +
           "-Name $($n.ToLower()) -Uv `"$uv`" -Npm `"$npm`""
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
    if ($n -eq 'watchdog') {
        $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(10) `
            -RepetitionInterval (New-TimeSpan -Minutes 5)
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
            -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -Priority 4
    } else {
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew `
            -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 4
    }
    if ($PSCmdlet.ShouldProcess("$prefix$n", "register: powershell.exe $arg")) {
        Register-ScheduledTask -TaskName "$prefix$n" -Action $action -Trigger $trigger -Settings $settings `
            -Principal $principal -Description 'AI Company OS (infra/milestone5/install-tasks.ps1)' -Force | Out-Null
        Write-Host "registered $prefix$n"
        if ($Start -and $n -ne 'watchdog') { Start-ScheduledTask -TaskName "$prefix$n"; Write-Host "  started" }
    }
}
Write-Host 'Check: Get-ScheduledTask -TaskName "AI Company OS - *" | Select TaskName, State'
