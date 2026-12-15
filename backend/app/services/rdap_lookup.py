"""Domain registration date and registrar for test 23, from RDAP (free, no key): GET https://rdap.org/domain/<domain> (redirects followed).

The registrant is usually redacted: it is never guessed. Called only once the official website is known. 10 s timeout, one retry; failure is a note,
never a failed run.
"""
from __future__ import annotations

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from .field_verification import domain as registrable

log = get_logger("gem.rdap")
BASE = "https://rdap.org/domain/"
TIMEOUT = 10.0


def parse(payload: dict) -> dict:
    """RDAP domain answer -> {registered (ISO date or None), registrar (or None)}."""
    reg = None
    for ev in (payload or {}).get("events") or []:
        if str(ev.get("eventAction")).lower() == "registration" and ev.get("eventDate"):
            reg = str(ev["eventDate"])[:10]
            break
    registrar = None
    for ent in (payload or {}).get("entities") or []:
        if "registrar" in [str(r).lower() for r in ent.get("roles") or []]:
            for item in ((ent.get("vcardArray") or [None, []])[1] or []):
                if item and item[0] == "fn":
                    registrar = item[3]
            registrar = registrar or ((ent.get("publicIds") or [{}])[0].get("identifier"))
            break
    return {"registered": reg, "registrar": registrar}


async def lookup(site: str, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: found | unavailable, url, registered, registrar}. Never raises."""
    dom = registrable(site if "//" in site else "//" + site)
    url = BASE + dom
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True)
    try:
        for attempt in (1, 2):
            try:
                r = await client.get(url)
                r.raise_for_status()
                return {"status": "found", "url": url, "domain": dom, **parse(r.json())}
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("rdap request failed (attempt %s): %s", attempt, type(exc).__name__)
        return {"status": "unavailable", "url": url, "domain": dom}
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, app_id: str, run_id: str) -> list[Evidence]:
    if res.get("status") != "found" or not res.get("registered"):
        return []
    note = f"Domain {res['domain']} registered {res['registered']}" + (f" via {res['registrar']}" if res.get("registrar") else "") + ". The registrant is not used (often redacted)."
    return [Evidence(application_id=app_id, verification_run_id=run_id, agent_name="digital", field_name="website.domain_registered", observed_value=res["registered"],
                     verification_status=VerificationStatus.UNVERIFIED, source_name="RDAP", source_url=res["url"], source_type="domain_registry", source_reliability=0.8,
                     evidence_excerpt=note[:300], access_status=AccessStatus.ACCESSIBLE, provider_name="rdap", reason="RDAP (free); read by code.")]
