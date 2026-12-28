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

$LogDir = Join-Path $ProjectRoot "exports"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}
$LogFile = Join-Path $LogDir "scout_runs.log"
$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

$ScoutArgs = @("platform_scout.py", "--stage-top", "$StageTop")
if ($Offline) { $ScoutArgs += "--offline" }
if ($Dynamic) { $ScoutArgs += "--dynamic" }

"[$Timestamp] START $PythonExe $($ScoutArgs -join ' ')" | Add-Content -Path $LogFile
$ExitCode = 1
try {
    $Output = & $PythonExe @ScoutArgs 2>&1 | Out-String
    $ExitCode = $LASTEXITCODE
    $Output | Add-Content -Path $LogFile
    Write-Host $Output
} catch {
    "[$Timestamp] ERROR: $($_.Exception.Message)" | Add-Content -Path $LogFile
}

if ($ExitCode -ne 0) {
    $EnvPath = Join-Path $ProjectRoot ".env"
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
            $Body = @{ chat_id = $ChatId; text = "TrendlynePlatformScout FAILED (exit=$ExitCode) at $Timestamp. Check exports/scout_runs.log."; disable_web_page_preview = $true } | ConvertTo-Json
            Invoke-RestMethod -Uri "https://api.telegram.org/bot$BotToken/sendMessage" -Method Post -ContentType "application/json" -Body $Body -TimeoutSec 10 | Out-Null
            "[$Timestamp] ALERT: sent Telegram failure notice." | Add-Content -Path $LogFile
        } catch {
            "[$Timestamp] ALERT_ERROR: $($_.Exception.GetType().Name)" | Add-Content -Path $LogFile
        }
    }
}

"[$Timestamp] DONE (exit=$ExitCode)" | Add-Content -Path $LogFile
exit $ExitCode
