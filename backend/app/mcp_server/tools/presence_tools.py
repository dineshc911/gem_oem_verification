"""Business, digital and media presence tools: official-site profile, marketplace listings, social profiles, news.

Social platforms are never scraped: profiles are found as links on the company's own website (strong) or as public
search-result snippets (weak). Marketplace presence is a search-result signal, not a verified seller identity.
"""
from __future__ import annotations

import re
from collections import defaultdict
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from ..context import Ctx
from ..providers.open_data_providers import adverse_summary, adverse_terms
from ..schemas.search_response import Access, ExecStatus, SearchResult, ToolResponse
from .unified_search import fetch_html

MARKETPLACES = {"amazon.in": "amazon", "flipkart.com": "flipkart", "indiamart.com": "indiamart", "tradeindia.com": "tradeindia",
                "dir.indiamart.com": "indiamart", "m.indiamart.com": "indiamart"}
SOCIAL_HOSTS = {"linkedin.com": "linkedin", "instagram.com": "instagram", "youtube.com": "youtube", "youtu.be": "youtube",
                "facebook.com": "facebook", "x.com": "x", "twitter.com": "x"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+91[\s-]?|0)?(?:\d{2,4}[\s-]?\d{6,8}|[6-9]\d{4}[\s-]?\d{5})")
PIN_RE = re.compile(r"\b[1-9]\d{2}\s?\d{3}\b")
COPY_RE = re.compile(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]?\s*\d{0,4})?\s*([A-Z][A-Za-z0-9&.,()' -]{3,80})", re.I)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.title, self._in_title, self._a, self.meta = "", False, None, {}
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._a = [a["href"], ""]
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and (a.get("name") or a.get("property")) and a.get("content"):
            self.meta[(a.get("name") or a.get("property")).lower()] = a["content"]

    def handle_endtag(self, tag):
        if tag == "a" and self._a:
            self.links.append((self._a[0], self._a[1].strip()))
            self._a = None
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._a is not None:
            self._a[1] += data
        if data.strip():
            self.text.append(data.strip())


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _platform(url: str, table: dict[str, str]) -> str | None:
    h = _host(url)
    for dom, name in table.items():
        if h == dom or h.endswith("." + dom):
            return name
    return None


def parse_site(html: str, base_url: str) -> dict:
    """Facts a company states about itself on its own page (deterministic parsing, no LLM)."""
    p = _Links()
    try:
        p.feed(html)
    except Exception:  # noqa: BLE001 - malformed HTML: keep what was parsed
        pass
    text = " ".join(p.text)
    socials: dict[str, str] = {}
    contact_url = None
    for href, label in p.links:
        full = urljoin(base_url, href)
        plat = _platform(full, SOCIAL_HOSTS)
        if plat and plat not in socials and urlparse(full).path.strip("/"):
            socials[plat] = full
        if not contact_url and ("contact" in href.lower() or "contact" in label.lower()) and _host(full) == _host(base_url):
            contact_url = full
    emails = sorted({e for e in EMAIL_RE.findall(text + " " + " ".join(h for h, _ in p.links if h.startswith("mailto:")))
                     if not e.lower().endswith((".png", ".jpg", ".svg", ".webp"))})[:8]
    phones = sorted({re.sub(r"[\s-]", "", m) for m in PHONE_RE.findall(text) if len(re.sub(r"\D", "", m)) >= 10})[:8]
    addr = []
    for chunk in re.split(r"(?<=[.|•\n])\s+", text):
        if PIN_RE.search(chunk) and 15 <= len(chunk) <= 300 and any(k in chunk.lower() for k in ("road", "street", "nagar", "sector", "plot",
                                                                                                   "floor", "industrial", "area", "block", "india")):
            addr.append(chunk.strip())
    cm = COPY_RE.search(text)
    return {"url": base_url, "https": base_url.lower().startswith("https://"), "title": p.title.strip()[:200],
            "site_name": p.meta.get("og:site_name"), "description": (p.meta.get("description") or p.meta.get("og:description") or "")[:300],
            "copyright_name": cm.group(1).strip(" .,") if cm else None, "emails": emails, "phones": phones,
            "addresses": addr[:3], "social_links": socials, "contact_page": contact_url}


async def extract_site_profile(ctx: Ctx, url: str, follow_contact_page: bool = True) -> ToolResponse:
    resp, html, final = await fetch_html(ctx, url)
    resp.provider = "site_profile"
    if html is None:
        return resp
    prof = parse_site(html, final)
    if follow_contact_page and prof["contact_page"] and prof["contact_page"] != final:
        r2, html2, final2 = await fetch_html(ctx, prof["contact_page"])
        if html2:
            c = parse_site(html2, final2)
            prof["emails"] = sorted(set(prof["emails"]) | set(c["emails"]))[:8]
            prof["phones"] = sorted(set(prof["phones"]) | set(c["phones"]))[:8]
            prof["addresses"] = (prof["addresses"] + [a for a in c["addresses"] if a not in prof["addresses"]])[:4]
            for k, v in c["social_links"].items():
                prof["social_links"].setdefault(k, v)
            prof["contact_page_fetched"] = True
    summary = (f"{prof['title'] or prof['site_name'] or final}. Copyright: {prof['copyright_name']}. Emails: {', '.join(prof['emails']) or 'none'}. "
               f"Phones: {', '.join(prof['phones']) or 'none'}. Address: {prof['addresses'][0] if prof['addresses'] else 'none found'}. "
               f"Social links: {', '.join(prof['social_links']) or 'none'}.")
    resp.results.append(SearchResult(title=prof["title"] or None, url=final, text=summary[:1200], source_type="company_website",
                                     access_status=Access.ACCESSIBLE, extra=prof))
    resp.status = ExecStatus.SUCCESS
    return resp


def _group(resp: ToolResponse, table: dict[str, str], provider: str) -> ToolResponse:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in resp.results:
        plat = _platform(r.url or "", table)
        if plat:
            r.extra = {**(r.extra or {}), "platform": plat}
            groups[plat].append({"title": r.title, "url": r.url})
    resp.provider = provider
    resp.fallback_chain = resp.fallback_chain or [f"tavily:{resp.status.value}"]
    summary = {p: {"results": len(v), "top": v[:3]} for p, v in groups.items()}
    resp.results.insert(0, SearchResult(title=f"{provider} summary", url=None, text=str({p: s["results"] for p, s in summary.items()}),
                                        source_type="search_summary", access_status=Access.SEARCH_SNIPPET_ONLY, extra={"by_platform": summary}))
    return resp


async def marketplace_presence(ctx: Ctx, name: str, application_id: str | None = None) -> ToolResponse:
    """One search restricted to Indian marketplaces/B2B directories; results grouped by platform."""
    resp = await ctx.tavily.search(f'"{name}" seller OR brand OR store', ctx.s.max_search_results * 2, application_id, "basic",
                                   ["amazon.in", "flipkart.com", "indiamart.com", "tradeindia.com"])
    return _group(resp, MARKETPLACES, "marketplace_presence")


async def social_profile_search(ctx: Ctx, name: str, application_id: str | None = None) -> ToolResponse:
    """Public search snippets for the company's social pages. Pages themselves are not fetched (login walls)."""
    resp = await ctx.tavily.search(f'"{name}" official', ctx.s.max_search_results * 2, application_id, "basic",
                                   ["linkedin.com", "instagram.com", "youtube.com", "facebook.com", "x.com"])
    return _group(resp, SOCIAL_HOSTS, "social_profile_search")


async def news_search(ctx: Ctx, name: str, application_id: str | None = None) -> ToolResponse:
    """Recent news (GDELT, free, ~3 months) plus older coverage via one Tavily search. Adverse keywords are flagged."""
    g = await ctx.gdelt.news(name)
    t = await ctx.tavily.search(f'"{name}" news', ctx.s.max_search_results, application_id, "basic")
    out = ToolResponse(provider="news_search", query=name, fallback_chain=[f"gdelt:{g.status.value}", f"tavily:{t.status.value}"])
    seen: set[str] = set()
    for r in list(g.results) + [x.model_copy(update={"source_type": "news"}) for x in t.results]:
        if not r.url or r.url in seen:
            continue
        seen.add(r.url)
        r.extra = {**(r.extra or {}), "adverse_terms": adverse_terms(f"{r.title or ''} {r.text or ''}")}
        out.results.append(r)
    if out.results:
        out.status = ExecStatus.SUCCESS
    elif g.status == ExecStatus.ERROR and t.status in (ExecStatus.ERROR, ExecStatus.SKIPPED):
        out.status, out.error_code = ExecStatus.ERROR, g.error_code or t.error_code
    else:
        out.status = ExecStatus.NO_RESULTS
    out.access_status = Access.SEARCH_SNIPPET_ONLY if out.results else (g.access_status or t.access_status or Access.NOT_FOUND)
    out.evidence_gap = not out.results
    out.results.insert(0, SearchResult(title="News screening summary", url=None, text=str(adverse_summary(out.results)),
                                       source_type="search_summary", access_status=Access.SEARCH_SNIPPET_ONLY,
                                       extra=adverse_summary(out.results)))
    return out
