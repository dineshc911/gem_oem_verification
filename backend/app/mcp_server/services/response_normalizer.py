"""Access-restriction detection and misc normalisation shared by tools."""
from __future__ import annotations

from urllib.parse import urlparse

from ..schemas.search_response import Access

CAPTCHA_MARKERS = ("captcha", "g-recaptcha", "hcaptcha", "verify you are human", "enter the characters shown")
LOGIN_MARKERS = ("sign in to continue", "log in to continue", "please log in", "login required", "authwall", "sign in to view")

# Static, documented knowledge about portals (verified: False means not probed by a live test)
KNOWN_PORTALS = {
    "mca.gov.in": (Access.CAPTCHA_REQUIRED, "MCA master data and filed documents: CAPTCHA and/or login; documents may need a fee."),
    "services.gst.gov.in": (Access.CAPTCHA_REQUIRED, "GST taxpayer search requires CAPTCHA."),
    "www.linkedin.com": (Access.LOGIN_REQUIRED, "LinkedIn restricts automated access; not scraped."),
    "linkedin.com": (Access.LOGIN_REQUIRED, "LinkedIn restricts automated access; not scraped."),
    "www.facebook.com": (Access.LOGIN_REQUIRED, "Social media restricts automated access."),
    "x.com": (Access.LOGIN_REQUIRED, "Social media restricts automated access."),
    "twitter.com": (Access.LOGIN_REQUIRED, "Social media restricts automated access."),
    "search.gleif.org": (Access.ACCESSIBLE, "GLEIF public search; use the REST API."),
}


def classify_page(status_code: int, body: str, url: str) -> Access:
    host = (urlparse(url).hostname or "").lower()
    if host in KNOWN_PORTALS and KNOWN_PORTALS[host][0] in (Access.LOGIN_REQUIRED, Access.CAPTCHA_REQUIRED):
        return KNOWN_PORTALS[host][0]
    low = (body or "")[:20000].lower()
    if status_code in (401,):
        return Access.LOGIN_REQUIRED
    if status_code == 403:
        return Access.CAPTCHA_REQUIRED if any(m in low for m in CAPTCHA_MARKERS) else Access.ACCESS_DENIED
    if status_code == 404:
        return Access.NOT_FOUND
    if status_code == 429:
        return Access.RATE_LIMITED
    if status_code >= 500:
        return Access.PROVIDER_ERROR
    if any(m in low for m in CAPTCHA_MARKERS):
        return Access.CAPTCHA_REQUIRED
    if any(m in low for m in LOGIN_MARKERS):
        return Access.LOGIN_REQUIRED
    return Access.ACCESSIBLE


def host_status(url: str) -> tuple[Access | None, str | None]:
    host = (urlparse(url).hostname or "").lower()
    for known, (acc, note) in KNOWN_PORTALS.items():
        if host == known or host.endswith("." + known):
            return acc, note
    return None, None
