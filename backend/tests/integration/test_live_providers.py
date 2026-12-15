"""LIVE provider tests: spend real credits, so they are deselected by default. Run: pytest -m live tests/integration/test_live_providers.py"""
import pytest

from backend.app.mcp_server.config import McpSettings
from backend.app.mcp_server.context import Ctx

pytestmark = pytest.mark.live


async def test_live_gleif():
    r = await Ctx(McpSettings()).gleif.search_entity("Infosys Limited", "IN", None, 1)
    assert r.results and r.results[0].url.startswith("https://api.gleif.org/")


async def test_live_tavily_and_exa():
    ctx = Ctx(McpSettings())
    if not ctx.s.tavily_api_key or not ctx.s.exa_api_key:
        pytest.skip("provider keys not configured")
    assert (await ctx.tavily.search("Infosys Limited official website", 1)).results
    assert (await ctx.exa.search("Infosys Limited overview", 1)).results
