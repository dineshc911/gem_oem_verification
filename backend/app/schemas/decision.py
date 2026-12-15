from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class FinalDecision(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    ADDITIONAL_DOCUMENTS_REQUIRED = "ADDITIONAL_DOCUMENTS_REQUIRED"
    REVIEW_PENDING = "REVIEW_PENDING"


class DecisionRequest(BaseModel):
    decision: FinalDecision
    reason: str = Field(min_length=5)
    verification_run_id: str  # the run the officer reviewed; stale runs are refused
    revision: int | None = None
