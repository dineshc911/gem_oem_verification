from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from ..utils.identifiers import new_id


class Recommendation(str, Enum):
    RECOMMEND_APPROVAL = "RECOMMEND_APPROVAL"
    NEEDS_HUMAN_VERIFICATION = "NEEDS_HUMAN_VERIFICATION"
    RECOMMEND_REJECTION = "RECOMMEND_REJECTION"


class RuleStatus(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    UNRESOLVED = "UNRESOLVED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Mode(str, Enum):
    LIVE = "LIVE"
    REPLAY = "REPLAY"
    REPLAY_FIXTURE = "REPLAY_FIXTURE"  # a recorded live run replayed offline (scripts/record_fixture.py)


class RuleResult(BaseModel):
    rule_id: str
    name: str
    clause: str
    status: RuleStatus
    mandatory: bool
    failure_severity: str
    demo_only: bool
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    exception_applied: str | None = None


class FieldResult(BaseModel):
    field_name: str
    submitted_value: Any = None
    observed_value: Any = None
    status: str
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)


class ManualTask(BaseModel):
    task_id: str = Field(default_factory=new_id)
    application_id: str
    verification_run_id: str
    field_name: str
    submitted_value: Any = None
    reason: str
    required_evidence: str
    official_portal_url: str | None = None
    task_status: str = "OPEN"  # OPEN | RESOLVED | UNAVAILABLE | DOCUMENTS_REQUESTED
    reviewer_id: str | None = None
    reviewer_comments: str | None = None
    observed_value: Any = None
    supporting_evidence: list[dict] = Field(default_factory=list)
    created_at: str
    resolved_at: str | None = None
    rule_ids: list[str] = Field(default_factory=list)
    overlay: dict | None = None  # machine-readable correction applied on resolution


class ManualEvidenceSubmission(BaseModel):
    task_id: str
    action: str = Field(pattern="^(CONFIRM_MATCH|CONFIRM_MISMATCH|RECORD_UNAVAILABLE|REQUEST_DOCUMENTS)$")
    observed_value: Any = None
    comments: str = ""
    evidence_url: str | None = None
    evidence_note: str | None = None
    # structured correction, e.g. {"person": "Vikram Shah", "nationality": "India", "proof": "passport"}
    # or {"docs.annV": true}
    overlay: dict | None = None
