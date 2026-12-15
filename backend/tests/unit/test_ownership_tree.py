from backend.app.config import ROOT
from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
from backend.app.services import ownership_calculator, profile_scorecard
from backend.app.services.scoring_engine import norm
from backend.app.services.verification_service import apply_evidence

BORDER = {"China", "Pakistan"}


def ev(field, value, rel=0.9):
    return Evidence(application_id="a", verification_run_id="r", agent_name="ownership", field_name=field, observed_value=value,
                    source_name="site", source_type="registry_aggregator", source_reliability=rel,
                    access_status=AccessStatus.ACCESSIBLE, verification_status=VerificationStatus.UNVERIFIED)


def form():
    return {"applicant": {"name": "Sunrise Electronics Pvt Ltd", "country": "India", "directors": []}, "holders": [], "entities": [], "mca": {}}


def test_research_evidence_fills_directors_and_holders_without_inventing_nationality():
    f, notes = apply_evidence(form(), [
        ev("company.directors", ["Ramesh Iyer", "Suresh Nair"]),
        ev("director.nationality:Ramesh Iyer", "India"),
        ev("holder.pct:Ramesh Iyer@Sunrise Electronics Pvt Ltd", 55),
        ev("holder.pct:Kavya Capital Pvt Ltd@Sunrise Electronics Pvt Ltd", 20),
        ev("holder.pct:Kavya Rao@Kavya Capital Pvt Ltd", 60),
        ev("person.nationality:Kavya Rao", "India"),
    ], BORDER)
    dirs = {d["name"]: d for d in f["applicant"]["directors"]}
    assert dirs["Ramesh Iyer"]["nationality"] == "India" and dirs["Suresh Nair"]["nationality"] == ""
    kinds = {h["name"]: h["kind"] for h in f["holders"]}
    assert kinds == {"Ramesh Iyer": "person", "Kavya Capital Pvt Ltd": "company", "Kavya Rao": "person"}
    assert notes


def test_tree_has_owners_above_company_and_directors_beside():
    f, _ = apply_evidence(form(), [
        ev("company.directors", ["Ramesh Iyer", "Suresh Nair"]),
        ev("director.nationality:Ramesh Iyer", "India"),
        ev("holder.pct:Ramesh Iyer@Sunrise Electronics Pvt Ltd", 55),
        ev("holder.pct:Kavya Capital Pvt Ltd@Sunrise Electronics Pvt Ltd", 20),
        ev("holder.pct:Kavya Rao@Kavya Capital Pvt Ltd", 60),
        ev("person.nationality:Kavya Rao", "China"),
    ], BORDER)
    t = profile_scorecard.ownership_tree(f, ownership_calculator.calculate(f), BORDER, {})
    by = {n["name"]: n for n in t["nodes"]}
    assert by["Sunrise Electronics Pvt Ltd"]["depth"] == 0
    assert by["Ramesh Iyer"]["depth"] == 1 and by["Ramesh Iyer"]["director"]
    assert by["Kavya Capital Pvt Ltd"]["depth"] == 1 and by["Kavya Rao"]["depth"] == 2
    assert by["Suresh Nair"]["depth"] == 1 and by["Suresh Nair"]["director"] and by["Suresh Nair"]["country"] == ""
    assert by["Kavya Rao"]["border"] and by["Kavya Rao"]["eff_pct"] == 12.0
    assert {"from": norm("Kavya Rao"), "to": norm("Kavya Capital Pvt Ltd"), "pct": 60.0} in t["links"]
    assert t["max_depth"] == 2


def test_holder_of_an_unlisted_company_does_not_break_the_graph():
    f = form()
    f["applicant"]["name"] = "Dixon Technologies"
    f, _ = apply_evidence(f, [ev("holder.pct:Atul Lall@Dixon Technologies (India) Limited", 3.5), ev("holder.pct:Some Fund@Unlisted Parent Ltd", 40)], BORDER)
    own = ownership_calculator.calculate(f)  # used to raise KeyError: 'label'
    assert {h["heldIn"] for h in f["holders"]} == {"Dixon Technologies", "Unlisted Parent Ltd"}
    tree = profile_scorecard.ownership_tree(f, own, BORDER, {})
    assert {n["name"] for n in tree["nodes"]} >= {"Dixon Technologies", "Atul Lall"}


def test_ai_notes_fill_rows_but_never_an_empty_row_or_a_score():
    profile = {"sections": [{"id": "gov", "items": [
        {"id": "cin", "label": "CIN", "status": "verified", "earned": 3, "weight": 3, "value": "L1", "citations": [{"site": "a.com", "value": "L1"}, {"site": "b.com", "value": "L1"}]},
        {"id": "pan", "label": "PAN", "status": "not_verified", "earned": 0, "weight": 2, "citations": [], "notes": "Data not available in open source."}]}]}
    rows = profile_scorecard.notes_payload(profile)
    assert [r["id"] for r in rows] == ["cin"] and rows[0]["citations"][1]["site"] == "b.com"
    n = profile_scorecard.apply_ai_notes(profile, {"notes": {"cin": "Validated: a.com and b.com agree on L1.", "pan": "PAN verified from everywhere."}})
    items = profile["sections"][0]["items"]
    assert n == 1 and items[0]["notes_source"] == "ai" and items[0]["earned"] == 3
    assert items[1]["notes"] == "Data not available in open source." and "notes_source" not in items[1]
    assert profile_scorecard.apply_ai_notes(profile, "garbage") == 0


def _lb_rules(form, evidence):
    from backend.app.services import verification_service as vs
    out = vs.compute(application_id="a", run_id="r", form=form, evidence=evidence, tasks=[], cfg_dir=ROOT / "config", mode="LIVE")
    return {r.rule_id: r.status.value for r in out["rules"]}, out


def _ui_form(cin="L32101UP1993PLC066581"):
    return {"applicant": {"role": "OEM", "name": "Dixon Technologies (India) Limited", "cin": cin, "directors": [], "country": "", "countryProof": "none"},
            "entities": [], "holders": [], "docs": {"source": ""}, "mca": {}}


def _cin_ev(value, url, rel=0.8):
    return Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name="applicant.cin", submitted_value="L32101UP1993PLC066581",
                    observed_value=value, source_name=url, source_url=url, source_type="registry_aggregator", source_reliability=rel,
                    access_status=AccessStatus.ACCESSIBLE)


def test_land_border_ui_form_t1_from_cin_and_no_default_passes_without_data():
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**_ui_form()).model_dump()
    rules, out = _lb_rules(form, [_cin_ev("L32101UP1993PLC066581", "https://www.zaubacorp.com/x"), _cin_ev("L32101UP1993PLC066581", "https://www.tofler.in/y")])
    assert rules["T1"] == "PASSED" and out["effective_form"]["applicant"]["country"] == "India"
    # nothing is known about owners, goods or directors: these must not pass by default
    assert rules["T2"] == "UNRESOLVED" and rules["T4"] == "UNRESOLVED" and rules["T5"] == "UNRESOLVED"
    assert rules["T3"] == "UNRESOLVED" and rules["T6"] == "UNRESOLVED"


def test_t5_passes_only_when_a_page_says_the_company_manufactures():
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**_ui_form()).model_dump()
    act = Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name="company.business_activity",
                   observed_value="Manufacture of electronic components (NIC 32101)", source_name="zaubacorp.com", source_url="https://www.zaubacorp.com/x",
                   source_type="registry_aggregator", source_reliability=0.8, access_status=AccessStatus.ACCESSIBLE)
    rules, _ = _lb_rules(form, [_cin_ev("L32101UP1993PLC066581", "https://www.zaubacorp.com/x"), act])
    assert rules["T5"] == "PASSED"
    rules2, _ = _lb_rules(form, [_cin_ev("a description with no identifier", "https://www.zaubacorp.com/x"), act])
    assert rules2["T1"] != "FAILED"


def test_cin_description_does_not_make_the_real_cin_conflict_and_t1_passes():
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**_ui_form()).model_dump()
    desc = _cin_ev("Well-formed: listed, NIC 32101, UP, 1993, public limited", "https://www.zaubacorp.com/d", 0.9)
    desc.submitted_value = None  # the model often leaves it out: the form's CIN is used
    rules, out = _lb_rules(form, [desc, _cin_ev("L32101UP1993PLC066581", "https://www.zaubacorp.com/x"), _cin_ev("L32101UP1993PLC066581", "https://www.tofler.in/y")])
    assert rules["T1"] == "PASSED"
    cin = next(i for s in out["profile"]["sections"] for i in s["items"] if i["id"] == "cin")
    assert cin["status"] == "verified" and cin["earned"] == 3


def test_stated_nationality_is_normalised_and_fills_directors_for_t3_t6():
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**_ui_form()).model_dump()

    def e(field, value, url, rel=0.7):
        return Evidence(application_id="a", verification_run_id="r", agent_name="ownership", field_name=field, observed_value=value, source_name=url,
                        source_url=url, source_type="registry_aggregator", source_reliability=rel, access_status=AccessStatus.ACCESSIBLE)
    evs = [_cin_ev("L32101UP1993PLC066581", "https://www.zaubacorp.com/x"), e("company.directors", "Sunil Vachani, Atul Lall", "https://www.tofler.in/y"),
           e("person.nationality:Sunil Vachani", "Indian", "https://trendlyne.com/s"), e("person.nationality:Atul Lall", "Chinese", "https://trendlyne.com/s")]
    _, out = _lb_rules(form, evs)
    dirs = {d["name"]: d for d in out["effective_form"]["applicant"]["directors"]}
    assert dirs["Sunil Vachani"]["nationality"] == "India" and dirs["Sunil Vachani"]["proof"] == "declaration"
    assert dirs["Atul Lall"]["nationality"] == "China"  # "Chinese" must reach the land-border rules as China


def test_https_row_cites_the_official_website_page():
    page = _cin_ev("Dixon Technologies", "https://www.dixoninfo.com/", 0.8)
    page.field_name = "website.official"
    https = Evidence(application_id="a", verification_run_id="r", agent_name="digital_presence", field_name="website.https", observed_value="yes",
                     source_name="dixoninfo.com (official website)", source_type="company_website", source_reliability=0.8, access_status=AccessStatus.ACCESSIBLE,
                     verification_status=VerificationStatus.MATCHED)
    cfg = profile_scorecard.load_profile_config(ROOT / "config")
    prof = profile_scorecard.compute(cfg, [page, https], [], {"applicant": {"name": "X", "country": "India", "directors": []}, "holders": [], "docs": {}},
                                     {"effective_ownership": []}, BORDER)
    row = next(i for s in prof["sections"] for i in s["items"] if i["id"] == "https")
    assert [c["site"] for c in row["citations"]] == ["dixoninfo.com"] and "official website" in row["notes"]


def _news(text, url):
    return Evidence(application_id="a", verification_run_id="r", agent_name="media", field_name="news.ownership_change", observed_value=text, source_name=url,
                    source_url=url, source_type="news", source_reliability=0.7, access_status=AccessStatus.SEARCH_SNIPPET_ONLY)


def _t7(evs):
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**{**_ui_form(), "docs": {"source": "", "consortium": "unknown"}}).model_dump()
    rules, out = _lb_rules(form, [_cin_ev("L32101UP1993PLC066581", "https://www.zaubacorp.com/x"), *evs])
    row = next(i for s in out["profile"]["sections"] for i in s["items"] if i["id"] == "T7")
    return rules["T7"], row


def test_t7_scores_only_with_a_cited_page_and_never_passes_a_border_joint_venture():
    st, row = _t7([])
    assert st == "UNRESOLVED" and row["earned"] == 0 and row["status"] == "not_verified"
    st, row = _t7([_news("Dixon wins PLI approval for display modules", "https://www.bsmedia.com/a")])
    assert st == "NOT_APPLICABLE" and row["earned"] == 2 and row["status"] == "verified" and row["citations"][0]["site"] == "bsmedia.com"
    st, row = _t7([_news("Dixon forms joint venture with Longcheer", "https://www.bsmedia.com/a")])
    assert st == "UNRESOLVED" and row["status"] == "partial" and row["earned"] == 1  # JV reviewed, partner country unknown: half the conditions
    st, row = _t7([_news("Dixon in joint venture with Chinese firm HKC", "https://www.bsmedia.com/a")])
    assert st == "FAILED"
