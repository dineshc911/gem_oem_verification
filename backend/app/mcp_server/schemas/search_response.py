"""Normalised response for every research tool. Unknowns are explicit nulls; nothing is fabricated."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field


class ExecStatus(str, Enum):
    SUCCESS = "SUCCESS"
    NO_RESULTS = "NO_RESULTS"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"


class Access(str, Enum):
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


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class SearchResult(BaseModel):
    title: str | None = None
    url: str | None = None  # actual source URL from the provider response, never constructed
    text: str | None = None
    published_date: str | None = None
    retrieved_at: str = Field(default_factory=utcnow)
    source_type: str | None = None
    access_status: Access = Access.SEARCH_SNIPPET_ONLY
    score: float | None = None
    extra: dict | None = None


class ToolResponse(BaseModel):
    request_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    provider: str
    query: str | None = None
    status: ExecStatus = ExecStatus.SUCCESS
    results: list[SearchResult] = Field(default_factory=list)
    access_status: Access | None = None
    error_code: str | None = None
    error_message: str | None = None
    cache_hit: bool = False
    duration_ms: int = 0
    estimated_usage: dict = Field(default_factory=dict)  # e.g. {"unit": "tavily_credits", "amount": 1}
    fallback_chain: list[str] = Field(default_factory=list)
    evidence_gap: bool = False
    retrieved_at: str = Field(default_factory=utcnow)
