param(
    [switch]$Telegram,
    [switch]$RegisterWeekdayTask
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

if ($RegisterWeekdayTask) {
    $TaskName = "TrendlyneBenchTracker"
    $ScriptPath = Join-Path $RepoRoot "run_bench.ps1"
    $Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -Telegram" -WorkingDirectory $RepoRoot
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 4:00PM
    $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Write-Host "[run_bench] Registered Windows Scheduled Task '$TaskName' (Mon-Fri 16:00)."
    exit 0
}

$LogDir = Join-Path $RepoRoot "exports"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}
$LogFile = Join-Path $LogDir "bench_runs.log"
$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

$ArgsList = @("bench_tracker.py", "--sync", "--check", "--skip-if-unchanged")
if ($Telegram) {
    $ArgsList += "--telegram"
}

"[$Timestamp] START python $($ArgsList -join ' ')" | Add-Content -Path $LogFile
try {
    $Output = & python @ArgsList 2>&1 | Out-String
    $Output | Add-Content -Path $LogFile
    Write-Host $Output
} catch {
    "[$Timestamp] ERROR: $($_.Exception.Message)" | Add-Content -Path $LogFile
    throw
}
"[$Timestamp] DONE (exit=$LASTEXITCODE)" | Add-Content -Path $LogFile
exit $LASTEXITCODE
