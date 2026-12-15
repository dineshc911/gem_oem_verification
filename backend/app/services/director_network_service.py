"""Other directorships (company/LLP associations). Uses the director_network section already in the comprehensive response and calls
the Director Network API (API 7) only for people missing from it (individual shareholders / directors), capped per run.
A directorship does NOT establish shareholding or beneficial ownership."""
from __future__ import annotations

from ..clients.probe42_client import Probe42Client, Probe42Error
from ..utils.validators import clean_id, is_din
from .evidence_service import EvidenceCollector

KEEP_CO = ("cin", "legal_name", "company_status", "active_compliance", "designation", "date_of_appointment", "date_of_cessation")
KEEP_LLP = ("llpin", "legal_name", "status", "designation", "date_of_appointment", "date_of_cessation")


def _norm(entry: dict, source: str, ev: EvidenceCollector) -> dict:
    net = entry.get("network") or {}
    cos = [{k: c.get(k) for k in KEEP_CO} for c in (net.get("companies") or []) if isinstance(c, dict)]
    llps = [{k: c.get(k) for k in KEEP_LLP} for c in (net.get("llps") or []) if isinstance(c, dict)]
    din = clean_id(entry.get("din")) or None
    ref = ev.add("director/network" if source == "director-network-api" else "comprehensive-details", f"director_network[din={din}]",
                 f"{len(cos)} companies, {len(llps)} LLPs")
    return {"name": entry.get("name"), "din": din, "source": source, "companies": cos, "llps": llps, "evidence_refs": [ref],
            "note": "Directorship does not establish shareholding or beneficial ownership."}


def from_comprehensive(body: dict, ev: EvidenceCollector) -> dict[str, dict]:
    dn = body.get("director_network")
    dn = [dn] if isinstance(dn, dict) else dn if isinstance(dn, list) else []
    out = {}
    for e in dn:
        if isinstance(e, dict) and e.get("din"):
            out[clean_id(e["din"])] = _norm(e, "comprehensive-details", ev)
    return out


async def associations(client: Probe42Client, body: dict, wanted: list[tuple[str | None, str | None]], ev: EvidenceCollector,
                       max_calls: int = 10) -> tuple[list[dict], list[str]]:
    """wanted: (name, din) pairs (shareholders first, then directors). Returns (associations, notes)."""
    have = from_comprehensive(body, ev)
    out, notes, calls = [], [], 0
    seen = set()
    for name, din in wanted:
        d = clean_id(din)
        if not is_din(d) or d in seen:
            continue
        seen.add(d)
        if d in have:
            out.append(have[d])
            continue
        if calls >= max_calls:
            notes.append(f"Director Network API call cap ({max_calls}) reached; remaining people not looked up")
            break
        calls += 1
        try:
            r = await client.director_network(d)
            data = r.get("data", r) if isinstance(r, dict) else {}
            ent = data.get("director")
            ent = ent[0] if isinstance(ent, list) and ent else ent
            if isinstance(ent, dict) and clean_id(ent.get("din")) == d:
                out.append(_norm(ent, "director-network-api", ev))
            else:
                notes.append(f"Director Network returned no matching record for DIN of {name}")
        except Probe42Error as e:
            notes.append(f"Director Network unavailable for {name}: {e.kind}")
    return out, notes
