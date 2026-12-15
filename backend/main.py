"""Run the backend from this folder: uv run main.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # project root, so `backend.app` imports

import uvicorn  # noqa: E402

from backend.app.config import get_settings  # noqa: E402

if __name__ == "__main__":
    s = get_settings()
    uvicorn.run("backend.app.main:app", host=s.backend_host, port=s.backend_port)
