"""B2: SEC EDGAR full-text search, only when the parent country is the USA. Looks for the Indian company's name in Exhibit 21 (subsidiaries list) of a
10-K and records `parent.confirmed` (GOVERNMENT class, provider "sec_edgar"). SEC requires a User-Agent that names the app and a contact email: it is read
from SEC_USER_AGENT (never hard-coded); without it the source is skipped. Timeout 15 s, 1 retry, never raises.

NOT VERIFIED AGAINST A LIVE CALL (no live calls were made when this was written): the response fields follow EDGAR's full-text search JSON (`hits.hits[]._source`
with ciks, display_names, form, file_type, file_date, adsh)."""
from __future__ import annotations

import asyncio
from urllib.parse import quote

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger

log = get_logger("gem.sec_edgar")
URL = "https://efts.sec.gov/LATEST/search-index?q={q}&forms=10-K"


async def lookup(name: str, user_agent: str, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: ok|skipped|none|unavailable, filer, url, date, form}. Never raises."""
    if not user_agent.strip() or "@" not in user_agent:
        return {"status": "skipped", "reason": "SEC_USER_AGENT (app name + contact email) is not set"}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15, headers={"User-Agent": user_agent, "Accept": "application/json"}, follow_redirects=True)
    try:
        for attempt in range(2):
            try:
                r = await client.get(URL.format(q=quote(f'"{name}"')))
                if r.status_code == 200:
                    break
                log.warning("sec_edgar status %s", r.status_code)
            except httpx.HTTPError as exc:
                log.warning("sec_edgar failed: %s", type(exc).__name__)
            r = None
            if attempt == 0:
                await asyncio.sleep(1)
        if r is None:
            return {"status": "unavailable", "reason": "request failed"}
        for h in (r.json().get("hits") or {}).get("hits", []):
            src = h.get("_source") or {}
            if str(src.get("file_type", "")).upper().startswith("EX-21") and src.get("display_names"):
                adsh, _, fname = str(h.get("_id", "")).partition(":")
                cik = str((src.get("ciks") or [""])[0]).lstrip("0")
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{fname}" if cik and adsh and fname else "https://www.sec.gov/edgar/search/"
                return {"status": "ok", "filer": src["display_names"][0].split("(CIK")[0].strip(), "url": url, "date": src.get("file_date"), "form": src.get("form")}
        return {"status": "none"}
    except Exception as exc:  # noqa: BLE001
        log.warning("sec_edgar unavailable: %s", type(exc).__name__)
        return {"status": "unavailable", "reason": type(exc).__name__}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, name: str, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "ok":
        return []
    return [Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name="parent.confirmed", observed_value=res["filer"],
                     verification_status=VerificationStatus.UNVERIFIED, source_name="SEC EDGAR Exhibit 21", source_url=res["url"], source_type="government_registry",
                     source_reliability=0.95, provider_name="sec_edgar", access_status=AccessStatus.ACCESSIBLE,
                     evidence_excerpt=f"Exhibit 21 of {res['filer']}'s {res.get('form') or '10-K'} ({res.get('date') or 'n/a'}) lists {name}.")]
