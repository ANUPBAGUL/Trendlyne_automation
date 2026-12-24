@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Trendlyne Research Desk — One-Click Setup ^& Launcher
cd /d "%~dp0"

set "PROFILE_DIR=%~dp0chrome_profile"
set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
set "CDP_PORT=9222"
set "UI_PORT=8765"
set "UI_URL=http://127.0.0.1:%UI_PORT%"
set "TL_URL=https://trendlyne.com/"

echo ==============================================================================
echo   TRENDLYNE RESEARCH DESK — SETUP ^& LAUNCHER (Local-Only, Zero Auto-Trade)
echo ==============================================================================
echo.

REM --- 1. Check Python ---------------------------------------------------------
echo [1/6] Checking Python...
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    echo         Install Python 3.11+ from https://www.python.org/downloads/
    goto :done_err
)
for /f "delims=" %%V in ('python --version 2^>^&1') do echo       Found %%V

REM --- 2. Check / initialize .env ----------------------------------------------
echo [2/6] Checking .env configuration...
if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [WARN] Created .env from .env.example. Fill in GOOGLE_API_KEY and GROQ_API_KEY.
    ) else (
        echo [WARN] .env file not found. Create .env with your API keys before scanning.
    )
) else (
    echo       .env present.
)

REM --- 3. Check Python packages (install only if missing) ----------------------
echo [3/6] Checking required Python packages...
python -c "import playwright, pandas, langgraph, dotenv, requests, fastapi, uvicorn, pydantic" >nul 2>&1
if errorlevel 1 (
    echo [WARN] Missing packages detected. Installing from requirements.txt...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] pip install failed. Check your internet connection or Python env.
        goto :done_err
    )
    python -m pip install fastapi uvicorn >nul 2>&1
    python -m playwright install chromium
) else (
    echo       Core packages OK.
)

REM --- 4. Launch Trendlyne debug Chrome (port 9222) if not already running -----
echo [4/6] Checking Trendlyne debug Chrome (127.0.0.1:%CDP_PORT%)...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%CDP_PORT%/json/version' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; exit 1" >nul 2>&1
if errorlevel 1 (
    if not exist "%CHROME_EXE%" (
        if exist "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe" (
            set "CHROME_EXE=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
        )
    )
    if not exist "%CHROME_EXE%" (
        echo [WARN] Chrome not found at "%CHROME_EXE%".
        echo        Run open_chrome.bat after updating CHROME_EXE.
    ) else (
        if not exist "%PROFILE_DIR%" mkdir "%PROFILE_DIR%"
        start "Trendlyne Debug Chrome" "%CHROME_EXE%" --remote-debugging-port=%CDP_PORT% --remote-debugging-address=127.0.0.1 --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check "%TL_URL%"
        echo       Launched debug Chrome on port %CDP_PORT% ^(%TL_URL%^).
        echo       Sign into Trendlyne manually in that window if prompted.
    )
) else (
    echo       Debug Chrome already online on port %CDP_PORT%.
)

REM --- 5. Check / authenticate Upstox read-only daily token --------------------
echo [5/6] Checking Upstox V3 read-only daily token...
python upstox_auth.py --check
if errorlevel 1 (
    echo.
    set /p "DO_UPSTOX=Upstox token missing/expired. Authenticate / refresh now? [Y/n]: "
    if /i "!DO_UPSTOX!"=="" set "DO_UPSTOX=Y"
    if /i "!DO_UPSTOX!"=="Y" (
        python upstox_auth.py --oauth
    ) else (
        echo       Skipped Upstox refresh. Technicals/Bench checks will wait until refreshed.
    )
)

REM --- 6. Sync Tracking Bench & launch local Research Desk UI ------------------
echo [6/6] Syncing Tracking Bench ^& starting Research Desk UI (%UI_URL%)...
python bench_tracker.py --sync

powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%UI_URL%/api/health' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; exit 1" >nul 2>&1
if errorlevel 1 (
    start "Trendlyne Research Desk UI" cmd /k python ui_server.py --port %UI_PORT%
    echo       Waiting for UI server to come online...
    for /l %%I in (1,1,15) do (
        powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%UI_URL%/api/health' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 800; exit 1" >nul 2>&1
        if not errorlevel 1 goto :ui_ready
    )
    echo [WARN] UI server did not answer yet; check the 'Trendlyne Research Desk UI' window.
) else (
    echo       UI server already running at %UI_URL%.
)

:ui_ready
start "" "%UI_URL%"
echo.
echo === LIVE HEALTH SUMMARY ===
powershell -NoProfile -Command "try { $h = Invoke-RestMethod -Uri '%UI_URL%/api/health' -TimeoutSec 4; Write-Host ('  CDP (Trendlyne): ' + $h.cdp.online); Write-Host ('  Google AI Key  : ' + $h.keys.google_configured); Write-Host ('  Groq LLM Key   : ' + $h.keys.groq_configured); Write-Host ('  Upstox Token   : ' + $h.keys.upstox_configured); Write-Host ('  Telegram Alerts: ' + $h.keys.telegram_configured); } catch { Write-Host '  (Health endpoint not ready yet)' }"
echo.
echo ==============================================================================
echo   READY! Opened %UI_URL%
echo   - Keep the 'Trendlyne Debug Chrome' and 'Research Desk UI' windows open.
echo   - Refresh Upstox anytime : python upstox_auth.py --update-token --open
echo   - Check Bench EOD        : python bench_tracker.py --sync --check
echo   - Event Radar (0 tokens) : python event_radar.py --max-stocks 25
echo   - Stop server            : Close the 'Trendlyne Research Desk UI' window.
echo ==============================================================================
echo.
if /i "%NO_PAUSE%"=="1" exit /b 0
pause
exit /b 0

:done_err
echo.
if /i "%NO_PAUSE%"=="1" exit /b 1
pause
exit /b 1
