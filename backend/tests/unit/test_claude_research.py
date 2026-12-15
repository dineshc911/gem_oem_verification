"""Claude SDK research layer: mocked Anthropic client (no network, no key)."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest
from openpyxl import load_workbook

from backend.app.claude_research import ClaudeError, ClaudeResearch, TokenLog
from backend.app.claude_research.client import collect_urls, final_text
from backend.app.claude_research.pricing import estimate_cost
from backend.app.config import Settings

FINDINGS = json.dumps({"findings": [{"field_name": "website.official", "submitted_value": "Acme", "observed_value": "Acme Pvt Ltd",
                                     "source_url": "https://acme.example/about", "source_type": "company_website", "access_status": "ACCESSIBLE", "reason": "ok"}]})


def blk(**kw):
    d = dict(kw)
    return NS(**d, model_dump=lambda d=d: dict(d))


def msg(content, stop="end_turn", inp=1000, out=200, cw=0, cr=0, searches=0, fetches=0):
    u = NS(input_tokens=inp, output_tokens=out, cache_creation_input_tokens=cw, cache_read_input_tokens=cr,
           server_tool_use=NS(web_search_requests=searches, web_fetch_requests=fetches))
    return NS(content=content, stop_reason=stop, usage=u, id="msg_1")


class FakeStream:
    def __init__(self, m): self.m = m
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def get_final_message(self): return self.m


class FakeClient:
    def __init__(self, *msgs):
        self.msgs, self.calls = list(msgs), []
        self.messages = NS(stream=self._stream)
    def _stream(self, **kw):
        self.calls.append(kw)
        return FakeStream(self.msgs.pop(0))


def settings(tmp_path, **kw):
    return Settings(_env_file=None, data_dir=tmp_path / "d", anthropic_api_key="sk-test", **({"registry_gate": False} | kw))  # no network in unit tests


ANSWER = [blk(type="text", text="Let me search."), blk(type="server_tool_use", name="web_search", input={"query": "x"}),
          blk(type="web_search_tool_result", content=[{"type": "web_search_result", "url": "https://acme.example/about", "title": "t"}]),
          blk(type="text", text=FINDINGS)]


def test_research_request_is_cost_capped_and_logged_to_excel(tmp_path):
    s = settings(tmp_path)
    fake = FakeClient(msg(ANSWER, searches=2, fetches=1, cr=500))
    r = ClaudeResearch(s, client=fake)
    res = asyncio.run(r.research(system="SYS", user="U", agent="digital_presence", app_id="app1", run_id="run1"))
    kw = fake.calls[0]
    assert kw["model"] == "claude-sonnet-5-5" and kw["output_config"] == {"effort": "medium"} and kw["max_tokens"] == 16000
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    t = {x["name"]: x for x in kw["tools"]}
    assert t["web_search"]["type"] == "web_search_20260318" and t["web_fetch"]["type"] == "web_fetch_20260318"  # dynamic filtering variants
    assert t["web_search"]["max_uses"] == 8 and t["web_fetch"]["max_uses"] == 6 and t["web_fetch"]["max_content_tokens"] == 10000
    assert "linkedin.com" in t["web_fetch"]["blocked_domains"] and not any(x["type"].startswith("code_execution") for x in kw["tools"])
    assert res.text == FINDINGS and res.urls == {"https://acme.example/about"} and (res.searches, res.fetches) == (2, 1)
    ws = load_workbook(tmp_path / "d" / "logs" / "token_usage.xlsx")["Calls"]
    row = {c.value: ws.cell(2, i + 1).value for i, c in enumerate(ws[1])}
    assert row["Agent"] == "digital_presence" and row["Input tokens"] == 1000 and row["Output tokens"] == 200 and row["Cache read tokens"] == 500
    assert row["Total tokens"] == 1700 and row["Web searches"] == 2 and row["Web fetches"] == 1 and row["Local cache hit"] == "no"
    assert row["Est. cost (USD)"] == pytest.approx((1000 * 2 + 200 * 10 + 500 * 0.2) / 1e6 + 2 * 0.01)
    assert (tmp_path / "d" / "logs" / "token_usage.jsonl").exists()
    assert "Summary" in load_workbook(tmp_path / "d" / "logs" / "token_usage.xlsx").sheetnames


def test_pause_turn_is_resumed_and_each_turn_is_a_row(tmp_path):
    s = settings(tmp_path)
    paused = msg([blk(type="server_tool_use", name="web_fetch", input={})], stop="pause_turn", searches=1)
    fake = FakeClient(paused, msg(ANSWER))
    res = asyncio.run(ClaudeResearch(s, client=fake).research(system="S", user="U", agent="media"))
    assert res.turns == 2 and len(fake.calls) == 2 and fake.calls[1]["messages"][-1]["role"] == "assistant"
    ws = load_workbook(tmp_path / "d" / "logs" / "token_usage.xlsx")["Calls"]
    assert ws.max_row == 3  # header + 2 turns


def test_identical_request_is_served_from_local_cache_with_zero_tokens(tmp_path):
    s = settings(tmp_path)
    fake = FakeClient(msg(ANSWER))
    r = ClaudeResearch(s, client=fake)
    asyncio.run(r.research(system="S", user="U", agent="media"))
    again = asyncio.run(r.research(system="S", user="U", agent="media"))
    assert again.from_cache and again.text == FINDINGS and len(fake.calls) == 1
    ws = load_workbook(tmp_path / "d" / "logs" / "token_usage.xlsx")["Calls"]
    assert ws.cell(3, 18).value == "yes" and ws.cell(3, 12).value == 0


def test_refusal_and_empty_answers_raise(tmp_path):
    s = settings(tmp_path)
    with pytest.raises(ClaudeError, match="REFUSAL"):
        asyncio.run(ClaudeResearch(s, client=FakeClient(msg([], stop="refusal"))).research(system="S", user="U", agent="media"))
    with pytest.raises(ClaudeError, match="EMPTY_ANSWER"):
        asyncio.run(ClaudeResearch(s, client=FakeClient(msg([blk(type="server_tool_use", name="web_search", input={})]))).research(system="S", user="U", agent="media"))


def test_complete_uses_small_model_without_tools(tmp_path):
    s = settings(tmp_path)
    fake = FakeClient(msg([blk(type="text", text=" note ")], inp=300, out=50))
    assert asyncio.run(ClaudeResearch(s, client=fake).complete(system="S", user="U", purpose="notes")) == "note"
    kw = fake.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"] == {"effort": "low"} and "tools" not in kw


def test_collect_urls_and_final_text():
    content = ANSWER + [blk(type="code_execution_tool_result", content={"stdout": "kept https://b.example/x, done"})]
    assert collect_urls(content) == {"https://acme.example/about", "https://b.example/x"}
    assert final_text(ANSWER) == FINDINGS  # narration before the tool calls is dropped


def test_excel_log_failure_never_raises(tmp_path):
    log = TokenLog(tmp_path / "t.xlsx", agents=["a"], models=["m"])
    (tmp_path / "t.xlsx").mkdir()  # a directory where the workbook should be: the Excel write fails
    log.record({"agent": "a", "model": "m", "input_tokens": 1})
    assert (tmp_path / "t.jsonl").exists()


def test_cost_estimate():
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.6)
    assert estimate_cost("unknown-model", 1, 1) is None


def _form():
    return {"applicant": {"name": "Acme Pvt Ltd", "cin": "U12345MH2000PTC123456", "gstin": ""}, "directors": [], "entities": [], "holders": [], "docs": {}}


def test_run_research_collects_cited_urls_orders_ownership_last_and_totals_usage(tmp_path, monkeypatch):
    from backend.app.agents import runner
    from backend.app.claude_research.client import ResearchResult
    order, events = [], []

    class FakeResearch:
        def over_budget(self):
            return False

        def __init__(self, s, *a, **k):
            self.tlog = NS(path=tmp_path / "t.xlsx")
            self.totals = {"prompt_tokens": 500, "output_tokens": 250, "cache_write_tokens": 0, "cache_read_tokens": 0, "web_searches": 10,
                           "web_fetches": 5, "estimated_cost_usd": 0.15, "claude_calls": 5}

        async def research(self, *, system, user, agent, app_id=None, run_id=None, on_turn=None, valid=None, max_searches=None, max_fetches=None):
            order.append(agent)
            assert "web_search" in system and "PREFETCHED" not in user
            if agent in ("ownership", "control"):
                assert "FINDINGS OF THE EARLIER STEPS" in user and {"registry", "directors"} <= set(order[:-1])
            good = {"field_name": "website.official", "submitted_value": "Acme", "observed_value": "Acme", "source_url": "https://acme.example/about",
                    "source_type": "company_website", "access_status": "ACCESSIBLE", "reason": "ok"}
            bad = {**good, "field_name": "social.x", "source_url": "https://invented.example/page"}  # never returned by a search or fetch
            return ResearchResult(text=json.dumps({"findings": [good, bad]}), urls={"https://acme.example/about"}, searches=2, fetches=1, turns=1,
                                  input_tokens=100, output_tokens=50, cost_usd=0.03)

    monkeypatch.setattr(runner, "ClaudeResearch", FakeResearch)
    s = settings(tmp_path, check_citation_links=False)
    out = asyncio.run(runner.run_research(s, "app", "run", _form(), lambda et, msg="", **kw: events.append(et)))
    assert set(order[-4:]) == {"ownership", "control"}  # each LATE lane may also make its extra call (rating-rationale search, manufacturing check) and set(order) == set(runner.AGENT_KEYS)
    assert all(a["status"] == "COMPLETED" for a in out["agents"].values())
    ev = out["evidence"]
    assert len(ev) == 2 * len(runner.AGENT_KEYS)
    rejected = [e for e in ev if e.field_name == "social.x"]
    assert rejected and all(e.source_url is None and e.manual_review_required for e in rejected)  # uncited URL is demoted, not trusted
    u = out["usage"]
    assert (u["web_searches"], u["web_fetches"], u["prompt_tokens"], u["output_tokens"]) == (10, 5, 500, 250) and u["estimated_cost_usd"] == 0.15
    assert "usage.recorded" in events


def test_agent_failure_is_isolated(tmp_path, monkeypatch):
    from backend.app.agents import runner

    class Boom:
        def over_budget(self):
            return False

        def __init__(self, s, *a, **k):
            self.tlog = NS(path=tmp_path / "t.xlsx")
            self.totals = {k: 0 for k in ("prompt_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens", "web_searches", "web_fetches", "estimated_cost_usd", "claude_calls")}

        async def research(self, *, agent, **kw):
            raise ClaudeError("REFUSAL")

    monkeypatch.setattr(runner, "ClaudeResearch", Boom)
    out = asyncio.run(runner.run_research(settings(tmp_path, check_citation_links=False), "a", "r", _form(), lambda *a, **k: None))
    assert all(v["status"] == "FAILED" and v["error"] == "MODEL_ERROR:REFUSAL" for v in out["agents"].values()) and out["evidence"] == []


def test_report_profile_table_has_the_ui_columns_and_a_citations_sheet():
    from openpyxl import Workbook

    from backend.app.services import report_service as r
    wb = Workbook()
    wb.remove(wb.active)
    wb.create_sheet("Profile Table")
    cites = [{"site": "a.com", "url": "https://a.com/x", "value": "L32101", "access": "ACCESSIBLE"}, {"site": "b.com", "url": "https://b.com/y", "value": "L32101", "access": "ACCESSIBLE"}]
    p = {"band": "good", "score": 10, "max": 20, "sections": [{"id": "g", "title": "Government records", "subtitle": "CIN, MCA", "max": 35, "score": 23.4, "items": [
        {"label": "CIN format", "check": "Valid format", "status": "verified", "earned": 2, "weight": 2, "value": "Public limited company", "notes": "ok", "citations": cites}]}]}
    r.fill_profile_table(wb, p)
    rows = list(wb["Profile Table"].iter_rows(values_only=True))
    assert rows[0] == ("#", "FIELD / TEST", "WHAT IS CHECKED", "CITATIONS", "VERIFIED OR NOT", "NOTES", "SCORE")
    assert rows[1][1].startswith("Government records") and rows[1][6] == "23.4 / 35"
    assert rows[2][0] == 1 and rows[2][4] == "Verified \u00b7 2 sites" and rows[2][6] == "2 / 2" and "https://b.com/y" in rows[2][3]
    cs = wb["Citations"]
    assert cs.max_row == 3 and cs["E2"].hyperlink.target == "https://a.com/x"
    vs = wb["Verification"]
    vrows = list(vs.iter_rows(values_only=True))
    assert vrows[0] == ("Section", "Field", "What is checked", "Points", "Value", "Citation 1", "Citation 2", "Notes", "Status", "Score")
    assert vrows[1][0] == "Government records" and vrows[1][3] == 2 and vrows[1][9] == 2 and vrows[1][8] == "verified"
    assert vs["F2"].hyperlink.target == "https://a.com/x" and vs["G2"].hyperlink.target == "https://b.com/y"
    p["sections"][0]["items"][0] |= {"verify_status": "Single site", "earned": 1}
    p["manual_checks"] = [{"item": "gst_status", "label": "GST status", "route": "GST portal needs a CAPTCHA"}]
    wb2 = Workbook()
    wb2.remove(wb2.active)
    wb2.create_sheet("Profile Table")
    r.fill_profile_table(wb2, p)
    v2 = list(wb2["Verification"].iter_rows(values_only=True))
    assert v2[1][8] == "Single site" and v2[1][9] == 1 and v2[2][0] == "Manual checks" and v2[2][8] == "Not found"


# ---- step 0: CIN <-> name gate (public registry pages, no model) ----
CIN = "L32101UP1993PLC066581"


def _page(name, cin=CIN, extra="Company Status Active Date of Incorporation 1993-01-15"):
    return f"<html><title>{name} | X</title><body><h1>{name}</h1><p>CIN {cin} {extra}</p></body></html>"


def test_registry_parse_and_decide():
    from backend.app.services import registry_lookup as rl
    ok, name, facts = rl.parse_page(_page("DIXON TECHNOLOGIES (INDIA) LIMITED"), CIN)
    assert ok and name == "DIXON TECHNOLOGIES (INDIA) LIMITED" and facts["status"] == "Active" and facts["incorporation_date"] == "1993-01-15"
    assert rl.parse_page(_page("OTHER LTD", cin="U00000XX2000PTC000000"), CIN, "DIXON TECHNOLOGIES (INDIA) LIMITED")[0] == ""  # another company
    ident, nm, _f = rl.parse_page(_page("Dixon Technologies India Ltd", cin="no cin printed"), CIN, "DIXON TECHNOLOGIES (INDIA) LIMITED")
    assert ident == "NAME" and nm  # no CIN on the page, but headed with the registered name: accepted as name-only evidence

    def pg(site, nm=None, err=None, identity="CIN"):
        return rl.Page(site=site, url=f"https://{site}/x", ok=nm is not None, name=nm, error=err, identity=identity if nm else "")
    d = "DIXON TECHNOLOGIES (INDIA) LIMITED"
    assert rl.decide("Dixon Technologies India Ltd", CIN, [pg("a", d), pg("b", d), pg("c", err="HTTP 403")]).verdict == "MATCH"
    wrong = rl.decide("ACER INDIA PRIVATE LIMITED", CIN, [pg("a", d), pg("b", d)])
    assert wrong.verdict == "MISMATCH" and wrong.registered_name == d
    assert rl.decide("Dixon Technologies India Ltd", CIN, [pg("a", d), pg("b", d, identity="NAME")]).verdict == "MATCH"  # CIN page + name-only page
    assert rl.decide("Dixon Technologies India Ltd", CIN, [pg("a", d, identity="NAME"), pg("b", d, identity="NAME")]).verdict == "MATCH"  # name alone is enough (OR)
    assert rl.decide("Dixon Technologies India Ltd", CIN, [pg("a", d, identity="NAME")]).verdict == "UNCONFIRMED"  # still two sites needed
    assert rl.decide("ACER INDIA PRIVATE LIMITED", CIN, [pg("a", d, identity="NAME"), pg("b", d, identity="NAME")]).verdict != "MISMATCH"
    assert rl.decide("X", CIN, [pg("a", d), pg("b", err="HTTP 403")]).verdict == "UNCONFIRMED"  # one site is not enough
    assert rl.decide("X", CIN, [pg("a", err="HTTP 404"), pg("b", err="page does not show the CIN")]).verdict == "NOT_FOUND"
    assert rl.decide("X", CIN, [pg("a", err="HTTP 403"), pg("b", err="ReadTimeout")]).verdict == "UNCONFIRMED"  # blocked is not "does not exist"
    ev = rl.to_evidence(rl.decide("Dixon Technologies India Ltd", CIN, [pg("a", d), pg("b", d)]), "app", "run")
    assert {e.source_url for e in ev} == {"https://a/x", "https://b/x"} and any(e.field_name == "applicant.name" and e.verification_status.value == "MATCHED" for e in ev)


def test_ui_start_requires_a_21_character_cin(client):
    for bad in ("L32101UP1993PLC06658", "L32101UP1993PLC0665811", "X" * 21):
        r = client.post("/api/v1/ui/verifications", json={"entity_name": "Dixon", "gstin": bad})
        assert r.status_code == 422, bad
    assert "21 characters" in client.post("/api/v1/ui/verifications", json={"entity_name": "Dixon", "gstin": "L3210"}).text


def test_website_probe_reads_the_domain_and_names_without_a_model():
    from backend.app.services import registry_lookup
    from backend.app.services import website_probe as wp
    html = '<a href="https://www.dixoninfo.com/x">site</a> mail ashish.k@dixoninfo.com <script src="https://www.googletagmanager.com/a.js"></script>'
    assert registry_lookup.company_domains(html)[0] == "dixoninfo.com"
    assert not any("googletagmanager" in d for d in registry_lookup.company_domains(html))
    full = "DIXON TECHNOLOGIES (INDIA) LIMITED"
    assert wp.names_company("Electronics | Dixon Technologies  #1 EMS", full) == "Dixon Technologies"  # trading name without Limited is accepted
    assert wp.names_company("(c) Dixon Technologies (India) Limited 2025", full).lower().startswith("dixon technologies (india) limited")
    assert wp.names_company("Dixon Appliances only", full) is None
    emails, phones = wp.contact_details("write investorrelations@dixoninfo.com or gmail@other.com call +91 120 473 7200", "dixoninfo.com")
    assert emails == ["investorrelations@dixoninfo.com"] and phones and phones[0].startswith("+91")


def test_registry_address_is_read_from_the_different_wordings_the_sites_use():
    from backend.app.services import registry_lookup as rl
    cin = "U31900DL1995PTC071387"
    pages = {
        "tofler": f"<h1>SAMSUNG INDIA ELECTRONICS PRIVATE LIMITED</h1> {cin}. It's registered address is at 6TH FLOOR, DLF CENTRE SANSAD MARG, NEW DELHI, Delhi - 110001. Read more Follow",
        "credhive": f"<h1>SAMSUNG INDIA ELECTRONICS PRIVATE LIMITED</h1> {cin} Last AGM 25 Jun 2026 Address 6TH FLOOR, DLF CENTRE SANSAD MARG, NEW DELHI, Delhi, India - 110001 Financial Overview Revenue",
        "insta": f"<h1>SAMSUNG INDIA ELECTRONICS PRIVATE LIMITED</h1> {cin} The registered address of SAMSUNG INDIA ELECTRONICS PRIVATE LIMITED is 6TH FLOOR, DLF CENTRE SANSAD MARG, NA, NEW DELHI, Delhi 110001, India. Highlights Company Status Active",
    }
    for raw in pages.values():
        _i, _n, facts = rl.parse_page(raw, cin, None)
        assert "DLF CENTRE SANSAD MARG" in facts["registered_address"] and "110001" in facts["registered_address"]


def test_a_shortened_company_name_is_accepted_but_a_different_company_is_not():
    from backend.app.services import website_probe as wp
    from backend.app.services.entity_matcher import compare_name
    full = "SAMSUNG INDIA ELECTRONICS PRIVATE LIMITED"
    for typed in ("Samsung India Pvt. Ltd.", "Samsung Electronics India", "Samsung India Electronics Pvt Ltd"):
        assert compare_name(typed, full)["status"] == "MATCHED", typed
    for other in ("Samsung Korea Pvt Ltd", "LG India Pvt Ltd"):
        assert compare_name(other, full)["status"] == "MISMATCHED", other
    assert compare_name("Dixon Technologies", "DIXON TECHNOLOGIES (INDIA) LIMITED")["status"] == "MATCHED"
    assert wp.names_company("Visit samsungelectronics today", full) is None  # words glued together are not the company name
