"""Replay of the recorded live run (tests/fixtures/<CIN>.json from scripts/record_fixture.py): parsing, GST pivot, the recorded link
check, verify and scoring, with every API and network call blocked. Skipped until the fixture has been recorded."""
import pytest

from backend.tests import delta_case as case


def _blocked(*a, **k):
    raise AssertionError("replay_fixture must not make any API or network call")


def test_replayed_delta_run_gives_the_recorded_statuses_and_score(monkeypatch):
    from backend.app.agents import fixture_replay
    from backend.app.config import Settings
    s = Settings(_env_file=None, execution_mode="replay_fixture")
    if not fixture_replay.fixture_path(s, case.CIN).exists():
        pytest.skip(f"no recorded fixture yet: run scripts/record_fixture.py --cin {case.CIN} --name \"{case.NAME}\"")
    import httpx

    from backend.app.claude_research import client
    monkeypatch.setattr(client.ClaudeResearch, "research", _blocked)
    monkeypatch.setattr(client.ClaudeResearch, "complete", _blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", _blocked)
    monkeypatch.setattr(httpx.Client, "send", _blocked)
    fx = fixture_replay.load(s, case.CIN)
    out = fixture_replay.replay_research(fx, "replay", "replay-run")
    assert out["usage"]["claude_calls"] == 0
    result = fixture_replay.score(s, fx["form"], out["evidence"])
    case.check(result)
    assert result["statuses"] == fx["expected"]["statuses"] and result["score"] == fx["expected"]["score"]  # same assertions + the recorded total


def test_replay_fixture_mode_needs_a_recorded_file(tmp_path):
    from backend.app.agents import fixture_replay
    from backend.app.config import Settings
    s = Settings(_env_file=None, execution_mode="replay_fixture", replay_fixture_dir=tmp_path)
    with pytest.raises(FileNotFoundError, match="record_fixture.py"):
        fixture_replay.load(s, "U00000XX0000PTC000000")


def test_replay_rebuilds_findings_and_link_check_offline(tmp_path):
    """A hand-made two-site fixture (no real company): the replayed rows score exactly like a live run would."""
    import json

    from backend.app.agents import fixture_replay
    from backend.app.config import Settings
    cin = "U00000KA2000PTC000001"
    page = lambda field, value, url: {"field_name": field, "observed_value": value, "source_name": url, "source_url": url, "access_status": "ACCESSIBLE"}  # noqa: E731
    text = json.dumps({"findings": [page("mca.status", "Active", "https://one.example/a"), page("mca.status", "Active", "https://two.example/b"),
                                    page("company.incorporation_date", "2000-01-01", "https://gone.example/c")]})
    fx = {"version": fixture_replay.FIXTURE_VERSION, "cin": cin, "name": "Test Co Pvt Ltd",
          "form": {"applicant": {"name": "Test Co Pvt Ltd", "cin": cin, "directors": []}, "holders": [], "entities": [], "docs": {}},
          "pre_agent_evidence": [], "agents": {"registry": {"text": text, "urls": ["https://one.example/a", "https://two.example/b", "https://gone.example/c"]}},
          "link_check": [{"field": "company.incorporation_date", "url": "https://gone.example/c", "value": "2000-01-01", "drop": True, "note": "404"}]}
    (tmp_path / f"{cin}.json").write_text(json.dumps(fx), encoding="utf-8")
    s = Settings(_env_file=None, execution_mode="replay_fixture", replay_fixture_dir=tmp_path)
    out = fixture_replay.replay_research(fixture_replay.load(s, cin), "a", "r")
    r = fixture_replay.score(s, fx["form"], out["evidence"])
    assert r["statuses"]["t16"] == "PUBLIC_AGREE" and r["statuses"]["t17"] == "UNRESOLVED"  # the dead link is dropped
