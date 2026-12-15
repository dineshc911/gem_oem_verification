"""B2: UK Companies House, only when the parent country is the UK and COMPANIES_HOUSE_API_KEY is set. Finds the parent by name, reads its persons with
significant control (PSCs) and adds them as UPSTREAM edges (`layer.country:<name>`, direction "upstream"; the nature of control, e.g. "75-to-100-percent", in the
excerpt). GOVERNMENT class, provider "companies_house". Timeout 15 s, 1 retry, never raises. The key is sent as HTTP basic-auth user and never logged.

NOT VERIFIED AGAINST A LIVE CALL: field names follow the public Companies House REST API (search/companies, company/<no>/persons-with-significant-control)."""
from __future__ import annotations

import asyncio
import re

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from . import field_verification as fv

log = get_logger("gem.companies_house")
BASE = "https://api.company-information.service.gov.uk"


async def _get(client: httpx.AsyncClient, url: str) -> dict | None:
    for attempt in range(2):
        try:
            r = await client.get(url)
            if r.status_code == 200:
                return r.json()
            log.warning("companies_house status %s", r.status_code)
            if r.status_code in (401, 403):
                return None
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("companies_house failed: %s", type(exc).__name__)
        if attempt == 0:
            await asyncio.sleep(1)
    return None


async def lookup(parent_name: str, api_key: str, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: ok|skipped|none|unavailable, company, number, url, pscs:[{name, country, nature}]}. Never raises."""
    if not api_key:
        return {"status": "skipped", "reason": "COMPANIES_HOUSE_API_KEY is not set"}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15, auth=(api_key, ""), follow_redirects=True)
    try:
        s = await _get(client, f"{BASE}/search/companies?q={httpx.QueryParams({'q': parent_name})['q']}&items_per_page=5")
        if s is None:
            return {"status": "unavailable"}
        want = fv.norm_company_name(parent_name)
        hit = next((i for i in s.get("items", []) if fv.norm_company_name(i.get("title")) == want), None)
        if not hit:
            return {"status": "none"}
        n = hit["company_number"]
        p = await _get(client, f"{BASE}/company/{n}/persons-with-significant-control")
        if p is None:
            return {"status": "unavailable", "company": hit["title"], "number": n}
        pscs = []
        for it in p.get("items", []):
            if it.get("ceased_on"):
                continue
            country = (it.get("identification") or {}).get("country_registered") or it.get("country_of_residence") or it.get("nationality") or ""
            nature = ", ".join(re.sub(r"-", " ", x) for x in it.get("natures_of_control", []))
            pscs.append({"name": it.get("name", ""), "country": country, "nature": nature})
        return {"status": "ok", "company": hit["title"], "number": n, "url": f"https://find-and-update.company-information.service.gov.uk/company/{n}/persons-with-significant-control", "pscs": pscs}
    except Exception as exc:  # noqa: BLE001
        log.warning("companies_house unavailable: %s", type(exc).__name__)
        return {"status": "unavailable"}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "ok":
        return []
    out = []
    for p in res["pscs"]:
        if not p["name"] or not p["country"]:
            continue
        out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name=f"layer.country:{p['name']}", observed_value=p["country"],
                            verification_status=VerificationStatus.UNVERIFIED, source_name="Companies House PSC register", source_url=res["url"], source_type="government_registry",
                            source_reliability=0.95, provider_name="companies_house", access_status=AccessStatus.ACCESSIBLE, direction="upstream",
                            evidence_excerpt=f"{p['name']} ({p['country']}) is a person with significant control of {res['company']}: {p['nature'] or 'control'}"[:300]))
    return out
