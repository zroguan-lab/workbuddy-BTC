@echo off
chcp 65001 >nul
cd /d "%~dp0"

set FOUND=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8766" ^| findstr "LISTENING"') do set FOUND=%%a

if "%FOUND%"=="" (
  echo [workbench] not running
  exit /b 0
)

taskkill /PID %FOUND% /F
echo [workbench] stopped pid %FOUND%
exit /b 0
