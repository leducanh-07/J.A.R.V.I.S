@echo off
title J.A.R.V.I.S. 2.0 - Iron Man AI Assistant
color 0b
echo ===================================================
echo     STARTING J.A.R.V.I.S. 2.0 SYSTEM ONLINE...
echo ===================================================
echo.

cd /d "%~dp0"

:: 1. Kiem tra va khoi dong Ollama neu chua chay
curl -s http://localhost:11434/api/tags >nul 2>&1
if %errorlevel% neq 0 (
    echo [*] Starting Ollama background engine...
    start "" /b ollama serve >nul 2>&1
    timeout /t 3 /nobreak >nul
)

:: 2. Kiem tra moi truong ao venv
if not exist "venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment 'venv' not found!
    pause
    exit /b
)

:: 3. Don sach moi tien trinh chay ngam cu tranh xung dot
venv\Scripts\python.exe jarvis_ctl.py stop >nul 2>&1

:: 4. Khoi chay J.A.R.V.I.S. 3.x (Chat-First Terminal + Telegram, tam tat Voice de test)
::    De bat lai giong noi sau nay, chi can bo co `--no-voice` o dong ben duoi.
echo [*] All systems operational. Launching J.A.R.V.I.S. 3.x (Chat Mode - Voice OFF)...
echo.
venv\Scripts\python.exe main.py --with-cli --no-voice

echo.
echo J.A.R.V.I.S. has been shut down.
pause
