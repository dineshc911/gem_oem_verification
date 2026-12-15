"""In-process verification execution manager (single-instance prototype).

Limitations (documented in README): runs live in this process only; a restart loses in-flight runs (they are marked
FAILED on next start-up inspection) and nothing is distributed across instances.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from ..agents.keys import AGENT_KEYS as AGENTS
from ..config import ROOT, Settings
from ..repositories.application_repository import ApplicationRepository
from ..repositories.result_repository import ResultRepository
from ..schemas.evidence import Evidence
from ..schemas.verification import Mode
from ..utils.exceptions import Conflict, NotFound
from ..utils.identifiers import new_id
from ..utils.logger import get_logger
from . import probe42_evidence, profile_scorecard, recommendation_service, verification_service
from .audit_service import Audit
from .storage_service import Storage
from .streaming_service import EventHub, evidence_meta

log = get_logger("gem.exec")


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExecutionManager:
    def __init__(self, settings: Settings, storage: Storage, apps: ApplicationRepository, results: ResultRepository,
                 hub: EventHub, audit: Audit):
        self.cfg, self.s, self.apps, self.results, self.hub, self.audit = settings, storage, apps, results, hub, audit
        self._tasks: dict[str, asyncio.Task] = {}
        self._active: dict[str, str] = {}  # application_id -> run_id (idempotency)
        self._keys: dict[str, str] = {}  # (app, idempotency key) -> run_id
        self.llm_runner = None  # set lazily in live mode

    # ------------------------------------------------------------------ helpers
    def mode_for(self, rec=None) -> str:
        """Demo cases always run in REPLAY (synthetic fixtures); never silently switched on provider failure."""
        if rec is not None and rec.demo_case_id:
            return Mode.REPLAY.value
        return Mode.LIVE.value if self.cfg.execution_mode == "live" else Mode.REPLAY.value

    def status_path(self, app_id: str, run_id: str) -> Path:
        return self.s.run_dir(app_id, run_id, create=True) / "run_status.json"

    def _set_status(self, app_id: str, run_id: str, /, **kw) -> dict:
        cur = self.s.read_json(self.status_path(app_id, run_id), {})
        cur.update(kw, updated_at=utc())
        self.s.write_json(self.status_path(app_id, run_id), cur)
        return cur

    def status(self, app_id: str) -> dict:
        rec = self.apps.get(app_id)
        if not rec.latest_run_id:
            return {"application_id": app_id, "state": "NOT_STARTED", "application_status": rec.status}
        st = self.s.read_json(self.status_path(app_id, rec.latest_run_id), {})
        if st.get("state") == "RUNNING" and rec.latest_run_id not in self._tasks:
            st = self._set_status(app_id, rec.latest_run_id, state="FAILED", error="Run was interrupted by a server restart")
        return {"application_id": app_id, "application_status": rec.status, **st}

    # ------------------------------------------------------------------ start
    def start(self, app_id: str, idempotency_key: str | None = None) -> tuple[dict, bool]:
        """Returns (status, created). Duplicate requests return the existing run instead of starting another."""
        rec = self.apps.get(app_id)
        if rec.status in ("APPROVED", "REJECTED"):
            raise Conflict("A final decision has already been recorded for this application")
        if app_id in self._active:
            return self.status(app_id), False
        if idempotency_key and (app_id, idempotency_key) in self._keys:
            rid = self._keys[(app_id, idempotency_key)]
            return {"application_id": app_id, **self.s.read_json(self.status_path(app_id, rid), {})}, False
        missing = self.cfg.missing_live_credentials() if self.mode_for(rec) == "LIVE" else []
        if missing:
            raise Conflict(f"LIVE mode requires configuration: {', '.join(missing)}. Nothing was started and no fallback to REPLAY was made.")
        run_id = new_id()
        self._active[app_id] = run_id
        if idempotency_key:
            self._keys[(app_id, idempotency_key)] = run_id
        rec.latest_run_id, rec.status = run_id, "VERIFYING"
        self.apps.save(rec)
        self._set_status(app_id, run_id, run_id=run_id, state="RUNNING", mode=self.mode_for(rec), started_at=utc(), stage="queued")
        self.audit.log(app_id, "verification.started", "system", run_id=run_id, mode=self.mode_for(rec))
        self._tasks[run_id] = asyncio.create_task(self._run(app_id, run_id))
        return self.status(app_id), True

    async def wait(self, app_id: str) -> None:
        rid = self._active.get(app_id) or self.apps.get(app_id).latest_run_id
        t = self._tasks.get(rid)
        if t:
            await asyncio.shield(t)

    # ------------------------------------------------------------------ run
    async def _run(self, app_id: str, run_id: str) -> None:
        t0 = time.monotonic()
        emit = lambda et, msg="", **kw: self.hub.emit(app_id, run_id, et, msg, **kw)  # noqa: E731
        try:
            rec = self.apps.get(app_id)
            form = rec.form.model_dump()
            mode = self.mode_for(rec)
            emit("verification.started", f"Verification started in {mode} mode", metadata={"mode": mode,
                 "llm_research_layer": "executed" if mode == "LIVE" else "bypassed (replay)"})
            emit("document.extraction.started", f"{len(rec.documents)} supporting document(s)")
            emit("document.extraction.completed", "Document text extracted locally; only normalised fields are used for research",
                 metadata={"documents": len(rec.documents)})
            checks = profile_scorecard.format_check_evidence(form, app_id, run_id)  # offline GSTIN/PAN/CIN checks, every mode
            for e in checks:
                emit("evidence.collected", e.field_name, agent_name="government", tool_name="identifier_check", metadata=evidence_meta(e))
            emit("checks.completed", f"{len(checks)} offline identifier check(s)", metadata={"count": len(checks)})
            registry: list[Evidence] = []
            if mode == "LIVE":
                from ..agents.runner import run_research
                # Levels 1 and 2: free public sources (search + fetch, citations) and deeper validation, done by the research agents.
                research = await run_research(self.cfg, app_id, run_id, form, emit)
                l3_client = self._level3_client()
                if l3_client is not None:
                    # Level 3: the paid registry is used only for what levels 1-2 could not verify (always includes land-border data).
                    gaps = self._level3_gaps(app_id, run_id, form, checks + research["evidence"])
                    if gaps:
                        emit("escalation.decided", f"Level 3 (Probe42) needed for: {', '.join(gaps)}", metadata={"level": 3, "items": gaps})
                        emit("tool.started", f"{l3_client.source_label} (level 3)", agent_name="government", tool_name="probe42")
                        reg = await probe42_evidence.collect(self.cfg, form, app_id, run_id, l3_client)  # deterministic, MCA-derived, cited to Probe42
                        registry, form = reg["evidence"], reg["form"]
                        if reg["gstin_confirmed"]:  # the registry lists this GSTIN: the offline pattern check is superseded
                            checks = [c for c in checks if c.field_name != "gstin.format"]
                        for e in registry:
                            emit("evidence.collected", e.field_name, agent_name=e.agent_name, tool_name="probe42", metadata=evidence_meta(e))
                        emit("tool.completed", f"{len(registry)} record(s) from {l3_client.source_label}", agent_name="government", tool_name="probe42")
                        emit("registry.completed", f"{len(registry)} Probe42 registry record(s)", metadata={"count": len(registry), "provider": "probe42"})
                    else:
                        emit("escalation.decided", "Levels 1-2 verified every field Probe42 could supply; Level 3 not used", metadata={"level": 3, "items": []})
            else:
                research = self._replay_research(rec, app_id, run_id, emit)
            evidence: list[Evidence] = checks + registry + research["evidence"]  # free-source citations are kept next to Probe42's
            self.s.write_json(self.s.run_dir(app_id, run_id) / "research_findings.json",
                              {"mode": mode, "agents": research["agents"], "usage": research.get("usage", {})})
            out = verification_service.compute(application_id=app_id, run_id=run_id, form=form, evidence=evidence, tasks=[],
                                               cfg_dir=self.cfg.config_dir, mode=mode)
            emit("evidence.aggregated", f"{len(out['evidence'])} evidence records aggregated", metadata={"count": len(out["evidence"])})
            emit("verification.completed", "Cross-verification complete")
            emit("ownership.calculated", "Ownership graph computed", metadata={"incomplete": out["ownership"]["incomplete_totals"]})
            emit("scoring.completed", f"Score {out['scorecard']['overall_confidence']}", metadata=out["scorecard"]["metrics"])
            emit("profile.scored", f"Profile trust score {out['profile']['score']}",
                 metadata={"score": out["profile"]["score"], "band": out["profile"]["band"], "flags": len(out["profile"]["flags"]),
                           "sections": {x["id"]: x["score"] for x in out["profile"]["sections"]}})
            await self._explain(app_id, run_id, out, mode)
            await self._write_notes(run_id, out, mode, emit)
            emit("recommendation.generated", out["recommendation"]["recommendation"],
                 metadata={"recommendation": out["recommendation"]["recommendation"]})
            open_tasks = [t for t in out["tasks"] if t["task_status"] == "OPEN"]
            if open_tasks:
                emit("manual_review.required", f"{len(open_tasks)} manual verification task(s)", metadata={"tasks": len(open_tasks)})
            self._persist(app_id, run_id, 1, out, mode)
            rec = self.apps.get(app_id)
            rec.status = "PENDING_HUMAN_REVIEW"
            self.apps.save(rec)
            dur = round(time.monotonic() - t0, 2)
            self._set_status(app_id, run_id, state="COMPLETED", stage="finished", duration_s=dur, finished_at=utc(),
                             recommendation=out["recommendation"]["recommendation"], revision=1)
            self.audit.log(app_id, "verification.completed", "system", run_id=run_id, recommendation=out["recommendation"]["recommendation"],
                           weightage_version=out["scorecard"]["weightage_version"], rules_version=out["scorecard"]["rules_version"])
            self.audit.usage(app_id, {"run_id": run_id, "mode": mode, "duration_s": dur, "manual_tasks": len(open_tasks),
                                      **research.get("usage", {})})
            emit("verification.finished", "Pending human review", metadata={"final_decision_status": "PENDING_HUMAN_REVIEW"})
        except Exception as exc:  # noqa: BLE001 - surface any failure on the stream and in status
            log.exception("verification failed")
            self._set_status(app_id, run_id, state="FAILED", error=f"{type(exc).__name__}: {str(exc)[:300]}")
            rec = self.apps.get(app_id)
            rec.status = "SUBMITTED"
            self.apps.save(rec)
            self.audit.log(app_id, "verification.failed", "system", run_id=run_id, error=type(exc).__name__)
            emit("verification.failed", f"{type(exc).__name__}: {str(exc)[:200]}", execution_status="FAILED")
        finally:
            self._active.pop(app_id, None)
            self._tasks.pop(run_id, None)

    # Profile items Probe42 can supply. When levels 1-2 leave any of them unverified, level 3 is used.
    LEVEL3_ITEMS = ("gst_status", "pan", "cin", "legal_name", "company_status", "incorporation", "business_activity", "registered_office",
                    "directors", "din", "nationality", "shareholding", "land_border")

    def _level3_client(self):
        """Level-3 data source: the stored company database by default (no API call); the live API only when configured to."""
        from ..clients.company_database import CompanyDatabaseClient
        from ..clients.probe42_client import Probe42Client
        api = Probe42Client(self.cfg)
        src = self.cfg.level3_source
        if src not in ("api", "database", "database_then_api"):
            return None  # "off": open-source research only
        if src == "api":
            return api if api.configured() else None
        db = CompanyDatabaseClient(self.cfg.company_db_dir, fallback=api if src == "database_then_api" else None)
        return db if db.configured() else None

    def _level3_gaps(self, app_id: str, run_id: str, form: dict, evidence: list[Evidence]) -> list[str]:
        """Deterministic: score the evidence gathered so far and list the Probe42-suppliable items that are not verified."""
        try:
            out = verification_service.compute(application_id=app_id, run_id=run_id, form=form, evidence=list(evidence), tasks=[],
                                               cfg_dir=self.cfg.config_dir, mode="LIVE")
            items = {i["id"]: i["status"] for sec in out["profile"]["sections"] for i in sec["items"]}
        except Exception as exc:  # noqa: BLE001 - if the interim score cannot be made, use the paid source rather than skip it
            log.warning("level-3 gap check failed (%s); escalating", type(exc).__name__)
            return list(self.LEVEL3_ITEMS)
        return [i for i in self.LEVEL3_ITEMS if items.get(i, "unverified") != "verified"]

    # ------------------------------------------------------------------ replay research
    def _replay_research(self, rec, app_id: str, run_id: str, emit) -> dict:
        fixtures: list[dict] = []
        if rec.demo_case_id:
            p = ROOT / "demo_cases" / rec.demo_case_id / "evidence_fixtures.json"
            if p.exists():
                fixtures = json.loads(p.read_text(encoding="utf-8"))
        evidence, agents = [], {}
        for name in AGENTS:
            emit("agent.started", f"{name} agent (replayed from labelled synthetic fixtures)", agent_name=name,
                 metadata={"replay": True, "llm": "bypassed"})
            mine = [f for f in fixtures if f["agent_name"] == name]
            emit("tool.started", "replay_fixture", agent_name=name, tool_name="replay_fixture")
            for f in mine:
                e = Evidence(application_id=app_id, verification_run_id=run_id, **f)
                evidence.append(e)
                if e.access_status.value in ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE"):
                    emit("evidence.collected", e.field_name, agent_name=name, metadata=evidence_meta(e))
                else:
                    emit("evidence.unavailable", f"{e.field_name}: {e.access_status.value}", agent_name=name,
                         execution_status=e.access_status.value, metadata=evidence_meta(e))
            emit("tool.completed", f"{len(mine)} fixture record(s)", agent_name=name, tool_name="replay_fixture")
            emit("agent.completed", f"{name}: {len(mine)} record(s)", agent_name=name)
            agents[name] = {"status": "REPLAYED", "evidence_count": len(mine), "synthetic": True, "tool_calls": 0}
        if not fixtures:
            emit("evidence.unavailable", "No fixtures for this application in REPLAY mode; all fields remain unverified",
                 execution_status="NO_FIXTURES")
        return {"evidence": evidence, "agents": agents, "usage": {"external_calls": 0}}

    # ------------------------------------------------------------------ table notes
    async def _write_notes(self, run_id: str, out: dict, mode: str, emit) -> None:
        profile = out["profile"]
        profile["notes_source"] = "template"
        if mode != "LIVE" or not self.cfg.llm_notes:
            return
        try:
            from ..agents.runner import write_notes
            obj = await write_notes(self.cfg, run_id, profile_scorecard.notes_payload(profile))
            judged = profile_scorecard.apply_ai_scores(profile, obj) if self.cfg.llm_judge else 0
            n = profile_scorecard.apply_ai_notes(profile, obj)
            if n:
                profile["notes_source"] = "ai"
            emit("notes.generated", f"{n} table note(s) written from the cited sources; {judged} row(s) judged for agreement", metadata={"count": n, "judged": judged})
        except Exception as exc:  # noqa: BLE001 - notes are explanatory only: the template notes stay
            log.warning("notes agent failed: %s", type(exc).__name__)
            emit("notes.generated", f"Notes agent failed ({type(exc).__name__}); template notes kept", metadata={"count": 0})

    # ------------------------------------------------------------------ explain
    async def _explain(self, app_id: str, run_id: str, out: dict, mode: str) -> None:
        rec, tasks = out["recommendation"], out["tasks"]
        text = recommendation_service.template_summary(rec, {}, out["rules"], [t for t in tasks if t["task_status"] == "OPEN"], mode)
        source = "deterministic_template"
        if mode == "LIVE" and self.cfg.llm_explanation:
            try:
                from ..agents.runner import explain
                text = await explain(self.cfg, app_id, run_id, out)
                source = "recommendation_agent"
            except Exception as exc:  # noqa: BLE001 - explanation failure must not lose the verification
                log.warning("recommendation agent failed: %s", type(exc).__name__)
                source = f"deterministic_template (agent failed: {type(exc).__name__})"
        rec["explanation"], rec["explanation_source"] = text, source

    # ------------------------------------------------------------------ persistence / recalculation
    def _persist(self, app_id: str, run_id: str, rev: int, out: dict, mode: str) -> None:
        research = self.s.read_json(self.s.run_dir(app_id, run_id) / "research_findings.json", {})
        self.results.save(app_id, run_id, rev, {
            "research_findings": research,
            "evidence": [e.model_dump(mode="json") for e in out["evidence"]],
            "verification_results": {"field_results": out["field_results"], "rules": [r.model_dump(mode="json") for r in out["rules"]],
                                     "adjustments": out["adjustments"], "mode": mode, "revision": rev},
            "ownership": out["ownership"], "scorecard": {**out["scorecard"], "revision": rev}, "profile": {**out["profile"], "revision": rev},
            "recommendation": {**out["recommendation"], "revision": rev, "mode": mode}})
        self.s.write_json(self.s.app_dir(app_id) / "manual_tasks.json", out["tasks"])

    def recalculate(self, app_id: str, officer: str) -> dict:
        rec = self.apps.get(app_id)
        if not rec.latest_run_id:
            raise NotFound("No verification run to recalculate")
        if app_id in self._active:
            raise Conflict("Verification is still running")
        run_id = rec.latest_run_id
        rev = self.results.latest_revision(app_id, run_id)
        pending_path = self.s.app_dir(app_id) / "pending_manual_evidence.json"
        pending = self.s.read_json(pending_path, [])
        evidence = [Evidence(**e) for e in self.results.load(app_id, run_id, "evidence", rev) + pending]
        tasks = self.s.read_json(self.s.app_dir(app_id) / "manual_tasks.json", [])
        mode = self.results.load(app_id, run_id, "recommendation", rev).get("mode", self.mode_for(rec))
        out = verification_service.compute(application_id=app_id, run_id=run_id, form=rec.form.model_dump(), evidence=evidence, tasks=tasks,
                                           cfg_dir=self.cfg.config_dir, mode=mode)
        open_tasks = [t for t in out["tasks"] if t["task_status"] == "OPEN"]
        r = out["recommendation"]
        r["explanation"] = recommendation_service.template_summary(r, {}, out["rules"], open_tasks, mode)
        r["explanation_source"] = "deterministic_template (recalculation)"
        self._persist(app_id, run_id, rev + 1, out, mode)
        self.s.write_json(pending_path, [])
        self.audit.log(app_id, "results.recalculated", officer, run_id=run_id, revision=rev + 1, recommendation=r["recommendation"],
                       score=out["scorecard"]["overall_confidence"])
        self.hub.emit(app_id, run_id, "scoring.completed", f"Recalculated (revision {rev + 1})", metadata=out["scorecard"]["metrics"])
        return {"revision": rev + 1, "recommendation": r, "scorecard": out["scorecard"], "open_tasks": len(open_tasks)}

    def add_manual_evidence(self, app_id: str, evidence: Evidence) -> None:
        """Stage manual evidence; recalculate() folds it into a NEW revision (earlier revisions stay untouched)."""
        pending = self.s.app_dir(app_id) / "pending_manual_evidence.json"
        cur = self.s.read_json(pending, [])
        cur.append(evidence.model_dump(mode="json"))
        self.s.write_json(pending, cur)
