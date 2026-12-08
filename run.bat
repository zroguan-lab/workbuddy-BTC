@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -c "import fastapi, uvicorn, httpx" >nul 2>&1
if errorlevel 1 (
  echo Installing Python dependencies...
  python -m pip install -r requirements.txt
  if errorlevel 1 exit /b 1
)
echo Starting BTC workbench at http://127.0.0.1:8766
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8766
