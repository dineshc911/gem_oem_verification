"""GST registrations: one independent result per GSTIN. Failed checks are NEEDS_REVIEW (no submitted GST value to 'mismatch' against)."""
from __future__ import annotations

from ..utils.validators import clean_id, gstin_checksum_ok, is_gstin, is_pan, names_match, pan_from_gstin
from .evidence_service import EvidenceCollector


def verify_gst(body: dict, company_pan: str | None, legal_name: str | None, ev: EvidenceCollector) -> list[dict]:
    items = body.get("gst_details") or []
    items = items if isinstance(items, list) else [items]
    out = []
    for i, g in enumerate(x for x in items if isinstance(x, dict)):
        gstin = clean_id(g.get("gstin"))
        refs = [ev.add("comprehensive-details", f"gst_details[{i}].gstin", gstin), ev.add("comprehensive-details", f"gst_details[{i}].status", g.get("status"))]
        checks = {"format_valid": is_gstin(gstin), "checksum_valid": gstin_checksum_ok(gstin) if is_gstin(gstin) else False}
        embedded = pan_from_gstin(gstin)
        cp = clean_id(company_pan)
        checks["pan_matches_company"] = (embedded == cp) if (embedded and is_pan(cp)) else None
        checks["legal_name_matches"] = names_match(g.get("company_name"), legal_name) if g.get("company_name") and legal_name else None
        active = str(g.get("status") or "").strip().upper()
        checks["status_active"] = (active == "ACTIVE") if active else None
        failed = [k for k, v in checks.items() if v is False]
        unknown = [k for k, v in checks.items() if v is None]
        status = "NEEDS_REVIEW" if failed else ("UNKNOWN" if unknown and len(unknown) == len(checks) else "NEEDS_REVIEW" if unknown else "VERIFIED")
        out.append({"gstin": gstin, "gst_status": g.get("status"), "state": g.get("state"), "date_of_registration": g.get("date_of_registration"),
                    "legal_name_on_gst": g.get("company_name"), "trade_name": g.get("trade_name"),
                    "nature_of_business_activities": g.get("nature_of_business_activities"), "checks": checks,
                    "failed_checks": failed, "unverifiable_checks": unknown, "verification_status": status, "evidence_refs": refs})
    return out
