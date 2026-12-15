"""Is a cited page really there? A search provider can return a link whose domain no longer exists (DNS failure) or a page that is gone (404/410).
Such a link must not be shown as a citation. A site that merely refuses a robot (403, 429, a 5xx server error, timeouts, a bot-challenge page) is NOT dead: it is
"unverifiable" and stays cited, with a note. Every dropped citation is logged with its reason."""
from __future__ import annotations

import asyncio
import html as html_lib
import re
import socket

import httpx

from ..schemas.evidence import AccessStatus, Evidence
from ..utils.logger import get_logger
from ..utils.url_safety import check_public_url
from .registry_lookup import is_challenge

log = get_logger("gem.linkcheck")
UNVERIFIABLE = "unverifiable"  # prefix of a reason that keeps the citation (robot blocked), unlike a dead-page reason

# Phrases of a page that answers HTTP 200 but only shows an error (seen on search-tool pages that need a form submission).
ERROR_PAGE_MARKERS = ("an error occurred while processing your request", "an error occurred while processing your request.", "error 404 - page not found",
                      "this page can't be found", "this page cannot be found")

# A page that hides its content behind an account: an officer must be able to check a citation without logging in or signing up.
LOGIN_WALL_MARKERS = ("log in to view", "login to view", "sign in to view", "log in to continue", "login to continue", "sign in to continue",
                      "sign up to view", "register to view", "create a free account to", "create an account to view", "please log in to access",
                      "please sign in to access", "you must be logged in")

LOGIN_REASON = "the page needs a login or sign-up to show its content"
DETERMINISTIC_PROVIDERS = ("screener", "nse_shp", "gleif", "equitymaster")  # read in Python from the source itself: never dropped by a link check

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
                    # many lookup sites answer a non-browser client with a 5xx while serving the page to people: a server error alone says
                    # nothing about whether the page exists, so it is not checkable rather than dead. But when the body is the site's own
                    # error page ("An error occurred while processing your request"), people see the same error: the link is dead.
                    chunk = b""
                    async for part in r.aiter_bytes():
                        chunk += part
                        if len(chunk) >= 100_000:
                            break
                    if any(m in _visible_text(chunk.decode("utf-8", "ignore")) for m in ERROR_PAGE_MARKERS):
                        return f"the page shows an error message instead of content (HTTP {r.status_code})", ""
                    return f"{UNVERIFIABLE}: the site returned a server error to the link checker (HTTP {r.status_code})", ""
                if r.status_code == 401:
                    return "the page needs a login (HTTP 401)", ""
                if r.status_code in (403, 429):
                    return f"{UNVERIFIABLE}: the site refused the link checker (HTTP {r.status_code})", ""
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
    raw = body.decode("utf-8", "ignore")
    if is_challenge(raw):
        return f"{UNVERIFIABLE}: the site showed a bot-challenge page to the link checker", ""
    text = _visible_text(raw)
    if any(m in text for m in ERROR_PAGE_MARKERS):
        return "the page shows an error message instead of content", text
    if any(m in text for m in LOGIN_WALL_MARKERS):
        return LOGIN_REASON, text
    return None, text


def _visible_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    return html_lib.unescape(re.sub(r"(?s)<[^>]+>", " ", html)).lower()


CIN_RE = re.compile(r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}")
# Known identifiers inside a longer value ("27AAACL1954B1ZW Active"): only these tokens are looked for on the page, never the words around them.
KNOWN_ID_RE = re.compile(r"\b(?:\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]"  # GSTIN
                         r"|[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}"  # CIN
                         r"|[A-Z]{5}\d{4}[A-Z])\b")  # PAN (\b keeps it from matching inside a GSTIN)


def _alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def _id_like(v: object) -> str | None:
    """Only strict identifiers (PAN, GSTIN, CIN...) are checked against the page; names, dates and addresses are worded too differently."""
    if not isinstance(v, str):
        return None
    a = _alnum(v)
    return a if 9 <= len(a) <= 21 and re.search(r"\d", a) and re.search(r"[A-Z]", a) and len(a) == len(re.sub(r"\s", "", v)) else None


def _ids_in(v: object) -> list[str]:
    """The identifiers a page must show for this value. A value holding a GSTIN, PAN or CIN plus words (a status such as "Active", a state)
    is checked on those identifiers alone: pages print "GSTIN 27AAACL1954B1ZW ... status Active", never the two run together. Any other
    single identifier-like value is checked whole, as before."""
    if not isinstance(v, str):
        return []
    found = KNOWN_ID_RE.findall(v.upper())
    if found:
        return list(dict.fromkeys(found))
    ident = _id_like(v)
    return [ident] if ident else []


async def dead_links(urls: set[str], timeout: float = 6.0, parallel: int = 8) -> dict[str, str]:
    """{url: reason} for pages that cannot be cited (robot-blocked pages are not dead and are left out)."""
    return {u: r for u, r in (await _inspect(urls, timeout, parallel))[0].items() if not r.startswith(UNVERIFIABLE)}


async def _inspect(urls: set[str], timeout: float, parallel: int = 8) -> tuple[dict[str, str], dict[str, str]]:
    if not urls:
        return {}, {}
    urls = sorted(urls)
    sem = asyncio.Semaphore(parallel)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA}) as client:
        got = await asyncio.gather(*(_fetch(client, u, sem) for u in urls))
    return ({u: why for u, (why, _t) in zip(urls, got, strict=True) if why},
            {u: _alnum(t) for u, (why, t) in zip(urls, got, strict=True) if (not why and len(t) > 1500) or (why == LOGIN_REASON and t)})


def _value_in_page(value: object, page: str) -> bool:
    """Is the cited value (a number or text) on the page? `page` is the page text reduced to letters and digits."""
    if value in (None, "", []):
        return False
    v = _alnum(", ".join(map(str, value)) if isinstance(value, list) else str(value))
    if not v:
        return False
    if isinstance(value, (int, float)) or re.fullmatch(r"[\d.,% ]+", str(value)):
        n = str(value).replace("%", "").replace(",", "").strip()
        forms = {_alnum(n), _alnum(f"{float(n):.2f}") if re.fullmatch(r"\d+(\.\d+)?", n) else "", _alnum(f"{float(n):.1f}") if re.fullmatch(r"\d+(\.\d+)?", n) else ""}
        return any(f and f in page for f in forms)
    return v in page


async def drop_dead_citations(evidence: list[Evidence], timeout: float = 6.0) -> tuple[list[Evidence], dict[str, str]]:
    """Mark evidence whose cited page cannot be used as NOT_FOUND: the page is gone, shows an error, needs a login/sign-up, or (for an ID such as a
    PAN or GSTIN) does not contain the cited value. It is then not a citation, not a score, and never a mismatch. A CIN missing from a page only
    drops the applicant.cin finding, never a finding about another field. A robot-blocked page (403/429/5xx/challenge) is kept, with a note.
    Returns (evidence, {url: reason} of the dropped citations)."""
    urls = {e.source_url for e in evidence if e.source_url and not e.is_synthetic and e.source_type != "synthetic_fixture"
            and e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY")}
    bad, texts = await _inspect(urls, timeout)
    reasons: dict[int, str] = {}
    notes: dict[int, str] = {}
    for i, e in enumerate(evidence):
        u = e.source_url
        if u not in urls or (e.provider_name or "") in DETERMINISTIC_PROVIDERS:
            continue
        if u in bad and bad[u] == LOGIN_REASON and u in texts and _value_in_page(e.observed_value, texts[u]):
            continue  # a login marker on the page, but the cited value is on it: the page shows it without an account
        if u in bad:
            (notes if bad[u].startswith(UNVERIFIABLE) else reasons)[i] = bad[u]
        elif u in texts:
            # many pages about the company never print its CIN: that is not a reason to drop a finding about another field
            ids = [x for x in _ids_in(e.observed_value) if e.field_name == "applicant.cin" or not CIN_RE.fullmatch(x)]
            if ids and not any(x in texts[u] for x in ids):  # dropped only when the page shows none of the value's identifiers
                reasons[i] = f"the page does not show {', '.join(ids)}"
    for i, r in reasons.items():
        log.info("citation dropped: %s %s (%s)", evidence[i].field_name, evidence[i].source_url, r)
    out = [e.model_copy(update={"access_status": AccessStatus.NOT_FOUND, "manual_review_required": True,
                                "reason": f"{e.reason or ''} [cited link dropped: {reasons[i]}]".strip()}) if i in reasons
           else e.model_copy(update={"reason": f"{e.reason or ''} [link not checkable: {notes[i].split(': ', 1)[1]}]".strip()}) if i in notes
           else e for i, e in enumerate(evidence)]
    return out, {evidence[i].source_url: r for i, r in reasons.items()}
