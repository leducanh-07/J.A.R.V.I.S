@echo off
echo ============================================================
echo   J.A.R.V.I.S. - Install pgvector v0.8.7 for PostgreSQL 18
echo ============================================================

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Please right-click this file and select "Run as administrator"!
    pause
    exit /b 1
)

set "SRC=%~dp0pgvector_pg18"
set "PGROOT=C:\Program Files\PostgreSQL\18"

if not exist "%PGROOT%\bin\postgres.exe" (
    echo [ERROR] PostgreSQL 18 not found at "%PGROOT%".
    pause
    exit /b 1
)

echo Copying vector.dll to "%PGROOT%\lib\"...
copy /Y "%SRC%\lib\vector.dll" "%PGROOT%\lib\"

echo Copying SQL extension files to "%PGROOT%\share\extension\"...
copy /Y "%SRC%\share\extension\*" "%PGROOT%\share\extension\"

echo Restarting postgresql-x64-18 service...
net stop postgresql-x64-18
net start postgresql-x64-18

echo.
echo [SUCCESS] pgvector for PostgreSQL 18 installed!
echo JARVIS will automatically enable CREATE EXTENSION vector and HNSW indexes on next startup.
pause
