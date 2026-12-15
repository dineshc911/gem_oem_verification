"""Shared research tools: unified_web_search, fetch_public_page, validate_source_url, get_source_access_status."""
from __future__ import annotations

import time
from urllib.parse import urljoin

import httpx
import trafilatura

from ..context import Ctx
from ..schemas.search_response import Access, ExecStatus, SearchResult, ToolResponse
from ..services import fallback_manager as fb
from ..services.citation_validator import check_public_url, is_homepage, normalize_url
from ..services.response_normalizer import classify_page, host_status
from .government_data_tools import search_dataset


async def unified_search(ctx: Ctx, query: str, topic: str = "general", max_results: int | None = None,
                         application_id: str | None = None, dataset: str | None = None) -> ToolResponse:
    n = max_results or ctx.s.max_search_results
    route = fb.DEFAULT_ROUTES.get(topic, fb.DEFAULT_ROUTES["general"])

    async def dataset_step() -> ToolResponse:
        return search_dataset(ctx.datasets_dir, query, dataset, n)

    async def gleif_step() -> ToolResponse:
        return await ctx.gleif.search_entity(query, None, application_id, n)

    async def official_docs() -> ToolResponse:  # product docs are reached via domain-restricted search, not a separate provider
        return ToolResponse(provider="official_docs", query=query, status=ExecStatus.SKIPPED, error_code="NO_OFFICIAL_DOC_SOURCE_CONFIGURED")

    handlers = {
        "tavily": lambda: ctx.tavily.search(query, n, application_id),
        "exa": lambda: ctx.exa.search(query, n, application_id),
        "gleif": gleif_step, "dataset": dataset_step, "official_docs": official_docs,
    }
    return await fb.run_route(route, handlers)


async def fetch_html(ctx: Ctx, url: str, max_redirects: int = 3) -> tuple[ToolResponse, str | None, str]:
    """SSRF-safe fetch: validates every hop, caps size/time, classifies restrictions. Returns (response, html|None, final_url).
    The response carries status/access only; callers add results."""
    t0 = time.monotonic()
    url = normalize_url(url)
    resp = ToolResponse(provider="fetch_public_page", query=url)
    cur, html = url, None
    try:
        async with httpx.AsyncClient(timeout=ctx.s.http_timeout_seconds, follow_redirects=False,
                                     headers={"User-Agent": "gem-research-mcp/0.1"}) as c:
            for _ in range(max_redirects + 1):
                ok, why = check_public_url(cur, resolve=False)
                if not ok:
                    resp.status, resp.access_status, resp.error_code, resp.error_message = ExecStatus.ERROR, Access.ACCESS_DENIED, "URL_BLOCKED", why
                    break
                known, note = host_status(cur)  # known restricted portals are never fetched (no CAPTCHA/login bypass)
                if known in (Access.LOGIN_REQUIRED, Access.CAPTCHA_REQUIRED):
                    resp.status, resp.access_status, resp.error_code, resp.error_message = ExecStatus.NO_RESULTS, known, known.value, note
                    break
                ok, why = check_public_url(cur)  # resolves DNS: blocks hosts that resolve to private/reserved addresses
                if not ok:
                    resp.status, resp.access_status, resp.error_code, resp.error_message = ExecStatus.ERROR, Access.ACCESS_DENIED, "URL_BLOCKED", why
                    break
                async with c.stream("GET", cur) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        cur = urljoin(cur, r.headers["location"])
                        continue
                    body = b""
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > ctx.s.max_page_bytes:
                            break
                    page = body.decode(r.encoding or "utf-8", errors="replace")
                    access = classify_page(r.status_code, page, cur)
                    if access != Access.ACCESSIBLE:
                        resp.status, resp.access_status, resp.error_code = ExecStatus.NO_RESULTS, access, access.value
                        resp.error_message = f"HTTP {r.status_code}"
                        break
                    html = page
                    resp.status, resp.access_status = ExecStatus.SUCCESS, Access.ACCESSIBLE
                    break
            else:
                resp.status, resp.access_status, resp.error_code = ExecStatus.ERROR, Access.ACCESS_DENIED, "TOO_MANY_REDIRECTS"
    except httpx.TimeoutException:
        resp.status, resp.access_status, resp.error_code = ExecStatus.ERROR, Access.TIMEOUT, "TIMEOUT"
    except httpx.HTTPError as exc:
        resp.status, resp.access_status, resp.error_code = ExecStatus.ERROR, Access.PROVIDER_ERROR, "NETWORK_ERROR"
        resp.error_message = type(exc).__name__
    resp.duration_ms = int((time.monotonic() - t0) * 1000)
    return resp, html, cur


async def fetch_public_page(ctx: Ctx, url: str, max_redirects: int = 3) -> ToolResponse:
    """SSRF-safe fetch that extracts the page's main text."""
    resp, html, final = await fetch_html(ctx, url, max_redirects)
    if html is not None:
        text = trafilatura.extract(html) or ""
        resp.results.append(SearchResult(title=None, url=final, text=text[: ctx.s.max_excerpt_chars * 3] or None,
                                         source_type="web", access_status=Access.ACCESSIBLE))
        resp.status = ExecStatus.SUCCESS if text else ExecStatus.NO_RESULTS
    return resp


def validate_source_url(url: str) -> dict:
    ok, why = check_public_url(url)
    return {"url": url, "safe_to_fetch": ok, "reason": why, "is_homepage": is_homepage(url),
            "usable_as_supporting_citation": ok and not is_homepage(url),
            "note": "A citation must support the finding; homepages are not accepted as evidence."}


def source_access_status(url: str) -> dict:
    acc, note = host_status(url)
    return {"url": url, "expected_access_status": (acc.value if acc else None), "note": note,
            "verified_by_live_probe": False,
            "guidance": "Do not bypass CAPTCHA or login. Create a manual verification task with the official portal URL."
            if acc in (Access.LOGIN_REQUIRED, Access.CAPTCHA_REQUIRED) else "No known restriction on record; fetch to confirm."}
