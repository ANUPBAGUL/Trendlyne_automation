<#
.SYNOPSIS
    Launches debug Chrome (port 9222) if not already listening, then runs graph.py.
.USAGE
    .\run_scan.ps1
    .\run_scan.ps1 -DryRun
    .\run_scan.ps1 -ReportOnly
    .\run_scan.ps1 -Goal "Find breakout mid-caps with strong institutional buying"
    .\run_scan.ps1 -RegisterDailyTask -TaskTime "16:00"
#>
param(
    [string]$Goal = "Find high-durability Indian stocks with strong ROE, reasonable PE, and positive momentum",
    [switch]$DryRun,
    [switch]$ReportOnly,
    [switch]$SkipIfUnchanged,
    [switch]$RegisterDailyTask,
    [string]$TaskTime = "16:00"
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ChromeExe  = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$ProfileDir = Join-Path $ProjectDir "chrome_profile"
$Port       = 9222

if ($RegisterDailyTask) {
    $ScriptPath = $MyInvocation.MyCommand.Path
    $TaskName = "TrendlyneDailyResearchScan"
    $Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -DryRun -ReportOnly -SkipIfUnchanged"
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $TaskTime
    $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Write-Host "[OK] Registered Windows Task '$TaskName' (Mon-Fri at $TaskTime, DryRun + ReportOnly mode)."
    Write-Host "Task saves reports without blocking on y/n input; approve watchlist adds via --thread-id <ID> --resume."
    exit 0
}

function Test-CdpReady {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/json/version" -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

if (-not (Test-CdpReady)) {
    if (-not (Test-Path $ChromeExe)) {
        throw "Chrome executable not found at $ChromeExe"
    }
    Write-Host "[run_scan] Starting Chrome debug window on port $Port ..."
    Start-Process -FilePath $ChromeExe -ArgumentList @(
        "--remote-debugging-port=$Port",
        "--remote-debugging-address=127.0.0.1",
        "--user-data-dir=`"$ProfileDir`"",
        "--no-first-run",
        "--no-default-browser-check"
    )
    $ready = $false
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Test-CdpReady) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        throw "Chrome CDP endpoint http://127.0.0.1:$Port did not become ready in 15s."
    }
    Write-Host "[run_scan] Chrome CDP is ready."
} else {
    Write-Host "[run_scan] Reusing existing Chrome debug session on port $Port."
}

Set-Location $ProjectDir
$PythonExe = "python"
foreach ($cand in @(".venv\Scripts\python.exe", "venv\Scripts\python.exe")) {
    $fullCand = Join-Path $ProjectDir $cand
    if (Test-Path $fullCand) {
        $PythonExe = $fullCand
        break
    }
}

$ArgsList = @("graph.py", "--goal", $Goal)
if ($DryRun) {
    $ArgsList += "--dry-run"
}
if ($ReportOnly) {
    $ArgsList += "--report-only"
}
if ($SkipIfUnchanged) {
    $ArgsList += "--skip-if-unchanged"
}

Write-Host "[run_scan] Running: $PythonExe $($ArgsList -join ' ')"
& $PythonExe @ArgsList
exit $LASTEXITCODE
