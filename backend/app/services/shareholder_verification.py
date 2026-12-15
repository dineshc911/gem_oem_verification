"""Shareholding pattern parsing/reconciliation and individual-holder extraction. Pure deterministic Python; field names are the
ones in the Probe42 field listing. Real response shape is UNVALIDATED: parsing is defensive and reports what it could not read."""
from __future__ import annotations

from ..utils.validators import clean_id, is_din, to_float

BUCKETS = {  # bucket -> count field names (listing)
    "INDIAN_INDIVIDUAL_HUF": ["indian_held_no_of_shares"],
    "NRI": ["nri_held_no_of_shares"],
    "FOREIGN_NATIONAL": ["foreign_held_other_than_nri_no_of_shares"],
    "CORPORATE_ENTITY": ["body_corporate_held_no_of_shares"],
    "INSTITUTIONAL_OR_GOVERNMENT": ["central_government_held_no_of_shares", "state_government_held_no_of_shares", "government_company_held_no_shares",
                                    "insurance_company_held_no_of_shares", "bank_held_no_of_shares", "financial_institutions_held_no_of_shares",
                                    "financial_institutions_investors_held_no_of_shares", "mutual_funds_held_no_of_shares",
                                    "venture_capital_held_no_of_shares"],
    "OTHERS_UNCLASSIFIED": ["others_held_no_of_shares"],
}


def _rows(entry: dict) -> list[dict]:
    s = entry.get("shareholders")
    if isinstance(s, list):
        return [r for r in s if isinstance(r, dict)]
    return [entry]


def latest_shareholding_rows(body: dict) -> tuple[str | None, list[dict], list[str]]:
    notes = []
    sh = body.get("shareholdings")
    if isinstance(sh, dict):
        sh = [sh]
    if not isinstance(sh, list) or not sh:
        return None, [], ["shareholdings section absent from the comprehensive response"]
    entries = [e for e in sh if isinstance(e, dict)]
    fy = max((str(e.get("financial_year") or "") for e in entries), default="")
    rows = []
    for e in entries:
        if str(e.get("financial_year") or "") == fy:
            for r in _rows(e):
                rows.append({**r, "financial_year": e.get("financial_year")})
    return fy or None, rows, notes


def analyse_pattern(body: dict) -> dict:
    """Per share class (equity/preference) and holder group (promoter/public): bucket counts and percentages of THAT class total.
    Percentages from different denominators are never added together."""
    fy, rows, notes = latest_shareholding_rows(body)
    classes: dict[str, dict] = {}
    for r in rows:
        cls = str(r.get("category") or "UNSPECIFIED").strip().upper()
        grp = str(r.get("shareholders") if isinstance(r.get("shareholders"), str) else "ALL").strip().upper()
        total = to_float(r.get("total_no_of_shares"))
        c = classes.setdefault(cls, {"groups": {}, "class_total": 0.0, "bucket_counts": {b: 0.0 for b in BUCKETS}, "have_total": True})
        counts = {b: sum(to_float(r.get(f)) or 0.0 for f in fs) for b, fs in BUCKETS.items()}
        known = sum(counts.values())
        c["groups"][grp] = {"total_no_of_shares": total, "identified_in_categories": known,
                            "reported_total_percentage": to_float(r.get("total_percentage_of_shares"))}
        if total is None:
            c["have_total"] = False
            notes.append(f"total_no_of_shares missing for {cls}/{grp}: percentages not computed")
            continue
        c["class_total"] += total
        for b, v in counts.items():
            c["bucket_counts"][b] += v
    out_classes = {}
    for cls, c in classes.items():
        t = c["class_total"]
        if not c["have_total"] or not t:
            out_classes[cls] = {"groups": c["groups"], "class_total_shares": None, "bucket_percentages": None, "coverage_percentage": None,
                                "unclassified_percentage": None}
            continue
        pct = {b: round(v / t * 100, 4) for b, v in c["bucket_counts"].items()}
        covered = sum(c["bucket_counts"].values())
        out_classes[cls] = {"groups": c["groups"], "class_total_shares": t, "bucket_counts": c["bucket_counts"], "bucket_percentages": pct,
                            "coverage_percentage": round(covered / t * 100, 4), "unclassified_percentage": round(max(0.0, (t - covered) / t * 100), 4),
                            "over_100": covered > t * 1.0001}
    primary = out_classes.get("EQUITY") or (next(iter(out_classes.values())) if len(out_classes) == 1 else None)
    return {"financial_year": fy, "share_classes": out_classes, "primary_class": "EQUITY" if "EQUITY" in out_classes else None,
            "primary": primary, "notes": notes, "summary": body.get("shareholdings_summary")}


_TYPE_KEYS = {"company": "COMPANY", "companies": "COMPANY", "individual": "INDIVIDUAL", "individuals": "INDIVIDUAL",
              "llp": "LLP", "llps": "LLP", "other": "OTHER", "others": "OTHER"}


def major_holders(body: dict) -> list[dict]:
    """shareholdings_more_than_five_percent -> normalised list (only holders above the 5% disclosure line)."""
    raw = body.get("shareholdings_more_than_five_percent")
    out: list[dict] = []
    groups: list[tuple[str | None, list]] = []
    if isinstance(raw, list) and raw and all(isinstance(x, dict) and ("financial_year" in x or any(k in x for k in _TYPE_KEYS)) for x in raw):
        raw = max(raw, key=lambda x: str(x.get("financial_year") or ""))  # live shape: one block per financial year; use the latest
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, list):
                groups.append((_TYPE_KEYS.get(k.lower()), v))
    elif isinstance(raw, list):
        groups.append((None, raw))
    for typ, items in groups:
        for it in items:
            if not isinstance(it, dict):
                continue
            t = typ or ("COMPANY" if it.get("cin") else "LLP" if it.get("llpin") else "INDIVIDUAL" if it.get("din") else "OTHER")
            ident = it.get("cin") or it.get("llpin") or it.get("din")
            out.append({"name": it.get("name"), "type": t, "id": clean_id(ident) or None, "no_of_shares": to_float(it.get("no_of_shares")),
                        "pct": to_float(it.get("shareholding_percentage"))})
    return out


def director_holdings(body: dict) -> list[dict]:
    """director_shareholdings kept separate from major holders (they overlap; never summed)."""
    d = body.get("director_shareholdings") or []
    d = d if isinstance(d, list) else [d]
    majors = {(h["id"] or "", (h["name"] or "").upper()) for h in major_holders(body)}
    out = []
    for x in d:
        if not isinstance(x, dict):
            continue
        ident = clean_id(x.get("din_pan"))
        out.append({"name": x.get("full_name"), "din_or_pan_present": bool(ident), "din": ident if is_din(ident) else None,
                    "designation": x.get("designation"), "no_of_shares": to_float(x.get("no_of_shares")),
                    "pct": to_float(x.get("percentage_holding")), "financial_year": x.get("financial_year"),
                    "also_listed_in_major_holders": (ident, (x.get("full_name") or "").upper()) in majors or any(i == ident and ident for i, _ in majors)})
    return out


def related_entities(body: dict) -> list[dict]:
    out = []
    for rel in ("holding_entities", "subsidiary_entities", "associate_entities", "joint_ventures"):
        sec = body.get(rel)
        if isinstance(sec, list) and sec and all(isinstance(x, dict) for x in sec):
            sec = max(sec, key=lambda x: str(x.get("financial_year") or ""))  # latest financial year block
        if not isinstance(sec, dict):
            continue
        for sub, items in sec.items():
            for it in (items or []) if isinstance(items, list) else []:
                if isinstance(it, dict):
                    out.append({"relationship": rel.replace("_entities", "").replace("_", " "), "entity_type": {"companies": "company", "llps": "llp", "others": "other", "proprietorships": "proprietorship", "partnerships": "partnership"}.get(sub.lower(), sub.lower()),
                                "name": it.get("legal_name"), "cin": it.get("cin"), "llpin": it.get("llpin"), "status": it.get("status"),
                                "incorporation_date": it.get("incorporation_date"), "shareholding_pct": to_float(it.get("share_holding_percentage"))})
    return out
