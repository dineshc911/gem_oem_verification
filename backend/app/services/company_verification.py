"""Company identity, incorporation, status/freshness and field extraction from the comprehensive response (API 1) and datastatus (API 3)."""
from __future__ import annotations

from datetime import date, datetime

from ..utils.validators import PINCODE_RE, clean_id, is_cin, is_pan, mask_pan, names_match
from .evidence_service import EvidenceCollector

EP = "companies/{CinOrPan}/comprehensive-details"


def _addr(a: dict | None) -> dict | None:
    if not isinstance(a, dict):
        return None
    out = {k: a.get(k) for k in ("full_address", "address_line1", "address_line2", "city", "state", "pincode")}
    out["pincode"] = None if out["pincode"] in (None, "") else str(out["pincode"])
    return out


def _parse_date(v) -> date | None:
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(v)[:26], f).date()
        except ValueError:
            continue
    return None


def extract_company(body: dict, meta: dict, ev: EvidenceCollector) -> dict:
    c = body.get("company") or {}
    fy = None
    refs = {}
    for f in ("legal_name", "cin", "efiling_status", "active_compliance", "incorporation_date", "email", "website", "last_filing_date", "classification", "status"):
        if c.get(f) is not None:
            refs[f] = ev.add(EP, f"company.{f}", c.get(f))
    nature = {"description": body.get("description"), "industry_segments": body.get("industry_segments"),
              "principal_business_activities": body.get("principal_business_activities")}
    reg, bus = _addr(c.get("registered_address")), _addr(c.get("business_address"))
    for label, a in (("registered_address", reg), ("business_address", bus)):
        if a:
            refs[label] = ev.add(EP, f"company.{label}", a.get("full_address") or ", ".join(str(x) for x in a.values() if x))
    return {"legal_name": c.get("legal_name"), "cin": clean_id(c.get("cin")) or None, "pan": c.get("pan"),  # raw PAN kept server-side only
            "company_status": c.get("efiling_status") or c.get("status"), "efiling_status": c.get("efiling_status"),
            "active_compliance": c.get("active_compliance"), "classification": c.get("classification"),
            "incorporation_date": c.get("incorporation_date"), "last_filing_date": c.get("last_filing_date"),
            "registered_address": reg, "business_address": bus, "nature_of_business": nature if any(nature.values()) else None,
            "email": c.get("email"), "website": c.get("website"), "data_last_updated": meta.get("last_updated"), "_refs": refs, "_fy": fy}


def check_identity(user_name: str, user_cin: str, co: dict, ev: EvidenceCollector, datastatus: dict | None) -> dict:
    """MISMATCH only when the retrieved CIN differs without a recorded CIN change, or the name does not match the legal name."""
    cin_ok = clean_id(co.get("cin")) == clean_id(user_cin)
    name_ok = names_match(user_name, co.get("legal_name"))
    next_cin = (datastatus or {}).get("next_cin")
    notes = []
    if next_cin:
        notes.append("Probe42 reports a CIN change (next_cin present): the record may be superseded")
    if not cin_ok:
        notes.append("CIN returned by Probe42 differs from the submitted CIN")
    if not name_ok:
        notes.append("Submitted company name does not match the registered legal name after normalisation; name-history lookup is not implemented (field not in the supplied listing)")
    status = "VERIFIED" if (cin_ok and name_ok and not next_cin) else "MISMATCH" if (not cin_ok or not name_ok) else "NEEDS_REVIEW"
    return {"check": "company_identity", "status": status, "submitted": {"name": user_name, "cin": user_cin},
            "retrieved": {"name": co.get("legal_name"), "cin": co.get("cin")}, "cin_matches": cin_ok, "name_matches": name_ok,
            "detail": "; ".join(notes) or "CIN and legal name match", "evidence_refs": [co["_refs"].get("cin"), co["_refs"].get("legal_name")]}


def verify_incorporation(co: dict, ev: EvidenceCollector) -> dict:
    """Separate results: country of incorporation, registered-office location, business location. Ownership is not assessed here."""
    cin = co.get("cin")
    reg, bus = co.get("registered_address") or {}, co.get("business_address") or {}
    reg_ok = bool(reg.get("state") and PINCODE_RE.match(str(reg.get("pincode") or "").strip()))
    bus_ok = bool(bus.get("state") and PINCODE_RE.match(str(bus.get("pincode") or "")))
    in_india = is_cin(cin) and reg_ok
    ref = ev.add("rule:cin_format+registered_address", "company.cin / company.registered_address", f"{cin}; state={reg.get('state')}; pincode={reg.get('pincode')}", derived=True)
    return {"country_of_incorporation": "India" if in_india else None,
            "country_of_incorporation_basis": "CIN is an Indian MCA identifier (valid format, returned by Probe42) and the registered office has an Indian state and PIN code" if in_india else "insufficient evidence",
            "country_of_incorporation_status": "VERIFIED" if in_india else "NEEDS_REVIEW",
            "registered_office_location": {"state": reg.get("state"), "city": reg.get("city"), "pincode": reg.get("pincode"), "india_evidence": reg_ok},
            "business_location": {"state": bus.get("state"), "city": bus.get("city"), "pincode": bus.get("pincode"), "india_evidence": bus_ok} if bus else None,
            "evidence_refs": [ref], "note": "Incorporation in India does not imply Indian ownership; shareholder nationality and beneficial ownership are assessed separately."}


def verify_status(co: dict, ds: dict | None, ds_err: str | None, stale_days: int, ev: EvidenceCollector) -> list[dict]:
    checks = []
    st = (ds or {}).get("efiling_status") or co.get("efiling_status")
    if ds:
        ref = ev.add("companies/{CinOrPan}/datastatus", "data_status.efiling_status", ds.get("efiling_status"))
    else:
        ref = co["_refs"].get("efiling_status")
    active = str(st or "").strip().upper() in ("ACTIVE", "ACTIVE COMPLIANT")
    checks.append({"check": "registration_status", "status": ("VERIFIED" if active else "NEEDS_REVIEW") if st else "UNKNOWN",
                   "detail": f"e-filing status: {st}" + ("" if ds else f" (datastatus unavailable: {ds_err}; status from comprehensive response only)"),
                   "evidence_refs": [ref]})
    ac = co.get("active_compliance")
    checks.append({"check": "active_compliance", "status": "RETRIEVED" if ac else "UNKNOWN", "detail": f"active_compliance: {ac} (distinct from registration status)",
                   "evidence_refs": [co["_refs"].get("active_compliance")]})
    if ds:
        if ds.get("next_cin"):
            checks.append({"check": "cin_change", "status": "NEEDS_REVIEW", "detail": "datastatus reports a successor CIN", "evidence_refs": [ev.add("datastatus", "data_status.next_cin", ds.get("next_cin"))]})
        lu = _parse_date(ds.get("last_details_updated"))
        age = (date.today() - lu).days if lu else None
        checks.append({"check": "data_freshness", "status": "UNKNOWN" if age is None else ("VERIFIED" if age <= stale_days else "NEEDS_REVIEW"),
                       "detail": f"comprehensive details last updated {ds.get('last_details_updated')} ({age} days ago, limit {stale_days}); latest financial year-end {ds.get('last_fin_year_end')}; last ROC filing {ds.get('last_filing_date')}",
                       "evidence_refs": [ev.add("datastatus", "data_status.last_details_updated", ds.get("last_details_updated")),
                                         ev.add("datastatus", "data_status.last_fin_year_end", ds.get("last_fin_year_end"))]})
    else:
        checks.append({"check": "data_freshness", "status": "UNKNOWN", "detail": f"datastatus unavailable: {ds_err}", "evidence_refs": []})
    return checks


def pan_check(co: dict) -> dict:
    p = clean_id(co.get("pan"))
    return {"check": "company_pan", "status": "RETRIEVED" if is_pan(p) else "UNKNOWN" if not p else "NEEDS_REVIEW",
            "detail": f"PAN {mask_pan(p)}" + ("" if (not p or is_pan(p)) else " has invalid format"), "evidence_refs": []}
