from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends

from ..dependencies import Container, container

router = APIRouter(prefix="/api/v1/health", tags=["health"])


@router.get("")
def health(c: Container = Depends(container)):
    s = c.settings
    return {"status": "ok", "app": s.app_name, "env": s.app_env, "execution_mode": s.execution_mode,
            "human_approval_required": s.human_approval_required, "missing_live_credentials": s.missing_live_credentials()}


@router.get("/providers")
async def providers(c: Container = Depends(container)):
    """MCP reachability (HTTP probe) and which provider credentials are configured. No provider credits are spent."""
    s = c.settings
    mcp = {"url": s.mcp_server_url, "embedded": s.embed_mcp, "reachable": s.embed_mcp}  # embedded: same process as the API
    if not s.embed_mcp:
        try:
            async with httpx.AsyncClient(timeout=3) as cl:
                r = await cl.get(s.mcp_server_url.rsplit("/mcp", 1)[0] + "/")
                mcp["reachable"], mcp["http_status"] = True, r.status_code  # any HTTP answer means the process is up
        except httpx.HTTPError as exc:
            mcp["error"] = type(exc).__name__
    return {"mcp": mcp, "providers": {"tavily": {"configured": bool(s.tavily_api_key)}, "exa": {"configured": bool(s.exa_api_key)},
                                      "gleif": {"configured": True, "note": "public API, no key"},
                                      "llm": {"provider": s.llm_provider, "model": s.llm_model or None,
                                              "configured": bool(s.google_api_key or s.anthropic_api_key or s.domo_developer_token or s.llm_provider == "ollama")}},
            "execution_mode": s.execution_mode}
