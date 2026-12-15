"""The research MCP server mounted inside the backend (EMBED_MCP=true): one process serves /api/* and /mcp."""
import socket
import threading
import time

import uvicorn
from fastmcp import Client

from backend.app.config import ROOT, Settings
from backend.app.main import create_app
from backend.app.mcp_server.server import TOOL_NAMES


def test_embedded_mcp_served_by_backend(tmp_path):
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    s = Settings(_env_file=None, data_dir=tmp_path / "d", config_dir=ROOT / "config", backend_port=port)
    assert s.embed_mcp and s.mcp_server_url == f"http://127.0.0.1:{port}/mcp"  # default points at itself
    server = uvicorn.Server(uvicorn.Config(create_app(s), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        import asyncio
        import json
        import urllib.request

        async def tools():
            async with Client(s.mcp_server_url) as c:
                return {t.name for t in await c.list_tools()}
        served = asyncio.run(tools())
        frontend = {"start_verification", "get_job", "get_source", "cancel_job", "save_decision"}  # frontend_gateway tools
        assert served == set(TOOL_NAMES) | frontend
        health = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health/providers", timeout=10).read())
        assert health["mcp"]["embedded"] is True and health["mcp"]["reachable"] is True
        assert json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=10).read())["status"] == "ok"
    finally:
        server.should_exit = True
        th.join(timeout=10)


def test_embed_can_be_disabled():
    s = Settings(_env_file=None, embed_mcp=False)
    assert s.mcp_server_url == "http://127.0.0.1:8001/mcp"
