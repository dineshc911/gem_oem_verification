"""Deterministic Probe42 registry evidence for the existing profile scorecard (no LLM).

Company data comes from Probe42's MCA-derived comprehensive record. Every item cites Probe42 (provider, endpoint, field path, data
date); private API URLs are never shown (source_url stays None). Also fills the form's directors/holders from Probe42 when the
submitted form has none, so the T1-T8 land-border rules run on registry data instead of an empty form."""
from __future__ import annotations

import copy

from ..clients.probe42_client import Probe42Client, Probe42Error, unwrap
from ..config import Settings
from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..services import land_border_verification as lb
from ..utils.validators import clean_id, is_cin, is_din, is_gstin, names_match, pan_from_gstin, to_float
from .shareholder_verification import major_holders

_ERR = {"NOT_FOUND": AccessStatus.NOT_FOUND, "AUTH_FAILED": AccessStatus.ACCESS_DENIED, "RATE_LIMITED": AccessStatus.RATE_LIMITED,
        "NOT_CONFIGURED": AccessStatus.PROVIDER_ERROR}
_policy = lb.Policy()


def _country(raw: str | None) -> str:
    n = _policy.normalize_country(raw)
    return "" if n is None else (n[6:] if n.startswith("OTHER:") else n)


def _kind(designation: str | None) -> str:
    d = (designation or "").lower()
    if "independent" in d:
        return "Independent"
    return "Executive" if any(k in d for k in ("managing", "whole", "executive", "ceo", "cfo", "chief")) else "Non-independent"


async def collect(settings: Settings, form: dict, app_id: str, run_id: str, client: Probe42Client | None = None) -> dict:
    """-> {"evidence": [...], "form": enriched form, "gstin_confirmed": bool, "fields": set of field names provided}."""
    a = form["applicant"]
    gstin = clean_id(a.get("gstin"))
    pan_sub = clean_id(a.get("pan")) or (pan_from_gstin(gstin) or "")
    cin_sub = clean_id(a.get("cin"))
    ident = cin_sub if is_cin(cin_sub) else ""
    out = {"evidence": [], "form": form, "gstin_confirmed": False, "fields": set()}
    client = client or Probe42Client(settings)
    if not client.configured():
        return out
    resolved_by = None
    if not ident and a.get("name"):  # no CIN submitted: accept ONLY a single exact (normalised) legal-name match from Search Entities
        try:
            r = await client.search_entities(a["name"])
            cands = [c for c in (((r.get("data", r) if isinstance(r, dict) else {}).get("entities") or {}).get("companies") or []) if isinstance(c, dict)]
            exact = [c for c in cands if names_match(c.get("legal_name"), a["name"]) and is_cin(c.get("cin"))]
            if len(exact) == 1:
                ident, resolved_by = clean_id(exact[0]["cin"]), "name search (single exact legal-name match)"
        except Probe42Error:
            pass
    if not ident and pan_sub:
        ident = pan_sub  # last resort; the sandbox has been seen to reject PAN lookups
    if not ident:
        return out
    ep = client.endpoint_label
    try:
        body, meta = unwrap(await client.company_comprehensive(ident))
    except Probe42Error as e:
        out["evidence"].append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="registry", field_name="mca.status",
                                        source_name="Probe42 company registry (comprehensive)", source_type="registry_aggregator", provider_name="probe42",
                                        access_status=_ERR.get(e.kind, AccessStatus.PROVIDER_ERROR), verification_status=VerificationStatus.UNVERIFIED,
                                        reason=f"Probe42 lookup for the identifier failed ({e.kind}); not treated as a mismatch.", official_portal_url=None))
        return out
    co = body.get("company") or {}
    cin = clean_id(co.get("cin")) or None
    updated = meta.get("last_updated")
    src = f"{client.source_label} - {cin or ident}"

    def add(field, submitted, observed, path, agent="registry", status=VerificationStatus.UNVERIFIED, reason="", ep_=ep):
        if observed in (None, "", []):
            return
        shown = ", ".join(map(str, observed)) if isinstance(observed, list) else observed
        out["evidence"].append(Evidence(
            application_id=app_id, verification_run_id=run_id, agent_name=agent, field_name=field, submitted_value=submitted, observed_value=observed,
            verification_status=status, source_name=src, source_url=None, source_type="registry_aggregator", provider_name="probe42",
            source_reliability=0.85, publication_date=updated, evidence_excerpt=f"Probe42 {ep_} > {path} = {str(shown)[:200]} (Probe42 data last updated {updated})",
            reason=reason or "From Probe42's MCA-derived company record."))
        out["fields"].add(field)

    # ---- identity & identifiers
    add("applicant.name", a.get("name"), co.get("legal_name"), "company.legal_name")
    add("applicant.cin", cin_sub or None, cin, "company.cin", reason=(f"CIN resolved through Probe42 {resolved_by}." if resolved_by else ""))
    if pan_sub or co.get("pan"):
        add("applicant.pan", pan_sub or None, clean_id(co.get("pan")) or None, "company.pan")
    # ---- GST: is the submitted GSTIN one of the company's registrations in the registry?
    gst = [g for g in (body.get("gst_details") or []) if isinstance(g, dict)]
    mine = next((g for g in gst if clean_id(g.get("gstin")) == gstin), None) if gstin else None
    if gst:  # every registration is recorded; the scorecard scores only the GSTIN of the state in the CIN
        add("gst.registrations", None, "; ".join(f"{g.get('gstin')} ({g.get('state') or 'state n/a'})" for g in gst if g.get("gstin")), "gst_details[].gstin",
            reason=f"{len(gst)} GST registration(s) listed under this company's PAN in the registry.")
    if gst and not (gstin and is_gstin(gstin)):  # no usable GSTIN submitted: show the company's own registry registrations and their status
        add("gst.status", None, "; ".join(f"{g.get('gstin')} {g.get('status')}" for g in gst if g.get("gstin") and g.get("status")), "gst_details[].status",
            reason=f"Company's registry GST registrations (the submitted GSTIN was {'not a valid GSTIN' if gstin else 'blank'}).")
    elif gstin:
        if mine:
            out["gstin_confirmed"] = True
            add("gstin.format", "valid", "valid", "gst_details[].gstin", reason="GSTIN is listed under this company's PAN in Probe42 (registry-confirmed).")
            add("gst.status", None, mine.get("status"), "gst_details[].status")
        else:
            reason = (f"GSTIN not among the {len(gst)} registration(s) Probe42 holds for this company" if gst else "Probe42 holds no GST registrations for this company")
            out["evidence"].append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="registry", field_name="gst.status", submitted_value=gstin,
                                            source_name=src, source_type="registry_aggregator", provider_name="probe42", source_reliability=0.85,
                                            verification_status=VerificationStatus.UNVERIFIED, manual_review_required=True,
                                            reason=reason + "; not treated as a mismatch (registry data may be incomplete)."))
    # ---- company status (datastatus preferred, else comprehensive)
    status, status_path, ep2 = co.get("efiling_status") or co.get("status"), "company.efiling_status", ep
    try:
        ds = await client.company_datastatus(cin or ident)
        ds = ds.get("data", ds) if isinstance(ds, dict) else {}
        ds = ds.get("data_status", ds)
        if ds.get("efiling_status"):
            status, status_path, ep2 = ds["efiling_status"], "data_status.efiling_status", "/companies/{CinOrPan}/datastatus"
    except Probe42Error:
        pass
    add("mca.status", None, status, status_path, ep_=ep2)
    add("mca.legalName", None, co.get("legal_name"), "company.legal_name")
    add("company.incorporation_date", None, co.get("incorporation_date"), "company.incorporation_date")
    fc = [f"{lbl} {v}" for lbl, v in (("last AGM", co.get("last_agm_date")), ("last filing", co.get("last_filing_date")),
                                      ("paid-up capital", co.get("paid_up_capital")), ("authorised capital", co.get("authorized_capital"))) if v not in (None, "")]
    add("company.filings_capital", None, "; ".join(fc) or None, "company.last_agm_date / last_filing_date / paid_up_capital / authorized_capital")
    desc = body.get("description")
    desc = desc.get("desc_thousand_char") if isinstance(desc, dict) else desc
    seg = body.get("industry_segments")
    seg = ", ".join(f"{k}: {v}" for k, v in seg.items() if v) if isinstance(seg, dict) else (seg if isinstance(seg, str) else None)
    pba = [p.get("business_activity_description") for p in (body.get("principal_business_activities") or []) if isinstance(p, dict)]
    add("company.business_activity", None, (str(desc)[:200] if desc else None) or seg or ("; ".join(x for x in pba if x) or None),
        "description / industry_segments / principal_business_activities")
    ra = co.get("registered_address") or {}
    add("company.registered_address", None, ra.get("full_address") or ", ".join(str(x) for x in (ra.get("address_line1"), ra.get("city"), ra.get("state"), ra.get("pincode")) if x) or None,
        "company.registered_address.full_address")
    # ---- directors (current only; ceased directors are not "on record" now)
    cur = [d for d in (body.get("authorized_signatories") or []) if isinstance(d, dict) and not d.get("date_of_cessation") and d.get("name")]
    if cur:
        add("company.directors", None, [d["name"] for d in cur], "authorized_signatories[].name (current)", agent="ownership")
        add("mca.directorCount", None, len(cur), "authorized_signatories[] (current, no cessation date)", agent="ownership")
    for d in cur:
        if is_din(d.get("din")):
            add(f"director.din:{d['name']}", None, clean_id(d["din"]), "authorized_signatories[].din", agent="ownership")
        if d.get("nationality"):
            add(f"director.nationality:{d['name']}", None, _country(d["nationality"]) or d["nationality"], "authorized_signatories[].nationality", agent="ownership")
        else:  # recorded as a gap (not a mismatch): Probe42 gave no nationality for this director
            out["evidence"].append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="ownership", field_name=f"director.nationality:{d['name']}",
                                            source_name=src, source_type="registry_aggregator", provider_name="probe42", source_reliability=0.85,
                                            verification_status=VerificationStatus.UNVERIFIED, manual_review_required=True,
                                            reason=(f"Probe42 holds no nationality for this {d.get('designation') or 'signatory'} ({'no DIN on record' if not is_din(d.get('din')) else 'DIN ' + clean_id(d['din'])}); "
                                                    "not inferred from name, PAN or address. An officer must confirm it from documents.")))
    # ---- shareholders above 5% (latest financial year)
    majors = major_holders(body)
    if not majors:  # no >5% table: the holding-company list (parent entities with their percentage) is the same fact
        he = body.get("holding_entities")
        for k, typ in (("company", "COMPANY"), ("llp", "LLP"), ("others", "OTHER")):
            for it in ((he.get(k) or []) if isinstance(he, dict) else []):
                if isinstance(it, dict) and (it.get("legal_name") or it.get("name")):
                    majors.append({"name": it.get("legal_name") or it.get("name"), "type": typ, "id": clean_id(it.get("cin") or it.get("llpin")) or None,
                                   "no_of_shares": None, "pct": to_float(it.get("share_holding_percentage"))})
    for h in majors:
        if h["name"] and h["pct"] is not None:
            add(f"holder.pct:{h['name']}", None, h["pct"], "shareholdings_more_than_five_percent[].shareholding_percentage", agent="ownership")
    nat_by_din = {clean_id(d.get("din")): d.get("nationality") for d in cur if d.get("din")}
    for h in majors:
        if not h["name"] or h["pct"] is None:
            continue
        if h["type"] in ("COMPANY", "LLP") and h["id"]:  # an Indian-registered holder: its registry number and country are on record
            add(f"holder.regno:{h['name']}", None, h["id"], "shareholdings_more_than_five_percent[].cin/llpin", agent="ownership")
            add(f"holder.country:{h['name']}", None, "India", "registered in India (CIN/LLPIN on record)", agent="ownership")
        elif h["type"] == "INDIVIDUAL" and nat_by_din.get(h["id"]):
            add(f"person.nationality:{h['name']}", None, _country(nat_by_din[h["id"]]) or nat_by_din[h["id"]], "authorized_signatories[].nationality", agent="ownership")
    # ---- enrich the form where it is empty, so the T1-T8 rules run on registry data
    f = copy.deepcopy(form)
    if not f["applicant"].get("directors") and cur:
        f["applicant"]["directors"] = [{"name": d["name"], "nationality": _country(d.get("nationality")), "kind": _kind(d.get("designation")),
                                        "proof": "verified" if d.get("nationality") else "none"} for d in cur]
    if not f.get("holders") and majors:
        nat = {clean_id(d.get("din")): d.get("nationality") for d in cur if d.get("din")}
        for h in majors:
            if not h["name"] or h["pct"] is None:
                continue
            person = h["type"] == "INDIVIDUAL"
            country = _country(nat.get(h["id"])) if person else ("India" if h["type"] in ("COMPANY", "LLP") and h["id"] else "")
            f.setdefault("holders", []).append({"heldIn": a["name"], "name": h["name"], "kind": "person" if person else "company", "country": country,
                                                "pct": h["pct"], "proof": "verified" if country else "none"})
    m = f.setdefault("mca", {})
    for k, v in (("legalName", co.get("legal_name")), ("status", status), ("directorCount", len(cur) if cur else None), ("country", "India" if is_cin(cin) else None)):
        if v and not m.get(k):
            m[k] = v
    out["form"] = f
    return out
