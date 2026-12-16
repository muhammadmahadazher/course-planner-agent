#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "========================================================"
echo "  Course Planner AI Agent - macOS / Linux Launcher"
echo "========================================================"
echo

PYTHON_BIN=""
if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "[ERROR] Python 3.10+ is required. Install it from https://www.python.org/downloads/"
  exit 1
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp ".env.example" ".env"
  echo "[INFO] Created .env from .env.example. Add GEMINI_API_KEY in .env or enter it in the Web UI."
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[STEP 1/3] Creating virtual environment (.venv)..."
  "$PYTHON_BIN" -m venv .venv
  echo "[STEP 2/3] Installing dependencies (first run only)..."
  .venv/bin/python -m pip install --upgrade pip --quiet
  .venv/bin/python -m pip install -r requirements.txt
else
  echo "[INFO] Virtual environment already ready (.venv)."
fi

echo "[STEP 3/3] Starting Course Planner AI Agent at http://127.0.0.1:8000 ..."
echo "           Press Ctrl+C to stop."
echo
export PYTHONPATH="$SCRIPT_DIR"
export PYTHONDONTWRITEBYTECODE=1
exec .venv/bin/python -B cli.py serve "$@"
