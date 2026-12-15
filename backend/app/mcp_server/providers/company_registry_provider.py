"""Company registry provider slot (Probe42 by default; any licensed MCA-data vendor can replace it).

Status: NOT TESTED against a live Probe42 account. The base URL, paths and auth header follow Probe42's published
sandbox/production pattern ("/companies/{CinOrPan}/base-details") but every part is configurable in .env so it can be
corrected from Probe42's onboarding documentation without code changes. Until PROBE42_API_KEY is set the tool returns
SKIPPED / NOT_CONFIGURED and the agents report registry fields as an evidence gap (never as a mismatch).
"""
from __future__ import annotations

import json

from ..schemas.search_response import Access, SearchResult, ToolResponse
from .base_provider import BaseProvider

DETAIL_PATHS = {"base": "probe42_base_details_path", "comprehensive": "probe42_comprehensive_details_path"}


class CompanyRegistryProvider(BaseProvider):
    name = "probe42"
    credit_unit = "probe42_calls"

    def configured(self) -> bool:
        return bool(self.s.probe42_api_key and self.s.probe42_base_url)

    def _headers(self) -> dict:
        h = {"Accept": "application/json", self.s.probe42_api_key_header: self.s.probe42_api_key}
        if self.s.probe42_api_version:
            h["x-api-version"] = self.s.probe42_api_version
        return h

    async def lookup(self, cin_or_pan: str, detail: str = "base", application_id: str | None = None) -> ToolResponse:
        ident = (cin_or_pan or "").strip().upper()
        kind = "llps" if len(ident) == 8 and ident[:3].isalpha() and "-" in ident else "companies"  # LLPIN looks like AAA-1234
        path = getattr(self.s, DETAIL_PATHS.get(detail, DETAIL_PATHS["base"])).format(entity=kind, id=ident)
        url = self.s.probe42_base_url.rstrip("/") + path

        async def call():
            data = await self._request("GET", url, headers=self._headers())
            body = data.get("data", data) if isinstance(data, dict) else data
            # the vendor schema is not hard-coded: the raw record (truncated) goes to the agent, which extracts fields as facts
            text = json.dumps(body, default=str)[: self.s.max_excerpt_chars * 4]
            return [SearchResult(title=f"Company registry record ({detail}) for {ident}", url=url, text=text,
                                 source_type="registry_aggregator", access_status=Access.ACCESSIBLE,
                                 extra={"identifier": ident, "detail": detail, "vendor": "probe42"})]

        return await self.run("lookup", ident, {"detail": detail}, 1, application_id, call)


def not_configured_response(ident: str) -> ToolResponse:
    return ToolResponse(provider="probe42", query=ident, status="SKIPPED", error_code="NOT_CONFIGURED", evidence_gap=True,
                        access_status=Access.PROVIDER_ERROR,
                        error_message="No company registry provider is configured (set PROBE42_API_KEY and PROBE42_BASE_URL). Report registry fields as unverified.")
