@echo off
setlocal

cd /d "%~dp0"

echo ========================================================
echo   Course Planner AI Agent - Windows Setup ^& Launcher
echo ========================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10+ was not found on PATH.
    echo Please install Python from https://www.python.org/downloads/
    echo and check "Add Python to PATH" during installation.
    pause
    exit /b 1
)

if exist ".env" goto :check_venv
if exist ".env.example" (
    copy /y ".env.example" ".env" >nul
    echo [INFO] Created .env from .env.example.
)

:check_venv
if exist ".venv\Scripts\python.exe" goto :start_server

echo [STEP 1/3] Creating Python virtual environment...
python -m venv .venv
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
)

echo [STEP 2/3] Installing dependencies - first run only...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)

:start_server
echo [INFO] Virtual environment ready.
echo [STEP 3/3] Starting Course Planner AI Agent at http://127.0.0.1:8000 ...
echo            Browser will open automatically once the server is ready.
echo            Press Ctrl+C to stop the server.
echo.
set "PYTHONPATH=%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
".venv\Scripts\python.exe" -B cli.py serve %*
if errorlevel 1 (
    echo.
    echo [ERROR] Server exited with an error. See details above.
)
pause
