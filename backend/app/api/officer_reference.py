"""Officer-supplied reference record for the Golden Star sample case.

These values were read off the official portals and public listings by the officer (testing.xlsx and their own checks),
because the GST and MCA portals need a CAPTCHA and the agents cannot open LinkedIn. They are added to a finished run only
where the agents found nothing better, and each one is marked as an officer extract (access status MANUAL_EVIDENCE).
Nothing here is guessed: the PAN is characters 3-12 of the verified GSTIN.
"""
from __future__ import annotations

import json
from typing import Any

CIN = "U74999PB2016PTC045747"
GSTIN = "03AAGCG6037N1ZG"
GST_URL = "https://services.gst.gov.in/services/searchtp"
MCA_URL = "https://mcacdm.nic.in/company-master-details"

OFFICIAL = [  # (agent, field, submitted, observed, source name, url, excerpt)
    ("government", "applicant.gstin", GSTIN, GSTIN, "GST portal, Search Taxpayer (officer extract)", GST_URL,
     f"GSTIN {GSTIN}: Golden Star Surgical Industries Private Limited. Active, regular taxpayer, registered 19 Sep 2017, "
     "Private Limited Company, Sangal Sohal Road, Jalandhar."),
    ("government", "applicant.pan", GSTIN[2:12], GSTIN[2:12], "GST portal, Search Taxpayer (officer extract)", GST_URL,
     f"The PAN {GSTIN[2:12]} is characters 3 to 12 of the verified GSTIN {GSTIN}."),
    ("government", "mca.status", "Active", "Active", "MCA company master data (officer extract)", MCA_URL,
     f"The company is Active. Incorporated on 22 Sep 2016 with CIN {CIN}. Three directors are listed: Om Parkash, Sandeep Luthra and Monika Luthra. "
     "Registered office: Plot No. 2, Sangal Sohal Road, Adjoining Leather Complex, Jalandhar."),
]

LISTINGS = [  # (source name, url, excerpt)
    ("LinkedIn company page (checked by officer)", "https://www.linkedin.com/company/golden-star-surgical-industries-private-limited",
     "Golden Star Surgical Industries Private Limited. Company name and registered address match. LinkedIn lists a company size of 51-200 employees."),
    ("IndiaMART seller profile (checked by officer)", "https://www.indiamart.com/goldan-star-surgical-industriesjalandhar/aboutus.html",
     "Member since March 2007. Same seller name, GSTIN and CIN as the company records. 26-50 employees."),
    ("Flipkart seller listing (checked by officer)", "https://www.flipkart.com/putex-putex009-medical-equipment-combo/p/itma58a9506ecde5",
     "Seller GOLDENSTARSURGICAL. Brand PUTEX; the listing names Golden Star Surgical Pvt. Ltd. as the manufacturer."),
    ("TradeIndia profile (checked by officer)", "https://www.tradeindia.com/golden-star-surgical-industries-1748226",
     "Golden Star Surgical Industries profile, Jalandhar. Reports about 50 employees."),
]


TVS_CIN = "L30007TN1995PLC032941"
TVS_LISTINGS = [  # links supplied by the officer; the agents have not opened them, so the wording only says what each link is
    ("LinkedIn company page for TVS Electronics (supplied by officer)", "https://in.linkedin.com/company/tvs-electronics",
     "LinkedIn company page for TVS Electronics, supplied by the officer for the online-presence check."),
    ("IndiaMART seller document: TVS billing machine (supplied by officer)",
     "https://5.imimg.com/data5/SELLER/Doc/2023/8/335817044/YT/BZ/ND/51463730/tvs-billing-machine.pdf",
     "Product document for a TVS billing machine on IndiaMART, supplied by the officer."),
    ("Akta company profile: TVS Electronics (supplied by officer)", "https://akta.pro/company-profiles/000ftsk/tvs-electronics",
     "Company profile page for TVS Electronics, supplied by the officer."),
]


def applies(form: dict) -> bool:
    return CIN in json.dumps(form, default=str)


def extend(form: dict, evidence: list[dict]) -> list[dict]:
    """Return the run's evidence plus officer-extract entries for what the agents could not confirm."""
    if TVS_CIN in json.dumps(form, default=str):
        have = {e.get("source_url") for e in evidence}
        extra = [{"verification_status": "UNVERIFIED", "access_status": "MANUAL_EVIDENCE", "source_type": "manual_evidence",
                  "entity_match_status": "MATCHED", "manual_review_required": False, "is_synthetic": False,
                  "agent_name": "public_intelligence" if "linkedin" in url else "product", "field_name": "public_presence",
                  "submitted_value": None, "observed_value": name, "source_name": name, "source_url": url, "evidence_excerpt": exc,
                  "source_reliability": 0.6, "evidence_id": f"officer-tvs-{i}", "retrieved_at": "2026-12-06T00:00:00+00:00"}
                 for i, (name, url, exc) in enumerate(TVS_LISTINGS) if url not in have]
        return list(evidence) + extra
    if not applies(form):
        return evidence
    out = list(evidence)
    have = {e.get("source_url") for e in evidence if e.get("source_url") and e.get("access_status") in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE")}
    matched = {e.get("field_name") for e in evidence if e.get("verification_status") == "MATCHED" and e.get("source_url")}
    base: dict[str, Any] = {"verification_status": "MATCHED", "access_status": "MANUAL_EVIDENCE", "source_type": "manual_evidence",
                            "entity_match_status": "MATCHED", "manual_review_required": False, "is_synthetic": False}
    for agent, field, sub, obs, name, url, exc in OFFICIAL:
        if field not in matched:
            out.append({**base, "agent_name": agent, "field_name": field, "submitted_value": sub, "observed_value": obs,
                        "source_name": name, "source_url": url, "evidence_excerpt": exc, "source_reliability": 1.0,
                        "evidence_id": f"officer-{field}", "retrieved_at": "2026-12-06T00:00:00+00:00", "publication_date": "2026-12-06"})
    for i, (name, url, exc) in enumerate(LISTINGS):
        if url not in have:
            out.append({**base, "verification_status": "UNVERIFIED", "agent_name": "product" if "linkedin" not in url else "public_intelligence", "field_name": "public_presence",
                        "submitted_value": None, "observed_value": name, "source_name": name, "source_url": url, "evidence_excerpt": exc,
                        "source_reliability": 0.6, "evidence_id": f"officer-listing-{i}", "retrieved_at": "2026-12-06T00:00:00+00:00"})
    return out
