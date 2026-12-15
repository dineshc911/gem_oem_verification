"""Is a cited page really there? A search provider can return a link whose domain no longer exists (DNS failure) or a page that is gone (404/410).
Such a link must not be shown as a citation. A site that merely refuses a robot (403, 429, timeouts, captcha) is NOT dead: it stays cited."""
from __future__ import annotations

import asyncio
import html as html_lib
import re
import socket

import httpx

from ..schemas.evidence import AccessStatus, Evidence
from ..utils.url_safety import check_public_url

# Phrases of a page that answers HTTP 200 but only shows an error (seen on search-tool pages that need a form submission).
ERROR_PAGE_MARKERS = ("an error occurred while processing your request", "an error occurred while processing your request.", "error 404 - page not found",
                      "this page can't be found", "this page cannot be found")

# A page that hides its content behind an account: an officer must be able to check a citation without logging in or signing up.
LOGIN_WALL_MARKERS = ("log in to view", "login to view", "sign in to view", "log in to continue", "login to continue", "sign in to continue",
                      "sign up to view", "register to view", "create a free account to", "create an account to view", "please log in to access",
                      "please sign in to access", "you must be logged in")

UA = "Mozilla/5.0 (compatible; GeM-OEM-Verification/1.0; link check)"


def _dns_failure(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    while cur is not None:
        if isinstance(cur, socket.gaierror):
            return True
        cur = cur.__cause__ or cur.__context__
    return any(w in str(exc).lower() for w in ("getaddrinfo", "name or service not known", "no address associated", "nodename nor servname", "name resolution"))


async def _fetch(client: httpx.AsyncClient, url: str, sem: asyncio.Semaphore) -> tuple[str | None, str]:
    """(reason the page is unusable as a citation or None, page text lowercased; "" when not readable)."""
    ok, _why = check_public_url(url, resolve=False)
    if not ok:
        return None, ""
    async with sem:
        try:
            async with client.stream("GET", url) as r:
                if r.status_code in (404, 410):
                    return f"page not found (HTTP {r.status_code})", ""
                if r.status_code >= 500:
                    return f"the page returns a server error (HTTP {r.status_code})", ""
                if r.status_code == 401:
                    return "the page needs a login (HTTP 401)", ""
                if "html" not in r.headers.get("content-type", "").lower():
                    return None, ""
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) >= 400_000:
                        break
        except httpx.ConnectError as exc:
            return ("the website does not exist (DNS lookup failed)" if _dns_failure(exc) else None), ""
        except Exception:  # noqa: BLE001 - timeouts, TLS quirks, robots: unknown is not dead
            return None, ""
    text = _visible_text(body.decode("utf-8", "ignore"))
    if any(m in text for m in ERROR_PAGE_MARKERS):
        return "the page shows an error message instead of content", text
    if any(m in text for m in LOGIN_WALL_MARKERS):
        return "the page needs a login or sign-up to show its content", text
    return None, text


def _visible_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    return html_lib.unescape(re.sub(r"(?s)<[^>]+>", " ", html)).lower()


def _alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _id_like(v: object) -> str | None:
    """Only strict identifiers (PAN, GSTIN, CIN...) are checked against the page; names, dates and addresses are worded too differently."""
    if not isinstance(v, str):
        return None
    a = _alnum(v)
    return a if 9 <= len(a) <= 21 and re.search(r"\d", a) and re.search(r"[A-Z]", a) and len(a) == len(re.sub(r"\s", "", v)) else None


async def dead_links(urls: set[str], timeout: float = 6.0, parallel: int = 8) -> dict[str, str]:
    return (await _inspect(urls, timeout, parallel))[0]


async def _inspect(urls: set[str], timeout: float, parallel: int = 8) -> tuple[dict[str, str], dict[str, str]]:
    if not urls:
        return {}, {}
    urls = sorted(urls)
    sem = asyncio.Semaphore(parallel)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA}) as client:
        got = await asyncio.gather(*(_fetch(client, u, sem) for u in urls))
    return ({u: why for u, (why, _t) in zip(urls, got, strict=True) if why},
            {u: _alnum(t) for u, (why, t) in zip(urls, got, strict=True) if not why and len(t) > 1500})


async def drop_dead_citations(evidence: list[Evidence], timeout: float = 6.0) -> tuple[list[Evidence], dict[str, str]]:
    """Mark evidence whose cited page cannot be used as NOT_FOUND: the page is gone, shows an error, needs a login/sign-up, or (for an ID such as a
    PAN or GSTIN) does not contain the cited value. It is then not a citation, not a score, and never a mismatch."""
    urls = {e.source_url for e in evidence if e.source_url and not e.is_synthetic and e.source_type != "synthetic_fixture"
            and e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY")}
    dead, texts = await _inspect(urls, timeout)
    reasons: dict[int, str] = {}
    for i, e in enumerate(evidence):
        u = e.source_url
        if u in dead and u in urls:
            reasons[i] = dead[u]
        elif u in texts and (ident := _id_like(e.observed_value)) and ident not in texts[u]:
            reasons[i] = f"the page does not show {e.observed_value}"
    if not reasons:
        return evidence, {}
    out = [e.model_copy(update={"access_status": AccessStatus.NOT_FOUND, "manual_review_required": True,
                                "reason": f"{e.reason or ''} [cited link dropped: {reasons[i]}]".strip()}) if i in reasons else e
           for i, e in enumerate(evidence)]
    return out, {evidence[i].source_url: r for i, r in reasons.items()}
