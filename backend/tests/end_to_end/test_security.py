"""Phase 2: API key on every endpoint except health and the /ui page, per-key run limit, per-run cost ceiling."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from backend.app.claude_research import ClaudeError, ClaudeResearch
from backend.app.config import Settings
from backend.app.main import create_app

KEY = "test-key-123"
H = {"X-API-Key": KEY}


def _client(tmp_path, **kw):
    return TestClient(create_app(Settings(_env_file=None, data_dir=tmp_path / "d", execution_mode="replay", app_api_key=KEY, **kw)))


def test_health_and_ui_page_are_open_everything_else_needs_the_key(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/api/v1/health").status_code == 200
        assert c.get("/ui").status_code in (200, 503)  # 503 only when the frontend is not built
        for method, url in (("get", "/api/v1/ui/config"), ("get", "/api/v1/applications"), ("get", "/api/v1/demo/cases"),
                            ("post", "/api/v1/ui/verifications"), ("post", "/api/v1/applications/x/verify"), ("post", "/api/v1/applications/x/level2"),
                            ("post", "/api/v1/verification/company"), ("get", "/api/v1/applications/x/profile")):
            r = getattr(c, method)(url, **({"json": {}} if method == "post" else {}))
            assert r.status_code == 401 and r.json()["error"]["code"] == "api_key_required", url
            r = getattr(c, method)(url, headers={"X-API-Key": "wrong"}, **({"json": {}} if method == "post" else {}))
            assert r.status_code == 401, url
        assert c.get("/api/v1/ui/config", headers=H).status_code == 200
        assert c.get("/api/v1/demo/cases", headers=H).status_code == 200


def test_runs_per_hour_limit_per_key(tmp_path):
    with _client(tmp_path, app_runs_per_hour=2) as c:
        body = {"entity_name": "Acme Electronics Private Limited", "gstin": "U31900DL1995PTC071387"}
        assert [c.post("/api/v1/ui/verifications", json=body, headers=H).status_code for _ in range(3)] == [202, 202, 429]
        assert c.post("/api/v1/ui/verifications", json=body, headers=H).json()["error"]["code"] == "rate_limited"
        assert c.get("/api/v1/ui/config", headers=H).status_code == 200  # reads are not counted


def test_blank_app_api_key_leaves_the_api_open_for_local_development(tmp_path):
    with TestClient(create_app(Settings(_env_file=None, data_dir=tmp_path / "d", execution_mode="replay"))) as c:
        assert c.get("/api/v1/ui/config").status_code == 200


# ---------------------------------------------------------------- cost ceiling
def test_research_stops_calling_the_api_once_the_run_is_over_its_cost_ceiling(tmp_path):
    s = Settings(_env_file=None, data_dir=tmp_path / "d", anthropic_api_key="sk-test", claude_max_usd_per_run=0.5, claude_local_cache=False)
    cr = ClaudeResearch(s, token_log=NS(arecord=lambda *a, **k: asyncio.sleep(0), path=tmp_path / "t.xlsx"), client=NS())
    cr.totals["estimated_cost_usd"] = 0.6  # earlier agents of this run already spent this much
    with pytest.raises(ClaudeError, match="COST_CEILING"):
        asyncio.run(cr.research(system="s", user="u", agent="government"))


def test_agents_not_started_after_the_ceiling_are_recorded(tmp_path, monkeypatch):
    from backend.app.agents import runner
    from backend.app.claude_research.client import ResearchResult
    spent = {"usd": 0.0}

    class Fake:
        def __init__(self, s, *a, **k):
            self.s, self.tlog = s, NS(path=tmp_path / "t.xlsx")
            self.totals = {"prompt_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0, "web_searches": 0,
                           "web_fetches": 0, "estimated_cost_usd": 0.0, "claude_calls": 0}

        def over_budget(self):
            return spent["usd"] >= self.s.claude_max_usd_per_run

        async def research(self, *, system, user, agent, app_id=None, run_id=None, on_turn=None, valid=None, max_searches=None, max_fetches=None):
            spent["usd"] += 1.0  # each of the first three (parallel) agents costs $1: the ownership agent, launched last, is never started
            self.totals["estimated_cost_usd"] = spent["usd"]
            return ResearchResult(text=json.dumps({"findings": []}))

    monkeypatch.setattr(runner, "ClaudeResearch", Fake)
    s = Settings(_env_file=None, data_dir=tmp_path / "d", anthropic_api_key="sk-test", registry_gate=False, check_citation_links=False,
                 claude_max_usd_per_run=3.0)
    events = []
    form = {"applicant": {"name": "Acme", "cin": "", "gstin": ""}, "entities": [], "holders": [], "docs": {}}
    out = asyncio.run(runner.run_research(s, "a", "r", form, lambda et, msg="", **kw: events.append((et, msg))))
    assert out["agents"]["ownership"]["status"] == "FAILED" and "COST_CEILING" in out["agents"]["ownership"]["error"]
    assert out["usage"]["cost_ceiling"]["reached"] and "ownership" in out["usage"]["cost_ceiling"]["agents_stopped"]
    assert any(et == "agent.failed" and "ownership" in msg for et, msg in events)
