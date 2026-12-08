#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python -c "import fastapi, uvicorn, httpx" >/dev/null 2>&1 || python -m pip install -r requirements.txt
echo "Starting BTC workbench at http://127.0.0.1:8766"
exec python -m uvicorn backend.main:app --host 127.0.0.1 --port 8766
