"""ADK MCP toolsets. One toolset instance per agent (safe under ParallelAgent), each restricted to its allowed tools.
All external research goes through the shared gem-research-mcp server; agents never call providers directly."""
from __future__ import annotations

from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

from ..config import Settings

ALLOWED_TOOLS = {
    # Government and land-border (ownership) agents: open-source web search and web fetch only (plus offline format checks).
    "government": ["validate_gstin", "validate_pan", "validate_cin", "fetch_playbook_sources", "fetch_public_page", "tavily_search", "exa_search"],
    "ownership": ["fetch_playbook_sources", "fetch_public_page", "tavily_search", "exa_search"],
    "digital_presence": ["unified_web_search", "tavily_search", "exa_search", "exa_get_contents", "extract_site_profile", "domain_lookup", "marketplace_presence", "fetch_public_page"],
    "media": ["social_profile_search", "news_search", "extract_site_profile", "tavily_search", "exa_search"],
    "public_intelligence": ["tavily_search", "tavily_extract", "exa_search", "exa_get_contents", "fetch_public_page", "unified_web_search"],
}
_open: list[McpToolset] = []


def make_toolset(s: Settings, agent: str) -> McpToolset:
    ts = McpToolset(connection_params=StreamableHTTPConnectionParams(url=s.mcp_server_url, timeout=float(s.http_timeout_seconds),
                                                                     sse_read_timeout=float(s.agent_timeout_seconds)),
                    tool_filter=ALLOWED_TOOLS[agent])
    _open.append(ts)
    return ts


async def close_all() -> None:
    """Close every MCP session (called on app shutdown and after each run)."""
    while _open:
        ts = _open.pop()
        try:
            await ts.close()
        except Exception:  # noqa: BLE001 - closing must never raise during shutdown
            pass
