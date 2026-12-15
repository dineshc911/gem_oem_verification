"""Reusable async Probe42 client.

Only what the supplied field listing documents is implemented: endpoint paths (overridable in settings) and field names.
NOT in the listing, therefore never guessed: the base URL, the auth header value format (PROBE42_API_KEY_HEADER, default is the
pre-existing project setting and is UNCONFIRMED), query-parameter names for search / director network / documents, and the
document-ID field. A call that needs an unset parameter name raises Probe42ConfigError instead of inventing one.
"""
from __future__ import annotations

import asyncio
import json
import random
from typing import Any

import httpx

from ..config import Settings
from ..utils.cache import TTLCache
from ..utils.logger import get_logger

log = get_logger("gem.probe42")


class Probe42Error(Exception):
    kind = "ERROR"

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Probe42ConfigError(Probe42Error):
    kind = "NOT_CONFIGURED"


class Probe42AuthError(Probe42Error):
    kind = "AUTH_FAILED"


class Probe42NotFound(Probe42Error):
    kind = "NOT_FOUND"


class Probe42RateLimited(Probe42Error):
    kind = "RATE_LIMITED"


class Probe42BudgetExceeded(Probe42Error):
    kind = "BUDGET_EXCEEDED"


class Probe42Client:
    source_label = "Probe42 company registry (comprehensive)"
    endpoint_label = "/companies/{CinOrPan}/comprehensive-details"

    def __init__(self, settings: Settings, cache: TTLCache | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.cache = cache if cache is not None else TTLCache(settings.verification_cache_ttl_seconds)
        self._transport = transport
        self.usage: dict[str, int] = {}
        self.calls = 0

    # ---- plumbing
    def configured(self) -> bool:
        return bool(self.s.probe42_api_key and self.s.probe42_base_url and self.s.probe42_api_key_header)

    def _headers(self) -> dict:
        h = {"Accept": "application/json", self.s.probe42_api_key_header: self.s.probe42_api_key}
        if self.s.probe42_api_version:
            h["x-api-version"] = self.s.probe42_api_version
        return h

    async def _get(self, key: str, path: str, params: dict | None = None, *, raw: bool = False, cache_key: str | None = None) -> Any:
        if not self.configured():
            raise Probe42ConfigError("Probe42 is not configured (PROBE42_API_KEY, PROBE42_BASE_URL, PROBE42_API_KEY_HEADER)")
        if cache_key:
            hit = self.cache.get(cache_key)
            if hit is not None:
                if isinstance(hit, Exception):
                    raise hit
                return hit
        url = self.s.probe42_base_url.rstrip("/") + path
        last: Exception | None = None
        for attempt in range(max(1, self.s.probe42_max_retries)):
            if self.calls >= self.s.probe42_request_budget:
                raise Probe42BudgetExceeded(f"Probe42 request budget ({self.s.probe42_request_budget}) exhausted")
            self.calls += 1
            self.usage[key] = self.usage.get(key, 0) + 1
            try:
                async with httpx.AsyncClient(timeout=self.s.probe42_timeout, transport=self._transport) as c:
                    r = await c.get(url, params=params, headers=self._headers())
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = Probe42Error(f"network error: {type(e).__name__}")
            else:
                if r.status_code in (401, 403):
                    raise Probe42AuthError(f"Probe42 rejected the credentials (HTTP {r.status_code})", r.status_code)
                if r.status_code == 404:
                    err = Probe42NotFound("Probe42 has no record for this identifier", 404)
                    if cache_key:
                        self.cache.set(cache_key, err)
                    raise err
                if r.status_code == 429 or r.status_code >= 500:
                    last = Probe42RateLimited("rate limited", 429) if r.status_code == 429 else Probe42Error(f"HTTP {r.status_code}", r.status_code)
                    ra = r.headers.get("Retry-After")
                    if ra and ra.isdigit() and attempt + 1 < self.s.probe42_max_retries:
                        await asyncio.sleep(min(int(ra), 30))
                        continue
                elif r.status_code >= 400:
                    raise Probe42Error(f"Probe42 returned HTTP {r.status_code}", r.status_code)
                else:
                    out = r if raw else r.json()
                    if cache_key and not raw:
                        self.cache.set(cache_key, out)
                    return out
            if attempt + 1 < self.s.probe42_max_retries:
                await asyncio.sleep(min(0.5 * 2 ** attempt, 8) + random.random() * 0.2)
        raise last or Probe42Error("Probe42 request failed")

    def _need(self, setting: str, env: str) -> str:
        v = getattr(self.s, setting)
        if not v:
            raise Probe42ConfigError(f"{env} is not set: the query-parameter name is not in the supplied field listing and is not guessed")
        return v

    # ---- documented endpoints (numbers match the brief)
    async def company_comprehensive(self, cin_or_pan: str) -> dict:  # API 1
        return await self._get("company_comprehensive", self.s.probe42_company_path.format(id=cin_or_pan), cache_key=f"co:{cin_or_pan}")

    async def director_details(self, din_or_pan: str) -> dict:  # API 2
        return await self._get("director_details", self.s.probe42_director_path.format(id=din_or_pan), cache_key=f"dir:{din_or_pan}")

    async def company_datastatus(self, cin_or_pan: str) -> dict:  # API 3
        return await self._get("datastatus", self.s.probe42_datastatus_path.format(id=cin_or_pan), cache_key=f"ds:{cin_or_pan}")

    async def financial_document(self, cin_or_pan: str, doc_id: str, doc_type: str | None = None):  # API 4 (raw httpx.Response)
        params = {self._need("probe42_document_id_param", "PROBE42_DOCUMENT_ID_PARAM"): doc_id}
        if doc_type and self.s.probe42_document_type_param:
            params[self.s.probe42_document_type_param] = doc_type
        return await self._get("financial_document", self.s.probe42_document_by_id_path.format(id=cin_or_pan), params, raw=True)

    async def incorporation_documents(self, cin_or_pan: str, doc_type: str | None = None):  # API 5 (raw httpx.Response)
        params = {self._need("probe42_document_type_param", "PROBE42_DOCUMENT_TYPE_PARAM"): doc_type} if doc_type else None
        return await self._get("incorporation_documents", self.s.probe42_documents_path.format(id=cin_or_pan), params, raw=True)

    async def llp_comprehensive(self, llpin_or_pan: str) -> dict:  # API 6
        return await self._get("llp_comprehensive", self.s.probe42_llp_path.format(id=llpin_or_pan), cache_key=f"llp:{llpin_or_pan}")

    async def director_network(self, din_or_pan: str) -> dict:  # API 7
        p = {self._need("probe42_network_id_param", "PROBE42_NETWORK_ID_PARAM"): din_or_pan}
        return await self._get("director_network", self.s.probe42_director_network_path, p, cache_key=f"net:{din_or_pan}")

    async def search_entities(self, legal_name: str, pincode: str | None = None) -> dict:  # API 8
        """Parameter shape observed against the sandbox (2026-12): filters=<JSON> with keys nameStartsWith and pinCode.
        Not from official documentation: re-confirm against the production docs."""
        f = {"nameStartsWith": legal_name}
        if pincode:
            f["pinCode"] = str(pincode)
        p = {self._need("probe42_search_filters_param", "PROBE42_SEARCH_FILTERS_PARAM"): json.dumps(f)}
        return await self._get("search_entities", self.s.probe42_search_path, p, cache_key=f"search:{legal_name}:{pincode}")


def unwrap(resp: dict) -> tuple[dict, dict]:
    """(body, metadata). Real envelope is not confirmed: accept {"data": {...}, "metadata": {...}} or a bare body."""
    if not isinstance(resp, dict):
        return {}, {}
    body = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    meta = resp.get("metadata") or body.get("metadata") or {}
    return body, meta if isinstance(meta, dict) else {}
