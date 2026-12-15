"""Recursive corporate-ownership investigation. Deterministic: BFS with depth/entity limits, duplicate + cycle detection, cached API
calls (client cache) and a request budget (client). Indirect economic ownership = product of held percentages along each path;
distinct paths are summed (each is a separate economic interest). Economic ownership != legal/management control.

Only holders disclosed by Probe42 are traversed (>5% list + holding_entities). Anything not disclosed stays in the unidentified remainder."""
from __future__ import annotations

from collections import deque

from ..clients.probe42_client import Probe42Client, Probe42Error, unwrap
from ..utils.validators import clean_id, is_cin, is_llpin, names_match
from .director_verification import NationalityResolver
from .evidence_service import EvidenceCollector
from .land_border_verification import Policy
from .shareholder_verification import major_holders, related_entities


def _holders_of(body: dict) -> list[dict]:
    """>5% holders, plus holding_entities not already present (by id or name)."""
    hs = major_holders(body)
    seen = {h["id"] for h in hs if h["id"]} | {(h["name"] or "").upper() for h in hs}
    for r in related_entities(body):
        if r["relationship"] != "holding":
            continue
        ident = clean_id(r.get("cin") or r.get("llpin")) or None
        if (ident and ident in seen) or (r["name"] or "").upper() in seen:
            continue
        hs.append({"name": r["name"], "type": {"company": "COMPANY", "llp": "LLP"}.get(r["entity_type"], "OTHER"), "id": ident,
                   "no_of_shares": None, "pct": r["shareholding_pct"], "from": "holding_entities"})
    return hs


async def _resolve_by_name(client: Probe42Client, h: dict, node: dict, ev: EvidenceCollector):
    """Search Entities (API 8). Only a SINGLE exact (normalised) name match is accepted; multiple/no matches are never auto-selected."""
    try:
        r = await client.search_entities(h["name"])
    except Probe42Error as e:
        node["name_search"] = f"{e.kind}: search unavailable"
        return None, h
    data = r.get("data", r) if isinstance(r, dict) else {}
    cands = [c for c in ((data.get("entities") or {}).get("companies") or []) if isinstance(c, dict)]
    exact = [c for c in cands if names_match(c.get("legal_name"), h["name"])]
    node["name_search_candidates"] = [{"legal_name": c.get("legal_name"), "cin": c.get("cin"), "status": c.get("status")} for c in cands[:5]]
    if len(exact) == 1 and is_cin(exact[0].get("cin")):
        cin = clean_id(exact[0]["cin"])
        ev.add("entities", "entities.companies[0].cin", f"{h['name']} -> {cin}", derived=True)
        node["resolved_by_name_search"] = True
        return cin, {**h, "type": "COMPANY", "id": cin}
    node["name_search"] = "no unique exact match: not auto-selected" if cands else "no match found"
    return None, h


async def investigate(client: Probe42Client, root_cin: str, root_name: str, root_body: dict, resolver: NationalityResolver,
                      policy: Policy, ev: EvidenceCollector, max_depth: int, max_entities: int) -> dict:
    nodes: list[dict] = []
    individuals: dict[str, dict] = {}   # key -> aggregated beneficial-owner candidate
    corporates: list[dict] = []
    unresolved: list[dict] = []
    circular: list[dict] = []
    duplicates: list[dict] = []
    limits: list[str] = []
    remainder_pct = 0.0                  # effective % of root held through undisclosed (sub-threshold) holders
    visited: dict[str, dict] = {root_cin: {"name": root_name}}
    investigated = 1
    # queue items: (entity id, name, body, factor, depth, path-of-ids)
    q = deque([(root_cin, root_name, root_body, 1.0, 0, (root_cin,))])
    while q:
        eid, ename, body, factor, depth, path = q.popleft()
        holders = _holders_of(body)
        covered = sum(h["pct"] or 0 for h in holders)
        if covered < 99.99:
            rem = factor * (100 - covered)  # % of the ROOT not individually identified at this level
            remainder_pct += rem
        for h in holders:
            p = h["pct"]
            eff = None if p is None else round(factor * p, 4)
            node = {"parent": eid, "parent_name": ename, "depth": depth + 1, "name": h["name"], "type": h["type"], "id": h["id"],
                    "pct_held_in_parent": p, "effective_pct_of_root": eff}
            if h["type"] == "INDIVIDUAL":
                nat = await resolver.resolve(h["name"], h["id"])
                node.update(nationality=nat["nationality"], nationality_status=nat["status"], resolution="INDIVIDUAL")
                key = h["id"] or (h["name"] or "").upper()
                agg = individuals.setdefault(key, {"name": h["name"], "din": h["id"], "nationality": nat["nationality"], "effective_pct": 0.0,
                                                   "paths": [], "basis": "economic_ownership", "evidence_refs": nat.get("evidence_refs", []),
                                                   "nationality_status": nat["status"]})
                if eff is not None:
                    agg["effective_pct"] = round(agg["effective_pct"] + eff, 4)
                agg["paths"].append({"via": list(path[1:]) + [], "pct": eff})
                nodes.append(node)
                continue
            # corporate-type holder (COMPANY / LLP / OTHER)
            hid = h["id"]
            if hid and hid in path:
                circular.append({"entity": h["name"], "id": hid, "path": list(path)})
                node.update(resolution="CIRCULAR")
                nodes.append(node)
                continue
            if hid and hid in visited:
                duplicates.append({"entity": h["name"], "id": hid, "parent": ename})
                node.update(resolution="DUPLICATE_ALREADY_INVESTIGATED", country_of_incorporation=visited[hid].get("country"))
                nodes.append(node)
                continue
            if depth + 1 > max_depth:
                node.update(resolution="UNRESOLVED", reason=f"maximum ownership depth ({max_depth}) reached")
                unresolved.append({**node})
                nodes.append(node)
                continue
            if investigated >= max_entities:
                if "entity limit" not in " ".join(limits):
                    limits.append(f"maximum entities ({max_entities}) reached; remaining branches left unresolved")
                node.update(resolution="UNRESOLVED", reason="entity investigation limit reached")
                unresolved.append({**node})
                nodes.append(node)
                continue
            if not hid and h["name"] and h["type"] in ("COMPANY", "OTHER"):
                hid, h = await _resolve_by_name(client, h, node, ev)
            if h["type"] == "OTHER" or not hid:
                node.update(resolution="UNRESOLVED", reason="no CIN/LLPIN disclosed (possibly a foreign or non-registered holder): supplementary corporate-registry evidence required")
                unresolved.append({**node})
                nodes.append(node)
                corporates.append({"name": h["name"], "country": None, "effective_pct": eff, "basis": "corporate_shareholder"})
                continue
            try:
                if h["type"] == "COMPANY" and is_cin(hid):
                    sub, meta = unwrap(await client.company_comprehensive(hid))
                    c = sub.get("company") or {}
                    country = "India"  # CIN = Indian MCA registry; derived, see evidence
                    ref = ev.add("companies/{CinOrPan}/comprehensive-details", f"holder[{hid}].company.cin", hid, derived=True)
                    node.update(resolution="INVESTIGATED", legal_name=c.get("legal_name"), status=c.get("efiling_status"), country_of_incorporation=country,
                                evidence_refs=[ref])
                    investigated += 1
                    visited[hid] = {"name": c.get("legal_name") or h["name"], "country": country}
                    corporates.append({"name": c.get("legal_name") or h["name"], "country": country, "effective_pct": eff, "basis": "corporate_shareholder",
                                       "evidence_refs": [ref]})
                    q.append((hid, c.get("legal_name") or h["name"], sub, factor * (p or 0) / 100 if p is not None else 0.0, depth + 1, path + (hid,)))
                    if p is None:
                        node["note"] = "holding percentage not disclosed: effective percentages below this entity are not computed"
                elif h["type"] == "LLP" and is_llpin(hid):
                    sub, meta = unwrap(await client.llp_comprehensive(hid))
                    ref = ev.add("llps/{LlpinOrPan}/comprehensive-details", f"holder[{hid}].llp.llpin", hid, derived=True)
                    investigated += 1
                    visited[hid] = {"name": (sub.get("llp") or {}).get("legal_name") or h["name"], "country": "India"}
                    partners = sub.get("contribution_details")
                    node.update(resolution="PARTIALLY_RESOLVED", legal_name=visited[hid]["name"], country_of_incorporation="India", evidence_refs=[ref],
                                reason="LLP partner contribution is not proof of beneficial ownership or control; UBO needs supporting evidence",
                                partner_contribution_records=partners if isinstance(partners, (list, dict)) else None)
                    corporates.append({"name": visited[hid]["name"], "country": "India", "effective_pct": eff, "basis": "llp_shareholder", "evidence_refs": [ref]})
                    unresolved.append({**node})
                else:
                    node.update(resolution="UNRESOLVED", reason=f"identifier {hid!r} is not a valid {h['type']} identifier")
                    unresolved.append({**node})
            except Probe42Error as e:
                node.update(resolution="UNRESOLVED", reason=f"{e.kind}: Probe42 lookup failed")
                unresolved.append({**node})
            nodes.append(node)

    unresolved_pct = sum(u["effective_pct_of_root"] or 0 for u in unresolved if u.get("resolution") in ("UNRESOLVED", "PARTIALLY_RESOLVED"))
    return {"nodes": nodes, "beneficial_owner_candidates": sorted(individuals.values(), key=lambda x: -x["effective_pct"]),
            "corporate_holders": corporates, "unresolved_branches": unresolved, "circular_ownership": circular, "duplicates": duplicates,
            "limits_reached": limits, "entities_investigated": investigated,
            "unresolved_branch_effective_pct": round(unresolved_pct, 4), "undisclosed_remainder_effective_pct": round(max(0.0, remainder_pct), 4),
            "unverified_ultimate_ownership_pct": round(unresolved_pct + max(0.0, remainder_pct), 4),
            "note": "Effective % = product of held percentages along each path, summed across distinct paths. Economic ownership only; control and voting rights are not computed."}
