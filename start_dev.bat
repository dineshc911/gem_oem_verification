@echo off
title GeM OEM Verification - frontend
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python environment missing. Run start_ui.bat once first to create it.
  pause
  exit /b 1
)
if not exist "frontend\node_modules" (
  echo Installing frontend packages ^(first run only^)...
  pushd frontend
  call npm install || (popd & pause & exit /b 1)
  popd
)
echo Starting the backend in a new window ^(http://127.0.0.1:8000^)...
start "GeM OEM Verification - backend" cmd /k ".venv\Scripts\python -m backend.app"
echo Starting the frontend on http://localhost:5173  ^(close this window to stop it; close the backend window separately^)
cd frontend
call npm run dev -- --open
