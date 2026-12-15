"""Free, key-less public data sources: RDAP domain registration records and the GDELT news index.

RDAP (rdap.org bootstrap -> the domain's own registry) is the official successor to WHOIS.
GDELT DOC 2.0 is an open news index; it only covers roughly the last 3 months, so older coverage comes from Tavily.
Neither has been called live from this prototype yet (see docs/source_feasibility.md).
"""
from __future__ import annotations

from urllib.parse import quote

from ..schemas.search_response import Access, SearchResult, ToolResponse
from .base_provider import BaseProvider, ProviderError

ADVERSE_TERMS = ("fraud", "scam", "blacklist", "debar", "banned", "raid", "arrest", "cheating", "money laundering", "evasion",
                 "insolvency", "bankrupt", "liquidation", "default", "penalty", "fined", "seized", "counterfeit", "fake",
                 "probe", "chargesheet", "fir ", "sebi order", "ed case", "cbi")


def adverse_terms(text: str) -> list[str]:
    t = f" {(text or '').lower()} "
    return [w.strip() for w in ADVERSE_TERMS if w in t]


class RdapProvider(BaseProvider):
    name = "rdap"

    async def domain(self, domain: str, application_id: str | None = None) -> ToolResponse:
        d = (domain or "").strip().lower().removeprefix("http://").removeprefix("https://").split("/")[0].removeprefix("www.")
        url = f"{self.s.rdap_base_url.rstrip('/')}/domain/{quote(d)}"

        async def call():
            data = await self._request("GET", url, follow_redirects=True, headers={"Accept": "application/rdap+json"})
            events = {e.get("eventAction"): e.get("eventDate") for e in data.get("events", []) if isinstance(e, dict)}
            registrar = None
            for ent in data.get("entities", []) or []:
                if "registrar" in (ent.get("roles") or []):
                    for item in (ent.get("vcardArray") or [None, []])[1]:
                        if isinstance(item, list) and item and item[0] == "fn":
                            registrar = item[3]
            self_link = next((lk.get("href") for lk in data.get("links", []) or [] if lk.get("rel") == "self"), None)
            extra = {"domain": data.get("ldhName", d).lower(), "registered_on": events.get("registration"),
                     "expires_on": events.get("expiration"), "last_changed": events.get("last changed"),
                     "registrar": registrar, "status": data.get("status")}
            text = f"Domain {extra['domain']} registered {extra['registered_on']}, expires {extra['expires_on']}, registrar {registrar}."
            return [SearchResult(title=f"RDAP record for {extra['domain']}", url=self_link or url, text=text, source_type="domain_registry",
                                 access_status=Access.ACCESSIBLE, extra=extra)]

        return await self.run("domain", d, {}, 0, application_id, call)


class GdeltProvider(BaseProvider):
    name = "gdelt"

    async def news(self, phrase: str, application_id: str | None = None, max_records: int = 20) -> ToolResponse:
        q = f'"{phrase.strip()}"'
        url = (f"{self.s.gdelt_base_url.rstrip('/')}/doc/doc?query={quote(q)}&mode=ArtList&format=json&sort=DateDesc"
               f"&maxrecords={max_records}&timespan=3months")

        async def call():
            try:
                data = await self._request("GET", url)
            except ProviderError as exc:
                if exc.code == "BAD_JSON":  # GDELT answers with plain text when nothing matches or the phrase is too short
                    return []
                raise
            out = []
            for a in (data.get("articles") or [])[:max_records]:
                title = a.get("title") or ""
                out.append(SearchResult(title=title, url=a.get("url"), text=title, published_date=a.get("seendate"), source_type="news",
                                        access_status=Access.SEARCH_SNIPPET_ONLY,
                                        extra={"domain": a.get("domain"), "language": a.get("language"), "source_country": a.get("sourcecountry"),
                                               "adverse_terms": adverse_terms(title)}))
            return out

        return await self.run("news", phrase, {"n": max_records}, 0, application_id, call)


def adverse_summary(results: list[SearchResult]) -> dict:
    flagged = [r for r in results if r.extra and r.extra.get("adverse_terms")]
    return {"articles": len(results), "articles_with_adverse_terms": len(flagged),
            "note": "Keyword flags are a screening aid only: an article that mentions a term is not a confirmed finding."}


def empty(provider: str, query: str, code: str, message: str) -> ToolResponse:
    return ToolResponse(provider=provider, query=query, status="NO_RESULTS", error_code=code, error_message=message,
                        access_status=Access.NOT_FOUND, evidence_gap=True)
