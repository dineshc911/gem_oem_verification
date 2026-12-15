from __future__ import annotations

from pydantic import BaseModel, Field


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=400)
    max_results: int = Field(default=5, ge=1, le=10)
    application_id: str | None = None
    search_depth: str = "basic"  # basic keeps provider credit use low
    include_domains: list[str] | None = None
