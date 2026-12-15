from __future__ import annotations

from fastapi import APIRouter, Depends

from ..dependencies import Container, container, officer
from ..schemas.verification import ManualEvidenceSubmission
from ..services import manual_review_service as mrs
from ..utils.exceptions import Conflict

router = APIRouter(prefix="/api/v1/applications", tags=["manual review"])


@router.get("/{application_id}/manual-tasks")
def manual_tasks(application_id: str, status: str | None = "OPEN", c: Container = Depends(container)):
    c.apps.get(application_id)
    tasks = c.storage.read_json(c.storage.app_dir(application_id) / "manual_tasks.json", [])
    return {"tasks": [t for t in tasks if not status or status == "ALL" or t["task_status"] == status]}


@router.post("/{application_id}/manual-review")
def submit_manual_review(application_id: str, body: ManualEvidenceSubmission, recalculate: bool = True,
                         reviewer: str = Depends(officer), c: Container = Depends(container)):
    rec = c.apps.get(application_id)
    if rec.status in ("APPROVED", "REJECTED"):
        raise Conflict("A final decision has already been recorded")
    path = c.storage.app_dir(application_id) / "manual_tasks.json"
    tasks = c.storage.read_json(path, [])
    task, evidence = mrs.apply_submission(tasks, body, reviewer)
    c.storage.write_json(path, tasks)
    c.executor.add_manual_evidence(application_id, evidence)
    c.audit.log(application_id, "manual_review.submitted", reviewer, task_id=task["task_id"], review_action=body.action, field=task["field_name"])
    result = c.executor.recalculate(application_id, reviewer) if recalculate else None
    return {"task": task, "recalculated": result}


@router.post("/{application_id}/recalculate")
def recalculate(application_id: str, reviewer: str = Depends(officer), c: Container = Depends(container)):
    c.apps.get(application_id)
    return c.executor.recalculate(application_id, reviewer)
