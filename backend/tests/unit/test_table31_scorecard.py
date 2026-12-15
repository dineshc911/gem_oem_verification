"""The 31-check scorecard: weights, two to five cited websites per check, and the notes column."""
from pathlib import Path

from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
from backend.app.services import profile_scorecard as ps

CFG = Path(__file__).resolve().parents[2] / "config"


def ev(field, value, url, rel=0.7, name=None, status=VerificationStatus.UNVERIFIED, source_type="registry_aggregator"):
    return Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name=field, observed_value=value,
                    source_name=name or url, source_url=url, source_type=source_type, source_reliability=rel,
                    verification_status=status, access_status=AccessStatus.ACCESSIBLE)


def item(prof, iid):
    return next(i for s in prof["sections"] for i in s["items"] if i["id"] == iid)


def test_table_has_31_checks_and_the_agreed_weights():
    cfg = ps.load_profile_config(CFG)
    secs = {s["id"]: sum(i["weight"] for i in s["items"]) for s in cfg["sections"]}
    assert secs == {"gov": 35, "dir": 45, "biz": 10, "media": 10}
    assert sum(len(s["items"]) for s in cfg["sections"]) == 31
    land = next(s for s in cfg["sections"] if s["id"] == "dir")["items"]
    assert [(i["id"], i["weight"]) for i in land] == [("T1", 5), ("T2", 5), ("T3", 7), ("T4", 12), ("T5", 3), ("T6", 6), ("T7", 2), ("T8", 5)]


def _compute(evidence):
    cfg = ps.load_profile_config(CFG)
    form = {"applicant": {"name": "Acme", "country": "India", "directors": []}, "holders": [], "docs": {}}
    return ps.compute(cfg, evidence, [], form, {"effective_ownership": []}, {"China"})


def test_every_agreeing_site_is_cited_up_to_five():
    e = [ev("company.incorporation_date", "1999-09-09", "https://www.zaubacorp.com/x", 0.8), ev("company.incorporation_date", "1999-09-09", "https://www.tofler.in/y", 0.7),
         ev("company.incorporation_date", "1999-09-09", "https://www.falconebiz.com/z", 0.6)]
    it = item(_compute(e), "incorporation")
    assert [c["site"] for c in it["citations"]] == ["zaubacorp.com", "tofler.in", "falconebiz.com"] and it["status"] == "verified"
    assert it["notes"] == "Validated from open-source data: zaubacorp.com, tofler.in and falconebiz.com agree."
    many = [ev("company.incorporation_date", "1999-09-09", f"https://site{i}.example/p", 0.9 - i / 100) for i in range(7)]
    assert len(item(_compute(many), "incorporation")["citations"]) == 5


def test_one_site_is_cited_alone_and_disagreement_is_flagged():
    one = item(_compute([ev("company.registered_address", "Embassy Heights, Bangalore", "https://www.tofler.in/y")]), "registered_office")
    assert [c["site"] for c in one["citations"]] == ["tofler.in"] and one["notes"] == "Fetched from open-source data (single source: tofler.in)."
    two = item(_compute([ev("company.registered_address", "Embassy Heights, Bangalore", "https://www.zaubacorp.com/x", 0.8),
                         ev("company.registered_address", "World Trade Center, Bangalore", "https://www.tofler.in/y", 0.7)]), "registered_office")
    assert len(two["citations"]) == 2 and two["status"] == "partial" and "agree only in part" in two["notes"]


def test_missing_data_says_not_available_in_open_source():
    prof = _compute([])
    for iid in ("company_status", "filings_capital", "gst_registrations", "directors"):
        n = item(prof, iid)["notes"]
        assert "not available in open source" in n.lower() and item(prof, iid)["earned"] == 0
    assert "Deeper analysis" in item(prof, "T4")["notes"] or "not evaluated" in item(prof, "T4")["notes"].lower()


def test_land_border_rules_score_independently_and_unresolved_earns_nothing():
    from backend.app.schemas.verification import RuleResult, RuleStatus
    cfg = ps.load_profile_config(CFG)
    mk = lambda rid, st: RuleResult(rule_id=rid, name=rid, clause="", status=st, mandatory=True, failure_severity="HIGH", demo_only=False, reason=f"{rid} reason", evidence_ids=[])  # noqa: E731
    cin = ev("applicant.cin", "L32101UP1993PLC066581", "https://www.zaubacorp.com/x")
    rules = [mk("T1", RuleStatus.PASSED), mk("T4", RuleStatus.UNRESOLVED), mk("T6", RuleStatus.FAILED)]
    rules[0].evidence_ids = [cin.evidence_id]  # a pass counts only with a page behind it
    form = {"applicant": {"name": "Acme", "country": "India", "directors": []}, "holders": [], "docs": {}}
    prof = ps.compute(cfg, [cin], rules, form, {"effective_ownership": []}, {"China"})
    t1 = item(prof, "T1")  # only 2 of the 5 conditions have a page behind them: partial marks in proportion
    assert t1["status"] == "partial" and t1["earned"] == 2 and len(t1["conditions"]) == 5 and "2 of 5 conditions" in t1["score_reason"]
    assert item(prof, "T4")["earned"] == 0 and item(prof, "T4")["status"] == "not_verified"
    assert item(prof, "T6")["status"] == "mismatch" and any(f["severity"] == "hard" for f in prof["flags"])
    assert "not available in open source" in item(prof, "T4")["notes"]


def test_same_date_in_two_formats_and_address_with_country_added_are_not_mismatches():
    d = item(_compute([ev("company.incorporation_date", "15 Jan 1993", "https://www.zaubacorp.com/x", 0.8),
                       ev("company.incorporation_date", "15 January 1993", "https://www.falconebiz.com/z", 0.6)]), "incorporation")
    assert d["status"] == "verified" and d["earned"] == 2
    a = item(_compute([ev("company.registered_address", "B-14 & 15 Phase-II, Noida, Uttar Pradesh - 201305", "https://www.tofler.in/y", 0.8),
                       ev("company.registered_address", "B-14 & 15 Phase-II, Noida, Uttar Pradesh, India - 201305", "https://www.credhive.in/z", 0.6)]), "registered_office")
    assert a["status"] == "verified" and a["earned"] == 2


def test_directors_and_gstins_score_the_share_that_matches():
    d = item(_compute([ev("company.directors", "Atul Lall (MD), Sunil Vachani (WTD), Manoj Maheshwari, Arun Seth", "https://www.tofler.in/y", 0.8),
                       ev("company.directors", "SUNIL VACHANI, ARUN SETH, VISHAL TULSYAN", "https://www.zaubacorp.com/x", 0.7)]), "directors")
    assert d["status"] == "partial" and 0 < d["earned"] < 4 and "agree only in part" in d["notes"]
    g = item(_compute([ev("gst.registrations", "09AAACD3641D1Z2 (UP); 33AAACD3641D1ZB (TN)", "https://www.mastersindia.co/x", 0.8),
                       ev("gst.registrations", "09AAACD3641D1Z2 (UP)", "https://gst.iadv.io/y", 0.7)]), "gst_registrations")
    assert g["status"] == "partial" and g["earned"] == 1.5
    none = item(_compute([ev("company.directors", "Anil Kumar", "https://www.tofler.in/y", 0.8), ev("company.directors", "Rita Shah", "https://www.zaubacorp.com/x", 0.7)]), "directors")
    assert none["status"] == "mismatch" and none["earned"] == 0


def test_cin_description_is_not_a_different_identifier_and_presence_rows_need_only_a_citation():
    cin = item(_compute([ev("applicant.cin", "Format valid; listed public company, UP, 1993, NIC 32101", "https://www.zaubacorp.com/x", 0.8)]), "cin")
    assert cin["status"] != "mismatch"
    news = item(_compute([ev("news.coverage", "Completed JV: Dixon and Inventec", "https://www.bsmedia.com/a", 0.7), ev("news.coverage", "Promoter stake sale", "https://www.cnbc.com/b", 0.7)]), "news")
    assert news["status"] == "verified" and news["earned"] == 2 and news["notes"].startswith("Found on")
    li = item(_compute([ev("social.linkedin", "no social links published on company website", "https://www.dixon.in/", 0.8),
                        ev("social.linkedin", "Dixon Technologies India Limited", "https://in.linkedin.com/company/dixon", 0.6)]), "linkedin")
    assert li["status"] == "verified" and li["citations"][0]["site"] == "in.linkedin.com"
    mail = item(_compute([ev("website.contact", "email: info@dixoninfo.com", "https://nsearchives.nseindia.com/a", 0.7), ev("website.contact", "investorrelations@dixoninfo.com", "https://www.dixoninfo.com/c", 0.8)]), "contact")
    assert mail["status"] == "verified"


def test_ai_scores_scale_the_points_and_ignore_rows_with_one_site():
    profile = _compute([ev("company.directors", "A B, C D", "https://www.tofler.in/y", 0.8), ev("company.directors", "A B, C D", "https://www.zaubacorp.com/x", 0.7),
                        ev("company.business_activity", "Manufacture", "https://www.tofler.in/z", 0.8)])
    before = profile["score"]
    n = ps.apply_ai_scores(profile, {"scores": {"directors": {"agree": 0.5}, "business_activity": {"agree": 0}, "cin": {"agree": 0}}})
    d = item(profile, "directors")
    assert n == 1 and d["status"] == "partial" and d["earned"] == 2.0 and d["score_source"] == "ai"
    assert item(profile, "business_activity")["status"] != "mismatch" and profile["score"] < before


def test_cin_format_row_cites_the_pages_that_show_the_cin():
    fmt = Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name="cin.format", submitted_value="valid", observed_value="valid",
                   source_name="Offline identifier check", source_type="format_check", source_reliability=1.0, access_status=AccessStatus.ACCESSIBLE,
                   evidence_excerpt="Public limited company, UP, incorporated 1993")
    pages = [ev("applicant.cin", "L32101UP1993PLC066581", "https://www.zaubacorp.com/x", 0.8), ev("applicant.cin", "L32101UP1993PLC066581", "https://www.tofler.in/y", 0.7)]
    row = item(_compute([fmt, *pages]), "cin_format")
    assert [c["site"] for c in row["citations"]] == ["zaubacorp.com", "tofler.in"] and row["value"].startswith("Public limited")
    assert "published on zaubacorp.com, tofler.in" in row["notes"]


def test_company_status_text_that_denies_strike_off_is_not_a_blocking_flag():
    prof = _compute([ev("mca.status", "Listed / active public company (no strike-off or liquidation noted)", "https://www.zaubacorp.com/x", 0.8)])
    row = item(prof, "company_status")
    assert row["status"] == "partial" and row["earned"] == 2.5 and not [f for f in prof["flags"] if f["item"] == "company_status"]
    for bad in ("Strike off", "Under liquidation", "Company is not active", "Inactive", "Struck off, no filings"):
        p2 = _compute([ev("mca.status", bad, "https://www.zaubacorp.com/x", 0.8)])
        assert item(p2, "company_status")["status"] == "mismatch", bad
    both = item(_compute([ev("mca.status", "Active", "https://www.zaubacorp.com/x", 0.8), ev("mca.status", "Active", "https://www.tofler.in/x", 0.8)]), "company_status")
    assert both["status"] == "verified" and both["earned"] == 5  # two agreeing sites: full marks


def test_a_rule_pass_without_any_cited_page_earns_nothing_and_t8_cites_the_rows_it_rests_on():
    from backend.app.schemas.verification import RuleResult, RuleStatus
    cfg = ps.load_profile_config(CFG)
    mk = lambda rid, st, ids=(): RuleResult(rule_id=rid, name=rid, clause="", status=st, mandatory=True, failure_severity="HIGH", demo_only=False, reason="r", evidence_ids=list(ids))  # noqa: E731
    pages = [ev("applicant.cin", "L32101UP1993PLC066581", "https://www.zaubacorp.com/x")]
    pages += [ev(f, v, "https://www.zaubacorp.com/x") for f, v in (  # one cited page per condition of T1-T6, all showing India
        ("applicant.name", "Acme"), ("company.registered_address", "Plot 1, Bengaluru 560001, India"), ("holder.pct:A@Acme", "100"),
        ("holder.regno:A", "U1"), ("holder.country:A", "India"), ("director.din:Bob", "1"), ("person.nationality:Bob", "India"),
        ("director.nationality:Bob", "India"), ("goods_source", "own manufacture in India"), ("product.manufacturer", "Acme"))]
    rules = [mk(t, RuleStatus.PASSED, [pages[0].evidence_id]) for t in ("T1", "T2", "T3", "T4", "T5", "T6")] + [mk("T7", RuleStatus.NOT_APPLICABLE), mk("T8", RuleStatus.PASSED)]
    prof = ps.compute(cfg, pages, rules, {"applicant": {"name": "Acme", "country": "India", "directors": []}, "holders": [], "docs": {}}, {"effective_ownership": []}, {"China"})
    assert item(prof, "T7")["earned"] == 0 and item(prof, "T7")["status"] == "not_verified"
    assert item(prof, "T8")["earned"] == 5 and item(prof, "T8")["citations"][0]["site"] == "zaubacorp.com"


def test_land_border_conditions_score_only_details_that_show_india():
    from backend.app.schemas.verification import RuleResult, RuleStatus
    cfg = ps.load_profile_config(CFG)
    mk = lambda rid: RuleResult(rule_id=rid, name=rid, clause="", status=RuleStatus.PASSED, mandatory=True, failure_severity="HIGH", demo_only=False, reason="r", evidence_ids=[])  # noqa: E731
    u = "https://connect.acuite.in/x"
    pages = [ev("holder.pct:Acer Incorporated@Acme", "100", u), ev("holder.country:Acer Incorporated", "Taiwan", u),  # Taiwan: not India, earns nothing
             ev("holder.pct:Raj Kumar@Acme", "40", u), ev("holder.country:Raj Kumar", "India", "https://www.tofler.in/y")]
    form = {"applicant": {"name": "Acme", "country": "India", "directors": []}, "holders": [], "docs": {}}
    prof = ps.compute(cfg, pages, [mk("T2")], form, {"effective_ownership": []}, {"China"})
    t2 = item(prof, "T2")
    met = {c["label"]: c["met"] for c in t2["conditions"]}
    assert met["Parent company named"] and met["Shareholding percentage"] and met["Parent incorporation country"]  # via the Indian holder only
    assert not met["Parent registration number"]
    only_taiwan = ps.compute(cfg, pages[:2], [mk("T2")], form, {"effective_ownership": []}, {"China"})
    assert item(only_taiwan, "T2")["earned"] == 0 and item(only_taiwan, "T2")["status"] == "not_verified"
