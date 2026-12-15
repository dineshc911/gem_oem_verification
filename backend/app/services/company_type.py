"""A1: classify the company before any search, in Python only. company_type: listed | foreign_subsidiary | unlisted_indian | llp.

listed: CIN starts with L. foreign_subsidiary: GLEIF names a direct or ultimate parent outside India, OR the CIN type is FTC/FLC.
unlisted_indian: CIN starts with U and no foreign parent. llp: the identifier is an LLPIN. (A listed company with a foreign GLEIF parent is both: the
CIN rule comes first, `foreign_parent` says it too.)"""
from __future__ import annotations

from ..schemas.evidence import Evidence
from ..utils.identifiers import decode_cin

LABELS = {"listed": "Listed company", "foreign_subsidiary": "Foreign subsidiary", "unlisted_indian": "Unlisted Indian company", "llp": "LLP", "unknown": "Company type unknown"}


def _foreign_parent(findings: list[Evidence]) -> str | None:
    for e in findings:
        if e.field_name in ("gleif.parent.country", "gleif.ultimate_parent.country") and str(e.observed_value or "").strip():
            v = str(e.observed_value).strip().upper()
            if v not in ("IN", "INDIA", "NONE"):
                return str(e.observed_value).strip()
    return None


def classify(cin: str, findings: list[Evidence] | None = None) -> dict:
    d = decode_cin(cin)
    foreign = _foreign_parent(findings or [])
    if not d.get("valid"):
        return {"company_type": "unknown", "label": LABELS["unknown"], "reason": "Identifier is not a valid CIN or LLPIN.", "foreign_parent": foreign}
    if d["kind"] == "LLPIN":
        t, why = "llp", "The identifier is an LLPIN."
    elif d.get("listed") == "L":
        t, why = "listed", "The CIN starts with L."
    elif foreign or d["type"] in ("FTC", "FLC"):
        t, why = "foreign_subsidiary", f"GLEIF names a parent in {foreign}." if foreign else f"The CIN type is {d['type']} (subsidiary of a foreign company)."
    else:
        t, why = "unlisted_indian", "The CIN starts with U and GLEIF shows no foreign parent."
    return {"company_type": t, "label": LABELS[t], "reason": why, "foreign_parent": foreign}
