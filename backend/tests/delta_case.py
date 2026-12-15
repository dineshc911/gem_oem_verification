"""The one company the live test and its replay test check. Company data lives only under tests/ (never in app/ or config/)."""
from backend.app.services import field_verification as fv
from backend.app.utils.identifiers import decode_cin

CIN = "U32109TN2008FTC120482"
NAME = "Delta Electronics Pvt. Ltd."  # as an officer would enter it
REGISTERED = "DELTA ELECTRONICS INDIA PRIVATE LIMITED"
PAN = "AACCD9731G"

# test-time settings: cheapest model, small budgets, cache on, hard cost ceiling (an env var set by the user wins)
LIVE_ENV = {"CLAUDE_RESEARCH_MODEL": "claude-haiku-5-5", "CLAUDE_RESEARCH_EFFORT": "low", "CLAUDE_MAX_SEARCHES_PER_AGENT": "4",
            "CLAUDE_MAX_FETCHES_PER_AGENT": "3", "CLAUDE_LOCAL_CACHE": "true", "CLAUDE_MAX_USD_PER_RUN": "0.50"}


def form() -> dict:
    return {"applicant": {"name": NAME, "cin": CIN, "gstin": "", "pan": "", "directors": []}, "entities": [], "holders": [], "docs": {}, "mca": {}}


def check(result: dict) -> None:
    """result = fixture_replay.score(...): {score, verdict, statuses (evidence level by test id), values, earned, hard_flags}."""
    import json
    from pathlib import Path
    d = decode_cin(CIN)
    assert d["valid"] and d["listed"] == "U" and d["state_name"] == "Tamil Nadu" and d["type"] == "FTC", d
    st, val, earned = result["statuses"], result["values"], result["earned"]
    assert len(st) == 28, sorted(st)
    marks = {f"t{t['no']:02d}": t["marks"] for t in json.loads((Path(__file__).parents[1] / "config" / "test_list.json").read_text(encoding="utf-8"))}
    assert earned["t15"] == marks["t15"], ("test 15 must have full marks", st["t15"], val.get("t15"))  # short entered name is not penalised
    assert fv.norm_company_name(val["t15"]) == fv.norm_company_name(REGISTERED), val["t15"]
    assert "active" in str(val["t16"]).lower() and st["t16"] in ("GOVERNMENT", "PUBLIC_AGREE"), (st["t16"], val["t16"])
    assert fv.norm_date(val["t17"]) == "2008-06-20", val["t17"]
    assert str(val["t19"]).startswith("33"), val["t19"]  # home-state GSTIN
    assert fv.norm_id(val["t21"]) == PAN, val["t21"]
    raised = [n for n in result["hard_flags"] if 13 <= n <= 22]
    assert not raised, ("no hard flag from tests 13-22", raised)
