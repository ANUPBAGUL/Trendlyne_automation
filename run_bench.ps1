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
$ExitCode = 1
$Output = ""
try {
    $Output = & python @ArgsList 2>&1 | Out-String
    $ExitCode = $LASTEXITCODE
    $Output | Add-Content -Path $LogFile
    Write-Host $Output
} catch {
    $Output = "Exception: $($_.Exception.Message)"
    "[$Timestamp] ERROR: $($_.Exception.Message)" | Add-Content -Path $LogFile
}

if ($Telegram -and $ExitCode -ne 0) {
    $EnvPath = Join-Path $RepoRoot ".env"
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
            $Tail = ($Output -split "`r?`n" | Select-Object -Last 6) -join "`n"
            $Body = @{ chat_id = $ChatId; text = "TrendlyneBenchTracker FAILED (exit=$ExitCode) at $Timestamp`n$Tail"; disable_web_page_preview = $true } | ConvertTo-Json
            Invoke-RestMethod -Uri "https://api.telegram.org/bot$BotToken/sendMessage" -Method Post -ContentType "application/json" -Body $Body -TimeoutSec 10 | Out-Null
            "[$Timestamp] ALERT: sent Telegram failure notice." | Add-Content -Path $LogFile
        } catch {
            "[$Timestamp] ALERT_ERROR: $($_.Exception.GetType().Name)" | Add-Content -Path $LogFile
        }
    }
}

"[$Timestamp] DONE (exit=$ExitCode)" | Add-Content -Path $LogFile
exit $ExitCode
