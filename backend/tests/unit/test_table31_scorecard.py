"""The 30-check scorecard: points and status weights from config, distinct domains per check, and the notes column."""
from pathlib import Path

from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
from backend.app.services import profile_scorecard as ps

CFG = Path(__file__).resolve().parents[2] / "config"


def ev(field, value, url, rel=0.7, name=None, status=VerificationStatus.UNVERIFIED, source_type="registry_aggregator"):
    return Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name=field, observed_value=value,
                    source_name=name or url, source_url=url, source_type=source_type, source_reliability=rel,
                    verification_status=status, access_status=AccessStatus.ACCESSIBLE)


def item(prof, iid):
    return next(i for s in prof["sections"] for i in s["items"] if i["id"] == iid)


def _compute(evidence, cin="", name="Acme"):
    cfg = ps.load_profile_config(CFG)
    form = {"applicant": {"name": name, "cin": cin, "country": "India", "directors": []}, "holders": [], "docs": {}}
    return ps.compute(cfg, evidence, [], form, {"effective_ownership": []}, {"China"})


