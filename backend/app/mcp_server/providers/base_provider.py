"""Base provider: HTTP with timeout, bounded retries + exponential backoff, concurrency limit, cache, budgets.

Credentials are only placed in request headers/bodies and are never logged, cached or returned.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from ..schemas.search_response import Access, ExecStatus, SearchResult, ToolResponse
from ..services.cache_manager import CacheManager
from ..services.usage_tracker import BudgetExceeded, UsageTracker

RETRY_STATUS = {429, 500, 502, 503, 504}


class ProviderError(Exception):
    def __init__(self, access: Access, code: str, message: str):
        super().__init__(message)
        self.access, self.code, self.message = access, code, message


def classify_http(status: int) -> tuple[Access, str]:
    if status in (401, 403):
        return Access.ACCESS_DENIED, f"HTTP_{status}"
    if status == 404:
        return Access.NOT_FOUND, "HTTP_404"
    if status == 429:
        return Access.RATE_LIMITED, "HTTP_429"
    return Access.PROVIDER_ERROR, f"HTTP_{status}"


class BaseProvider:
    name = "base"
    credit_unit = "requests"

    def __init__(self, settings, cache: CacheManager, usage: UsageTracker, client: httpx.AsyncClient | None = None):
        self.s, self.cache, self.usage = settings, cache, usage
        self._sem = asyncio.Semaphore(settings.max_provider_concurrency)
        self._client = client
        self.retries = 0

    def configured(self) -> bool:
        return True

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.s.http_timeout_seconds)
        return self._client

    async def aclose(self) -> None:
        if self._client:
            await self._client.aclose()

    async def _request(self, method: str, url: str, **kw) -> Any:
        last: ProviderError | None = None
        async with self._sem:
            for attempt in range(self.s.max_retries + 1):
                try:
                    r = await self.client.request(method, url, **kw)
                    if r.status_code in RETRY_STATUS and attempt < self.s.max_retries:
                        self.retries += 1
                        await asyncio.sleep(min(0.5 * 2 ** attempt, 4))
                        continue
                    if r.status_code >= 400:
                        a, c = classify_http(r.status_code)
                        raise ProviderError(a, c, f"{self.name} returned HTTP {r.status_code}")
                    return r.json()
                except httpx.TimeoutException:
                    last = ProviderError(Access.TIMEOUT, "TIMEOUT", f"{self.name} request timed out")
                except httpx.HTTPError as exc:
                    last = ProviderError(Access.PROVIDER_ERROR, "NETWORK_ERROR", f"{self.name} network error: {type(exc).__name__}")
                except ValueError:
                    raise ProviderError(Access.PROVIDER_ERROR, "BAD_JSON", f"{self.name} returned non-JSON") from None
                if attempt < self.s.max_retries:
                    self.retries += 1
                    await asyncio.sleep(min(0.5 * 2 ** attempt, 4))
        raise last or ProviderError(Access.PROVIDER_ERROR, "UNKNOWN", "unknown provider error")

    async def run(self, tool: str, query: str, params: dict, credits: float, application_id: str | None, call) -> ToolResponse:
        """Cache -> budget -> provider call -> normalised response. `call` returns list[SearchResult]."""
        t0 = time.monotonic()
        resp = ToolResponse(provider=self.name, query=query, estimated_usage={"unit": self.credit_unit, "amount": 0})

        def done(**kw) -> ToolResponse:
            for k, v in kw.items():
                setattr(resp, k, v)
            resp.duration_ms = int((time.monotonic() - t0) * 1000)
            return resp

        if not self.configured():
            return done(status=ExecStatus.SKIPPED, error_code="NOT_CONFIGURED",
                        error_message=f"{self.name} credentials are not configured", access_status=Access.PROVIDER_ERROR)
        key = self.cache.key(self.name, tool, {"query": query, **params})
        cached = self.cache.get(key)
        if cached is not None:
            r = ToolResponse(**cached)
            r.cache_hit, r.duration_ms = True, int((time.monotonic() - t0) * 1000)
            r.estimated_usage = {"unit": self.credit_unit, "amount": 0}
            return r
        try:
            self.usage.reserve(self.name, credits, application_id)
        except BudgetExceeded as exc:
            return done(status=ExecStatus.ERROR, error_code="BUDGET_EXHAUSTED", error_message=str(exc),
                        access_status=Access.RATE_LIMITED)
        try:
            results: list[SearchResult] = await call()
        except ProviderError as exc:
            if exc.access in (Access.NOT_FOUND,):
                return done(status=ExecStatus.NO_RESULTS, access_status=exc.access, error_code=exc.code, error_message=exc.message,
                            estimated_usage={"unit": self.credit_unit, "amount": credits})
            self.usage.refund(self.name, credits, application_id)
            return done(status=ExecStatus.ERROR, access_status=exc.access, error_code=exc.code, error_message=exc.message)
        resp.results = results
        done(status=ExecStatus.SUCCESS if results else ExecStatus.NO_RESULTS, estimated_usage={"unit": self.credit_unit, "amount": credits},
             access_status=(Access.ACCESSIBLE if any(r.access_status == Access.ACCESSIBLE for r in results)
                            else Access.SEARCH_SNIPPET_ONLY) if results else Access.NOT_FOUND)
        self.cache.set(key, resp.model_dump(mode="json"))
        return resp
