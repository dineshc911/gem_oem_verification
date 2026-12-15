"""Manual verification tasks and reviewer overlays (corrections that feed recalculation)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from ..schemas.evidence import RESTRICTED, AccessStatus, Evidence, VerificationStatus
from ..schemas.verification import ManualEvidenceSubmission, ManualTask
from ..services.citation_validator import OFFICIAL_PORTALS
from ..utils.exceptions import AppError, NotFound

PORTAL_BY_FIELD = (("mca", "gleif"), ("cin", "gleif"), ("director", "gleif"), ("gst", "gst"), ("gleif", "gleif"),
                   ("lei", "gleif"), ("dpiit", "dpiit"), ("certificate", "bis"))


def portal_for(field: str) -> str | None:
    f = field.lower()
    for key, portal in PORTAL_BY_FIELD:
        if key in f:
            return OFFICIAL_PORTALS[portal]
    return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_tasks(application_id: str, run_id: str, evidence: list[Evidence], analysis: dict, existing: list[dict] | None = None,
                presence_field=None) -> list[dict]:
    """Tasks for restricted/unverified/conflicting evidence and for every unresolved test.
    Presence fields (website, marketplaces, social, news, registry facts) only raise a task when sources disagree or a
    status/adverse finding was reported: a page that could not be read is not something an officer must chase."""
    tasks: dict[str, ManualTask] = {}
    for e in evidence:
        restricted = e.access_status in RESTRICTED or e.verification_status in (VerificationStatus.CONFLICTING,)
        if not (e.manual_review_required or restricted):
            continue
        if presence_field and presence_field(e.field_name) and e.verification_status not in (VerificationStatus.CONFLICTING, VerificationStatus.MISMATCHED):
            continue
        if e.field_name in tasks:
            continue
        why = e.reason or f"Source status {e.access_status.value}"
        tasks[e.field_name] = ManualTask(
            application_id=application_id, verification_run_id=run_id, field_name=e.field_name,
            submitted_value=e.submitted_value, reason=f"{e.access_status.value}: {why}",
            required_evidence="Verified value from the official portal or a document copy, with the source reference.",
            official_portal_url=e.official_portal_url or portal_for(e.field_name), created_at=_now(), rule_ids=e.rule_ids)
    for t in analysis["tests"]:
        if t["result"] != "gap" or t["id"] == "T8":
            continue
        for action in t["actions"]:
            key = f"{t['id']}: {action}"
            tasks.setdefault(key, ManualTask(
                application_id=application_id, verification_run_id=run_id, field_name=key,
                submitted_value=None, reason=t["gap"] or t["reason"], required_evidence=action,
                official_portal_url=portal_for(action) or portal_for(t["title"]), created_at=_now(), rule_ids=[t["id"]]))
    old = {x["field_name"]: x for x in (existing or [])}
    out = []
    for k, task in tasks.items():
        carried = old.get(k)
        out.append(carried if carried and carried.get("task_status") != "OPEN" else task.model_dump())
    # keep resolved tasks from earlier revisions that are no longer regenerated
    names = {t["field_name"] for t in out}
    out += [x for x in (existing or []) if x["field_name"] not in names]
    return out


def apply_submission(tasks: list[dict], sub: ManualEvidenceSubmission, reviewer_id: str) -> tuple[dict, Evidence]:
    task = next((t for t in tasks if t["task_id"] == sub.task_id), None)
    if not task:
        raise NotFound("Manual task not found")
    if task["task_status"] == "RESOLVED":
        raise AppError("Task already resolved", code="task_resolved", status_code=409)
    status = {"CONFIRM_MATCH": "RESOLVED", "CONFIRM_MISMATCH": "RESOLVED", "RECORD_UNAVAILABLE": "UNAVAILABLE",
              "REQUEST_DOCUMENTS": "DOCUMENTS_REQUESTED"}[sub.action]
    task.update(task_status=status, reviewer_id=reviewer_id, reviewer_comments=sub.comments, observed_value=sub.observed_value,
                resolved_at=_now() if status == "RESOLVED" else None, overlay=sub.overlay if status == "RESOLVED" else None)
    task["supporting_evidence"].append({"url": sub.evidence_url, "note": sub.evidence_note, "submitted_at": _now()})
    vs = {"CONFIRM_MATCH": VerificationStatus.MATCHED, "CONFIRM_MISMATCH": VerificationStatus.MISMATCHED}.get(sub.action, VerificationStatus.UNVERIFIED)
    ev = Evidence(application_id=task["application_id"], verification_run_id=task["verification_run_id"], agent_name=f"reviewer:{reviewer_id}",
                  field_name=task["field_name"], submitted_value=task["submitted_value"], observed_value=sub.observed_value,
                  verification_status=vs, source_name="Manual reviewer evidence", source_url=sub.evidence_url,
                  source_type="manual_evidence", source_reliability=0.9, evidence_excerpt=sub.evidence_note,
                  access_status=AccessStatus.MANUAL_EVIDENCE, provider_name="manual", reason=sub.comments or sub.action,
                  manual_review_required=sub.action in ("RECORD_UNAVAILABLE", "REQUEST_DOCUMENTS"), rule_ids=task.get("rule_ids", []))
    return task, ev


def apply_overlays(form: dict, tasks: list[dict]) -> dict:
    """Return a copy of the form with reviewer corrections from RESOLVED tasks applied."""
    f = copy.deepcopy(form)
    for t in tasks:
        ov = t.get("overlay")
        if t.get("task_status") != "RESOLVED" or not ov:
            continue
        for key, val in ov.items():
            if key == "person":
                continue
            if key.startswith("docs."):
                tgt = f["docs"]
                parts = key.split(".")[1:]
                for p in parts[:-1]:
                    tgt = tgt.setdefault(p, {})
                tgt[parts[-1]] = val
            elif key.startswith("applicant."):
                f["applicant"][key.split(".", 1)[1]] = val
            elif key.startswith("mca."):
                f["mca"][key.split(".", 1)[1]] = val
        person = ov.get("person")
        if person:
            upd = {k: ov[k] for k in ("nationality", "proof") if k in ov}
            for h in f["holders"]:
                if h["name"].lower() == person.lower() and h["kind"] == "person":
                    if "nationality" in upd:
                        h["country"] = upd["nationality"]
                    if "proof" in upd:
                        h["proof"] = upd["proof"]
            people = list(f["applicant"].get("directors", [])) + [d for e in f["entities"] for d in e.get("directors", [])]
            for d in people:
                if d["name"].lower() == person.lower():
                    d.update(upd)
    return f
