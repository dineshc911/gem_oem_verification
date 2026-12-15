from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from ..dependencies import Container, container, officer
from ..schemas.decision import DecisionRequest, FinalDecision
from ..utils.exceptions import Conflict

router = APIRouter(prefix="/api/v1/applications", tags=["decisions"])

STATUS = {FinalDecision.APPROVED: "APPROVED", FinalDecision.REJECTED: "REJECTED",
          FinalDecision.ADDITIONAL_DOCUMENTS_REQUIRED: "ADDITIONAL_DOCUMENTS_REQUIRED", FinalDecision.REVIEW_PENDING: "PENDING_HUMAN_REVIEW"}


@router.post("/{application_id}/decision", status_code=201)
def submit_decision(application_id: str, body: DecisionRequest, reviewer: str = Depends(officer), c: Container = Depends(container)):
    """Only an authorised human officer can call this; AI agents have no officer credentials."""
    rec = c.apps.get(application_id)
    if not rec.latest_run_id:
        raise Conflict("No verification run exists to decide on")
    if body.verification_run_id != rec.latest_run_id:
        raise Conflict("Stale decision refused: a newer verification run exists", code="stale_run")
    rev = c.results.latest_revision(application_id, rec.latest_run_id)
    if body.revision is not None and body.revision != rev:
        raise Conflict(f"Stale decision refused: results were recalculated (latest revision is {rev})", code="stale_revision")
    if rec.status in ("APPROVED", "REJECTED"):
        raise Conflict("A final decision has already been recorded", code="already_decided")
    sc = c.results.load(application_id, rec.latest_run_id, "scorecard", rev)
    recd = c.results.load(application_id, rec.latest_run_id, "recommendation", rev)
    record = {"decision": body.decision.value, "reviewer_id": reviewer, "reason": body.reason, "verification_run_id": rec.latest_run_id,
              "revision": rev, "weightage_version": sc["weightage_version"], "rules_version": sc["rules_version"],
              "rules_approved": sc["rules_approved"], "ai_recommendation": recd["recommendation"],
              "timestamp": datetime.now(timezone.utc).isoformat()}
    c.storage.append_jsonl(c.storage.app_dir(application_id) / "decisions.jsonl", record)  # append-only
    c.audit.log(application_id, "decision.recorded", reviewer, **{k: v for k, v in record.items() if k != "timestamp"})
    rec.status = STATUS[body.decision]
    c.apps.save(rec)
    return record


@router.get("/{application_id}/audit")
def audit(application_id: str, c: Container = Depends(container)):
    c.apps.get(application_id)
    return {"audit": c.audit.history(application_id),
            "decisions": c.storage.read_jsonl(c.storage.app_dir(application_id) / "decisions.jsonl")}
