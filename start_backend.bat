@echo off
title GeM OEM Verification - backend
cd /d "%~dp0backend"
echo Backend on http://127.0.0.1:8000
uv run main.py
