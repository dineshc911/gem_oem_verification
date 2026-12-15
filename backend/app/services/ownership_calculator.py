"""Ownership graph (NetworkX): effective ownership by path products, multiple paths summed (each path is a
distinct economic interest), cycle detection, incomplete totals, duplicates. Independent of any LLM.

Ownership is not voting rights, control or board representation; this module computes ownership only.
"""
from __future__ import annotations

from collections import defaultdict

import networkx as nx

from .scoring_engine import norm


def build_graph(form: dict) -> nx.DiGraph:
    """Edge owner -> owned with pct attribute. Node attrs: kind (person/company), country."""
    g = nx.DiGraph()
    app = form["applicant"]["name"]
    g.add_node(norm(app), label=app, kind="applicant", country=form["applicant"].get("country", ""))
    for e in form.get("entities") or []:
        g.add_node(norm(e["name"]), label=e["name"], kind="company", country=e.get("country", ""))
    for h in form.get("holders") or []:
        n = norm(h["name"])
        if n not in g:
            g.add_node(n, label=h["name"], kind=h["kind"], country=h.get("country", ""))
        elif h["kind"] == "person":
            g.nodes[n].update(kind="person", country=h.get("country", ""))
        held = norm(h["heldIn"])
        if held not in g:  # a company that holds shares but was not listed as an entity: it still needs a label
            g.add_node(held, label=h["heldIn"], kind="company", country="")
        if g.has_edge(n, norm(h["heldIn"])):
            g[n][norm(h["heldIn"])]["duplicate"] = True
            continue
        g.add_edge(n, norm(h["heldIn"]), pct=float(h.get("pct") or 0), proof=h.get("proof", "none"))
    return g


def calculate(form: dict) -> dict:
    g = build_graph(form)
    target = norm(form["applicant"]["name"])
    cycles = [[g.nodes[n]["label"] for n in c] for c in nx.simple_cycles(g)]
    duplicates = [{"owner": g.nodes[u]["label"], "owned": g.nodes[v]["label"]} for u, v, d in g.edges(data=True) if d.get("duplicate")]

    # Totals per owned entity
    totals, unresolved = {}, []
    for n in g.nodes:
        incoming = list(g.in_edges(n, data=True))
        if incoming:
            s = sum(d["pct"] for _, _, d in incoming)
            totals[g.nodes[n]["label"]] = {"sum": round(s, 4), "complete": abs(s - 100) <= 0.01, "owners": len(incoming)}
        elif g.nodes[n]["kind"] == "company":
            unresolved.append(g.nodes[n]["label"])  # company node with no recorded owners

    # Effective ownership: product of pct along each simple path owner -> applicant, summed over distinct paths
    effective: dict[str, dict] = defaultdict(lambda: {"effective_pct": 0.0, "paths": []})
    if target in g and not cycles:
        for n in g.nodes:
            if n == target or g.nodes[n]["kind"] != "person":
                continue
            for path in nx.all_simple_paths(g, n, target):
                p = 1.0
                for a, b in zip(path, path[1:], strict=False):
                    p *= g[a][b]["pct"] / 100
                lab = g.nodes[n]["label"]
                effective[lab]["effective_pct"] += p * 100
                effective[lab]["paths"].append({"path": [g.nodes[x]["label"] for x in path], "pct": round(p * 100, 4)})
            effective[g.nodes[n]["label"]]["nationality"] = g.nodes[n].get("country", "")
    out_eff = [{"name": k, "nationality": v.get("nationality", ""), "effective_pct": round(v["effective_pct"], 4), "paths": v["paths"]}
               for k, v in sorted(effective.items(), key=lambda kv: -kv[1]["effective_pct"])]
    return {
        "applicant": form["applicant"]["name"],
        "nodes": [{"id": n, **d} for n, d in g.nodes(data=True)],
        "edges": [{"owner": u, "owned": v, "pct": d["pct"], "proof": d.get("proof")} for u, v, d in g.edges(data=True)],
        "effective_ownership": out_eff,
        "entity_totals": totals,
        "incomplete_totals": [k for k, v in totals.items() if not v["complete"]],
        "unresolved_branches": unresolved,
        "circular_relationships": cycles,
        "duplicate_relationships": duplicates,
        "note": "Ownership percentages only; voting rights, control agreements and board seats are assessed separately.",
    }


# ---------------------------------------------------------------- B1: the ownership graph built from the evidence pool (the facts the tests read)
def evidence_graph(findings: list, canon, is_none, border: set[str], threshold: float = 25.0) -> dict:
    """Nodes: the bidder, each holder / parent / person. Edges: `owns` (pct) and `controls` (board or appointer), each with direction (upstream | downstream relative to
    the bidder), country and sources. Built from usable findings keyed by fact (parent.*, gleif.parent.*, holder.*, layer.*, pn3.*, control.*).
    Fixed rules on top of it: `immediate_parent` (test 2: an upstream owns edge over 50%, or the named parent), `upstream_border` (test 3: land-border entities up the chain,
    combined % where known), `appointer` (test 9: the country of whoever appoints the board)."""
    nodes: dict[str, dict] = {"bidder": {"id": "bidder", "kind": "bidder"}}
    edges: list[dict] = []

    def node(name: str, country: str | None = None) -> str:
        nid = (name or "").strip().lower()
        n = nodes.setdefault(nid, {"id": nid, "label": name, "kind": "entity", "country": None})
        if country and not n.get("country"):
            n["country"] = country
        return nid

    def usable(e) -> bool:
        return e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY") and e.observed_value not in (None, "", [])

    pct: dict[str, float] = {}
    for e in findings:
        if usable(e) and e.field_name.startswith("layer.pct:"):
            try:
                pct[e.field_name.split(":", 1)[1].strip().lower()] = float(str(e.observed_value).replace("%", ""))
            except ValueError:
                pass
    last_parent: str | None = None
    for e in findings:
        if not usable(e):
            continue
        f = e.field_name.split("@", 1)[0]
        src = {"url": e.source_url, "provider": e.provider_name}
        if f in ("parent.name", "gleif.parent.name", "gleif.ultimate_parent.name"):
            last_parent = node(str(e.observed_value))
            edges.append({"from": last_parent, "to": "bidder", "type": "owns", "direction": "upstream", "pct": 100.0 if "wholly" in (e.evidence_excerpt or "").lower() else None,
                          "sources": [src]})
        elif f in ("parent.country", "gleif.parent.country", "gleif.ultimate_parent.country"):
            if is_none(e.observed_value):
                edges.append({"from": None, "to": "bidder", "type": "owns", "direction": "upstream", "pct": 0.0, "none": True, "sources": [src]})
            elif last_parent:
                nodes[last_parent]["country"] = nodes[last_parent].get("country") or canon(e.observed_value)
        elif f.startswith(("layer.country:", "pn3.country")):
            name = f.split(":", 1)[1] if ":" in f else "pn3"
            edges.append({"from": node(name, canon(e.observed_value)), "to": "bidder", "type": "owns", "direction": (e.direction or "").lower() or None,
                          "pct": pct.get(name.strip().lower()), "controls": "control" in (e.evidence_excerpt or "").lower(), "sources": [src]})
        elif f == "control.appointer_country":
            edges.append({"from": node("board appointers", canon(e.observed_value)), "to": "bidder", "type": "controls", "direction": "upstream", "sources": [src]})
    owns_up = [x for x in edges if x["type"] == "owns" and x["direction"] == "upstream" and x.get("from")]
    big = [x for x in owns_up if (x.get("pct") or 0) > 50]
    imm = big[0] if big else (owns_up[0] if owns_up else None)
    none_edge = next((x for x in edges if x.get("none")), None)
    up_border = [x for x in edges if x["direction"] == "upstream" and x.get("from") and nodes[x["from"]].get("country") in border]
    known = [x["pct"] for x in up_border if x.get("pct") is not None]
    combined = round(sum(known), 3) if up_border and len(known) == len(up_border) else None
    control_hit = any(x.get("controls") or x["type"] == "controls" for x in up_border)
    appoint = next((nodes[x["from"]].get("country") for x in edges if x["type"] == "controls" and x.get("from")), None)
    return {
        "nodes": list(nodes.values()), "edges": edges,
        "immediate_parent": ({"name": nodes[imm["from"]]["label"], "country": nodes[imm["from"]].get("country"), "pct": imm.get("pct")} if imm else
                             ({"name": None, "country": "none"} if none_edge else None)),
        "upstream_border": {"entities": [nodes[x["from"]]["label"] for x in up_border], "combined_pct": combined, "control": control_hit,
                            "triggered": bool(up_border) and (control_hit or combined is None or combined > threshold)},
        "appointer": {"country": appoint}, "threshold": threshold,
    }
