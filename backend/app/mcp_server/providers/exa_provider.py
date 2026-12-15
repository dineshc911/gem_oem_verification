from __future__ import annotations

from ..schemas.search_response import Access, SearchResult, ToolResponse
from .base_provider import BaseProvider


class ExaProvider(BaseProvider):
    name = "exa"
    credit_unit = "exa_requests"

    def configured(self) -> bool:
        return bool(self.s.exa_api_key)

    def _headers(self) -> dict:
        return {"x-api-key": self.s.exa_api_key, "Content-Type": "application/json"}

    @staticmethod
    def _to_result(r: dict, limit: int, access: Access) -> SearchResult:
        text = r.get("text") or " ".join(r.get("highlights", []) or []) or r.get("summary")
        return SearchResult(title=r.get("title"), url=r.get("url"), text=(text or "")[:limit] or None,
                            published_date=r.get("publishedDate"), source_type="web", access_status=access, score=r.get("score"))

    async def search(self, query: str, max_results: int = 5, application_id: str | None = None,
                     include_domains: list[str] | None = None) -> ToolResponse:
        body = {"query": query, "numResults": max_results, "type": "auto",
                "contents": {"text": {"maxCharacters": self.s.max_excerpt_chars}}}
        if include_domains:
            body["includeDomains"] = include_domains

        async def call():
            data = await self._request("POST", f"{self.s.exa_base_url}/search", json=body, headers=self._headers())
            return [self._to_result(r, self.s.max_excerpt_chars, Access.ACCESSIBLE) for r in data.get("results", []) if r.get("url")]

        return await self.run("search", query, {"n": max_results, "domains": include_domains}, 1, application_id, call)

    async def get_contents(self, urls: list[str], application_id: str | None = None) -> ToolResponse:
        body = {"urls": urls, "text": {"maxCharacters": self.s.max_excerpt_chars * 3}}

        async def call():
            data = await self._request("POST", f"{self.s.exa_base_url}/contents", json=body, headers=self._headers())
            return [self._to_result(r, self.s.max_excerpt_chars * 3, Access.ACCESSIBLE) for r in data.get("results", []) if r.get("url")]

        return await self.run("contents", ",".join(urls), {"urls": sorted(urls)}, 1, application_id, call)
