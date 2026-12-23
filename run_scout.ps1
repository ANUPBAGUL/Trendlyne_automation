<#
.SYNOPSIS
    Runs the offline Platform Scout (weekly curiosity, opportunity-gap & cost audit).
.EXAMPLE
    .\run_scout.ps1
    .\run_scout.ps1 -Offline -StageTop 1
#>
param(
    [switch]$Offline,
    [int]$StageTop = 1,
    [switch]$Dynamic,
    [switch]$RegisterWeeklyTask,
    [string]$TaskName = "TrendlynePlatformScout",
    [string]$WeeklyTime = "10:00"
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

if ($RegisterWeeklyTask) {
    $ScriptPath = Join-Path $ProjectRoot "run_scout.ps1"
    $ArgStr = "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -StageTop $StageTop"
    if ($Offline) { $ArgStr += " -Offline" }
    if ($Dynamic) { $ArgStr += " -Dynamic" }
    $Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $ArgStr -WorkingDirectory $ProjectRoot
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $WeeklyTime
    $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Write-Host "Registered weekly scout task '$TaskName' (Sundays at $WeeklyTime)." -ForegroundColor Green
    exit 0
}

$ScoutArgs = @("platform_scout.py", "--stage-top", "$StageTop")
if ($Offline) { $ScoutArgs += "--offline" }
if ($Dynamic) { $ScoutArgs += "--dynamic" }

& $PythonExe @ScoutArgs
exit $LASTEXITCODE
