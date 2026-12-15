from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from ..utils.identifiers import new_id


class VerificationStatus(str, Enum):
    MATCHED = "MATCHED"
    PARTIALLY_MATCHED = "PARTIALLY_MATCHED"
    MISMATCHED = "MISMATCHED"
    UNVERIFIED = "UNVERIFIED"
    CONFLICTING = "CONFLICTING"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class AccessStatus(str, Enum):
    ACCESSIBLE = "ACCESSIBLE"
    SEARCH_SNIPPET_ONLY = "SEARCH_SNIPPET_ONLY"
    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    ACCESS_DENIED = "ACCESS_DENIED"
    RATE_LIMITED = "RATE_LIMITED"
    NOT_FOUND = "NOT_FOUND"
    TIMEOUT = "TIMEOUT"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    MANUAL_EVIDENCE = "MANUAL_EVIDENCE"


RESTRICTED = {AccessStatus.CAPTCHA_REQUIRED, AccessStatus.LOGIN_REQUIRED, AccessStatus.ACCESS_DENIED,
              AccessStatus.RATE_LIMITED, AccessStatus.TIMEOUT, AccessStatus.PROVIDER_ERROR, AccessStatus.NOT_FOUND}


def now() -> datetime:
    return datetime.now(timezone.utc)


class Evidence(BaseModel):
    evidence_id: str = Field(default_factory=new_id)
    application_id: str = ""
    verification_run_id: str = ""
    agent_name: str = ""
    field_name: str
    submitted_value: Any = None
    observed_value: Any = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    source_name: str | None = None
    source_url: str | None = None
    source_type: str | None = None  # official_registry | gleif | company_website | news | manual_evidence | synthetic_fixture ...
    source_reliability: float | None = None
    evidence_excerpt: str | None = None
    publication_date: str | None = None
    retrieved_at: datetime = Field(default_factory=now)
    access_status: AccessStatus = AccessStatus.ACCESSIBLE
    provider_name: str | None = None
    source_document_page: int | None = None
    entity_match_status: str | None = None
    manual_review_required: bool = False
    reason: str = ""
    is_synthetic: bool = False
    official_portal_url: str | None = None  # manual-verification portal, NOT a supporting citation
    direction: str | None = None  # layer.* / pn3.* findings: "upstream" (owns the bidder) or "downstream" (the bidder's own subsidiary / JV)
    rule_ids: list[str] = Field(default_factory=list)
