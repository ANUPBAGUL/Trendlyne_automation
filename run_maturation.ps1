<#
.SYNOPSIS
    Runs deterministic outcome maturation (candidate/thesis outcomes + journal review).
.DESCRIPTION
    Zero LLM tokens; never mutates watchlists, portfolio, or config. Saves calibration,
    outcome rows, reports, and data/maturation_status.json. Uses -Online for bounded
    read-only Upstox candle fetches (token loaded from .env by config.py).
.EXAMPLE
    .\run_maturation.ps1 -Offline
    .\run_maturation.ps1 -Online
    .\run_maturation.ps1 -RegisterWeekdayTask
#>
param(
    [switch]$Online,
    [switch]$Offline,
    [switch]$NoJournal,
    [switch]$RegisterWeekdayTask,
    [string]$TaskTime = "16:15",
    [string]$TaskName = "TrendlyneOutcomeMaturation"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$PythonExe = "python"
foreach ($cand in @(
    (Join-Path $ProjectRoot ".venv\Scripts\python.exe"),
    (Join-Path $ProjectRoot "venv\Scripts\python.exe")
)) {
    if (Test-Path $cand) {
        $PythonExe = $cand
        break
    }
}

if ($RegisterWeekdayTask) {
    $ScriptPath = Join-Path $ProjectRoot "run_maturation.ps1"
    $ArgStr = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -Online"
    $Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ArgStr -WorkingDirectory $ProjectRoot
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $TaskTime
    $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Write-Host "[run_maturation] Registered Windows Scheduled Task '$TaskName' (Mon-Fri at $TaskTime)."
    exit 0
}

$LogDir = Join-Path $ProjectRoot "exports"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}
$LogFile = Join-Path $LogDir "maturation_runs.log"
$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

$ArgList = @("run_maturation.py")
if ($Online -and -not $Offline) { $ArgList += "--online" } else { $ArgList += "--offline" }
if ($NoJournal) { $ArgList += "--no-journal" }

"[$Timestamp] START $PythonExe $($ArgList -join ' ')" | Add-Content -Path $LogFile
$ExitCode = 1
$Output = ""
try {
    $Output = & $PythonExe @ArgList 2>&1 | Out-String
    $ExitCode = $LASTEXITCODE
    $Output | Add-Content -Path $LogFile
    Write-Host $Output
} catch {
    $Output = "Exception: $($_.Exception.Message)"
    "[$Timestamp] ERROR: $($_.Exception.Message)" | Add-Content -Path $LogFile
}

"[$Timestamp] DONE (exit=$ExitCode)" | Add-Content -Path $LogFile
exit $ExitCode
