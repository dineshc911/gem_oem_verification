@echo off
title GeM OEM Verification - frontend
cd /d "%~dp0frontend"
if not exist "node_modules" (
  echo Installing frontend packages ^(first run only^)...
  call npm install || (pause & exit /b 1)
)
echo Frontend on http://localhost:5173 ^(API: see VITE_API_BASE in frontend\.env^)
call npm run dev -- --open
