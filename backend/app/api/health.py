from __future__ import annotations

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
    """Which credentials are configured. No credits are spent."""
    s = c.settings
    return {"providers": {"claude": {"configured": bool(s.anthropic_api_key), "research_model": s.claude_research_model, "aux_model": s.claude_aux_model,
                                      "tools": "web_search_20260318 + web_fetch_20260318 (dynamic filtering)", "token_log": s.token_log_path or "data/logs/token_usage.xlsx"},
                          "probe42": {"configured": bool(s.probe42_api_key), "level3_source": s.level3_source}},
            "execution_mode": s.execution_mode}
