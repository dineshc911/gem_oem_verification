import pytest

from backend.app.services import entity_matcher as em
from backend.app.services import ownership_calculator as oc


def test_company_name_normalisation():
    assert em.normalize_company_name("Sunrise Electronics Pvt. Ltd.") == em.normalize_company_name("SUNRISE ELECTRONICS PRIVATE LIMITED")
    assert em.compare_name("Delta Pumps & Systems Ltd", "Delta Pumps and Systems Limited")["status"] == "MATCHED"


def test_exact_identifier_matching_is_not_fuzzy():
    assert em.compare_identifier("U32109TN2015PTC098765", "u32109tn2015ptc098765")["status"] == "MATCHED"
    assert em.compare_identifier("AAECM4455Q", "AAECM4455R")["status"] == "MISMATCHED"
    assert em.compare_field("applicant.gstin", "07AAECM4455Q1Z8", "07AAECM4455Q1Z9")["status"] == "MISMATCHED"


def test_fuzzy_names_and_unrelated_company():
    assert em.compare_name("Hanwei Technology Co Ltd", "Hanwei Technologies Co. Limited")["status"] in ("MATCHED", "PARTIALLY_MATCHED")
    assert em.compare_name("Hanwei Technology Co Ltd", "Hanwha Solar Industries")["status"] == "MISMATCHED"


def test_missing_observed_is_unverified_not_mismatch():
    assert em.compare_field("applicant.country", "India", None)["status"] == "UNVERIFIED"


def test_dates_numbers_lists_address():
    assert em.compare_date("2015-03-02", "02/03/2015")["status"] == "MATCHED"
    assert em.compare_number(40, "40.0")["status"] == "MATCHED"
    assert em.compare_list(["A Ltd", "B Ltd"], ["b limited", "a ltd"])["status"] == "MATCHED"
    assert em.compare_address("12 Main Rd, Hosur", "12 main road hosur")["status"] == "MATCHED"
    assert em.conflicting(["India", "China"]) and not em.conflicting(["India", "india"])


def test_effective_ownership_indirect_product():
    form = {"applicant": {"name": "Seller Ltd", "country": "India"}, "entities": [{"name": "Company A", "country": "China"}],
            "holders": [{"heldIn": "Seller Ltd", "name": "Company A", "kind": "company", "country": "China", "pct": 40, "proof": "none"},
                        {"heldIn": "Seller Ltd", "name": "Other", "kind": "person", "country": "India", "pct": 60, "proof": "none"},
                        {"heldIn": "Company A", "name": "Mr X", "kind": "person", "country": "China", "pct": 80, "proof": "none"},
                        {"heldIn": "Company A", "name": "Ms Y", "kind": "person", "country": "India", "pct": 20, "proof": "none"}]}
    eff = {p["name"]: p["effective_pct"] for p in oc.calculate(form)["effective_ownership"]}
    assert eff["Mr X"] == pytest.approx(32.0) and eff["Ms Y"] == pytest.approx(8.0) and eff["Other"] == pytest.approx(60.0)


def test_multiple_paths_are_summed():
    form = {"applicant": {"name": "S", "country": "India"}, "entities": [{"name": "H", "country": "India"}],
            "holders": [{"heldIn": "S", "name": "X", "kind": "person", "country": "India", "pct": 10},
                        {"heldIn": "S", "name": "H", "kind": "company", "country": "India", "pct": 40},
                        {"heldIn": "S", "name": "Z", "kind": "person", "country": "India", "pct": 50},
                        {"heldIn": "H", "name": "X", "kind": "person", "country": "India", "pct": 50},
                        {"heldIn": "H", "name": "W", "kind": "person", "country": "India", "pct": 50}]}
    eff = {p["name"]: p["effective_pct"] for p in oc.calculate(form)["effective_ownership"]}
    assert eff["X"] == pytest.approx(30.0)


def test_circular_ownership_detected_and_incomplete_totals():
    form = {"applicant": {"name": "S", "country": "India"}, "entities": [{"name": "A", "country": "India"}],
            "holders": [{"heldIn": "S", "name": "A", "kind": "company", "pct": 60}, {"heldIn": "A", "name": "S", "kind": "company", "pct": 50}]}
    r = oc.calculate(form)
    assert r["circular_relationships"] and "S" in r["incomplete_totals"]
    assert r["effective_ownership"] == []  # unresolved, never guessed


def test_missing_ownership_is_unresolved(form):
    f = form("case_02_partial")
    r = oc.calculate(f)
    assert any(p["name"] == "Vikram Shah" for p in r["effective_ownership"])
    assert next(p for p in r["effective_ownership"] if p["name"] == "Vikram Shah")["effective_pct"] == pytest.approx(35.7)
