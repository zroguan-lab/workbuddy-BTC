@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem --- 已在运行就直接打开页面，避免端口冲突 ---
python -c "import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(('127.0.0.1',8766))==0 else 1)" >nul 2>&1
if not errorlevel 1 (
  echo [workbench] already running: http://127.0.0.1:8766
  start "" http://127.0.0.1:8766
  exit /b 0
)

python -c "import fastapi, uvicorn, httpx" >nul 2>&1
if errorlevel 1 (
  echo Installing Python dependencies...
  python -m pip install -r requirements.txt
  if errorlevel 1 exit /b 1
)

echo Starting BTC workbench at http://127.0.0.1:8766
echo Closing this window stops the service. Use start-silent.bat to keep it running in background.
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8766
