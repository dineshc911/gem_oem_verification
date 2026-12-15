"""Record ONE live research run as a replay fixture: tests/fixtures/<CIN>.json.

This is the only part of the test tooling that spends API credit: it runs the real pipeline once (GLEIF, registry pages, website probe, the
agents with web_search / web_fetch, RDAP, citation link check) and saves the raw tool results, each agent's JSON answer, the
link-check outcome and the resulting statuses and score. Afterwards EXECUTION_MODE=replay_fixture and tests/live/test_replay_fixture.py
re-run parsing, verify and scoring from the file with zero API calls.

Usage (in backend/):
    uv run python scripts/record_fixture.py --cin <CIN> --name "<company name as entered>" [--agent registry] [--use-cache]

--agent      record only this agent (registry | directors | gst | ownership | digital | media); the others are left out of the fixture
--use-cache  allow the local Claude cache (a cache hit has no raw tool results, so the default is off)
The cost ceiling (CLAUDE_MAX_USD_PER_RUN), model and budgets come from backend/.env or the environment, as in any live run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND.parent))

from backend.app.agents import fixture_replay, runner  # noqa: E402
from backend.app.agents.keys import AGENT_KEYS  # noqa: E402
from backend.app.claude_research import client as claude_client  # noqa: E402
from backend.app.config import Settings  # noqa: E402
from backend.app.services import gleif_lookup, link_check, rdap_lookup, registry_lookup, website_probe  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cin", required=True)
    ap.add_argument("--name", required=True, help="the company name as an officer would enter it")
    ap.add_argument("--agent", choices=AGENT_KEYS, help="record only this agent")
    ap.add_argument("--use-cache", action="store_true", help="allow local Claude cache hits (no raw tool results for those)")
    ap.add_argument("--out", help="output file (default: <REPLAY_FIXTURE_DIR>/<CIN>.json)")
    a = ap.parse_args()
    cin = a.cin.strip().upper()

    s = Settings(execution_mode="live", claude_record_raw=True, findings_reuse=False, **({} if a.use_cache else {"claude_local_cache": False}))  # a clean run: nothing reused from the result store
    if not s.anthropic_api_key:
        print("ANTHROPIC_API_KEY is not set (backend/.env): nothing was run.")
        return 2
    if a.agent:
        runner.AGENT_KEYS = [a.agent]  # this run only: the runner loops over its own AGENT_KEYS

    rec: dict = {"agents": {}, "pre_agent_evidence": [], "link_check": [], "registered_name": None}

    # ---- capture wrappers (this process only) -------------------------------------------------------------------------------
    orig_research = claude_client.ClaudeResearch.research

    async def research(self, **kw):
        key = kw.get("agent")
        try:
            res = await orig_research(self, **kw)
        except Exception as exc:
            rec["agents"][key] = {"error": str(exc) if type(exc).__name__ == "ClaudeError" else type(exc).__name__}
            raise
        rec["agents"][key] = {"text": res.text, "urls": sorted(res.urls), "searches": res.searches, "fetches": res.fetches,
                              "from_cache": res.from_cache, "cost_usd": round(res.cost_usd, 4), "raw_blocks": res.raw_blocks}
        return res

    orig_lookup, orig_to_ev, orig_probe, orig_links = registry_lookup.lookup, registry_lookup.to_evidence, website_probe.probe, link_check.drop_dead_citations

    async def lookup(*args, **kw):
        reg = await orig_lookup(*args, **kw)
        rec["registered_name"] = reg.registered_name
        return reg

    def to_evidence(*args, **kw):
        ev = orig_to_ev(*args, **kw)
        rec["pre_agent_evidence"] += [e.model_dump(mode="json") for e in ev]
        return ev

    async def probe(*args, **kw):
        ev, info = await orig_probe(*args, **kw)
        rec["pre_agent_evidence"] += [e.model_dump(mode="json") for e in ev]
        return ev, info

    async def links(evidence, *args, **kw):
        out, dead = await orig_links(evidence, *args, **kw)
        for before, after in zip(evidence, out, strict=True):  # same order in and out: record what changed for each finding
            if after.access_status != before.access_status or after.reason != before.reason:
                tail = (after.reason or "")[len(before.reason or ""):]
                rec["link_check"].append({"field": before.field_name, "url": before.source_url or "", "value": str(before.observed_value),
                                          "drop": after.access_status != before.access_status,
                                          "note": tail.strip(" []").split(": ", 1)[-1]})
        return out, dead

    orig_gleif_ev, orig_rdap_ev = gleif_lookup.to_evidence, rdap_lookup.to_evidence

    def gleif_ev(*args, **kw):
        ev = orig_gleif_ev(*args, **kw)
        rec["pre_agent_evidence"] += [e.model_dump(mode="json") for e in ev]
        return ev

    def rdap_ev(*args, **kw):
        ev = orig_rdap_ev(*args, **kw)
        rec["pre_agent_evidence"] += [e.model_dump(mode="json") for e in ev]  # a free tool, not an agent: replayed with the pre-agent findings
        return ev

    gleif_lookup.to_evidence, rdap_lookup.to_evidence = gleif_ev, rdap_ev
    claude_client.ClaudeResearch.research = research
    registry_lookup.lookup, registry_lookup.to_evidence, website_probe.probe, link_check.drop_dead_citations = lookup, to_evidence, probe, links

    # ---- the live run ----------------------------------------------------------------------------------------------------------
    form = {"applicant": {"name": a.name, "cin": cin, "gstin": "", "pan": "", "directors": []}, "entities": [], "holders": [], "docs": {}, "mca": {}}
    print(f"Recording {cin} ({a.name}) with {s.claude_research_model}, effort {s.claude_research_effort}, "
          f"cost ceiling ${s.claude_max_usd_per_run} ... this calls the Anthropic API.")
    out = asyncio.run(runner.run_research(s, "fixture", "fixture-run", form, lambda *x, **k: None))

    fx = {"version": fixture_replay.FIXTURE_VERSION, "cin": cin, "name": a.name, "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
          "settings": {"model": s.claude_research_model, "effort": s.claude_research_effort, "max_searches": s.claude_max_searches_per_agent,
                       "max_fetches": s.claude_max_fetches_per_agent, "agents": list(runner.AGENT_KEYS)},
          "form": form, **rec, "usage": out.get("usage", {})}
    live = fixture_replay.score(s, form, out["evidence"])
    replayed = fixture_replay.score(s, form, fixture_replay.replay_research(fx, "fixture", "fixture-run")["evidence"])
    fx["expected"] = live
    if replayed != live:
        fx["replay_differs"] = replayed
        print("WARNING: replaying the fixture does not give the live result exactly; both are saved (expected = live).")
    path = Path(a.out) if a.out else fixture_replay.fixture_path(s, cin)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fx, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"Saved {path}")
    print(f"Score {live['score']}  (~${out.get('usage', {}).get('estimated_cost_usd')} estimated)")
    print(f"Verdict {live['verdict']}; hard flags: {live['hard_flags'] or 'none'}")
    for k, v in live["statuses"].items():
        print(f"  {k:6s} {v:15s} {live['earned'][k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
