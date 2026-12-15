"""GLEIF lookup by CIN (free API, no key, no model): legal name, legal and headquarters address, entity status, LEI, jurisdiction, and the direct and
ultimate parent (their legal name and legal-address country) for tests 1, 2, 3, 15, 16 and 18. Findings are GOVERNMENT class (provider "gleif").

    GET https://api.gleif.org/api/v1/lei-records?filter[entity.registeredAs]=<CIN>

No LEI is a note, never a failure. A parent "reporting exception" only means the parent was not reported: it is NOT proof that there is no parent.
HTTP: 10 s timeout, one retry. Nothing here names a company.
"""
from __future__ import annotations

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger

log = get_logger("gem.gleif")
API = "https://api.gleif.org/api/v1/lei-records"
TIMEOUT = 10.0


def api_url(cin: str) -> str:
    return f"{API}?filter[entity.registeredAs]={cin}"


def _addr(a: dict | None) -> str:
    a = a or {}
    parts = [*(a.get("addressLines") or []), a.get("city"), a.get("region"), a.get("postalCode"), a.get("country")]
    return ", ".join(str(p) for p in parts if p)


def _rel_link(rel: dict | None, key: str) -> str | None:
    return ((rel or {}).get("links") or {}).get(key)


def parse_record(payload: dict) -> dict | None:
    """The first lei-record of a search answer -> flat facts; None when the CIN has no LEI."""
    data = (payload or {}).get("data") or []
    if not data:
        return None
    rec = data[0]
    attr = rec.get("attributes") or {}
    ent = attr.get("entity") or {}
    rels = rec.get("relationships") or {}
    dp, up = rels.get("direct-parent") or {}, rels.get("ultimate-parent") or {}
    return {"lei": attr.get("lei") or rec.get("id"), "legal_name": (ent.get("legalName") or {}).get("name"), "legal_address": _addr(ent.get("legalAddress")),
            "legal_country": (ent.get("legalAddress") or {}).get("country"), "hq_address": _addr(ent.get("headquartersAddress")),
            "hq_country": (ent.get("headquartersAddress") or {}).get("country"), "entity_status": ent.get("status"),
            "registration_status": (attr.get("registration") or {}).get("status"), "jurisdiction": ent.get("jurisdiction"), "registered_as": ent.get("registeredAs"),
            "direct_parent_url": _rel_link(dp, "lei-record"), "ultimate_parent_url": _rel_link(up, "lei-record"),
            "direct_parent_exception": _rel_link(dp, "reporting-exception"), "ultimate_parent_exception": _rel_link(up, "reporting-exception")}


def parse_parent(payload: dict) -> dict | None:
    """A parent's lei-record answer (a single record, or a list) -> name, country, LEI."""
    data = (payload or {}).get("data")
    rec = data[0] if isinstance(data, list) and data else data
    if not isinstance(rec, dict):
        return None
    ent = (rec.get("attributes") or {}).get("entity") or {}
    return {"lei": (rec.get("attributes") or {}).get("lei") or rec.get("id"), "name": (ent.get("legalName") or {}).get("name"),
            "country": (ent.get("legalAddress") or {}).get("country"), "address": _addr(ent.get("legalAddress"))}


async def _get(client: httpx.AsyncClient, url: str) -> dict | None:
    for attempt in (1, 2):  # one retry
        try:
            r = await client.get(url, headers={"Accept": "application/vnd.api+json"})
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("gleif request failed (attempt %s): %s", attempt, type(exc).__name__)
    return None


async def lookup(cin: str, client: httpx.AsyncClient | None = None) -> dict:
    """-> {status: found | no_lei | unavailable, url, record, direct_parent, ultimate_parent}. Never raises."""
    url = api_url(cin)
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True)
    try:
        payload = await _get(client, url)
        if payload is None:
            return {"status": "unavailable", "url": url}
        rec = parse_record(payload)
        if rec is None:
            return {"status": "no_lei", "url": url}
        out = {"status": "found", "url": url, "record": rec, "direct_parent": None, "ultimate_parent": None}
        for key in ("direct_parent", "ultimate_parent"):
            purl = rec.get(f"{key}_url")
            if purl:
                got = await _get(client, purl)
                out[key] = parse_parent(got) if got else None
                out[f"{key}_url"] = purl
        return out
    finally:
        if own:
            await client.aclose()


def to_evidence(res: dict, cin: str, app_id: str, run_id: str) -> list[Evidence]:
    """GOVERNMENT-class findings. 'no LEI' is recorded as a note; 'unavailable' emits nothing (it must not count as 'CIN not found')."""
    out: list[Evidence] = []
    url = res.get("url")

    def add(field: str, value, excerpt: str, src_url: str | None = None, access=AccessStatus.ACCESSIBLE) -> None:
        if value in (None, ""):
            return
        out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="registry", field_name=field, observed_value=value,
                            verification_status=VerificationStatus.UNVERIFIED, source_name="GLEIF", source_url=src_url or url, source_type="gleif",
                            source_reliability=0.95, evidence_excerpt=excerpt[:300], access_status=access, provider_name="gleif",
                            reason="GLEIF API (free, no key); read by code, not by a model."))

    if res.get("status") == "no_lei":
        add("gleif.lookup", "no_lei", f"GLEIF has no LEI registered for CIN {cin}: no GLEIF facts (not a failure).")
        return out
    if res.get("status") != "found":
        return out
    r = res["record"]
    add("gleif.lookup", "found", f"GLEIF record for CIN {cin}: LEI {r['lei']}.")
    add("gleif.lei", r["lei"], "LEI of the entity.")
    add("gleif.legal_name", r["legal_name"], f"Legal name on GLEIF: {r['legal_name']}.")
    add("gleif.address", r["legal_address"], "Legal address on GLEIF.")
    add("gleif.hq_address", r["hq_address"], "Headquarters address on GLEIF.")
    add("gleif.jurisdiction", r["jurisdiction"], f"Legal jurisdiction {r['jurisdiction']}; legal address country {r['legal_country']}.")
    add("gleif.status", f"LEI entity status: {r['entity_status']}" if r.get("entity_status") else None, "Entity status on GLEIF.")
    for key, name in (("direct_parent", "gleif.parent"), ("ultimate_parent", "gleif.ultimate_parent")):
        p, purl = res.get(key), res.get(f"{key}_url")
        if p:
            add(f"{name}.name", p["name"], f"{key.replace('_', ' ')} on GLEIF: {p['name']}.", purl)
            add(f"{name}.country", p["country"], f"{key.replace('_', ' ')} {p['name']}, legal address country {p['country']}.", purl)
        elif r.get(f"{key}_exception"):
            add(f"{name}.exception", "reporting exception", f"GLEIF has a reporting exception for the {key.replace('_', ' ')}: the parent was not reported. "
                "This is NOT proof of no parent.", r.get(f"{key}_exception"))
    return out
