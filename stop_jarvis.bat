@echo off
title Stop J.A.R.V.I.S. 2.0
echo Stopping J.A.R.V.I.S. 2.0 background processes...

cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
    venv\Scripts\python.exe jarvis_ctl.py stop
) else (
    taskkill /F /FI "WINDOWTITLE eq J.A.R.V.I.S*" >nul 2>&1
)

echo J.A.R.V.I.S. 2.0 has been stopped successfully.
timeout /t 2 >nul
