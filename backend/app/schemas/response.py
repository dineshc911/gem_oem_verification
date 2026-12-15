from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Status = Literal["VERIFIED", "MISMATCH", "RETRIEVED", "NEEDS_REVIEW", "UNKNOWN", "ERROR"]


class VerificationCheck(BaseModel):
    check: str
    status: Status
    detail: str | None = None
    evidence_refs: list[str | None] = Field(default_factory=list)
    model_config = {"extra": "allow"}


class VerificationAccepted(BaseModel):
    verification_id: str
    state: Literal["RUNNING", "COMPLETED", "FAILED"]


class VerificationResult(BaseModel):
    """Top-level result. Unknown values are null, never zero/false."""
    verification_id: str
    state: str = "COMPLETED"
    verification_status: Status = "NEEDS_REVIEW"
    human_review_required: bool = True
    submitted: dict[str, str] = Field(default_factory=dict)
    company: dict[str, Any] = Field(default_factory=dict)
    incorporation: dict[str, Any] | None = None
    gst_details: list[dict[str, Any]] = Field(default_factory=list)
    directors: list[dict[str, Any]] = Field(default_factory=list)
    shareholders: list[dict[str, Any]] = Field(default_factory=list)
    shareholding_pattern: dict[str, Any] | None = None
    director_shareholdings: list[dict[str, Any]] = Field(default_factory=list)
    director_associations: list[dict[str, Any]] = Field(default_factory=list)
    related_companies: list[dict[str, Any]] = Field(default_factory=list)
    ownership_analysis: dict[str, Any] = Field(default_factory=dict)
    land_border_verification: dict[str, Any] = Field(default_factory=dict)
    three_way_results: dict[str, Any] = Field(default_factory=dict)
    document_findings: dict[str, Any] | None = None
    verification_checks: list[VerificationCheck] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    summary: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    data_last_updated: str | None = None
    verified_at: str | None = None
    error: str | None = None
