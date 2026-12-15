"""Run the backend (with the embedded MCP server): python -m backend.app"""
import uvicorn

from .config import get_settings

if __name__ == "__main__":
    s = get_settings()
    uvicorn.run("backend.app.main:app", host=s.backend_host, port=s.backend_port)
