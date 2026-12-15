"""GST by PAN pivot, done in Python after the GST & PAN agent answers (no model).

Every GSTIN carries its holder's PAN in characters 3-12, so all of a company's GSTINs share one PAN. The agent reports every GSTIN it found;
here we (1) work out the company PAN (the PAN it reported, else the one most GSTINs carry), (2) drop GSTINs that carry a different PAN (they
belong to another company), (3) add the PAN as a finding cited to each GST page that printed a GSTIN containing it, and (4) pick the GSTIN of
the state in the CIN (config/gst_state_codes.json). The scorecard then scores only that home-state GSTIN.
"""
from __future__ import annotations

import re
from collections import Counter

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger

log = get_logger("gem.gst")

GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
PAN_RE = re.compile(r"\b([A-Z]{5}\d{4}[A-Z])\b")
GST_FIELDS = ("gst.registrations", "gst.status", "applicant.gstin")
USABLE = ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY")


def pan_of(gstin: str) -> str:
    return gstin[2:12]


def gstins_in(value) -> list[str]:
    return GSTIN_RE.findall(str(value or "").upper())


def _usable(e: Evidence) -> bool:
    return e.access_status.value in USABLE and e.observed_value not in (None, "", [])


def company_pan(evidence: list[Evidence]) -> str | None:
    """The PAN the agent reported (when some GSTIN carries it), else the PAN most of the reported GSTINs carry."""
    gst = [g for e in evidence if e.field_name in GST_FIELDS and _usable(e) for g in gstins_in(e.observed_value)]
    if not gst:
        return None
    counts = Counter(pan_of(g) for g in gst)
    reported = [m.group(1) for e in evidence if e.field_name == "applicant.pan" and _usable(e) for m in [PAN_RE.search(str(e.observed_value).upper())] if m]
    for p in reported:
        if p in counts:
            return p
    return counts.most_common(1)[0][0]


def home_code(cin: str) -> tuple[str, str] | None:
    from .profile_scorecard import home_gst
    return home_gst({"applicant": {"cin": cin}})


def select_home(gstins: list[str], cin: str) -> str | None:
    """The GSTIN whose first two digits are the GST code of the state in the CIN; None when there is none (or no usable CIN)."""
    h = home_code(cin)
    return next((g for g in gstins if h and g.startswith(h[0])), None)


def apply(evidence: list[Evidence], cin: str) -> tuple[list[Evidence], dict]:
    """-> (evidence with other-PAN GSTINs removed and PAN findings added, summary for the run log)."""
    pan = company_pan(evidence)
    summary = {"pan": pan, "gstins": [], "home_gstin": None, "dropped": 0, "pan_findings_added": 0}
    if not pan:
        return evidence, summary
    out: list[Evidence] = []
    seen: set[str] = set()
    for e in evidence:
        if e.field_name not in GST_FIELDS or not _usable(e) or not gstins_in(e.observed_value):
            out.append(e)
            continue
        parts = [p.strip() for p in re.split(r"[;\n]", str(e.observed_value)) if p.strip()]
        keep = [p for p in parts if not gstins_in(p) or all(pan_of(g) == pan for g in gstins_in(p))]
        other = [g for p in parts for g in gstins_in(p) if pan_of(g) != pan]
        if other:
            log.info("gst pivot: dropped %s from %s (PAN differs from %s)", ", ".join(other), e.source_url, pan)
        if not any(gstins_in(p) for p in keep):
            summary["dropped"] += 1
            out.append(e.model_copy(update={"access_status": AccessStatus.NOT_FOUND, "manual_review_required": True,
                                            "reason": f"{e.reason or ''} [dropped: GSTIN {', '.join(other)} carries a different PAN than {pan}]".strip()}))
            continue
        if other:
            e = e.model_copy(update={"observed_value": "; ".join(keep), "reason": f"{e.reason or ''} [removed {', '.join(other)}: another PAN]".strip()})
        out.append(e)
        seen.update(g for p in keep for g in gstins_in(p))
    summary["gstins"] = sorted(seen)
    summary["home_gstin"] = select_home(sorted(seen), cin)
    pan_urls = {e.source_url for e in out if e.field_name == "applicant.pan" and _usable(e)}
    for e in list(out):  # the page that prints a GSTIN prints the PAN inside it: cite it for the PAN too
        if e.field_name in GST_FIELDS and _usable(e) and e.source_url and e.source_url not in pan_urls:
            g = next((g for g in gstins_in(e.observed_value) if pan_of(g) == pan), None)
            if g:
                pan_urls.add(e.source_url)
                summary["pan_findings_added"] += 1
                out.append(Evidence(application_id=e.application_id, verification_run_id=e.verification_run_id, agent_name=e.agent_name,
                                    field_name="applicant.pan", observed_value=pan, verification_status=VerificationStatus.UNVERIFIED,
                                    source_name=e.source_name, source_url=e.source_url, source_type=e.source_type, access_status=e.access_status,
                                    source_reliability=e.source_reliability, provider_name=e.provider_name,
                                    evidence_excerpt=f"PAN {pan} = characters 3-12 of GSTIN {g}, which this page prints.",
                                    reason="PAN read from the GSTIN printed on the page (GST pivot, no model)."))
    return out, summary
