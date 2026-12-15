"""OEM profile score on /ui: the 28 verification tests (config/test_list.json, mapped to finding fields by config/profile_scorecard.json).

Deterministic: the evidence level, hard flags, score and verdict come from services/oem_scoring.py, never from a model. Output is a recommendation
only: it never approves or rejects, and the application stays PENDING_HUMAN_REVIEW until an officer decides.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from ..agents.keys import AGENT_TESTS
from ..schemas.evidence import Evidence, VerificationStatus
from . import note_writer
from . import oem_scoring as oem
from .scoring_engine import norm

USABLE = {"ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"}
CIN_RE = re.compile(r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}")
STATUS_OF_LEVEL = {oem.L_GOV: "verified", oem.L_AGREE: "verified", oem.L_SOCIAL: "verified", oem.L_DECODED: "verified", oem.L_NA: "verified",
                   oem.L_SINGLE: "partial", oem.L_DECL: "partial", oem.L_TRIG: "mismatch", oem.L_UNRES: "not_verified"}


@lru_cache(maxsize=4)
def _gst_codes(config_dir: str) -> dict[str, str]:
    return json.loads((Path(config_dir) / "gst_state_codes.json").read_text(encoding="utf-8"))["codes"]


def home_gst(form: dict) -> tuple[str, str] | None:
    """(GST state code, state name) for the state in the CIN, e.g. a Tamil Nadu CIN -> ("33", "Tamil Nadu"); None when there is no usable CIN."""
    from ..config import get_settings
    from ..utils.id_checks import check_cin
    c = check_cin((form.get("applicant") or {}).get("cin") or "")
    code = _gst_codes(str(get_settings().config_dir)).get(c.get("state_code", ""))
    return (code, c["state"]) if c.get("format_valid") and code and c.get("state") else None


def load_profile_config(cfg_dir: Path) -> dict:
    """Sections and tests; marks, critical and social come from config/test_list.json (the single source of the numbers)."""
    cfg = json.loads((Path(cfg_dir) / "profile_scorecard.json").read_text(encoding="utf-8"))
    tests = {t["no"]: t for t in json.loads((Path(cfg_dir) / "test_list.json").read_text(encoding="utf-8"))}
    for sec in cfg["sections"]:
        for it in sec["items"]:
            t = tests[it["no"]]
            it.update(weight=t["marks"], critical=t["critical"], social=t["social"], label=t["test"], check=t["what_to_check"])
    cfg["_dir"] = str(cfg_dir)
    return cfg


def is_presence_field(field: str, cfg: dict) -> bool:
    return any(field.startswith(p) for p in cfg.get("presence_prefixes", []))


_affirmed = oem._affirmed  # kept for callers that read status sentences


def _usable(e: Evidence) -> bool:
    return e.access_status.value in USABLE and e.observed_value not in (None, "", [])


def _cin_for(form: dict, evidence: list[Evidence]) -> str:
    """The CIN entered; when none was entered, the one the sources resolved (most sources first)."""
    entered = str((form.get("applicant") or {}).get("cin") or "").strip()
    if entered:
        return entered
    found = [CIN_RE.search(str(e.observed_value).upper()) for e in evidence if e.field_name == "applicant.cin" and _usable(e)]
    found = [m.group(0) for m in found if m]
    return max(set(found), key=found.count) if found else ""


def _item(r: dict, it: dict, rules: oem.Rules, tools: dict[str, str], cfg_dir: str = "", cin: str = "", gstin: str = "", checked: list[str] | None = None) -> dict:
    tpl = note_writer._load(str(cfg_dir))
    need = [t for t in rules.tools.get(str(r["no"]), []) if tools.get(t) != "CONFIGURED"] if r["level"] == oem.L_UNRES and r["no"] in tpl["tool_note_tests"] else []
    note = note_writer.render(cfg_dir, r, kind=it["kind"], cin=cin, gstin=gstin, tool_need=", ".join(need), checked=checked)
    return {"no": r["no"], "id": r["id"], "label": r["label"], "kind": it["kind"], "check": it["check"], "weight": r["marks"], "critical": r["critical"],
            "social": it.get("social", False), "earned": r["score"], "status": STATUS_OF_LEVEL[r["level"]], "level": r["level"], "level_label": r["level_label"],
            "multiplier": r["multiplier"], "verify_status": note_writer.badge(tpl, r), "sites": note_writer.sites_count(r), "hard_flag": r["hard_flag"],
            "hard_flag_reason": r["hard_flag_reason"], "review_note": r["review_note"], "value": r["value"], "values": r["values"], "citations": r["citations"],
            "notes": note, "detail": r["notes"].strip(), "notes_source": "template", "note_tag": tpl["tags"]["template"], "single_site": r["level"] == oem.L_SINGLE}


def score_reason(it: dict) -> str:
    """No score sentence: the score column already shows earned / marks. Kept (empty) so older callers and the UI field keep working."""
    return ""


def add_score_reasons(profile: dict) -> None:
    for sec in profile["sections"]:
        for it in sec["items"]:
            it["score_reason"] = score_reason(it)


def _verdict_block(profile: dict) -> None:
    from ..config import get_settings
    rules = oem.load_rules(profile.get("_cfg_dir") or get_settings().config_dir)
    hard = [f for f in profile["flags"] if f.get("severity") == "hard"]
    profile["verdict"] = oem.decide(rules, profile["score"], hard, bool(profile.get("verdict", {}).get("adverse_news")), bool(profile.get("dpiit")))
    profile["band"] = profile["verdict"]["recommendation"]


def rescore(profile: dict) -> None:
    """Recompute section scores, total, coverage and verdict after a row's points changed (level 2). Hard flags stay as raised."""
    total = mx = cov = 0.0
    for sec in profile["sections"]:
        sec["score"] = round(sum(i["earned"] for i in sec["items"]), 2)
        total += sec["score"]
        mx += sec["max"]
        cov += sum(i["weight"] for i in sec["items"] if i["status"] in ("verified", "partial", "mismatch"))
    profile["score"] = round(total, 2)
    profile["total"] = profile["score"]
    profile["coverage_pct"] = round(cov / mx * 100, 1) if mx else 0.0
    _verdict_block(profile)
    add_score_reasons(profile)


def apply_ai_scores(profile: dict, obj) -> int:
    """The model never scores (scores come from the evidence levels). Kept so older callers keep working: it changes nothing."""
    return 0


def notes_payload(profile: dict) -> list[dict]:
    """Rows handed to the notes agent: what each row checks, what was found and which sites were cited. The model only explains."""
    rows = []
    others = [{"no": it["no"], "label": it["label"], "status": it["status"], "value": str(it.get("value") or "")[:80]}
              for sec in profile["sections"] if sec["id"] == "dir" for it in sec["items"] if it.get("kind") != "declaration"]
    for sec in profile["sections"]:
        for it in sec["items"]:
            if it.get("kind") == "declaration" and not it.get("citations"):  # Annexure III: no source to cite, so the AI writes the whole note from the other land-border results
                rows.append({"id": it["id"], "label": it["label"], "check": it.get("check", ""), "status": it["status"], "annexure_note": True,
                             "current_note": it.get("notes", ""), "land_border_results": others})
                continue
            if not it.get("citations"):
                continue
            rows.append({"id": it["id"], "label": it["label"], "check": it.get("check", ""), "status": it["status"], "level": it.get("level_label"),
                         "value": str(it.get("value") or "")[:200], "citations": [{"site": c.get("site"), "value": str(c.get("value") or "")[:300]} for c in it["citations"]],
                         "points": it.get("weight"), "earned": it.get("earned"), "judge": False, "current_note": it.get("notes", "")})
    return rows


def apply_ai_notes(profile: dict, obj) -> int:
    """The model may add ONE short clause to the few rows where it saw something worth saying (e.g. a name word-order difference). It never
    replaces the template note, and scores, levels and flags are never touched. A row with no citation, or with a long or empty text, is skipped."""
    notes = obj.get("notes") if isinstance(obj, dict) else None
    if not isinstance(notes, dict):
        return 0
    from ..config import get_settings
    cfg_dir = profile.get("_cfg_dir") or str(get_settings().config_dir)
    tpl = note_writer._load(str(cfg_dir))
    n = 0
    for sec in profile["sections"]:
        for it in sec["items"]:
            text = notes.get(it["id"])
            if it.get("kind") == "declaration" and not it.get("citations") and isinstance(text, str):
                text = re.sub(r"\s+", " ", text).strip()
                if text and "\n" not in text and len(text.split()) <= tpl["max_words"] and not re.search(r"NOT_CONFIGURED|document_reader", text):
                    it["template_note"], it["ai_note"] = it.get("notes", ""), text
                    it["notes"], it["notes_source"], it["note_tag"] = text, "ai", tpl["tags"]["ai"]
                    n += 1
                continue
            if not isinstance(text, str) or not it.get("citations"):
                continue
            text = re.sub(r"\s+", " ", text).strip()
            if not text or text.lower() in ("none", "n/a", "ok") or len(text.split()) > tpl["ai_note_max_words"] or "\n" in text:
                continue
            base = it.get("template_note") or it.get("notes", "")
            it["template_note"], it["ai_note"] = base, text.rstrip(".")
            it["notes"], it["notes_source"], it["note_tag"] = f"{base} {it['ai_note']}.".strip(), "ai", tpl["tags"]["ai"]
            n += 1
    return n


def compute(cfg: dict, evidence: list[Evidence], rules: list, form: dict, ownership: dict, border: set[str], searched: dict[str, list[str]] | None = None) -> dict:
    """Score the 28 tests from the findings. `rules` (the older T1-T8 results) is not used for the score; it stays for the land-border map."""
    from ..clients import tool_slots
    from ..config import get_settings
    cfg_dir = cfg.get("_dir") or str(get_settings().config_dir)
    app = form.get("applicant") or {}
    cin = _cin_for(form, evidence)
    res = oem.evaluate(cfg_dir, evidence, cin, app.get("name") or "")
    r_rules, by_no = res["rules"], {t["no"]: t for t in res["tests"]}
    tools = tool_slots.status(get_settings())
    checked = note_writer.checked_sites(cfg_dir, evidence)
    agent_of = {no: a for a, nos in AGENT_TESTS.items() for no in nos}
    searched = searched or {}
    sections, covered, mx_all = [], 0.0, 0.0
    for sec in cfg["sections"]:
        items = [_item(by_no[it["no"]], r_rules.items[it["no"]], r_rules, tools, cfg_dir, cin, app.get("gstin") or "", searched.get(agent_of.get(it["no"], ""), checked) if searched else checked) for it in sec["items"]]
        mx = sum(i["weight"] for i in items)
        sections.append({"id": sec["id"], "title": sec["title"], "subtitle": sec.get("subtitle", ""), "short": sec.get("short"), "agents": sec.get("agents", []),
                         "score": round(sum(i["earned"] for i in items), 2), "max": mx, "items": items})
        covered += sum(i["weight"] for i in items if i["level"] != oem.L_UNRES)
        mx_all += mx
    lb = land_border_view(form, ownership, border, evidence)
    manual = [{"label": f"{i['no']}. {i['label']}", "route": i["notes"] or "Manual check needed."} for s in sections for i in s["items"] if i["level"] == oem.L_UNRES]
    if lb["border_countries"] and not any(f["item"] == "land_border" for f in res["flags"]):
        parts = []
        nd = sum(1 for d in lb["directors"] if d["border"])
        if nd:
            parts.append(f"{nd} director{'s' if nd > 1 else ''}")
        if lb["border_direct_pct"]:
            parts.append(f"{lb['border_direct_pct']}% direct shareholding")
        if lb["border_effective_person_pct"]:
            parts.append(f"{lb['border_effective_person_pct']}% effective ownership by individuals")
        res["flags"].append({"item": "land_border", "test_no": None, "severity": "review",
                             "message": f"Land-border link to {', '.join(lb['border_countries'])}: {', '.join(parts) or 'connected party'}. Check the DPIIT registration certificate (GFR Rule 144(xi))."})
    out = {"version": cfg["version"], "status": cfg["status"], "score": res["total"], "total": res["total"], "max_score": res["max"],
           "coverage_pct": round(covered / mx_all * 100, 1) if mx_all else 0.0, "band": res["verdict"]["recommendation"], "verdict": res["verdict"],
           "flags": res["flags"], "sections": sections, "land_border": lb, "final_decision_status": "PENDING_HUMAN_REVIEW", "manual_checks": manual,
           "tools": tools, "evidence_levels": [{"level": k, "label": r_rules.labels[k], "multiplier": r_rules.mult[k]} for k in r_rules.mult],
           "dpiit": oem.dpiit_valid(r_rules, evidence), "_cfg_dir": cfg_dir,
           "note": "A recommendation from verified evidence (marks x evidence multiplier). It is not an approval: the officer decides."}
    add_score_reasons(out)
    return out


def land_border_view(form: dict, ownership: dict, border: set[str], evidence: list[Evidence]) -> dict:
    """What the land-border map draws: directors, direct shareholders and where each is from."""
    app = form["applicant"]
    dins = {e.field_name.split(":", 1)[1]: str(e.observed_value) for e in evidence if e.field_name.startswith("director.din:") and _usable(e)}
    directors = [{"name": d["name"], "nationality": d.get("nationality") or "", "border": (d.get("nationality") or "") in border,
                  "din": dins.get(d["name"]), "proof": d.get("proof", "none")} for d in app.get("directors", [])]
    direct = [h for h in form.get("holders", []) if norm(h["heldIn"]) == norm(app["name"])]
    holders = [{"name": h["name"], "kind": h["kind"], "country": h.get("country") or "", "pct": h["pct"],
                "border": (h.get("country") or "") in border, "proof": h.get("proof", "none")} for h in direct]
    eff_border = round(sum(p["effective_pct"] for p in ownership.get("effective_ownership", []) if p.get("nationality") in border), 2)
    addr = next((str(e.observed_value) for e in evidence if e.field_name == "company.registered_address" and _usable(e)), None)
    countries = sorted({d["nationality"] for d in directors if d["border"]} | {h["country"] for h in holders if h["border"]})
    return {"directors": directors, "holders": holders, "border_countries": countries,
            "border_direct_pct": round(sum(h["pct"] for h in holders if h["border"]), 2), "border_effective_person_pct": eff_border,
            "applicant_country": app.get("country") or "", "registered_address": addr,
            "holders_total_pct": round(sum(h["pct"] for h in holders), 2), "all_border_countries": sorted(border),
            "tree": ownership_tree(form, ownership, border, dins)}


JUDGED = {"gst_registrations", "directors", "registered_office", "incorporation", "filings_capital", "business_activity"}  # rows where sites word the same facts differently


def ownership_tree(form: dict, ownership: dict, border: set[str], dins: dict[str, str]) -> dict:
    """Tree for the UI: the applicant at the bottom, owners above it (a company owner has its own owners above), and the directors
    beside the direct owners. Every node says who it is, where it is from, what it owns and whether it is also a director."""
    app = form["applicant"]
    root = norm(app["name"])
    nodes = {n["id"]: n for n in ownership.get("nodes", [])}
    edges = ownership.get("edges", [])
    eff = {norm(p["name"]): p["effective_pct"] for p in ownership.get("effective_ownership", [])}
    depth, queue = {root: 0}, [root]
    while queue:
        cur = queue.pop(0)
        for e in edges:
            if e["owned"] == cur and e["owner"] not in depth:
                depth[e["owner"]] = depth[cur] + 1
                queue.append(e["owner"])
    dirs = {norm(d["name"]): d for d in app.get("directors", [])}
    out: list[dict] = []
    for nid, dp in depth.items():
        n = nodes.get(nid, {})
        d = dirs.get(nid)
        country = (d or {}).get("nationality") or n.get("country") or ""
        out.append({"id": nid, "name": n.get("label") or (d or {}).get("name") or nid, "kind": "applicant" if nid == root else n.get("kind", "person"),
                    "country": country, "border": country in border, "depth": dp, "eff_pct": eff.get(nid),
                    "director": None if d is None else {"role": d.get("kind") or "Director", "din": dins.get((d or {}).get("name", "")), "proof": d.get("proof", "none")}})
    for nid, d in dirs.items():
        if nid not in depth:
            out.append({"id": nid, "name": d["name"], "kind": "person", "country": d.get("nationality") or "", "border": (d.get("nationality") or "") in border,
                        "depth": 1, "eff_pct": None,
                        "director": {"role": d.get("kind") or "Director", "din": dins.get(d["name"]), "proof": d.get("proof", "none")}})
    links = [{"from": e["owner"], "to": e["owned"], "pct": e["pct"]} for e in edges if e["owner"] in depth and e["owned"] in depth]
    links += [{"from": nid, "to": root, "pct": None} for nid in dirs if nid not in depth]
    return {"root": root, "nodes": out, "links": links, "max_depth": max((n["depth"] for n in out), default=0)}



def format_check_evidence(form: dict, application_id: str, run_id: str) -> list[Evidence]:
    """Deterministic, offline identifier checks (no LLM, no network) run before the agents in every mode."""
    from ..utils.id_checks import check_cin, check_gstin, check_pan

    a = form["applicant"]
    out: list[Evidence] = []

    def add(field: str, ok: bool, observed: str, excerpt: str) -> None:
        out.append(Evidence(application_id=application_id, verification_run_id=run_id, agent_name="registry", field_name=field,
                            submitted_value="valid", observed_value=observed if not ok else "valid",
                            verification_status=VerificationStatus.MATCHED if ok else VerificationStatus.MISMATCHED,
                            source_name="Offline identifier check (format and checksum)", source_type="format_check",
                            evidence_excerpt=excerpt[:300], provider_name="identifier_check",
                            reason="Format/checksum only: does not prove the identifier is registered or active."))

    if a.get("gstin"):
        g = check_gstin(a["gstin"])
        ok = g["format_valid"] and g["checksum_valid"] and bool(g["state"])
        add("gstin.format", ok, f"invalid: {g.get('reason', 'bad format')}",
            f"State {g['state']}; PAN {g['pan']} ({g['pan_holder_type']})" if g["format_valid"] else g.get("reason", ""))
    pan = a.get("pan") or (check_gstin(a.get("gstin", "")).get("pan") if a.get("gstin") else "")
    if pan:
        p = check_pan(pan)
        add("pan.format", p["format_valid"], "invalid: not a PAN pattern", f"Holder type: {p['holder_type']}")
    if a.get("cin"):
        c = check_cin(a["cin"])
        add("cin.format", c["format_valid"], f"invalid: {c.get('reason', '')}",
            f"{c.get('company_type')}, {c.get('state')}, incorporated {c.get('year_of_incorporation')}"
            + ("; subsidiary of a foreign company" if c.get("foreign_subsidiary") else "") if c["format_valid"] else c.get("reason", ""))
    return out
