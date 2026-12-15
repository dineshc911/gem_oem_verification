"""The ONE live test: the full research pipeline for one real company against the real Claude API and real websites.
Spends API credit (capped by CLAUDE_MAX_USD_PER_RUN, 0.50 by default here); deselected unless run with -m live.

Run (in backend/):  uv run pytest -m live tests/live/test_live_pipeline.py -s
"""
import asyncio

import pytest

from backend.tests import delta_case as case


@pytest.mark.live
def test_delta_electronics_core_facts_on_two_sites(monkeypatch):
    for k, v in case.LIVE_ENV.items():  # test-time settings; a value already in the environment wins
        monkeypatch.setenv(k, __import__("os").environ.get(k, v))
    from backend.app.agents import fixture_replay, runner
    from backend.app.config import Settings
    s = Settings(execution_mode="live")
    if not s.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY is not set")
    form = case.form()
    out = asyncio.run(runner.run_research(s, "live-test", "live-run", form, lambda *a, **k: None))
    result = fixture_replay.score(s, form, out["evidence"])
    print("\nscore", result["score"], "| usage ~$", out.get("usage", {}).get("estimated_cost_usd"))
    for k, v in result["statuses"].items():
        print(f"  {k:20s} {v:30s} {result['values'].get(k) or ''}"[:200])
    case.check(result)
