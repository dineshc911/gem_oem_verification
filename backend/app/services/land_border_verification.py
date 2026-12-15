"""Land-border screening. Country lists/aliases/thresholds/exemptions live in policies/land_border_rules.json (compliance-owned).
This module reports potential exposure and evidence gaps; it never declares legal eligibility/ineligibility."""
from __future__ import annotations

import json
from pathlib import Path

POLICY_PATH = Path(__file__).resolve().parents[1] / "policies" / "land_border_rules.json"


class Policy:
    def __init__(self, data: dict | None = None):
        self.d = data if data is not None else json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        self._map = {a.upper(): c["name"] for c in self.d["countries"] if c.get("applies", True) for a in [c["name"], *c["aliases"]]}
        self._india = {a.upper() for a in self.d["india_aliases"]}

    @property
    def approved(self) -> bool:
        return bool(self.d.get("approved_by_compliance"))

    def normalize_country(self, raw: str | None) -> str | None:
        """-> 'India', a configured land-border country name, 'OTHER:<raw>' or None (unknown)."""
        v = (raw or "").strip().upper()
        if not v or v == "UNKNOWN":
            return None
        if v in self._india:
            return "India"
        return self._map.get(v, f"OTHER:{(raw or '').strip()}")

    def is_border(self, norm: str | None) -> bool:
        return bool(norm) and norm in set(self._map.values())


def screen(policy: Policy, *, indian_incorporation: bool | None, individuals: list[dict], corporates: list[dict], directors: list[dict],
           unresolved_branches: list[dict], coverage_pct: float | None, foreign_pct: float | None, nri_pct: float | None) -> dict:
    """individuals/corporates/directors: dicts with name, nationality | country, basis. Returns the land_border_verification block."""
    exposures, unknowns = [], []
    for kind, items, key in (("individual_owner", individuals, "nationality"), ("corporate_holder", corporates, "country"),
                             ("director_control", directors, "nationality")):
        for it in items:
            n = policy.normalize_country(it.get(key))
            if n is None:
                if kind != "director_control":
                    unknowns.append({"name": it.get("name"), "kind": kind})
            elif policy.is_border(n):
                exposures.append({"country": n, "name": it.get("name"), "kind": kind, "basis": it.get("basis"),
                                  "effective_pct": it.get("effective_pct"), "evidence_refs": it.get("evidence_refs", [])})
    countries = sorted({e["country"] for e in exposures})
    gaps = []
    if coverage_pct is None or coverage_pct < 99.99:
        gaps.append("shareholding coverage incomplete (only part of the share capital is individually identified)")
    if unresolved_branches:
        gaps.append(f"{len(unresolved_branches)} corporate ownership branch(es) unresolved through Probe42")
    if unknowns:
        gaps.append(f"nationality/country unknown for {len(unknowns)} holder(s)")
    if (foreign_pct or 0) > 0 or (nri_pct or 0) > 0:
        gaps.append("foreign/NRI shareholding present: nationality of those holders is not identified individually")
    gaps.append("registration requirement under the procurement policy cannot be established from Probe42 data")
    if not policy.approved:
        gaps.append("land-border policy file is a draft not yet approved by compliance")

    if exposures:
        status = "NEEDS_REVIEW"
        reason = f"Potential land-border exposure identified ({', '.join(countries)}). Applicability, thresholds and exemptions to be decided under the approved policy."
    elif gaps and any(not g.startswith("registration") for g in gaps):
        status = "NEEDS_REVIEW"
        reason = "No exposure identified in the data retrieved, but evidence is incomplete: " + "; ".join(g for g in gaps if not g.startswith("registration"))
    elif policy.approved:
        status = "VERIFIED"
        reason = "No land-border exposure found in complete ownership evidence; registration requirement still needs separate evidence."
    else:
        status = "NEEDS_REVIEW"
        reason = "Policy not approved by compliance."
    return {
        "indian_registered_company": indian_incorporation,
        "land_border_exposure_detected": True if exposures else (None if gaps else False),
        "identified_countries": countries, "exposures": exposures, "evidence_gaps": gaps,
        "beneficial_owners": [i for i in individuals if i.get("effective_pct") is not None],
        "registration_verification_status": "UNKNOWN", "compliance_status": status, "reason": reason,
        "policy_version": policy.d.get("policy_version"), "policy_approved_by_compliance": policy.approved,
    }
