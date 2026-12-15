import copy
import json

import pytest

from backend.app.services import recommendation_service as rs
from backend.app.services import rule_engine
from backend.app.services.scoring_engine import Scorer, load_weightage, validate_weightage


@pytest.fixture
def wcfg(cfg_dir):
    return load_weightage(cfg_dir / "weightage.json")


def run(wcfg, form, case):
    d = form(case)
    return Scorer(wcfg).analyze(d)


def test_case1_matches_scorecard_document(wcfg, form):
    r = run(wcfg, form, "case_01_complete")
    assert r["status"] == "clear" and r["overall"] == 96
    assert {t["id"]: t["conf"] for t in r["tests"]}["T4"] == 96
    assert next(t for t in r["tests"] if t["id"] == "T7")["result"] == "na"  # NOT_APPLICABLE excluded and weights rescaled


def test_case2_gap_scores_cannot_confirm_penalty(wcfg, form):
    r = run(wcfg, form, "case_02_partial")
    confs = {t["id"]: t["conf"] for t in r["tests"]}
    assert confs["T4"] == 46 and confs["T6"] == 48 and r["overall"] == 60 and r["status"] == "review"
    assert r["raw"] == 60  # 5,696 / 95 from the document


def test_case3_problem_found_and_effective_share(wcfg, form):
    d = form("case_03_mismatch")
    d["applicant"]["role"] = "Reseller"
    r = Scorer(wcfg).analyze(d)
    assert r["overall"] == 85 and r["status"] == "concern"
    zhang = next(p for p in r["effective_ownership"] if p["name"] == "Zhang Wei")
    assert zhang["effective_pct"] == pytest.approx(32.0)


def test_reseller_weights_differ_and_sum_to_100(wcfg):
    assert wcfg["weights"]["OEM"]["T5"] == 8 and wcfg["weights"]["Reseller"]["T5"] == 15
    assert all(sum(w.values()) == 100 for w in wcfg["weights"].values())


def test_valid_dpiit_registration_moves_problem_to_officer_check(wcfg, form):
    d = form("case_03_mismatch")
    d["docs"]["dpiit"] = {"has": True, "number": "REG-1", "validTo": "2099-12-31"}
    assert Scorer(wcfg).analyze(d)["status"] == "review"
    d["docs"]["dpiit"]["validTo"] = "2001-01-01"
    assert Scorer(wcfg).analyze(d)["status"] == "concern"


def test_weakest_link_cap(wcfg, form):
    d = form("case_02_partial")
    d["docs"]["annV"] = True
    r = Scorer(wcfg).analyze(d)
    assert r["overall"] <= 60


def test_invalid_weightage_config_rejected(wcfg):
    bad = copy.deepcopy(wcfg)
    bad["weights"]["OEM"]["T1"] = 11
    with pytest.raises(ValueError):
        validate_weightage(bad)
    bad = copy.deepcopy(wcfg)
    bad["thresholds"] = {"clear_min": 50, "review_min": 70}
    with pytest.raises(ValueError):
        validate_weightage(bad)


def test_invalid_rule_config_rejected(cfg_dir):
    cfg = json.loads((cfg_dir / "business_rules.json").read_text(encoding="utf-8"))
    cfg["rules"][0]["operator"] = "__import__('os')"  # code in config must never be evaluated
    with pytest.raises(ValueError):
        rule_engine.validate_rules(cfg)
    del cfg["rules"][1]["mandatory"]
    cfg["rules"][0]["operator"] = "lte"
    with pytest.raises(ValueError):
        rule_engine.validate_rules(cfg)


def _rules(cfg_dir, wcfg, d):
    rcfg = rule_engine.load_rules(cfg_dir / "business_rules.json")
    a = Scorer(wcfg).analyze(d)
    return a, rule_engine.evaluate(rcfg, d, a, set(wcfg["border_countries"]), {}, "REPLAY"), rcfg


def test_recommendations_and_unapproved_rules_in_live(cfg_dir, wcfg, form):
    for case, expect in (("case_01_complete", "RECOMMEND_APPROVAL"), ("case_02_partial", "NEEDS_HUMAN_VERIFICATION"),
                         ("case_03_mismatch", "RECOMMEND_REJECTION")):
        a, rules, rcfg = _rules(cfg_dir, wcfg, form(case))
        rec = rs.recommend(a, rules, rcfg["approved"], "REPLAY", wcfg["thresholds"], 0)
        assert rec["recommendation"] == expect and rec["final_decision_status"] == "PENDING_HUMAN_REVIEW"
        live = rs.recommend(a, rules, rcfg["approved"], "LIVE", wcfg["thresholds"], 0)
        assert live["recommendation"] == "NEEDS_HUMAN_VERIFICATION"  # unapproved demo rules cannot drive live eligibility
        assert live["provisional_recommendation"] == expect


def test_evidence_coverage_and_unavailable_score(cfg_dir, wcfg, form):
    a, rules, rcfg = _rules(cfg_dir, wcfg, form("case_02_partial"))
    m = rs.coverage_metrics(a)
    assert 0 < m["evidence_coverage"] < 100  # gaps reduce coverage, not the match score
    for t in a["tests"]:
        t["result"] = "gap"
    assert rs.coverage_metrics(a)["verified_match_score"] is None


def test_failure_in_non_mandatory_rule_does_not_reject(cfg_dir, wcfg, form):
    a, rules, rcfg = _rules(cfg_dir, wcfg, form("case_03_mismatch"))
    for r in rules:
        r.mandatory = False
    assert rs.recommend(a, rules, True, "REPLAY", wcfg["thresholds"], 0)["recommendation"] != "RECOMMEND_REJECTION"
