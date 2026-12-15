"""New research tools on the real MCP server (mocked providers): identifiers, registry slot, RDAP, news."""
import json

from fastmcp import Client


async def call(url, name, args):
    async with Client(url) as c:
        res = await c.call_tool(name, args)
        return res.structured_content or json.loads(res.content[0].text)


async def test_identifier_tools_are_offline(mcp_env):
    g = await call(mcp_env["url"], "validate_gstin", {"gstin": "27AAPFU0939F1ZV"})
    x = g["results"][0]["extra"]
    assert g["status"] == "SUCCESS" and x["well_formed"] and x["state"] == "Maharashtra" and x["pan"] == "AAPFU0939F"
    bad = (await call(mcp_env["url"], "validate_gstin", {"gstin": "27AAPFU0939F1ZW"}))["results"][0]["extra"]
    assert bad["format_valid"] and not bad["checksum_valid"] and not bad["well_formed"]
    c = (await call(mcp_env["url"], "validate_cin", {"cin": "U72200KA2019FTC123456"}))["results"][0]["extra"]
    assert c["foreign_subsidiary"] and c["state"] == "Karnataka" and c["year_of_incorporation"] == 2019
    assert mcp_env["calls"] == []  # no network


async def test_registry_slot_not_configured_then_configured(mcp_env):
    r = await call(mcp_env["url"], "company_registry_lookup", {"cin_or_pan": "U32109TN2015PTC098765"})
    assert r["status"] == "SKIPPED" and r["error_code"] == "NOT_CONFIGURED" and r["evidence_gap"] and mcp_env["calls"] == []
    s = mcp_env["ctx"].s
    s.probe42_api_key, s.probe42_base_url = "p42-test", "https://probe42.test/probe_pro"
    r = await call(mcp_env["url"], "company_registry_lookup", {"cin_or_pan": "U32109TN2015PTC098765", "detail": "comprehensive"})
    assert r["status"] == "SUCCESS" and "probe42.test/probe_pro/companies/U32109TN2015PTC098765/comprehensive-details" in mcp_env["calls"]
    res = r["results"][0]
    assert res["source_type"] == "registry_aggregator" and "RAMESH IYER" in res["text"] and "p42-test" not in json.dumps(r)  # key never returned


async def test_domain_lookup_rdap(mcp_env):
    r = await call(mcp_env["url"], "domain_lookup", {"domain": "https://www.suntech.example/about"})
    x = r["results"][0]["extra"]
    assert x["domain"] == "suntech.example" and x["registered_on"].startswith("2014-08-12") and x["registrar"] == "Example Registrar"
    assert r["results"][0]["url"] == "https://rdap.example/domain/suntech.example"


async def test_news_search_merges_and_flags_adverse_terms(mcp_env):
    r = await call(mcp_env["url"], "news_search", {"company_name": "Sunrise Electronics"})
    assert r["status"] == "SUCCESS" and r["fallback_chain"][0] == "gdelt:SUCCESS"
    summary, items = r["results"][0], r["results"][1:]
    assert summary["extra"]["articles_with_adverse_terms"] == 1
    flagged = [i for i in items if i["extra"]["adverse_terms"]]
    assert flagged and {"arrest", "fraud", "probe"} <= set(flagged[0]["extra"]["adverse_terms"])
    assert {i["url"] for i in items} >= {"https://news.example/a1", "https://example.org/mca/sunrise"}
