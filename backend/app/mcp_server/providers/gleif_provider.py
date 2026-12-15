"""GLEIF public REST API (no key). GLEIF parent links are reported accounting-consolidation relationships,
NOT complete beneficial ownership; a missing LEI is not evidence that a company is invalid."""
from __future__ import annotations

from ..schemas.search_response import Access, SearchResult, ToolResponse
from .base_provider import BaseProvider, ProviderError

HEADERS = {"Accept": "application/vnd.api+json"}
PAGE = "https://search.gleif.org/#/record/"


class GleifProvider(BaseProvider):
    name = "gleif"
    credit_unit = "gleif_requests"

    def _record(self, rec: dict, note: str | None = None) -> SearchResult:
        a = rec.get("attributes", {})
        ent, reg = a.get("entity", {}), a.get("registration", {})
        lei = a.get("lei") or rec.get("id")
        text = (f"LEI {lei}; legal name: {ent.get('legalName', {}).get('name')}; jurisdiction: {ent.get('jurisdiction')}; "
                f"legal address country: {ent.get('legalAddress', {}).get('country')}; entity status: {ent.get('status')}; "
                f"registration status: {reg.get('status')}; registration authority id: {ent.get('registeredAs')}")
        if note:
            text += f"; {note}"
        return SearchResult(title=ent.get("legalName", {}).get("name"),
                            url=rec.get("links", {}).get("self") or (f"{self.s.gleif_base_url}/lei-records/{lei}" if lei else None),
                            text=text, published_date=reg.get("lastUpdateDate"), source_type="gleif", access_status=Access.ACCESSIBLE,
                            extra={"lei": lei, "legal_name": ent.get("legalName", {}).get("name"), "jurisdiction": ent.get("jurisdiction"),
                                   "country": ent.get("legalAddress", {}).get("country"), "entity_status": ent.get("status"),
                                   "registered_as": ent.get("registeredAs"), "search_page": PAGE + str(lei)})

    async def search_entity(self, name: str, country: str | None = None, application_id: str | None = None, max_results: int = 5) -> ToolResponse:
        params = {"filter[fulltext]": name, "page[size]": max_results}
        if country:
            params["filter[entity.legalAddress.country]"] = country.upper()

        async def call():
            data = await self._request("GET", f"{self.s.gleif_base_url}/lei-records", params=params, headers=HEADERS)
            return [self._record(r) for r in data.get("data", [])]

        return await self.run("search", name, {"country": country, "n": max_results}, 1, application_id, call)

    async def get_entity(self, lei: str, application_id: str | None = None) -> ToolResponse:
        async def call():
            data = await self._request("GET", f"{self.s.gleif_base_url}/lei-records/{lei}", headers=HEADERS)
            return [self._record(data["data"])] if data.get("data") else []

        return await self.run("entity", lei, {}, 1, application_id, call)

    async def _relationship(self, lei: str, kind: str, application_id: str | None) -> ToolResponse:
        path = {"direct-parent": "direct-parent", "ultimate-parent": "ultimate-parent", "children": "direct-children"}[kind]

        async def call():
            try:
                data = await self._request("GET", f"{self.s.gleif_base_url}/lei-records/{lei}/{path}", headers=HEADERS)
            except ProviderError as exc:
                if exc.access == Access.NOT_FOUND:  # 404 = no reported relationship (valid answer)
                    return []
                raise
            d = data.get("data")
            recs = d if isinstance(d, list) else ([d] if d else [])
            return [self._record(r, f"relationship type: reported {kind} (accounting consolidation; not beneficial ownership)") for r in recs]

        return await self.run(f"rel-{kind}", lei, {}, 1, application_id, call)

    async def parents(self, lei: str, application_id: str | None = None) -> list[ToolResponse]:
        return [await self._relationship(lei, "direct-parent", application_id), await self._relationship(lei, "ultimate-parent", application_id)]

    async def children(self, lei: str, application_id: str | None = None) -> ToolResponse:
        return await self._relationship(lei, "children", application_id)
