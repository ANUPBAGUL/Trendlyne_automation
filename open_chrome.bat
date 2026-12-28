@echo off
title Trendlyne Chrome Debug Profile
set "PROFILE_DIR=%~dp0chrome_profile"
if not defined CHROME_EXE set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"

if not exist "%CHROME_EXE%" (
    echo [ERROR] Chrome not found at "%CHROME_EXE%"
    pause
    exit /b 1
)

if not exist "%PROFILE_DIR%" mkdir "%PROFILE_DIR%"

start "" "%CHROME_EXE%" --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check "https://trendlyne.com/"
echo [OK] Launched Trendlyne Chrome debug window (port 9222).
echo Sign into Trendlyne once in that window, then run sprint1.py or run_scan.ps1.
