import asyncio

from backend.app.mcp_server.config import McpSettings
from backend.app.mcp_server.context import Ctx
from backend.app.mcp_server.schemas.search_response import Access, ExecStatus
from backend.app.mcp_server.tools import playbook_tools as pb
from backend.app.mcp_server.tools import unified_search as us

CIN, NAME = "U31909KA1999PTC025698", "ACER INDIA PRIVATE LIMITED"


def test_slug_and_urls_built_from_templates():
    book = pb.load_playbook()
    assert pb.slug("DIXON TECHNOLOGIES (INDIA) LIMITED") == "dixon-technologies-india-limited"
    urls = {s: u for s, u, _ in pb.build_urls(book, CIN, NAME, tier=1)}
    assert urls["zaubacorp"] == f"https://www.zaubacorp.com/ACER-INDIA-PRIVATE-LIMITED-{CIN}"
    assert urls["tofler"] == f"https://www.tofler.in/acer-india-private-limited/company/{CIN}"


def test_gst_pages_need_a_gstin_and_unusable_sources_are_never_requested():
    book = pb.load_playbook()
    without = {s for s, _, _ in pb.build_urls(book, CIN, NAME, tier=1)}
    with_gst = {s for s, _, _ in pb.build_urls(book, CIN, NAME, "29AACCA1237A1ZB", tier=1)}
    assert "knowyourgst" not in without and "knowyourgst" in with_gst  # no GSTIN, no guessed URL
    everything = {s for t in (1, 2) for s, _, _ in pb.build_urls(book, CIN, NAME, "29AACCA1237A1ZB", tier=t)}
    assert "gst_jamku" not in everything and "thecompanycheck" not in everything  # failed the real fetch test
    assert {f for _, _, fs in pb.build_urls(book, CIN, NAME, tier=1, fields=["cin"]) for f in fs} == {"cin"}


def test_excerpt_keeps_only_relevant_windows():
    text = "intro " * 50 + "Date of Incorporation 1999-09-09 Age 26 years " + "filler " * 80 + "Registered address of X is Embassy Heights"
    out = pb.excerpt(text, ["incorporation_date", "registered_address"])
    assert "1999-09-09" in out and "Embassy Heights" in out and len(out) < 600


def test_fetch_playbook_returns_only_pages_actually_fetched(tmp_path, monkeypatch):
    async def fake(ctx, url, max_redirects=3):
        from backend.app.mcp_server.schemas.search_response import ToolResponse
        if "zaubacorp" in url:
            return ToolResponse(provider="x", status=ExecStatus.SUCCESS, access_status=Access.ACCESSIBLE), "<p>Date of Incorporation 1999-09-09</p>", url
        return ToolResponse(provider="x", status=ExecStatus.NO_RESULTS, access_status=Access.CAPTCHA_REQUIRED, error_code="CAPTCHA_REQUIRED"), None, url
    monkeypatch.setattr(us, "fetch_html", fake)
    ctx = Ctx(McpSettings(_env_file=None, data_dir=tmp_path))
    r = asyncio.run(pb.fetch_playbook(ctx, CIN, NAME, tier=1))
    cited = [x.url for x in r.results if x.url]
    assert cited == [f"https://www.zaubacorp.com/ACER-INDIA-PRIVATE-LIMITED-{CIN}"] and "1999-09-09" in r.results[0].text
    assert any(x.url is None and x.access_status == Access.CAPTCHA_REQUIRED for x in r.results)  # failures are reported, not hidden
    assert r.status == ExecStatus.SUCCESS
    assert asyncio.run(pb.fetch_playbook(ctx, CIN, NAME, tier=3)).error_code == "TIER_NOT_FETCHABLE"
    assert asyncio.run(pb.fetch_playbook(ctx, "", NAME)).error_code == "CIN_AND_NAME_REQUIRED"


def test_prefetch_plan_has_tier1_playbook_for_government_and_shareholding_for_ownership():
    from backend.app.agents import prefetch
    form = {"applicant": {"name": NAME, "cin": CIN, "gstin": ""}}
    p = prefetch.plan(form, "a")
    call = next(a for t, a in p["government"] if t == "fetch_playbook_sources")
    assert call["tier"] == 1 and call["cin"] == CIN and "directors_and_din" in call["fields"]
    assert [(t, a["fields"]) for t, a in p["ownership"]] == [("fetch_playbook_sources", ["shareholding_pct"])]  # only its shareholding page, fetched while it waits
    assert not any(t == "fetch_playbook_sources" for lst in prefetch.plan(form, "a", playbook=False).values() for t, _ in lst)
