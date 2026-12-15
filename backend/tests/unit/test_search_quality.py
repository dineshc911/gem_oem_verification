"""Phase 1 search quality: GST PAN pivot, home-state GSTIN selection, link-check behaviour, known-URL injection (no network, mocked tools)."""
import asyncio

import httpx

from backend.app.schemas.evidence import AccessStatus, Evidence
from backend.app.services import gst_pivot, link_check, registry_lookup

CIN = "U31900DL1995PTC071387"  # DL -> GST state code 07
PAN, OTHER = "AAACT1234K", "AABCZ9999Q"
G_DL, G_MH, G_OTHER = f"07{PAN}1Z5", f"27{PAN}1ZX", f"07{OTHER}1Z2"


def _ev(field, value, url="https://gst.example/a", agent="government", status=AccessStatus.ACCESSIBLE):
    return Evidence(application_id="a", verification_run_id="r", agent_name=agent, field_name=field, observed_value=value, source_name=url,
                    source_url=url, source_type="registry_aggregator", source_reliability=0.6, access_status=status)


# ---------------------------------------------------------------- PAN pivot and home state
def test_pan_pivot_keeps_the_company_pan_drops_other_pans_and_adds_pan_findings():
    ev = [_ev("gst.registrations", f"{G_MH} (Maharashtra); {G_DL} (Delhi); {G_OTHER} (Delhi)"),
          _ev("gst.status", f"{G_OTHER} Active", url="https://gst.example/b")]
    out, summ = gst_pivot.apply(ev, CIN)
    assert summ["pan"] == PAN and summ["dropped"] == 1 and summ["gstins"] == sorted([G_DL, G_MH])
    reg = next(e for e in out if e.field_name == "gst.registrations")
    assert G_OTHER not in reg.observed_value and G_DL in reg.observed_value
    assert next(e for e in out if e.field_name == "gst.status").access_status == AccessStatus.NOT_FOUND  # only another company's GSTIN
    pans = [e for e in out if e.field_name == "applicant.pan"]
    assert [(p.observed_value, p.source_url) for p in pans] == [(PAN, "https://gst.example/a")]


def test_reported_pan_wins_over_the_majority():
    ev = [_ev("gst.registrations", f"{G_OTHER} (Delhi); 27{OTHER}1Z9 (Maharashtra); {G_DL} (Delhi)"), _ev("applicant.pan", PAN, url="https://p.example")]
    assert gst_pivot.company_pan(ev) == PAN


def test_home_state_gstin_is_chosen_in_python_from_the_cin_state():
    assert gst_pivot.home_code(CIN)[0] == "07"
    assert gst_pivot.select_home([G_MH, G_DL], CIN) == G_DL
    assert gst_pivot.select_home([G_MH], CIN) is None
    assert gst_pivot.select_home([G_DL], "not-a-cin") is None


# ---------------------------------------------------------------- link check (mocked HTTP)
def _mock_http(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(link_check.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


PAGE = "<html><body>" + "Company profile text. " * 120 + "{body}</body></html>"


def test_link_check_keeps_robot_blocked_pages_and_drops_only_real_failures(monkeypatch):
    def handler(req):
        path = req.url.path
        if path == "/blocked":
            return httpx.Response(403, text="Forbidden", headers={"content-type": "text/html"})
        if path == "/limited":
            return httpx.Response(429, text="Too many", headers={"content-type": "text/html"})
        if path == "/challenge":
            return httpx.Response(200, text="<html><title>Just a moment...</title>checking your browser</html>", headers={"content-type": "text/html"})
        if path == "/gone":
            return httpx.Response(404, text="nope", headers={"content-type": "text/html"})
        if path == "/server-error":  # a lookup site answering the link checker with a 500 (seen on microvistatech.com)
            return httpx.Response(500, text="Internal Server Error", headers={"content-type": "text/html"})
        return httpx.Response(200, text=PAGE.format(body=f"GSTIN {G_DL}"), headers={"content-type": "text/html"})
    _mock_http(monkeypatch, handler)
    ev = [_ev("gst.status", f"{G_DL} Active", "https://s.example/blocked"), _ev("gst.status", f"{G_DL} Active", "https://s.example/limited"),
          _ev("gst.status", f"{G_DL} Active", "https://s.example/challenge"), _ev("gst.status", f"{G_DL} Active", "https://s.example/server-error"),
          _ev("gst.status", f"{G_DL} Active", "https://s.example/gone")]
    out, dropped = asyncio.run(link_check.drop_dead_citations(ev))
    assert list(dropped) == ["https://s.example/gone"]
    for e in out[:4]:
        assert e.access_status == AccessStatus.ACCESSIBLE and "link not checkable" in e.reason
    assert "HTTP 500" in out[3].reason
    assert out[4].access_status == AccessStatus.NOT_FOUND


def test_a_page_without_the_cin_is_not_dropped_for_other_fields(monkeypatch):
    _mock_http(monkeypatch, lambda req: httpx.Response(200, text=PAGE.format(body="ACME ELECTRONICS PRIVATE LIMITED, Delhi"),
                                                       headers={"content-type": "text/html"}))
    ev = [_ev("company.registered_address", CIN, "https://r.example/x", agent="government"),  # a CIN-like value on a non-CIN field: kept
          _ev("applicant.cin", CIN, "https://r.example/y", agent="government"),  # the CIN finding itself: the page must show it
          _ev("applicant.pan", PAN, "https://r.example/z")]  # another ID the page does not show: still dropped
    out, dropped = asyncio.run(link_check.drop_dead_citations(ev))
    assert out[0].access_status == AccessStatus.ACCESSIBLE
    assert out[1].access_status == AccessStatus.NOT_FOUND and out[2].access_status == AccessStatus.NOT_FOUND
    assert set(dropped) == {"https://r.example/y", "https://r.example/z"}


def test_gst_status_is_checked_on_the_gstin_not_the_gstin_and_status_run_together(monkeypatch):
    # the page prints the GSTIN and its status apart (as Masters India does): "GSTIN <x> ... The status of this GSTIN is Active"
    body = f"GST number of ACME is {G_DL} in Delhi. The status of this GSTIN is Active. This company is a Regular taxpayer."
    _mock_http(monkeypatch, lambda req: httpx.Response(200, text=PAGE.format(body=body), headers={"content-type": "text/html"}))
    ev = [_ev("gst.status", f"{G_DL} Active", "https://m.example/a"),  # 21 chars once joined: used to be looked up as one "ID" and dropped
          _ev("gst.status", f"{G_MH} Active", "https://m.example/b"),  # a GSTIN this page does not show: still dropped
          _ev("gst.registrations", f"{G_DL} (Delhi); {G_MH} (Maharashtra)", "https://m.example/c"),  # one of its GSTINs is shown: kept
          _ev("applicant.pan", PAN, "https://m.example/d")]  # the PAN is printed inside the GSTIN: that is enough
    out, dropped = asyncio.run(link_check.drop_dead_citations(ev))
    assert out[0].access_status == AccessStatus.ACCESSIBLE
    assert out[1].access_status == AccessStatus.NOT_FOUND and G_MH in out[1].reason
    assert out[2].access_status == AccessStatus.ACCESSIBLE and out[3].access_status == AccessStatus.ACCESSIBLE
    assert set(dropped) == {"https://m.example/b"}


def test_registry_gate_marks_bot_blocked_pages_unreadable_and_never_halts(monkeypatch):
    def handler(req):
        if "zaubacorp" in req.url.host:
            return httpx.Response(403, text="denied")
        if "tofler" in req.url.host:
            return httpx.Response(200, text="<html><title>Just a moment...</title><body>cf-chl challenge</body></html>")
        return httpx.Response(404, text="not found")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await asyncio.gather(*(registry_lookup._get(c, s, u, CIN, "Acme") for s, u in registry_lookup.page_urls(CIN, "Acme").items()))
    pages = asyncio.run(run())
    by = {p.site: p for p in pages}
    assert by["zaubacorp.com"].error.startswith("UNREADABLE") and by["tofler.in"].error.startswith("UNREADABLE")
    reg = registry_lookup.decide("Acme", CIN, pages)  # two real 404s would be NOT_FOUND; with two blocked sites it is still only 2 x 404
    assert len(reg.unreadable) == 2
    only_blocked = registry_lookup.decide("Acme", CIN, [by["zaubacorp.com"], by["tofler.in"]])
    assert only_blocked.verdict == "UNCONFIRMED" and "blocked" in only_blocked.reason


# ---------------------------------------------------------------- known-URL injection and the pivot inside a (mocked) run
