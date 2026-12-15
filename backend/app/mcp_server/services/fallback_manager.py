"""Configurable search routing. Fallback only when a provider errors or returns insufficient evidence."""
from __future__ import annotations

from typing import Awaitable, Callable

from ..schemas.search_response import ExecStatus, ToolResponse

DEFAULT_ROUTES = {
    "general": ["tavily", "exa"],
    "legal_entity": ["gleif", "dataset", "tavily", "exa"],
    "product": ["tavily", "exa", "official_docs"],
}


def sufficient(resp: ToolResponse, min_results: int = 1) -> bool:
    good = [r for r in resp.results if r.url and r.text]
    return resp.status == ExecStatus.SUCCESS and len(good) >= min_results


async def run_route(route: list[str], handlers: dict[str, Callable[[], Awaitable[ToolResponse]]]) -> ToolResponse:
    """Try each step in order; stop at the first sufficient answer. Never invokes every provider unnecessarily."""
    chain: list[str] = []
    last: ToolResponse | None = None
    for step in route:
        h = handlers.get(step)
        if h is None:
            continue
        resp = await h()
        chain.append(f"{step}:{resp.status.value}")
        last = resp
        if sufficient(resp):
            resp.fallback_chain = chain
            return resp
    out = last or ToolResponse(provider="router", status=ExecStatus.NO_RESULTS)
    out.fallback_chain = chain
    out.evidence_gap = True  # explicit gap, not a failure of the submitted value
    return out
