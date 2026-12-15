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
