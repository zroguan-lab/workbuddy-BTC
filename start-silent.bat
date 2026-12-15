@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem --- 已在运行就不重复启动，直接打开页面 ---
python -c "import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(('127.0.0.1',8766))==0 else 1)" >nul 2>&1
if not errorlevel 1 (
  echo [workbench] already running: http://127.0.0.1:8766
  start "" http://127.0.0.1:8766
  exit /b 0
)

if not exist logs mkdir logs
echo [workbench] starting in background. log: logs\uvicorn.log
start "" /min pythonw -m uvicorn backend.main:app --host 127.0.0.1 --port 8766 >> "logs\uvicorn.log" 2>&1

rem --- 等端口起来（最多 20 秒） ---
set WAIT=0
:wait
python -c "import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(('127.0.0.1',8766))==0 else 1)" >nul 2>&1
if not errorlevel 1 goto ready
set /a WAIT+=1
if %WAIT% GEQ 20 goto timeout
timeout /t 1 >nul
goto wait

:ready
echo [workbench] ready: http://127.0.0.1:8766
start "" http://127.0.0.1:8766
exit /b 0

:timeout
echo [workbench] failed to start in time, check logs\uvicorn.log
pause
exit /b 1
