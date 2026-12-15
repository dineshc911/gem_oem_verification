"""Deterministic T1-T8 scorecard (Python port of the prototype engine.js, per the scorecard document).

No LLM is involved. Weights, thresholds and limits come from config/weightage.json.
Input is the prototype form shape: applicant, entities, holders, docs, profile, mca.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

EPS = 1e-9
RESULTS = ("ok", "fail", "gap", "na")


def load_weightage(path: str | Path) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_weightage(cfg)
    return cfg


def validate_weightage(cfg: dict) -> None:
    for role, w in cfg["weights"].items():
        if sum(w.values()) != 100:
            raise ValueError(f"weights for {role} must sum to 100, got {sum(w.values())}")
    if abs(sum(cfg["confidence_parts"].values()) - 1.0) > 1e-6:
        raise ValueError("confidence_parts must sum to 1.0")
    t = cfg["thresholds"]
    if not 0 <= t["review_min"] <= t["clear_min"] <= 100:
        raise ValueError("thresholds must satisfy 0 <= review_min <= clear_min <= 100")


def norm(s: Any) -> str:
    s = str(s or "").lower().replace("&", " and ")
    s = re.sub(r"\bpvt\b", "private", s)
    s = re.sub(r"\bltd\b", "limited", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def pct(n: float) -> str:
    r = round(n * 10) / 10
    return (f"{r:.1f}".rstrip("0").rstrip(".")) + "%"


def clamp(n: float) -> float:
    return max(0.0, min(100.0, n))


def uniq(a: list) -> list:
    return list(dict.fromkeys(a))


def rnd(x: float) -> int:
    """JS-style Math.round (half up) for consistent rounding."""
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


TITLES = {
    "T1": ("12(a)", "Is the company registered in a border country?"),
    "T2": ("12(b)", "Is the company owned by a border-country firm?"),
    "T3": ("12(c)", "Do border-country firms or people control the company?"),
    "T4": ("12(d), 13", "Does someone from a border country really own the company?"),
    "T5": ("12(e), 14", "Is the seller only a middleman for a border-country company?"),
    "T6": ("12(f)", "Are any owners or directors citizens of a border country?"),
    "T7": ("12(g)", "Is a border-country firm part of the joint group?"),
    "T8": ("20", "Does the seller hold the government registration it needs?"),
}
NEED_REG = "Needs a valid DPIIT registration."
PROOF_LABEL = {
    "verified": "Verified from official record",
    "passport": "ID or document copy attached",
    "declaration": "Declaration only",
    "none": "No proof",
}


class Scorer:
    def __init__(self, cfg: dict, today: date | None = None):
        self.cfg = cfg
        self.lb = set(cfg["border_countries"])
        self.ev = cfg["evidence_ladder"]
        self.today = (today or date.today()).isoformat()

    def is_lb(self, c: str) -> bool:
        return c in self.lb

    # ------------------------------------------------------------------ helpers
    def dir_stats(self, e: dict) -> dict:
        ds = e.get("directors") or []
        n = len(ds)
        lb = [x for x in ds if self.is_lb(x.get("nationality", ""))]
        unk = [x for x in ds if not x.get("nationality")]
        non_ind = sum(1 for x in lb if x.get("kind") != "Independent")
        ind = sum(1 for x in lb if x.get("kind") == "Independent")
        return {
            "n": n, "lb": len(lb), "unk": len(unk), "nonInd": non_ind, "ind": ind,
            "c1": non_ind / n * 100 if n else 0, "c2": ind / n * 100 if n else 0,
            "c3": len(lb) / n * 100 if n else 0,
        }

    # ------------------------------------------------------------------ main
    def analyze(self, d: dict, no_record: bool = False) -> dict:  # noqa: C901 - mirrors the reference engine
        cfg, ev = self.cfg, self.ev
        A = d["applicant"]
        role = A.get("role", "OEM")
        weights = cfg["weights"][role]
        ents = [{"name": A["name"], "country": A.get("country", ""), "proof": A.get("countryProof", "none"),
                 "directors": A.get("directors") or []}]
        for e in d.get("entities") or []:
            ents.append({"name": e["name"], "country": e.get("country", ""), "proof": e.get("proof", "none"),
                         "directors": e.get("directors") or []})
        by_name = {norm(e["name"]): e for e in ents}
        holders_by: dict[str, list] = {}
        for h in d.get("holders") or []:
            holders_by.setdefault(norm(h["heldIn"]), []).append(h)
        lim = cfg["ownership_limits"]
        thr = lim["company_llp"] if A.get("type") in ("Company", "LLP") else lim["partnership_trust_association"]
        dl = cfg["director_limits"]

        totals = []
        for e in ents:
            hs = holders_by.get(norm(e["name"]), [])
            totals.append({"name": e["name"], "count": len(hs), "sum": sum(float(h.get("pct") or 0) for h in hs)})

        persons: dict[str, dict] = {}
        companies: list[dict] = []
        unresolved: list[dict] = []
        cycles: list[str] = []

        def walk(name: str, mult: float, level: int, seen: set) -> None:
            for h in holders_by.get(norm(name), []):
                eff = mult * float(h.get("pct") or 0) / 100
                if h.get("kind") == "person":
                    key = norm(h["name"]) + "|" + (h.get("country") or "")
                    p = persons.setdefault(key, {"name": h["name"], "nationality": h.get("country") or "",
                                                 "proof": h.get("proof", "none"), "eff": 0.0, "via": [], "level": level})
                    p["eff"] += eff
                    p["via"].append(name)
                    p["level"] = min(p["level"], level)
                    if ev.get(h.get("proof", "none"), 0) < ev.get(p["proof"], 0):
                        p["proof"] = h.get("proof", "none")
                else:
                    e = by_name.get(norm(h["name"]))
                    companies.append({"name": h["name"], "country": e["country"] if e else (h.get("country") or ""),
                                      "eff": eff, "level": level, "hasRecord": bool(e),
                                      "proof": e["proof"] if e else h.get("proof"),
                                      "holders": len(holders_by.get(norm(h["name"]), []))})
                    if e and norm(h["name"]) in seen:
                        cycles.append(h["name"])
                    elif e:
                        walk(h["name"], eff, level + 1, seen | {norm(h["name"])})
                    else:
                        unresolved.append({"name": h["name"], "eff": eff})

        walk(A["name"], 100.0, 1, {norm(A["name"])})
        pers = list(persons.values())

        def build_tree(name: str, mult: float, level: int, seen: set) -> list:
            out = []
            for h in holders_by.get(norm(name), []):
                eff = mult * float(h.get("pct") or 0) / 100
                n = {"name": h["name"], "kind": h.get("kind"), "pct": float(h.get("pct") or 0), "eff": eff,
                     "proof": h.get("proof"), "country": h.get("country"), "level": level, "children": []}
                if h.get("kind") == "company":
                    e = by_name.get(norm(h["name"]))
                    n["country"] = e["country"] if e else h.get("country") or ""
                    n["hasRecord"] = bool(e)
                    if e:
                        n["proof"] = e["proof"]
                        if norm(h["name"]) not in seen:
                            n["children"] = build_tree(h["name"], eff, level + 1, seen | {norm(h["name"])})
                out.append(n)
            return out

        tree = {"name": A["name"], "kind": "applicant", "country": A.get("country"), "eff": 100, "pct": 100,
                "children": build_tree(A["name"], 100.0, 2, {norm(A["name"])})}

        all_dirs = [{"entity": e["name"], **x} for e in ents for x in e["directors"]]

        # ---------------- form checks ----------------
        checks: list[dict] = []

        def add(level: str, title: str, detail: str) -> None:
            checks.append({"level": level, "title": title, "detail": detail})

        for t in totals:
            if not t["count"]:
                add("warn", f"No owners listed for {t['name']}", "The owner list stops here.")
            elif abs(t["sum"] - 100) > 0.01:
                add("error", f"The shares of {t['name']} add up to {pct(t['sum'])}", "They should add up to 100%.")
            else:
                add("ok", f"The shares of {t['name']} add up to 100%", f"{t['count']} owner(s) listed.")
        for u in unresolved:
            add("error", f"No details for {u['name']}", f"It owns about {pct(u['eff'])}, but its owners are not listed.")
        for c in cycles:
            add("error", f"Circular ownership detected at {c}", "The ownership chain loops back on itself.")
        miss_nat = [p for p in pers if p["eff"] >= 5 and (not p["nationality"] or p["proof"] == "none")]
        miss_dir = [x for x in all_dirs if not x.get("nationality") or x.get("proof") == "none"]
        if miss_nat or miss_dir:
            add("error", "Nationality or proof is missing",
                ", ".join([f"{p['name']} (owns {pct(p['eff'])})" for p in miss_nat]
                          + [f"{x['name']} (director of {x['entity']})" for x in miss_dir]) + ".")
        else:
            add("ok", "Nationality and proof are given for everyone", "Every owner with 5%+ and every director.")

        cons_pen = 0
        prof, mca = d.get("profile") or {}, d.get("mca") or {}
        pan, gstin, cin = A.get("pan", ""), A.get("gstin", ""), A.get("cin", "")
        if not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", pan or "") or len(gstin) != 15 or len(cin) != 21:
            add("warn", "PAN, GSTIN or CIN looks wrong", "PAN 10, GSTIN 15, CIN 21 characters.")
        if gstin and pan and gstin[2:12] != pan:
            add("error", "The GSTIN does not contain the PAN", "Characters 3-12 of a GSTIN should be the PAN.")
            cons_pen += 15
        if prof:
            if norm(A["name"]) != norm(prof.get("name")):
                add("warn", "The name is different in the GeM profile", f"Form: {A['name']}. Profile: {prof.get('name')}.")
                cons_pen += 15
            else:
                add("ok", "The name matches the GeM profile", prof.get("name", ""))
            if pan != prof.get("pan"):
                add("error", "The PAN is different in the GeM profile", f"Form: {pan}. Profile: {prof.get('pan')}.")
                cons_pen += 30
            if gstin != prof.get("gstin"):
                add("error", "The GSTIN is different in the GeM profile", f"Form: {gstin}. Profile: {prof.get('gstin')}.")
                cons_pen += 20
        mca_name = bool(mca) and norm(mca.get("legalName")) == norm(A["name"])
        mca_ok = False
        if mca:
            if not mca_name:
                add("warn", "The name is different in the MCA record", f"MCA: {mca.get('legalName')}.")
                cons_pen += 20
            if mca.get("status") != "Active":
                add("error", f"The MCA record says the company is {mca.get('status')}", "The company should be active.")
                cons_pen += 30
            if mca.get("country") != A.get("country"):
                add("error", "The country is different in the MCA record", f"MCA says {mca.get('country')}.")
                cons_pen += 40
            mca_ok = mca_name and mca.get("country") == A.get("country")
            if mca_ok and mca.get("status") == "Active":
                add("ok", "The MCA record is active and matches", f"{mca.get('legalName')}, {mca.get('country')}.")
            if mca.get("directorCount") is not None and len(A.get("directors") or []) != mca["directorCount"]:
                add("warn", "The number of directors is different from MCA",
                    f"Form: {len(A.get('directors') or [])}. MCA: {mca['directorCount']}.")
                cons_pen += 10

        docs = d.get("docs") or {}
        dpiit = docs.get("dpiit") or {}
        doc_pen = 0
        lb_any_dir = any(self.is_lb(x.get("nationality", "")) for x in all_dirs)
        if not docs.get("ann1"):
            add("error", "Annexure I form is missing", "Needed in every application.")
            doc_pen += 25
        if not docs.get("ann2"):
            add("error", "Annexure II form is missing", "Lists the owners and directors.")
            doc_pen += 25
        if docs.get("signatory") == "none":
            add("error", "We cannot see who signed the forms", "Director on stamp paper, or an auditor.")
            doc_pen += 25
        if lb_any_dir and not docs.get("annV"):
            add("warn", "Annexure V(a) form is missing", "A border-country director is listed.")
            doc_pen += 15
        if role == "Reseller" and not docs.get("maf"):
            add("warn", "OEM permission letter (MAF) is missing", "A reseller needs the OEM's written permission.")
            doc_pen += 20
        if dpiit.get("has") and (not dpiit.get("number") or not dpiit.get("validTo")):
            add("warn", "DPIIT registration details are incomplete", "Give the number and valid-till date.")
        if docs.get("agreements") == "not_declared":
            add("warn", "It is not said whether any agreement gives control", "For example a voting agreement.")

        cons, docq = clamp(100 - cons_pen), clamp(100 - doc_pen)
        if no_record:  # no registry or tax record exists to agree with, so the form cannot be called consistent
            cons = 0

        # ---------------- evidence/chain components ----------------
        eff_total = sum(p["eff"] for p in pers) + sum(u["eff"] for u in unresolved)
        ev_holders = (sum(p["eff"] * ev.get(p["proof"], 0) for p in pers) / eff_total) if eff_total else 0
        ev_entities = sum(ev.get(e["proof"], 0) for e in ents) / len(ents)
        ev_directors = (sum(ev.get(x.get("proof", "none"), 0) for x in all_dirs) / len(all_dirs)) if all_dirs else 0
        ev_persons = (ev_holders + ev_directors) / 2 if all_dirs else ev_holders
        resolved = sum(p["eff"] for p in pers)
        bad_totals = sum(1 for t in totals if t["count"] and abs(t["sum"] - 100) > 0.01)
        chain = clamp(min(100, resolved) - 10 * bad_totals - (20 if cycles else 0))
        if no_record:  # the owner chain is only what the form declares
            chain = chain * 0.5
        cp = cfg["confidence_parts"]
        mult = cfg["cannot_confirm_multiplier"]

        def mk(tid, result, e_, ch, reason, evidence=None, gap=None, action=None, nodes=None):
            if no_record and result == "ok":  # nothing public backs the form, so the rule cannot be confirmed
                result, gap = "gap", gap or "No public record confirms this from the form alone."
            parts = {"ev": clamp(e_), "chain": clamp(ch), "cons": cons, "doc": docq}
            conf = None
            if result != "na":
                conf = rnd(cp["evidence"] * parts["ev"] + cp["chain"] * parts["chain"]
                           + cp["consistency"] * parts["cons"] + cp["documents"] * parts["doc"])
                if result == "gap":
                    conf = rnd(conf * mult)
            acts = action if isinstance(action, list) else [action or "Nothing to do."]
            return {"id": tid, "clause": TITLES[tid][0], "title": TITLES[tid][1], "result": result, "conf": conf,
                    "parts": parts, "reason": reason, "evidence": evidence or [], "gap": gap,
                    "actions": acts, "nodes": [norm(n) for n in (nodes or [])], "weight": weights[tid], "share": None}

        # T1
        country = A.get("country", "")
        if not country:
            t1 = mk("T1", "gap", 40, 100, "The country of registration is not given.", gap="Country of registration is missing.",
                    action="Ask for the country where the company is registered.", nodes=[A["name"]])
        elif self.is_lb(country):
            t1 = mk("T1", "fail", 95 if mca_ok else 70, 100, f"{A['name']} is registered in {country}, a border country.",
                    [f"Form: registered in {country}."], action=NEED_REG, nodes=[A["name"]])
        else:
            t1 = mk("T1", "ok", 95 if mca_ok else (70 if cin else 40), 100,
                    f"{A['name']} is registered in {country}." + (" The MCA record says the same." if mca_ok else " The MCA record does not fully match."),
                    [f"Form: registered in {country}."] + ([f"MCA record: {mca.get('legalName')}, {mca.get('country')}, {mca.get('status')}."] if mca else []),
                    nodes=[A["name"]])

        # T2
        sub_pct = cfg["subsidiary_threshold_pct"]
        subs = [c for c in companies if self.is_lb(c["country"]) and c["eff"] > sub_pct]
        no_country = [c for c in companies if not c["country"]]
        lb_mid = [c for c in companies if self.is_lb(c["country"]) and thr < c["eff"] <= sub_pct]
        if subs:
            t2 = mk("T2", "fail", ev_entities, chain, " ".join(f"{c['name']} ({c['country']}) owns about {pct(c['eff'])}, more than half. So this company is its subsidiary." for c in subs),
                    [f"Owner list (Annexure II): {c['name']} owns about {pct(c['eff'])}." for c in subs], action=NEED_REG, nodes=[c["name"] for c in subs])
        elif no_country:
            names = ", ".join(c["name"] for c in no_country)
            t2 = mk("T2", "gap", ev_entities, chain, f"We do not know the country of {names}.", gap=f"Country is missing for {names}.",
                    action="Ask for the country where each owner company is registered.", nodes=[c["name"] for c in no_country])
        elif not totals[0]["count"]:  # no owner is known at all: "no border-country owner" would be a pass on no information
            t2 = mk("T2", "gap", ev_entities, chain, "No owners are listed for the applicant, so we cannot tell whether a company owns it.",
                    gap="The owners of the applicant are not known.", action="Ask for the owners of the applicant.", nodes=[A["name"]])
        else:
            t2 = mk("T2", "ok", ev_entities, chain,
                    ("No border-country firm owns more than half of this company." + (" " + ", ".join(c["name"] for c in lb_mid) + " owns a smaller share, checked in T3." if lb_mid else "")) if companies else "No company is listed as an owner.",
                    [f"Owner list (Annexure II): {c['name']} ({c['country']}) owns about {pct(c['eff'])}." for c in companies], nodes=[c["name"] for c in lb_mid])

        # T3
        t3fail, t3gap, t3nodes, t3ev, a3, dir_notes = [], [], [], [], [], []
        for c in companies:
            if self.is_lb(c["country"]) and c["eff"] > thr:
                t3fail.append(f"{c['name']} is registered in {c['country']} and owns about {pct(c['eff'])}. The limit is {thr}%.")
                t3nodes.append(c["name"])
                t3ev.append(f"Owner list (Annexure II): {c['name']} owns about {pct(c['eff'])}.")
        for e in ents:
            st = self.dir_stats(e)
            if not st["n"]:
                t3gap.append(f"We do not have the list of directors of {e['name']}.")
                a3.append(f"Ask for the list of directors of {e['name']} with nationality and proof.")
                t3nodes.append(e["name"])
                continue
            t3ev.append(f"Directors of {e['name']}: {st['n']} in total, {st['lb']} from border countries.")
            if st["unk"]:
                t3gap.append(f"The nationality of {st['unk']} director(s) of {e['name']} is missing.")
                a3.append(f"Ask for the nationality of every director of {e['name']}.")
                t3nodes.append(e["name"])
            c1f, c2f = st["c1"] > dl["non_independent_max"], st["c2"] >= dl["independent_below"]
            if c1f:
                t3fail.append(f"{e['name']}: {st['nonInd']} of {st['n']} directors ({pct(st['c1'])}) are non-independent and from a border country. At most {dl['non_independent_max']}% allowed.")
                t3nodes.append(e["name"])
            if c2f:
                t3fail.append(f"{e['name']}: {st['ind']} of {st['n']} directors ({pct(st['c2'])}) are independent border-country directors. Must be below {dl['independent_below']}%.")
                t3nodes.append(e["name"])
            if st["c3"] >= dl["all_below"] and not c1f and not c2f:
                t3fail.append(f"{e['name']}: {st['lb']} of {st['n']} directors ({pct(st['c3'])}) are from a border country. Must be below {dl['all_below']}%.")
                t3nodes.append(e["name"])
            if st["lb"] and not c1f and not c2f and st["c3"] < dl["all_below"]:
                dir_notes.append(f"{e['name']} has {st['lb']} border-country director(s) of {st['n']} ({pct(st['c3'])}), within the limit.")
        ev3 = (ev_entities + ev_directors) / 2
        if t3fail:
            t3 = mk("T3", "fail", ev3, chain, " ".join(t3fail), t3ev, action=NEED_REG, nodes=t3nodes)
        elif t3gap:
            t3 = mk("T3", "gap", ev3, chain, " ".join(t3gap + dir_notes), t3ev, " ".join(t3gap), a3, t3nodes)
        else:
            t3 = mk("T3", "ok", ev3, chain, "Every company in the chain is within the director limits (25/50/50). " + " ".join(dir_notes),
                    t3ev, action="Keep the Annexure V(a) form on file." if dir_notes else None, nodes=t3nodes if dir_notes else [])

        # T4
        big = [p for p in pers if p["eff"] > thr + EPS]
        f4, g4, n4, e4, a4 = [], [], [], [], []

        def via(p):
            return f" through {', '.join(uniq(p['via']))}" if p["level"] > 1 else ""

        for p in big:
            e4.append(f"Owner list (Annexure II): {p['name']} really owns {pct(p['eff'])}{via(p)}. Nationality: {p['nationality'] or 'not given'}. Proof: {PROOF_LABEL.get(p['proof'], p['proof'])}.")
            if self.is_lb(p["nationality"]):
                f4.append(f"{p['name']} ({p['nationality']}) really owns {pct(p['eff'])}{via(p)}. The limit is {thr}%.")
                n4.append(p["name"])
            elif not p["nationality"] or p["proof"] == "none":
                g4.append(f"We cannot confirm the nationality of {p['name']}, who really owns {pct(p['eff'])}{via(p)}.")
                a4.append(f"Ask for proof of nationality of {p['name']}.")
                n4.append(p["name"])
        for u in unresolved:
            if u["eff"] > thr:
                g4.append(f"We cannot see who owns {u['name']} ({pct(u['eff'])}). The owner list stops there.")
                a4.append(f"Ask for the owners of {u['name']}.")
                n4.append(u["name"])
        for c in companies:
            if c["hasRecord"] and not c["holders"] and c["eff"] > thr:
                g4.append(f"The owners of {c['name']} ({pct(c['eff'])}) are not listed.")
                a4.append(f"Ask for the owners of {c['name']}.")
                n4.append(c["name"])
        for t in totals:
            if t["count"] and abs(t["sum"] - 100) > 0.01:
                g4.append(f"The shares of {t['name']} add up to {pct(t['sum'])}, not 100%.")
                a4.append(f"Correct the shares of {t['name']} so they add up to 100%.")
                n4.append(t["name"])
        for c in cycles:
            g4.append(f"Circular ownership at {c} makes the chain unresolved.")
            a4.append(f"Ask for a corrected ownership chain involving {c}.")
        if not totals[0]["count"]:
            g4.append("No owners are listed for the applicant.")
            a4.append("Ask for the owners of the applicant.")
        if docs.get("agreements") == "yes":
            f4.append("An agreement with a border-country person gives them control, even without shares.")
        elif docs.get("agreements") == "not_declared":
            g4.append("It is not said whether any agreement, such as a voting agreement, gives someone control.")
            a4.append("Ask whether any shareholder or voting agreement gives control to anyone.")
        if f4:
            t4 = mk("T4", "fail", ev_holders, chain, " ".join(f4), e4, action=NEED_REG, nodes=n4)
        elif g4:
            t4 = mk("T4", "gap", ev_holders, chain, " ".join(g4), e4, g4[0], a4, n4)
        else:
            t4 = mk("T4", "ok", ev_holders, chain,
                    ("Everyone who really owns more than %s%% is shown as not from a border country: " % thr + ", ".join(f"{p['name']} ({p['nationality']}, {pct(p['eff'])})" for p in big) + ".") if big
                    else f"Nobody owns more than {thr}%, so the top manager counts as the real owner. Directors are checked in T3.", e4)

        # T5
        src = docs.get("source")
        sdoc = 80 if docs.get("sourceDoc") else 45
        if src == "finished_lb":
            t5 = mk("T5", "fail", sdoc, 100, "The seller buys finished goods from a border-country company and resells them. The rule treats this as an agent.",
                    ["Form: finished goods come from a border-country company."], action=NEED_REG, nodes=[A["name"]])
        elif src == "rawmat":
            t5 = mk("T5", "ok", sdoc, 100, "Parts or raw material only from a border country; own goods are made. Allowed.",
                    ["Form: parts or raw material only."], action="Keep the purchase records on file.")
        elif not src:  # nothing declared and no open-source page showing own manufacture: not a pass
            t5 = mk("T5", "gap", sdoc, 100, "Where the goods come from is not stated, and no page shows that the company makes its own goods.",
                    gap="Source of the goods is unknown.", action="Ask whether the goods are made by the seller or bought finished.", nodes=[A["name"]])
        else:
            t5 = mk("T5", "ok", sdoc, 100, "The seller does not buy finished goods from a border-country company.",
                    ["Form: " + ("the company makes the goods itself." if src == "own" else "goods come from other countries.")])

        # T6
        lb_owners = [p for p in pers if self.is_lb(p["nationality"])]
        lb_dirs = [x for x in all_dirs if self.is_lb(x.get("nationality", ""))]
        lb_people = uniq([p["name"] for p in lb_owners] + [x["name"] for x in lb_dirs])
        unk_people = uniq([p["name"] for p in pers if p["eff"] >= 5 and (not p["nationality"] or p["proof"] == "none")]
                          + [x["name"] for x in all_dirs if not x.get("nationality") or x.get("proof") == "none"])
        verb = "are" if len(lb_people) > 1 else "is"
        if A.get("type") == "Partnership" and lb_owners:
            t6 = mk("T6", "fail", ev_persons, chain, "A partner is a border-country citizen: " + ", ".join(f"{p['name']} ({p['nationality']})" for p in lb_owners) + ".",
                    action=NEED_REG, nodes=[p["name"] for p in lb_owners])
        elif lb_people and (t3["result"] == "fail" or t4["result"] == "fail"):
            t6 = mk("T6", "fail", ev_persons, chain, f"{', '.join(lb_people)} {verb} from a border country, linked as owner or director, and the limits are crossed.",
                    [f"{n}: from a border country." for n in lb_people], action=NEED_REG, nodes=lb_people)
        elif unk_people:
            acts = [f"Ask for proof of nationality of {n}." for n in unk_people] + (["Ask for the Annexure V(a) form."] if lb_people and not docs.get("annV") else [])
            t6 = mk("T6", "gap", ev_persons, chain, f"Proof of nationality is missing for {', '.join(unk_people)}.",
                    gap=f"Proof of nationality is missing for {', '.join(unk_people)}.", action=acts, nodes=unk_people)
        elif lb_people and not docs.get("annV"):
            t6 = mk("T6", "gap", ev_persons, chain, f"{', '.join(lb_people)} {verb} from a border country, within the limit, but Annexure V(a) is missing.",
                    gap="Annexure V(a) form is missing.", action=["Ask for the Annexure V(a) form."], nodes=lb_people)
        elif not pers and not all_dirs:  # nobody is known: "nobody is from a border country" would be a pass on no information
            t6 = mk("T6", "gap", ev_persons, chain, "No owners or directors are known, so their citizenship cannot be checked.",
                    gap="Owners and directors are not known.", action=["Ask for the owners and directors with proof of nationality."], nodes=[A["name"]])
        else:
            t6 = mk("T6", "ok", ev_persons, chain,
                    (f"{', '.join(lb_people)} {verb} from a border country, within the limit, with Annexure V(a) on file." if lb_people else "No owner or director is shown as a citizen of a border country."))

        # T7
        cons_decl = docs.get("consortium", "na")
        if cons_decl == "na":
            t7 = mk("T7", "na", 0, 0, "The seller is not part of a joint group.")
        elif cons_decl == "unknown":
            t7 = mk("T7", "gap", 40, 100, "No page was found that shows whether the seller is in a joint venture or consortium, or who its partners are.",
                    gap="Joint-venture partners are not known.", action="Ask whether the seller bids in a consortium or joint venture, and for the partners' countries.", nodes=[A["name"]])
        elif cons_decl == "yes":
            t7 = mk("T7", "fail", 55, 100, "A member of the joint group is from a border country.", ["Form: a member is from a border country."], action=NEED_REG, nodes=[A["name"]])
        else:
            t7 = mk("T7", "ok", 55, 100, "The joint group has no border-country member, as stated in the form.", ["Form only."], action="Ask for the member details if the bid goes ahead.")

        # T8
        prior = [t1, t2, t3, t4, t5, t6, t7]
        any_fail = any(t["result"] == "fail" for t in prior)
        any_gap = any(t["result"] == "gap" for t in prior)
        reg_valid = bool(dpiit.get("has") and dpiit.get("number") and dpiit.get("validTo") and dpiit["validTo"] >= self.today)
        if any_fail:
            if reg_valid:
                t8 = mk("T8", "ok", 60, 100, f"A border-country link was found. DPIIT registration {dpiit['number']} (valid till {dpiit['validTo']}) is shown; the officer should verify it.",
                        [f"Form: DPIIT registration {dpiit['number']}."], action="Check the registration certificate with DPIIT.")
            elif dpiit.get("has"):
                t8 = mk("T8", "fail", 85, 100, "A border-country link was found and the DPIIT registration shown is expired or incomplete.",
                        [f"Form: DPIIT registration {dpiit.get('number') or 'number missing'}, valid till {dpiit.get('validTo') or 'not given'}."],
                        action="Ask for a valid registration.")
            else:
                t8 = mk("T8", "fail", 90, 100, "A border-country link was found and there is no DPIIT registration.",
                        ["Form: no DPIIT registration."], action="Ask for a DPIIT registration. Not eligible until registered.")
        elif any_gap:
            t8 = mk("T8", "gap", 50, 100, "We cannot say if registration is needed until the missing items above are sorted out.",
                    gap="Some items above are still missing.", action="Sort out the missing items, then run the check again.")
        else:
            t8 = mk("T8", "ok", 85, 100, "No border-country link was found, so no registration is needed.", ["No link found in the rules above."])

        tests = [t1, t2, t3, t4, t5, t6, t7, t8]

        # ---------------- overall ----------------
        active = [t for t in tests if t["result"] != "na"]
        wsum = sum(t["weight"] for t in active)
        raw = sum(t["weight"] * t["conf"] for t in active) / wsum
        for t in active:
            t["share"] = rnd(t["weight"] / wsum * 100)
        wl = cfg["weakest_link"]
        capped, overall = False, rnd(raw)
        if any(t["id"] in wl["tests"] and t["result"] == "gap" and t["conf"] < wl["below"] for t in tests):
            if overall > wl["cap"]:
                overall, capped = wl["cap"], True
        fail_list = [t for t in prior if t["result"] == "fail"]
        gap_list = [t for t in tests if t["result"] == "gap"]
        th = cfg["thresholds"]
        if fail_list and not reg_valid:
            status = "concern"
        elif fail_list or gap_list or overall < th["clear_min"]:
            status = "review"
        else:
            status = "clear"
        comp = {k: rnd(sum(t["weight"] * t["parts"][k] for t in active) / wsum) for k in ("ev", "chain", "cons", "doc")}
        reqs = []
        for t in tests:
            if t["result"] == "gap" and t["id"] != "T8":
                reqs += t["actions"]
        if fail_list:
            reqs.append("Check the DPIIT registration certificate with DPIIT." if reg_valid else "Ask for a valid DPIIT registration certificate.")
        return {
            "tests": tests, "overall": overall, "raw": rnd(raw), "capped": capped, "status": status, "comp": comp,
            "checks": checks, "tree": tree, "thr": thr, "failCount": len(fail_list), "gapCount": len(gap_list),
            "regValid": reg_valid, "requests": uniq(reqs), "role": role,
            "effective_ownership": [{"name": p["name"], "nationality": p["nationality"], "effective_pct": round(p["eff"], 4),
                                     "proof": p["proof"], "via": uniq(p["via"])} for p in pers],
            "circular": cycles, "weightage_version": cfg["version"],
        }
