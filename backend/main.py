"""Convenience launcher for `uv run main.py` in backend/. The one real entry point is `python -m backend.app` (backend/app/__main__.py);
this file only puts the repo root on the import path and runs that module."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the folder that holds backend/, so `backend.app` imports
    runpy.run_module("backend.app", run_name="__main__", alter_sys=True)
