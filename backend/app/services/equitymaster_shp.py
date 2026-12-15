"""Shareholding pattern (promoter Indian / Foreign split included) from Equitymaster, read in Python without a model. Same style as listed_shareholding.py.

Page: https://www.equitymaster.com/stock-research/shareholding-pattern/<CODE>/<NAME>-Shareholding-Pattern. The URL is one the agents already found, a
cached one (code kept per CIN in <data_dir>/cache/equitymaster_pages.json), or the first equitymaster.com hit of one DuckDuckGo query
"site:equitymaster.com shareholding-pattern <company name>". The "<Company> Shareholding Pattern" table's RIGHTMOST quarter column is the latest.
Findings are PUBLIC class, provider "equitymaster". Any failure is logged and returns status "unavailable": it never raises.

A bot-protection page (Cloudflare "Just a moment") is NOT worked around: it is reported as unavailable, and the ownership agent carries on without it.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
from urllib.parse import quote, unquote

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from .registry_lookup import is_challenge

log = get_logger("gem.equitymaster_shp")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
PAGE_RE = re.compile(r"https?://(?:www\.)?equitymaster\.com/stock-research/shareholding-pattern/[A-Za-z0-9&_-]+/[A-Za-z0-9&._%-]+", re.I)
QUARTER_RE = re.compile(r"^[A-Za-z]{3}[-' ]?\d{2,4}$")
# row label (lowercase, letters only) -> key; "other_dii" adds the financial-institution and "other" rows
ROW_KEYS = (("indianpromoters", "promoters_indian"), ("foreignpromoters", "promoters_foreign"), ("totalpromoters", "promoters"), ("mutualfunds", "mutual_funds"),
            ("totalnoninstitution", "retail_and_others"), ("government", "government"), ("fii", "fii_fpi"), ("foreigninstitutional", "fii_fpi"))
DII_PARTS = ("financialinstitution", "banks", "insurance")


def _cache_path():
    from ..config import get_settings
    return get_settings().data_dir / "cache" / "equitymaster_pages.json"


def _cache_get(cin: str) -> str | None:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8")).get(cin)
    except Exception:  # noqa: BLE001
        return None


def _cache_put(cin: str, url: str) -> None:
    try:
        p = _cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        d[cin] = url
        p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - a cache is optional
        log.warning("equitymaster cache not written: %s", type(exc).__name__)


def url_from_findings(evidence: list[Evidence] | None) -> str | None:
    for e in evidence or []:
        m = PAGE_RE.search(e.source_url or "")
        if m:
            return m.group(0)
    return None


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response | None:
    for attempt in range(2):  # one retry
        try:
            r = await client.get(url)
            if r.status_code == 200 and not is_challenge(r.text):
                return r
            log.warning("equitymaster fetch status %s%s", r.status_code, " (bot challenge)" if is_challenge(r.text) else "")
            if r.status_code == 403:  # a bot-protection answer does not change on a retry
                return None
        except httpx.HTTPError as exc:
            log.warning("equitymaster fetch failed: %s", type(exc).__name__)
        if attempt == 0:
            await asyncio.sleep(1)
    return None


async def find_url(name: str, client: httpx.AsyncClient) -> str | None:
    """The one search: site:equitymaster.com shareholding-pattern <name>, via DuckDuckGo's HTML endpoint; the first equitymaster.com pattern page."""
    r = await _get(client, "https://html.duckduckgo.com/html/?q=" + quote(f"site:equitymaster.com shareholding-pattern {name}"))
    if r is None:
        return None
    for raw in re.findall(r'href="([^"]+)"', r.text):
        m = PAGE_RE.search(unquote(html.unescape(raw)))
        if m:
            return m.group(0)
    return None


def _cells(row_html: str) -> list[str]:
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row_html, re.S | re.I)]


def _num(t: str) -> float | None:
    m = re.fullmatch(r"-?\d+(?:\.\d+)?", t.replace(",", "").replace("%", "").strip())
    return float(m.group(0)) if m else None


def parse(page: str) -> dict:
    """-> {"as_of": "Sep-26", "rows": {key: pct}} from the table that holds the "Indian Promoters" row; {} when absent. status "bad_table" is returned by
    lookup when the Grand Total is not 100 (+-0.5)."""
    for table in re.findall(r"<table.*?</table>", page, re.S | re.I):
        if "indian promoters" not in re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", table))).lower():
            continue
        rows = [_cells(r) for r in re.findall(r"<tr.*?</tr>", table, re.S | re.I)]
        head = next((r for r in rows if sum(1 for c in r if QUARTER_RE.match(c)) >= 1), None)
        as_of = next((c for c in reversed(head) if QUARTER_RE.match(c)), None) if head else None
        out: dict[str, float] = {}
        dii: float | None = None
        grand = None
        for r in rows:
            if not r or not r[0]:
                continue
            label = re.sub(r"[^a-z]", "", r[0].lower().replace("%", ""))
            val = next((v for v in (_num(c) for c in reversed(r[1:])) if v is not None), None)  # rightmost numeric cell = latest quarter
            if val is None:
                continue
            if label == "grandtotal":
                grand = val
            elif label == "other" or label == "others" or any(label.startswith(p) for p in DII_PARTS):
                dii = (dii or 0.0) + val
            else:
                key = next((k for pre, k in ROW_KEYS if label.startswith(pre)), None)
                if key:
                    out.setdefault(key, val)
        if dii is not None:
            out["other_dii"] = round(dii, 3)
        if out:
            return {"as_of": as_of, "rows": out, "grand_total": grand}
    return {}


async def lookup(name: str, cin: str, evidence: list[Evidence] | None = None, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: ok|bad_table|unavailable|no_page, url, as_of, rows}. Never raises."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=15, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}, follow_redirects=True)
    try:
        url = url_from_findings(evidence) or _cache_get(cin)
        if not url:
            url = await find_url(name, client)
        if not url:
            log.warning("equitymaster page not found")
            return {"status": "unavailable", "reason": "no page found"}
        r = await _get(client, url)
        if r is None:
            return {"status": "unavailable", "url": url, "reason": "page not readable (bot protection or error)"}
        parsed = parse(r.text)
        if not parsed:
            log.warning("equitymaster shareholding table not found")
            return {"status": "unavailable", "url": url, "reason": "table not found"}
        _cache_put(cin, url)
        grand = parsed.get("grand_total")
        if grand is not None and abs(grand - 100.0) > 0.5:
            log.warning("equitymaster table does not add up to 100 (%s)", grand)
            return {"status": "bad_table", "url": url, **parsed}
        return {"status": "ok", "url": str(r.url), **parsed}
    except Exception as exc:  # noqa: BLE001 - a free helper must never stop the run
        log.warning("equitymaster unavailable: %s", type(exc).__name__)
        return {"status": "unavailable", "reason": type(exc).__name__}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, name: str, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "ok":
        return []
    out = []
    for key, pct in res["rows"].items():
        out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name=f"holder.pct:{key}@{name}", observed_value=pct,
                            verification_status=VerificationStatus.UNVERIFIED, source_name="Equitymaster Shareholding Pattern", source_url=res["url"],
                            source_type="registry_aggregator", source_reliability=0.7, provider_name="equitymaster", access_status=AccessStatus.ACCESSIBLE,
                            evidence_excerpt=f"{key} {pct:g}% (latest quarter {res.get('as_of') or 'n/a'}, Equitymaster Shareholding Pattern)"))
    return out
