"""Deterministic verification pipeline: evidence -> effective form -> ownership -> rules -> score -> recommendation.

Identical for LIVE and REPLAY. No case ids are inspected anywhere.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from pathlib import Path

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from . import evidence_aggregator as agg
from . import manual_review_service as mrs
from . import note_writer, ownership_calculator, profile_scorecard, recommendation_service, rule_engine
from .scoring_engine import Scorer, load_weightage, norm

TRUST_FOR_UPGRADE = 0.85  # only highly reliable evidence can raise a proof level to "verified"


ADJECTIVE = {"indian": "India", "chinese": "China", "pakistani": "Pakistan", "bangladeshi": "Bangladesh", "nepali": "Nepal", "nepalese": "Nepal",
             "bhutanese": "Bhutan", "burmese": "Myanmar", "myanmarese": "Myanmar", "afghan": "Afghanistan", "afghani": "Afghanistan",
             "hong kong": "China", "hongkong": "China"}


def country_of(v) -> str:
    """A page says "Indian" or "Chinese"; the land-border tests compare country names. Anything else is kept as written."""
    t = re.sub(r"\s+", " ", str(v or "")).strip()
    key = re.sub(r"[^a-z ]", "", t.lower()).strip()
    return ADJECTIVE.get(key, t)


def _mca_value(name: str, value):
    """Pages word the status as a sentence ("Listed / active public company (no strike-off noted)"); the scorer compares it with "Active"."""
    if name == "mca.status":
        t = str(value).lower()
        if profile_scorecard._affirmed(t).strip() and "active" in profile_scorecard._affirmed(t) and not re.search(r"\bnot active\b|\binactive\b|no longer active", t) \
                and not any(w in profile_scorecard._affirmed(t) for w in ("strike", "struck", "dissolved", "liquidation", "dormant", "amalgamated", "cirp", "insolven")):
            return "Active"
    return value


def rules_for_field(field: str) -> list[str]:
    f = field.lower()
    if f.startswith(("applicant.country", "applicant.name", "applicant.cin", "applicant.pan", "applicant.gstin", "mca.", "gleif")):
        return ["T1"]
    if f.startswith("holder"):
        return ["T2", "T3", "T4"]
    if f.startswith("person"):
        return ["T4", "T6"]
    if f.startswith("director.din"):  # an identifier on record, not a nationality or control fact
        return []
    if f.startswith("director"):
        return ["T3", "T6"]
    if f.startswith(("goods_source", "product", "company.business_activity")):
        return ["T5"]
    if f.startswith(("consortium", "news.")):
        return ["T7"]
    if f.startswith("dpiit"):
        return ["T8"]
    return []


def _usable(e: Evidence) -> bool:
    return e.access_status in (AccessStatus.ACCESSIBLE, AccessStatus.SEARCH_SNIPPET_ONLY, AccessStatus.MANUAL_EVIDENCE) \
        and e.observed_value not in (None, "")


def apply_evidence(form: dict, evidence: list[Evidence], border: set[str]) -> tuple[dict, list[str]]:
    """Fold credible, accessible evidence into the form the scorer sees. Returns (form, adjustments)."""
    f = copy.deepcopy(form)
    notes: list[str] = []
    for e in evidence:
        if not _usable(e) or (e.source_reliability or 0) < 0.5:
            continue
        name = e.field_name
        st = e.verification_status
        hi = (e.source_reliability or 0) >= TRUST_FOR_UPGRADE
        if name.startswith("mca.") and st in (VerificationStatus.MATCHED, VerificationStatus.MISMATCHED, VerificationStatus.PARTIALLY_MATCHED):
            f["mca"][name.split(".", 1)[1]] = _mca_value(name, e.observed_value)
            notes.append(f"{name} set from evidence {e.evidence_id[:8]}")
        elif name == "applicant.country":
            if st == VerificationStatus.MATCHED and hi:
                f["applicant"]["countryProof"] = "verified"
                notes.append("applicant country proof upgraded to verified")
            elif st == VerificationStatus.MISMATCHED and hi:
                f["mca"]["country"] = e.observed_value
                if e.observed_value in border:
                    f["applicant"]["country"] = e.observed_value
                notes.append(f"applicant country observed as {e.observed_value}")
        elif name.startswith(("person.nationality:", "director.nationality:")):
            who = name.split(":", 1)[1]
            for h in f["holders"]:
                if h["kind"] == "person" and norm(h["name"]) == norm(who):
                    if st == VerificationStatus.MISMATCHED and hi:
                        h["country"] = e.observed_value
                    if st in (VerificationStatus.MATCHED, VerificationStatus.MISMATCHED) and hi:
                        h["proof"] = "verified"
            people = list(f["applicant"].get("directors", [])) + [d for en in f["entities"] for d in en.get("directors", [])]
            for d in people:
                if norm(d["name"]) == norm(who):
                    if st == VerificationStatus.MISMATCHED and hi:
                        d["nationality"] = e.observed_value
                    if st in (VerificationStatus.MATCHED, VerificationStatus.MISMATCHED) and hi:
                        d["proof"] = "verified"
            notes.append(f"{name} {st.value}")
        elif name.startswith("holder.pct:") and st == VerificationStatus.MISMATCHED and hi:
            m = re.match(r"holder\.pct:(.+)@(.+)", name)
            if m:
                for h in f["holders"]:
                    if norm(h["name"]) == norm(m.group(1)) and norm(h["heldIn"]) == norm(m.group(2)):
                        h["pct"] = float(e.observed_value)
                        notes.append(f"{name} corrected to {e.observed_value}")
    notes += _infer_country_and_source(f, evidence, border)
    notes += _fill_from_research(f, evidence)
    return f, notes


_MAKES = re.compile(r"manufactur|in-house|own production|factory|fabricat", re.I)
_JV = re.compile(r"joint venture|\bJV\b|consortium|joint bid", re.I)
_TRADES = re.compile(r"\btrader\b|\btrading\b|resell|distribut", re.I)


def _infer_country_and_source(f: dict, evidence: list[Evidence], border: set[str]) -> list[str]:
    """Two facts the T1 and T5 tests need that the UI form does not ask for, taken only from evidence:
    - a valid CIN is issued by the Indian MCA, so the company is registered in India (proof 'verified' only when a reliable page also shows that CIN);
    - where the goods come from: 'own' only when a reliable page says the company manufactures (product.manufacturer, goods_source or the registered
      business activity) and none says it only trades. Nothing is inferred when no page says so: T5 then stays unresolved."""
    from ..utils.id_checks import check_cin
    notes: list[str] = []
    app, docs = f["applicant"], f.setdefault("docs", {})
    ok = [e for e in evidence if _usable(e) and (e.source_reliability or 0) >= 0.5]
    if not app.get("country") and app.get("cin") and check_cin(app["cin"]).get("format_valid"):
        app["country"] = "India"
        seen = any(e.field_name == "applicant.cin" and e.verification_status == VerificationStatus.MATCHED for e in ok)
        app["countryProof"] = "verified" if seen else "none"
        notes.append("country of registration set to India from the CIN" + (" (CIN also shown on public pages)" if seen else " (CIN not yet confirmed by a page)"))
    if not docs.get("source"):
        facts = [e for e in ok if e.field_name in ("product.manufacturer", "goods_source", "company.business_activity")]
        if any(_MAKES.search(str(e.observed_value)) for e in facts) and not any(_TRADES.search(str(e.observed_value)) for e in facts
                                                                               if e.field_name != "company.business_activity"):
            docs["source"] = "own"
            notes.append("goods source set to own manufacture from open-source evidence")
    if docs.get("consortium") == "unknown":
        # T7 from the news pages that were read: a joint venture naming a border country fails it, a joint venture without a stated partner
        # country stays unresolved, news with no joint venture means none is known, and no news at all means nothing was checked
        reviewed = [e for e in ok if e.field_name.startswith("news.") and e.source_url]
        jv = [e for e in reviewed if _JV.search(str(e.observed_value))]
        names = {*(b.lower() for b in border), *(a_ for a_, c in ADJECTIVE.items() if c in border)}
        if any(re.search(r"\b(" + "|".join(map(re.escape, names)) + r")\b", str(e.observed_value).lower()) for e in jv):
            docs["consortium"] = "yes"
            notes.append("a joint venture or consortium with a border-country partner is reported in the news")
        elif reviewed and not jv:
            docs["consortium"] = "na"
            notes.append(f"{len(reviewed)} news page(s) reviewed: no joint venture or consortium reported")
    return notes


_COMPANY_WORDS = re.compile(r"\b(pvt|private|ltd|limited|llp|inc|corp|corporation|co|company|llc|gmbh|holdings?|capital|trust|fund)\b", re.I)


def _names(v) -> list[str]:
    items = v if isinstance(v, (list, tuple)) else re.split(r"[;\n]|,(?!\s*(?:Pvt|Private|Ltd|Limited|LLP|Inc)\b)", str(v))
    out: list[str] = []
    for x in items:
        x = re.sub(r"\s+", " ", str(x)).strip(" .,-")
        if len(x) > 2 and x.lower() not in {n.lower() for n in out}:
            out.append(x)
    return out


def _fill_from_research(f: dict, evidence: list[Evidence]) -> list[str]:
    """Open-source research (and registry data) names the directors and shareholders; the form only has the applicant. Add the missing
    ones so the T1-T8 rules and the tree see them. Nothing is inferred: a nationality is used only when an evidence item states it."""
    ok = [e for e in evidence if _usable(e) and (e.source_reliability or 0) >= 0.5]
    best: dict[str, Evidence] = {}
    for e in ok:
        cur = best.get(e.field_name)
        if cur is None or (e.source_reliability or 0) > (cur.source_reliability or 0):
            best[e.field_name] = e
    proof = lambda e: "verified" if (e.source_reliability or 0) >= TRUST_FOR_UPGRADE else "none"  # noqa: E731
    stated = lambda e: "verified" if (e.source_reliability or 0) >= TRUST_FOR_UPGRADE else "declaration"  # noqa: E731 - a page states the nationality
    app = f["applicant"]
    notes: list[str] = []
    have = {norm(d["name"]) for d in app.get("directors", [])}
    listed = best.get("company.directors")
    names = _names(listed.observed_value) if listed else []
    names += [k.split(":", 1)[1] for k in best if k.startswith("director.nationality:") and k.split(":", 1)[1] not in names]
    for n in names:
        if norm(n) in have:
            continue
        nat = best.get(f"director.nationality:{n}") or best.get(f"person.nationality:{n}")
        app.setdefault("directors", []).append({"name": n, "nationality": country_of(nat.observed_value) if nat else "", "kind": "",
                                                "proof": stated(nat) if nat else "none"})
        have.add(norm(n))
        notes.append(f"director {n} added from research evidence")
    for d in app.get("directors", []):  # a director who was already in the form gets the nationality a page states
        nat = best.get(f"director.nationality:{d['name']}") or best.get(f"person.nationality:{d['name']}")
        if nat and not d.get("nationality"):
            d["nationality"], d["proof"] = country_of(nat.observed_value), stated(nat)
    holders = f.setdefault("holders", [])
    seen = {(norm(h["name"]), norm(h["heldIn"])) for h in holders}
    for k, e in best.items():
        m = re.match(r"holder\.pct:(.+?)(?:@(.+))?$", k)
        if not m:
            continue
        who, held = m.group(1).strip(), (m.group(2) or app["name"]).strip()
        if norm(held) in norm(app["name"]) or norm(app["name"]) in norm(held):  # the legal name vs the short name typed in
            held = app["name"]
        try:
            pct = float(str(e.observed_value).replace("%", ""))
        except ValueError:
            continue
        if (norm(who), norm(held)) in seen or not 0 < pct <= 100:
            continue
        nat = best.get(f"person.nationality:{who}") or best.get(f"director.nationality:{who}")
        person = bool(nat) or not _COMPANY_WORDS.search(who)
        holders.append({"heldIn": held, "name": who, "kind": "person" if person else "company",
                        "country": country_of(nat.observed_value) if nat else "", "pct": pct,
                        "proof": stated(nat) if nat else proof(e)})
        seen.add((norm(who), norm(held)))
        notes.append(f"holder {who} ({pct}%) added from research evidence")
    return notes


def breakdown(analysis: dict, rules: list, fields: list[dict], form: dict) -> list[dict]:
    rmap = {r.rule_id: r for r in rules}
    rows = []
    for t in analysis["tests"]:
        w, conf = t["weight"], t["conf"]
        earned = round(w * conf / 100, 2) if t["result"] == "ok" else 0.0
        rows.append({
            "criterion": f"{t['id']} {t['title']}", "clause": t["clause"], "configured_weight": w,
            "submitted_value": _submitted(t["id"], form), "observed_value": _observed(t["id"], form),
            "verification_status": {"ok": "MATCHED", "fail": "MISMATCHED", "gap": "UNVERIFIED", "na": "NOT_APPLICABLE"}[t["result"]],
            "confidence": conf, "earned_weight": earned if t["result"] != "na" else 0.0,
            "missing_weight": float(w) if t["result"] == "gap" else 0.0,
            "failed_weight": float(w) if t["result"] == "fail" else 0.0,
            "supporting_evidence_ids": rmap[t["id"]].evidence_ids if t["id"] in rmap else [],
            "rule_result": rmap[t["id"]].status.value if t["id"] in rmap else None,
            "explanation": t["reason"], "confidence_parts": t["parts"],
        })
    return rows


def _submitted(tid: str, form: dict):
    a, d = form["applicant"], form["docs"]
    return {"T1": a.get("country"), "T2": [h["name"] for h in form["holders"] if h["kind"] == "company"],
            "T3": [h["name"] for h in form["holders"]], "T4": [f"{h['name']} {h['pct']}%" for h in form["holders"]],
            "T5": d.get("source"), "T6": [x["name"] for x in a.get("directors", [])], "T7": d.get("consortium"),
            "T8": d.get("dpiit")}[tid]


def _observed(tid: str, form: dict):
    return form["mca"].get("country") if tid == "T1" else None


def compute(*, application_id: str, run_id: str, form: dict, evidence: list[Evidence], tasks: list[dict],
            cfg_dir: Path, mode: str) -> dict:
    wcfg = load_weightage(Path(cfg_dir) / "weightage.json")
    rcfg = rule_engine.load_rules(Path(cfg_dir) / "business_rules.json")
    border = set(wcfg["border_countries"])
    reliability = agg.load_reliability(cfg_dir)

    app_ = form["applicant"]
    own = {"applicant.cin": app_.get("cin"), "applicant.gstin": app_.get("gstin"), "applicant.pan": app_.get("pan"), "applicant.name": app_.get("name")}
    evidence = [e.model_copy(update={"submitted_value": own[e.field_name]}) if own.get(e.field_name) and e.submitted_value in (None, "", []) else e
                for e in evidence]  # the submitted value is the form's, never the model's
    evidence = agg.aggregate(evidence, reliability)
    for e in evidence:
        if not e.rule_ids:
            e.rule_ids = rules_for_field(e.field_name)
    form1 = mrs.apply_overlays(form, tasks)
    form2, adjustments = apply_evidence(form1, evidence, border)
    # No identifier (CIN, GSTIN, PAN, MCA status) confirmed by any source: the form stands alone, so declared proofs count as none
    keyf = {"applicant.cin", "applicant.gstin", "applicant.pan", "mca.status"}
    no_record = not any(e.field_name in keyf and e.verification_status == VerificationStatus.MATCHED and _usable(e) for e in evidence)
    if no_record:
        form2["applicant"]["countryProof"] = "none"
        for h in form2.get("holders", []):
            h["proof"] = "none"
        for en in form2.get("entities", []):
            en["proof"] = "none"
        for dd in list(form2["applicant"].get("directors", [])) + [x for en in form2.get("entities", []) for x in en.get("directors", [])]:
            dd["proof"] = "none"
    analysis = Scorer(wcfg).analyze(form2, no_record)
    ownership = ownership_calculator.calculate(form2)
    ev_by_rule: dict[str, list[str]] = {}
    for e in evidence:
        for r in e.rule_ids:
            ev_by_rule.setdefault(r, []).append(e.evidence_id)
    rules = rule_engine.evaluate(rcfg, form2, analysis, border, ev_by_rule, mode)
    fields = agg.field_results(evidence)
    pcfg = profile_scorecard.load_profile_config(cfg_dir)
    new_tasks = mrs.build_tasks(application_id, run_id, evidence, analysis, tasks,
                                presence_field=lambda f: profile_scorecard.is_presence_field(f, pcfg))
    open_tasks = [t for t in new_tasks if t["task_status"] in ("OPEN", "DOCUMENTS_REQUESTED")]
    # an unavailable/closed task still leaves its test unresolved in the analysis, so recommendations stay conservative
    rec = recommendation_service.recommend(analysis, rules, rcfg.get("approved", False), mode, wcfg["thresholds"], len(open_tasks))
    if mode == "REPLAY":
        rec["synthetic_notice"] = "REPLAY mode: evidence is replayed from labelled synthetic fixtures, not live verification."
    scorecard = {
        "weightage_version": wcfg["version"], "weightage_status": wcfg["status"], "rules_version": rcfg["version"],
        "rules_approved": rcfg.get("approved", False), "role": analysis["role"], "metrics": rec["metrics"],
        "overall_confidence": analysis["overall"], "status": analysis["status"], "breakdown": breakdown(analysis, rules, fields, form2),
        "tests": analysis["tests"], "form_checks": analysis["checks"], "requests_to_applicant": analysis["requests"],
        "computed_at": datetime.now(timezone.utc).isoformat(),
    }
    searched = note_writer.searched_by_agent(cfg_dir, note_writer.events_for_run(application_id, run_id))
    profile = profile_scorecard.compute(pcfg, evidence, rules, form2, ownership, border, searched)
    try:  # A1: the company type (shown in the UI header) and the source plan for it
        from . import company_type as _ct
        from . import source_plan as _sp
        _cin = profile_scorecard._cin_for(form2, evidence)
        profile["company_type"] = _ct.classify(_cin, evidence)
        profile["source_plan"] = _sp.plan_for(cfg_dir, profile["company_type"]["company_type"])
    except Exception:  # noqa: BLE001 - informative only
        pass
    try:  # B1: the graph the land-border tests read, saved with the ownership result (inspection / UI)
        from . import oem_scoring as _oem
        _r = _oem.load_rules(cfg_dir)
        ownership = {**ownership, "evidence_graph": ownership_calculator.evidence_graph(evidence, _oem.Border(_r).canon, lambda v: _oem.is_none_statement(_r, v), set(_r.border), _r.threshold)}
    except Exception:  # noqa: BLE001 - the graph is informative; scoring does not depend on this copy
        pass
    return {"evidence": evidence, "field_results": fields, "ownership": ownership, "rules": rules, "scorecard": scorecard, "profile": profile,
            "recommendation": rec, "tasks": new_tasks, "adjustments": adjustments, "effective_form": form2, "no_record": no_record}
