import json

import httpx
from fastmcp import Client

from backend.app.mcp_server.server import TOOL_NAMES


async def call(url, name, args):
    async with Client(url) as c:
        res = await c.call_tool(name, args)
        return res.structured_content or json.loads(res.content[0].text)


async def test_initialize_and_tool_discovery(mcp_env):
    async with Client(mcp_env["url"]) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == set(TOOL_NAMES) and len(names) == 23


async def test_tavily_tool_normalised_response_and_cache(mcp_env):
    a = await call(mcp_env["url"], "tavily_search", {"query": "Sunrise Electronics", "application_id": "app1"})
    assert a["provider"] == "tavily" and a["status"] == "SUCCESS" and a["cache_hit"] is False
    r = a["results"][0]
    assert r["url"] == "https://example.org/mca/sunrise" and r["retrieved_at"] and r["published_date"] is None  # explicit null, nothing invented
    assert a["estimated_usage"] == {"unit": "tavily_credits", "amount": 1}
    b = await call(mcp_env["url"], "tavily_search", {"query": "sunrise electronics", "application_id": "app1"})
    assert b["cache_hit"] is True and mcp_env["calls"].count("api.tavily.com/search") == 1


async def test_exa_and_gleif_tools(mcp_env):
    e = await call(mcp_env["url"], "exa_search", {"query": "Sunrise ownership"})
    assert e["provider"] == "exa" and e["results"][0]["url"] == "https://example.org/exa/1"
    g = await call(mcp_env["url"], "gleif_search_entity", {"name": "Sunrise Electronics", "country": "IN"})
    assert g["results"][0]["extra"]["lei"] == "5493001KJTIIGC8Y1R12"
    p = await call(mcp_env["url"], "gleif_get_parent_relationships", {"lei": "5493001KJTIIGC8Y1R12"})
    assert all(x["status"] == "NO_RESULTS" for x in p["responses"]) and "not beneficial ownership" in p["caveat"]


async def test_fallback_only_when_needed(mcp_env):
    r = await call(mcp_env["url"], "unified_web_search", {"query": "Sunrise Electronics", "topic": "general"})
    assert r["provider"] == "tavily" and r["fallback_chain"] == ["tavily:SUCCESS"]
    assert not any("exa" in c for c in mcp_env["calls"])  # Exa not invoked when Tavily suffices


async def test_fallback_on_provider_error_and_evidence_gap(mcp_env):
    ctx = mcp_env["ctx"]
    ctx.s.tavily_api_key = ""  # tavily unavailable -> route continues to exa
    r = await call(mcp_env["url"], "unified_web_search", {"query": "Brand X manufacturer", "topic": "product"})
    assert r["provider"] == "exa" and r["fallback_chain"][0].startswith("tavily:SKIPPED")
    ctx.s.exa_api_key = ""
    gap = await call(mcp_env["url"], "unified_web_search", {"query": "Other query zzz", "topic": "general"})
    assert gap["evidence_gap"] is True and gap["results"] == []  # explicit gap, no fabricated results


async def test_legal_entity_route_prefers_gleif(mcp_env):
    r = await call(mcp_env["url"], "unified_web_search", {"query": "Sunrise Electronics", "topic": "legal_entity"})
    assert r["provider"] == "gleif" and r["fallback_chain"] == ["gleif:SUCCESS"]


async def test_budget_exhaustion_graceful(mcp_env):
    mcp_env["ctx"].usage.budgets["tavily"] = 1
    await call(mcp_env["url"], "tavily_search", {"query": "first query"})
    r = await call(mcp_env["url"], "tavily_search", {"query": "second query"})
    assert r["status"] == "ERROR" and r["error_code"] == "BUDGET_EXHAUSTED" and r["access_status"] == "RATE_LIMITED"
    per_app = await call(mcp_env["url"], "exa_search", {"query": "q1", "application_id": "A"})
    assert per_app["status"] == "SUCCESS"


async def test_provider_timeout_and_http_errors_classified(tmp_path):
    from backend.app.mcp_server.config import McpSettings
    from backend.app.mcp_server.context import Ctx

    def handler(req):
        if "tavily" in req.url.host:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(429)
    s = McpSettings(_env_file=None, tavily_api_key="tvly-x", exa_api_key="exa-x", data_dir=tmp_path, max_retries=1)
    ctx = Ctx(s, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    t = await ctx.tavily.search("anything here")
    assert t.status.value == "ERROR" and t.access_status.value == "TIMEOUT"
    e = await ctx.exa.search("anything here")
    assert e.access_status.value == "RATE_LIMITED"
    assert ctx.tavily.retries >= 1


async def test_safe_fetch_blocks_ssrf_and_classifies_restricted(mcp_env):
    for bad in ("http://127.0.0.1:8001/mcp", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        r = await call(mcp_env["url"], "fetch_public_page", {"url": bad})
        assert r["error_code"] == "URL_BLOCKED" and r["results"] == []
    li = await call(mcp_env["url"], "fetch_public_page", {"url": "https://www.linkedin.com/company/x"})
    assert li["access_status"] == "LOGIN_REQUIRED"
    s = await call(mcp_env["url"], "get_source_access_status", {"url": "https://services.gst.gov.in/services/searchtp"})
    assert s["expected_access_status"] == "CAPTCHA_REQUIRED" and s["verified_by_live_probe"] is False
    v = await call(mcp_env["url"], "validate_source_url", {"url": "https://example.org/"})
    assert v["is_homepage"] and not v["usable_as_supporting_citation"]


async def test_government_dataset_search(mcp_env):
    d = mcp_env["ctx"].datasets_dir
    (d / "bis.csv").write_text("licence,company\nR-1,Sunrise Electronics\nR-2,Other Co\n", encoding="utf-8")
    (d / "bis.meta.json").write_text(json.dumps({"source_name": "BIS licences (downloaded)", "source_url": "https://example.gov/bis/export.csv"}), encoding="utf-8")
    r = await call(mcp_env["url"], "search_government_dataset", {"query": "sunrise"})
    assert r["results"][0]["url"] == "https://example.gov/bis/export.csv" and "R-1" in r["results"][0]["text"]
    none = await call(mcp_env["url"], "search_government_dataset", {"query": "nonexistent"})
    assert none["evidence_gap"] is True


async def test_no_credentials_in_cache(mcp_env):
    await call(mcp_env["url"], "tavily_search", {"query": "cache check"})
    blob = "".join(p.read_text(encoding="utf-8") for p in mcp_env["ctx"].cache.dir.glob("*.json"))
    assert "tvly-test" not in blob and "exa-test" not in blob
