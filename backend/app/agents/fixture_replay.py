"""Replay one recorded research run (EXECUTION_MODE=replay_fixture): parsing, GST pivot, the recorded link-check outcome, verify and
scoring run exactly as in a live run, with ZERO API calls and ZERO network calls. A fixture is written once by
scripts/record_fixture.py from a real live run; nothing in it is hand-made and nothing here names a company.

Fixture layout (JSON, tests/fixtures/<CIN>.json):
  cin, name, recorded_at, settings      what was run and how
  pre_agent_evidence                    the no-model steps: GLEIF, registry pages for the CIN, the website probe, RDAP
  registered_name                       the name the registry pages printed for the CIN (every search used it)
  agents{key: {text, urls, searches, fetches, raw_blocks, error}}   each agent's final answer and its raw tool results
  link_check[{field, url, value, drop, note}]   what the citation link check did to each finding
  expected{statuses, score}             the result at record time (the replay test compares against it)
"""
from __future__ import annotations

import json
from pathlib import Path

from ..config import Settings
from ..schemas.evidence import AccessStatus, Evidence
from .keys import AGENT_KEYS
from .runner import parse_findings, to_evidence

FIXTURE_VERSION = 2


def fixture_path(s: Settings, cin: str) -> Path:
    return Path(s.replay_fixture_dir) / f"{(cin or '').strip().upper()}.json"


def load(s: Settings, cin: str) -> dict:
    p = fixture_path(s, cin)
    if not p.exists():
        raise FileNotFoundError(f"No recorded fixture {p.name} in {p.parent}. Record one with scripts/record_fixture.py (one live run).")
    fx = json.loads(p.read_text(encoding="utf-8"))
    if fx.get("version") != FIXTURE_VERSION:
        raise ValueError(f"Fixture {p.name} has version {fx.get('version')}; expected {FIXTURE_VERSION}. Record it again.")
    return fx


def link_key(e: Evidence) -> tuple[str, str, str]:
    return e.field_name, e.source_url or "", str(e.observed_value)


def apply_link_check(evidence: list[Evidence], recorded: list[dict]) -> list[Evidence]:
    """Re-apply the recorded link-check result to the same findings (matched by field, URL and value), without fetching anything."""
    by = {(r["field"], r["url"], r["value"]): r for r in recorded}
    out = []
    for e in evidence:
        r = by.get(link_key(e))
        if r and r.get("drop"):
            e = e.model_copy(update={"access_status": AccessStatus.NOT_FOUND, "manual_review_required": True,
                                     "reason": f"{e.reason or ''} [cited link dropped: {r.get('note') or ''}]".strip()})
        elif r and r.get("note"):
            e = e.model_copy(update={"reason": f"{e.reason or ''} [link not checkable: {r['note']}]".strip()})
        out.append(e)
    return out


def replay_research(fx: dict, app_id: str, run_id: str, emit=lambda *a, **k: None) -> dict:
    """Rebuild run_research()'s result from a fixture. Same shape: {evidence, agents, usage}."""
    evidence = [Evidence.model_validate({**d, "application_id": app_id, "verification_run_id": run_id}) for d in fx.get("pre_agent_evidence", [])]
    agents: dict[str, dict] = {}
    for key in AGENT_KEYS:
        a = (fx.get("agents") or {}).get(key)
        if a is None:
            continue
        emit("agent.started", f"{key} agent (replayed from a recorded run)", agent_name=key, metadata={"replay_fixture": True, "llm": "bypassed"})
        if a.get("error") or not a.get("text"):
            agents[key] = {"status": "FAILED", "error": a.get("error") or "NO_OUTPUT", "evidence_count": 0, "tool_calls": 0}
            emit("agent.failed", f"{key}: {agents[key]['error']}", agent_name=key, execution_status=agents[key]["error"])
            continue
        items, rejected = to_evidence(parse_findings(a["text"]), key, app_id, run_id, set(a.get("urls") or []))
        evidence.extend(items)
        agents[key] = {"status": "REPLAYED", "evidence_count": len(items), "rejected_findings": rejected,
                       "tool_calls": int(a.get("searches") or 0) + int(a.get("fetches") or 0), "replay_fixture": True}
        emit("agent.completed", f"{key}: {len(items)} finding(s) (replayed)", agent_name=key)
    evidence = apply_link_check(evidence, fx.get("link_check") or [])
    return {"evidence": evidence, "agents": agents,
            "usage": {"external_calls": 0, "claude_calls": 0, "replay_fixture": fx.get("cin"), "recorded_at": fx.get("recorded_at")}}


def score(s: Settings, form: dict, evidence: list[Evidence]) -> dict:
    """The 28-test result for a form and its research evidence, exactly as a run computes it (offline checks included)."""
    from ..schemas.application import ApplicationForm
    from ..services import profile_scorecard, verification_service
    form = {**form, "applicant": {"role": "OEM", **{k: v for k, v in form["applicant"].items() if v not in (None, "")}}}  # verification runs for an OEM
    form = ApplicationForm.model_validate({k: v for k, v in form.items() if k in ApplicationForm.model_fields}).model_dump()
    checks = profile_scorecard.format_check_evidence(form, "fixture", "fixture-run")
    prof = verification_service.compute(application_id="fixture", run_id="fixture-run", form=form, evidence=checks + list(evidence), tasks=[],
                                        cfg_dir=s.config_dir, mode="REPLAY_FIXTURE")["profile"]
    rows = [i for sec in prof["sections"] for i in sec["items"]]
    return {"score": prof["score"], "verdict": prof["verdict"]["recommendation"], "statuses": {i["id"]: i["level"] for i in rows},
            "values": {i["id"]: i.get("value") for i in rows}, "earned": {i["id"]: i["earned"] for i in rows},
            "hard_flags": sorted(i["no"] for i in rows if i["hard_flag"]), "sections": {sec["id"]: sec["score"] for sec in prof["sections"]},
            "review_notes": {i["no"]: i["review_note"] for i in rows if i.get("review_note")}}
