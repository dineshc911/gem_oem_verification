"""One replay check (no API, no network) for the land-border tests: ownership split, test 8 worst case, test 3 upstream/downstream."""
from backend.app.agents import fixture_replay
from backend.app.config import Settings


def test_dixon_land_border_replay_scores_46_of_50_with_no_hard_flag():
    s = Settings(_env_file=None, execution_mode="replay_fixture")
    fx = fixture_replay.load(s, "L32101UP1993PLC066581")
    out = fixture_replay.replay_research(fx, "replay", "replay-run")
    r = fixture_replay.score(s, fx["form"], out["evidence"])
    assert r["sections"]["dir"] == 46 and not r["hard_flags"], (r["sections"], r["hard_flags"], r["statuses"], r["earned"])
    assert r["earned"]["t08"] == 8 and r["earned"]["t03"] == 8 and r["earned"]["t02"] == 8 and r["earned"]["t04"] == 8 and r["earned"]["t09"] == 5
    assert 3 in r["review_notes"] and "JVs with China partners" in r["review_notes"][3] and "not control over the bidder" in r["review_notes"][3]
