"""gem-research-mcp: unified research MCP server (Tavily, Exa, GLEIF, datasets, safe page fetch, identifier checks,
company-registry slot, RDAP domain records, GDELT news, site/marketplace/social presence).

Run:  python -m mcp_server.server            (Streamable HTTP on MCP_SERVER_HOST:MCP_SERVER_PORT, path /mcp)
      python -m mcp_server.server --stdio    (optional local STDIO transport)
Independent of the FastAPI backend: no backend imports.
"""
from __future__ import annotations

import sys

from fastmcp import FastMCP

from .context import Ctx
from .providers.company_registry_provider import not_configured_response
from .tools import playbook_tools as pb
from .tools import presence_tools as pt
from .tools import unified_search as us
from .tools.government_data_tools import search_dataset
from .tools.registry_tools import identifier_response

TOOL_NAMES = [
    "tavily_search", "tavily_extract", "exa_search", "exa_get_contents", "gleif_search_entity", "gleif_get_entity",
    "gleif_get_parent_relationships", "gleif_get_child_relationships", "unified_web_search", "fetch_public_page",
    "search_government_dataset", "validate_source_url", "get_source_access_status",
    # registry, presence and media tools
    "validate_gstin", "validate_pan", "validate_cin", "company_registry_lookup", "domain_lookup", "extract_site_profile",
    "marketplace_presence", "social_profile_search", "news_search",
    "fetch_playbook_sources",
]


def _dump(resp) -> dict:
    return resp.model_dump(mode="json")


def create_server(ctx: Ctx | None = None) -> FastMCP:
    ctx = ctx or Ctx()
    s = ctx.s
    mcp = FastMCP("gem-research-mcp")

    # ---- Tavily
    @mcp.tool()
    async def tavily_search(query: str, max_results: int = 5, application_id: str | None = None,
                            include_domains: list[str] | None = None) -> dict:
        """General web search / official-site discovery via Tavily (basic depth to conserve credits)."""
        return _dump(await ctx.tavily.search(query, min(max_results, s.max_search_results * 2), application_id, "basic", include_domains))

    @mcp.tool()
    async def tavily_extract(urls: list[str], application_id: str | None = None) -> dict:
        """Extract readable content from public URLs via Tavily. URLs are checked for SSRF safety first."""
        urls = [us.normalize_url(u) for u in urls]
        bad = [u for u in urls if not us.check_public_url(u)[0]]
        if bad:
            return {"provider": "tavily", "status": "ERROR", "error_code": "URL_BLOCKED", "error_message": f"Blocked URL(s): {bad}", "results": []}
        return _dump(await ctx.tavily.extract(urls[:5], application_id))

    # ---- Exa
    @mcp.tool()
    async def exa_search(query: str, max_results: int = 5, application_id: str | None = None,
                         include_domains: list[str] | None = None) -> dict:
        """Semantic search (company research, ownership evidence, relevant news) via Exa."""
        return _dump(await ctx.exa.search(query, min(max_results, s.max_search_results * 2), application_id, include_domains))

    @mcp.tool()
    async def exa_get_contents(urls: list[str], application_id: str | None = None) -> dict:
        """Retrieve page contents for URLs via Exa."""
        urls = [us.normalize_url(u) for u in urls]
        bad = [u for u in urls if not us.check_public_url(u)[0]]
        if bad:
            return {"provider": "exa", "status": "ERROR", "error_code": "URL_BLOCKED", "error_message": f"Blocked URL(s): {bad}", "results": []}
        return _dump(await ctx.exa.get_contents(urls[:5], application_id))

    # ---- GLEIF
    @mcp.tool()
    async def gleif_search_entity(name: str, country: str | None = None, application_id: str | None = None) -> dict:
        """Search GLEIF LEI records by company name (optional ISO country filter). A missing LEI is NOT evidence of invalidity."""
        return _dump(await ctx.gleif.search_entity(name, country, application_id, s.max_search_results))

    @mcp.tool()
    async def gleif_get_entity(lei: str, application_id: str | None = None) -> dict:
        """Get one GLEIF LEI record (legal name, jurisdiction, status)."""
        return _dump(await ctx.gleif.get_entity(lei, application_id))

    @mcp.tool()
    async def gleif_get_parent_relationships(lei: str, application_id: str | None = None) -> dict:
        """Reported direct and ultimate accounting-consolidating parents. NOT complete beneficial ownership."""
        return {"responses": [_dump(r) for r in await ctx.gleif.parents(lei, application_id)],
                "caveat": "GLEIF relationships are reported accounting consolidation links, not beneficial ownership."}

    @mcp.tool()
    async def gleif_get_child_relationships(lei: str, application_id: str | None = None) -> dict:
        """Reported direct children (subsidiaries) of an LEI."""
        return _dump(await ctx.gleif.children(lei, application_id))

    # ---- shared
    @mcp.tool()
    async def unified_web_search(query: str, topic: str = "general", max_results: int = 5, application_id: str | None = None) -> dict:
        """Routed search. topic: general (Tavily->Exa), legal_entity (GLEIF->datasets->Tavily->Exa), product (Tavily->Exa)."""
        return _dump(await us.unified_search(ctx, query, topic, max_results, application_id))

    @mcp.tool()
    async def fetch_public_page(url: str) -> dict:
        """Fetch a public http(s) page (SSRF-protected, size limited) and extract main text. Reports CAPTCHA/login restrictions."""
        return _dump(await us.fetch_public_page(ctx, url))

    @mcp.tool()
    async def fetch_playbook_sources(cin: str, legal_name: str, gstin: str = "", tier: int = 1, fields: list[str] | None = None,
                                     application_id: str | None = None) -> dict:
        """Fetch the FIXED playbook pages (free aggregator/registry pages built from the CIN, name and GSTIN) for tier 1 or 2 and
        return excerpts with real URLs to cite. No web search. Use fields to limit (cin, pan, gstin, directors_and_din, ...)."""
        return _dump(await pb.fetch_playbook(ctx, cin, legal_name, gstin, tier, fields, application_id))

    @mcp.tool()
    async def search_government_dataset(query: str, dataset: str | None = None, max_results: int = 5) -> dict:
        """Search authorised CSV/Excel/JSON datasets downloaded from official sources."""
        return _dump(search_dataset(ctx.datasets_dir, query, dataset, max_results))

    @mcp.tool()
    async def validate_source_url(url: str) -> dict:
        """Check a URL is public/safe and usable as a supporting citation (not a homepage)."""
        return us.validate_source_url(url)

    @mcp.tool()
    async def get_source_access_status(url: str) -> dict:
        """Known access restrictions (CAPTCHA/login) for a portal or site."""
        return us.source_access_status(url)

    # ---- identifiers and company registry
    @mcp.tool()
    async def validate_gstin(gstin: str) -> dict:
        """Offline GSTIN format + checksum check; decodes state and embedded PAN. Does NOT show registration status."""
        return _dump(identifier_response("gstin", gstin))

    @mcp.tool()
    async def validate_pan(pan: str) -> dict:
        """Offline PAN format check and holder type (4th character). Does NOT show the PAN is allotted."""
        return _dump(identifier_response("pan", pan))

    @mcp.tool()
    async def validate_cin(cin: str) -> dict:
        """Offline CIN decode: listed/unlisted, NIC code, state, year, company type, foreign-subsidiary flag (FLC/FTC)."""
        return _dump(identifier_response("cin", cin))

    @mcp.tool()
    async def company_registry_lookup(cin_or_pan: str, detail: str = "base", application_id: str | None = None) -> dict:
        """Licensed company-registry record (Probe42 slot) by CIN, LLPIN or company PAN. detail: base | comprehensive
        (directors, shareholding, charges). Returns NOT_CONFIGURED until PROBE42_API_KEY is set: treat that as an evidence gap."""
        if not ctx.registry.configured():
            return _dump(not_configured_response(cin_or_pan))
        return _dump(await ctx.registry.lookup(cin_or_pan, detail, application_id))

    # ---- business, digital and media presence
    @mcp.tool()
    async def domain_lookup(domain: str) -> dict:
        """RDAP (official WHOIS successor) record for a domain: registration and expiry dates, registrar. Free, no key."""
        return _dump(await ctx.rdap.domain(domain))

    @mcp.tool()
    async def extract_site_profile(url: str) -> dict:
        """Fetch a company website (SSRF-safe) and its contact page; return the facts it states about itself: title,
        copyright name, emails, phones, address lines with a PIN code, social-media links, HTTPS."""
        return _dump(await pt.extract_site_profile(ctx, url))

    @mcp.tool()
    async def marketplace_presence(company_or_brand: str, application_id: str | None = None) -> dict:
        """Search Amazon.in, Flipkart, IndiaMART and TradeIndia for the company/brand (one search); results grouped by platform."""
        return _dump(await pt.marketplace_presence(ctx, company_or_brand, application_id))

    @mcp.tool()
    async def social_profile_search(company_name: str, application_id: str | None = None) -> dict:
        """Public search snippets for LinkedIn/Instagram/YouTube/Facebook/X pages. Pages are not fetched or scraped."""
        return _dump(await pt.social_profile_search(ctx, company_name, application_id))

    @mcp.tool()
    async def news_search(company_name: str, application_id: str | None = None) -> dict:
        """News about the company: GDELT (free, ~3 months) + one Tavily search. Adverse keywords are flagged as a screening aid only."""
        return _dump(await pt.news_search(ctx, company_name, application_id))

    return mcp


def main() -> None:
    ctx = Ctx()
    mcp = create_server(ctx)
    if "--stdio" in sys.argv:
        mcp.run(transport="stdio")
    else:  # Streamable HTTP at http://host:port/mcp
        mcp.run(transport="http", host=ctx.s.mcp_server_host, port=ctx.s.mcp_server_port, path="/mcp")


if __name__ == "__main__":
    main()
