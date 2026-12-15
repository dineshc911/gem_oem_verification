"""NSE shareholding-pattern filing (XBRL) of a LISTED company, read in Python without a model.

Session: GET https://www.nseindia.com (cookies), then GET /api/corporate-share-holdings-master?index=equities&symbol=<SYMBOL>. The latest quarter's
XBRL link (nsearchives.nseindia.com) is parsed for promoter Indian / Foreign %, the category totals and named shareholders of 1% or more.
Findings are GOVERNMENT class (an exchange filing; provider "nse_shp"). Timeout 15 s, one retry. Any failure logs "nse_shp unavailable" and returns
an empty result: it never raises.

NOT VERIFIED AGAINST A LIVE FILING: nseindia.com answered HTTP 403 to a plain client when this was written, so the field matching below follows the
SEBI shareholding-pattern XBRL taxonomy names (context members such as ...PromoterAndPromoterGroup / IndianMember / ForeignMember) and is defensive:
what it cannot place, it leaves out.
"""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger

log = get_logger("gem.nse_shp")

HOME = "https://www.nseindia.com"
API = HOME + "/api/corporate-share-holdings-master?index=equities&symbol={symbol}"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-IN,en;q=0.9", "Referer": HOME + "/"}
NAMED_MIN_PCT = 1.0


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response | None:
    for attempt in range(2):  # one retry
        try:
            r = await client.get(url)
            if r.status_code == 200:
                return r
            log.warning("nse_shp fetch status %s", r.status_code)
        except httpx.HTTPError as exc:
            log.warning("nse_shp fetch failed: %s", type(exc).__name__)
        if attempt == 0:
            await asyncio.sleep(1)
    return None


def _num(text: str | None) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", (text or "").replace(",", ""))
    return float(m.group(0)) if m else None


def latest_xbrl_link(master) -> tuple[str | None, str | None]:
    """(XBRL url, as-of date) of the newest filing in the master list (a list of dicts, or {"data": [...]}), whichever key holds the link."""
    rows = master.get("data") if isinstance(master, dict) else master
    best: tuple[str, str] | None = None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        link = next((str(v) for k, v in row.items() if isinstance(v, str) and "nsearchives.nseindia.com" in v and v.lower().split("?")[0].endswith((".xml", ".xbrl"))), None) \
            or next((str(v) for v in row.values() if isinstance(v, str) and "nsearchives.nseindia.com" in v), None)
        if not link:
            continue
        date = str(row.get("date") or row.get("asOnDate") or row.get("quarterEnded") or "")
        key = _sortable(date)
        if best is None or key > best[0]:
            best = (key, link, date)  # type: ignore[assignment]
    return (best[1], best[2]) if best else (None, None)  # type: ignore[misc]


def _sortable(d: str) -> str:
    m = re.match(r"(\d{2})-([A-Za-z]{3})-(\d{4})", d.strip())
    if m:
        mon = "JanFebMarAprMayJunJulAugSepOctNovDec".find(m.group(2).title()) // 3 + 1
        return f"{m.group(3)}-{mon:02d}-{m.group(1)}"
    return d.strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_xbrl(xml_text: str) -> dict:
    """-> {"rows": {key: pct}, "named": [{"name","pct","category"}]}. Keys: promoters_indian, promoters_foreign, promoters, fii_fpi, mutual_funds,
    other_dii, government, retail_and_others. Only what the filing states and the code can place."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    ctx: dict[str, str] = {}  # context id -> its dimension members, lowercased and joined
    for el in root.iter():
        if _local(el.tag) == "context":
            members = " ".join((m.text or "") for m in el.iter() if _local(m.tag) in ("explicitMember", "typedMember") or (m.text and _local(m.tag).endswith("Member"))).lower()
            ctx[el.get("id", "")] = re.sub(r"[^a-z]+", "", members)
    pct_by_ctx: dict[str, float] = {}
    names: dict[str, str] = {}
    for el in root.iter():
        n = _local(el.tag)
        c = el.get("contextRef")
        if not c:
            continue
        if n == "ShareholdingAsAPercentageOfTotalNumberOfShares":
            v = _num(el.text)
            if v is not None:
                pct_by_ctx[c] = v if v <= 100 else v / 100
        elif n == "NameOfTheShareholder" and el.text:
            names[c] = el.text.strip()
    rows: dict[str, float] = {}

    def put(key: str, v: float) -> None:
        rows.setdefault(key, v)

    named: list[dict] = []
    for c, v in pct_by_ctx.items():
        m = ctx.get(c, "")
        if c in names:
            if v >= NAMED_MIN_PCT:
                cat = "promoters" if "promoter" in m else "retail_and_others"
                named.append({"name": names[c], "pct": v, "category": cat})
            continue
        if "promoter" in m and "foreign" in m:
            put("promoters_foreign", v)
        elif "promoter" in m and "indian" in m:
            put("promoters_indian", v)
        elif "promoter" in m:
            put("promoters", v)
        elif "mutualfund" in m:
            put("mutual_funds", v)
        elif "foreignportfolio" in m or "foreigninstitutional" in m:
            put("fii_fpi", v)
        elif "government" in m:
            put("government", v)
        elif "nstitution" in m and "domestic" in m or "financial" in m or "insurance" in m:
            rows["other_dii"] = rows.get("other_dii", 0.0) + v
        elif "nonInstitution".lower() in m or "public" in m:
            put("retail_and_others", v)
    if "promoters" not in rows and ("promoters_indian" in rows or "promoters_foreign" in rows):
        rows["promoters"] = round(rows.get("promoters_indian", 0.0) + rows.get("promoters_foreign", 0.0), 3)
    return {"rows": rows, "named": sorted(named, key=lambda x: -x["pct"])} if rows else {}


async def lookup(symbol: str | None, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: ok|no_symbol|unavailable|no_filing|no_data, symbol, url, as_of, rows, named}. Never raises."""
    if not symbol:
        return {"status": "no_symbol"}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15, headers=HEADERS, follow_redirects=True)
    try:
        if await _get(client, HOME) is None:  # cookies
            log.warning("nse_shp unavailable")
            return {"status": "unavailable", "symbol": symbol}
        r = await _get(client, API.format(symbol=symbol))
        if r is None:
            log.warning("nse_shp unavailable")
            return {"status": "unavailable", "symbol": symbol}
        link, as_of = latest_xbrl_link(r.json())
        if not link:
            return {"status": "no_filing", "symbol": symbol}
        x = await _get(client, link)
        parsed = parse_xbrl(x.text) if x is not None else {}
        if not parsed:
            log.warning("nse_shp unavailable")
            return {"status": "no_data", "symbol": symbol, "url": link}
        return {"status": "ok", "symbol": symbol, "url": link, "as_of": as_of, **parsed}
    except Exception as exc:  # noqa: BLE001 - a free helper must never stop the run
        log.warning("nse_shp unavailable: %s", type(exc).__name__)
        return {"status": "unavailable", "symbol": symbol}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, name: str, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "ok":
        return []
    when = res.get("as_of") or "latest quarter"

    def ev(field: str, pct: float, excerpt: str, extra: dict | None = None) -> Evidence:
        return Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name=field, observed_value=pct,
                        verification_status=VerificationStatus.UNVERIFIED, source_name="NSE shareholding pattern (XBRL)", source_url=res["url"],
                        source_type="exchange_filing", source_reliability=0.95, provider_name="nse_shp", access_status=AccessStatus.ACCESSIBLE,
                        evidence_excerpt=excerpt, **(extra or {}))

    out = [ev(f"holder.pct:{k}@{name}", v, f"{k} {v:g}% (NSE shareholding pattern filing, {when})") for k, v in res["rows"].items()]
    for h in res.get("named", []):
        out.append(ev(f"holder.pct:{h['name']}@{name}", h["pct"], f"{h['name']} {h['pct']:g}% ({h['category']}; NSE shareholding pattern filing, {when})"))
    return out
