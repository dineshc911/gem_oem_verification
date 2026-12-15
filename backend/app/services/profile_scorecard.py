"""OEM profile trust score (the four-section score on /ui). Deterministic, configured in config/profile_scorecard.json.

Inputs are the aggregated evidence (statuses already re-verified by evidence_aggregator, never the LLM's claim), the T1-T8
rule results and the evidence-adjusted form. Output is informational: it never approves or rejects, and the officer decides.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse

from ..schemas.evidence import Evidence, VerificationStatus
from .entity_matcher import GSTIN_RE, agreement
from .scoring_engine import norm

USABLE = {"ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"}
STRICT = {"CONFLICTING": 5, "MISMATCHED": 4, "MATCHED": 3, "PARTIALLY_MATCHED": 2, "UNVERIFIED": 1, "NOT_APPLICABLE": 0}
LENIENT = {"MATCHED": 5, "PARTIALLY_MATCHED": 4, "MISMATCHED": 3, "CONFLICTING": 2, "UNVERIFIED": 1, "NOT_APPLICABLE": 0}
CREDIT = {"verified": 1.0, "partial": 0.5}
# CIN state code -> GST state code (the first two characters of a GSTIN). A company has one GSTIN per state: only the one for the state it
# is registered in (the state letters in the CIN) is scored; GSTINs of other states are shown but never scored.
GST_STATE_CODE = {"AN": "35", "AP": "37", "AR": "12", "AS": "18", "BR": "10", "CH": "04", "CT": "22", "DL": "07", "DN": "26", "GA": "30",
                  "GJ": "24", "HP": "02", "HR": "06", "JH": "20", "JK": "01", "KA": "29", "KL": "32", "LD": "31", "MH": "27", "ML": "17",
                  "MN": "14", "MP": "23", "MZ": "15", "NL": "13", "OR": "21", "PB": "03", "PY": "34", "RJ": "08", "SK": "11", "TG": "36",
                  "TN": "33", "TR": "16", "UP": "09", "UR": "05", "WB": "19"}


def home_gst(form: dict) -> tuple[str, str] | None:
    """(GST state code, state name) for the state in the CIN, e.g. L32101UP... -> ("09", "Uttar Pradesh"); None when there is no usable CIN."""
    from ..utils.id_checks import check_cin
    c = check_cin((form.get("applicant") or {}).get("cin") or "")
    code = GST_STATE_CODE.get(c.get("state_code", ""))
    return (code, c["state"]) if c.get("format_valid") and code and c.get("state") else None


def _home_only(evs: list, code: str) -> list:
    """Keep only the GSTIN statements for the home state, and rewrite each value to those statements."""
    out = []
    for e in evs:
        if not _usable(e):
            continue
        parts = [p.strip() for p in re.split(r"[;\n]", str(e.observed_value)) if code and GSTIN_RE.search(p.upper()) and GSTIN_RE.search(p.upper()).group(0).startswith(code)]
        if parts:
            out.append(e.model_copy(update={"observed_value": "; ".join(parts)}))
    return out
SINGLE_SITE_CREDIT = 0.5  # a value found on only one website earns half the points


def load_profile_config(cfg_dir: Path) -> dict:
    return json.loads((Path(cfg_dir) / "profile_scorecard.json").read_text(encoding="utf-8"))


def is_presence_field(field: str, cfg: dict) -> bool:
    return any(field.startswith(p) for p in cfg.get("presence_prefixes", []))


def _usable(e: Evidence) -> bool:
    return e.access_status.value in USABLE and e.observed_value not in (None, "", [])


def _show(e: Evidence | None) -> dict:
    if e is None:
        return {"value": None, "source": None, "url": None, "reason": None, "evidence_id": None}
    v = e.observed_value
    v = ", ".join(map(str, v)) if isinstance(v, list) else (None if v in (None, "") else str(v))
    return {"value": (v or "")[:240] or None, "source": e.source_name, "url": e.source_url, "reason": (e.reason or "")[:300] or None,
            "evidence_id": e.evidence_id, "access": e.access_status.value, "synthetic": e.is_synthetic,
            "excerpt": (e.evidence_excerpt or "")[:300] or None}


def _from_status(st: str) -> str:
    return {"MATCHED": "verified", "PARTIALLY_MATCHED": "partial", "MISMATCHED": "mismatch", "CONFLICTING": "mismatch"}.get(st, "not_verified")


def _match(evs: list[Evidence], order: dict) -> tuple[str, Evidence | None]:
    if not evs:
        return "not_checked", None
    best = max(evs, key=lambda e: (order[e.verification_status.value], _usable(e), e.source_reliability or 0))  # tie: most reliable source
    return _from_status(best.verification_status.value), best


def _observed(evs: list[Evidence]) -> tuple[str, Evidence | None, float]:
    usable = [e for e in evs if _usable(e)]
    if not usable:
        return ("not_verified" if evs else "not_checked"), (evs[0] if evs else None), 0.0
    best = max(usable, key=lambda e: (e.source_reliability or 0, e.verification_status.value == "MATCHED"))
    return ("verified" if (best.source_reliability or 0) >= 0.5 else "partial"), best, CREDIT["verified" if (best.source_reliability or 0) >= 0.5 else "partial"]


MAX_CITATIONS = 5  # two websites are the minimum for a cross-check; up to five are shown


def _norm(v) -> str:
    v = ", ".join(map(str, v)) if isinstance(v, list) else str(v or "")
    return re.sub(r"[^a-z0-9]+", "", v.lower())


def _site(e: Evidence) -> str:
    if e.source_url:
        return (urlparse(e.source_url).hostname or e.source_url).removeprefix("www.")
    return e.source_name or ""


def citations(evs: list[Evidence]) -> list[dict]:
    """Up to five distinct websites (most reliable first) that support this check. Only real page URLs count as website citations."""
    out, seen = [], set()
    for e in sorted((x for x in evs if _usable(x)), key=lambda x: -(x.source_reliability or 0)):
        site = _site(e)
        if not site or site in seen:
            continue
        seen.add(site)
        out.append({"source": e.source_name or site, "site": site, "url": e.source_url, "value": _show(e)["value"], "access": e.access_status.value})
        if len(out) == MAX_CITATIONS:
            break
    return out


def notes_for(kind: str, status: str, evs: list[Evidence], cites: list[dict], rule=None, lenient: bool = False, detail: str | None = None) -> str:
    """Plain-language note for the officer: fetched and validated from open-source data, or not available there."""
    if kind == "rule":
        if rule is None:
            return "Rule not evaluated."
        if rule.status.value == "UNRESOLVED":
            return f"Data not available in open source ({rule.reason[:140]}). Deeper analysis needed."
        web = [c for c in cites if c.get("url")]
        if web:
            return f"{rule.status.value.replace('_', ' ').capitalize()} on the open-source pages cited."  # the reason is already shown as the detail
        if rule.status.value == "NOT_APPLICABLE":
            return "Not applicable here. No page was cited, because there is nothing to look up."
        return "No land-border link was found in the data collected, so the rule passes. No page is cited because a page cannot show an absence."
    usable = [e for e in evs if _usable(e)]
    if not usable:
        if evs:
            return f"Open-source pages could not be read ({evs[0].access_status.value}). Data not available in open source; deeper analysis needed."
        return "Data not available in open source. Deeper analysis needed."
    if all(e.source_type == "format_check" for e in usable):
        return "Format validated offline (no website needed)."
    web = [c for c in cites if c.get("url")]
    if lenient and status == "verified" and web:
        names = ", ".join(c["site"] for c in web[:-1]) + (f" and {web[-1]['site']}" if len(web) > 1 else web[-1]["site"])
        return f"Found on {names}." if len(web) > 1 else f"Found on a single site only ({web[0]['site']}); it could not be cross-checked on a second site."
    if lenient and status == "not_verified":
        return "Only 'nothing found' statements were collected, so no page can be cited. Deeper analysis needed."
    if status == "partial" and len(web) >= 2 and detail:
        return f"{', '.join(c['site'] for c in web)} agree only in part ({detail}); an officer should check the differences."
    if status == "mismatch" and len(web) >= 2 and not lenient:
        return f"{web[0]['site']} and {web[1]['site']} give different values; an officer must check."
    if status == "mismatch":
        return "Open-source data does not match the submitted value; an officer must check."
    if len(web) >= 2:
        base = web[0]["value"]
        agree = [c for c in web if _norm(c["value"]) == _norm(base) or _norm(c["value"]) in _norm(base) or _norm(base) in _norm(c["value"])]
        if len(agree) == len(web):
            names = ", ".join(c["site"] for c in web[:-1]) + f" and {web[-1]['site']}"
            return f"Validated from open-source data: {names} agree."
        odd = [c["site"] for c in web if c not in agree]
        return f"{web[0]['site']} and {', '.join(odd)} give different values; an officer must check."
    if len(web) == 1:
        return f"Fetched from open-source data (single source: {web[0]['site']})."
    return "Recorded from a source without a website link; an officer must confirm it."


CIN_RE = re.compile(r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}")
def _affirmed(text: str) -> str:
    """The part of a status text that is actually claimed: "Listed / active (no strike-off or liquidation noted)" does NOT say the company
    is struck off. Parentheses and negated phrases ("no ... noted", "not under ...", "without ...") are removed before looking for bad words."""
    t = re.sub(r"\([^)]*\)", " ", text.lower())
    t = re.sub(r"\b(?:no|nil|not|without|never|free of|neither|nor)\b(?! active)[^.;,]*", " ", t)
    return t


NEGATIVE = re.compile(r"^\s*(no|none|not|nil|n/a)\b", re.I)


def _cross_check(field_fallback: str, evs: list[Evidence]) -> tuple[float, int]:
    """Agreement (0..1) between the distinct websites that gave this field, and how many websites that is."""
    by_site: dict[str, Evidence] = {}
    for e in sorted((x for x in evs if _usable(x) and x.source_url), key=lambda x: -(x.source_reliability or 0)):
        by_site.setdefault(_site(e), e)
    if len(by_site) < 2:
        return 1.0, len(by_site)
    es = list(by_site.values())
    return agreement(es[0].field_name or field_fallback, [e.observed_value for e in es]), len(es)


INDIA = re.compile(r"\bindia(?:n)?\b|\bIN\b", re.I)
PINCODE = re.compile(r"\b[1-9]\d{5}\b")


def _holder_of(field_name: str) -> str:
    """'holder.pct:Acer Inc@Acer India' -> 'acer inc'."""
    return norm(field_name.split(":", 1)[1].split("@", 1)[0]) if ":" in field_name else ""


def _india_only(hit: list[Evidence], how: str | None, evidence: list[Evidence]) -> list[Evidence]:
    """Land-border rows score on details that show India. `addr`: an Indian address (the word India or a PIN code). `value`: the stated
    country or citizenship is India. `holder`: the holder this page names is itself shown to be in India by a country page. `goods`: the
    goods are stated to be made or sourced in India. Anything else (a Taiwanese parent, say) earns nothing for that condition."""
    if not how:
        return hit
    if how == "addr":
        return [e for e in hit if INDIA.search(str(e.observed_value)) or PINCODE.search(str(e.observed_value))]
    if how == "value":
        return [e for e in hit if INDIA.search(str(e.observed_value))]
    if how == "goods":
        return [e for e in hit if re.search(r"india|own manufactur|manufactur|domestic", str(e.observed_value), re.I)]
    if how == "holder":
        indian = {_holder_of(e.field_name) for e in evidence if e.field_name.startswith("holder.country:") and _usable(e) and INDIA.search(str(e.observed_value))}
        return [e for e in hit if _holder_of(e.field_name) in indian]
    return hit


def _item(item: dict, evidence: list[Evidence], rules: list, flags: list[dict], home: tuple[str, str] | None = None) -> dict:
    kind, w = item["kind"], float(item["weight"])
    fields = item.get("fields", [])
    prefixes = item.get("prefix", [])
    prefixes = [prefixes] if isinstance(prefixes, str) else prefixes
    evs = [e for e in evidence if e.field_name in fields or any(e.field_name.startswith(p) for p in prefixes)]
    other_state = None
    if item.get("home_state_gst") and home:
        mine = _home_only(evs, home[0])
        if not mine and any(_usable(e) for e in evs):  # GSTINs exist, but none for the CIN's state: shown, never scored
            other_state = home[1]
        else:
            evs = mine
    credit, best, detail = 0.0, None, None
    cited = [e for e in evs if _usable(e) and e.source_url and not NEGATIVE.match(str(e.observed_value))]
    if other_state:
        status, credit, best = "not_verified", 0.0, next(e for e in evs if _usable(e))
        detail = f"no GSTIN for {other_state} ({home[0]}) was found"
        cited = []
    elif item.get("lenient") and cited:  # general presence (contact, social, news, marketplaces): a cited page is enough
        status, credit = "verified", 1.0
        best = max(cited, key=lambda e: (e.source_reliability or 0, e.verification_status.value == "MATCHED"))
    elif item.get("lenient") and any(_usable(e) for e in evs):
        status, credit = "not_verified", 0.0  # only "nothing found" statements: no points, and never a mismatch
        best = next(e for e in evs if _usable(e))
    elif kind in ("match", "any_match"):
        status, best = _match(evs, STRICT if kind == "match" else LENIENT)
        credit = CREDIT.get(status, 0.0)
        if status == "mismatch" and item.get("flag_on_mismatch"):
            flags.append({"item": item["id"], "severity": "review", "message": item["flag_on_mismatch"]})
    elif kind == "observed":
        status, best, credit = _observed(evs)
        if best is not None and _usable(best) and best.verification_status.value in ("MISMATCHED", "CONFLICTING"):
            status, credit = "mismatch", 0.0  # the most reliable source contradicts a submitted value
            if item.get("flag_on_mismatch"):
                flags.append({"item": item["id"], "severity": "review", "message": item["flag_on_mismatch"]})
        elif status == "verified":
            ag, n_sites = _cross_check(fields[0] if fields else "", evs)
            if n_sites >= 2 and ag < 0.85:  # the websites only partly agree: score the share that agrees instead of all-or-nothing
                status, credit = ("partial", round(ag, 2)) if ag > 0 else ("mismatch", 0.0)
                detail = f"{round(ag * 100)}% of the items match"
    elif kind == "status":
        status, best, credit = _observed(evs)
        if best is not None and _usable(best):
            low = _affirmed(str(best.observed_value))
            if any(b in low for b in item.get("bad", [])) or re.search(r"\bnot active\b|\binactive\b|no longer active", str(best.observed_value).lower()):
                status, credit = "mismatch", 0.0
                flags.append({"item": item["id"], "severity": "hard", "message": f"{item.get('flag', item['label'])}: {best.observed_value}"})
            elif any(g in low for g in item.get("good", [])):
                status, credit = "verified", 1.0
            else:
                status, credit = "partial", 0.5
    elif kind == "prefix_observed_share":
        usable = [e for e in evs if _usable(e)]
        if not evs:
            status = "not_checked"
        elif not usable:
            status, best = "not_verified", evs[0]
        else:
            credit = 1.0 if len(usable) == len(evs) else len(usable) / len(evs)
            best = usable[0]
            status = "verified" if credit >= 0.999 else "partial"
            detail = f"{len(usable)} of {len(evs)} recorded from the registry"
    elif kind in ("prefix_match", "prefix_observed"):
        usable = [e for e in evs if _usable(e)]
        if not evs:
            status = "not_checked"
        elif not usable:
            status, best = "not_verified", evs[0]
        elif kind == "prefix_observed":
            status, best, credit = "verified", usable[0], 1.0
        else:
            pts = [CREDIT.get(_from_status(e.verification_status.value), 0.0) for e in usable]
            credit = sum(pts) / len(pts)
            bad = [e for e in usable if _from_status(e.verification_status.value) == "mismatch"]
            status = "mismatch" if bad else ("verified" if credit >= 0.999 else "partial")
            best = bad[0] if bad else usable[0]
            detail = f"{sum(1 for p in pts if p == 1.0)} of {len(pts)} confirmed"
    elif kind == "land_border":
        failed = [r for r in rules if r.status.value == "FAILED" and not r.exception_applied]
        unresolved = [r for r in rules if r.status.value == "UNRESOLVED"]
        if failed:
            status, credit = "mismatch", 0.0
            flags.append({"item": item["id"], "severity": "hard",
                          "message": f"Land-border rule(s) failed: {', '.join(r.rule_id for r in failed)}. DPIIT registration must be verified."})
        elif unresolved:
            status, credit = "partial", 0.5
        else:
            status, credit = "verified", 1.0
        detail = ", ".join(f"{r.rule_id} {r.status.value}" for r in rules)
    elif kind == "rule":
        conds: list = []
        r = next((x for x in rules if x.rule_id == item["rule_id"]), None)
        if r is None:
            status = "not_checked"
        elif r.status.value == "FAILED" and r.exception_applied:
            status, credit = "partial", 0.5
        elif r.status.value == "FAILED":
            status, credit = "mismatch", 0.0
            flags.append({"item": "land_border", "severity": "hard",
                          "message": f"Land-border rule {r.rule_id} failed: {r.reason[:160]}. DPIIT registration must be verified."})
        elif r.status.value == "UNRESOLVED":
            status = "not_verified"  # not enough open-source data: no points, never a pass
        else:
            status, credit = "verified", 1.0  # PASSED or NOT_APPLICABLE
        if item.get("conditions") and r is not None and status != "mismatch":
            met, miss, cond_evs = [], [], []
            for c in item["conditions"]:
                hit = [e for e in evidence if any(e.field_name.startswith(x) for x in c["prefix"]) and _usable(e) and e.source_url
                       and e.source_type != "format_check" and not NEGATIVE.match(str(e.observed_value))]
                hit = _india_only(hit, c.get("india"), evidence)
                if not hit and c.get("vacuous_when_clear") and not miss and met and r.status.value in ("PASSED", "NOT_APPLICABLE"):
                    hit = [True]  # nothing to list: no partner exists, and the page that showed that is already cited above
                (met if hit else miss).append(c["label"])
                cond_evs += [h for h in hit if h is not True]
            conds = [{"label": c["label"], "met": c["label"] in met} for c in item["conditions"]]
            credit = len(met) / len(item["conditions"])
            status = "verified" if not miss else ("partial" if met else "not_verified")
            cond_detail = f"{len(met)} of {len(item['conditions'])} conditions verified" + (f"; not found: {', '.join(miss)}" if miss else "")
        if r is not None:
            ids = set(r.evidence_ids or [])
            evs = [e for e in evidence if e.evidence_id in ids]
            best = next((e for e in sorted(evs, key=lambda e: -(e.source_reliability or 0)) if _usable(e)), None)
            detail = f"{r.status.value}: {r.reason}"[:300]
            if item.get("conditions") and status != "mismatch":
                detail = cond_detail
                evs = list({e.evidence_id: e for e in cond_evs}.values()) or evs
                best = best or (evs[0] if evs else None)
    else:
        raise ValueError(f"unknown profile item kind {kind}")
    out = {"id": item["id"], "label": item["label"], "check": item.get("check", ""), "kind": kind, "weight": w, "status": status,
           "earned": round(w * credit, 2), "detail": detail, **_show(best), "evidence_count": len(evs)}
    if kind == "rule" and item.get("conditions"):
        out["conditions"] = conds
    out["citations"] = citations(cited if item.get("lenient") and cited else evs)  # a "nothing found" statement is not a citation for a presence row
    out["notes"] = notes_for(kind, status, evs, out["citations"], rule=next((x for x in rules if x.rule_id == item.get("rule_id")), None),
                             lenient=bool(item.get("lenient")), detail=detail)
    if conds_on := (kind == "rule" and item.get("conditions") and status != "mismatch" and conds):
        ok = [c["label"] for c in conds if c["met"]]
        out["notes"] = (f"Checked {len(conds)} conditions on the open-source pages: " + (f"verified {', '.join(ok)}. " if ok else "Data not available in open source: none could be verified. ")
                        + ("All conditions are verified." if len(ok) == len(conds) else "The rest were not found in open sources; deeper analysis needed."))
    if item.get("cite_from") and not any(c.get("url") for c in out["citations"]) and status in ("verified", "partial") and not (best is not None and best.source_type == "format_check"):
        # the check itself came from a lookup without a page (HTTPS, domain age): cite the official website page it was made on
        site = [e for e in evidence if e.field_name in item["cite_from"] and _usable(e) and e.source_url]
        if site:
            out["citations"] = citations(site)[:1]
            out["notes"] = f"Checked on the official website {out['citations'][0]['site']}; no second site can show this."
    if item.get("cite_from") and best is not None and best.source_type == "format_check":
        # the format check itself has no website: show what it decoded and cite the public pages that show the same identifier
        pages = [e for e in evidence if e.field_name in item["cite_from"] and _usable(e) and e.source_url
                 and CIN_RE.search(str(e.observed_value).upper().replace(" ", ""))]
        out["citations"] = citations(pages)
        if best.evidence_excerpt:
            out["value"] = best.evidence_excerpt[:240]
        if out["citations"]:
            names = ", ".join(c["site"] for c in out["citations"])
            out["notes"] = f"Format and checksum are valid (offline check); the same identifier is published on {names}."
    # One site is not a cross-check: half the points, and the AI note says what that single site gave. Two agreeing sites earn full marks.
    if other_state:
        out["home_state_missing"] = other_state
        out["notes"] = (f"GSTINs were found only for other states; none for {other_state} (GST code {home[0]}), the state in the CIN, "
                        "so nothing is scored. Deeper analysis needed.")
    elif item.get("home_state_gst") and home:
        out["notes"] = f"Only the {home[1]} GSTIN (GST code {home[0]}, the state in the CIN) is scored. " + out["notes"]
    one_site = len({c["site"] for c in out["citations"] if c.get("url")}) == 1
    if (one_site and out["status"] == "verified" and not item.get("single_site_full") and kind not in ("rule", "land_border") and not item.get("cite_from")
            and not (best is not None and best.source_type == "format_check")):
        out["status"], out["earned"], out["single_site"] = "partial", round(w * SINGLE_SITE_CREDIT, 2), True
        out["detail"] = out["detail"] or "found on one site only; a second agreeing site earns full marks"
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


def apply_ai_scores(profile: dict, obj) -> int:
    """The model judges how much the cited sites agree on the rows where wording differs (some directors match, some do not, ...).
    Only rows with two or more cited sites can be judged, the answer is clamped to 0..1 and the row's points are scaled by it. Every
    other row, the land-border rules and the status flags stay deterministic."""
    scores = obj.get("scores") if isinstance(obj, dict) else None
    if not isinstance(scores, dict):
        return 0
    n = 0
    for sec in profile["sections"]:
        for it in sec["items"]:
            ent = scores.get(it["id"])
            if it["id"] not in JUDGED or not isinstance(ent, dict) or len(it.get("citations", [])) < 2:
                continue
            try:
                frac = max(0.0, min(1.0, float(ent.get("agree"))))
            except (TypeError, ValueError):
                continue
            it["status"] = "verified" if frac >= 0.9 else ("partial" if frac > 0 else "mismatch")
            it["earned"] = round(it["weight"] * (1.0 if frac >= 0.9 else frac), 2)
            it["score_source"], it["ai_agreement"] = "ai", round(frac, 2)
            n += 1
    if n:
        rescore(profile)
    return n


def notes_payload(profile: dict) -> list[dict]:
    """Rows handed to the notes agent: what each row checks, what was found and which sites were cited."""
    rows = []
    for sec in profile["sections"]:
        for it in sec["items"]:
            if not it.get("citations"):  # a row with no citation keeps its deterministic note, so the model has nothing to add there
                continue
            rows.append({"id": it["id"], "label": it["label"], "check": it.get("check", ""), "status": it["status"],
                         "value": str(it.get("value") or "")[:200], "detail": str(it.get("detail") or it.get("reason") or "")[:200],
                         "citations": [{"site": c.get("site"), "value": str(c.get("value") or "")[:300]} for c in it.get("citations", [])],
                         "points": it.get("weight"), "earned": it.get("earned"), "single_site": bool(it.get("single_site")), "judge": it["id"] in JUDGED and len(it.get("citations", [])) >= 2,
                         "current_note": it.get("notes", "")})
    return rows


def apply_ai_notes(profile: dict, obj) -> int:
    """Put the model's notes into the profile. Scores and statuses are never touched, and a row with no citation keeps the
    deterministic note, so the model cannot make an uncited row sound verified."""
    notes = obj.get("notes") if isinstance(obj, dict) else None
    if not isinstance(notes, dict):
        return 0
    n = 0
    for sec in profile["sections"]:
        for it in sec["items"]:
            text = notes.get(it["id"])
            if not isinstance(text, str) or not text.strip():
                continue
            if not it.get("citations"):  # nothing was cited: the deterministic note is the accurate one, the model must not invent sources
                continue
            it["notes"], it["notes_source"] = re.sub(r"\s+", " ", text).strip()[:320], "ai"
            n += 1
    return n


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


def _band(score: float, flags: list[dict]) -> str:
    if any(f["severity"] == "hard" for f in flags):
        return "Review required: blocking issue"
    if score >= 85 and not flags:
        return "High trust"
    if score >= 60:
        return "Moderate trust: officer review" if flags else "Moderate trust"
    return "Low evidence: officer review"


def _g(x: float) -> str:
    return f"{x:g}"


def score_reason(it: dict) -> str:
    """Why this row earned full, partial or no points, in plain words. Deterministic: it is built from the same status, points and
    citations that produced the score, so it can never disagree with it (the AI note only describes what the sites said)."""
    e, w, st = float(it.get("earned") or 0), float(it.get("weight") or 0), it.get("status")
    pts = f"{_g(e)} / {_g(w)}"
    sites = [c["site"] for c in it.get("citations", []) if c.get("url")]
    n = len(sites)
    detail = it.get("detail")
    if st == "not_checked":
        return f"No score ({pts}): not checked in this run, so there is nothing to score."
    if it.get("home_state_missing"):
        return (f"No score ({pts}): no GSTIN for {it['home_state_missing']}, the state in the CIN, was found. "
                "GSTINs of other states are listed for reference but never scored.")
    if st == "not_verified":
        return f"No score ({pts}): no public page could be cited for this, and an unsupported value is never scored."
    if st == "mismatch":
        why = (f"the {n} cited sites contradict each other or the submitted value" if n >= 2 else
               "the cited page contradicts the submitted value" if n == 1 else "the result is a failed check")
        return f"No score ({pts}): {why}. An officer must review it." + (f" ({detail})" if detail else "")
    if it.get("conditions") and st in ("verified", "partial"):
        ok = sum(1 for c in it["conditions"] if c["met"]); tot = len(it["conditions"])
        miss = [c["label"] for c in it["conditions"] if not c["met"]]
        return (f"Full score ({pts}): all {tot} conditions are verified from cited pages." if not miss else
                f"Partial score ({pts}): {ok} of {tot} conditions verified from details that show India; not found or not in India: {', '.join(miss)}.")
    if it.get("conditions") and st == "not_verified":
        return f"No score ({pts}): none of the {len(it['conditions'])} conditions could be verified from a public page."
    if n == 0 and st == "verified" and it.get("kind") in ("rule", "land_border"):
        return (f"{'Full' if e >= w else 'Partial'} score ({pts}): no land-border link was found in the collected data, so the rule passes. "
                "No page is cited because a page cannot show an absence.")
    if n == 0 and st == "verified":
        return f"Full score ({pts}): checked offline from the identifier's own format; no website is needed." if e >= w else f"Partial score ({pts})."
    if it.get("score_source") == "ai":
        return (f"{'Full' if e >= w else 'Partial'} score ({pts}): the AI compared what the {n} cited sites say and they agree on about "
                f"{round((it.get('ai_agreement') or 0) * 100)}% of it.")
    if e >= w and w:
        if n >= 2:
            return f"Full score ({pts}): {n} independent sites ({', '.join(sites[:5])}) give the same value."
        return f"Full score ({pts}): confirmed on {sites[0] if n else 'a cited page'}. Only one site was found, so a second site would add confidence."
    if it.get("single_site"):
        return (f"Partial score ({pts}): found on {sites[0] if sites else 'one site'} only. A second site showing the same value "
                f"would earn full marks.")
    return f"Partial score ({pts}): " + (f"{detail}." if detail else "only part of this could be confirmed from the public pages.")


def add_score_reasons(profile: dict) -> None:
    for sec in profile["sections"]:
        for it in sec["items"]:
            it["score_reason"] = score_reason(it)


def rescore(profile: dict) -> None:
    """Recompute the section scores, the total, the coverage and the band after a row's points changed."""
    total = mx = cov = 0.0
    for sec in profile["sections"]:
        sec["score"] = round(sum(i["earned"] for i in sec["items"]), 2)
        total += sec["score"]
        mx += sec["max"]
        cov += sum(i["weight"] for i in sec["items"] if i["status"] in ("verified", "partial", "mismatch"))
    profile["score"] = round(total / mx * 100, 1) if mx else 0.0
    profile["coverage_pct"] = round(cov / mx * 100, 1) if mx else 0.0
    profile["band"] = _band(profile["score"], profile["flags"])
    add_score_reasons(profile)


def _require_citations(items: list[dict]) -> None:
    """A land-border rule earns points only when a page is cited for it. T8 rests on T1-T6, so it cites the pages those rows cite. A pass
    with no page behind it is shown as "not available" with no points, so nobody can ask "where is this from?" and get no answer."""
    by = {i["id"]: i for i in items}
    for it in items:
        if it["kind"] != "rule" or it["status"] != "verified" or any(c.get("url") for c in it["citations"]):
            continue
        if it["id"] == "T8":
            basis = [by[k] for k in ("T1", "T2", "T3", "T4", "T5", "T6") if k in by]
            if basis and all(b["status"] == "verified" for b in basis):
                seen, cites = set(), []
                for b in basis:
                    for c in b["citations"]:
                        if c.get("url") and c["site"] not in seen:
                            seen.add(c["site"])
                            cites.append(c)
                if cites:
                    it["citations"] = cites[:MAX_CITATIONS]
                    it["notes"] = "No land-border link was found in T1-T6, so no registration is needed. This rests on the pages cited in those rows."
                    continue
        it["status"], it["earned"] = "not_verified", 0.0
        it["notes"] = "No page could be cited for this rule, so it is not confirmed and earns no points. Deeper analysis needed."


def compute(cfg: dict, evidence: list[Evidence], rules: list, form: dict, ownership: dict, border: set[str]) -> dict:
    flags: list[dict] = []
    sections, total, covered, max_total = [], 0.0, 0.0, 0.0
    built = [(sec, [_item(it, evidence, rules, flags, home_gst(form)) for it in sec["items"]]) for sec in cfg["sections"]]
    _require_citations([i for _s, its in built for i in its])
    for sec, items in built:
        mx = sum(i["weight"] for i in items)
        got = round(sum(i["earned"] for i in items), 2)
        sections.append({"id": sec["id"], "title": sec["title"], "subtitle": sec.get("subtitle", ""), "agents": sec.get("agents", []),
                         "score": got, "max": mx, "items": items})
        total += got
        max_total += mx
        covered += sum(i["weight"] for i in items if i["status"] in ("verified", "partial", "mismatch"))
    lb = land_border_view(form, ownership, border, evidence)
    if lb["border_countries"] and not any(f["item"] == "land_border" and f["severity"] == "hard" for f in flags):
        parts = []
        nd = sum(1 for d in lb["directors"] if d["border"])
        if nd:
            parts.append(f"{nd} director{'s' if nd > 1 else ''}")
        if lb["border_direct_pct"]:
            parts.append(f"{lb['border_direct_pct']}% direct shareholding")
        if lb["border_effective_person_pct"]:
            parts.append(f"{lb['border_effective_person_pct']}% effective ownership by individuals")
        flags.append({"item": "land_border", "severity": "review",
                      "message": f"Land-border link to {', '.join(lb['border_countries'])}: {', '.join(parts) or 'connected party'}. "
                                 "Check the DPIIT registration certificate (GFR Rule 144(xi))."})
    score = round(total / max_total * 100, 1) if max_total else 0.0
    band = _band(score, flags)
    out = {"version": cfg["version"], "status": cfg["status"], "score": score, "coverage_pct": round(covered / max_total * 100, 1) if max_total else 0.0,
            "band": band, "flags": flags, "sections": sections, "land_border": lb, "final_decision_status": "PENDING_HUMAN_REVIEW",
            "note": "Informational trust score from verified evidence. It is not an approval: the officer decides."}
    add_score_reasons(out)
    return out


def format_check_evidence(form: dict, application_id: str, run_id: str) -> list[Evidence]:
    """Deterministic, offline identifier checks (no LLM, no network) run before the agents in every mode."""
    from ..utils.id_checks import check_cin, check_gstin, check_pan

    a = form["applicant"]
    out: list[Evidence] = []

    def add(field: str, ok: bool, observed: str, excerpt: str) -> None:
        out.append(Evidence(application_id=application_id, verification_run_id=run_id, agent_name="government", field_name=field,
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
