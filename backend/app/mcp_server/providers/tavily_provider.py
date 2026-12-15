from __future__ import annotations

from ..schemas.search_response import Access, SearchResult, ToolResponse
from .base_provider import BaseProvider


class TavilyProvider(BaseProvider):
    name = "tavily"
    credit_unit = "tavily_credits"

    def configured(self) -> bool:
        return bool(self.s.tavily_api_key)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.s.tavily_api_key}", "Content-Type": "application/json"}

    async def search(self, query: str, max_results: int = 5, application_id: str | None = None,
                     search_depth: str = "basic", include_domains: list[str] | None = None) -> ToolResponse:
        body = {"query": query, "search_depth": search_depth, "max_results": max_results, "include_answer": False}
        if include_domains:
            body["include_domains"] = include_domains

        async def call():
            data = await self._request("POST", f"{self.s.tavily_base_url}/search", json=body, headers=self._headers())
            return [SearchResult(title=r.get("title"), url=r.get("url"), text=(r.get("content") or "")[: self.s.max_excerpt_chars] or None,
                                 published_date=r.get("published_date"), source_type="web", access_status=Access.SEARCH_SNIPPET_ONLY,
                                 score=r.get("score")) for r in data.get("results", []) if r.get("url")]

        credits = 2 if search_depth == "advanced" else 1
        return await self.run("search", query, {"depth": search_depth, "n": max_results, "domains": include_domains}, credits, application_id, call)

    async def extract(self, urls: list[str], application_id: str | None = None) -> ToolResponse:
        async def call():
            data = await self._request("POST", f"{self.s.tavily_base_url}/extract", json={"urls": urls}, headers=self._headers())
            out = [SearchResult(title=None, url=r.get("url"), text=(r.get("raw_content") or "")[: self.s.max_excerpt_chars * 3] or None,
                                source_type="web", access_status=Access.ACCESSIBLE) for r in data.get("results", []) if r.get("url")]
            for f in data.get("failed_results", []):
                out.append(SearchResult(url=f.get("url"), text=None, source_type="web", access_status=Access.ACCESS_DENIED,
                                        extra={"error": str(f.get("error"))[:200]}))
            return out

        credits = max(1, (len(urls) + 4) // 5)
        return await self.run("extract", ",".join(urls), {"urls": sorted(urls)}, credits, application_id, call)
