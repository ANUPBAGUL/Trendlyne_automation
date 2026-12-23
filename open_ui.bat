@echo off
cd /d "%~dp0"
echo Starting Trendlyne Research Desk Story UI at http://127.0.0.1:8765 ...
start "" "http://127.0.0.1:8765"
python ui_server.py --port 8765
pause
