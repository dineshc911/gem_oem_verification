"""Is a cited page really there? A search provider can return a link whose domain no longer exists (DNS failure) or a page that is gone (404/410).
Such a link must not be shown as a citation. A site that merely refuses a robot (403, 429, timeouts, captcha) is NOT dead: it stays cited."""
from __future__ import annotations

import asyncio
import socket

import httpx

from ..mcp_server.services.citation_validator import check_public_url
from ..schemas.evidence import AccessStatus, Evidence

UA = "Mozilla/5.0 (compatible; GeM-OEM-Verification/1.0; link check)"


def _dns_failure(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    while cur is not None:
        if isinstance(cur, socket.gaierror):
            return True
        cur = cur.__cause__ or cur.__context__
    return any(w in str(exc).lower() for w in ("getaddrinfo", "name or service not known", "no address associated", "nodename nor servname", "name resolution"))


async def _probe(client: httpx.AsyncClient, url: str, sem: asyncio.Semaphore) -> str | None:
    """None = alive or unknown; otherwise the reason the page is dead."""
    ok, _why = check_public_url(url, resolve=False)
    if not ok:
        return None
    async with sem:
        try:
            async with client.stream("GET", url) as r:
                return f"page not found (HTTP {r.status_code})" if r.status_code in (404, 410) else None
        except httpx.ConnectError as exc:
            return "the website does not exist (DNS lookup failed)" if _dns_failure(exc) else None
        except Exception:  # noqa: BLE001 - timeouts, TLS quirks, robots: unknown is not dead
            return None


async def dead_links(urls: set[str], timeout: float = 6.0, parallel: int = 8) -> dict[str, str]:
    if not urls:
        return {}
    urls = sorted(urls)
    sem = asyncio.Semaphore(parallel)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA}) as client:
        got = await asyncio.gather(*(_probe(client, u, sem) for u in urls))
    return {u: why for u, why in zip(urls, got, strict=True) if why}


async def drop_dead_citations(evidence: list[Evidence], timeout: float = 6.0) -> tuple[list[Evidence], dict[str, str]]:
    """Mark evidence whose cited page does not exist as NOT_FOUND: it is then not a citation, not a score, and never a mismatch."""
    urls = {e.source_url for e in evidence if e.source_url and not e.is_synthetic and e.source_type != "synthetic_fixture"
            and e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY")}
    dead = await dead_links(urls, timeout)
    if not dead:
        return evidence, {}
    out = [e.model_copy(update={"access_status": AccessStatus.NOT_FOUND, "manual_review_required": True,
                                "reason": f"{e.reason or ''} [cited link dropped: {dead[e.source_url]}]".strip()}) if e.source_url in dead else e
           for e in evidence]
    return out, dead
