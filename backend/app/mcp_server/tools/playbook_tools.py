"""Source playbook: fetch a FIXED list of known pages per field and tier instead of searching the open web.

The playbook (config/source_playbook.json) maps each field to ordered sources and URL templates. This tool builds the
page URLs from the CIN / name / GSTIN, fetches them with the shared SSRF-safe fetcher (no CAPTCHA or login bypass), and
returns short excerpts. Only pages that were actually fetched are returned as citations; failures are reported, not hidden.
Tier 3 (Probe42) is not handled here: it has its own pipeline."""
from __future__ import annotations

import asyncio
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from ..config import ROOT
from ..context import Ctx
from ..schemas.search_response import Access, ExecStatus, SearchResult, ToolResponse
from . import unified_search as us

PLAYBOOK_PATH = ROOT / "config" / "source_playbook.json"
UNUSABLE = {"UNUSABLE", "BLOCKED"}  # sources whose real fetch test failed are never requested
# What to look for on a page, per playbook field: regex keywords used to cut short excerpts out of the page text.
KEYWORDS = {
    "cin": r"CIN|Corporate Identification", "legal_name": r"Company Name|Legal Name", "pan": r"\bPAN\b",
    "gstin": r"GSTIN|GST Number", "nature_of_business": r"Nature of Business|Activity|NIC",
    "incorporation_date": r"Date of Incorporation|incorporated on|Registration Date", "registered_address": r"[Rr]egistered (?:office )?address|Address",
    "official_email": r"E-?mail", "directors_and_din": r"Directors?\b|DIN\b|[0-9]{8}\b", "shareholding_pct": r"Shareholding|Promoter|Holding",
    "filings_capital": r"Authori[sz]ed (?:Share )?Capital|Paid[- ]?[Uu]p|Last AGM|last filed|AGM",
}
WINDOW = 150


@lru_cache(maxsize=1)
def load_playbook(path: str = str(PLAYBOOK_PATH)) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9& ]+", " ", name.lower().replace("&", " and "))
    return re.sub(r"\s+", "-", s.strip())


def build_urls(pb: dict, cin: str, name: str, gstin: str = "", tier: int = 1, fields: list[str] | None = None) -> list[tuple[str, str, list[str]]]:
    """(source, url, [fields it serves]) for every usable source of the chosen tier whose placeholders can be filled."""
    vals = {"CIN": cin.upper(), "GSTIN": gstin.upper(), "gstin_lower": gstin.lower(), "name_slug": slug(name),
            "NAME_SLUG_UPPER": slug(name).upper(), "NAME_URLENCODED": quote(name.upper())}
    order: dict[str, list[str]] = {}
    for field, spec in pb["fields"].items():
        if fields and field not in fields:
            continue
        for src in spec.get(f"tier{tier}") or []:
            order.setdefault(src, []).append(field)
    out = []
    for src, served in order.items():
        tpl = pb["url_templates"].get(src)
        if not tpl or pb.get("fetch_test", {}).get(src, {}).get("result") in UNUSABLE:
            continue
        need = re.findall(r"\{(\w+)\}", tpl)
        if any(not vals.get(n) for n in need):  # e.g. GSTIN or NSE symbol not known: skip rather than guess
            continue
        out.append((src, tpl.format(**vals), served))
    return out


def page_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", html)
    import html as h
    return re.sub(r"\s+", " ", h.unescape(re.sub(r"<[^>]+>", " ", html)))


def excerpt(text: str, served: list[str], limit: int = 1900) -> str:
    seen, parts, used = set(), [], 0
    for f in served:
        for m in list(re.finditer(KEYWORDS.get(f, f), text))[:3]:
            a = max(0, m.start() - 20)
            if any(abs(a - b) < WINDOW for b in seen):
                continue
            seen.add(a)
            piece = text[a:a + WINDOW + 60]
            if used + len(piece) > limit:
                return " | ".join(parts)
            parts.append(piece)
            used += len(piece)
    return " | ".join(parts)


async def fetch_playbook(ctx: Ctx, cin: str, legal_name: str, gstin: str = "", tier: int = 1, fields: list[str] | None = None,
                         application_id: str | None = None) -> ToolResponse:
    pb = load_playbook()
    resp = ToolResponse(provider="source_playbook", query=f"tier{tier}:{cin or legal_name}")
    if tier not in (1, 2):
        resp.status, resp.error_code = ExecStatus.SKIPPED, "TIER_NOT_FETCHABLE"
        resp.error_message = "Tier 3 is the Probe42 pipeline, not a page fetch."
        return resp
    if not (cin and legal_name):
        resp.status, resp.error_code = ExecStatus.SKIPPED, "CIN_AND_NAME_REQUIRED"
        return resp
    cap = int(pb.get("call_budget", {}).get(f"tier{tier}_max_fetches", 6))
    plan = build_urls(pb, cin, legal_name, gstin, tier, fields)[:cap]
    sem = asyncio.Semaphore(3)

    async def one(src: str, url: str, served: list[str]) -> SearchResult:
        async with sem:
            r, html, final = await us.fetch_html(ctx, url)
        if html is None:
            return SearchResult(title=f"{src}: {r.error_code or 'NOT_FETCHED'}", url=None, source_type="registry_aggregator",
                                access_status=r.access_status or Access.PROVIDER_ERROR, extra={"source": src, "fields": served, "fetched": False})
        text = excerpt(page_text(html), served)
        return SearchResult(title=src, url=final, text=text or None, source_type="registry_aggregator", access_status=Access.ACCESSIBLE,
                            extra={"source": src, "fields": served, "fetched": True, "third_party_aggregator": True})

    resp.results = list(await asyncio.gather(*(one(*p) for p in plan)))
    got = [x for x in resp.results if x.url]
    resp.status = ExecStatus.SUCCESS if got else ExecStatus.NO_RESULTS
    resp.evidence_gap = not got
    resp.estimated_usage = {"unit": "page_fetches", "amount": len(plan)}
    return resp
