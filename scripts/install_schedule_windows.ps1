# Register the IST data-collection tasks in Windows Task Scheduler.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_schedule_windows.ps1
#
# The PC must be set to (UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi.
# Task Scheduler fires on the local clock, and every start time below is IST.
# Run as Administrator so the tasks can wake the PC and run when nobody is logged in.
# See docs/INSTALL.md.

[CmdletBinding()]
param(
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Show-Usage {
    Write-Host @"
Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_schedule_windows.ps1

  Registers the IST data-collection tasks for this checkout.
  Requires Administrator, and the Windows timezone India Standard Time.

  The 1-minute gamma-blast capture is part of CuberaGEX-TimeSeries.
  It is not a separate task.
"@
}

if ($Help) {
    Show-Usage
    exit 0
}

$tz = Get-TimeZone
if ($tz.Id -ne "India Standard Time") {
    throw "Windows timezone is '$($tz.Id)'. Set it to (UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi and run this again. Task Scheduler uses the local clock, and these jobs are IST."
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
           ).IsInRole([Security.Principal.WindowsBuiltinRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "Administrator approval is required to register wake-from-sleep tasks."
    $arg = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    try {
        Start-Process -FilePath "powershell.exe" -ArgumentList $arg -Verb RunAs -Wait
    } catch {
        throw "Administrator approval was not granted. Re-run this script from an elevated PowerShell: $arg"
    }
    return
}

$python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $python = "python"
}
$raw = & $python (Join-Path $Root "scripts\data_schedule.py") --json
if ($LASTEXITCODE -ne 0) {
    throw "Could not read scripts\data_schedule.py (exit $LASTEXITCODE)."
}
$jobs = $raw | ConvertFrom-Json

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERNAME" -LogonType S4U -RunLevel Limited
$registered = @()

foreach ($job in $jobs) {
    $bat = Join-Path $Root $job.launcher_bat
    if (-not (Test-Path $bat)) {
        throw "Missing launcher: $bat"
    }
    $days = @("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
    if ($job.days -eq "daily") {
        $trigger = New-ScheduledTaskTrigger -Daily -At $job.start
    } else {
        $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At $job.start
    }
    if ([int]$job.repeat_minutes -gt 0) {
        $once = New-ScheduledTaskTrigger -Once -At $job.start `
            -RepetitionInterval (New-TimeSpan -Minutes ([int]$job.repeat_minutes)) `
            -RepetitionDuration (New-TimeSpan -Minutes ([int]$job.duration_minutes))
        $trigger.Repetition = $once.Repetition
    }
    $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes ([int]$job.limit_minutes))
    $action = New-ScheduledTaskAction -Execute $bat -WorkingDirectory $Root
    Register-ScheduledTask -TaskName $job.task_name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description $job.comment -Force | Out-Null
    $registered += $job.task_name
    Write-Host "OK: $($job.task_name) at $($job.start) IST ($($job.days))"
}

# Older installers registered a shorter set, and two of those tasks both ran
# the same all-index timeseries launcher. Remove them so the new set is the
# only one firing.
$legacy = @(
    "NiftyGEX-TimeSeries",
    "BankNiftyGEX-TimeSeries",
    "NiftyGEX-GammaBlast",
    "BankNiftyGEX-GammaBlast",
    "GEX-FuturesBuildup",
    "GEX-ParticipantOI",
    "NiftyGEX-OpenLog",
    "NiftyGEX-AfternoonLog",
    "GEX-BigMoneyCollector",
    "GEX-BlastTicks"
)
foreach ($name in $legacy) {
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Removed older task $name (replaced by the CuberaGEX-* set)."
    }
}

$sleep = "238C9FA8-0AAD-41ED-83F4-97BE242C8F20"
$wakeTimers = "BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D"
powercfg /SETACVALUEINDEX SCHEME_CURRENT $sleep $wakeTimers 1 *> $null
powercfg /SETDCVALUEINDEX SCHEME_CURRENT $sleep $wakeTimers 1 *> $null
powercfg /SETACTIVE SCHEME_CURRENT *> $null
if ($LASTEXITCODE -eq 0) {
    Write-Host "Wake timers enabled in the active power plan."
} else {
    Write-Host "Could not enable wake timers. Set Power Options -> Sleep -> Allow wake timers = Enable."
}

Write-Host ""
Write-Host "Registered $($registered.Count) tasks. Timezone: India Standard Time."
Write-Host "List them:  Get-ScheduledTask | Where-Object TaskName -like 'CuberaGEX-*'"
Write-Host "The cockpit itself is not a scheduled task. Start it with run_prod.bat."
