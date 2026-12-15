@echo off
title GeM OEM Verification - backend
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment ^(first run only^)...
  python -m venv .venv || goto :fail
  ".venv\Scripts\python" -m pip install -r backend\requirements.txt || goto :fail
)
echo.
echo Starting the backend on http://127.0.0.1:8000  ^(keep this window open; close it to stop^)
echo The OEM verification screen is at http://127.0.0.1:8000/ui
echo.
".venv\Scripts\python" -m backend.app
echo.
echo The backend stopped.
pause
exit /b 0
:fail
echo.
echo Setup failed. Check that Python 3.12 or 3.13 is installed and on PATH.
pause
exit /b 1
