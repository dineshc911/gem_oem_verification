"""Minimal live provider checks (one call each). Spends ~1 Tavily credit and 1 Exa request. Never prints credentials.

Usage: python scripts/test_providers.py [gleif] [tavily] [exa] [domo]   (default: all)
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

import httpx  # noqa: E402

from backend.app.config import Settings  # noqa: E402
from backend.app.mcp_server.config import McpSettings  # noqa: E402
from backend.app.mcp_server.context import Ctx  # noqa: E402


def brief(r) -> dict:
    return {"status": r.status.value, "access": r.access_status.value if r.access_status else None, "n_results": len(r.results),
            "first_url": r.results[0].url if r.results else None, "error": r.error_code, "message": r.error_message,
            "duration_ms": r.duration_ms, "usage": r.estimated_usage, "cache_hit": r.cache_hit}


async def main(which: set[str]) -> None:
    ctx = Ctx(McpSettings())
    out = {}
    if "gleif" in which:
        out["gleif"] = brief(await ctx.gleif.search_entity("Infosys Limited", "IN", None, 2))
    if "tavily" in which:
        out["tavily"] = brief(await ctx.tavily.search("Infosys Limited official website", 2))
    if "exa" in which:
        out["exa"] = brief(await ctx.exa.search("Infosys Limited company overview", 2))
    if "domo" in which:
        s = Settings()
        url = s.domo_instance.rstrip("/") + "/ai/v1/text/generation"
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(url, json={"input": "Reply with the single word: ready", "model": s.domo_model_id},
                             headers={"X-DOMO-Developer-Token": s.domo_developer_token, "Content-Type": "application/json"})
        body = {}
        try:
            body = r.json()
        except ValueError:
            pass
        out["domo"] = {"http_status": r.status_code, "response_keys": sorted(body.keys()) if isinstance(body, dict) else None,
                       "output_preview": ((body.get("choices") or [{}])[0].get("output") or "")[:80] if isinstance(body, dict) else None,
                       "error_preview": None if r.status_code < 400 else r.text[:200]}
    print(json.dumps(out, indent=2))
    await ctx.aclose()


if __name__ == "__main__":
    asyncio.run(main(set(sys.argv[1:]) or {"gleif", "tavily", "exa", "domo"}))
