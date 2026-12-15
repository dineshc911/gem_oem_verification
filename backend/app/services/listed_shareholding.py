"""Shareholding pattern of a LISTED company (CIN starts with L) from screener.in, read in Python without a model.

The NSE symbol comes from the findings so far (a screener / NSE / Trendlyne URL, or a `company.nse_symbol` finding); failing that, from screener's own
company search. The latest quarter of the "Shareholding Pattern" table (Promoters, FIIs, DIIs, Government, Public) becomes `holder.pct:<category>`
findings of the PUBLIC class (provider "screener"). Any failure is logged and returns an empty result: it never raises, and the agents still run.
"""
from __future__ import annotations

import asyncio
import html
import re
from collections import Counter
from urllib.parse import quote

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from . import field_verification as fv

log = get_logger("gem.listed_shareholding")

BASE = "https://www.screener.in"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
CATEGORY_OF_LABEL = {"promoters": "promoters", "fiis": "fii_fpi", "diis": "dii_total", "government": "government", "public": "retail_and_others"}
_SYMBOL_URLS = (re.compile(r"screener\.in/company/([A-Za-z0-9&-]+)", re.I), re.compile(r"nseindia\.com/[^\s\"']*[?&]symbol=([A-Za-z0-9&%-]+)", re.I),
                re.compile(r"trendlyne\.com/equity/\d+/([A-Za-z0-9&-]+)/", re.I))


def is_listed(cin: str) -> bool:
    return (cin or "").strip().upper().startswith("L")


def symbol_from_findings(evidence: list[Evidence]) -> str | None:
    """The NSE symbol the findings point at: a `company.nse_symbol` finding, else the most common symbol in screener / NSE / Trendlyne URLs."""
    for e in evidence:
        if e.field_name == "company.nse_symbol" and re.fullmatch(r"[A-Za-z0-9&-]{1,20}", str(e.observed_value or "").strip()):
            return str(e.observed_value).strip().upper()
    seen: Counter = Counter()
    for e in evidence:
        for url in (e.source_url or "",):
            for rx in _SYMBOL_URLS:
                m = rx.search(url)
                if m and m.group(1).lower() not in ("search", "company"):
                    seen[m.group(1).upper()] += 1
    return seen.most_common(1)[0][0] if seen else None


def _num(v: str) -> float | None:
    m = re.search(r"(-?\d+(?:\.\d+)?)", (v or "").replace(",", ""))
    return float(m.group(1)) if m else None


def _clean(cell: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cell))).replace("+", "").strip()


def parse_screener(page: str) -> dict:
    """Latest quarter of the quarterly "Shareholding Pattern" table -> {as_of, rows: {category: pct}}; {} when the table is not there."""
    i = page.find('id="quarterly-shp"')
    if i < 0:
        return {}
    seg = page[i:page.find("</table>", i)]
    as_of, rows = None, {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S | re.I):
        cells = [_clean(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        if len(cells) < 2:
            continue
        if not cells[0] and "%" not in cells[-1]:
            as_of = cells[-1]
            continue
        key = CATEGORY_OF_LABEL.get(cells[0].lower())
        val = _num(cells[-1]) if "%" in cells[-1] else None
        if key and val is not None:
            rows[key] = val
    return {"as_of": as_of, "rows": rows} if rows else {}


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response | None:
    for attempt in range(2):  # one retry
        try:
            r = await client.get(url)
            if r.status_code == 200:
                return r
            log.warning("screener fetch status %s", r.status_code)
        except httpx.HTTPError as exc:
            log.warning("screener fetch failed: %s", type(exc).__name__)
        if attempt == 0:
            await asyncio.sleep(1)
    return None


async def find_symbol(name: str, evidence: list[Evidence], client: httpx.AsyncClient) -> str | None:
    sym = symbol_from_findings(evidence)
    if sym:
        return sym
    r = await _get(client, f"{BASE}/api/company/search/?q={quote(name)}&v=3&fts=1")
    try:
        for hit in (r.json() if r else []):
            m = re.match(r"/company/([A-Za-z0-9&-]+)/", hit.get("url") or "")
            if m and fv.norm_company_name(hit.get("name")) == fv.norm_company_name(name):  # only the exact registered name
                return m.group(1).upper()
    except (ValueError, AttributeError):
        pass
    return None


async def lookup(cin: str, name: str, evidence: list[Evidence], client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: ok|not_listed|no_symbol|unavailable|no_table, symbol, url, as_of, rows}. Never raises."""
    if not is_listed(cin):
        return {"status": "not_listed"}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}, follow_redirects=True)
    try:
        symbol = await find_symbol(name, evidence, client)
        if not symbol:
            return {"status": "no_symbol"}
        url = f"{BASE}/company/{symbol}/"
        r = await _get(client, url)
        if r is None:
            return {"status": "unavailable", "symbol": symbol, "url": url}
        parsed = parse_screener(r.text)
        if not parsed:
            log.warning("screener shareholding table not found")
            return {"status": "no_table", "symbol": symbol, "url": url}
        return {"status": "ok", "symbol": symbol, "url": str(r.url), **parsed}
    except Exception as exc:  # noqa: BLE001 - a free helper must never stop the run
        log.warning("listed shareholding failed: %s", type(exc).__name__)
        return {"status": "unavailable"}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, name: str, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "ok":
        return []
    out = []
    for cat, pct in res["rows"].items():
        out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name=f"holder.pct:{cat}@{name}", observed_value=pct,
                            verification_status=VerificationStatus.UNVERIFIED, source_name="screener.in Shareholding Pattern", source_url=res["url"],
                            source_type="registry_aggregator", source_reliability=0.7, provider_name="screener", access_status=AccessStatus.ACCESSIBLE,
                            evidence_excerpt=f"{cat} {pct:g}% (latest quarter {res.get('as_of') or 'n/a'}, screener.in Shareholding Pattern)"))
    return out
