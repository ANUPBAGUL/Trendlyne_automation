<#
.SYNOPSIS
    Launches debug Chrome (port 9222) if not already listening, then runs graph.py.
.USAGE
    .\run_scan.ps1
    .\run_scan.ps1 -DryRun
    .\run_scan.ps1 -ReportOnly
    .\run_scan.ps1 -Goal "Find breakout mid-caps with strong institutional buying"
    .\run_scan.ps1 -RegisterDailyTask -TaskTime "18:45"
#>
param(
    [string]$Goal = "Find high-durability Indian stocks with strong ROE, reasonable PE, and positive momentum",
    [switch]$DryRun,
    [switch]$ReportOnly,
    [switch]$SkipIfUnchanged,
    [switch]$RegisterDailyTask,
    [string]$TaskTime = "18:45"
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ChromeExe  = if ($env:CHROME_EXE) { $env:CHROME_EXE } else { "C:\Program Files\Google\Chrome\Application\chrome.exe" }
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

$LogDir = Join-Path $ProjectDir "exports"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}
$LogFile = Join-Path $LogDir "scan_runs.log"
$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

function Test-CdpReady {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/json/version" -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Send-ScanFailureAlert {
    param(
        [int]$Code,
        [string]$TailText
    )
    $EnvPath = Join-Path $ProjectDir ".env"
    $BotToken = $env:TELEGRAM_BOT_TOKEN
    $ChatId = $env:TELEGRAM_CHAT_ID
    if ((-not $BotToken -or -not $ChatId) -and (Test-Path $EnvPath)) {
        Get-Content $EnvPath | ForEach-Object {
            if ($_ -match '^\s*TELEGRAM_BOT_TOKEN\s*=\s*(.+?)\s*$') { $BotToken = $Matches[1].Trim('"').Trim("'") }
            if ($_ -match '^\s*TELEGRAM_CHAT_ID\s*=\s*(.+?)\s*$') { $ChatId = $Matches[1].Trim('"').Trim("'") }
        }
    }
    if ($BotToken -and $ChatId) {
        try {
            $SafeTail = ($TailText -split "`r?`n" | Select-Object -Last 6) -join "`n"
            $Body = @{
                chat_id = $ChatId
                text = "TrendlyneDailyResearchScan FAILED (exit=$Code) at $Timestamp`n$SafeTail"
                disable_web_page_preview = $true
            } | ConvertTo-Json
            Invoke-RestMethod -Uri "https://api.telegram.org/bot$BotToken/sendMessage" -Method Post -ContentType "application/json" -Body $Body -TimeoutSec 10 | Out-Null
            "[$Timestamp] ALERT: sent Telegram failure notice." | Add-Content -Path $LogFile
        } catch {
            "[$Timestamp] ALERT_ERROR: $($_.Exception.GetType().Name)" | Add-Content -Path $LogFile
        }
    }
}

$ExitCode = 1
$Output = ""
try {
    if (-not (Test-CdpReady)) {
        if (-not (Test-Path $ChromeExe)) {
            throw "Chrome executable not found at $ChromeExe"
        }
        $Msg = "[run_scan] Starting Chrome debug window on port $Port ..."
        Write-Host $Msg
        "[$Timestamp] $Msg" | Add-Content -Path $LogFile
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
        $Msg = "[run_scan] Chrome CDP is ready."
        Write-Host $Msg
        "[$Timestamp] $Msg" | Add-Content -Path $LogFile
    } else {
        $Msg = "[run_scan] Reusing existing Chrome debug session on port $Port."
        Write-Host $Msg
        "[$Timestamp] $Msg" | Add-Content -Path $LogFile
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

    "[$Timestamp] START $PythonExe $($ArgsList -join ' ')" | Add-Content -Path $LogFile
    Write-Host "[run_scan] Running: $PythonExe $($ArgsList -join ' ')"
    $PrevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $Output = & $PythonExe @ArgsList 2>&1 | Out-String
        $ExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PrevEap
    }
    $Output | Add-Content -Path $LogFile
    Write-Host $Output
} catch {
    $Output = "Exception: $($_.Exception.Message)"
    "[$Timestamp] ERROR: $($_.Exception.Message)" | Add-Content -Path $LogFile
    Write-Host "[run_scan] ERROR: $($_.Exception.Message)"
}

if ($ExitCode -ne 0) {
    Send-ScanFailureAlert -Code $ExitCode -TailText $Output
}

"[$Timestamp] DONE (exit=$ExitCode)" | Add-Content -Path $LogFile
exit $ExitCode
