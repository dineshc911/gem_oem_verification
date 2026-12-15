"""Citation validation: a citation URL must come from an actual provider response, an official source
configuration, or authorised manual evidence. Homepages are not supporting evidence."""
from __future__ import annotations

from urllib.parse import urlparse

from ..schemas.evidence import Evidence

OFFICIAL_PORTALS = {
    "mca": "https://www.mca.gov.in/content/mca/global/en/mca/master-data/MDS.html",
    "gst": "https://services.gst.gov.in/services/searchtp",
    "gleif": "https://search.gleif.org/",
    "dpiit": "https://www.dpiit.gov.in/",
    "bis": "https://www.bis.gov.in/",
}


def is_homepage(url: str) -> bool:
    p = urlparse(url)
    return p.path in ("", "/") and not p.query


def validate(ev: Evidence, provider_urls: set[str], official_urls: set[str] | None = None) -> tuple[bool, str]:
    """Return (ok, reason). Fixtures are accepted only if labelled synthetic."""
    url = ev.source_url
    if not url:
        return True, "No citation URL attached (evidence gap or manual note)."
    if urlparse(url).scheme not in ("http", "https"):
        return False, "Citation URL is not http(s)."
    if ev.is_synthetic or ev.source_type == "synthetic_fixture":
        return True, "Synthetic fixture URL (clearly labelled; not a live citation)."
    if ev.access_status.value == "MANUAL_EVIDENCE":
        return True, "Authorised manual evidence."
    if is_homepage(url) and ev.field_name not in ("public_presence",):
        return False, "Citation is a homepage and cannot support a specific finding."
    allowed = provider_urls | (official_urls or set())
    if url not in allowed:
        return False, "Citation URL was not returned by any provider or official source configuration."
    return True, "Citation originates from a provider response."


def apply(evidence: list[Evidence], provider_urls: set[str], official_urls: set[str] | None = None) -> list[Evidence]:
    """Strip unsupported citations: the finding is kept but demoted to UNVERIFIED and flagged for manual review."""
    out = []
    for ev in evidence:
        ok, why = validate(ev, provider_urls, official_urls)
        if not ok:
            ev = ev.model_copy(update={"source_url": None, "verification_status": "UNVERIFIED",
                                       "manual_review_required": True,
                                       "reason": f"{ev.reason} [citation rejected: {why}]".strip()})
        out.append(ev)
    return out
